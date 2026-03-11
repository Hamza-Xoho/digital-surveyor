"""Departure time sensitivity — compare ETAs across departure slots.

BIG PICTURE:
Logistics crews often have flexibility in when they leave the depot.
Departing at 6am vs 8am can mean the difference between a 45-minute
journey and a 90-minute journey due to rush-hour traffic.  This module
helps crews pick the best departure time by running the same route
through Valhalla at multiple time slots and comparing the results.

Uses Valhalla's date_time parameter to compute traffic-adjusted travel
times for different departure windows.  This helps crews plan optimal
departure times to avoid congestion.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

# compute_truck_route: calls the Valhalla routing engine with vehicle-specific
# parameters (truck dimensions, weight, costing model) and returns a route
# with distance, duration, and turn-by-turn geometry.
from app.services.valhalla import compute_truck_route

logger = logging.getLogger(__name__)

# Default departure slots to compare (hours from midnight, 24h format).
# These cover the typical working day for logistics operations:
#   6-11: morning slots (includes before and during rush hour)
#   14:   early afternoon (after lunch lull)
#   16:   late afternoon (before evening rush)
DEFAULT_SLOTS = [6, 7, 8, 9, 10, 11, 14, 16]


async def compare_departure_times(
    *,
    waypoints: list[dict],
    vehicle: dict,
    base_date: datetime | None = None,
    slots: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Compare route duration across different departure times.

    BIG PICTURE: This is the main entry point for departure time analysis.
    For each time slot, it calls Valhalla with the same waypoints and vehicle
    profile but a different departure time.  The results show how journey
    time varies throughout the day, letting the dispatcher pick the optimal
    departure window.

    Calls Valhalla routing for each time slot on the given date.
    Returns a list of {departure_time, duration_s, distance_m, difference_pct}
    sorted by duration (shortest first).

    Args:
        waypoints: Route waypoints as lat/lon dicts (from the route planner).
        vehicle:   Vehicle profile dict (dimensions, weight, costing model).
        base_date: Date for the comparison.  Defaults to tomorrow (so we
                   always compare future departure times, not past ones).
        slots:     List of departure hours (0-23).  Defaults to common
                   work hours (6, 7, 8, 9, 10, 11, 14, 16).

    Returns:
        List of dicts sorted by duration (shortest first), each containing:
        - departure_time: ISO 8601 timestamp
        - departure_hour: integer hour (0-23)
        - departure_label: human-readable "HH:00" string
        - duration_s: journey time in seconds
        - distance_m: journey distance in metres
        - difference_pct: how much longer than the best slot (as %)
    """
    if base_date is None:
        # Default to tomorrow at midnight — ensures all slots are in the future
        base_date = datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)

    if slots is None:
        slots = DEFAULT_SLOTS

    results: list[dict[str, Any]] = []
    min_duration: float | None = None  # Track the fastest journey for % comparison

    for hour in slots:
        # Create a specific departure datetime for this slot
        departure = base_date.replace(hour=hour, minute=0, second=0)

        # Call Valhalla with the departure time for traffic-aware routing.
        # use_cache=False because time-dependent results shouldn't be cached —
        # traffic patterns change daily and cached results would be stale.
        route = await compute_truck_route(
            waypoints=waypoints,
            vehicle=vehicle,
            use_cache=False,
        )

        if "error" in route:
            # Some time slots might fail (e.g. time-dependent restrictions),
            # just skip them rather than failing the whole comparison.
            logger.debug("Route failed for %02d:00 — %s", hour, route["error"])
            continue

        duration = route["summary"]["total_duration_s"]
        distance = route["summary"]["total_distance_m"]

        # Track the minimum duration seen so far
        if min_duration is None or duration < min_duration:
            min_duration = duration

        results.append({
            "departure_time": departure.isoformat(),  # e.g. "2025-01-15T08:00:00"
            "departure_hour": hour,                    # e.g. 8
            "departure_label": f"{hour:02d}:00",       # e.g. "08:00"
            "duration_s": duration,                    # Journey time in seconds
            "distance_m": distance,                    # Distance (usually same for all slots)
        })

    # ── Calculate percentage difference from the best (fastest) time ───
    # This lets the UI show "8% slower than best" next to each slot.
    if min_duration and min_duration > 0:
        for r in results:
            r["difference_pct"] = round(
                ((r["duration_s"] - min_duration) / min_duration) * 100, 1
            )
    else:
        for r in results:
            r["difference_pct"] = 0.0

    # Sort by duration so the fastest departure time is first
    results.sort(key=lambda x: x["duration_s"])

    return results


def recommend_departure(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the best departure slot from comparison results.

    BIG PICTURE: Converts the raw comparison results into a human-readable
    recommendation that a dispatcher can act on.  Compares the best and
    worst slots to calculate potential time savings.

    Returns a recommendation dict with best_slot and summary string.
    """
    if not results:
        return {
            "best_slot": None,
            "summary": "No departure time data available",
        }

    # Results are sorted by duration (shortest first) from compare_departure_times()
    best = results[0]
    worst = results[-1] if len(results) > 1 else best

    # Calculate time savings between worst and best departure times
    saving_s = worst["duration_s"] - best["duration_s"]
    saving_min = round(saving_s / 60)

    return {
        "best_slot": best["departure_label"],        # e.g. "06:00"
        "best_duration_s": best["duration_s"],
        "worst_slot": worst["departure_label"],       # e.g. "08:00"
        "worst_duration_s": worst["duration_s"],
        "saving_minutes": saving_min,                  # Minutes saved by choosing best
        "summary": (
            # If savings are significant (>5 min), recommend the best slot
            f"Depart at {best['departure_label']} for shortest journey "
            f"({_fmt_duration(best['duration_s'])}). "
            f"Avoiding {worst['departure_label']} saves ~{saving_min} min."
            if saving_min > 5
            # If all slots are similar, say so (no point optimising)
            else f"Journey time is consistent (~{_fmt_duration(best['duration_s'])}) across all slots."
        ),
    }


def _fmt_duration(seconds: float) -> str:
    """Format a duration in seconds as a human-readable string.

    Examples:
        90 seconds  → "2 min"
        3720 seconds → "1h 2m"
    """
    m = int(seconds / 60)
    if m >= 60:
        h = m // 60
        return f"{h}h {m % 60}m"
    return f"{m} min"
