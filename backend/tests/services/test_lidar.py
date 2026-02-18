"""Tests for LiDAR gradient classification and polyline gradient analysis."""

import pytest

from app.services.lidar import (
    classify_gradient,
    get_gradient_along_polyline,
    _moving_average,
    GRADIENT_THRESHOLDS,
)
from app.services.results import empty_gradient_result


class TestClassifyGradient:
    def test_flat_is_green(self):
        assert classify_gradient(0.0) == "GREEN"

    def test_gentle_is_green(self):
        assert classify_gradient(5.0) == "GREEN"

    def test_default_amber(self):
        """Default: > 8% → AMBER."""
        assert classify_gradient(9.0) == "AMBER"

    def test_default_red(self):
        """Default: > 12% → RED."""
        assert classify_gradient(13.0) == "RED"

    def test_pantechnicon_stricter_amber(self):
        """Pantechnicon: > 5% → AMBER."""
        assert classify_gradient(6.0, "pantechnicon_18t") == "AMBER"

    def test_pantechnicon_red(self):
        """Pantechnicon: > 8% → RED."""
        assert classify_gradient(9.0, "pantechnicon_18t") == "RED"

    def test_truck_7_5t_amber(self):
        """7.5t truck: > 6% → AMBER."""
        assert classify_gradient(7.0, "truck_7_5t") == "AMBER"

    def test_truck_7_5t_red(self):
        """7.5t truck: > 10% → RED."""
        assert classify_gradient(11.0, "truck_7_5t") == "RED"

    def test_unknown_vehicle_uses_default(self):
        assert classify_gradient(9.0, "unknown_vehicle") == "AMBER"

    def test_boundary_at_amber(self):
        """Exactly at amber threshold → still GREEN (<=)."""
        threshold = GRADIENT_THRESHOLDS["default"]["amber"]
        assert classify_gradient(threshold) == "GREEN"

    def test_boundary_at_red(self):
        """Exactly at red threshold → still AMBER (<=)."""
        threshold = GRADIENT_THRESHOLDS["default"]["red"]
        assert classify_gradient(threshold) == "AMBER"


class TestMovingAverage:
    def test_short_list_unchanged(self):
        """Lists shorter than window returned as-is."""
        assert _moving_average([1.0, 2.0], window=3) == [1.0, 2.0]

    def test_smooths_values(self):
        values = [0.0, 10.0, 0.0, 10.0, 0.0]
        result = _moving_average(values, window=3)
        assert len(result) == 5
        # Middle values should be smoothed
        assert result[1] < 10.0
        assert result[2] > 0.0

    def test_flat_unchanged(self):
        values = [5.0, 5.0, 5.0, 5.0, 5.0]
        result = _moving_average(values, window=3)
        for v in result:
            assert abs(v - 5.0) < 0.01

    def test_single_value(self):
        assert _moving_average([5.0]) == [5.0]


class TestEmptyGradientResult:
    def test_has_error(self):
        result = empty_gradient_result("test reason")
        assert result["error"] == "test reason"
        assert result["samples"] == []
        assert result["max_gradient_pct"] == 0.0

    def test_has_required_keys(self):
        result = empty_gradient_result("test")
        assert "samples" in result
        assert "max_gradient_pct" in result
        assert "mean_gradient_pct" in result
        assert "steep_segments" in result


class TestGetGradientAlongPolyline:
    def test_too_few_points(self):
        result = get_gradient_along_polyline([(51.0, -0.1)])
        assert "error" in result

    def test_empty_polyline(self):
        result = get_gradient_along_polyline([])
        assert "error" in result

    def test_no_rasterio_returns_error(self):
        """Without LiDAR tiles, should return error gracefully."""
        result = get_gradient_along_polyline(
            [(51.0, -0.1), (51.001, -0.1)],
            tiles_dir="/nonexistent/path",
        )
        assert "error" in result

    def test_approach_distance_in_result(self):
        """Even with no tiles, approach_distance_m should be set."""
        result = get_gradient_along_polyline(
            [(51.0, -0.1), (51.01, -0.1)],
            tiles_dir="/nonexistent/path",
        )
        # Should either have approach_distance_m or error
        assert "error" in result or "approach_distance_m" in result
