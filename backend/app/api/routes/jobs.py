"""Job management API endpoints.

CRUD for removal jobs linking routes, customers, and schedules.
Includes departure time comparison and multi-job optimisation.
"""

# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the largest route file in the application. It implements the
# REST API for "removal jobs" -- the central business entity.
#
# A removal job represents a real-world furniture removal or delivery assignment.
# Each job ties together:
#   - A customer (name, email, phone)
#   - A pickup postcode and a destination postcode (UK postcodes)
#   - An optional pre-computed Route (which itself contains legs and assessments
#     for road constraints like height/weight/width limits)
#   - Scheduling data (date, preferred departure time, crew details)
#   - A vehicle class (e.g. "7.5t", "18t") that determines which constraints
#     matter along the route
#
# Beyond basic CRUD, this module exposes several analytical / operational
# endpoints that help dispatchers and drivers plan their day:
#
#   1. Driver feedback  -- after completing a job, a driver can record what
#      they actually encountered on-site (road conditions, parking, access
#      difficulty). This feedback loop lets the system learn from ground
#      truth and improve future assessments.
#
#   2. Departure time comparison  -- uses the HERE Routing API to simulate
#      the same trip at different times of day, so the dispatcher can pick
#      the slot with the least traffic.
#
#   3. Parking check  -- queries the Overpass (OpenStreetMap) API for parking
#      restrictions near the pickup location, and generates advice on whether
#      a parking suspension should be requested from the local council.
#
#   4. Multi-job optimisation  -- given a set of jobs for a single day, solves
#      a Travelling Salesman Problem (TSP) via Valhalla's optimized_route
#      endpoint to find the most efficient visiting order.
#
#   5. Heatmap data  -- returns geo-located constraint and feedback data so
#      the frontend can render coloured overlays on a Leaflet map:
#        - constraint heatmap: all known physical restrictions (low bridges,
#          weight limits, narrow roads) within the user's data
#        - feedback heatmap: all driver-reported issues
#        - hotspot analysis: clusters of recurring access problems
#
# Authentication: every endpoint requires a logged-in user (CurrentUser).
# Authorisation: users can only access their own jobs (owner_id check).
# =============================================================================

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

# CurrentUser is a FastAPI dependency that extracts the authenticated user from
# the request (typically from a JWT bearer token). SessionDep provides a
# SQLModel database session scoped to the request lifecycle.
from app.api.deps import CurrentUser, SessionDep

# CRUD helpers live in a dedicated module to keep route handlers thin.
# Each function maps to a single database operation (create, read, list, etc.).
from app.crud import (
    create_driver_feedback,
    create_job,
    delete_job,
    get_job,
    list_driver_feedback,
    list_jobs,
    update_job,
)

# Service modules encapsulate external API calls and business logic:
# - departure_time: queries HERE API for travel time at multiple departure slots
# - heatmap: aggregates geo-located constraint/feedback data for map overlays
# - parking_suspension: queries Overpass API for parking restrictions
# - route_optimisation: calls Valhalla's TSP solver for multi-stop ordering
# - vehicles: returns vehicle profiles (dimensions, weight) used for routing
from app.services.departure_time import compare_departure_times, recommend_departure
from app.services.heatmap import get_constraint_heatmap, get_feedback_heatmap, get_hotspot_summary
from app.services.parking_suspension import detect_parking_restrictions, get_suspension_advice
from app.services.route_optimisation import optimise_job_order
from app.services.vehicles import get_vehicles

# All endpoints in this module are grouped under the /api/v1/jobs path.
# The "jobs" tag groups them together in the auto-generated OpenAPI docs.
router = APIRouter(prefix="/jobs", tags=["jobs"])


# =============================================================================
# Request / Response Pydantic models
# =============================================================================
# These models define the shape of JSON request bodies. FastAPI automatically
# validates incoming payloads against them and returns 422 errors on mismatch.
# Using Pydantic models (rather than raw dicts) gives us type safety, automatic
# docs, and clear API contracts.
# =============================================================================


class JobCreateRequest(BaseModel):
    """Fields required (and optional) when creating a new removal job.

    At minimum the dispatcher must provide the customer name and the two
    postcodes (pickup and destination). Everything else can be filled in
    later via PATCH.
    """
    customer_name: str                          # Who the removal is for
    pickup_postcode: str                        # UK postcode of the collection address
    destination_postcode: str                   # UK postcode of the delivery address
    customer_email: str | None = None           # Optional contact email
    customer_phone: str | None = None           # Optional contact phone
    route_id: str | None = None                 # Link to a pre-computed Route (UUID as string)
    questionnaire_id: str | None = None         # Link to a customer survey / access questionnaire
    scheduled_date: datetime | None = None      # When the job is planned
    departure_time: str | None = None           # Preferred departure time (e.g. "08:00")
    crew_size: int = 2                          # Number of crew members (default 2-man team)
    crew_names: str | None = None               # Comma-separated crew member names
    vehicle_class: str | None = None            # Vehicle type, e.g. "7.5t", "18t" -- determines constraint thresholds
    notes: str | None = None                    # Free-text notes for the crew
    estimated_duration_s: float | None = None   # Estimated job duration in seconds


class JobUpdateRequest(BaseModel):
    """Fields that can be patched on an existing job.

    All fields are optional because PATCH semantics mean "only update what
    is provided". We use model_dump(exclude_unset=True) later to ignore
    fields that the caller did not include in the request body.
    """
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    scheduled_date: datetime | None = None
    departure_time: str | None = None
    crew_size: int | None = None
    crew_names: str | None = None
    vehicle_class: str | None = None
    status: str | None = None                   # Lifecycle status: "pending" -> "in_progress" -> "completed"
    notes: str | None = None
    actual_duration_s: float | None = None      # Filled in after completion -- how long the job actually took


class FeedbackCreateRequest(BaseModel):
    """Driver feedback submitted after visiting a job site.

    This is the ground-truth mechanism: drivers record what they actually
    found on-site, which may confirm or contradict the automated assessment
    data. Over time this feedback improves future route assessments.
    """
    driver_name: str                                # Who is submitting the feedback
    constraint_type: str | None = None              # What kind of constraint was encountered (e.g. "height", "weight", "width")
    reported_severity: str | None = None            # How severe it was (e.g. "low", "medium", "high")
    latitude: float | None = None                   # GPS lat of the issue location
    longitude: float | None = None                  # GPS lon of the issue location
    description: str | None = None                  # Free-text description of what was found
    actual_measurement: float | None = None         # Measured value in metres/tonnes (e.g. actual bridge height)
    road_condition: str | None = None               # Surface quality: "good", "poor", "damaged", etc.
    access_difficulty: str | None = None            # How hard it was to reach the property: "easy", "moderate", "difficult"
    parking_available: bool | None = None           # Was there somewhere to park the removal vehicle?
    parking_notes: str | None = None                # Details about parking situation
    recommendations: str | None = None              # Driver's advice for future crews visiting this address
    overall_rating: int | None = None               # 1-5 star rating of overall site accessibility


class OptimiseRequest(BaseModel):
    """Request body for the multi-job route optimisation endpoint.

    The caller provides a list of job IDs (typically all jobs scheduled for
    one day) and optionally a vehicle class. The backend geocodes each job's
    pickup postcode and feeds the coordinates into Valhalla's TSP solver.
    """
    job_ids: list[str]                          # UUIDs of the jobs to include in the optimised run
    vehicle_class: str | None = None            # Vehicle class constrains which roads are usable


# =============================================================================
# Job CRUD endpoints
# =============================================================================


@router.post("/")
def create_new_job(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    body: JobCreateRequest,
) -> dict[str, Any]:
    """Create a new removal job.

    The job is associated with the currently authenticated user (owner_id).
    If a route_id or questionnaire_id is provided as a string, it is
    converted to a UUID before being stored.
    """
    job = create_job(
        session=session,
        owner_id=current_user.id,               # Tie this job to the logged-in user
        customer_name=body.customer_name,
        pickup_postcode=body.pickup_postcode,
        destination_postcode=body.destination_postcode,
        customer_email=body.customer_email,
        customer_phone=body.customer_phone,
        # route_id and questionnaire_id arrive as strings from JSON; convert
        # to proper UUIDs for the database foreign key columns.
        route_id=uuid.UUID(body.route_id) if body.route_id else None,
        questionnaire_id=uuid.UUID(body.questionnaire_id) if body.questionnaire_id else None,
        scheduled_date=body.scheduled_date,
        departure_time=body.departure_time,
        crew_size=body.crew_size,
        crew_names=body.crew_names,
        vehicle_class=body.vehicle_class,
        notes=body.notes,
        estimated_duration_s=body.estimated_duration_s,
    )
    # Convert the SQLModel object to a plain dict for JSON serialisation.
    return _job_to_dict(job)


@router.get("/")
def list_user_jobs(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    status: str | None = None,          # Optional filter: only return jobs with this status
    skip: int = 0,                      # Pagination offset (number of records to skip)
    limit: int = 100,                   # Pagination page size (max records to return)
) -> dict[str, Any]:
    """List jobs for the current user.

    Supports pagination (skip/limit) and optional status filtering.
    Returns both the page of results and the total count so the frontend
    can render pagination controls.
    """
    items, total = list_jobs(
        session=session,
        owner_id=current_user.id,       # Only return this user's jobs (tenant isolation)
        status=status,
        skip=skip,
        limit=limit,
    )
    return {
        "data": [_job_to_dict(j) for j in items],  # Serialise each job to a dict
        "count": total,                              # Total matching jobs (ignoring skip/limit)
    }


@router.get("/{job_id}")
def get_job_detail(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,                  # FastAPI auto-parses the path param to a UUID
) -> dict[str, Any]:
    """Get job details including all associated driver feedback.

    This is the "detail" view: it returns the full job record plus an
    embedded list of every feedback entry submitted against it.
    """
    job = get_job(session=session, job_id=job_id)

    # Ownership check: ensure the job exists and belongs to the caller.
    # We deliberately return 404 (not 403) to avoid leaking whether
    # a job exists for another user.
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    result = _job_to_dict(job)
    # Attach all driver feedback entries for this job as a nested list.
    result["feedback"] = [
        _feedback_to_dict(fb)
        for fb in list_driver_feedback(session=session, job_id=job_id)
    ]
    return result


@router.patch("/{job_id}")
def update_job_details(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
    body: JobUpdateRequest,
) -> dict[str, Any]:
    """Update a job (partial update / PATCH semantics).

    Only fields explicitly included in the request body are updated.
    If the status is being set to "completed", we automatically stamp
    completed_at with the current server time (unless the caller already
    provided one).
    """
    # exclude_unset=True is crucial: it means fields the caller did NOT send
    # in the JSON body are excluded from the dict, so we don't accidentally
    # overwrite existing values with None.
    updates = body.model_dump(exclude_unset=True)

    # Handle completion: auto-set the completed_at timestamp when a job
    # transitions to "completed" status. This saves the frontend from
    # having to compute and send the timestamp itself.
    if updates.get("status") == "completed" and "completed_at" not in updates:
        updates["completed_at"] = datetime.now()

    # The CRUD function performs the ownership check internally and returns
    # None if the job doesn't exist or doesn't belong to this user.
    job = update_job(
        session=session,
        job_id=job_id,
        owner_id=current_user.id,
        **updates,                  # Spread the dict as keyword arguments
    )
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_to_dict(job)


@router.delete("/{job_id}")
def delete_user_job(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, str]:
    """Delete a job.

    The CRUD function handles both the existence check and the ownership
    check. Returns a simple confirmation message on success.
    """
    if not delete_job(session=session, job_id=job_id, owner_id=current_user.id):
        raise HTTPException(status_code=404, detail="Job not found")
    return {"message": "Job deleted"}


# =============================================================================
# Feedback endpoints
# =============================================================================
# These endpoints let drivers submit and retrieve ground-truth observations
# about conditions they encountered at a job site. Feedback is keyed to a
# specific job, and each job can have multiple feedback entries (e.g. one
# per crew member, or one per leg of the journey).
# =============================================================================


@router.post("/{job_id}/feedback")
def submit_feedback(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
    body: FeedbackCreateRequest,
) -> dict[str, Any]:
    """Submit driver feedback for a job.

    The driver records what they actually encountered: road conditions,
    parking availability, access difficulty, and any physical constraint
    measurements (e.g. a bridge was actually 3.8m, not the 4.0m listed).
    This data feeds into the feedback heatmap and hotspot analysis, and
    can be used to correct automated assessment data over time.
    """
    # Verify the job exists and belongs to the authenticated user before
    # allowing feedback submission.
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    fb = create_driver_feedback(
        session=session,
        job_id=job_id,
        driver_name=body.driver_name,
        constraint_type=body.constraint_type,
        reported_severity=body.reported_severity,
        latitude=body.latitude,
        longitude=body.longitude,
        description=body.description,
        actual_measurement=body.actual_measurement,
        road_condition=body.road_condition,
        access_difficulty=body.access_difficulty,
        parking_available=body.parking_available,
        parking_notes=body.parking_notes,
        recommendations=body.recommendations,
        overall_rating=body.overall_rating,
    )
    return _feedback_to_dict(fb)


@router.get("/{job_id}/feedback")
def list_job_feedback(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """List all feedback entries for a specific job.

    Returns a flat list (not paginated) because the number of feedback
    entries per job is expected to be small (typically 1-3 per job).
    """
    # Ownership check: must own the job to see its feedback.
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    feedback = list_driver_feedback(session=session, job_id=job_id)
    return [_feedback_to_dict(fb) for fb in feedback]


# =============================================================================
# Departure time comparison endpoint
# =============================================================================
# This endpoint helps dispatchers pick the best time to leave the depot.
# It constructs a 3-waypoint route (office -> pickup -> destination) and
# queries the HERE Routing API for estimated travel times at several
# departure slots throughout the day (e.g. 06:00, 07:00, 08:00, ...).
# The response includes all slots plus a recommended best slot.
# =============================================================================


@router.post("/{job_id}/departure-times")
async def compare_departure_slots(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Compare departure times for a job's route.

    Simulates the full journey (office -> pickup -> destination) at
    multiple departure times using the HERE API. Returns each time slot's
    estimated duration and a recommendation for the optimal departure.

    This is an async endpoint because it makes HTTP calls to external APIs
    (geocoding and HERE routing).
    """
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    # Lazy import: geocode_postcode is only needed for this endpoint and
    # the parking/optimise endpoints. Importing at call time avoids
    # circular import issues and keeps the module's top-level imports clean.
    from app.services.geocoding import geocode_postcode

    # Convert the job's UK postcodes into latitude/longitude coordinates
    # so we can feed them to the routing API.
    try:
        pickup = await geocode_postcode(job.pickup_postcode)
        dest = await geocode_postcode(job.destination_postcode)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not geocode job postcodes")

    # Build the 3-waypoint route: start at the company depot (office),
    # drive to the pickup address, then drive to the destination.
    # The office coordinates come from application settings (env vars).
    waypoints = [
        {"lat": settings.DEFAULT_OFFICE_LAT, "lon": settings.DEFAULT_OFFICE_LON},
        {"lat": pickup["latitude"], "lon": pickup["longitude"]},
        {"lat": dest["latitude"], "lon": dest["longitude"]},
    ]

    # Look up the vehicle profile for this job's vehicle class. The vehicle
    # profile includes dimensions (height, width, length) and weight, which
    # the HERE API uses to avoid unsuitable roads. If no vehicle class is
    # set on the job, fall back to the first default vehicle.
    vehicles = get_vehicles([job.vehicle_class] if job.vehicle_class else None)
    vehicle = vehicles[0] if vehicles else get_vehicles()[0]

    # Query HERE API for travel times at each candidate departure slot.
    slots = await compare_departure_times(waypoints=waypoints, vehicle=vehicle)

    # Analyse the returned slots to pick the one with the shortest total
    # travel time, factoring in traffic predictions.
    recommendation = recommend_departure(slots)

    return {
        "slots": slots,                     # List of {departure_time, duration_s, ...} dicts
        "recommendation": recommendation,   # The best slot and why
    }


# =============================================================================
# Parking suspension endpoint
# =============================================================================
# Removal vans are large and often need to park directly outside a property
# for loading/unloading. In many UK streets this means temporarily suspending
# parking restrictions (yellow lines, residents' parking, etc.). This endpoint
# checks what restrictions exist near the pickup postcode and advises whether
# the company should apply for a council parking suspension.
# =============================================================================


@router.get("/{job_id}/parking")
async def check_parking(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Check parking restrictions for a job's pickup location.

    Queries the Overpass API (OpenStreetMap) for any parking-related
    restrictions near the geocoded pickup postcode, then generates
    human-readable advice (e.g. "Apply for a parking suspension 5
    working days in advance").
    """
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    # Lazy import (same rationale as in compare_departure_slots above).
    from app.services.geocoding import geocode_postcode

    # Only geocode the pickup address -- that's where the van needs to park.
    try:
        pickup = await geocode_postcode(job.pickup_postcode)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not geocode pickup postcode")

    # Query Overpass API for parking-related OSM features (e.g. parking
    # zones, yellow lines, restricted areas) within a radius of the point.
    restrictions = await detect_parking_restrictions(
        pickup["latitude"], pickup["longitude"]
    )

    # Translate the raw restriction data into actionable advice for the
    # dispatcher (e.g. "Double yellow lines detected -- suspension required").
    advice = get_suspension_advice(restrictions)

    return {
        "restrictions": restrictions,   # Raw restriction features from Overpass
        "advice": advice,               # Human-readable recommendation string(s)
    }


# =============================================================================
# Multi-job route optimisation endpoint
# =============================================================================
# When a dispatcher has several jobs to complete in one day, visiting them
# in an arbitrary order wastes fuel and time. This endpoint solves the
# Travelling Salesman Problem (TSP): given N job locations and a vehicle
# profile, find the visiting order that minimises total travel time/distance.
# Under the hood it uses Valhalla's optimized_route API.
# =============================================================================


@router.post("/optimise")
async def optimise_jobs(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    body: OptimiseRequest,
) -> dict[str, Any]:
    """Optimise the order of multiple jobs for a day.

    Accepts a list of job IDs, geocodes each job's pickup postcode,
    then passes the coordinates to Valhalla's optimized_route solver.
    Returns the reordered list with total time and distance estimates.
    """
    from app.services.geocoding import geocode_postcode

    # Build a list of geocoded job data to feed into the optimiser.
    # Each entry includes the job ID, lat/lon, and a human-readable label
    # for the response.
    job_data: list[dict[str, Any]] = []
    for job_id_str in body.job_ids:
        # Validate that every requested job exists and belongs to the caller.
        job = get_job(session=session, job_id=uuid.UUID(job_id_str))
        if not job or job.owner_id != current_user.id:
            raise HTTPException(
                status_code=404, detail=f"Job {job_id_str} not found"
            )
        try:
            # Convert the UK postcode to coordinates for routing.
            geo = await geocode_postcode(job.pickup_postcode)
            job_data.append({
                "job_id": str(job.id),
                "pickup_lat": geo["latitude"],
                "pickup_lon": geo["longitude"],
                # Label is shown in the UI to help dispatchers identify stops.
                "label": f"{job.customer_name} ({job.pickup_postcode})",
            })
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=f"Could not geocode {job.pickup_postcode}",
            )

    # Resolve the vehicle profile (same pattern as departure time endpoint).
    # The vehicle's dimensions constrain which roads Valhalla may use.
    vehicles = get_vehicles([body.vehicle_class] if body.vehicle_class else None)
    vehicle = vehicles[0] if vehicles else get_vehicles()[0]

    # Call Valhalla's optimized_route API. It returns the reordered stops
    # plus total distance and duration for the optimised sequence.
    result = await optimise_job_order(jobs=job_data, vehicle=vehicle)
    return result


# =============================================================================
# Heatmap endpoints
# =============================================================================
# These three endpoints supply geo-located data points for the frontend's
# Leaflet map overlays. The frontend renders them as coloured heatmap layers
# so dispatchers can visually identify problem areas at a glance.
# =============================================================================


@router.get("/heatmap/constraints")
def heatmap_constraints(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    constraint_type: str | None = None,     # Filter by type: "height", "weight", "width", etc.
    severity: str | None = None,            # Filter by severity: "low", "medium", "high"
) -> list[dict[str, Any]]:
    """Get constraint heatmap data for the dashboard map overlay.

    Returns all known physical constraints (low bridges, weight limits,
    narrow roads, etc.) from the user's assessed routes. Each item
    includes lat/lon, constraint type, severity, and the measured value.
    The frontend renders these as colour-coded markers on the map.
    """
    return get_constraint_heatmap(
        session=session,
        owner_id=current_user.id,           # Tenant isolation: only this user's data
        constraint_type=constraint_type,
        severity=severity,
    )


@router.get("/heatmap/feedback")
def heatmap_feedback(
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[dict[str, Any]]:
    """Get driver feedback heatmap data.

    Returns all driver-reported feedback points (with lat/lon) for this
    user's jobs. Unlike the constraint heatmap (which comes from automated
    assessment), this data comes from real drivers on the ground.
    """
    return get_feedback_heatmap(session=session, owner_id=current_user.id)


@router.get("/heatmap/hotspots")
def heatmap_hotspots(
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[dict[str, Any]]:
    """Get top constraint hotspot locations.

    Identifies geographic clusters where multiple constraints or negative
    feedback entries overlap. Helps dispatchers spot areas that consistently
    cause problems (e.g. a neighbourhood with several low bridges and
    narrow streets) so they can plan alternative routes proactively.
    """
    return get_hotspot_summary(session=session, owner_id=current_user.id)


# =============================================================================
# Helper / serialisation functions
# =============================================================================
# These private helpers convert SQLModel ORM objects into plain dicts suitable
# for JSON serialisation. We do this manually (rather than using Pydantic
# response models) because:
#   1. Some fields need transformation (UUIDs -> strings, datetimes -> ISO)
#   2. The Job model may have relationships we don't want to expose
#   3. It keeps the response shape explicit and easy to reason about
# =============================================================================


# Late import: settings is used in compare_departure_slots to get the default
# office coordinates. It's placed here (rather than at the top) because it
# sits between the endpoint definitions and the helper functions, but
# functionally it's available to all endpoints above since Python resolves
# names at call time, not definition time.
from app.core.config import settings


def _job_to_dict(job: Any) -> dict[str, Any]:
    """Serialise a Job ORM object to a JSON-friendly dict.

    Converts UUIDs to strings and datetimes to ISO 8601 strings.
    Returns None for any optional field that is not set on the model.
    """
    return {
        "id": str(job.id),
        "route_id": str(job.route_id) if job.route_id else None,
        "questionnaire_id": str(job.questionnaire_id) if job.questionnaire_id else None,
        "customer_name": job.customer_name,
        "customer_email": job.customer_email,
        "customer_phone": job.customer_phone,
        "pickup_postcode": job.pickup_postcode,
        "destination_postcode": job.destination_postcode,
        # ISO 8601 format is universally parseable by frontend Date libraries.
        "scheduled_date": job.scheduled_date.isoformat() if job.scheduled_date else None,
        "departure_time": job.departure_time,
        "crew_size": job.crew_size,
        "crew_names": job.crew_names,
        "vehicle_class": job.vehicle_class,
        "status": job.status,
        "notes": job.notes,
        "estimated_duration_s": job.estimated_duration_s,
        "actual_duration_s": job.actual_duration_s,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }


def _feedback_to_dict(fb: Any) -> dict[str, Any]:
    """Serialise a DriverFeedback ORM object to a JSON-friendly dict.

    Similar to _job_to_dict but for the feedback model. The 'verified'
    field indicates whether an admin has reviewed and confirmed this
    feedback entry (useful for quality control of crowd-sourced data).
    """
    return {
        "id": str(fb.id),
        "job_id": str(fb.job_id),
        "driver_name": fb.driver_name,
        "constraint_type": fb.constraint_type,
        "reported_severity": fb.reported_severity,
        "latitude": fb.latitude,
        "longitude": fb.longitude,
        "description": fb.description,
        "actual_measurement": fb.actual_measurement,
        "road_condition": fb.road_condition,
        "access_difficulty": fb.access_difficulty,
        "parking_available": fb.parking_available,
        "parking_notes": fb.parking_notes,
        "recommendations": fb.recommendations,
        "overall_rating": fb.overall_rating,
        "verified": fb.verified,
        "created_at": fb.created_at.isoformat() if fb.created_at else None,
    }
