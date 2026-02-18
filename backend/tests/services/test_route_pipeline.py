"""Tests for route planning pipeline — geocoding, Valhalla routing, persistence."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.route_pipeline import plan_route


MOCK_GEOCODE_PICKUP = {
    "postcode": "BN1 8YJ",
    "latitude": 50.822,
    "longitude": -0.137,
    "easting": 531300,
    "northing": 104150,
}

MOCK_GEOCODE_DEST = {
    "postcode": "RH12 3PQ",
    "latitude": 51.070,
    "longitude": -0.326,
    "easting": 517600,
    "northing": 131600,
}

MOCK_VALHALLA_RESULT = {
    "legs": [
        {
            "leg_index": 0,
            "distance_m": 15200.0,
            "duration_s": 900,
            "shape": "_p~iF~ps|U",
            "maneuvers": [],
        },
        {
            "leg_index": 1,
            "distance_m": 32800.0,
            "duration_s": 1800,
            "shape": "_p~iF~ps|U",
            "maneuvers": [],
        },
    ],
    "summary": {
        "total_distance_m": 48000.0,
        "total_duration_s": 2700,
    },
    "shape": "_p~iF~ps|U_ulLnnqC",
    "units": "metric",
}

MOCK_VEHICLES = [
    {
        "name": "Luton Van 3.5t",
        "vehicle_class": "luton_van",
        "width_m": 2.25,
        "height_m": 3.2,
        "weight_kg": 3500,
        "length_m": 6.7,
        "turning_radius_m": 6.7,
        "mirror_width_m": 0.25,
    },
]


class TestPlanRoute:
    @pytest.mark.anyio
    @patch("app.services.route_pipeline.get_vehicles", return_value=MOCK_VEHICLES)
    @patch("app.services.route_pipeline.compute_truck_route", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.geocode_postcode", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.create_route_leg")
    @patch("app.services.route_pipeline.create_route")
    async def test_successful_plan(
        self,
        mock_create_route,
        mock_create_leg,
        mock_geocode,
        mock_valhalla,
        mock_get_vehicles,
    ):
        # Setup mocks
        mock_geocode.side_effect = [MOCK_GEOCODE_PICKUP, MOCK_GEOCODE_DEST]
        mock_valhalla.return_value = MOCK_VALHALLA_RESULT

        mock_route = MagicMock()
        mock_route.id = "route-uuid-1"
        mock_route.created_at = "2026-02-18T10:00:00Z"
        mock_create_route.return_value = mock_route

        mock_leg = MagicMock()
        mock_leg.id = "leg-uuid-1"
        mock_create_leg.return_value = mock_leg

        session = MagicMock()

        results = await plan_route(
            session=session,
            owner_id="user-uuid-1",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
            scan_constraints=False,
        )

        assert len(results) == 1
        result = results[0]
        assert result["vehicle_class"] == "luton_van"
        assert result["total_distance_m"] == 48000.0
        assert result["total_duration_s"] == 2700
        assert len(result["legs"]) == 2
        assert len(result["waypoints"]) == 3  # office + pickup + destination

        # Verify geocode called twice (pickup + destination)
        assert mock_geocode.call_count == 2

        # Verify route persisted
        mock_create_route.assert_called_once()
        assert mock_create_leg.call_count == 2

    @pytest.mark.anyio
    @patch("app.services.route_pipeline.get_vehicles", return_value=MOCK_VEHICLES)
    @patch("app.services.route_pipeline.compute_truck_route", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.geocode_postcode", new_callable=AsyncMock)
    async def test_valhalla_error_not_persisted(
        self,
        mock_geocode,
        mock_valhalla,
        mock_get_vehicles,
    ):
        mock_geocode.side_effect = [MOCK_GEOCODE_PICKUP, MOCK_GEOCODE_DEST]
        mock_valhalla.return_value = {"error": "No route found"}

        session = MagicMock()

        results = await plan_route(
            session=session,
            owner_id="user-uuid-1",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
            scan_constraints=False,
        )

        assert len(results) == 1
        assert "error" in results[0]
        assert results[0]["vehicle_class"] == "luton_van"

    @pytest.mark.anyio
    @patch("app.services.route_pipeline.get_vehicles", return_value=MOCK_VEHICLES)
    @patch("app.services.route_pipeline.compute_truck_route", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.geocode_postcode", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.create_route_leg")
    @patch("app.services.route_pipeline.create_route")
    async def test_waypoints_include_office(
        self,
        mock_create_route,
        mock_create_leg,
        mock_geocode,
        mock_valhalla,
        mock_get_vehicles,
    ):
        mock_geocode.side_effect = [MOCK_GEOCODE_PICKUP, MOCK_GEOCODE_DEST]
        mock_valhalla.return_value = MOCK_VALHALLA_RESULT

        mock_route = MagicMock()
        mock_route.id = "route-uuid-1"
        mock_route.created_at = "2026-02-18T10:00:00Z"
        mock_create_route.return_value = mock_route
        mock_create_leg.return_value = MagicMock(id="leg-uuid-1")

        session = MagicMock()

        results = await plan_route(
            session=session,
            owner_id="user-uuid-1",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
            scan_constraints=False,
        )

        waypoints = results[0]["waypoints"]
        assert waypoints[0]["label"] == "Office (Burgess Hill)"
        assert waypoints[1]["postcode"] == "BN1 8YJ"
        assert waypoints[2]["postcode"] == "RH12 3PQ"

    @pytest.mark.anyio
    @patch("app.services.route_pipeline.get_vehicles")
    @patch("app.services.route_pipeline.compute_truck_route", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.geocode_postcode", new_callable=AsyncMock)
    @patch("app.services.route_pipeline.create_route_leg")
    @patch("app.services.route_pipeline.create_route")
    async def test_multiple_vehicles(
        self,
        mock_create_route,
        mock_create_leg,
        mock_geocode,
        mock_valhalla,
        mock_get_vehicles,
    ):
        two_vehicles = [
            {**MOCK_VEHICLES[0]},
            {
                "name": "Box Truck 7.5t",
                "vehicle_class": "box_truck_7t",
                "width_m": 2.5,
                "height_m": 3.7,
                "weight_kg": 7500,
                "length_m": 9.2,
                "turning_radius_m": 9.0,
                "mirror_width_m": 0.25,
            },
        ]
        mock_get_vehicles.return_value = two_vehicles
        mock_geocode.side_effect = [MOCK_GEOCODE_PICKUP, MOCK_GEOCODE_DEST]
        mock_valhalla.return_value = MOCK_VALHALLA_RESULT

        mock_route = MagicMock()
        mock_route.id = "route-uuid-1"
        mock_route.created_at = "2026-02-18T10:00:00Z"
        mock_create_route.return_value = mock_route
        mock_create_leg.return_value = MagicMock(id="leg-uuid-1")

        session = MagicMock()

        results = await plan_route(
            session=session,
            owner_id="user-uuid-1",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
            scan_constraints=False,
        )

        assert len(results) == 2
        assert results[0]["vehicle_class"] == "luton_van"
        assert results[1]["vehicle_class"] == "box_truck_7t"
