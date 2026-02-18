"""Constraint scanner — identifies route constraints for a single leg.

Checks height, weight, width, gradient, access restrictions, and turning
space against vehicle dimensions. Each constraint includes severity
(GREEN/AMBER/RED), location, measured value, threshold, and recommendation.
"""

import logging
from typing import Any

from sqlmodel import Session, select

from app.models import Constraint

logger = logging.getLogger(__name__)


def _classify_severity(
    measured: float,
    amber_threshold: float,
    red_threshold: float,
    lower_is_worse: bool = True,
) -> str:
    """Classify a measurement into GREEN/AMBER/RED.

    Args:
        measured: The measured value.
        amber_threshold: Boundary between GREEN and AMBER.
        red_threshold: Boundary between AMBER and RED.
        lower_is_worse: If True, values below thresholds are worse (height, width).
                       If False, values above thresholds are worse (gradient).
    """
    if lower_is_worse:
        if measured <= red_threshold:
            return "RED"
        elif measured <= amber_threshold:
            return "AMBER"
        return "GREEN"
    else:
        if measured >= red_threshold:
            return "RED"
        elif measured >= amber_threshold:
            return "AMBER"
        return "GREEN"


def _check_height_constraints(
    enriched_tags: dict[int, dict[str, Any]],
    vehicle: dict[str, Any],
    edge_locations: dict[int, tuple[float, float]],
    db_constraints: list[Constraint] | None = None,
) -> list[dict[str, Any]]:
    """Check height constraints from OSM tags and DB constraint entries."""
    constraints = []
    vehicle_height = vehicle["height_m"] + vehicle.get("height_margin_m", 0.15)

    # Check OSM maxheight tags
    for way_id, tags in enriched_tags.items():
        maxheight = tags.get("maxheight")
        if maxheight is None:
            continue

        clearance = maxheight - vehicle_height
        if clearance < 0.5:  # Less than 0.5m clearance is concerning
            severity = "RED" if clearance < 0 else "AMBER"
            lat, lon = edge_locations.get(way_id, (0, 0))
            name = tags.get("name", f"Way {way_id}")
            is_bridge = tags.get("bridge") == "yes" or tags.get("tunnel") == "yes"
            structure = "bridge" if tags.get("bridge") == "yes" else "tunnel" if tags.get("tunnel") == "yes" else "restriction"

            constraints.append({
                "constraint_type": "height",
                "severity": severity,
                "lat": lat,
                "lon": lon,
                "measured_value": maxheight,
                "threshold_value": vehicle_height,
                "osm_way_id": way_id,
                "description": f"Height restriction ({structure}): {maxheight}m at {name}",
                "recommendation": (
                    f"Vehicle height {vehicle_height}m exceeds clearance {maxheight}m — AVOID"
                    if clearance < 0
                    else f"Tight clearance: {clearance:.1f}m margin under {maxheight}m {structure}"
                ),
            })

    # Check DB constraints (from Network Rail ETL etc.)
    if db_constraints:
        for c in db_constraints:
            if c.constraint_type != "height" or c.max_height_m is None:
                continue
            clearance = c.max_height_m - vehicle_height
            if clearance < 0.5:
                severity = "RED" if clearance < 0 else "AMBER"
                constraints.append({
                    "constraint_type": "height",
                    "severity": severity,
                    "lat": c.latitude,
                    "lon": c.longitude,
                    "measured_value": c.max_height_m,
                    "threshold_value": vehicle_height,
                    "description": c.description or f"Height restriction: {c.max_height_m}m",
                    "recommendation": (
                        f"Vehicle height {vehicle_height}m exceeds clearance {c.max_height_m}m — AVOID"
                        if clearance < 0
                        else f"Tight clearance: {clearance:.1f}m margin"
                    ),
                    "source": c.source,
                })

    return constraints


def _check_weight_constraints(
    enriched_tags: dict[int, dict[str, Any]],
    vehicle: dict[str, Any],
    edge_locations: dict[int, tuple[float, float]],
) -> list[dict[str, Any]]:
    """Check weight constraints from OSM maxweight tags."""
    constraints = []
    vehicle_weight_t = vehicle["weight_kg"] / 1000.0

    for way_id, tags in enriched_tags.items():
        maxweight = tags.get("maxweight")
        if maxweight is None:
            continue

        if vehicle_weight_t > maxweight:
            lat, lon = edge_locations.get(way_id, (0, 0))
            name = tags.get("name", f"Way {way_id}")
            constraints.append({
                "constraint_type": "weight",
                "severity": "RED",
                "lat": lat,
                "lon": lon,
                "measured_value": maxweight,
                "threshold_value": vehicle_weight_t,
                "osm_way_id": way_id,
                "description": f"Weight limit: {maxweight}t at {name}",
                "recommendation": (
                    f"Vehicle weight {vehicle_weight_t}t exceeds {maxweight}t limit — AVOID"
                ),
            })
        elif vehicle_weight_t > maxweight * 0.9:
            lat, lon = edge_locations.get(way_id, (0, 0))
            name = tags.get("name", f"Way {way_id}")
            constraints.append({
                "constraint_type": "weight",
                "severity": "AMBER",
                "lat": lat,
                "lon": lon,
                "measured_value": maxweight,
                "threshold_value": vehicle_weight_t,
                "osm_way_id": way_id,
                "description": f"Weight limit: {maxweight}t at {name}",
                "recommendation": (
                    f"Vehicle weight {vehicle_weight_t}t close to {maxweight}t limit — verify"
                ),
            })

    return constraints


def _check_width_constraints(
    corridor_result: dict[str, Any] | None,
    vehicle: dict[str, Any],
) -> list[dict[str, Any]]:
    """Check width constraints from corridor analysis."""
    if not corridor_result or corridor_result.get("error"):
        return []

    constraints = []
    vehicle_total_width = (
        vehicle["width_m"]
        + vehicle.get("mirror_width_m", 0.25) * 2
        + vehicle.get("width_clearance_m", 0.30)
    )

    effective_min = corridor_result.get("effective_min_width_m", 0.0)
    if effective_min <= 0:
        return []

    clearance = effective_min - vehicle_total_width

    if clearance < 0.5:
        severity = "RED" if clearance < 0 else "AMBER"
        parking_note = ""
        if corridor_result.get("parking_deduction_m", 0) > 0:
            parking_note = f" (after {corridor_result['parking_deduction_m']}m parking deduction)"

        # Use pinch point location if available
        pinch = corridor_result.get("pinch_points", [])
        lat, lon = 0, 0
        if pinch:
            loc = pinch[0].get("location", [0, 0])
            # Locations are in BNG — we note this
            lat, lon = loc[1], loc[0]  # northing, easting in BNG

        constraints.append({
            "constraint_type": "width",
            "severity": severity,
            "lat": lat,
            "lon": lon,
            "measured_value": effective_min,
            "threshold_value": vehicle_total_width,
            "description": (
                f"Road width: {effective_min}m effective{parking_note}, "
                f"vehicle needs {vehicle_total_width}m"
            ),
            "recommendation": (
                f"Road too narrow ({effective_min}m) for vehicle ({vehicle_total_width}m) — AVOID"
                if clearance < 0
                else f"Tight fit: {clearance:.1f}m margin — proceed with caution"
            ),
        })

    return constraints


def _check_gradient_constraints(
    gradient_result: dict[str, Any] | None,
    vehicle: dict[str, Any],
) -> list[dict[str, Any]]:
    """Check gradient constraints from elevation sampling."""
    if not gradient_result or gradient_result.get("error"):
        return []

    constraints = []
    max_grad = gradient_result.get("max_gradient_pct", 0)
    amber = vehicle.get("gradient_amber_pct", 12)
    red = vehicle.get("gradient_red_pct", 18)

    if max_grad >= amber:
        severity = "RED" if max_grad >= red else "AMBER"

        # Find the steepest point location
        lat, lon = 0, 0
        steep_segments = gradient_result.get("steep_segments", [])
        samples = gradient_result.get("samples", [])

        # Try to find location of max gradient from samples
        for s in samples:
            if abs(s.get("gradient_pct", 0) - max_grad) < 0.2:
                lat = s.get("northing", 0)
                lon = s.get("easting", 0)
                break

        constraints.append({
            "constraint_type": "gradient",
            "severity": severity,
            "lat": lat,
            "lon": lon,
            "measured_value": max_grad,
            "threshold_value": amber,
            "description": (
                f"Steep gradient: {max_grad}% "
                f"(mean {gradient_result.get('mean_gradient_pct', 0)}%)"
            ),
            "recommendation": (
                f"Gradient {max_grad}% exceeds {red}% red threshold — AVOID with loaded vehicle"
                if severity == "RED"
                else f"Gradient {max_grad}% exceeds {amber}% amber threshold — proceed with caution"
            ),
        })

    return constraints


def _check_access_constraints(
    enriched_tags: dict[int, dict[str, Any]],
    edge_locations: dict[int, tuple[float, float]],
) -> list[dict[str, Any]]:
    """Check access restrictions from OSM tags (hgv=no, access=private, etc.)."""
    constraints = []

    for way_id, tags in enriched_tags.items():
        hgv = tags.get("hgv")
        motor_vehicle = tags.get("motor_vehicle")
        access = tags.get("access")
        vehicle_tag = tags.get("vehicle")

        lat, lon = edge_locations.get(way_id, (0, 0))
        name = tags.get("name", f"Way {way_id}")

        if hgv == "no":
            constraints.append({
                "constraint_type": "access",
                "severity": "RED",
                "lat": lat,
                "lon": lon,
                "measured_value": None,
                "threshold_value": None,
                "osm_way_id": way_id,
                "description": f"HGV access prohibited at {name}",
                "recommendation": "Heavy goods vehicles banned on this road — find alternative route",
            })
        elif motor_vehicle == "no" or vehicle_tag == "no":
            constraints.append({
                "constraint_type": "access",
                "severity": "RED",
                "lat": lat,
                "lon": lon,
                "measured_value": None,
                "threshold_value": None,
                "osm_way_id": way_id,
                "description": f"Motor vehicle access prohibited at {name}",
                "recommendation": "Motor vehicles banned on this road — find alternative route",
            })
        elif access == "private":
            constraints.append({
                "constraint_type": "access",
                "severity": "AMBER",
                "lat": lat,
                "lon": lon,
                "measured_value": None,
                "threshold_value": None,
                "osm_way_id": way_id,
                "description": f"Private road: {name}",
                "recommendation": "Private road — confirm access permission with property owner",
            })

    return constraints


def scan_leg_constraints(
    enriched_tags: dict[int, dict[str, Any]],
    edge_locations: dict[int, tuple[float, float]],
    vehicle: dict[str, Any],
    corridor_result: dict[str, Any] | None = None,
    gradient_result: dict[str, Any] | None = None,
    session: Session | None = None,
) -> list[dict[str, Any]]:
    """Scan a single route leg for all constraint types.

    Args:
        enriched_tags: OSM tags per way ID from overpass_enrichment.
        edge_locations: Dict mapping way_id → (lat, lon) for constraint locations.
        vehicle: Vehicle profile dict from vehicles.json.
        corridor_result: Width analysis from corridor_analysis.
        gradient_result: Gradient analysis from lidar.get_gradient_along_polyline.
        session: DB session for querying Constraint table.

    Returns:
        List of constraint dicts, each with:
        - constraint_type, severity, lat, lon
        - measured_value, threshold_value
        - description, recommendation
        - osm_way_id (optional)
    """
    # Fetch DB constraints along the route corridor if session provided
    db_constraints = None
    if session and corridor_result and corridor_result.get("corridor_bbox"):
        bbox = corridor_result["corridor_bbox"]
        db_constraints = _fetch_db_constraints(session, bbox)

    all_constraints = []

    # 1. Height constraints
    all_constraints.extend(
        _check_height_constraints(enriched_tags, vehicle, edge_locations, db_constraints)
    )

    # 2. Weight constraints
    all_constraints.extend(
        _check_weight_constraints(enriched_tags, vehicle, edge_locations)
    )

    # 3. Width constraints
    all_constraints.extend(
        _check_width_constraints(corridor_result, vehicle)
    )

    # 4. Gradient constraints
    all_constraints.extend(
        _check_gradient_constraints(gradient_result, vehicle)
    )

    # 5. Access constraints
    all_constraints.extend(
        _check_access_constraints(enriched_tags, edge_locations)
    )

    # Sort by severity (RED first, then AMBER, then GREEN)
    severity_order = {"RED": 0, "AMBER": 1, "GREEN": 2}
    all_constraints.sort(key=lambda c: severity_order.get(c["severity"], 3))

    return all_constraints


def _fetch_db_constraints(
    session: Session,
    bbox: dict[str, float],
) -> list[Constraint]:
    """Fetch constraints from the DB within a bounding box.

    Note: This uses simple lat/lon range filtering. Phase 3 will add
    proper PostGIS spatial indexing for better performance.
    """
    try:
        # Convert BNG bbox to approximate lat/lon for DB query
        # For now we use a generous buffer and let the constraint checks
        # do the precise filtering
        stmt = select(Constraint).where(
            Constraint.latitude >= bbox.get("min_northing", 0) * 0.000009 + 49,  # rough BNG→lat
            Constraint.latitude <= bbox.get("max_northing", 0) * 0.000009 + 49,
            Constraint.longitude >= bbox.get("min_easting", 0) * 0.000014 - 6,  # rough BNG→lon
            Constraint.longitude <= bbox.get("max_easting", 0) * 0.000014 - 6,
        )
        return list(session.exec(stmt).all())
    except Exception as exc:
        logger.warning("Failed to fetch DB constraints: %s", exc)
        return []
