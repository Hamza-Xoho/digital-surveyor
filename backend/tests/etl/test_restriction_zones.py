"""Tests for restriction zones ETL module."""

import json

import pytest

from app.etl.restriction_zones import _parse_geojson_file
from pathlib import Path
import tempfile


def _make_geojson(features: list[dict]) -> str:
    return json.dumps({"type": "FeatureCollection", "features": features})


class TestParseGeojsonFile:
    def test_parse_valid_feature(self, tmp_path):
        geojson = _make_geojson([{
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
            "properties": {
                "name": "ULEZ",
                "zone_type": "ulez",
                "authority": "TfL",
                "charge_amount": 12.50,
                "active_hours": "24/7",
            },
        }])
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 1
        assert records[0]["name"] == "ULEZ"
        assert records[0]["zone_type"] == "ulez"
        assert records[0]["authority"] == "TfL"
        assert records[0]["charge_amount"] == 12.50
        assert records[0]["active_hours"] == "24/7"
        # geometry_geojson should be a JSON string
        geom = json.loads(records[0]["geometry_geojson"])
        assert geom["type"] == "Polygon"

    def test_skip_feature_without_geometry(self, tmp_path):
        geojson = _make_geojson([{
            "type": "Feature",
            "geometry": None,
            "properties": {"name": "NoGeom"},
        }])
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 0

    def test_multiple_features(self, tmp_path):
        features = [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
                "properties": {"name": f"Zone {i}", "zone_type": "caz"},
            }
            for i in range(3)
        ]
        geojson = _make_geojson(features)
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 3

    def test_fallback_property_names(self, tmp_path):
        """Uses uppercase fallback property names (NAME, AUTHORITY)."""
        geojson = _make_geojson([{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0, 0]},
            "properties": {
                "NAME": "Congestion Zone",
                "AUTHORITY": "City Council",
                "type": "congestion_charge",
            },
        }])
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 1
        assert records[0]["name"] == "Congestion Zone"
        assert records[0]["authority"] == "City Council"
        assert records[0]["zone_type"] == "congestion_charge"

    def test_empty_feature_collection(self, tmp_path):
        geojson = _make_geojson([])
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 0

    def test_exempt_vehicles_serialised(self, tmp_path):
        geojson = _make_geojson([{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0, 0]},
            "properties": {
                "name": "LEZ",
                "exempt_vehicles": ["electric", "euro6"],
            },
        }])
        f = tmp_path / "zones.geojson"
        f.write_text(geojson, encoding="utf-8")

        records = _parse_geojson_file(f)
        assert len(records) == 1
        exempt = json.loads(records[0]["exempt_vehicles"])
        assert "electric" in exempt
        assert "euro6" in exempt
