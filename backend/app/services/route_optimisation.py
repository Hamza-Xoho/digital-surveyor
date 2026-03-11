# =============================================================================
# BIG PICTURE
# =============================================================================
#
# This module solves a day-scheduling problem for a removal company.
#
# A removal company may have N jobs (house moves) to complete in a single day.
# Each job has a pickup address. The truck starts the day at the company's
# office/depot (Burgess Hill, UK), visits every pickup location exactly once,
# and then returns to the office.
#
# The question: what ORDER should the truck visit the jobs in so that the total
# driving distance (and therefore time and fuel) is minimised?
#
# This is the classic Travelling Salesman Problem (TSP). For small N (< ~20),
# optimal solutions are feasible; for larger N, heuristics are needed.
#
# Strategy (two tiers):
#
#   1. PRIMARY  -- Valhalla's `optimized_route` endpoint.
#      Valhalla is an open-source turn-by-turn routing engine (similar to
#      Google Maps Directions API but self-hosted). Its `optimized_route`
#      endpoint is a built-in TSP solver that uses actual road-network
#      distances, respects truck-specific constraints (low bridges, weight
#      limits, narrow roads), and returns the optimal (or near-optimal)
#      visit order along with per-leg distances and durations.
#
#   2. FALLBACK -- Greedy nearest-neighbour heuristic.
#      If Valhalla is down or unreachable, we fall back to the simplest TSP
#      heuristic: from the current position, always drive to the nearest
#      unvisited job. This uses haversine (straight-line) distances because
#      we have no access to the road network without Valhalla. The result is
#      typically ~25% longer than the optimal route, but it's instantaneous
#      and requires no external service.
#
# The module returns the optimised job order, total distance in metres,
# total duration in seconds (when available), and per-leg breakdowns.
# =============================================================================

"""Multi-job route optimisation — TSP solver for day scheduling.

Uses Valhalla's optimised_route endpoint (TSP solver) to find the
best order for visiting multiple jobs in a single day. Falls back
to a greedy nearest-neighbour heuristic if Valhalla is unavailable.
"""

import logging
import math
from typing import Any

# httpx is an async-capable HTTP client (like requests, but supports async/await).
# We use it to call the Valhalla routing engine's REST API.
import httpx

from app.core.config import settings
# _build_truck_costing generates a Valhalla "costing" options dict that tells
# the routing engine to plan routes suitable for a truck of a given size/weight.
# This avoids roads that are too narrow, have low bridges, or have weight limits
# that would prevent the removal truck from passing.
from app.services.valhalla import _build_truck_costing

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# PUBLIC API — the single entry point for route optimisation
# ---------------------------------------------------------------------------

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
    # Edge case: no jobs means nothing to optimise.
    if not jobs:
        return {"optimised_order": [], "total_distance_m": 0, "total_duration_s": 0}

    # Default to the company's depot location (Burgess Hill, UK) if the caller
    # didn't specify an office location. These defaults live in app settings.
    if office_lat is None:
        office_lat = settings.DEFAULT_OFFICE_LAT
    if office_lon is None:
        office_lon = settings.DEFAULT_OFFICE_LON

    # Build the list of locations for Valhalla's TSP solver.
    # The format is: [office, job1, job2, ..., jobN, office].
    # The office appears twice — once at the start and once at the end — so
    # Valhalla knows this is a round-trip (the truck must return to the depot).
    # "type": "break" tells Valhalla that the driver stops at each location
    # (as opposed to "through" waypoints where the truck just passes by).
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

    # Build truck-specific costing options (height, width, weight, etc.)
    # so that Valhalla avoids roads the truck physically cannot use.
    costing_options = _build_truck_costing(vehicle)

    # --- Tier 1: ask Valhalla to solve the TSP with real road distances ---
    try:
        result = await _valhalla_optimise(locations, costing_options)
        if result:
            # Valhalla succeeded — format its response into our standard shape.
            return _format_result(result, jobs)
    except Exception:
        # Any unexpected error (network, JSON parse, etc.) — fall through
        # to the greedy fallback rather than crashing the request.
        logger.debug("Valhalla optimised_route failed, using greedy fallback")

    # --- Tier 2: fallback to greedy nearest-neighbour (no external deps) ---
    return _greedy_optimise(jobs, office_lat, office_lon)


# ---------------------------------------------------------------------------
# VALHALLA INTEGRATION — calls the external routing engine
# ---------------------------------------------------------------------------

async def _valhalla_optimise(
    locations: list[dict],
    costing_options: dict,
) -> dict | None:
    """Call Valhalla's optimised_route endpoint.

    This endpoint accepts a list of locations and returns them reordered
    into the shortest round-trip, along with turn-by-turn legs, distances,
    and durations — all computed on the actual road network.
    """
    # Assemble the JSON body for Valhalla's /optimized_route API.
    # - "costing": "truck" tells Valhalla to use the truck routing profile
    #   (avoids low bridges, respects weight limits, prefers lorry-friendly roads).
    # - "costing_options" provides the specific truck dimensions/weight.
    request_body = {
        "locations": locations,
        "costing": "truck",
        "costing_options": {"truck": costing_options},
    }

    try:
        # 30-second timeout is generous but TSP for many locations can be slow.
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/optimized_route",
                json=request_body,
            )

        # Non-200 means Valhalla rejected the request (bad coords, too many
        # locations, internal error, etc.). Return None so the caller can
        # fall back to the greedy heuristic.
        if response.status_code != 200:
            logger.debug("Valhalla optimised_route error: %d", response.status_code)
            return None

        # Success — return the raw Valhalla response dict for formatting.
        return response.json()

    except (httpx.ConnectError, httpx.TimeoutException):
        # Valhalla is unreachable or took too long — signal failure with None.
        return None


# ---------------------------------------------------------------------------
# RESULT FORMATTING — translates Valhalla's response into our API shape
# ---------------------------------------------------------------------------

def _format_result(data: dict, jobs: list[dict]) -> dict[str, Any]:
    """Format Valhalla optimised_route response.

    Valhalla returns locations reordered into the optimal sequence, plus
    per-leg summaries (distance, duration). We need to map those reordered
    locations back to the original job indices so the caller knows which
    job to visit 1st, 2nd, 3rd, etc.
    """
    # Valhalla wraps everything in a "trip" object.
    trip = data.get("trip", {})
    # "summary" has the totals (total distance in km, total time in seconds).
    summary = trip.get("summary", {})
    # "legs" is the list of route segments (office->job1, job1->job2, ..., jobN->office).
    legs = trip.get("legs", [])

    # Extract optimised order from the leg destinations
    # The first leg is office->first_job, so the order is leg destinations 0..N-2
    # (last leg is return to office)

    # Start with the original order as a safe default in case coordinate
    # matching (below) fails for any reason.
    optimised_order = list(range(len(jobs)))

    # If Valhalla reordered, the locations array will reflect the new order.
    # Valhalla returns the locations in the sequence it chose, so we need to
    # figure out which of our original jobs each returned location corresponds to.
    locations = trip.get("locations", [])
    if len(locations) > 2:
        # Locations: [office, job1, job2, ..., office_return]
        # We skip the first (office start) and last (office return) entries,
        # leaving just the job locations in Valhalla's optimised order.
        # Map back to original job indices by matching coordinates.
        reordered = []
        for loc in locations[1:-1]:  # Skip office start/end
            lat, lon = loc.get("lat", 0), loc.get("lon", 0)
            # Find which of our original jobs is closest to this returned
            # coordinate. Coordinates should match exactly, but we use
            # closest-match to be robust against floating-point drift.
            best_idx = _closest_job_index(lat, lon, jobs)
            # Guard against duplicates — each job should appear exactly once.
            if best_idx is not None and best_idx not in reordered:
                reordered.append(best_idx)
        # Only use the reordered list if we successfully matched ALL jobs.
        # A partial match means something went wrong and we should keep
        # the original order rather than lose jobs.
        if len(reordered) == len(jobs):
            optimised_order = reordered

    # Build per-leg detail objects for the caller.
    # Each leg represents one segment of the trip (e.g. office->job1, job1->job2).
    leg_details = []
    for i, leg in enumerate(legs):
        leg_summary = leg.get("summary", {})
        leg_details.append({
            "leg_index": i,
            # Valhalla returns distance in kilometres; convert to metres for
            # consistency with the rest of our API.
            "distance_m": leg_summary.get("length", 0) * 1000,
            # Duration is already in seconds — no conversion needed.
            "duration_s": leg_summary.get("time", 0),
        })

    return {
        # The core result: the indices of jobs in the optimised visit order.
        "optimised_order": optimised_order,
        # The jobs themselves, reordered for convenience so the caller
        # doesn't have to re-index.
        "jobs": [jobs[i] for i in optimised_order],
        # Total round-trip distance in metres (km * 1000).
        "total_distance_m": summary.get("length", 0) * 1000,
        # Total round-trip driving time in seconds.
        "total_duration_s": summary.get("time", 0),
        # Per-leg breakdowns (office->job1, job1->job2, ..., jobN->office).
        "legs": leg_details,
        # Tag which algorithm produced this result, so callers/tests can
        # distinguish Valhalla's road-network solution from the fallback.
        "method": "valhalla_tsp",
    }


# ---------------------------------------------------------------------------
# COORDINATE MATCHING HELPER
# ---------------------------------------------------------------------------

def _closest_job_index(
    lat: float, lon: float, jobs: list[dict]
) -> int | None:
    """Find the index of the closest job to a coordinate.

    Used when mapping Valhalla's reordered locations back to our original
    job list. We compare by haversine distance rather than exact equality
    because floating-point coordinates can drift slightly through
    serialisation round-trips (Python -> JSON -> Valhalla -> JSON -> Python).
    """
    best_dist = float("inf")
    best_idx = None
    for i, job in enumerate(jobs):
        d = _haversine_distance(lat, lon, job["pickup_lat"], job["pickup_lon"])
        if d < best_dist:
            best_dist = d
            best_idx = i
    return best_idx


# ---------------------------------------------------------------------------
# GREEDY FALLBACK — used when Valhalla is unavailable
# ---------------------------------------------------------------------------

def _greedy_optimise(
    jobs: list[dict],
    office_lat: float,
    office_lon: float,
) -> dict[str, Any]:
    """Greedy nearest-neighbour TSP approximation.

    Starts from the office, visits the nearest unvisited job,
    repeats until all jobs are visited.

    This is the simplest TSP heuristic:
      1. Stand at the office.
      2. Look at all unvisited jobs and pick the one closest to you
         (by straight-line / haversine distance, since we have no road data).
      3. "Drive" there, mark it visited, add the distance to the total.
      4. Repeat from step 2 until every job is visited.
      5. Drive back to the office.

    Complexity: O(N^2) where N is the number of jobs — perfectly fine for
    the typical case of < 50 jobs per day.

    Quality: the nearest-neighbour heuristic typically produces routes that
    are ~25% longer than optimal. It can be especially bad when it creates
    "crossings" (e.g. going north, then south, then north again). But it's
    instant, needs no external service, and is a reasonable fallback.
    """
    if not jobs:
        return {"optimised_order": [], "total_distance_m": 0, "total_duration_s": 0}

    # remaining: indices of jobs we haven't visited yet.
    remaining = list(range(len(jobs)))
    # order: will hold the job indices in the sequence we choose to visit them.
    order: list[int] = []
    # Start at the office — this is our "current position".
    current_lat, current_lon = office_lat, office_lon
    # Running total of straight-line distance in metres.
    total_distance = 0.0

    # Greedily pick the nearest unvisited job until none remain.
    while remaining:
        best_idx = None
        best_dist = float("inf")
        # Scan all remaining jobs to find the closest one to our current position.
        for idx in remaining:
            d = _haversine_distance(
                current_lat, current_lon,
                jobs[idx]["pickup_lat"], jobs[idx]["pickup_lon"],
            )
            if d < best_dist:
                best_dist = d
                best_idx = idx

        # Move to the closest job: record it, update our position, accumulate distance.
        if best_idx is not None:
            order.append(best_idx)
            remaining.remove(best_idx)
            total_distance += best_dist
            current_lat = jobs[best_idx]["pickup_lat"]
            current_lon = jobs[best_idx]["pickup_lon"]

    # Add return to office — the truck must drive home at the end of the day.
    total_distance += _haversine_distance(
        current_lat, current_lon, office_lat, office_lon
    )

    return {
        "optimised_order": order,
        "jobs": [jobs[i] for i in order],
        # Note: distance here is straight-line (haversine), not road distance.
        # Actual driving distance will be longer due to road geometry.
        "total_distance_m": total_distance,
        # Duration is None because we cannot estimate driving time without
        # a routing engine — haversine gives distance but not speed/time.
        "total_duration_s": None,  # Can't estimate without routing
        # Tag the method so callers know this is the approximate fallback,
        # not the road-network-optimal Valhalla result.
        "method": "greedy_nearest_neighbour",
    }


# ---------------------------------------------------------------------------
# HAVERSINE FORMULA — great-circle distance on a sphere
# ---------------------------------------------------------------------------

def _haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in metres between two WGS84 points.

    The haversine formula calculates the shortest distance between two points
    on the surface of a sphere (great-circle distance). We treat the Earth as
    a perfect sphere with radius 6,371 km — this introduces ~0.3% error vs.
    the true ellipsoidal shape, which is negligible for route ordering purposes.

    This is used by the greedy fallback (which has no access to road data) and
    by _closest_job_index (for coordinate matching). It is NOT used when
    Valhalla is available, because Valhalla computes actual road distances.

    The math:
      1. Convert lat/lon from degrees to radians.
      2. Compute the haversine of the central angle between the two points.
         haversine(theta) = sin^2(theta/2)
      3. Apply the haversine formula:
         a = sin^2(dLat/2) + cos(lat1) * cos(lat2) * sin^2(dLon/2)
         c = 2 * atan2(sqrt(a), sqrt(1-a))
         distance = R * c
    """
    # Mean radius of the Earth in metres (WGS84 approximation).
    R = 6371000  # Earth radius in metres

    # Convert latitude values from degrees to radians for trig functions.
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    # Differences in latitude and longitude, also in radians.
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    # 'a' is the square of half the chord length between the two points.
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    # 'c' is the angular distance in radians (the central angle).
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    # Multiply the angular distance by the Earth's radius to get metres.
    return R * c
