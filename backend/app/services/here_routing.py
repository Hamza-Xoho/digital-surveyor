import logging
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.core.config import settings
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

HERE_ROUTER_URL = "https://router.hereapi.com/v8/routes"
CACHE_TTL_DAYS = 7


def _classify_notice(text: str) -> str | None:
    """Classify a HERE notice text into a restriction type."""
    low = text.lower()
    if "height" in low or "bridge" in low:
        return "height"
    if "weight" in low or "gross" in low:
        return "weight"
    if "width" in low:
        return "width"
    return None


async def check_truck_restrictions(
    origin: tuple[float, float],
    destination: tuple[float, float],
    vehicle_height_m: float = 4.0,
    vehicle_width_m: float = 2.55,
    vehicle_weight_kg: int = 18000,
    api_key: str = "",
) -> dict[str, Any]:
    """
    Check truck routing restrictions using HERE API v8.

    Returns restrictions (low bridges, weight limits, width limits)
    along the route from origin to destination.
    """
    if not api_key:
        api_key = settings.HERE_API_KEY
    if not api_key:
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["HERE API key not configured — restriction check skipped"],
            "rating": "AMBER",
        }

    cache_key = (
        f"here:{origin[0]:.4f},{origin[1]:.4f}:"
        f"{destination[0]:.4f},{destination[1]:.4f}:"
        f"h{vehicle_height_m}:w{vehicle_width_m}:wt{vehicle_weight_kg}"
    )
    cached = get_cached(cache_key)
    if cached:
        return cached

    if not quota_manager.check("here"):
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["HERE API quota reached — restriction check skipped"],
            "rating": "AMBER",
        }

    params = {
        "transportMode": "truck",
        "origin": f"{origin[0]},{origin[1]}",
        "destination": f"{destination[0]},{destination[1]}",
        "truck[height]": int(vehicle_height_m * 100),
        "truck[width]": int(vehicle_width_m * 100),
        "truck[grossWeight]": vehicle_weight_kg,
        "return": "polyline,summary",
        "spans": "notices",
        "apiKey": api_key,
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(HERE_ROUTER_URL, params=params)

        if response.status_code == 400:
            error_body = ""
            try:
                error_body = response.text
            except Exception:
                pass
            logger.warning("HERE API 400 response: %s", error_body)
            return {
                "route_found": False,
                "restrictions": [],
                "warnings": ["No viable truck route found by HERE API"],
                "rating": "RED",
            }

        if response.status_code in (401, 403):
            logger.warning("HERE API auth error (%s): %s", response.status_code, response.text)
            return {
                "route_found": False,
                "restrictions": [],
                "warnings": ["HERE API authentication failed — restriction check skipped"],
                "rating": "AMBER",
            }

        response.raise_for_status()
        data = response.json()

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("HERE API unavailable: %s", e)
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": [f"HERE routing service unavailable: {e}"],
            "rating": "AMBER",
        }

    routes = data.get("routes", [])
    if not routes:
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["No route found"],
            "rating": "RED",
        }

    route = routes[0]
    notices = []
    restrictions = []

    for section in route.get("sections", []):
        section_notices = section.get("notices", [])

        # Section-level notices (critical violations the router couldn't avoid)
        for notice in section_notices:
            notice_text = notice.get("title", notice.get("code", "Unknown restriction"))
            notices.append(notice_text)
            r_type = _classify_notice(notice_text)
            if r_type:
                restrictions.append({"type": r_type, "detail": notice_text})

    rating = "RED" if restrictions else "GREEN"

    result = {
        "route_found": True,
        "restrictions": restrictions,
        "warnings": notices,
        "rating": rating,
    }

    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


async def check_truck_restrictions_waypoints(
    waypoints: list[dict],
    vehicle: dict,
    api_key: str = "",
) -> dict[str, Any]:
    """Check truck restrictions via HERE for a multi-waypoint route.

    Sends each consecutive pair of waypoints to HERE Truck Router and
    aggregates restriction notices.

    Args:
        waypoints: List of dicts with 'lat' and 'lon' keys.
        vehicle: Vehicle profile dict.
        api_key: HERE API key (falls back to settings).

    Returns:
        {
            "legs": [...per-leg HERE results...],
            "all_restrictions": [...],
            "overall_rating": "GREEN" / "AMBER" / "RED",
        }
    """
    if not api_key:
        api_key = settings.HERE_API_KEY

    legs = []
    all_restrictions: list[dict] = []

    for i in range(len(waypoints) - 1):
        origin = (waypoints[i]["lat"], waypoints[i]["lon"])
        dest = (waypoints[i + 1]["lat"], waypoints[i + 1]["lon"])

        result = await check_truck_restrictions(
            origin=origin,
            destination=dest,
            vehicle_height_m=vehicle.get("height_m", 4.0),
            vehicle_width_m=vehicle.get("width_m", 2.55),
            vehicle_weight_kg=vehicle.get("weight_kg", 18000),
            api_key=api_key,
        )

        legs.append({
            "leg_index": i,
            "origin": origin,
            "destination": dest,
            **result,
        })

        all_restrictions.extend(result.get("restrictions", []))

    # Overall rating = worst leg
    ratings = [leg.get("rating", "AMBER") for leg in legs]
    if "RED" in ratings:
        overall = "RED"
    elif "AMBER" in ratings:
        overall = "AMBER"
    else:
        overall = "GREEN"

    return {
        "legs": legs,
        "all_restrictions": all_restrictions,
        "overall_rating": overall,
    }


def cross_validate_constraints(
    valhalla_constraints: list[dict],
    here_result: dict[str, Any],
) -> list[dict]:
    """Cross-validate Valhalla/OSM constraints against HERE findings.

    If HERE reports a restriction type that Valhalla did not find,
    creates an escalated constraint entry. If both agree, increases
    confidence.

    Returns list of additional or modified constraint dicts.
    """
    additional = []
    valhalla_types = {c.get("constraint_type") for c in valhalla_constraints}

    for restriction in here_result.get("all_restrictions", []):
        r_type = restriction.get("type", "")
        if r_type not in valhalla_types:
            additional.append({
                "constraint_type": r_type,
                "severity": "AMBER",
                "lat": 0,
                "lon": 0,
                "measured_value": None,
                "threshold_value": None,
                "description": f"HERE reports {r_type} restriction not found by Valhalla/OSM: {restriction.get('detail', '')}",
                "recommendation": f"HERE found a {r_type} restriction — verify on ground",
                "source": "here_cross_validation",
            })

    return additional
