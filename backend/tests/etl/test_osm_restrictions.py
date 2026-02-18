"""Tests for OSM restrictions ETL module."""

import pytest

from app.etl.osm_restrictions import (
    _element_to_constraint,
    _parse_metric,
)


class TestParseMetric:
    def test_plain_number(self):
        assert _parse_metric("4.2") == 4.2

    def test_with_m_suffix(self):
        assert _parse_metric("3.5m") == 3.5

    def test_with_space_and_suffix(self):
        assert _parse_metric("7.5 t") == 7.5

    def test_with_tonnes_suffix(self):
        assert _parse_metric("18 tonnes") == 18.0

    def test_invalid_returns_none(self):
        assert _parse_metric("none") is None

    def test_empty_returns_none(self):
        assert _parse_metric("") is None


class TestElementToConstraint:
    def test_maxheight_way(self):
        element = {
            "type": "way",
            "id": 12345,
            "center": {"lat": 51.5, "lon": -0.1},
            "tags": {"maxheight": "4.2", "name": "Low Bridge"},
        }
        result = _element_to_constraint(element, "maxheight")
        assert result is not None
        assert result["constraint_type"] == "height"
        assert result["max_height_m"] == 4.2
        assert result["latitude"] == 51.5
        assert result["longitude"] == -0.1
        assert result["source_id"] == "osm:way:12345"

    def test_maxweight_way(self):
        element = {
            "type": "way",
            "id": 67890,
            "center": {"lat": 52.0, "lon": -1.5},
            "tags": {"maxweight": "7.5"},
        }
        result = _element_to_constraint(element, "maxweight")
        assert result is not None
        assert result["constraint_type"] == "weight"
        assert result["max_weight_kg"] == 7500.0  # tonnes → kg
        assert result["source_id"] == "osm:way:67890"

    def test_maxwidth_way(self):
        element = {
            "type": "way",
            "id": 11111,
            "center": {"lat": 53.0, "lon": -2.0},
            "tags": {"maxwidth": "2.5"},
        }
        result = _element_to_constraint(element, "maxwidth")
        assert result is not None
        assert result["constraint_type"] == "width"
        assert result["max_width_m"] == 2.5

    def test_invalid_value_returns_none(self):
        element = {
            "type": "way",
            "id": 99999,
            "center": {"lat": 51.0, "lon": 0.0},
            "tags": {"maxheight": "none"},
        }
        result = _element_to_constraint(element, "maxheight")
        assert result is None

    def test_missing_center_returns_none(self):
        element = {
            "type": "way",
            "id": 22222,
            "center": {},
            "tags": {"maxheight": "4.0"},
        }
        result = _element_to_constraint(element, "maxheight")
        assert result is None

    def test_description_includes_name(self):
        element = {
            "type": "way",
            "id": 44444,
            "center": {"lat": 51.0, "lon": -0.5},
            "tags": {"maxheight": "4.0", "name": "Station Road Bridge"},
        }
        result = _element_to_constraint(element, "maxheight")
        assert result is not None
        assert "Station Road Bridge" in result["description"]

    def test_bridge_in_description(self):
        element = {
            "type": "way",
            "id": 55555,
            "center": {"lat": 51.0, "lon": -0.5},
            "tags": {"maxheight": "3.8", "bridge": "yes"},
        }
        result = _element_to_constraint(element, "maxheight")
        assert result is not None
        assert "Bridge" in result["description"]

    def test_highway_in_description(self):
        element = {
            "type": "way",
            "id": 66666,
            "center": {"lat": 51.0, "lon": -0.5},
            "tags": {"maxweight": "7.5", "highway": "residential"},
        }
        result = _element_to_constraint(element, "maxweight")
        assert result is not None
        assert "residential" in result["description"]
