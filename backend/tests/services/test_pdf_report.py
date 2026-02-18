"""Tests for PDF report generation service."""

import pytest

from app.services.pdf_report import (
    _format_distance,
    _format_duration,
    _rating_colour,
    generate_route_report_html,
)


SAMPLE_ROUTE = {
    "id": "test-route-123",
    "total_distance_m": 45000,
    "total_duration_s": 2700,
    "overall_rating": "AMBER",
}

SAMPLE_VEHICLE = {
    "name": "Box Truck 7.5t",
    "vehicle_class": "box_truck_7t",
    "width_m": 2.5,
    "length_m": 9.2,
    "height_m": 3.7,
    "weight_kg": 7500,
    "turning_radius_m": 9.0,
    "mirror_width_m": 0.25,
    "licence_category": "C1",
}

SAMPLE_WAYPOINTS = [
    {"lat": 50.9581, "lon": -0.1278, "label": "Office", "postcode": None},
    {"lat": 50.8225, "lon": -0.1372, "label": "Pickup (BN1 8YJ)", "postcode": "BN1 8YJ"},
    {"lat": 51.0632, "lon": -0.3315, "label": "Destination (RH12 3PQ)", "postcode": "RH12 3PQ"},
]

SAMPLE_LEGS = [
    {
        "leg_index": 0,
        "origin_label": "Office",
        "dest_label": "Pickup (BN1 8YJ)",
        "distance_m": 20000,
        "duration_s": 1200,
        "overall_rating": "GREEN",
        "polyline": [(50.9581, -0.1278), (50.8225, -0.1372)],
        "constraints": [],
    },
    {
        "leg_index": 1,
        "origin_label": "Pickup (BN1 8YJ)",
        "dest_label": "Destination (RH12 3PQ)",
        "distance_m": 25000,
        "duration_s": 1500,
        "overall_rating": "AMBER",
        "polyline": [(50.8225, -0.1372), (51.0632, -0.3315)],
        "constraints": [
            {
                "constraint_type": "height",
                "severity": "AMBER",
                "detail": "Low bridge 4.0m — vehicle height 3.7m",
                "measured_value": 4.0,
                "threshold_value": 3.85,
            },
        ],
    },
]

SAMPLE_CONSTRAINTS = [
    {
        "constraint_type": "height",
        "severity": "AMBER",
        "detail": "Low bridge 4.0m — vehicle height 3.7m",
        "measured_value": 4.0,
        "threshold_value": 3.85,
        "leg_index": 1,
    },
]

SAMPLE_SCORE = {
    "overall_rating": "AMBER",
    "constraint_count": 1,
    "red_count": 0,
    "amber_count": 1,
    "recommendation": "Box Truck 7.5t access with caution — 1 warning(s): height",
}


class TestFormatDistance:
    def test_metres(self):
        assert _format_distance(500) == "500 m"

    def test_kilometres(self):
        assert _format_distance(2500) == "2.5 km"

    def test_none(self):
        assert _format_distance(None) == "N/A"

    def test_boundary(self):
        assert _format_distance(1000) == "1.0 km"

    def test_zero(self):
        assert _format_distance(0) == "0 m"


class TestFormatDuration:
    def test_minutes(self):
        assert _format_duration(300) == "5 min"

    def test_hours_and_minutes(self):
        assert _format_duration(5400) == "1h 30m"

    def test_none(self):
        assert _format_duration(None) == "N/A"

    def test_zero(self):
        assert _format_duration(0) == "0 min"

    def test_exactly_one_hour(self):
        assert _format_duration(3600) == "1h 0m"


class TestRatingColour:
    def test_green(self):
        assert _rating_colour("GREEN") == "#16a34a"

    def test_amber(self):
        assert _rating_colour("AMBER") == "#d97706"

    def test_red(self):
        assert _rating_colour("RED") == "#dc2626"

    def test_unknown(self):
        assert _rating_colour("UNKNOWN") == "#6b7280"


class TestGenerateRouteReportHtml:
    def test_renders_html(self):
        """Report renders successfully with all data."""
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
        )

        assert "<!DOCTYPE html>" in html
        assert "Route Assessment Report" in html
        assert "Box Truck 7.5t" in html
        assert "AMBER" in html

    def test_contains_vehicle_details(self):
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
        )

        assert "9.2" in html  # length
        assert "3.7" in html  # height
        assert "7500" in html  # weight
        assert "C1" in html  # licence

    def test_contains_waypoints(self):
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
        )

        assert "Office" in html
        assert "BN1 8YJ" in html
        assert "RH12 3PQ" in html

    def test_contains_constraint_table(self):
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
        )

        assert "Low bridge" in html
        assert "Height" in html or "height" in html

    def test_renders_with_empty_constraints(self):
        """Report renders with no constraints."""
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=[{**SAMPLE_LEGS[0], "constraints": []}],
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=[],
            score={**SAMPLE_SCORE, "overall_rating": "GREEN", "constraint_count": 0},
        )

        assert "No constraints found" in html

    def test_renders_with_street_images(self):
        """Report includes street imagery section when images provided."""
        images = {
            "Pickup (BN1 8YJ)": [
                {"id": "img1", "original_url": "https://example.com/img1.jpg"},
            ]
        }
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
            street_images=images,
        )

        assert "Street-Level Imagery" in html
        assert "img1.jpg" in html

    def test_renders_with_property_access(self):
        """Report includes property access section."""
        access = {
            "floor_level": {"level": "ground", "rating": "GREEN", "detail": "Ground floor house"},
            "carry_distance": {"estimated_m": None, "rating": "AMBER", "detail": "Not assessed"},
            "driveway": {"has_driveway": None, "rating": "AMBER", "detail": "Not assessed"},
            "gates_barriers": {"barriers_found": 0, "rating": "GREEN", "detail": "No barriers"},
            "parking_access": {"restrictions": None, "rating": "AMBER", "detail": "Not assessed"},
            "overall_difficulty": "MODERATE",
        }
        html = generate_route_report_html(
            route=SAMPLE_ROUTE,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=SAMPLE_SCORE,
            property_access=access,
        )

        assert "Property Access" in html
        assert "Ground floor" in html

    def test_crew_recommendations_green(self):
        """GREEN rating → standard crew recommendation."""
        green_score = {**SAMPLE_SCORE, "overall_rating": "GREEN"}
        green_route = {**SAMPLE_ROUTE, "overall_rating": "GREEN"}
        html = generate_route_report_html(
            route=green_route,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=[],
            score=green_score,
        )

        assert "Standard crew of 2" in html

    def test_crew_recommendations_red(self):
        """RED rating → blocked message."""
        red_score = {**SAMPLE_SCORE, "overall_rating": "RED"}
        red_route = {**SAMPLE_ROUTE, "overall_rating": "RED"}
        html = generate_route_report_html(
            route=red_route,
            legs=SAMPLE_LEGS,
            waypoints=SAMPLE_WAYPOINTS,
            vehicle=SAMPLE_VEHICLE,
            constraints=SAMPLE_CONSTRAINTS,
            score=red_score,
        )

        assert "Route blocked" in html or "BLOCKED" in html or "blocked" in html
