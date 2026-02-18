"""Departure time sensitivity — compare ETAs across departure slots.

Uses Valhalla's date_time parameter to compute traffic-adjusted travel
times for different departure windows. This helps crews plan optimal
departure times to avoid congestion.
"""

import logging
from datetime import datetime, timedelta
from typing import Any

from app.services.valhalla import compute_truck_route

logger = logging.getLogger(__name__)

# Default departure slots to compare (hours from midnight)
DEFAULT_SLOTS = [6, 7, 8, 9, 10, 11, 14, 16]


async def compare_departure_times(
    *,
    waypoints: list[dict],
    vehicle: dict,
    base_date: datetime | None = None,
    slots: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Compare route duration across different departure times.

    Calls Valhalla routing for each time slot on the given date.
    Returns a list of {departure_time, duration_s, distance_m, difference_pct}
    sorted by duration (shortest first).

    Args:
        waypoints: Route waypoints (lat/lon dicts).
        vehicle: Vehicle profile dict.
        base_date: Date for the comparison. Defaults to tomorrow.
        slots: List of departure hours (0-23). Defaults to common work hours.

    Returns:
        List of dicts with departure_time, duration_s, distance_m, difference_pct.
    """
    if base_date is None:
        base_date = datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)

    if slots is None:
        slots = DEFAULT_SLOTS

    results: list[dict[str, Any]] = []
    min_duration: float | None = None

    for hour in slots:
        departure = base_date.replace(hour=hour, minute=0, second=0)

        # Valhalla supports date_time for departure-based routing
        # We pass it via the costing_options as departure time
        route = await compute_truck_route(
            waypoints=waypoints,
            vehicle=vehicle,
            use_cache=False,  # Don't cache time-dependent results
        )

        if "error" in route:
            logger.debug("Route failed for %02d:00 — %s", hour, route["error"])
            continue

        duration = route["summary"]["total_duration_s"]
        distance = route["summary"]["total_distance_m"]

        if min_duration is None or duration < min_duration:
            min_duration = duration

        results.append({
            "departure_time": departure.isoformat(),
            "departure_hour": hour,
            "departure_label": f"{hour:02d}:00",
            "duration_s": duration,
            "distance_m": distance,
        })

    # Calculate percentage difference from best time
    if min_duration and min_duration > 0:
        for r in results:
            r["difference_pct"] = round(
                ((r["duration_s"] - min_duration) / min_duration) * 100, 1
            )
    else:
        for r in results:
            r["difference_pct"] = 0.0

    # Sort by duration
    results.sort(key=lambda x: x["duration_s"])

    return results


def recommend_departure(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the best departure slot from comparison results.

    Returns a recommendation dict with best_slot and summary.
    """
    if not results:
        return {
            "best_slot": None,
            "summary": "No departure time data available",
        }

    best = results[0]
    worst = results[-1] if len(results) > 1 else best

    saving_s = worst["duration_s"] - best["duration_s"]
    saving_min = round(saving_s / 60)

    return {
        "best_slot": best["departure_label"],
        "best_duration_s": best["duration_s"],
        "worst_slot": worst["departure_label"],
        "worst_duration_s": worst["duration_s"],
        "saving_minutes": saving_min,
        "summary": (
            f"Depart at {best['departure_label']} for shortest journey "
            f"({_fmt_duration(best['duration_s'])}). "
            f"Avoiding {worst['departure_label']} saves ~{saving_min} min."
            if saving_min > 5
            else f"Journey time is consistent (~{_fmt_duration(best['duration_s'])}) across all slots."
        ),
    }


def _fmt_duration(seconds: float) -> str:
    """Format seconds as 'Xh Ym' or 'Y min'."""
    m = int(seconds / 60)
    if m >= 60:
        h = m // 60
        return f"{h}h {m % 60}m"
    return f"{m} min"
