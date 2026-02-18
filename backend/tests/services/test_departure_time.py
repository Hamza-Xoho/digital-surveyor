"""Tests for departure time sensitivity service."""

import pytest
from unittest.mock import AsyncMock, patch

from app.services.departure_time import (
    _fmt_duration,
    compare_departure_times,
    recommend_departure,
)


class TestFmtDuration:
    def test_minutes(self):
        assert _fmt_duration(300) == "5 min"

    def test_hours(self):
        assert _fmt_duration(5400) == "1h 30m"

    def test_exact_hour(self):
        assert _fmt_duration(3600) == "1h 0m"


class TestRecommendDeparture:
    def test_empty_results(self):
        result = recommend_departure([])
        assert result["best_slot"] is None
        assert "No departure" in result["summary"]

    def test_single_slot(self):
        slots = [
            {"departure_label": "07:00", "duration_s": 1800, "difference_pct": 0},
        ]
        result = recommend_departure(slots)
        assert result["best_slot"] == "07:00"
        assert result["best_duration_s"] == 1800

    def test_multiple_slots_significant_saving(self):
        slots = [
            {"departure_label": "06:00", "duration_s": 1800, "difference_pct": 0},
            {"departure_label": "08:00", "duration_s": 3600, "difference_pct": 100},
        ]
        result = recommend_departure(slots)
        assert result["best_slot"] == "06:00"
        assert result["worst_slot"] == "08:00"
        assert result["saving_minutes"] == 30

    def test_consistent_times(self):
        slots = [
            {"departure_label": "06:00", "duration_s": 1800, "difference_pct": 0},
            {"departure_label": "08:00", "duration_s": 1900, "difference_pct": 5.6},
        ]
        result = recommend_departure(slots)
        assert "consistent" in result["summary"]


class TestCompareDepartureTimes:
    @pytest.mark.anyio
    async def test_returns_sorted_results(self):
        """Results are sorted by duration (shortest first)."""
        mock_route_fast = {
            "summary": {"total_distance_m": 20000, "total_duration_s": 1800},
        }
        mock_route_slow = {
            "summary": {"total_distance_m": 20000, "total_duration_s": 3600},
        }

        call_count = 0

        async def mock_compute(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            # Alternate fast/slow
            return mock_route_fast if call_count % 2 else mock_route_slow

        with patch("app.services.departure_time.compute_truck_route", side_effect=mock_compute):
            results = await compare_departure_times(
                waypoints=[
                    {"lat": 50.9, "lon": -0.1},
                    {"lat": 51.0, "lon": -0.3},
                ],
                vehicle={"vehicle_class": "luton_van"},
                slots=[6, 7, 8],
            )

        assert len(results) == 3
        # Sorted by duration
        assert results[0]["duration_s"] <= results[-1]["duration_s"]

    @pytest.mark.anyio
    async def test_calculates_difference_pct(self):
        """Each result includes percentage difference from best."""
        mock_route = {
            "summary": {"total_distance_m": 20000, "total_duration_s": 2000},
        }

        with patch(
            "app.services.departure_time.compute_truck_route",
            new_callable=AsyncMock,
            return_value=mock_route,
        ):
            results = await compare_departure_times(
                waypoints=[
                    {"lat": 50.9, "lon": -0.1},
                    {"lat": 51.0, "lon": -0.3},
                ],
                vehicle={"vehicle_class": "luton_van"},
                slots=[7, 8],
            )

        for r in results:
            assert "difference_pct" in r

    @pytest.mark.anyio
    async def test_skips_errored_routes(self):
        """Routes that error are skipped."""
        with patch(
            "app.services.departure_time.compute_truck_route",
            new_callable=AsyncMock,
            return_value={"error": "Valhalla unavailable"},
        ):
            results = await compare_departure_times(
                waypoints=[
                    {"lat": 50.9, "lon": -0.1},
                    {"lat": 51.0, "lon": -0.3},
                ],
                vehicle={"vehicle_class": "luton_van"},
                slots=[7],
            )

        assert results == []
