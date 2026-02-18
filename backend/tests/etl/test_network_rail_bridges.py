"""Tests for Network Rail bridges ETL module."""

import pytest

from app.etl.network_rail_bridges import (
    _extract_bridge_record,
    DEFAULT_COLUMNS,
)


class TestExtractBridgeRecord:
    def test_valid_record(self):
        row = {
            "ELR": "ABC123",
            "Latitude": "51.5074",
            "Longitude": "-0.1278",
            "Clearance": "4.2",
            "Structure Name": "Test Bridge",
            "Road Name": "High Street",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is not None
        assert result["source_id"] == "nr:ABC123"
        assert result["latitude"] == 51.5074
        assert result["longitude"] == -0.1278
        assert result["max_height_m"] == 4.2
        assert "Test Bridge" in result["description"]
        assert "High Street" in result["description"]

    def test_missing_coords_returns_none(self):
        row = {
            "ELR": "ABC123",
            "Latitude": "0",
            "Longitude": "0",
            "Clearance": "4.2",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is None

    def test_zero_height_returns_none(self):
        row = {
            "ELR": "ABC123",
            "Latitude": "51.5",
            "Longitude": "-0.1",
            "Clearance": "0",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is None

    def test_invalid_float_returns_none(self):
        row = {
            "ELR": "ABC123",
            "Latitude": "not_a_number",
            "Longitude": "-0.1",
            "Clearance": "4.2",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is None

    def test_missing_name_still_works(self):
        row = {
            "ELR": "XYZ789",
            "Latitude": "52.0",
            "Longitude": "-1.0",
            "Clearance": "3.8",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is not None
        assert result["description"] == "Railway bridge"

    def test_height_rounded(self):
        row = {
            "ELR": "R001",
            "Latitude": "51.5",
            "Longitude": "-0.1",
            "Clearance": "4.567",
        }
        result = _extract_bridge_record(row, DEFAULT_COLUMNS)
        assert result is not None
        assert result["max_height_m"] == 4.57
