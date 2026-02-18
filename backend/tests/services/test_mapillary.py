"""Tests for Mapillary street-level imagery service."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from app.services.mapillary import fetch_street_images, fetch_images_for_route


MOCK_MAPILLARY_RESPONSE = {
    "data": [
        {
            "id": "123456",
            "thumb_256_url": "https://scontent.mapillary.com/thumb256.jpg",
            "thumb_1024_url": "https://scontent.mapillary.com/thumb1024.jpg",
            "captured_at": 1700000000000,
            "compass_angle": 180.5,
            "geometry": {"type": "Point", "coordinates": [-0.1278, 50.9581]},
            "is_pano": False,
        },
        {
            "id": "789012",
            "thumb_256_url": "https://scontent.mapillary.com/thumb256_2.jpg",
            "thumb_1024_url": "https://scontent.mapillary.com/thumb1024_2.jpg",
            "captured_at": 1700001000000,
            "compass_angle": 90.0,
            "geometry": {"type": "Point", "coordinates": [-0.1280, 50.9583]},
            "is_pano": True,
        },
    ]
}


class TestFetchStreetImages:
    @pytest.mark.anyio
    async def test_returns_empty_without_token(self):
        """No MAPILLARY_TOKEN → returns empty list."""
        with patch("app.services.mapillary.settings") as mock_settings:
            mock_settings.MAPILLARY_TOKEN = ""
            result = await fetch_street_images(50.9581, -0.1278)
            assert result == []

    @pytest.mark.anyio
    async def test_returns_cached_result(self):
        """Cached result is returned without API call."""
        cached_data = [{"id": "cached_123"}]
        with (
            patch("app.services.mapillary.settings") as mock_settings,
            patch("app.services.mapillary.get_cached", return_value=cached_data),
        ):
            mock_settings.MAPILLARY_TOKEN = "test-token"
            result = await fetch_street_images(50.9581, -0.1278)
            assert result == cached_data

    @pytest.mark.anyio
    async def test_parses_api_response(self):
        """Successful API response is parsed correctly."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = MOCK_MAPILLARY_RESPONSE
        mock_response.raise_for_status = MagicMock()

        with (
            patch("app.services.mapillary.settings") as mock_settings,
            patch("app.services.mapillary.get_cached", return_value=None),
            patch("app.services.mapillary.set_cached"),
            patch("httpx.AsyncClient") as mock_client_cls,
        ):
            mock_settings.MAPILLARY_TOKEN = "test-token"
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await fetch_street_images(50.9581, -0.1278, limit=5)

            assert len(result) == 2
            assert result[0]["id"] == "123456"
            assert result[0]["thumb_url"] == "https://scontent.mapillary.com/thumb256.jpg"
            assert result[0]["original_url"] == "https://scontent.mapillary.com/thumb1024.jpg"
            assert result[0]["lat"] == 50.9581
            assert result[0]["lon"] == -0.1278
            assert result[1]["is_pano"] is True

    @pytest.mark.anyio
    async def test_handles_api_error(self):
        """API error → returns empty list."""
        with (
            patch("app.services.mapillary.settings") as mock_settings,
            patch("app.services.mapillary.get_cached", return_value=None),
            patch("httpx.AsyncClient") as mock_client_cls,
        ):
            mock_settings.MAPILLARY_TOKEN = "test-token"
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(side_effect=Exception("Connection refused"))
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await fetch_street_images(50.9581, -0.1278)
            assert result == []

    @pytest.mark.anyio
    async def test_empty_api_response(self):
        """API returns no images → empty list."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"data": []}
        mock_response.raise_for_status = MagicMock()

        with (
            patch("app.services.mapillary.settings") as mock_settings,
            patch("app.services.mapillary.get_cached", return_value=None),
            patch("app.services.mapillary.set_cached"),
            patch("httpx.AsyncClient") as mock_client_cls,
        ):
            mock_settings.MAPILLARY_TOKEN = "test-token"
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await fetch_street_images(50.9581, -0.1278)
            assert result == []


class TestFetchImagesForRoute:
    @pytest.mark.anyio
    async def test_fetches_for_each_waypoint(self):
        """Fetches images for each waypoint in the route."""
        waypoints = [
            {"lat": 50.9581, "lon": -0.1278, "label": "Office"},
            {"lat": 50.8225, "lon": -0.1372, "label": "Pickup (BN1 8YJ)"},
            {"lat": 51.0632, "lon": -0.3315, "label": "Destination (RH12 3PQ)"},
        ]

        with patch("app.services.mapillary.fetch_street_images", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = [{"id": "img1"}]
            result = await fetch_images_for_route(waypoints)

            assert len(result) == 3
            assert "Office" in result
            assert "Pickup (BN1 8YJ)" in result
            assert "Destination (RH12 3PQ)" in result
            assert mock_fetch.call_count == 3

    @pytest.mark.anyio
    async def test_uses_coordinates_as_label_fallback(self):
        """Waypoints without label get coordinate-based key."""
        waypoints = [{"lat": 50.9581, "lon": -0.1278}]

        with patch("app.services.mapillary.fetch_street_images", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = []
            result = await fetch_images_for_route(waypoints)

            assert "50.9581,-0.1278" in result
