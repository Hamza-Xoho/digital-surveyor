"""Tests for the Ollama-powered trace analysis service."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.trace_ai import (
    OllamaClient,
    analyse_trace,
    build_overall_prompt,
    build_stage_prompt,
    build_system_prompt,
    compress_stage_events,
    group_events_by_stage,
)

# ---------------------------------------------------------------------------
# Sample trace data
# ---------------------------------------------------------------------------

SAMPLE_TRACE: dict = {
    "trace_id": "test1234",
    "postcode": "BN1 1AB",
    "started_at": "2025-01-01T00:00:00Z",
    "total_duration_ms": 2500,
    "stage_summary": [
        {"name": "1. Geocoding", "duration_ms": 100, "summary": "Resolved"},
        {"name": "2. Feature Fetching", "duration_ms": 400, "summary": "Source: OSM"},
    ],
    "api_calls_total": 2,
    "cache_hits": 0,
    "cache_misses": 2,
    "events": [
        {
            "type": "stage_start",
            "stage": "1. Geocoding",
            "detail": "Convert UK postcode to BNG/WGS84 coordinates",
            "elapsed_ms": 0,
        },
        {
            "type": "input",
            "stage": "1. Geocoding",
            "name": "postcode",
            "value": "BN1 1AB",
            "elapsed_ms": 1,
        },
        {
            "type": "api_call",
            "stage": "1. Geocoding",
            "service": "postcodes.io",
            "url": "https://api.postcodes.io/postcodes/BN1%201AB",
            "params": {"postcode": "BN1 1AB"},
            "status": 200,
            "duration_ms": 95,
            "response_summary": "lat=50.86, lon=-0.08",
            "cached": False,
            "elapsed_ms": 96,
        },
        {
            "type": "output",
            "stage": "1. Geocoding",
            "name": "coordinates",
            "value": {"lat": 50.86, "lon": -0.08, "easting": 530000, "northing": 101000},
            "elapsed_ms": 100,
        },
        {
            "type": "stage_end",
            "stage": "1. Geocoding",
            "duration_ms": 100,
            "summary": "Resolved",
            "elapsed_ms": 100,
        },
        {
            "type": "stage_start",
            "stage": "2. Feature Fetching",
            "detail": "Fetch road geometry",
            "elapsed_ms": 100,
        },
        {
            "type": "decision",
            "stage": "2. Feature Fetching",
            "message": "No OS_API_KEY — falling back to Overpass API",
            "elapsed_ms": 101,
        },
        {
            "type": "api_call",
            "stage": "2. Feature Fetching",
            "service": "overpass",
            "url": "https://overpass-api.de/api/interpreter",
            "params": {"data": "[out:json];..."},
            "status": 200,
            "duration_ms": 350,
            "response_summary": "12 features returned",
            "cached": False,
            "elapsed_ms": 451,
        },
        {
            "type": "stage_end",
            "stage": "2. Feature Fetching",
            "duration_ms": 400,
            "summary": "Source: OSM",
            "elapsed_ms": 500,
        },
    ],
}


# ---------------------------------------------------------------------------
# TestGroupEventsByStage
# ---------------------------------------------------------------------------

class TestGroupEventsByStage:
    def test_groups_correctly(self):
        groups = group_events_by_stage(SAMPLE_TRACE["events"])
        assert "1. Geocoding" in groups
        assert "2. Feature Fetching" in groups
        assert len(groups["1. Geocoding"]) == 5
        assert len(groups["2. Feature Fetching"]) == 4

    def test_handles_null_stage(self):
        events = [{"type": "warning", "stage": None, "message": "global warning"}]
        groups = group_events_by_stage(events)
        assert "_global" in groups
        assert len(groups["_global"]) == 1

    def test_empty_events(self):
        groups = group_events_by_stage([])
        assert groups == {}


# ---------------------------------------------------------------------------
# TestCompressStageEvents
# ---------------------------------------------------------------------------

class TestCompressStageEvents:
    def test_compress_stage_start(self):
        events = [{"type": "stage_start", "stage": "1. Geocoding", "detail": "Convert postcode"}]
        result = compress_stage_events("1. Geocoding", events)
        assert "STAGE:" in result
        assert "Convert postcode" in result

    def test_compress_api_call_drops_url(self):
        events = [
            {
                "type": "api_call",
                "service": "postcodes.io",
                "url": "https://api.postcodes.io/postcodes/BN1%201AB",
                "params": {"postcode": "BN1 1AB"},
                "status": 200,
                "duration_ms": 95,
                "response_summary": "lat=50.86",
                "cached": False,
            }
        ]
        result = compress_stage_events("test", events)
        assert "postcodes.io" in result
        assert "HTTP 200" in result
        # URL should NOT be included (token saving)
        assert "https://api.postcodes.io" not in result

    def test_compress_scoring_event(self):
        events = [
            {
                "type": "scoring",
                "check_name": "road_width",
                "value": 3.5,
                "threshold": 3.0,
                "rating": "GREEN",
                "detail": "Adequate width",
            }
        ]
        result = compress_stage_events("test", events)
        assert "road_width" in result
        assert "3.5" in result
        assert "3.0" in result
        assert "GREEN" in result

    def test_compress_decision(self):
        events = [{"type": "decision", "message": "Using Overpass API fallback"}]
        result = compress_stage_events("test", events)
        assert "DECISION:" in result
        assert "Overpass API fallback" in result

    def test_compress_truncates_long_values(self):
        events = [{"type": "input", "name": "data", "value": "x" * 500}]
        result = compress_stage_events("test", events)
        assert len(result) < 500
        assert "..." in result

    def test_compress_empty_events(self):
        result = compress_stage_events("test", [])
        assert result == ""

    def test_compress_caps_at_20_events(self):
        events = [{"type": "input", "name": f"item_{i}", "value": str(i)} for i in range(30)]
        result = compress_stage_events("test", events)
        assert "events omitted" in result
        # Should have first 10 + omitted marker + last 5 = 16 lines
        lines = result.strip().split("\n")
        assert len(lines) == 16

    def test_compress_cached_api_call(self):
        events = [
            {
                "type": "api_call",
                "service": "postcodes.io",
                "status": 200,
                "duration_ms": 1,
                "response_summary": "cached result",
                "cached": True,
            }
        ]
        result = compress_stage_events("test", events)
        assert "(cached)" in result

    def test_compress_warning_and_error(self):
        events = [
            {"type": "warning", "message": "Low confidence"},
            {"type": "error", "message": "Timeout occurred"},
        ]
        result = compress_stage_events("test", events)
        assert "WARNING: Low confidence" in result
        assert "ERROR: Timeout occurred" in result


# ---------------------------------------------------------------------------
# TestBuildPrompts
# ---------------------------------------------------------------------------

class TestBuildPrompts:
    def test_system_prompt_has_domain_knowledge(self):
        prompt = build_system_prompt()
        assert "vehicle access" in prompt
        assert "UK" in prompt
        assert "road widths" in prompt
        assert "beginner" in prompt
        assert "junior" in prompt

    def test_stage_prompt_includes_postcode(self):
        prompt = build_stage_prompt("1. Geocoding", "STAGE: Geocoding", "BN1 1AB")
        assert "BN1 1AB" in prompt

    def test_stage_prompt_includes_stage_name(self):
        prompt = build_stage_prompt("1. Geocoding", "STAGE: Geocoding", "BN1 1AB")
        assert "1. Geocoding" in prompt

    def test_stage_prompt_includes_events(self):
        prompt = build_stage_prompt("1. Geocoding", "API: postcodes.io → HTTP 200", "BN1 1AB")
        assert "API: postcodes.io" in prompt

    def test_overall_prompt_includes_rating(self):
        prompt = build_overall_prompt(
            "BN1 1AB",
            [{"name": "Geocoding", "duration_ms": 100, "summary": "OK"}],
            "GREEN",
        )
        assert "GREEN" in prompt
        assert "BN1 1AB" in prompt


# ---------------------------------------------------------------------------
# TestOllamaClient
# ---------------------------------------------------------------------------

class TestOllamaClient:
    @pytest.mark.anyio
    async def test_generate_success(self):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"response": "Test analysis text"}
        mock_response.raise_for_status = MagicMock()

        with patch("app.services.trace_ai.httpx.AsyncClient") as MockClient:
            instance = AsyncMock()
            instance.post.return_value = mock_response
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = instance

            client = OllamaClient(base_url="http://test:11434", model="test-model")
            result = await client.generate("test prompt", system="test system")
            assert result == "Test analysis text"

    @pytest.mark.anyio
    async def test_generate_connection_error(self):
        with patch("app.services.trace_ai.httpx.AsyncClient") as MockClient:
            instance = AsyncMock()
            instance.post.side_effect = httpx.ConnectError("Connection refused")
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = instance

            client = OllamaClient(base_url="http://test:11434")
            result = await client.generate("test prompt")
            assert result == ""

    @pytest.mark.anyio
    async def test_generate_timeout(self):
        with patch("app.services.trace_ai.httpx.AsyncClient") as MockClient:
            instance = AsyncMock()
            instance.post.side_effect = httpx.TimeoutException("Timed out")
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = instance

            client = OllamaClient(base_url="http://test:11434")
            result = await client.generate("test prompt")
            assert result == ""

    @pytest.mark.anyio
    async def test_is_available_true(self):
        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("app.services.trace_ai.httpx.AsyncClient") as MockClient:
            instance = AsyncMock()
            instance.get.return_value = mock_response
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = instance

            client = OllamaClient(base_url="http://test:11434")
            assert await client.is_available() is True

    @pytest.mark.anyio
    async def test_is_available_false(self):
        with patch("app.services.trace_ai.httpx.AsyncClient") as MockClient:
            instance = AsyncMock()
            instance.get.side_effect = httpx.ConnectError("Connection refused")
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=False)
            MockClient.return_value = instance

            client = OllamaClient(base_url="http://test:11434")
            assert await client.is_available() is False


# ---------------------------------------------------------------------------
# TestAnalyseTrace
# ---------------------------------------------------------------------------

class TestAnalyseTrace:
    @pytest.mark.anyio
    async def test_returns_insights_per_stage(self):
        with patch.object(OllamaClient, "is_available", return_value=True), \
             patch.object(OllamaClient, "generate", return_value="Mock analysis for stage."):
            result = await analyse_trace(SAMPLE_TRACE)

        assert result["available"] is True
        assert "1. Geocoding" in result["insights"]
        assert "2. Feature Fetching" in result["insights"]
        assert result["insights"]["1. Geocoding"]["analysis"] == "Mock analysis for stage."
        assert result["overall_summary"] == "Mock analysis for stage."
        assert result["total_elapsed_ms"] >= 0

    @pytest.mark.anyio
    async def test_ollama_unavailable(self):
        with patch.object(OllamaClient, "is_available", return_value=False):
            result = await analyse_trace(SAMPLE_TRACE)

        assert result["available"] is False
        assert "Ollama is not running" in result["error"]
        assert result["insights"] == {}

    @pytest.mark.anyio
    async def test_empty_trace(self):
        empty_trace = {
            "trace_id": "empty",
            "postcode": "BN1 1AB",
            "events": [],
            "stage_summary": [],
        }
        with patch.object(OllamaClient, "is_available", return_value=True):
            result = await analyse_trace(empty_trace)

        assert result["available"] is True
        assert result["insights"] == {}
        assert result["overall_summary"] == "No events to analyse."

    @pytest.mark.anyio
    async def test_partial_failure(self):
        """One stage returns empty, others succeed."""
        call_count = 0

        async def mock_generate(prompt: str, system: str = "") -> str:
            nonlocal call_count
            call_count += 1
            # First call succeeds, second returns empty, third succeeds (overall)
            if call_count == 2:
                return ""
            return "Valid analysis."

        with patch.object(OllamaClient, "is_available", return_value=True), \
             patch.object(OllamaClient, "generate", side_effect=mock_generate):
            result = await analyse_trace(SAMPLE_TRACE)

        assert result["available"] is True
        # At least one stage should have valid analysis
        analyses = [v["analysis"] for v in result["insights"].values()]
        assert any("Valid analysis" in a for a in analyses)
        # The failed stage should have fallback text
        assert any("unavailable" in a.lower() for a in analyses)

    @pytest.mark.anyio
    async def test_custom_model(self):
        with patch.object(OllamaClient, "is_available", return_value=True), \
             patch.object(OllamaClient, "generate", return_value="Analysis."):
            result = await analyse_trace(SAMPLE_TRACE, model="custom-model")

        assert result["model"] == "custom-model"
