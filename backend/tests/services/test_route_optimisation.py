"""Tests for multi-job route optimisation service."""

import pytest
from unittest.mock import AsyncMock, patch

from app.services.route_optimisation import (
    _greedy_optimise,
    _haversine_distance,
    optimise_job_order,
)


class TestHaversineDistance:
    def test_same_point(self):
        assert _haversine_distance(51.0, -0.1, 51.0, -0.1) == 0.0

    def test_known_distance(self):
        """Brighton to London is approximately 76km."""
        d = _haversine_distance(50.82, -0.14, 51.51, -0.13)
        assert 70000 < d < 80000  # metres

    def test_short_distance(self):
        """Two points ~1km apart."""
        d = _haversine_distance(50.82, -0.14, 50.829, -0.14)
        assert 900 < d < 1100


class TestGreedyOptimise:
    def test_empty_jobs(self):
        result = _greedy_optimise([], 50.95, -0.12)
        assert result["optimised_order"] == []

    def test_single_job(self):
        jobs = [{"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Job A"}]
        result = _greedy_optimise(jobs, 50.95, -0.12)
        assert result["optimised_order"] == [0]

    def test_nearest_first(self):
        """Should visit nearest job first."""
        office_lat, office_lon = 50.95, -0.12
        jobs = [
            {"pickup_lat": 51.5, "pickup_lon": -0.1, "label": "Far job"},  # London
            {"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Near job"},  # Brighton
        ]
        result = _greedy_optimise(jobs, office_lat, office_lon)
        # Brighton is closer to Burgess Hill than London
        assert result["optimised_order"] == [1, 0]

    def test_returns_total_distance(self):
        jobs = [{"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Job A"}]
        result = _greedy_optimise(jobs, 50.95, -0.12)
        assert result["total_distance_m"] > 0

    def test_method_is_greedy(self):
        jobs = [{"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Job A"}]
        result = _greedy_optimise(jobs, 50.95, -0.12)
        assert result["method"] == "greedy_nearest_neighbour"


class TestOptimiseJobOrder:
    @pytest.mark.anyio
    async def test_empty_jobs(self):
        result = await optimise_job_order(jobs=[], vehicle={})
        assert result["optimised_order"] == []

    @pytest.mark.anyio
    async def test_falls_back_to_greedy(self):
        """Falls back to greedy when Valhalla is unavailable."""
        jobs = [
            {"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Job A"},
            {"pickup_lat": 51.5, "pickup_lon": -0.1, "label": "Job B"},
        ]

        with patch(
            "app.services.route_optimisation._valhalla_optimise",
            new_callable=AsyncMock,
            side_effect=Exception("Valhalla unavailable"),
        ):
            result = await optimise_job_order(
                jobs=jobs,
                vehicle={"vehicle_class": "luton_van"},
            )

        assert result["method"] == "greedy_nearest_neighbour"
        assert len(result["optimised_order"]) == 2

    @pytest.mark.anyio
    async def test_uses_valhalla_when_available(self):
        """Uses Valhalla TSP when endpoint responds."""
        jobs = [
            {"pickup_lat": 50.82, "pickup_lon": -0.14, "label": "Job A"},
        ]

        mock_valhalla_response = {
            "trip": {
                "locations": [
                    {"lat": 50.95, "lon": -0.12},
                    {"lat": 50.82, "lon": -0.14},
                    {"lat": 50.95, "lon": -0.12},
                ],
                "legs": [
                    {"summary": {"length": 15, "time": 900}},
                    {"summary": {"length": 15, "time": 900}},
                ],
                "summary": {"length": 30, "time": 1800},
            },
        }

        with patch(
            "app.services.route_optimisation._valhalla_optimise",
            new_callable=AsyncMock,
            return_value=mock_valhalla_response,
        ):
            result = await optimise_job_order(
                jobs=jobs,
                vehicle={"vehicle_class": "luton_van"},
            )

        assert result["method"] == "valhalla_tsp"
