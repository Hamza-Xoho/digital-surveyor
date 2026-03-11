"""
Scoring engine — turns raw measurements into Green / Amber / Red ratings.

BIG PICTURE:
This module is the "judge" of the assessment pipeline.  Stages 1-6 of the
pipeline gather raw evidence (road widths, gradients, turning space, route
restrictions).  This module takes that evidence and answers, per vehicle:
"Is it safe to send this vehicle to this address?"

Two scoring functions exist:
  1. score_vehicle_access() — used by the quick single-postcode assessment.
     Runs 4 checks (width, gradient, turning, route restrictions) and
     combines them into a single Green/Amber/Red verdict per vehicle.

  2. score_route_leg() — used by the route planning pipeline.
     Takes a list of constraint dicts discovered along a route leg and
     aggregates their severities into a per-leg rating.

The rating logic is deliberately conservative (worst-case wins):
  - If ANY check is RED → overall is RED   (vehicle cannot access safely)
  - If ANY check is AMBER → overall AMBER  (access possible with caution)
  - Only GREEN if ALL checks pass          (access is clear)
"""

import logging
from typing import Any

# classify_gradient: converts a slope percentage into GREEN/AMBER/RED
# based on vehicle class (heavy trucks are more affected by steep hills)
from app.services.lidar import classify_gradient

# check_vehicle_width_fit: compares road width against vehicle width
# (including mirrors) and returns GREEN/AMBER/RED with clearance info
from app.services.width_analysis import check_vehicle_width_fit

logger = logging.getLogger(__name__)


def score_route_leg(
    vehicle: dict[str, Any],
    constraints: list[dict[str, Any]],
) -> dict[str, Any]:
    """Score a single route leg based on discovered physical constraints.

    BIG PICTURE: In the route planning pipeline, each leg of a multi-stop
    route is independently assessed for constraints (low bridges, narrow
    roads, weight limits, etc.).  This function aggregates those constraint
    severities into an overall leg rating using worst-case logic.

    Args:
        vehicle: Vehicle profile dict with keys like "name", "vehicle_class",
                 "width_m", "height_m", "weight_kg", etc.
        constraints: List of constraint dicts from constraint_scanner, each
                     having at least a "severity" (GREEN/AMBER/RED) and a
                     "constraint_type" (e.g. "low_bridge", "weight_limit").

    Returns:
        Dict with overall_rating, constraint counts, and a human-readable
        recommendation string.
    """
    # No constraints found → the route leg is clear for this vehicle
    if not constraints:
        return {
            "vehicle_name": vehicle.get("name", ""),
            "vehicle_class": vehicle.get("vehicle_class", ""),
            "overall_rating": "GREEN",
            "constraint_count": 0,
            "red_count": 0,
            "amber_count": 0,
            "green_count": 0,
            "constraints": [],
            "recommendation": f"No constraints found — clear for {vehicle.get('name', 'vehicle')}",
        }

    # Count constraints by severity — used for both the verdict and the
    # recommendation message.
    red_count = sum(1 for c in constraints if c.get("severity") == "RED")
    amber_count = sum(1 for c in constraints if c.get("severity") == "AMBER")
    green_count = sum(1 for c in constraints if c.get("severity") == "GREEN")

    # Worst-case logic: RED > AMBER > GREEN
    if red_count > 0:
        overall = "RED"
        # Collect unique constraint types that are RED for the recommendation
        # (e.g. "low_bridge, weight_limit") so the user knows WHAT to worry about
        red_types = list({c["constraint_type"] for c in constraints if c["severity"] == "RED"})
        recommendation = (
            f"{vehicle.get('name', 'Vehicle')} BLOCKED — "
            f"{red_count} critical constraint(s): {', '.join(red_types)}"
        )
    elif amber_count > 0:
        overall = "AMBER"
        amber_types = list({c["constraint_type"] for c in constraints if c["severity"] == "AMBER"})
        recommendation = (
            f"{vehicle.get('name', 'Vehicle')} access possible with caution — "
            f"{amber_count} warning(s): {', '.join(amber_types)}"
        )
    else:
        overall = "GREEN"
        recommendation = f"No constraints found — clear for {vehicle.get('name', 'vehicle')}"

    return {
        "vehicle_name": vehicle.get("name", ""),
        "vehicle_class": vehicle.get("vehicle_class", ""),
        "overall_rating": overall,
        "constraint_count": len(constraints),
        "red_count": red_count,
        "amber_count": amber_count,
        "green_count": green_count,
        "constraints": constraints,
        "recommendation": recommendation,
    }


def score_vehicle_access(
    vehicle: dict,
    width_result: dict | None,
    gradient_result: dict | None,
    turning_result: dict | None,
    route_restrictions: dict | None,
) -> dict[str, Any]:
    """Aggregate all pipeline evidence into a final Green/Amber/Red rating.

    BIG PICTURE: This is called once per vehicle at the end of the quick
    assessment pipeline (pipeline.py step 7).  It runs 4 independent checks,
    each producing its own GREEN/AMBER/RED rating, then combines them using
    worst-case logic.

    The 4 checks are:
      1. Road Width  — Is the road wide enough for this vehicle (+ mirrors)?
      2. Gradient    — Is the approach slope too steep for this vehicle class?
      3. Turning     — If it's a dead-end, can this vehicle turn around?
      4. Route Restrictions — Are there low bridges, weight limits, etc.?

    When data is unavailable for a check:
      - Width/Gradient/Route: defaults to AMBER (unknown = caution)
      - Turning (not a dead-end): defaults to GREEN (not applicable = fine)

    Returns dict with:
      - overall_rating: GREEN / AMBER / RED
      - confidence: 0.0–1.0 (fraction of checks that had real data)
      - checks: list of per-check dicts with name, rating, detail, value, threshold
      - recommendation: human-readable summary string
    """
    checks = []
    data_available = 0   # Tracks how many checks had real data (for confidence)
    total_checks = 4     # We always run exactly 4 checks

    # ── Check 1: Road Width ──────────────────────────────────────────
    # Compares the narrowest measured road width against the vehicle's
    # total width (body + side mirrors + safety clearance).
    # This is the single most important check — a 3m-wide truck can't
    # physically fit through a 2.5m-wide gap.
    if width_result and width_result.get("min_width_m", 0) > 0:
        fit = check_vehicle_width_fit(
            width_result["min_width_m"],        # narrowest point on the road
            vehicle["width_m"],                  # vehicle body width
            vehicle.get("mirror_width_m", 0.25), # extra width for mirrors (each side)
        )
        checks.append({
            "name": "Road Width",
            "rating": fit["rating"],
            "detail": (
                f"{fit['available_width_m']}m available, "
                f"{fit['total_vehicle_width_m']}m vehicle width, "
                f"{fit['clearance_m']}m clearance"
            ),
            "value": fit["available_width_m"],
            "threshold": fit["total_vehicle_width_m"],
        })
        data_available += 1
    else:
        # No width data (e.g. no features returned) — default to AMBER
        # because we genuinely don't know if the road is wide enough.
        checks.append({
            "name": "Road Width",
            "rating": "AMBER",
            "detail": "Width data unavailable — manual check recommended",
            "value": None,
            "threshold": None,
        })

    # ── Check 2: Gradient (Slope) ────────────────────────────────────
    # Steep roads cause problems for heavy vehicles: reduced braking
    # efficiency, risk of rollback, and potential for cargo shifting.
    # We compare the maximum slope along the approach against thresholds
    # that vary by vehicle class (a Transit van handles hills better than
    # an 18-tonne rigid).
    #
    # Note: treat 0% gradient (flat terrain) as valid GREEN data — that's
    # a real measurement, not missing data.
    if gradient_result and "error" not in gradient_result and gradient_result.get("max_gradient_pct") is not None:
        grad_rating = classify_gradient(
            gradient_result["max_gradient_pct"],   # steepest slope percentage
            vehicle.get("vehicle_class", ""),       # vehicle class affects thresholds
        )
        checks.append({
            "name": "Gradient",
            "rating": grad_rating,
            "detail": (
                f"Max {gradient_result['max_gradient_pct']}% gradient, "
                f"mean {gradient_result['mean_gradient_pct']}%"
            ),
            "value": gradient_result["max_gradient_pct"],
            "threshold": 5.0,  # Indicative threshold; classify_gradient uses class-specific ones
        })
        data_available += 1
    else:
        # No elevation data — default to AMBER (we can't rule out steep terrain)
        checks.append({
            "name": "Gradient",
            "rating": "AMBER",
            "detail": "LiDAR data unavailable — gradient not assessed",
            "value": None,
            "threshold": None,
        })

    # ── Check 3: Turning Space ───────────────────────────────────────
    # Only relevant if the road is a dead-end (cul-de-sac).  If it is,
    # the vehicle needs enough paved area to make a U-turn.  The
    # turning_result includes an "assessed" flag (True = dead-end detected)
    # and an "available_radius_m" vs "required_radius_m" comparison.
    if turning_result and turning_result.get("assessed"):
        # Dead-end was detected — use the turning analysis result
        checks.append({
            "name": "Turning Space",
            "rating": turning_result["rating"],
            "detail": turning_result["detail"],
            "value": turning_result.get("available_radius_m"),
            "threshold": turning_result.get("required_radius_m"),
        })
        data_available += 1
    else:
        # Not a dead-end (through-road) — turning space isn't needed,
        # so this is a genuine GREEN, not missing data.
        checks.append({
            "name": "Turning Space",
            "rating": "GREEN",
            "detail": "Not a dead-end — turning space not required",
            "value": None,
            "threshold": None,
        })
        data_available += 1  # "Not needed" counts as data available

    # ── Check 4: Height / Weight / Width Route Restrictions ──────────
    # Detected by the HERE Routing API — things like low bridges
    # (height restrictions), weight-limited roads, and narrow sections
    # that the road network itself flags as constrained.
    if route_restrictions:
        checks.append({
            "name": "Route Restrictions",
            "rating": route_restrictions["rating"],
            "detail": (
                # Join all warning strings into a single detail message
                "; ".join(route_restrictions.get("warnings", []))
                if route_restrictions.get("warnings")
                else "No restrictions found on route"
            ),
            "value": None,
            "threshold": None,
        })
        data_available += 1
    else:
        # HERE API unavailable or not configured — default to AMBER
        # because there might be restrictions we can't detect.
        checks.append({
            "name": "Route Restrictions",
            "rating": "AMBER",
            "detail": "Routing check unavailable — check for low bridges manually",
            "value": None,
            "threshold": None,
        })

    # ── Compute overall rating ───────────────────────────────────────
    # Worst-case wins: RED > AMBER > GREEN
    # This is deliberately conservative — it's better to flag a marginal
    # situation as AMBER than to give a false GREEN.
    ratings = [c["rating"] for c in checks]
    if "RED" in ratings:
        overall = "RED"
    elif "AMBER" in ratings:
        overall = "AMBER"
    else:
        overall = "GREEN"

    # ── Confidence score ─────────────────────────────────────────────
    # What fraction of checks had actual data (vs defaulting to AMBER)?
    # A confidence of 1.0 means all 4 checks ran with real data.
    # A confidence of 0.5 means only 2 of 4 checks had data — the
    # rating should be taken with a grain of salt.
    confidence = round(data_available / total_checks, 2)

    # ── Human-readable recommendation ────────────────────────────────
    # A one-line summary that could go into a logistics dispatch note.
    if overall == "GREEN":
        recommendation = f"Access clear for {vehicle['name']} — all checks passed"
    elif overall == "RED":
        # List which checks failed so the user knows what the blocker is
        red_checks = [c["name"] for c in checks if c["rating"] == "RED"]
        recommendation = (
            f"{vehicle['name']} CANNOT access this property — "
            f"failed: {', '.join(red_checks)}"
        )
    else:
        # AMBER — list which checks are concerning
        amber_checks = [c["name"] for c in checks if c["rating"] == "AMBER"]
        recommendation = (
            f"{vehicle['name']} access possible with caution — "
            f"concerns: {', '.join(amber_checks)}"
        )

    return {
        "vehicle_name": vehicle["name"],
        "vehicle_class": vehicle.get("vehicle_class", ""),
        "overall_rating": overall,
        "confidence": confidence,
        "checks": checks,
        "recommendation": recommendation,
    }
