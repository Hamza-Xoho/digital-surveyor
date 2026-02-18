"""Valhalla routing engine client for truck route planning."""

import hashlib
import json
import logging
from typing import Any

import httpx

from app.core.config import settings
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

CACHE_TTL_DAYS = 7


def decode_polyline(encoded: str, precision: int = 6) -> list[tuple[float, float]]:
    """Decode a Valhalla encoded polyline string into (lat, lon) tuples.

    Valhalla uses precision=6 by default (unlike Google's precision=5).
    """
    inv = 1.0 / (10**precision)
    decoded = []
    previous = [0, 0]
    i = 0
    while i < len(encoded):
        for dim in range(2):
            shift = 0
            result = 0
            while True:
                char_code = ord(encoded[i]) - 63
                i += 1
                result |= (char_code & 0x1F) << shift
                shift += 5
                if char_code < 0x20:
                    break
            if result & 1:
                result = ~result
            result >>= 1
            previous[dim] += result
        decoded.append((previous[0] * inv, previous[1] * inv))
    return decoded


def _build_truck_costing(vehicle: dict) -> dict:
    """Build Valhalla truck costing options from a vehicle profile dict."""
    costing_options: dict[str, Any] = {}

    if "height_m" in vehicle:
        costing_options["height"] = vehicle["height_m"]
    if "width_m" in vehicle:
        costing_options["width"] = vehicle["width_m"]
    if "length_m" in vehicle:
        costing_options["length"] = vehicle["length_m"]
    if "weight_kg" in vehicle:
        # Valhalla expects weight in metric tons
        costing_options["weight"] = vehicle["weight_kg"] / 1000.0
    if "axle_weight_kg" in vehicle:
        costing_options["axle_load"] = vehicle["axle_weight_kg"] / 1000.0

    return costing_options


def _build_cache_key(waypoints: list[dict], vehicle: dict) -> str:
    """Build a deterministic cache key for a route request."""
    key_data = {
        "waypoints": [(w["lat"], w["lon"]) for w in waypoints],
        "vehicle": {
            k: vehicle.get(k)
            for k in ["height_m", "width_m", "length_m", "weight_kg"]
        },
    }
    key_str = json.dumps(key_data, sort_keys=True)
    key_hash = hashlib.sha256(key_str.encode()).hexdigest()[:16]
    return f"valhalla:route:{key_hash}"


async def compute_truck_route(
    waypoints: list[dict],
    vehicle: dict,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Compute a truck route via Valhalla.

    Args:
        waypoints: List of dicts with 'lat' and 'lon' keys (minimum 2).
        vehicle: Vehicle profile dict from vehicles.json.
        use_cache: Whether to check/store results in GeoCache.

    Returns:
        Dict with 'legs', 'summary', 'shape' (encoded polyline), and raw 'trip' data.
        On failure, returns dict with 'error' key.
    """
    if len(waypoints) < 2:
        return {"error": "At least 2 waypoints required"}

    if use_cache:
        cache_key = _build_cache_key(waypoints, vehicle)
        cached = get_cached(cache_key)
        if cached:
            logger.debug("Valhalla route cache hit: %s", cache_key)
            return cached

    locations = [
        {"lat": w["lat"], "lon": w["lon"], "type": "break"}
        for w in waypoints
    ]

    costing_options = _build_truck_costing(vehicle)

    request_body = {
        "locations": locations,
        "costing": "truck",
        "costing_options": {"truck": costing_options},
        "units": "kilometers",
        "directions_options": {"units": "kilometers"},
        "shape_match": "map_snap",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/route",
                json=request_body,
            )

        if response.status_code != 200:
            error_data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            error_msg = error_data.get("error", response.text[:200])
            logger.warning("Valhalla route error %d: %s", response.status_code, error_msg)
            return {"error": f"Valhalla routing failed: {error_msg}"}

        data = response.json()

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("Valhalla service unavailable: %s", e)
        return {"error": f"Valhalla routing service unavailable: {e}"}
    except Exception as e:
        logger.exception("Unexpected error calling Valhalla")
        return {"error": f"Unexpected routing error: {e}"}

    trip = data.get("trip", {})
    legs_data = trip.get("legs", [])
    summary = trip.get("summary", {})

    legs = []
    for i, leg in enumerate(legs_data):
        leg_summary = leg.get("summary", {})
        leg_shape = leg.get("shape", "")
        legs.append({
            "leg_index": i,
            "distance_m": leg_summary.get("length", 0) * 1000,  # km → m
            "duration_s": leg_summary.get("time", 0),
            "shape": leg_shape,
            "maneuvers": leg.get("maneuvers", []),
        })

    result = {
        "legs": legs,
        "summary": {
            "total_distance_m": summary.get("length", 0) * 1000,
            "total_duration_s": summary.get("time", 0),
        },
        "shape": trip.get("shape", ""),
        "units": "metric",
    }

    if use_cache:
        set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)

    return result


async def trace_route_attributes(
    encoded_shape: str,
    costing: str = "truck",
    costing_options: dict | None = None,
) -> list[dict]:
    """Call Valhalla trace_attributes to get per-edge road attributes.

    Returns a list of edge dicts with way_id, road_class, names, speed_limit, etc.
    This is the foundation for Phase 2 constraint scanning.
    """
    request_body = {
        "encoded_polyline": encoded_shape,
        "costing": costing,
        "shape_match": "map_snap",
        "filters": {
            "attributes": [
                "edge.way_id",
                "edge.road_class",
                "edge.names",
                "edge.speed_limit",
                "edge.length",
                "edge.surface",
                "edge.drive_on_right",
                "edge.lanes",
                "matched.edge_index",
            ],
            "action": "include",
        },
    }

    if costing_options:
        request_body["costing_options"] = {costing: costing_options}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/trace_attributes",
                json=request_body,
            )

        if response.status_code != 200:
            logger.warning(
                "Valhalla trace_attributes error %d: %s",
                response.status_code,
                response.text[:200],
            )
            return []

        data = response.json()
        return data.get("edges", [])

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("Valhalla trace_attributes unavailable: %s", e)
        return []
    except Exception:
        logger.exception("Unexpected error in trace_attributes")
        return []
