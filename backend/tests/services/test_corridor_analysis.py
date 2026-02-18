"""Tests for corridor width analysis service."""

import pytest

from app.services.corridor_analysis import (
    _compute_parking_deduction,
    _empty_corridor_result,
    _extract_approach_segment,
    _wgs84_to_bng_coords,
)


class TestWgs84ToBngCoords:
    def test_converts_coords(self):
        """London coords should produce valid BNG values."""
        coords = [(51.5, -0.1)]  # Central London
        result = _wgs84_to_bng_coords(coords)
        assert len(result) == 1
        e, n = result[0]
        # BNG easting/northing should be in 6-digit range for England
        assert 100000 < e < 700000
        assert 100000 < n < 700000

    def test_empty_input(self):
        result = _wgs84_to_bng_coords([])
        assert result == []


class TestExtractApproachSegment:
    def test_short_line(self):
        """Line shorter than approach distance returns full line."""
        from shapely.geometry import LineString
        coords = [(530000, 180000), (530100, 180000)]  # 100m line
        result = _extract_approach_segment(coords, 500.0)
        assert result is not None
        assert abs(result.length - 100.0) < 1.0

    def test_long_line_truncated(self):
        """Line longer than approach distance returns only the end."""
        coords = [(530000, 180000), (531000, 180000)]  # 1000m line
        result = _extract_approach_segment(coords, 500.0)
        assert result is not None
        assert abs(result.length - 500.0) < 1.0

    def test_too_few_coords(self):
        result = _extract_approach_segment([(530000, 180000)], 500.0)
        assert result is None

    def test_empty_coords(self):
        result = _extract_approach_segment([], 500.0)
        assert result is None


class TestComputeParkingDeduction:
    def test_no_tags(self):
        assert _compute_parking_deduction({}) == 0.0

    def test_single_side_parking(self):
        tags = {101: {"parking:lane:left": "parallel"}}
        assert _compute_parking_deduction(tags) == 2.0

    def test_both_sides_parking(self):
        tags = {101: {"parking:lane:both": "parallel"}}
        assert _compute_parking_deduction(tags) == 4.0

    def test_left_and_right_parking(self):
        tags = {
            101: {"parking:lane:left": "parallel"},
            102: {"parking:lane:right": "diagonal"},
        }
        assert _compute_parking_deduction(tags) == 4.0

    def test_no_parking_value(self):
        tags = {101: {"parking:lane:left": "no_parking"}}
        assert _compute_parking_deduction(tags) == 0.0

    def test_filter_by_way_ids(self):
        tags = {
            101: {"parking:lane:left": "parallel"},
            102: {"parking:lane:right": "parallel"},
        }
        # Only check way 101
        assert _compute_parking_deduction(tags, way_ids=[101]) == 2.0


class TestEmptyCorridorResult:
    def test_has_error_field(self):
        result = _empty_corridor_result("test reason")
        assert result["error"] == "test reason"
        assert result["min_width_m"] == 0.0
        assert result["effective_min_width_m"] == 0.0
        assert result["sample_count"] == 0
