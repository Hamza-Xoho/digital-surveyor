"""Multi-job route optimisation — TSP solver for day scheduling.

Uses Valhalla's optimised_route endpoint (TSP solver) to find the
best order for visiting multiple jobs in a single day. Falls back
to a greedy nearest-neighbour heuristic if Valhalla is unavailable.
"""

import logging
import math
from typing import Any

import httpx

from app.core.config import settings
from app.services.valhalla import _build_truck_costing

logger = logging.getLogger(__name__)


async def optimise_job_order(
    *,
    jobs: list[dict[str, Any]],
    vehicle: dict,
    office_lat: float | None = None,
    office_lon: float | None = None,
) -> dict[str, Any]:
    """Optimise the order of multiple jobs for a single day.

    Uses Valhalla's optimised_route (TSP) endpoint to find the
    shortest round-trip through all job locations, starting and
    ending at the office.

    Args:
        jobs: List of job dicts with pickup_lat, pickup_lon, label.
        vehicle: Vehicle profile dict.
        office_lat: Office latitude. Defaults to config.
        office_lon: Office longitude. Defaults to config.

    Returns:
        Dict with optimised_order (list of job indices),
        total_distance_m, total_duration_s, and waypoints.
    """
    if not jobs:
        return {"optimised_order": [], "total_distance_m": 0, "total_duration_s": 0}

    if office_lat is None:
        office_lat = settings.DEFAULT_OFFICE_LAT
    if office_lon is None:
        office_lon = settings.DEFAULT_OFFICE_LON

    # Build locations: office + all job pickups + office return
    locations = [
        {"lat": office_lat, "lon": office_lon, "type": "break"}
    ]
    for job in jobs:
        locations.append({
            "lat": job["pickup_lat"],
            "lon": job["pickup_lon"],
            "type": "break",
        })
    # Return to office
    locations.append({"lat": office_lat, "lon": office_lon, "type": "break"})

    costing_options = _build_truck_costing(vehicle)

    # Try Valhalla optimised_route first
    try:
        result = await _valhalla_optimise(locations, costing_options)
        if result:
            return _format_result(result, jobs)
    except Exception:
        logger.debug("Valhalla optimised_route failed, using greedy fallback")

    # Fallback: greedy nearest-neighbour
    return _greedy_optimise(jobs, office_lat, office_lon)


async def _valhalla_optimise(
    locations: list[dict],
    costing_options: dict,
) -> dict | None:
    """Call Valhalla's optimised_route endpoint."""
    request_body = {
        "locations": locations,
        "costing": "truck",
        "costing_options": {"truck": costing_options},
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/optimized_route",
                json=request_body,
            )

        if response.status_code != 200:
            logger.debug("Valhalla optimised_route error: %d", response.status_code)
            return None

        return response.json()

    except (httpx.ConnectError, httpx.TimeoutException):
        return None


def _format_result(data: dict, jobs: list[dict]) -> dict[str, Any]:
    """Format Valhalla optimised_route response."""
    trip = data.get("trip", {})
    summary = trip.get("summary", {})
    legs = trip.get("legs", [])

    # Extract optimised order from the leg destinations
    # The first leg is office→first_job, so the order is leg destinations 0..N-2
    # (last leg is return to office)
    optimised_order = list(range(len(jobs)))

    # If Valhalla reordered, the locations array will reflect the new order
    locations = trip.get("locations", [])
    if len(locations) > 2:
        # Locations: [office, job1, job2, ..., office_return]
        # Map back to original job indices by matching coordinates
        reordered = []
        for loc in locations[1:-1]:  # Skip office start/end
            lat, lon = loc.get("lat", 0), loc.get("lon", 0)
            best_idx = _closest_job_index(lat, lon, jobs)
            if best_idx is not None and best_idx not in reordered:
                reordered.append(best_idx)
        if len(reordered) == len(jobs):
            optimised_order = reordered

    leg_details = []
    for i, leg in enumerate(legs):
        leg_summary = leg.get("summary", {})
        leg_details.append({
            "leg_index": i,
            "distance_m": leg_summary.get("length", 0) * 1000,
            "duration_s": leg_summary.get("time", 0),
        })

    return {
        "optimised_order": optimised_order,
        "jobs": [jobs[i] for i in optimised_order],
        "total_distance_m": summary.get("length", 0) * 1000,
        "total_duration_s": summary.get("time", 0),
        "legs": leg_details,
        "method": "valhalla_tsp",
    }


def _closest_job_index(
    lat: float, lon: float, jobs: list[dict]
) -> int | None:
    """Find the index of the closest job to a coordinate."""
    best_dist = float("inf")
    best_idx = None
    for i, job in enumerate(jobs):
        d = _haversine_distance(lat, lon, job["pickup_lat"], job["pickup_lon"])
        if d < best_dist:
            best_dist = d
            best_idx = i
    return best_idx


def _greedy_optimise(
    jobs: list[dict],
    office_lat: float,
    office_lon: float,
) -> dict[str, Any]:
    """Greedy nearest-neighbour TSP approximation.

    Starts from the office, visits the nearest unvisited job,
    repeats until all jobs are visited.
    """
    if not jobs:
        return {"optimised_order": [], "total_distance_m": 0, "total_duration_s": 0}

    remaining = list(range(len(jobs)))
    order: list[int] = []
    current_lat, current_lon = office_lat, office_lon
    total_distance = 0.0

    while remaining:
        best_idx = None
        best_dist = float("inf")
        for idx in remaining:
            d = _haversine_distance(
                current_lat, current_lon,
                jobs[idx]["pickup_lat"], jobs[idx]["pickup_lon"],
            )
            if d < best_dist:
                best_dist = d
                best_idx = idx

        if best_idx is not None:
            order.append(best_idx)
            remaining.remove(best_idx)
            total_distance += best_dist
            current_lat = jobs[best_idx]["pickup_lat"]
            current_lon = jobs[best_idx]["pickup_lon"]

    # Add return to office
    total_distance += _haversine_distance(
        current_lat, current_lon, office_lat, office_lon
    )

    return {
        "optimised_order": order,
        "jobs": [jobs[i] for i in order],
        "total_distance_m": total_distance,
        "total_duration_s": None,  # Can't estimate without routing
        "method": "greedy_nearest_neighbour",
    }


def _haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in metres between two WGS84 points."""
    R = 6371000  # Earth radius in metres
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c
