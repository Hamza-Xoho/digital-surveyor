# =============================================================================
# Job & Driver Feedback CRUD
# =============================================================================

import uuid
from typing import Any

from sqlmodel import Session, col, func, select

from app.models import DriverFeedback, Job


# ---------------------------------------------------------------------------
# Job operations
# ---------------------------------------------------------------------------

def create_job(
    *,
    session: Session,
    owner_id: uuid.UUID,
    customer_name: str,
    pickup_postcode: str,
    destination_postcode: str,
    route_id: uuid.UUID | None = None,
    questionnaire_id: uuid.UUID | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    scheduled_date: Any = None,
    departure_time: str | None = None,
    crew_size: int = 2,
    crew_names: str | None = None,
    vehicle_class: str | None = None,
    notes: str | None = None,
    estimated_duration_s: float | None = None,
) -> Job:
    """Create a new job."""
    job = Job(
        owner_id=owner_id,
        route_id=route_id,
        questionnaire_id=questionnaire_id,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        pickup_postcode=pickup_postcode,
        destination_postcode=destination_postcode,
        scheduled_date=scheduled_date,
        departure_time=departure_time,
        crew_size=crew_size,
        crew_names=crew_names,
        vehicle_class=vehicle_class,
        notes=notes,
        estimated_duration_s=estimated_duration_s,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def get_job(*, session: Session, job_id: uuid.UUID) -> Job | None:
    """Fetch a single job by primary key."""
    return session.get(Job, job_id)


def list_jobs(
    *,
    session: Session,
    owner_id: uuid.UUID,
    status: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Job], int]:
    """List jobs for a user, optionally filtered by status."""
    base = select(Job).where(Job.owner_id == owner_id)
    if status:
        base = base.where(Job.status == status)
    count_stmt = select(func.count()).select_from(base.subquery())
    total = session.exec(count_stmt).one()
    stmt = base.order_by(col(Job.scheduled_date).desc()).offset(skip).limit(limit)
    items = list(session.exec(stmt).all())
    return items, total


def update_job(
    *,
    session: Session,
    job_id: uuid.UUID,
    owner_id: uuid.UUID,
    **kwargs: Any,
) -> Job | None:
    """Update a job.  Only allows updates by the owner."""
    job = session.get(Job, job_id)
    if not job or job.owner_id != owner_id:
        return None
    for key, value in kwargs.items():
        if hasattr(job, key) and value is not None:
            setattr(job, key, value)
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def delete_job(
    *, session: Session, job_id: uuid.UUID, owner_id: uuid.UUID
) -> bool:
    """Delete a job.  Returns True if deleted."""
    job = session.get(Job, job_id)
    if not job or job.owner_id != owner_id:
        return False
    session.delete(job)
    session.commit()
    return True


# ---------------------------------------------------------------------------
# Driver Feedback operations
# ---------------------------------------------------------------------------

def create_driver_feedback(
    *,
    session: Session,
    job_id: uuid.UUID,
    driver_name: str,
    constraint_type: str | None = None,
    reported_severity: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    description: str | None = None,
    actual_measurement: float | None = None,
    road_condition: str | None = None,
    access_difficulty: str | None = None,
    parking_available: bool | None = None,
    parking_notes: str | None = None,
    recommendations: str | None = None,
    overall_rating: int | None = None,
) -> DriverFeedback:
    """Create driver feedback for a job."""
    fb = DriverFeedback(
        job_id=job_id,
        driver_name=driver_name,
        constraint_type=constraint_type,
        reported_severity=reported_severity,
        latitude=latitude,
        longitude=longitude,
        description=description,
        actual_measurement=actual_measurement,
        road_condition=road_condition,
        access_difficulty=access_difficulty,
        parking_available=parking_available,
        parking_notes=parking_notes,
        recommendations=recommendations,
        overall_rating=overall_rating,
    )
    session.add(fb)
    session.commit()
    session.refresh(fb)
    return fb


def list_driver_feedback(
    *, session: Session, job_id: uuid.UUID
) -> list[DriverFeedback]:
    """List all feedback entries for a specific job, newest first."""
    stmt = (
        select(DriverFeedback)
        .where(DriverFeedback.job_id == job_id)
        .order_by(col(DriverFeedback.created_at).desc())
    )
    return list(session.exec(stmt).all())


def get_driver_feedback(
    *, session: Session, feedback_id: uuid.UUID
) -> DriverFeedback | None:
    """Fetch a single driver feedback entry by primary key."""
    return session.get(DriverFeedback, feedback_id)
