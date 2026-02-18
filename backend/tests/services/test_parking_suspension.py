"""Tests for parking suspension detection service."""

import pytest
from unittest.mock import patch, MagicMock

from app.services.parking_suspension import (
    _find_council,
    detect_parking_restrictions,
    get_suspension_advice,
)


class TestFindCouncil:
    def test_brighton_area(self):
        council = _find_council(50.82, -0.14)
        assert council is not None
        assert "Brighton" in council["council"]

    def test_horsham_area(self):
        council = _find_council(51.06, -0.33)
        assert council is not None
        assert "Horsham" in council["council"]

    def test_central_london(self):
        council = _find_council(51.52, -0.12)
        assert council is not None
        assert "Camden" in council["council"]

    def test_unknown_area(self):
        council = _find_council(52.0, 1.0)  # Norwich area
        assert council is None


class TestGetSuspensionAdvice:
    def test_no_suspension_needed(self):
        restrictions = {"suspension_required": False}
        advice = get_suspension_advice(restrictions)
        assert advice["required"] is False
        assert "No parking suspension" in advice["summary"]

    def test_suspension_with_council(self):
        restrictions = {
            "suspension_required": True,
            "council": {
                "council": "Brighton & Hove City Council",
                "phone": "01234 567890",
                "url": "https://example.com",
            },
        }
        advice = get_suspension_advice(restrictions)
        assert advice["required"] is True
        assert advice["lead_time_days"] == 5
        assert len(advice["steps"]) >= 3
        assert "Brighton" in advice["summary"]

    def test_suspension_without_council(self):
        restrictions = {
            "suspension_required": True,
            "council": None,
        }
        advice = get_suspension_advice(restrictions)
        assert advice["required"] is True
        assert "local council" in advice["summary"]


class TestDetectParkingRestrictions:
    @pytest.mark.anyio
    async def test_returns_cached_result(self):
        cached = {"has_restrictions": True, "cpz_zone": "CPZ-A"}
        with patch("app.services.parking_suspension.get_cached", return_value=cached):
            result = await detect_parking_restrictions(50.82, -0.14)
            assert result == cached

    @pytest.mark.anyio
    async def test_no_restrictions_found(self):
        mock_response = MagicMock()
        mock_response.json.return_value = {"elements": []}
        mock_response.raise_for_status = MagicMock()

        with (
            patch("app.services.parking_suspension.get_cached", return_value=None),
            patch("app.services.parking_suspension.set_cached"),
            patch("app.services.parking_suspension.quota_manager") as mock_quota,
            patch("httpx.post", return_value=mock_response),
        ):
            mock_quota.check.return_value = True
            result = await detect_parking_restrictions(50.82, -0.14)
            assert result["has_restrictions"] is False

    @pytest.mark.anyio
    async def test_restrictions_detected(self):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "elements": [
                {
                    "type": "way",
                    "tags": {
                        "parking:lane:both": "no_parking",
                    },
                },
            ],
        }
        mock_response.raise_for_status = MagicMock()

        with (
            patch("app.services.parking_suspension.get_cached", return_value=None),
            patch("app.services.parking_suspension.set_cached"),
            patch("app.services.parking_suspension.quota_manager") as mock_quota,
            patch("httpx.post", return_value=mock_response),
        ):
            mock_quota.check.return_value = True
            result = await detect_parking_restrictions(50.82, -0.14)
            assert result["has_restrictions"] is True
            assert result["suspension_required"] is True

    @pytest.mark.anyio
    async def test_cpz_zone_detected(self):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "elements": [
                {
                    "type": "relation",
                    "tags": {
                        "parking:zone": "CPZ-A",
                        "name": "CPZ Zone A",
                    },
                },
            ],
        }
        mock_response.raise_for_status = MagicMock()

        with (
            patch("app.services.parking_suspension.get_cached", return_value=None),
            patch("app.services.parking_suspension.set_cached"),
            patch("app.services.parking_suspension.quota_manager") as mock_quota,
            patch("httpx.post", return_value=mock_response),
        ):
            mock_quota.check.return_value = True
            result = await detect_parking_restrictions(51.52, -0.12)
            assert result["cpz_zone"] is not None
            assert "CPZ" in result["cpz_zone"]

    @pytest.mark.anyio
    async def test_handles_api_error(self):
        with (
            patch("app.services.parking_suspension.get_cached", return_value=None),
            patch("app.services.parking_suspension.set_cached"),
            patch("app.services.parking_suspension.quota_manager") as mock_quota,
            patch("httpx.post", side_effect=Exception("Connection refused")),
        ):
            mock_quota.check.return_value = True
            result = await detect_parking_restrictions(50.82, -0.14)
            assert "unavailable" in result["detail"]
