"""Property access assessment — driveway, carry distance, floor level, gates.

Analyses the approach to a property for furniture removal access:
- Driveway detection (OS MasterMap paths to building)
- Carry distance (distance from nearest road to building footprint)
- Floor level (from EPC data if available)
- Gate detection (OSM barrier tags near property)

This adds Stage 7 to the constraint pipeline for route endpoints.
"""

# =============================================================================
# BIG PICTURE
# =============================================================================
# This module implements Stage 7 ("Property Access Assessment") of the
# Digital Surveyor constraint pipeline.
#
# Stages 1-6 evaluate the *road network* — road width, gradient, turning
# space, bridge heights, weight limits, and route restrictions. By the time
# we reach Stage 7, we know the van can physically reach the street. This
# module answers the next question: "Once the van is parked on the street,
# how hard is it to move furniture between the van and the building?"
#
# Five sub-checks run independently, each returning a traffic-light rating:
#   GREEN  = no issue expected
#   AMBER  = possible issue, manual check recommended
#   RED    = significant obstacle identified
#
# Sub-checks:
#   1. Floor level        — Is the property ground floor, upper floor, or basement?
#                           Queried from the EPC (Energy Performance Certificate)
#                           register, a UK government database of property details.
#   2. Carry distance     — How far must furniture be carried from the kerbside
#                           parking spot to the building entrance? (placeholder)
#   3. Driveway detection — Does the property have a private driveway that would
#                           let the van pull off the road? (placeholder)
#   4. Gate/barrier detection — Are there physical barriers (gates, bollards,
#                           fences) near the property that could block access?
#                           Uses the Overpass API to query OpenStreetMap.
#   5. Parking assessment — Are there on-street parking restrictions (CPZ zones,
#                           loading bays) that affect where the van can stop?
#                           (placeholder)
#
# The five ratings are aggregated into an overall difficulty score:
#   EASY     = all GREEN
#   MODERATE = at least one AMBER (or 3+ AMBER)
#   HARD     = any RED
#
# Results are cached for 7 days because property characteristics rarely change.
# =============================================================================

import logging
import math
from typing import Any

from sqlmodel import Session, select

from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

# Cache key prefix — keeps property access results separate from other
# cached data (e.g. route constraints, road width measurements).
CACHE_PREFIX = "property_access"

# Property features (floor level, driveways, barriers) change very rarely,
# so a 7-day TTL is a reasonable trade-off between freshness and API load.
CACHE_TTL_DAYS = 7


def assess_property_access(
    *,
    session: Session,
    lat: float,
    lon: float,
    postcode: str | None = None,
) -> dict[str, Any]:
    """Run property access assessment for a location.

    Checks:
    1. Floor level from EPC data (ground/upper/basement)
    2. Carry distance estimate (road to building)
    3. Driveway presence (path features)
    4. Gate/barrier detection (OSM barrier tags)

    Args:
        session: Database session.
        lat: Property latitude.
        lon: Property longitude.
        postcode: Property postcode (used for EPC lookup).

    Returns:
        Dict with access assessment results.
    """
    # Build a cache key from the coordinates, rounded to 6 decimal places
    # (~0.11 m precision). This ensures that repeat queries for the same
    # property hit the cache even if floating-point representation differs.
    cache_key = f"{CACHE_PREFIX}:{lat:.6f},{lon:.6f}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    # Run all five sub-assessments independently. Each returns a dict with
    # at minimum a "rating" field (GREEN / AMBER / RED) and a "detail" field
    # with a human-readable explanation.
    result: dict[str, Any] = {
        "floor_level": _assess_floor_level(session, postcode),
        "carry_distance": _estimate_carry_distance(lat, lon),
        "driveway": _detect_driveway(lat, lon),
        "gates_barriers": _detect_gates(lat, lon),
        "parking_access": _assess_parking(lat, lon),
        # Placeholder — will be computed below from the five sub-ratings.
        "overall_difficulty": "UNKNOWN",
        # Notes list is available for any sub-check to append advisory messages.
        "notes": [],
    }

    # Aggregate the five individual traffic-light ratings into a single
    # EASY / MODERATE / HARD difficulty score using worst-case logic.
    result["overall_difficulty"] = _compute_difficulty(result)

    # Persist the assembled result in the cache so subsequent requests
    # for the same property skip all sub-assessments.
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


# ---------------------------------------------------------------------------
# Sub-check 1: Floor Level
# ---------------------------------------------------------------------------
# WHY: If the property is on an upper floor (e.g. a 3rd-floor flat), the
# removal crew needs to carry furniture up/down stairs (or use a lift if one
# exists). Ground floor = easy, first floor = moderate, higher = hard,
# basement = moderate (carry down, but fewer stairs than upper floors).
# ---------------------------------------------------------------------------

def _assess_floor_level(
    session: Session,
    postcode: str | None,
) -> dict[str, Any]:
    """Check floor level from EPC data.

    Ground floor is easiest for furniture removal.
    Upper floors require stairs or lift.
    Basement requires carry down.
    """
    # Without a postcode we cannot query the EPC register, so we fall back
    # to AMBER (unknown) and recommend a manual check.
    if not postcode:
        return {
            "level": "unknown",
            "rating": "AMBER",
            "detail": "Postcode not available for EPC lookup",
        }

    try:
        # Lazy import: the EPC model lives in the ETL package and may not
        # be needed by callers that skip this sub-check. Importing here
        # avoids a hard dependency at module load time.
        from app.etl.epc_register import PropertyEpc

        # --- Postcode normalisation ---
        # UK postcodes can appear in several formats:
        #   "SW1A 1AA" (canonical, with space)
        #   "SW1A1AA"  (no space, common in user input)
        #   "sw1a 1aa" (lowercase)
        # The EPC database stores them in uppercase with a space, so we
        # try the canonical form first, then fall back to the no-space form.
        stmt = select(PropertyEpc).where(
            PropertyEpc.postcode == postcode.upper().replace(" ", "")
        )
        # Build the canonical "with space" form: insert a space before the
        # last three characters (the inward code). For example, "SW1A1AA"
        # becomes "SW1A 1AA". Only do this if there is no space already and
        # the postcode is long enough to split.
        normalised = postcode.upper().strip()
        if " " not in normalised and len(normalised) > 4:
            normalised = normalised[:-3] + " " + normalised[-3:]

        # First attempt: query with the canonical spaced postcode.
        epc = session.exec(
            select(PropertyEpc).where(PropertyEpc.postcode == normalised)
        ).first()

        if not epc:
            # Second attempt: query with all spaces stripped, in case the
            # EPC database stores postcodes without spaces for this entry.
            epc = session.exec(
                select(PropertyEpc).where(
                    PropertyEpc.postcode == postcode.upper().replace(" ", "")
                )
            ).first()

        # If no EPC record exists, or the record has no floor_level field,
        # we cannot determine the floor — rate as AMBER (uncertain).
        if not epc or not epc.floor_level:
            return {
                "level": "unknown",
                "rating": "AMBER",
                "detail": "No EPC floor level data available",
            }

        # --- Floor level classification ---
        # The EPC floor_level field is free-text (e.g. "Ground", "1",
        # "Basement", "3rd"). We normalise to lowercase and pattern-match.
        floor = epc.floor_level.lower()

        # Ground floor: best case for furniture removal — no stairs needed.
        if "ground" in floor or "0" == floor:
            return {
                "level": "ground",
                "rating": "GREEN",
                "detail": f"Ground floor property ({epc.property_type or 'residential'})",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }
        # Basement / lower ground: furniture must be carried down steps,
        # but typically fewer than upper floors. Rated AMBER.
        elif "basement" in floor or "lower" in floor:
            return {
                "level": "basement",
                "rating": "AMBER",
                "detail": f"Basement/lower ground — carry down required",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }
        else:
            # Upper floor — first floor is AMBER (one flight of stairs),
            # anything higher is RED (significant stair carry).
            return {
                "level": floor,
                "rating": "AMBER" if "1" in floor or "first" in floor else "RED",
                "detail": f"Floor level: {epc.floor_level} — stairs or lift needed",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }

    except Exception:
        # Catch-all so that a database error or missing table does not
        # crash the entire pipeline. Log at DEBUG because this is expected
        # in development environments where EPC data is not loaded.
        logger.debug("EPC lookup failed for postcode %s", postcode)
        return {
            "level": "unknown",
            "rating": "AMBER",
            "detail": "EPC data not available",
        }


# ---------------------------------------------------------------------------
# Sub-check 2: Carry Distance
# ---------------------------------------------------------------------------
# WHY: Even if the van can reach the street, the crew may need to carry
# furniture a long way (e.g. across a car park, through a courtyard, or
# along a long garden path). Short carry = easy, long carry = slow and
# expensive.
#
# STATUS: Placeholder. A production implementation would query OS MasterMap
# building footprints and the road network to compute the actual walking
# distance from the nearest valid parking spot to the building entrance.
# ---------------------------------------------------------------------------

def _estimate_carry_distance(lat: float, lon: float) -> dict[str, Any]:
    """Estimate carry distance from road to building.

    Uses a heuristic based on property density and location type.
    Full implementation would use OS MasterMap building footprints
    and road network to compute actual walking distance.
    """
    # Without OS MasterMap building footprints loaded, we use a
    # conservative estimate. In future, this will query the
    # building_footprint table for actual measurements.
    return {
        "estimated_m": None,
        "rating": "AMBER",
        "detail": "Carry distance not yet assessed — manual check recommended",
        "method": "estimate",
    }


# ---------------------------------------------------------------------------
# Sub-check 3: Driveway Detection
# ---------------------------------------------------------------------------
# WHY: A private driveway lets the van pull off the public road and park
# right next to the building, dramatically reducing carry distance and
# avoiding on-street parking restrictions. Driveways are common for
# detached/semi-detached UK houses but rare for terraced houses or flats.
#
# STATUS: Placeholder. A production implementation would query OS MasterMap
# for path/track features that connect the road network to the building
# footprint polygon.
# ---------------------------------------------------------------------------

def _detect_driveway(lat: float, lon: float) -> dict[str, Any]:
    """Detect if property has driveway access.

    Checks for OS MasterMap path features between road and building.
    """
    # Placeholder — full implementation queries OS MasterMap
    # for path/track features connecting road network to building footprint.
    return {
        "has_driveway": None,
        "rating": "AMBER",
        "detail": "Driveway detection not yet assessed — manual check recommended",
    }


# ---------------------------------------------------------------------------
# Sub-check 4: Gate / Barrier Detection
# ---------------------------------------------------------------------------
# WHY: Physical barriers — gates, bollards, fences, height restrictors —
# near the property can block the van from entering a private road or estate,
# or slow the crew when carrying furniture through narrow pedestrian gates.
# Even if the barrier is openable, it adds time and complexity.
#
# This sub-check uses the Overpass API to query OpenStreetMap for any nodes
# tagged "barrier=*" within a 20-metre radius of the property coordinates.
# 20 m is chosen because it covers the immediate approach to the building
# (garden gates, estate entrance bollards) without picking up barriers on
# neighbouring streets.
# ---------------------------------------------------------------------------

def _detect_gates(lat: float, lon: float) -> dict[str, Any]:
    """Detect gates and barriers near property using OSM data.

    Checks for barrier=gate, barrier=bollard, barrier=fence etc.
    within ~20m of the property location via Overpass API.
    """
    try:
        # httpx is imported lazily because this sub-check is the only one
        # that makes an external HTTP request. Keeping it inside the
        # function avoids import overhead for callers that skip this check.
        import httpx

        # Overpass QL query: find all OSM nodes tagged with any "barrier"
        # value within a 20-metre radius of the property's lat/lon.
        # "out tags;" returns only the tags (not full geometry), which is
        # all we need and keeps the response small.
        # Timeout is set to 10 seconds to avoid blocking the pipeline if
        # the Overpass API is slow or overloaded.
        query = f"""
        [out:json][timeout:10];
        node["barrier"](around:20,{lat},{lon});
        out tags;
        """
        resp = httpx.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=10.0,
        )
        resp.raise_for_status()
        # The Overpass response JSON contains an "elements" array of matched
        # OSM nodes, each with a "tags" dict. We extract the "barrier" tag
        # value (e.g. "gate", "bollard", "fence") from each element.
        elements = resp.json().get("elements", [])

        if elements:
            # Collect the barrier types found. Common values include:
            #   gate       — a swinging or sliding gate (may be locked)
            #   bollard    — a post blocking vehicle access
            #   fence      — a continuous fence line
            #   lift_gate  — a rising arm barrier (e.g. car park entrance)
            #   cycle_barrier — a barrier to slow cyclists (also blocks trolleys)
            gate_types = [
                e.get("tags", {}).get("barrier", "unknown") for e in elements
            ]
            # Any barrier found means AMBER — it may or may not be passable,
            # so the crew should check on-site. We don't rate RED here
            # because many gates can be opened and many bollards are removable.
            return {
                "barriers_found": len(elements),
                "types": gate_types,
                "rating": "AMBER",
                "detail": f"Found {len(elements)} barrier(s): {', '.join(set(gate_types))}",
            }
        # No barriers within 20 m — clear approach, rated GREEN.
        return {
            "barriers_found": 0,
            "types": [],
            "rating": "GREEN",
            "detail": "No gates or barriers detected",
        }
    except Exception:
        # If the Overpass API is down or unreachable, we cannot determine
        # barrier status. Fall back to AMBER (uncertain) rather than
        # crashing the pipeline or falsely reporting GREEN.
        return {
            "barriers_found": None,
            "types": [],
            "rating": "AMBER",
            "detail": "Gate/barrier detection unavailable",
        }


# ---------------------------------------------------------------------------
# Sub-check 5: Parking Assessment
# ---------------------------------------------------------------------------
# WHY: The removal van needs to park as close to the building as possible.
# In many UK residential areas, parking is restricted by Controlled Parking
# Zones (CPZ), double yellow lines, residents-only bays, or timed loading
# bays. If the van cannot legally park nearby, the carry distance increases
# and the crew may risk a parking fine.
#
# STATUS: Placeholder. A production implementation would query OSM
# "parking:lane" tags and local council CPZ boundary data.
# ---------------------------------------------------------------------------

def _assess_parking(lat: float, lon: float) -> dict[str, Any]:
    """Assess parking availability near property.

    Checks for on-street parking restrictions, CPZ zones,
    and available loading bays.
    """
    # Placeholder — full implementation would query OSM
    # parking:lane tags and CPZ zone data.
    return {
        "restrictions": None,
        "rating": "AMBER",
        "detail": "Parking assessment not yet available — check for restrictions on-site",
    }


# ---------------------------------------------------------------------------
# Overall Difficulty Aggregation
# ---------------------------------------------------------------------------
# WHY: The five sub-checks each produce an independent traffic-light rating.
# We need a single summary score for the UI and for the overall pipeline
# result. The aggregation uses worst-case logic because any single RED
# factor (e.g. a 5th-floor flat with no lift) makes the whole job hard,
# regardless of how easy the other factors are.
# ---------------------------------------------------------------------------

def _compute_difficulty(result: dict[str, Any]) -> str:
    """Compute overall property access difficulty from component assessments."""
    # Collect the traffic-light rating from each sub-check's result dict.
    # Missing or malformed components default to AMBER (uncertain) so they
    # contribute cautiously to the aggregate.
    ratings = []
    for key in ("floor_level", "carry_distance", "driveway", "gates_barriers", "parking_access"):
        component = result.get(key, {})
        if isinstance(component, dict):
            ratings.append(component.get("rating", "AMBER"))

    # Worst-case aggregation:
    #   - Any RED rating makes the whole assessment HARD.
    #   - 3 or more AMBER ratings also makes it MODERATE (cumulative uncertainty).
    #   - A single AMBER is enough for MODERATE (err on the side of caution).
    #   - All GREEN = EASY — clear approach, no obstacles detected.
    if "RED" in ratings:
        return "HARD"
    elif ratings.count("AMBER") >= 3:
        return "MODERATE"
    elif "AMBER" in ratings:
        return "MODERATE"
    else:
        return "EASY"
