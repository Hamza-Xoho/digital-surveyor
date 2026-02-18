"""Tests for Overpass route enrichment service."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from app.services.overpass_enrichment import (
    _build_cache_key,
    _extract_relevant_tags,
    _parse_metric,
    enrich_route_edges,
)


class TestParseMetric:
    def test_plain_number(self):
        assert _parse_metric("4.5") == 4.5

    def test_metres_suffix(self):
        assert _parse_metric("4.5 m") == 4.5

    def test_metres_no_space(self):
        assert _parse_metric("4.5m") == 4.5

    def test_tonnes_suffix(self):
        assert _parse_metric("7.5 t") == 7.5

    def test_invalid_string(self):
        assert _parse_metric("none") is None

    def test_empty_string(self):
        assert _parse_metric("") is None


class TestExtractRelevantTags:
    def test_extracts_maxheight(self):
        tags = {"maxheight": "4.5", "name": "Bridge Road"}
        result = _extract_relevant_tags(tags)
        assert result["maxheight"] == 4.5
        assert result["maxheight_raw"] == "4.5"

    def test_extracts_maxweight(self):
        tags = {"maxweight": "7.5"}
        result = _extract_relevant_tags(tags)
        assert result["maxweight"] == 7.5

    def test_extracts_hgv_access(self):
        tags = {"hgv": "no", "access": "private"}
        result = _extract_relevant_tags(tags)
        assert result["hgv"] == "no"
        assert result["access"] == "private"

    def test_extracts_parking_lane(self):
        tags = {"parking:lane:left": "parallel", "parking:lane:right": "no_parking"}
        result = _extract_relevant_tags(tags)
        assert result["parking:lane:left"] == "parallel"
        assert result["parking:lane:right"] == "no_parking"

    def test_extracts_bridge_tunnel(self):
        tags = {"bridge": "yes", "layer": "1"}
        result = _extract_relevant_tags(tags)
        assert result["bridge"] == "yes"
        assert result["layer"] == "1"

    def test_ignores_irrelevant_tags(self):
        tags = {"source": "survey", "created_by": "JOSM", "name": "Test"}
        result = _extract_relevant_tags(tags)
        assert "source" not in result
        assert "created_by" not in result
        assert result["name"] == "Test"


class TestBuildCacheKey:
    def test_deterministic(self):
        key1 = _build_cache_key([100, 200, 300])
        key2 = _build_cache_key([100, 200, 300])
        assert key1 == key2

    def test_order_independent(self):
        key1 = _build_cache_key([300, 100, 200])
        key2 = _build_cache_key([100, 200, 300])
        assert key1 == key2

    def test_different_ids_different_key(self):
        key1 = _build_cache_key([100, 200])
        key2 = _build_cache_key([100, 300])
        assert key1 != key2

    def test_prefix(self):
        key = _build_cache_key([100])
        assert key.startswith("overpass:enrich:")


class TestEnrichRouteEdges:
    @pytest.mark.anyio
    async def test_empty_ids(self):
        result = await enrich_route_edges([])
        assert result == {}

    @pytest.mark.anyio
    @patch("app.services.overpass_enrichment.get_cached", return_value=None)
    @patch("app.services.overpass_enrichment.set_cached")
    @patch("app.services.overpass_enrichment._query_way_tags")
    async def test_queries_and_caches(self, mock_query, mock_set_cached, mock_get_cached):
        mock_query.return_value = {
            12345: {"maxheight": 4.5, "name": "Bridge"},
        }
        result = await enrich_route_edges([12345])
        assert 12345 in result
        assert result[12345]["maxheight"] == 4.5
        mock_set_cached.assert_called_once()

    @pytest.mark.anyio
    @patch("app.services.overpass_enrichment.get_cached")
    async def test_returns_cached(self, mock_get_cached):
        mock_get_cached.return_value = {"12345": {"maxheight": 4.5}}
        result = await enrich_route_edges([12345])
        assert 12345 in result
