"""Property access assessment — driveway, carry distance, floor level, gates.

Analyses the approach to a property for furniture removal access:
- Driveway detection (OS MasterMap paths to building)
- Carry distance (distance from nearest road to building footprint)
- Floor level (from EPC data if available)
- Gate detection (OSM barrier tags near property)

This adds Stage 7 to the constraint pipeline for route endpoints.
"""

import logging
import math
from typing import Any

from sqlmodel import Session, select

from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

CACHE_PREFIX = "property_access"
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
    cache_key = f"{CACHE_PREFIX}:{lat:.6f},{lon:.6f}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    result: dict[str, Any] = {
        "floor_level": _assess_floor_level(session, postcode),
        "carry_distance": _estimate_carry_distance(lat, lon),
        "driveway": _detect_driveway(lat, lon),
        "gates_barriers": _detect_gates(lat, lon),
        "parking_access": _assess_parking(lat, lon),
        "overall_difficulty": "UNKNOWN",
        "notes": [],
    }

    # Compute overall difficulty
    result["overall_difficulty"] = _compute_difficulty(result)

    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


def _assess_floor_level(
    session: Session,
    postcode: str | None,
) -> dict[str, Any]:
    """Check floor level from EPC data.

    Ground floor is easiest for furniture removal.
    Upper floors require stairs or lift.
    Basement requires carry down.
    """
    if not postcode:
        return {
            "level": "unknown",
            "rating": "AMBER",
            "detail": "Postcode not available for EPC lookup",
        }

    try:
        from app.etl.epc_register import PropertyEpc

        stmt = select(PropertyEpc).where(
            PropertyEpc.postcode == postcode.upper().replace(" ", "")
        )
        # Also try with space
        normalised = postcode.upper().strip()
        if " " not in normalised and len(normalised) > 4:
            normalised = normalised[:-3] + " " + normalised[-3:]

        epc = session.exec(
            select(PropertyEpc).where(PropertyEpc.postcode == normalised)
        ).first()

        if not epc:
            # Try without space
            epc = session.exec(
                select(PropertyEpc).where(
                    PropertyEpc.postcode == postcode.upper().replace(" ", "")
                )
            ).first()

        if not epc or not epc.floor_level:
            return {
                "level": "unknown",
                "rating": "AMBER",
                "detail": "No EPC floor level data available",
            }

        floor = epc.floor_level.lower()
        if "ground" in floor or "0" == floor:
            return {
                "level": "ground",
                "rating": "GREEN",
                "detail": f"Ground floor property ({epc.property_type or 'residential'})",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }
        elif "basement" in floor or "lower" in floor:
            return {
                "level": "basement",
                "rating": "AMBER",
                "detail": f"Basement/lower ground — carry down required",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }
        else:
            # Upper floor
            return {
                "level": floor,
                "rating": "AMBER" if "1" in floor or "first" in floor else "RED",
                "detail": f"Floor level: {epc.floor_level} — stairs or lift needed",
                "property_type": epc.property_type,
                "total_floor_area": epc.total_floor_area,
            }

    except Exception:
        logger.debug("EPC lookup failed for postcode %s", postcode)
        return {
            "level": "unknown",
            "rating": "AMBER",
            "detail": "EPC data not available",
        }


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


def _detect_gates(lat: float, lon: float) -> dict[str, Any]:
    """Detect gates and barriers near property using OSM data.

    Checks for barrier=gate, barrier=bollard, barrier=fence etc.
    within ~20m of the property location via Overpass API.
    """
    try:
        import httpx

        # Direct Overpass query for barriers near the property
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
        elements = resp.json().get("elements", [])

        if elements:
            gate_types = [
                e.get("tags", {}).get("barrier", "unknown") for e in elements
            ]
            return {
                "barriers_found": len(elements),
                "types": gate_types,
                "rating": "AMBER",
                "detail": f"Found {len(elements)} barrier(s): {', '.join(set(gate_types))}",
            }
        return {
            "barriers_found": 0,
            "types": [],
            "rating": "GREEN",
            "detail": "No gates or barriers detected",
        }
    except Exception:
        return {
            "barriers_found": None,
            "types": [],
            "rating": "AMBER",
            "detail": "Gate/barrier detection unavailable",
        }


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


def _compute_difficulty(result: dict[str, Any]) -> str:
    """Compute overall property access difficulty from component assessments."""
    ratings = []
    for key in ("floor_level", "carry_distance", "driveway", "gates_barriers", "parking_access"):
        component = result.get(key, {})
        if isinstance(component, dict):
            ratings.append(component.get("rating", "AMBER"))

    if "RED" in ratings:
        return "HARD"
    elif ratings.count("AMBER") >= 3:
        return "MODERATE"
    elif "AMBER" in ratings:
        return "MODERATE"
    else:
        return "EASY"
