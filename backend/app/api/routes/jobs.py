"""Job management API endpoints.

CRUD for removal jobs linking routes, customers, and schedules.
Includes departure time comparison and multi-job optimisation.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

from app.api.deps import CurrentUser, SessionDep
from app.crud import (
    create_driver_feedback,
    create_job,
    delete_job,
    get_job,
    list_driver_feedback,
    list_jobs,
    update_job,
)
from app.services.departure_time import compare_departure_times, recommend_departure
from app.services.heatmap import get_constraint_heatmap, get_feedback_heatmap, get_hotspot_summary
from app.services.parking_suspension import detect_parking_restrictions, get_suspension_advice
from app.services.route_optimisation import optimise_job_order
from app.services.vehicles import get_vehicles

router = APIRouter(prefix="/jobs", tags=["jobs"])


# --- Request/Response models ---


class JobCreateRequest(BaseModel):
    customer_name: str
    pickup_postcode: str
    destination_postcode: str
    customer_email: str | None = None
    customer_phone: str | None = None
    route_id: str | None = None
    questionnaire_id: str | None = None
    scheduled_date: datetime | None = None
    departure_time: str | None = None
    crew_size: int = 2
    crew_names: str | None = None
    vehicle_class: str | None = None
    notes: str | None = None
    estimated_duration_s: float | None = None


class JobUpdateRequest(BaseModel):
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    scheduled_date: datetime | None = None
    departure_time: str | None = None
    crew_size: int | None = None
    crew_names: str | None = None
    vehicle_class: str | None = None
    status: str | None = None
    notes: str | None = None
    actual_duration_s: float | None = None


class FeedbackCreateRequest(BaseModel):
    driver_name: str
    constraint_type: str | None = None
    reported_severity: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = None
    actual_measurement: float | None = None
    road_condition: str | None = None
    access_difficulty: str | None = None
    parking_available: bool | None = None
    parking_notes: str | None = None
    recommendations: str | None = None
    overall_rating: int | None = None


class OptimiseRequest(BaseModel):
    job_ids: list[str]
    vehicle_class: str | None = None


# --- Job endpoints ---


@router.post("/")
def create_new_job(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    body: JobCreateRequest,
) -> dict[str, Any]:
    """Create a new removal job."""
    job = create_job(
        session=session,
        owner_id=current_user.id,
        customer_name=body.customer_name,
        pickup_postcode=body.pickup_postcode,
        destination_postcode=body.destination_postcode,
        customer_email=body.customer_email,
        customer_phone=body.customer_phone,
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
    return _job_to_dict(job)


@router.get("/")
def list_user_jobs(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    status: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """List jobs for the current user."""
    items, total = list_jobs(
        session=session,
        owner_id=current_user.id,
        status=status,
        skip=skip,
        limit=limit,
    )
    return {
        "data": [_job_to_dict(j) for j in items],
        "count": total,
    }


@router.get("/{job_id}")
def get_job_detail(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Get job details including feedback."""
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    result = _job_to_dict(job)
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
    """Update a job."""
    updates = body.model_dump(exclude_unset=True)

    # Handle completion
    if updates.get("status") == "completed" and "completed_at" not in updates:
        updates["completed_at"] = datetime.now()

    job = update_job(
        session=session,
        job_id=job_id,
        owner_id=current_user.id,
        **updates,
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
    """Delete a job."""
    if not delete_job(session=session, job_id=job_id, owner_id=current_user.id):
        raise HTTPException(status_code=404, detail="Job not found")
    return {"message": "Job deleted"}


# --- Feedback endpoints ---


@router.post("/{job_id}/feedback")
def submit_feedback(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
    body: FeedbackCreateRequest,
) -> dict[str, Any]:
    """Submit driver feedback for a job."""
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
    """List all feedback for a job."""
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    feedback = list_driver_feedback(session=session, job_id=job_id)
    return [_feedback_to_dict(fb) for fb in feedback]


# --- Departure time endpoint ---


@router.post("/{job_id}/departure-times")
async def compare_departure_slots(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Compare departure times for a job's route."""
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    # Build waypoints from job postcodes
    from app.services.geocoding import geocode_postcode

    try:
        pickup = await geocode_postcode(job.pickup_postcode)
        dest = await geocode_postcode(job.destination_postcode)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not geocode job postcodes")

    waypoints = [
        {"lat": settings.DEFAULT_OFFICE_LAT, "lon": settings.DEFAULT_OFFICE_LON},
        {"lat": pickup["latitude"], "lon": pickup["longitude"]},
        {"lat": dest["latitude"], "lon": dest["longitude"]},
    ]

    vehicles = get_vehicles([job.vehicle_class] if job.vehicle_class else None)
    vehicle = vehicles[0] if vehicles else get_vehicles()[0]

    slots = await compare_departure_times(waypoints=waypoints, vehicle=vehicle)
    recommendation = recommend_departure(slots)

    return {
        "slots": slots,
        "recommendation": recommendation,
    }


# --- Parking suspension endpoint ---


@router.get("/{job_id}/parking")
async def check_parking(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Check parking restrictions for a job's pickup location."""
    job = get_job(session=session, job_id=job_id)
    if not job or job.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")

    from app.services.geocoding import geocode_postcode

    try:
        pickup = await geocode_postcode(job.pickup_postcode)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not geocode pickup postcode")

    restrictions = await detect_parking_restrictions(
        pickup["latitude"], pickup["longitude"]
    )
    advice = get_suspension_advice(restrictions)

    return {
        "restrictions": restrictions,
        "advice": advice,
    }


# --- Optimise multi-job route ---


@router.post("/optimise")
async def optimise_jobs(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    body: OptimiseRequest,
) -> dict[str, Any]:
    """Optimise the order of multiple jobs for a day."""
    from app.services.geocoding import geocode_postcode

    job_data: list[dict[str, Any]] = []
    for job_id_str in body.job_ids:
        job = get_job(session=session, job_id=uuid.UUID(job_id_str))
        if not job or job.owner_id != current_user.id:
            raise HTTPException(
                status_code=404, detail=f"Job {job_id_str} not found"
            )
        try:
            geo = await geocode_postcode(job.pickup_postcode)
            job_data.append({
                "job_id": str(job.id),
                "pickup_lat": geo["latitude"],
                "pickup_lon": geo["longitude"],
                "label": f"{job.customer_name} ({job.pickup_postcode})",
            })
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=f"Could not geocode {job.pickup_postcode}",
            )

    vehicles = get_vehicles([body.vehicle_class] if body.vehicle_class else None)
    vehicle = vehicles[0] if vehicles else get_vehicles()[0]

    result = await optimise_job_order(jobs=job_data, vehicle=vehicle)
    return result


# --- Heatmap endpoints ---


@router.get("/heatmap/constraints")
def heatmap_constraints(
    *,
    session: SessionDep,
    current_user: CurrentUser,
    constraint_type: str | None = None,
    severity: str | None = None,
) -> list[dict[str, Any]]:
    """Get constraint heatmap data for the dashboard overlay."""
    return get_constraint_heatmap(
        session=session,
        owner_id=current_user.id,
        constraint_type=constraint_type,
        severity=severity,
    )


@router.get("/heatmap/feedback")
def heatmap_feedback(
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[dict[str, Any]]:
    """Get driver feedback heatmap data."""
    return get_feedback_heatmap(session=session, owner_id=current_user.id)


@router.get("/heatmap/hotspots")
def heatmap_hotspots(
    *,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[dict[str, Any]]:
    """Get top constraint hotspot locations."""
    return get_hotspot_summary(session=session, owner_id=current_user.id)


# --- Helpers ---


from app.core.config import settings


def _job_to_dict(job: Any) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "route_id": str(job.route_id) if job.route_id else None,
        "questionnaire_id": str(job.questionnaire_id) if job.questionnaire_id else None,
        "customer_name": job.customer_name,
        "customer_email": job.customer_email,
        "customer_phone": job.customer_phone,
        "pickup_postcode": job.pickup_postcode,
        "destination_postcode": job.destination_postcode,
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
