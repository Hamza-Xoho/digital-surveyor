"""Constraint scanner — identifies route constraints for a single leg.

BIG PICTURE:
In the route planning pipeline, each leg of a multi-stop route needs to be
checked for physical obstacles that could block or endanger a specific vehicle.
This module is the "constraint detector" — it takes enriched OSM data, corridor
width measurements, and gradient data, then produces a list of constraint dicts
(each with a severity of GREEN/AMBER/RED).

These constraints feed into scoring.score_route_leg() which aggregates them
into an overall per-leg rating.  The route planner then uses the leg ratings
to decide if alternative routes are needed.

The 5 constraint types checked are:
  1. Height  — low bridges, tunnels with height restrictions (from OSM + DB)
  2. Weight  — roads with posted weight limits (from OSM maxweight tags)
  3. Width   — narrow road sections (from corridor_analysis measurements)
  4. Gradient — steep slopes that heavy vehicles can't safely climb (from LiDAR)
  5. Access  — legal restrictions like "HGV prohibited" or "private road" (from OSM)

Data sources:
  - enriched_tags: OSM tags fetched by overpass_enrichment.py for each way along
    the route (contains maxheight, maxweight, hgv, access, parking tags, etc.)
  - corridor_result: road width measurements from corridor_analysis.py
  - gradient_result: slope data from lidar.py elevation sampling
  - DB constraints: pre-loaded constraint records from ETL pipelines
    (e.g. Network Rail bridge heights from network_rail_bridges.py)
"""

import logging
from typing import Any

from sqlmodel import Session, select

# Constraint is the SQLModel table for pre-loaded physical constraints
# (e.g. bridge heights from Network Rail data, loaded by the ETL pipeline).
from app.models import Constraint

logger = logging.getLogger(__name__)


def _classify_severity(
    measured: float,
    amber_threshold: float,
    red_threshold: float,
    lower_is_worse: bool = True,
) -> str:
    """Classify a measurement into GREEN/AMBER/RED using two thresholds.

    This is a generic helper used by the constraint checks below.  The two
    thresholds divide the measurement space into three zones:
      - GREEN: comfortably within limits
      - AMBER: close to limits, proceed with caution
      - RED:   exceeds limits, vehicle cannot proceed safely

    Args:
        measured:        The actual measured value (e.g. bridge height in metres).
        amber_threshold: The boundary between GREEN and AMBER.
        red_threshold:   The boundary between AMBER and RED.
        lower_is_worse:  If True, SMALLER values are worse (height, width —
                         a low bridge is dangerous).
                         If False, LARGER values are worse (gradient —
                         a steep slope is dangerous).
    """
    if lower_is_worse:
        # For height/width: low values are bad (e.g. bridge too low for vehicle)
        if measured <= red_threshold:
            return "RED"
        elif measured <= amber_threshold:
            return "AMBER"
        return "GREEN"
    else:
        # For gradient: high values are bad (e.g. slope too steep for HGV)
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
    """Check height constraints from OSM tags and pre-loaded DB records.

    BIG PICTURE: Low bridges are the #1 cause of bridge strikes in the UK.
    This check compares every maxheight tag along the route against the
    vehicle's total height (body + any roof-mounted equipment + safety margin).

    Two data sources are checked:
      1. OSM maxheight tags — community-maintained, covers most bridges
      2. DB Constraint table — from Network Rail ETL, has precise survey data
         for rail overbridges (typically more accurate than OSM)

    A clearance under 0.5m triggers a warning (AMBER); negative clearance
    means the vehicle physically cannot fit (RED).
    """
    constraints = []
    # Total vehicle height includes a safety margin (default 0.15m = 15cm)
    # to account for vehicle bounce, uneven road surfaces, and measurement error
    vehicle_height = vehicle["height_m"] + vehicle.get("height_margin_m", 0.15)

    # ── Check 1: OSM maxheight tags ────────────────────────────────────
    # enriched_tags maps OSM way_id → dict of all tags for that way.
    # The "maxheight" tag is a float in metres (e.g. 4.2 for a 4.2m bridge).
    for way_id, tags in enriched_tags.items():
        maxheight = tags.get("maxheight")
        if maxheight is None:
            continue

        # How much room between the vehicle roof and the restriction
        clearance = maxheight - vehicle_height
        if clearance < 0.5:  # Less than 0.5m clearance triggers a warning
            severity = "RED" if clearance < 0 else "AMBER"

            # Get the geographic location of this constraint for map display
            lat, lon = edge_locations.get(way_id, (0, 0))
            name = tags.get("name", f"Way {way_id}")

            # Determine the type of structure (bridge vs tunnel vs generic)
            # for a more helpful recommendation message
            is_bridge = tags.get("bridge") == "yes" or tags.get("tunnel") == "yes"
            structure = "bridge" if tags.get("bridge") == "yes" else "tunnel" if tags.get("tunnel") == "yes" else "restriction"

            constraints.append({
                "constraint_type": "height",
                "severity": severity,
                "lat": lat,
                "lon": lon,
                "measured_value": maxheight,       # The bridge/tunnel height in metres
                "threshold_value": vehicle_height,  # The vehicle height + margin
                "osm_way_id": way_id,
                "description": f"Height restriction ({structure}): {maxheight}m at {name}",
                "recommendation": (
                    f"Vehicle height {vehicle_height}m exceeds clearance {maxheight}m — AVOID"
                    if clearance < 0
                    else f"Tight clearance: {clearance:.1f}m margin under {maxheight}m {structure}"
                ),
            })

    # ── Check 2: Database constraints (from Network Rail ETL, etc.) ────
    # These are pre-loaded by the ETL pipeline (etl/network_rail_bridges.py)
    # and stored in the Constraint table.  They often have more precise
    # measurements than OSM because they come from official survey data.
    if db_constraints:
        for c in db_constraints:
            # Only process height-type constraints from the DB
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
                    "source": c.source,  # e.g. "network_rail" for provenance tracking
                })

    return constraints


def _check_weight_constraints(
    enriched_tags: dict[int, dict[str, Any]],
    vehicle: dict[str, Any],
    edge_locations: dict[int, tuple[float, float]],
) -> list[dict[str, Any]]:
    """Check weight constraints from OSM maxweight tags.

    BIG PICTURE: Many UK roads — especially those crossing older bridges or
    passing through residential areas — have posted weight limits (typically
    7.5t or 18t).  A fully loaded lorry exceeding the limit risks structural
    damage to the road/bridge and a significant fine.

    The maxweight tag is in tonnes.  We compare against the vehicle's gross
    weight (weight_kg / 1000).  A vehicle within 90% of the limit gets an
    AMBER warning (it might exceed the limit when fully loaded).
    """
    constraints = []
    # Convert vehicle weight from kg to tonnes for comparison with OSM tags
    vehicle_weight_t = vehicle["weight_kg"] / 1000.0

    for way_id, tags in enriched_tags.items():
        maxweight = tags.get("maxweight")
        if maxweight is None:
            continue

        if vehicle_weight_t > maxweight:
            # Vehicle exceeds the weight limit — RED (cannot proceed)
            lat, lon = edge_locations.get(way_id, (0, 0))
            name = tags.get("name", f"Way {way_id}")
            constraints.append({
                "constraint_type": "weight",
                "severity": "RED",
                "lat": lat,
                "lon": lon,
                "measured_value": maxweight,         # Posted limit in tonnes
                "threshold_value": vehicle_weight_t, # Vehicle weight in tonnes
                "osm_way_id": way_id,
                "description": f"Weight limit: {maxweight}t at {name}",
                "recommendation": (
                    f"Vehicle weight {vehicle_weight_t}t exceeds {maxweight}t limit — AVOID"
                ),
            })
        elif vehicle_weight_t > maxweight * 0.9:
            # Vehicle is within 90% of the limit — AMBER (marginal, could
            # exceed when fully loaded or with additional crew/equipment)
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
    """Check width constraints from corridor analysis measurements.

    BIG PICTURE: This compares the measured road width (from OS MasterMap
    line features analysed by corridor_analysis.py) against the vehicle's
    total width.  "Total width" includes the body width + side mirrors on
    both sides + a safety clearance margin.

    The "effective_min_width_m" already accounts for parking deductions
    (if cars are parked on one or both sides, the usable road is narrower).
    """
    if not corridor_result or corridor_result.get("error"):
        return []

    constraints = []
    # Total vehicle width = body + mirrors (both sides) + safety clearance
    # Example: 2.5m body + 0.25m×2 mirrors + 0.30m clearance = 3.30m total
    vehicle_total_width = (
        vehicle["width_m"]
        + vehicle.get("mirror_width_m", 0.25) * 2   # Mirror extends on EACH side
        + vehicle.get("width_clearance_m", 0.30)     # Safety margin for passing
    )

    # effective_min_width_m is the narrowest usable road width after
    # subtracting any parking lane deductions
    effective_min = corridor_result.get("effective_min_width_m", 0.0)
    if effective_min <= 0:
        return []

    clearance = effective_min - vehicle_total_width

    if clearance < 0.5:
        severity = "RED" if clearance < 0 else "AMBER"

        # Note if parking deductions were applied (helps the user understand
        # why the effective width is less than the measured road width)
        parking_note = ""
        if corridor_result.get("parking_deduction_m", 0) > 0:
            parking_note = f" (after {corridor_result['parking_deduction_m']}m parking deduction)"

        # Use pinch point location for map display if available.
        # Pinch points are the narrowest spots identified during width analysis.
        pinch = corridor_result.get("pinch_points", [])
        lat, lon = 0, 0
        if pinch:
            loc = pinch[0].get("location", [0, 0])
            # Note: these locations are in BNG (British National Grid) coordinates,
            # not WGS84 lat/lon — the frontend handles the conversion for map display
            lat, lon = loc[1], loc[0]  # [northing, easting] → (lat-like, lon-like)

        constraints.append({
            "constraint_type": "width",
            "severity": severity,
            "lat": lat,
            "lon": lon,
            "measured_value": effective_min,       # Usable road width in metres
            "threshold_value": vehicle_total_width, # Vehicle needs this much space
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
    """Check gradient constraints from elevation sampling data.

    BIG PICTURE: Steep roads are dangerous for heavy vehicles — they reduce
    braking efficiency, increase risk of rollback on starts, and can cause
    cargo to shift.  Different vehicle classes have different gradient
    tolerances (a Transit van handles hills much better than a 26t rigid).

    The gradient thresholds are stored in the vehicle profile dict
    (gradient_amber_pct and gradient_red_pct).  Defaults are 12% for AMBER
    and 18% for RED, but lighter vehicles may have higher thresholds.
    """
    if not gradient_result or gradient_result.get("error"):
        return []

    constraints = []
    # max_gradient_pct is the steepest slope found along the approach route
    max_grad = gradient_result.get("max_gradient_pct", 0)

    # Vehicle-specific gradient thresholds (from vehicles.json)
    amber = vehicle.get("gradient_amber_pct", 12)  # Default: 12% slope
    red = vehicle.get("gradient_red_pct", 18)       # Default: 18% slope

    if max_grad >= amber:
        severity = "RED" if max_grad >= red else "AMBER"

        # Try to find the geographic location of the steepest point
        # so it can be shown on the map
        lat, lon = 0, 0
        steep_segments = gradient_result.get("steep_segments", [])
        samples = gradient_result.get("samples", [])

        # Search through elevation samples to find the one matching
        # the max gradient (within 0.2% tolerance for float comparison)
        for s in samples:
            if abs(s.get("gradient_pct", 0) - max_grad) < 0.2:
                # Note: these are in BNG (northing/easting), not WGS84
                lat = s.get("northing", 0)
                lon = s.get("easting", 0)
                break

        constraints.append({
            "constraint_type": "gradient",
            "severity": severity,
            "lat": lat,
            "lon": lon,
            "measured_value": max_grad,  # Steepest slope as percentage
            "threshold_value": amber,    # Vehicle's AMBER threshold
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
    """Check legal access restrictions from OSM tags.

    BIG PICTURE: OSM ways can have access restriction tags that indicate
    certain vehicle types are prohibited.  The main ones we check:

      - hgv=no         → Heavy Goods Vehicles are banned (RED for HGVs)
      - motor_vehicle=no → No motor vehicles at all (RED for everything)
      - vehicle=no      → Same as motor_vehicle=no
      - access=private  → Private road, may need permission (AMBER)

    These are legal restrictions (signposted), not physical ones.  A vehicle
    CAN physically drive down a "hgv=no" road, but it's illegal to do so
    and could result in fines.
    """
    constraints = []

    for way_id, tags in enriched_tags.items():
        # Extract the various access restriction tags from OSM
        hgv = tags.get("hgv")                 # HGV-specific restriction
        motor_vehicle = tags.get("motor_vehicle")  # General motor vehicle restriction
        access = tags.get("access")            # General access restriction
        vehicle_tag = tags.get("vehicle")      # Vehicle restriction

        lat, lon = edge_locations.get(way_id, (0, 0))
        name = tags.get("name", f"Way {way_id}")

        if hgv == "no":
            # HGV ban — RED severity (definitely cannot use this road with a lorry)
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
            # Complete motor vehicle ban — RED (pedestrian zone, cycle path, etc.)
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
            # Private road — AMBER (access may be possible with permission,
            # common for farm tracks and estate roads in rural UK)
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
    """Scan a single route leg for ALL constraint types.

    BIG PICTURE: This is the main entry point for constraint detection.
    Called by the route planning pipeline for each leg of a multi-stop route.
    It runs all 5 constraint checks and returns a combined, severity-sorted
    list of constraints that feeds into scoring.score_route_leg().

    Args:
        enriched_tags:   OSM tags per way ID from overpass_enrichment — contains
                         maxheight, maxweight, hgv, access, parking tags, etc.
        edge_locations:  Dict mapping each OSM way_id → (lat, lon) for displaying
                         constraint markers on the map.
        vehicle:         Vehicle profile dict from vehicles.json — contains
                         height_m, weight_kg, width_m, mirror_width_m, etc.
        corridor_result: Width analysis from corridor_analysis.analyse_corridor_width().
        gradient_result: Gradient data from lidar.get_gradient_along_polyline().
        session:         Optional DB session for querying pre-loaded Constraint records
                         (from Network Rail ETL, etc.).

    Returns:
        List of constraint dicts, sorted by severity (RED first, then AMBER,
        then GREEN).  Each dict has:
        - constraint_type: "height" | "weight" | "width" | "gradient" | "access"
        - severity: "GREEN" | "AMBER" | "RED"
        - lat, lon: location for map marker
        - measured_value, threshold_value: the numbers behind the decision
        - description: human-readable summary
        - recommendation: actionable advice
        - osm_way_id (optional): which OSM way triggered this constraint
    """
    # ── Fetch pre-loaded constraints from the DB ───────────────────────
    # These come from ETL pipelines (e.g. Network Rail bridge data) and
    # are stored in the Constraint table.  We query using the corridor
    # bounding box to find nearby constraints.
    db_constraints = None
    if session and corridor_result and corridor_result.get("corridor_bbox"):
        bbox = corridor_result["corridor_bbox"]
        db_constraints = _fetch_db_constraints(session, bbox)

    all_constraints = []

    # ── Run all 5 constraint checks ────────────────────────────────────
    # Each returns a (possibly empty) list of constraint dicts.

    # 1. Height: low bridges, tunnels (from OSM + DB)
    all_constraints.extend(
        _check_height_constraints(enriched_tags, vehicle, edge_locations, db_constraints)
    )

    # 2. Weight: roads with posted weight limits (from OSM)
    all_constraints.extend(
        _check_weight_constraints(enriched_tags, vehicle, edge_locations)
    )

    # 3. Width: narrow road sections (from corridor analysis)
    all_constraints.extend(
        _check_width_constraints(corridor_result, vehicle)
    )

    # 4. Gradient: steep slopes (from LiDAR/elevation data)
    all_constraints.extend(
        _check_gradient_constraints(gradient_result, vehicle)
    )

    # 5. Access: legal restrictions like HGV bans, private roads (from OSM)
    all_constraints.extend(
        _check_access_constraints(enriched_tags, edge_locations)
    )

    # ── Sort by severity so RED constraints appear first ───────────────
    # This makes it easy for the UI to highlight the most critical issues
    severity_order = {"RED": 0, "AMBER": 1, "GREEN": 2}
    all_constraints.sort(key=lambda c: severity_order.get(c["severity"], 3))

    return all_constraints


def _fetch_db_constraints(
    session: Session,
    bbox: dict[str, float],
) -> list[Constraint]:
    """Fetch pre-loaded constraints from the DB within a bounding box.

    BIG PICTURE: The ETL pipelines (etl/network_rail_bridges.py, etc.) load
    constraint data (bridge heights, weight limits) into the Constraint table.
    This function queries that table to find constraints near the route corridor.

    Note: Currently uses a rough BNG→lat/lon approximation for the bounding
    box query.  The conversion factors (0.000009, 0.000014) are linear
    approximations that work for mainland UK but aren't precise — Phase 3
    will replace this with proper PostGIS spatial indexing using ST_Within().
    """
    try:
        # Approximate BNG (easting/northing in metres) to lat/lon conversion.
        # These magic numbers are rough linear transforms for the UK:
        #   latitude  ≈ northing × 0.000009 + 49°
        #   longitude ≈ easting  × 0.000014 - 6°
        # Accurate enough for a bounding box query (±100m) but not for
        # precision work.
        stmt = select(Constraint).where(
            Constraint.latitude >= bbox.get("min_northing", 0) * 0.000009 + 49,
            Constraint.latitude <= bbox.get("max_northing", 0) * 0.000009 + 49,
            Constraint.longitude >= bbox.get("min_easting", 0) * 0.000014 - 6,
            Constraint.longitude <= bbox.get("max_easting", 0) * 0.000014 - 6,
        )
        return list(session.exec(stmt).all())
    except Exception as exc:
        # Non-fatal: if we can't query DB constraints, we still have
        # OSM-based checks.  Log and continue.
        logger.warning("Failed to fetch DB constraints: %s", exc)
        return []
