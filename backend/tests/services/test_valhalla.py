"""Tests for Valhalla routing service — polyline decoding, costing options, route computation."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.valhalla import (
    _build_cache_key,
    _build_truck_costing,
    compute_truck_route,
    decode_polyline,
    trace_route_attributes,
)


# --- Polyline decoding ---


class TestDecodePolyline:
    def test_empty_string(self):
        assert decode_polyline("") == []

    def test_single_point(self):
        # Encode (38.5, -120.2) with precision=5 for verification
        # With precision=6, the encoding differs. Test a known Valhalla-format string.
        result = decode_polyline("_p~iF~ps|U", precision=5)
        assert len(result) == 1
        assert abs(result[0][0] - 38.5) < 0.01
        assert abs(result[0][1] - (-120.2)) < 0.01

    def test_multiple_points_precision_5(self):
        # Known Google polyline: (38.5, -120.2), (40.7, -120.95), (43.252, -126.453)
        encoded = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
        result = decode_polyline(encoded, precision=5)
        assert len(result) == 3
        assert abs(result[0][0] - 38.5) < 0.01
        assert abs(result[1][0] - 40.7) < 0.01
        assert abs(result[2][0] - 43.252) < 0.01

    def test_precision_6_different_from_5(self):
        # The same encoded string should produce different results with different precision
        encoded = "_p~iF~ps|U"
        r5 = decode_polyline(encoded, precision=5)
        r6 = decode_polyline(encoded, precision=6)
        assert r5 != r6


# --- Truck costing options ---


class TestBuildTruckCosting:
    def test_full_vehicle(self):
        vehicle = {
            "height_m": 4.0,
            "width_m": 2.55,
            "length_m": 10.5,
            "weight_kg": 18000,
            "axle_weight_kg": 10000,
        }
        opts = _build_truck_costing(vehicle)
        assert opts["height"] == 4.0
        assert opts["width"] == 2.55
        assert opts["length"] == 10.5
        assert opts["weight"] == 18.0  # kg → metric tons
        assert opts["axle_load"] == 10.0

    def test_minimal_vehicle(self):
        vehicle = {"height_m": 3.2, "weight_kg": 3500}
        opts = _build_truck_costing(vehicle)
        assert opts["height"] == 3.2
        assert opts["weight"] == 3.5
        assert "width" not in opts
        assert "length" not in opts

    def test_empty_vehicle(self):
        opts = _build_truck_costing({})
        assert opts == {}


# --- Cache key ---


class TestBuildCacheKey:
    def test_deterministic(self):
        wp = [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}]
        v = {"height_m": 4.0, "width_m": 2.5, "length_m": 10.0, "weight_kg": 18000}
        key1 = _build_cache_key(wp, v)
        key2 = _build_cache_key(wp, v)
        assert key1 == key2

    def test_different_waypoints_different_key(self):
        wp1 = [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}]
        wp2 = [{"lat": 50.0, "lon": -0.1}, {"lat": 52.0, "lon": -0.3}]
        v = {"height_m": 4.0, "width_m": 2.5, "length_m": 10.0, "weight_kg": 18000}
        assert _build_cache_key(wp1, v) != _build_cache_key(wp2, v)

    def test_different_vehicle_different_key(self):
        wp = [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}]
        v1 = {"height_m": 4.0, "width_m": 2.5, "length_m": 10.0, "weight_kg": 18000}
        v2 = {"height_m": 3.2, "width_m": 2.25, "length_m": 6.7, "weight_kg": 3500}
        assert _build_cache_key(wp, v1) != _build_cache_key(wp, v2)

    def test_starts_with_valhalla_prefix(self):
        wp = [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}]
        v = {"height_m": 4.0}
        key = _build_cache_key(wp, v)
        assert key.startswith("valhalla:route:")


# --- Route computation (mocked HTTP) ---


MOCK_VALHALLA_RESPONSE = {
    "trip": {
        "legs": [
            {
                "summary": {"length": 45.2, "time": 2400},
                "shape": "_p~iF~ps|U",
                "maneuvers": [],
            },
            {
                "summary": {"length": 30.8, "time": 1800},
                "shape": "_p~iF~ps|U",
                "maneuvers": [],
            },
        ],
        "summary": {"length": 76.0, "time": 4200},
        "shape": "_p~iF~ps|U_ulLnnqC",
    }
}


class TestComputeTruckRoute:
    @pytest.mark.anyio
    async def test_too_few_waypoints(self):
        result = await compute_truck_route(
            [{"lat": 50.0, "lon": -0.1}],
            {"height_m": 4.0},
        )
        assert "error" in result

    @pytest.mark.anyio
    @patch("app.services.valhalla.get_cached", return_value=None)
    @patch("app.services.valhalla.set_cached")
    async def test_successful_route(self, mock_set_cached, mock_get_cached):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = MOCK_VALHALLA_RESPONSE

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_response
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            waypoints = [
                {"lat": 50.9581, "lon": -0.1278},
                {"lat": 50.822, "lon": -0.137},
                {"lat": 51.045, "lon": -0.268},
            ]
            vehicle = {"height_m": 4.0, "width_m": 2.55, "weight_kg": 18000}

            result = await compute_truck_route(waypoints, vehicle)

        assert "error" not in result
        assert len(result["legs"]) == 2
        assert result["summary"]["total_distance_m"] == 76000.0  # 76 km → m
        assert result["summary"]["total_duration_s"] == 4200
        assert result["legs"][0]["distance_m"] == 45200.0
        mock_set_cached.assert_called_once()

    @pytest.mark.anyio
    @patch("app.services.valhalla.get_cached")
    async def test_cache_hit(self, mock_get_cached):
        cached_result = {"legs": [], "summary": {"total_distance_m": 1000, "total_duration_s": 60}}
        mock_get_cached.return_value = cached_result

        result = await compute_truck_route(
            [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}],
            {"height_m": 4.0},
        )
        assert result == cached_result

    @pytest.mark.anyio
    @patch("app.services.valhalla.get_cached", return_value=None)
    @patch("app.services.valhalla.set_cached")
    async def test_valhalla_error_response(self, mock_set_cached, mock_get_cached):
        mock_response = MagicMock()
        mock_response.status_code = 442
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {"error": "No route found"}
        mock_response.text = '{"error": "No route found"}'

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post.return_value = mock_response
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await compute_truck_route(
                [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}],
                {"height_m": 4.0},
            )

        assert "error" in result

    @pytest.mark.anyio
    @patch("app.services.valhalla.get_cached", return_value=None)
    @patch("app.services.valhalla.set_cached")
    async def test_connection_error(self, mock_set_cached, mock_get_cached):
        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.post.side_effect = httpx.ConnectError("Connection refused")
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await compute_truck_route(
                [{"lat": 50.0, "lon": -0.1}, {"lat": 51.0, "lon": -0.2}],
                {"height_m": 4.0},
            )

        assert "error" in result
        assert "unavailable" in result["error"]


class TestTraceRouteAttributes:
    @pytest.mark.anyio
    @patch("httpx.AsyncClient")
    async def test_successful_trace(self, mock_client_cls):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "edges": [
                {"way_id": 12345, "road_class": "secondary", "names": ["High Street"]},
                {"way_id": 67890, "road_class": "residential", "names": ["Oak Lane"]},
            ]
        }

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        edges = await trace_route_attributes("_p~iF~ps|U")
        assert len(edges) == 2
        assert edges[0]["way_id"] == 12345

    @pytest.mark.anyio
    @patch("httpx.AsyncClient")
    async def test_error_returns_empty(self, mock_client_cls):
        mock_client = AsyncMock()
        mock_client.post.side_effect = httpx.ConnectError("Connection refused")
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client_cls.return_value = mock_client

        edges = await trace_route_attributes("_p~iF~ps|U")
        assert edges == []
