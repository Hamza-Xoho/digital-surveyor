"""Tests for EPC register ETL module."""

import pytest

from app.etl.epc_register import (
    _extract_epc_record,
    _clean_str,
)


class TestCleanStr:
    def test_normal_string(self):
        assert _clean_str("  hello  ", 10) == "hello"

    def test_none_returns_none(self):
        assert _clean_str(None, 10) is None

    def test_empty_returns_none(self):
        assert _clean_str("", 10) is None
        assert _clean_str("   ", 10) is None

    def test_truncates(self):
        assert _clean_str("abcdefghij", 5) == "abcde"

    def test_numeric_value(self):
        assert _clean_str(42, 10) == "42"


class TestExtractEpcRecord:
    def test_valid_record(self):
        row = {
            "LMK_KEY": "123-456-789",
            "ADDRESS1": "10 High Street",
            "ADDRESS2": "Burgess Hill",
            "ADDRESS3": "West Sussex",
            "POSTCODE": "RH15 9AB",
            "BUILDING_REFERENCE_NUMBER": "BR001",
            "PROPERTY_TYPE": "House",
            "BUILT_FORM": "Semi-Detached",
            "FLOOR_LEVEL": "Ground",
            "TOTAL_FLOOR_AREA": "85.5",
            "CONSTRUCTION_AGE_BAND": "1976-1982",
            "CURRENT_ENERGY_RATING": "D",
            "POTENTIAL_ENERGY_RATING": "B",
            "NUMBER_HABITABLE_ROOMS": "4",
            "TENURE": "owner-occupied",
            "INSPECTION_DATE": "2023-05-15",
            "MAIN_HEATING_DESCRIPTION": "Gas central heating",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["lmk_key"] == "123-456-789"
        assert result["address"] == "10 High Street, Burgess Hill, West Sussex"
        assert result["postcode"] == "RH15 9AB"
        assert result["property_type"] == "House"
        assert result["built_form"] == "Semi-Detached"
        assert result["floor_level"] == "Ground"
        assert result["total_floor_area"] == 85.5
        assert result["current_energy_rating"] == "D"
        assert result["number_habitable_rooms"] == 4
        assert result["tenure"] == "owner-occupied"

    def test_missing_lmk_key_returns_none(self):
        row = {"LMK_KEY": "", "POSTCODE": "RH15 9AB"}
        assert _extract_epc_record(row) is None

    def test_missing_postcode_returns_none(self):
        row = {"LMK_KEY": "123", "POSTCODE": ""}
        assert _extract_epc_record(row) is None

    def test_postcode_uppercased(self):
        row = {
            "LMK_KEY": "abc-123",
            "POSTCODE": "rh15 9ab",
            "ADDRESS1": "Test",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["postcode"] == "RH15 9AB"

    def test_missing_optional_fields_ok(self):
        row = {
            "LMK_KEY": "minimal-001",
            "POSTCODE": "BN1 1AA",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["property_type"] is None
        assert result["total_floor_area"] is None
        assert result["number_habitable_rooms"] is None

    def test_invalid_floor_area_ignored(self):
        row = {
            "LMK_KEY": "bad-area",
            "POSTCODE": "BN1 1AA",
            "TOTAL_FLOOR_AREA": "not_a_number",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["total_floor_area"] is None

    def test_invalid_rooms_ignored(self):
        row = {
            "LMK_KEY": "bad-rooms",
            "POSTCODE": "BN1 1AA",
            "NUMBER_HABITABLE_ROOMS": "N/A",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["number_habitable_rooms"] is None

    def test_address_from_multiple_parts(self):
        row = {
            "LMK_KEY": "addr-test",
            "POSTCODE": "BN1 1AA",
            "ADDRESS1": "Flat 2",
            "ADDRESS2": "123 Market Place",
            "ADDRESS3": "",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["address"] == "Flat 2, 123 Market Place"

    def test_no_address_parts_defaults(self):
        row = {
            "LMK_KEY": "no-addr",
            "POSTCODE": "BN1 1AA",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["address"] == "Unknown"

    def test_rooms_float_converted_to_int(self):
        row = {
            "LMK_KEY": "float-rooms",
            "POSTCODE": "BN1 1AA",
            "NUMBER_HABITABLE_ROOMS": "3.0",
        }
        result = _extract_epc_record(row)
        assert result is not None
        assert result["number_habitable_rooms"] == 3
