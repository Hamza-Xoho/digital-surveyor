"""Assessment heatmap — aggregate constraint data for dashboard overlay.

Provides endpoints to generate heatmap data from accumulated route
assessments and driver feedback, showing historically problematic
streets and areas.
"""

import logging
from typing import Any

import sqlalchemy as sa
from sqlmodel import Session, select, func

from app.models import DriverFeedback, Job, RouteConstraint, RouteLeg

logger = logging.getLogger(__name__)


def get_constraint_heatmap(
    *,
    session: Session,
    owner_id: Any | None = None,
    constraint_type: str | None = None,
    severity: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Generate heatmap data from accumulated route constraints.

    Returns a list of {lat, lon, severity, constraint_type, weight}
    entries suitable for rendering as a Leaflet heatmap overlay.

    Args:
        session: Database session.
        owner_id: Filter by user (None = all users for admin).
        constraint_type: Filter by constraint type (height, width, etc.).
        severity: Filter by severity (RED, AMBER).
        limit: Max number of points to return.

    Returns:
        List of heatmap point dicts.
    """
    # Join RouteConstraint with RouteLeg to get coordinates
    stmt = (
        select(
            RouteConstraint.constraint_type,
            RouteConstraint.severity,
            RouteConstraint.measured_value,
            RouteConstraint.detail,
            RouteLeg.dest_lat,
            RouteLeg.dest_lon,
        )
        .join(RouteLeg, RouteConstraint.leg_id == RouteLeg.id)
    )

    if owner_id:
        from app.models import Route
        stmt = stmt.join(Route, RouteLeg.route_id == Route.id).where(
            Route.owner_id == owner_id
        )

    if constraint_type:
        stmt = stmt.where(RouteConstraint.constraint_type == constraint_type)

    if severity:
        stmt = stmt.where(RouteConstraint.severity == severity)

    stmt = stmt.limit(limit)
    rows = session.exec(stmt).all()

    # Weight: RED=1.0, AMBER=0.5, GREEN=0.2
    severity_weights = {"RED": 1.0, "AMBER": 0.5, "GREEN": 0.2}

    points = []
    for row in rows:
        c_type, sev, measured, detail, lat, lon = row
        if lat is not None and lon is not None:
            points.append({
                "lat": lat,
                "lon": lon,
                "severity": sev,
                "constraint_type": c_type,
                "weight": severity_weights.get(sev, 0.3),
                "detail": detail,
                "measured_value": measured,
            })

    return points


def get_feedback_heatmap(
    *,
    session: Session,
    owner_id: Any | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Generate heatmap data from driver feedback reports.

    Returns geolocated feedback entries with severity weighting.
    """
    stmt = select(DriverFeedback).where(
        DriverFeedback.latitude.isnot(None),  # type: ignore[union-attr]
        DriverFeedback.longitude.isnot(None),  # type: ignore[union-attr]
    )

    if owner_id:
        stmt = stmt.join(Job, DriverFeedback.job_id == Job.id).where(
            Job.owner_id == owner_id
        )

    stmt = stmt.limit(limit)
    results = session.exec(stmt).all()

    severity_weights = {"RED": 1.0, "AMBER": 0.5, "GREEN": 0.2}
    difficulty_weights = {"hard": 1.0, "moderate": 0.5, "easy": 0.2}

    points = []
    for fb in results:
        weight = severity_weights.get(fb.reported_severity or "", 0.3)
        weight = max(weight, difficulty_weights.get(fb.access_difficulty or "", 0.3))

        points.append({
            "lat": fb.latitude,
            "lon": fb.longitude,
            "severity": fb.reported_severity,
            "constraint_type": fb.constraint_type,
            "access_difficulty": fb.access_difficulty,
            "weight": weight,
            "description": fb.description,
            "driver": fb.driver_name,
        })

    return points


def get_hotspot_summary(
    *,
    session: Session,
    owner_id: Any | None = None,
    top_n: int = 10,
) -> list[dict[str, Any]]:
    """Get a summary of the most problematic constraint locations.

    Groups constraints by approximate location and returns the top N
    hotspots with frequency counts.
    """
    # Use rounded coordinates for grouping (approx 100m precision)
    stmt = (
        select(
            func.round(RouteLeg.dest_lat.cast(sa.Numeric), 3).label("lat"),  # type: ignore
            func.round(RouteLeg.dest_lon.cast(sa.Numeric), 3).label("lon"),  # type: ignore
            RouteConstraint.constraint_type,
            func.count().label("count"),
            func.max(RouteConstraint.severity).label("worst_severity"),
        )
        .join(RouteLeg, RouteConstraint.leg_id == RouteLeg.id)
        .group_by("lat", "lon", RouteConstraint.constraint_type)
        .order_by(func.count().desc())
        .limit(top_n)
    )

    try:
        rows = session.exec(stmt).all()

        return [
            {
                "lat": float(row[0]) if row[0] else None,
                "lon": float(row[1]) if row[1] else None,
                "constraint_type": row[2],
                "count": row[3],
                "worst_severity": row[4],
            }
            for row in rows
        ]
    except Exception:
        logger.debug("Hotspot summary query failed")
        return []
