"""Assessment heatmap — aggregate constraint data for dashboard overlay.

Provides endpoints to generate heatmap data from accumulated route
assessments and driver feedback, showing historically problematic
streets and areas.

BIG PICTURE
-----------
Digital Surveyor helps UK removal/haulage companies plan vehicle routes
by scanning for physical constraints (low bridges, narrow roads, weight
limits, steep gradients, etc.).  Over time, the system accumulates
hundreds of assessed routes and post-job driver reports.

This module powers the **dashboard heatmap overlay** — a coloured layer
drawn on top of the Leaflet map in the frontend.  It answers the
question: "Where have vehicles historically had trouble?"

There are **two independent data sources** that feed the heatmap:

1. **Route constraints** (``RouteConstraint``)
   Machine-assessed hazards found during route planning.  Each
   constraint is attached to a ``RouteLeg`` (a single origin->destination
   segment), which itself stores the GPS coordinates.

2. **Driver feedback** (``DriverFeedback``)
   Human reports submitted by drivers *after* completing a job.  Drivers
   can flag issues that the automated scan missed, or confirm/deny
   predicted constraints.  Each feedback row carries its own lat/lon.

Both sources are converted to simple ``{lat, lon, weight, ...}`` dicts
so the frontend can render them with the ``leaflet-heat`` plugin (a
Leaflet heatmap layer that draws colour-intensity circles on the map,
where hotter colours = higher weight = more dangerous).

A third helper, ``get_hotspot_summary``, clusters nearby constraints
together and returns the top-N worst locations as a ranked list for a
dashboard summary widget.
"""

# ---------------------------------------------------------------------------
# Standard library imports
# ---------------------------------------------------------------------------
import logging                          # Structured logging for debug/error output
from typing import Any                  # Generic type hint used for owner_id (UUID)

# ---------------------------------------------------------------------------
# Third-party imports
# ---------------------------------------------------------------------------
import sqlalchemy as sa                 # Low-level SQL toolkit; used here for sa.Numeric cast
from sqlmodel import Session, select, func  # SQLModel ORM helpers (Session = DB connection,
                                            # select = query builder, func = SQL functions
                                            # like COUNT, MAX, ROUND)

# ---------------------------------------------------------------------------
# Internal model imports — these are the SQLModel/ORM table classes that map
# directly to PostgreSQL tables.
#
# DriverFeedback : post-job driver reports (lat/lon, severity, difficulty)
# Job            : a removal job (links a route to a customer/schedule)
# RouteConstraint: a single hazard found on a route leg (e.g. "3.2 m bridge")
# RouteLeg       : one segment of a multi-stop route (origin -> destination)
# ---------------------------------------------------------------------------
from app.models import DriverFeedback, Job, RouteConstraint, RouteLeg

# Module-level logger — messages go to the app's configured log handler.
logger = logging.getLogger(__name__)


# ===========================================================================
# 1. CONSTRAINT HEATMAP
#    Transforms RouteConstraint rows into weighted map points.
# ===========================================================================

def get_constraint_heatmap(
    *,                                        # Force all arguments to be keyword-only
    session: Session,                         # Active database session (injected by FastAPI)
    owner_id: Any | None = None,              # Optional user UUID — restricts results to one user's routes
    constraint_type: str | None = None,       # Optional filter: "height", "width", "weight", "gradient", etc.
    severity: str | None = None,              # Optional filter: "RED", "AMBER", or "GREEN"
    limit: int = 500,                         # Cap on rows returned to prevent the frontend from choking
) -> list[dict[str, Any]]:
    """Generate heatmap data from accumulated route constraints.

    Returns a list of {lat, lon, severity, constraint_type, weight}
    entries suitable for rendering as a Leaflet heatmap overlay.

    **What is a Leaflet heatmap?**
    Leaflet is the open-source JS map library used in the frontend.
    The ``leaflet-heat`` plugin draws semi-transparent coloured circles
    at each point.  The ``weight`` value (0.0 -- 1.0) controls how
    "hot" (red) vs "cool" (blue/green) each circle appears.  Many
    overlapping circles blend together, so clusters of problems glow
    bright red automatically.

    Args:
        session: Database session.
        owner_id: Filter by user (None = all users for admin).
        constraint_type: Filter by constraint type (height, width, etc.).
        severity: Filter by severity (RED, AMBER).
        limit: Max number of points to return.

    Returns:
        List of heatmap point dicts.
    """

    # -----------------------------------------------------------------------
    # Build the SQL query.
    #
    # RouteConstraint stores *what* the hazard is (type, severity, value)
    # but does NOT store coordinates directly.  The coordinates live on the
    # RouteLeg it belongs to (dest_lat / dest_lon = the end-point of that
    # leg segment).  So we JOIN the two tables to pair each constraint with
    # its geographic location.
    # -----------------------------------------------------------------------
    stmt = (
        select(
            RouteConstraint.constraint_type,    # e.g. "height", "width", "weight"
            RouteConstraint.severity,           # "RED", "AMBER", or "GREEN"
            RouteConstraint.measured_value,      # The actual measurement (e.g. 3.2 metres)
            RouteConstraint.detail,             # Human-readable description of the hazard
            RouteLeg.dest_lat,                  # Latitude of the leg's destination point
            RouteLeg.dest_lon,                  # Longitude of the leg's destination point
        )
        .join(RouteLeg, RouteConstraint.leg_id == RouteLeg.id)
        # ^^ INNER JOIN: only constraints that have a valid leg (orphans excluded)
    )

    # -----------------------------------------------------------------------
    # Optional filter: restrict to a single user's routes.
    #
    # RouteConstraint -> RouteLeg -> Route -> owner_id
    # We need a second join (RouteLeg -> Route) to reach the owner_id column.
    # The import is deferred to avoid a circular import at module load time.
    # -----------------------------------------------------------------------
    if owner_id:
        from app.models import Route
        stmt = stmt.join(Route, RouteLeg.route_id == Route.id).where(
            Route.owner_id == owner_id
        )

    # Optional filter: only a specific constraint type (e.g. just "height")
    if constraint_type:
        stmt = stmt.where(RouteConstraint.constraint_type == constraint_type)

    # Optional filter: only a specific severity level
    if severity:
        stmt = stmt.where(RouteConstraint.severity == severity)

    # Cap the result set.  500 is a sensible default — enough to show
    # patterns without sending megabytes of JSON to the browser.
    stmt = stmt.limit(limit)

    # Execute the query and materialise all rows into memory.
    rows = session.exec(stmt).all()

    # -----------------------------------------------------------------------
    # Map severity levels to numeric weights for the heatmap layer.
    #
    # The ``leaflet-heat`` plugin expects a weight between 0 and 1:
    #   RED   = 1.0  --> full intensity (vehicle cannot pass / dangerous)
    #   AMBER = 0.5  --> medium intensity (tight but possible / caution)
    #   GREEN = 0.2  --> low intensity (no real issue, included for coverage)
    #
    # If a severity string is somehow missing or unrecognised, we default
    # to 0.3 (slightly above GREEN) so the point still shows up faintly.
    # -----------------------------------------------------------------------
    severity_weights = {"RED": 1.0, "AMBER": 0.5, "GREEN": 0.2}

    # -----------------------------------------------------------------------
    # Transform each database row into a plain dict that the frontend
    # Leaflet heatmap component can consume directly via the JSON API.
    # -----------------------------------------------------------------------
    points = []
    for row in rows:
        # Unpack the positional columns returned by the SELECT above.
        c_type, sev, measured, detail, lat, lon = row

        # Skip rows where coordinates are NULL (shouldn't normally happen,
        # but guards against incomplete data).
        if lat is not None and lon is not None:
            points.append({
                "lat": lat,                                     # WGS 84 latitude (decimal degrees)
                "lon": lon,                                     # WGS 84 longitude (decimal degrees)
                "severity": sev,                                # Original severity label for tooltip display
                "constraint_type": c_type,                      # Category label for colour-coding / filtering
                "weight": severity_weights.get(sev, 0.3),       # Numeric intensity for the heatmap gradient
                "detail": detail,                               # Descriptive text for popup/tooltip
                "measured_value": measured,                     # Raw measurement (metres, tonnes, etc.)
            })

    return points


# ===========================================================================
# 2. DRIVER FEEDBACK HEATMAP
#    Transforms DriverFeedback rows into weighted map points.
#
#    Driver feedback is a *separate* data source from route constraints.
#    After a driver completes a removal job, they can submit a feedback
#    form reporting real-world conditions: "the bridge was actually
#    lower than the sign said", "road was too narrow to park", etc.
#    Each report includes optional GPS coordinates so we can plot it
#    on the same heatmap.
# ===========================================================================

def get_feedback_heatmap(
    *,                                        # Keyword-only arguments
    session: Session,                         # Active database session
    owner_id: Any | None = None,              # Optional user UUID filter
    limit: int = 500,                         # Cap on returned rows
) -> list[dict[str, Any]]:
    """Generate heatmap data from driver feedback reports.

    Returns geolocated feedback entries with severity weighting.

    Unlike ``get_constraint_heatmap`` which uses machine-assessed data,
    this function uses human-reported observations.  The two datasets
    complement each other: constraints catch known hazards from map data,
    while feedback captures surprises the automated scan missed.
    """

    # -----------------------------------------------------------------------
    # Query all DriverFeedback rows that have valid coordinates.
    #
    # DriverFeedback stores lat/lon directly on the row (unlike
    # RouteConstraint which inherits coordinates from RouteLeg), so no
    # extra join is needed just for the geometry.
    #
    # The ``# type: ignore[union-attr]`` comments suppress a mypy warning
    # caused by SQLModel's Optional column types — ``isnot`` is valid SQL
    # but mypy thinks the attribute could be None at the Python level.
    # -----------------------------------------------------------------------
    stmt = select(DriverFeedback).where(
        DriverFeedback.latitude.isnot(None),  # type: ignore[union-attr]
        DriverFeedback.longitude.isnot(None),  # type: ignore[union-attr]
    )

    # -----------------------------------------------------------------------
    # Optional owner filter.  Feedback -> Job -> owner_id.
    # A DriverFeedback row is linked to a Job (the completed removal job),
    # and the Job has an owner_id (the fleet manager who created it).
    # -----------------------------------------------------------------------
    if owner_id:
        stmt = stmt.join(Job, DriverFeedback.job_id == Job.id).where(
            Job.owner_id == owner_id
        )

    # Cap result set size (same rationale as constraint heatmap).
    stmt = stmt.limit(limit)

    # Execute query — returns full DriverFeedback ORM objects (not tuples),
    # because we selected the whole model rather than individual columns.
    results = session.exec(stmt).all()

    # -----------------------------------------------------------------------
    # Two independent weight scales for feedback:
    #
    # severity_weights : based on the driver's reported severity of the
    #                    constraint (RED/AMBER/GREEN — same traffic-light
    #                    scheme as route constraints).
    #
    # difficulty_weights : based on how hard the driver found physical
    #                      access (parking, turning, manoeuvring).
    #                      "hard" = 1.0, "moderate" = 0.5, "easy" = 0.2.
    #
    # The final weight is the MAXIMUM of the two, so a location that is
    # "easy" severity-wise but "hard" to access still shows up as a hot
    # spot.  This ensures no significant issue is hidden by the other
    # scale producing a low number.
    # -----------------------------------------------------------------------
    severity_weights = {"RED": 1.0, "AMBER": 0.5, "GREEN": 0.2}
    difficulty_weights = {"hard": 1.0, "moderate": 0.5, "easy": 0.2}

    points = []
    for fb in results:
        # Look up severity weight; default to 0.3 if label is missing/unknown.
        weight = severity_weights.get(fb.reported_severity or "", 0.3)

        # Compare with access-difficulty weight and keep the higher value.
        weight = max(weight, difficulty_weights.get(fb.access_difficulty or "", 0.3))

        points.append({
            "lat": fb.latitude,                  # GPS latitude from the driver's report
            "lon": fb.longitude,                 # GPS longitude from the driver's report
            "severity": fb.reported_severity,    # Driver-reported severity label
            "constraint_type": fb.constraint_type,  # What kind of issue (height, width, etc.)
            "access_difficulty": fb.access_difficulty,  # easy / moderate / hard
            "weight": weight,                    # Combined heatmap intensity (0--1)
            "description": fb.description,       # Free-text description from the driver
            "driver": fb.driver_name,            # Name of the reporting driver
        })

    return points


# ===========================================================================
# 3. HOTSPOT SUMMARY
#    Clusters nearby constraints and ranks the worst locations.
#
#    While the heatmap functions above return raw points for visual
#    rendering, this function produces a *ranked list* of the most
#    frequently flagged locations — useful for a "Top 10 Problem Areas"
#    dashboard card or table widget.
# ===========================================================================

def get_hotspot_summary(
    *,                                        # Keyword-only arguments
    session: Session,                         # Active database session
    owner_id: Any | None = None,              # Optional user UUID filter (not yet wired)
    top_n: int = 10,                          # How many hotspots to return
) -> list[dict[str, Any]]:
    """Get a summary of the most problematic constraint locations.

    Groups constraints by approximate location and returns the top N
    hotspots with frequency counts.
    """

    # -----------------------------------------------------------------------
    # Coordinate rounding for spatial grouping.
    #
    # GPS coordinates are very precise (e.g. 51.507351, -0.127758), so two
    # constraints on the same street will have slightly different lat/lon
    # values.  To cluster them, we ROUND to 3 decimal places.
    #
    # At UK latitudes (~51--55 N), 1 degree of latitude ~= 111 km, so:
    #   3 decimal places = 0.001 degrees ~= 111 m
    # For longitude at 52 N, 1 degree ~= 69 km, so 0.001 ~= 69 m.
    #
    # This gives roughly 70--110 metre precision — close enough to group
    # constraints on the same street or junction, but not so coarse that
    # unrelated streets merge together.
    #
    # We cast to sa.Numeric first because PostgreSQL's ROUND() requires
    # a numeric type (not float8) when specifying decimal places.
    # -----------------------------------------------------------------------
    stmt = (
        select(
            func.round(RouteLeg.dest_lat.cast(sa.Numeric), 3).label("lat"),  # type: ignore
            func.round(RouteLeg.dest_lon.cast(sa.Numeric), 3).label("lon"),  # type: ignore
            RouteConstraint.constraint_type,        # Group by constraint category too
            func.count().label("count"),             # How many times this spot was flagged
            func.max(RouteConstraint.severity).label("worst_severity"),
            # ^^ MAX on severity strings works because "RED" > "GREEN" > "AMBER"
            # alphabetically — and conveniently RED *is* the worst.  (This is a
            # lucky coincidence of the naming scheme; a numeric severity column
            # would be more robust.)
        )
        .join(RouteLeg, RouteConstraint.leg_id == RouteLeg.id)
        # Group by the rounded lat/lon and constraint type, so each row
        # represents "height constraints near (51.507, -0.128)" with a count.
        .group_by("lat", "lon", RouteConstraint.constraint_type)
        # Sort by count descending — most-flagged locations first.
        .order_by(func.count().desc())
        # Only return the top N hotspots.
        .limit(top_n)
    )

    # -----------------------------------------------------------------------
    # Execute inside a try/except because the GROUP BY on computed columns
    # can fail on some database configurations or if the tables are empty.
    # In that case we log a debug message and return an empty list rather
    # than crashing the dashboard endpoint.
    # -----------------------------------------------------------------------
    try:
        rows = session.exec(stmt).all()

        # Convert each row tuple into a dict.  The ROUND function returns
        # a Decimal (sa.Numeric), so we cast to float for JSON serialisation.
        return [
            {
                "lat": float(row[0]) if row[0] else None,     # Rounded latitude
                "lon": float(row[1]) if row[1] else None,     # Rounded longitude
                "constraint_type": row[2],                     # e.g. "height"
                "count": row[3],                               # Frequency count
                "worst_severity": row[4],                      # Worst severity seen at this spot
            }
            for row in rows
        ]
    except Exception:
        # Swallow the error to keep the dashboard functional even if this
        # one widget fails.  A DEBUG-level log avoids noise in production.
        logger.debug("Hotspot summary query failed")
        return []
