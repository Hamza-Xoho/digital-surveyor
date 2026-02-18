"""Tests for constraint scanner — route constraint detection."""

import pytest

from app.services.constraint_scanner import (
    _check_access_constraints,
    _check_gradient_constraints,
    _check_height_constraints,
    _check_weight_constraints,
    _check_width_constraints,
    scan_leg_constraints,
)


SAMPLE_VEHICLE = {
    "name": "Pantechnicon 18t",
    "vehicle_class": "pantechnicon_18t",
    "width_m": 2.55,
    "height_m": 4.0,
    "weight_kg": 18000,
    "turning_radius_m": 12.8,
    "mirror_width_m": 0.25,
    "height_margin_m": 0.15,
    "gradient_amber_pct": 8,
    "gradient_red_pct": 12,
    "width_clearance_m": 0.30,
}


class TestCheckHeightConstraints:
    def test_low_bridge_red(self):
        tags = {101: {"maxheight": 3.5, "name": "Low Bridge", "bridge": "yes"}}
        locations = {101: (51.0, -0.1)}
        result = _check_height_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"
        assert result[0]["constraint_type"] == "height"

    def test_tight_bridge_amber(self):
        tags = {101: {"maxheight": 4.3, "name": "Tight Bridge", "bridge": "yes"}}
        locations = {101: (51.0, -0.1)}
        result = _check_height_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "AMBER"

    def test_high_bridge_no_constraint(self):
        tags = {101: {"maxheight": 5.5, "name": "High Bridge"}}
        locations = {101: (51.0, -0.1)}
        result = _check_height_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 0

    def test_no_maxheight_tag(self):
        tags = {101: {"name": "Normal Road"}}
        locations = {101: (51.0, -0.1)}
        result = _check_height_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 0

    def test_tunnel_flagged(self):
        tags = {101: {"maxheight": 3.8, "name": "Tunnel", "tunnel": "yes"}}
        locations = {101: (51.0, -0.1)}
        result = _check_height_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 1
        assert "tunnel" in result[0]["description"].lower()


class TestCheckWeightConstraints:
    def test_weight_exceeded_red(self):
        tags = {101: {"maxweight": 7.5, "name": "Weight Limit Road"}}
        locations = {101: (51.0, -0.1)}
        result = _check_weight_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"

    def test_weight_close_amber(self):
        """Vehicle weight > 90% of limit → AMBER."""
        # 18t vehicle, 19t limit → 18/19 = 94.7% > 90%
        tags = {101: {"maxweight": 19.0, "name": "Road"}}
        locations = {101: (51.0, -0.1)}
        result = _check_weight_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "AMBER"

    def test_weight_ok_no_constraint(self):
        tags = {101: {"maxweight": 44.0, "name": "Motorway"}}
        locations = {101: (51.0, -0.1)}
        result = _check_weight_constraints(tags, SAMPLE_VEHICLE, locations)
        assert len(result) == 0


class TestCheckWidthConstraints:
    def test_narrow_road_red(self):
        corridor = {
            "effective_min_width_m": 2.5,
            "parking_deduction_m": 0.0,
            "pinch_points": [{"location": [530000, 180000], "width_m": 2.5}],
        }
        result = _check_width_constraints(corridor, SAMPLE_VEHICLE)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"

    def test_tight_road_amber(self):
        corridor = {
            "effective_min_width_m": 3.4,
            "parking_deduction_m": 0.0,
            "pinch_points": [],
        }
        result = _check_width_constraints(corridor, SAMPLE_VEHICLE)
        assert len(result) == 1
        assert result[0]["severity"] == "AMBER"

    def test_wide_road_no_constraint(self):
        corridor = {
            "effective_min_width_m": 6.0,
            "parking_deduction_m": 0.0,
            "pinch_points": [],
        }
        result = _check_width_constraints(corridor, SAMPLE_VEHICLE)
        assert len(result) == 0

    def test_no_corridor_data(self):
        result = _check_width_constraints(None, SAMPLE_VEHICLE)
        assert len(result) == 0

    def test_corridor_error(self):
        result = _check_width_constraints({"error": "No data"}, SAMPLE_VEHICLE)
        assert len(result) == 0

    def test_parking_deduction_noted(self):
        corridor = {
            "effective_min_width_m": 2.8,
            "parking_deduction_m": 2.0,
            "pinch_points": [],
        }
        result = _check_width_constraints(corridor, SAMPLE_VEHICLE)
        assert len(result) == 1
        assert "parking" in result[0]["description"].lower()


class TestCheckGradientConstraints:
    def test_steep_gradient_red(self):
        gradient = {"max_gradient_pct": 15.0, "mean_gradient_pct": 10.0, "samples": []}
        result = _check_gradient_constraints(gradient, SAMPLE_VEHICLE)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"

    def test_moderate_gradient_amber(self):
        gradient = {"max_gradient_pct": 9.0, "mean_gradient_pct": 6.0, "samples": []}
        result = _check_gradient_constraints(gradient, SAMPLE_VEHICLE)
        assert len(result) == 1
        assert result[0]["severity"] == "AMBER"

    def test_flat_no_constraint(self):
        gradient = {"max_gradient_pct": 3.0, "mean_gradient_pct": 1.5, "samples": []}
        result = _check_gradient_constraints(gradient, SAMPLE_VEHICLE)
        assert len(result) == 0

    def test_no_gradient_data(self):
        result = _check_gradient_constraints(None, SAMPLE_VEHICLE)
        assert len(result) == 0

    def test_gradient_error(self):
        result = _check_gradient_constraints({"error": "No LiDAR"}, SAMPLE_VEHICLE)
        assert len(result) == 0


class TestCheckAccessConstraints:
    def test_hgv_no_red(self):
        tags = {101: {"hgv": "no", "name": "Residential St"}}
        locations = {101: (51.0, -0.1)}
        result = _check_access_constraints(tags, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"
        assert result[0]["constraint_type"] == "access"

    def test_motor_vehicle_no_red(self):
        tags = {101: {"motor_vehicle": "no", "name": "Pedestrian Zone"}}
        locations = {101: (51.0, -0.1)}
        result = _check_access_constraints(tags, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "RED"

    def test_private_access_amber(self):
        tags = {101: {"access": "private", "name": "Private Lane"}}
        locations = {101: (51.0, -0.1)}
        result = _check_access_constraints(tags, locations)
        assert len(result) == 1
        assert result[0]["severity"] == "AMBER"

    def test_normal_road_no_constraint(self):
        tags = {101: {"highway": "tertiary", "name": "Normal Road"}}
        locations = {101: (51.0, -0.1)}
        result = _check_access_constraints(tags, locations)
        assert len(result) == 0


class TestScanLegConstraints:
    def test_empty_inputs(self):
        result = scan_leg_constraints(
            enriched_tags={},
            edge_locations={},
            vehicle=SAMPLE_VEHICLE,
        )
        assert result == []

    def test_multiple_constraints_sorted_by_severity(self):
        tags = {
            101: {"maxheight": 3.5, "name": "Low Bridge", "bridge": "yes"},
            102: {"access": "private", "name": "Private Rd"},
        }
        locations = {101: (51.0, -0.1), 102: (51.01, -0.11)}
        result = scan_leg_constraints(
            enriched_tags=tags,
            edge_locations=locations,
            vehicle=SAMPLE_VEHICLE,
        )
        assert len(result) >= 2
        # RED constraints should come first
        severities = [c["severity"] for c in result]
        assert severities == sorted(severities, key=lambda s: {"RED": 0, "AMBER": 1, "GREEN": 2}[s])

    def test_combines_all_constraint_types(self):
        tags = {
            101: {"maxheight": 3.5, "name": "Bridge", "bridge": "yes"},
            102: {"maxweight": 7.5, "name": "Weight Limit"},
            103: {"hgv": "no", "name": "HGV Ban"},
        }
        locations = {101: (51.0, -0.1), 102: (51.01, -0.11), 103: (51.02, -0.12)}
        corridor = {"effective_min_width_m": 2.5, "parking_deduction_m": 0.0, "pinch_points": []}
        gradient = {"max_gradient_pct": 15.0, "mean_gradient_pct": 10.0, "samples": []}

        result = scan_leg_constraints(
            enriched_tags=tags,
            edge_locations=locations,
            vehicle=SAMPLE_VEHICLE,
            corridor_result=corridor,
            gradient_result=gradient,
        )
        types = {c["constraint_type"] for c in result}
        assert "height" in types
        assert "weight" in types
        assert "access" in types
        assert "width" in types
        assert "gradient" in types
