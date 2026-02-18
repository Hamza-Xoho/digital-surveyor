"""Tests for property access assessment service."""

import pytest
from unittest.mock import MagicMock, patch

from app.services.property_access import (
    _assess_floor_level,
    _compute_difficulty,
    _detect_gates,
    _estimate_carry_distance,
    assess_property_access,
)


class TestAssessFloorLevel:
    def test_no_postcode(self):
        """No postcode → AMBER with unknown level."""
        session = MagicMock()
        result = _assess_floor_level(session, None)
        assert result["level"] == "unknown"
        assert result["rating"] == "AMBER"

    def test_ground_floor_from_epc(self):
        """Ground floor EPC data → GREEN."""
        mock_epc = MagicMock()
        mock_epc.floor_level = "Ground"
        mock_epc.property_type = "House"
        mock_epc.total_floor_area = 85.0

        session = MagicMock()
        with patch("app.services.property_access.select") as mock_select:
            mock_exec = MagicMock()
            mock_exec.first.return_value = mock_epc
            session.exec.return_value = mock_exec

            result = _assess_floor_level(session, "BN1 8YJ")
            assert result["level"] == "ground"
            assert result["rating"] == "GREEN"
            assert result["property_type"] == "House"

    def test_upper_floor_amber(self):
        """First floor → AMBER."""
        mock_epc = MagicMock()
        mock_epc.floor_level = "1st"
        mock_epc.property_type = "Flat"
        mock_epc.total_floor_area = 55.0

        session = MagicMock()
        with patch("app.services.property_access.select") as mock_select:
            mock_exec = MagicMock()
            mock_exec.first.return_value = mock_epc
            session.exec.return_value = mock_exec

            result = _assess_floor_level(session, "BN1 8YJ")
            assert result["level"] == "1st"
            assert result["rating"] == "AMBER"

    def test_high_floor_red(self):
        """3rd floor → RED."""
        mock_epc = MagicMock()
        mock_epc.floor_level = "3rd"
        mock_epc.property_type = "Flat"
        mock_epc.total_floor_area = 70.0

        session = MagicMock()
        with patch("app.services.property_access.select") as mock_select:
            mock_exec = MagicMock()
            mock_exec.first.return_value = mock_epc
            session.exec.return_value = mock_exec

            result = _assess_floor_level(session, "BN1 8YJ")
            assert result["rating"] == "RED"

    def test_basement_amber(self):
        """Basement → AMBER."""
        mock_epc = MagicMock()
        mock_epc.floor_level = "Basement"
        mock_epc.property_type = "Flat"
        mock_epc.total_floor_area = 40.0

        session = MagicMock()
        with patch("app.services.property_access.select") as mock_select:
            mock_exec = MagicMock()
            mock_exec.first.return_value = mock_epc
            session.exec.return_value = mock_exec

            result = _assess_floor_level(session, "SW1A 1AA")
            assert result["level"] == "basement"
            assert result["rating"] == "AMBER"

    def test_no_epc_data(self):
        """No EPC record found → AMBER."""
        session = MagicMock()
        with patch("app.services.property_access.select") as mock_select:
            mock_exec = MagicMock()
            mock_exec.first.return_value = None
            session.exec.return_value = mock_exec

            result = _assess_floor_level(session, "XX1 1XX")
            assert result["level"] == "unknown"
            assert result["rating"] == "AMBER"

    def test_epc_lookup_exception(self):
        """Exception during EPC lookup → AMBER."""
        session = MagicMock()
        session.exec.side_effect = Exception("DB error")

        result = _assess_floor_level(session, "BN1 8YJ")
        assert result["rating"] == "AMBER"


class TestEstimateCarryDistance:
    def test_returns_amber_placeholder(self):
        """Current implementation returns AMBER placeholder."""
        result = _estimate_carry_distance(50.9581, -0.1278)
        assert result["rating"] == "AMBER"
        assert result["estimated_m"] is None
        assert result["method"] == "estimate"


class TestDetectGates:
    def test_barriers_found(self):
        """OSM barriers near property → AMBER with details."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "elements": [
                {"tags": {"barrier": "gate"}},
                {"tags": {"barrier": "bollard"}},
            ]
        }
        mock_response.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=mock_response):
            result = _detect_gates(50.9581, -0.1278)
            assert result["barriers_found"] == 2
            assert result["rating"] == "AMBER"
            assert "gate" in result["types"]
            assert "bollard" in result["types"]

    def test_no_barriers(self):
        """No barriers → GREEN."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"elements": []}
        mock_response.raise_for_status = MagicMock()

        with patch("httpx.post", return_value=mock_response):
            result = _detect_gates(50.9581, -0.1278)
            assert result["barriers_found"] == 0
            assert result["rating"] == "GREEN"

    def test_overpass_error(self):
        """Overpass service error → AMBER."""
        with patch("httpx.post", side_effect=Exception("Overpass down")):
            result = _detect_gates(50.9581, -0.1278)
            assert result["rating"] == "AMBER"


class TestComputeDifficulty:
    def test_all_green_easy(self):
        result = {
            "floor_level": {"rating": "GREEN"},
            "carry_distance": {"rating": "GREEN"},
            "driveway": {"rating": "GREEN"},
            "gates_barriers": {"rating": "GREEN"},
            "parking_access": {"rating": "GREEN"},
        }
        assert _compute_difficulty(result) == "EASY"

    def test_any_red_hard(self):
        result = {
            "floor_level": {"rating": "RED"},
            "carry_distance": {"rating": "GREEN"},
            "driveway": {"rating": "GREEN"},
            "gates_barriers": {"rating": "GREEN"},
            "parking_access": {"rating": "GREEN"},
        }
        assert _compute_difficulty(result) == "HARD"

    def test_some_amber_moderate(self):
        result = {
            "floor_level": {"rating": "AMBER"},
            "carry_distance": {"rating": "GREEN"},
            "driveway": {"rating": "GREEN"},
            "gates_barriers": {"rating": "GREEN"},
            "parking_access": {"rating": "GREEN"},
        }
        assert _compute_difficulty(result) == "MODERATE"

    def test_many_amber_moderate(self):
        result = {
            "floor_level": {"rating": "AMBER"},
            "carry_distance": {"rating": "AMBER"},
            "driveway": {"rating": "AMBER"},
            "gates_barriers": {"rating": "AMBER"},
            "parking_access": {"rating": "GREEN"},
        }
        assert _compute_difficulty(result) == "MODERATE"


class TestAssessPropertyAccess:
    def test_returns_all_components(self):
        """Full assessment returns all expected keys."""
        session = MagicMock()
        with (
            patch("app.services.property_access.get_cached", return_value=None),
            patch("app.services.property_access.set_cached"),
            patch("app.services.property_access._assess_floor_level") as mock_floor,
            patch("app.services.property_access._estimate_carry_distance") as mock_carry,
            patch("app.services.property_access._detect_driveway") as mock_driveway,
            patch("app.services.property_access._detect_gates") as mock_gates,
            patch("app.services.property_access._assess_parking") as mock_parking,
        ):
            mock_floor.return_value = {"level": "ground", "rating": "GREEN"}
            mock_carry.return_value = {"estimated_m": None, "rating": "AMBER"}
            mock_driveway.return_value = {"has_driveway": None, "rating": "AMBER"}
            mock_gates.return_value = {"barriers_found": 0, "rating": "GREEN"}
            mock_parking.return_value = {"restrictions": None, "rating": "AMBER"}

            result = assess_property_access(
                session=session, lat=50.9581, lon=-0.1278, postcode="BN1 8YJ"
            )

            assert "floor_level" in result
            assert "carry_distance" in result
            assert "driveway" in result
            assert "gates_barriers" in result
            assert "parking_access" in result
            assert "overall_difficulty" in result
            assert result["overall_difficulty"] in ("EASY", "MODERATE", "HARD", "UNKNOWN")

    def test_returns_cached_result(self):
        """Cached result is returned without re-assessment."""
        cached_data = {"overall_difficulty": "EASY", "floor_level": {"level": "ground"}}
        with patch("app.services.property_access.get_cached", return_value=cached_data):
            session = MagicMock()
            result = assess_property_access(session=session, lat=50.9581, lon=-0.1278)
            assert result == cached_data
