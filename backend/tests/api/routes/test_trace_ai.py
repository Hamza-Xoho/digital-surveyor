"""Tests for the trace AI insights endpoint."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings

SAMPLE_TRACE: dict = {
    "trace_id": "test1234",
    "postcode": "BN1 1AB",
    "started_at": "2025-01-01T00:00:00Z",
    "total_duration_ms": 2500,
    "stage_summary": [
        {"name": "1. Geocoding", "duration_ms": 100, "summary": "Resolved"},
    ],
    "api_calls_total": 1,
    "cache_hits": 0,
    "cache_misses": 1,
    "events": [
        {
            "type": "stage_start",
            "stage": "1. Geocoding",
            "detail": "Convert postcode",
            "elapsed_ms": 0,
        },
        {
            "type": "stage_end",
            "stage": "1. Geocoding",
            "duration_ms": 100,
            "summary": "Resolved",
            "elapsed_ms": 100,
        },
    ],
}


class TestTraceAiEndpoint:
    def test_post_success(self, client: TestClient) -> None:
        mock_result = {
            "available": True,
            "model": "llama3.2:latest",
            "insights": {
                "1. Geocoding": {
                    "analysis": "This stage resolved the postcode.",
                    "elapsed_ms": 500,
                },
            },
            "overall_summary": "Assessment completed successfully.",
            "total_elapsed_ms": 600,
        }
        with patch("app.api.routes.trace_ai.analyse_trace", return_value=mock_result):
            response = client.post(
                f"{settings.API_V1_STR}/trace/ai-insights",
                json={"trace": SAMPLE_TRACE},
            )
        assert response.status_code == 200
        data = response.json()
        assert data["available"] is True
        assert "1. Geocoding" in data["insights"]
        assert data["insights"]["1. Geocoding"]["analysis"] == "This stage resolved the postcode."
        assert data["overall_summary"] == "Assessment completed successfully."

    def test_post_empty_body_returns_422(self, client: TestClient) -> None:
        response = client.post(
            f"{settings.API_V1_STR}/trace/ai-insights",
            json={},
        )
        assert response.status_code == 422

    def test_post_ollama_unavailable(self, client: TestClient) -> None:
        mock_result = {
            "available": False,
            "model": "llama3.2:latest",
            "error": "Ollama is not running.",
            "insights": {},
            "overall_summary": "",
            "total_elapsed_ms": 0,
        }
        with patch("app.api.routes.trace_ai.analyse_trace", return_value=mock_result):
            response = client.post(
                f"{settings.API_V1_STR}/trace/ai-insights",
                json={"trace": SAMPLE_TRACE},
            )
        assert response.status_code == 200
        data = response.json()
        assert data["available"] is False
        assert "not running" in data["error"]

    def test_no_auth_required(self, client: TestClient) -> None:
        """Endpoint should be publicly accessible (no Authorization header)."""
        mock_result = {
            "available": True,
            "model": "llama3.2:latest",
            "insights": {},
            "overall_summary": "OK",
            "total_elapsed_ms": 0,
        }
        with patch("app.api.routes.trace_ai.analyse_trace", return_value=mock_result):
            response = client.post(
                f"{settings.API_V1_STR}/trace/ai-insights",
                json={"trace": SAMPLE_TRACE},
                # Deliberately no Authorization header
            )
        assert response.status_code == 200


class TestTraceAiStreamEndpoint:
    """Tests for the SSE streaming endpoint."""

    def test_stream_returns_sse_content_type(self, client: TestClient) -> None:
        mock_result = {
            "available": True,
            "model": "llama3.2:latest",
            "insights": {
                "1. Geocoding": {
                    "analysis": "Geocoding explanation.",
                    "elapsed_ms": 300,
                },
            },
            "overall_summary": "All done.",
            "total_elapsed_ms": 400,
        }
        with patch("app.api.routes.trace_ai.analyse_trace", return_value=mock_result):
            with patch("app.api.routes.trace_ai.OllamaClient") as MockClient:
                MockClient.return_value.is_available = AsyncMock(return_value=True)
                MockClient.return_value.model = "llama3.2:latest"
                response = client.post(
                    f"{settings.API_V1_STR}/trace/ai-insights/stream",
                    json={"trace": SAMPLE_TRACE},
                )
        assert response.status_code == 200
        assert "text/event-stream" in response.headers.get("content-type", "")

    def test_stream_contains_stage_events(self, client: TestClient) -> None:
        """The SSE stream should contain stage events fired by the on_stage_done callback."""

        async def fake_analyse(trace, model=None, on_stage_done=None):
            # Simulate the callback that analyse_trace fires per stage
            if on_stage_done:
                await on_stage_done("1. Geocoding", {"analysis": "Geocoding explanation.", "elapsed_ms": 300})
            return {
                "available": True,
                "model": "llama3.2:latest",
                "insights": {"1. Geocoding": {"analysis": "Geocoding explanation.", "elapsed_ms": 300}},
                "overall_summary": "All done.",
                "total_elapsed_ms": 400,
            }

        with patch("app.api.routes.trace_ai.analyse_trace", side_effect=fake_analyse):
            with patch("app.api.routes.trace_ai.OllamaClient") as MockClient:
                MockClient.return_value.is_available = AsyncMock(return_value=True)
                MockClient.return_value.model = "llama3.2:latest"
                response = client.post(
                    f"{settings.API_V1_STR}/trace/ai-insights/stream",
                    json={"trace": SAMPLE_TRACE},
                )
        body = response.text
        assert "event: stage" in body
        assert "event: done" in body
        assert "Geocoding explanation" in body
        assert "All done" in body

    def test_stream_ollama_unavailable(self, client: TestClient) -> None:
        with patch("app.api.routes.trace_ai.OllamaClient") as MockClient:
            MockClient.return_value.is_available = AsyncMock(return_value=False)
            MockClient.return_value.model = "llama3.2:latest"
            response = client.post(
                f"{settings.API_V1_STR}/trace/ai-insights/stream",
                json={"trace": SAMPLE_TRACE},
            )
        body = response.text
        assert "event: error" in body
        assert "not running" in body
