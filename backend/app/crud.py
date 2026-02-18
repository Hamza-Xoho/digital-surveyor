import json
import uuid
from typing import Any

from sqlmodel import Session, col, func, select

from app.core.security import get_password_hash, verify_password
from app.models import (
    Assessment,
    DriverFeedback,
    Job,
    Questionnaire,
    Route,
    RouteConstraint,
    RouteLeg,
    SavedLocation,
    User,
    UserCreate,
    UserUpdate,
    VehicleProfile,
)


def create_user(*, session: Session, user_create: UserCreate) -> User:
    db_obj = User.model_validate(
        user_create, update={"hashed_password": get_password_hash(user_create.password)}
    )
    session.add(db_obj)
    session.commit()
    session.refresh(db_obj)
    return db_obj


def update_user(*, session: Session, db_user: User, user_in: UserUpdate) -> User:
    user_data = user_in.model_dump(exclude_unset=True)
    extra_data = {}
    if "password" in user_data:
        password = user_data["password"]
        hashed_password = get_password_hash(password)
        extra_data["hashed_password"] = hashed_password
    db_user.sqlmodel_update(user_data, update=extra_data)
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


def get_user_by_email(*, session: Session, email: str) -> User | None:
    statement = select(User).where(User.email == email)
    session_user = session.exec(statement).first()
    return session_user


# Dummy hash to use for timing attack prevention when user is not found
# This is an Argon2 hash of a random password, used to ensure constant-time comparison
DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=4$MjQyZWE1MzBjYjJlZTI0Yw$YTU4NGM5ZTZmYjE2NzZlZjY0ZWY3ZGRkY2U2OWFjNjk"


def authenticate(*, session: Session, email: str, password: str) -> User | None:
    db_user = get_user_by_email(session=session, email=email)
    if not db_user:
        # Prevent timing attacks by running password verification even when user doesn't exist
        # This ensures the response time is similar whether or not the email exists
        verify_password(password, DUMMY_HASH)
        return None
    verified, updated_password_hash = verify_password(password, db_user.hashed_password)
    if not verified:
        return None
    if updated_password_hash:
        db_user.hashed_password = updated_password_hash
        session.add(db_user)
        session.commit()
        session.refresh(db_user)
    return db_user


# --- Assessment CRUD ---


def create_assessment(
    *,
    session: Session,
    owner_id: uuid.UUID,
    postcode: str,
    latitude: float,
    longitude: float,
    easting: float,
    northing: float,
    overall_rating: str,
    results: dict,
) -> Assessment:
    """Persist an assessment result."""
    assessment = Assessment(
        owner_id=owner_id,
        postcode=postcode,
        latitude=latitude,
        longitude=longitude,
        easting=easting,
        northing=northing,
        overall_rating=overall_rating,
        results_json=json.dumps(results),
    )
    session.add(assessment)
    session.commit()
    session.refresh(assessment)
    return assessment


def get_assessment(
    *, session: Session, assessment_id: uuid.UUID
) -> Assessment | None:
    return session.get(Assessment, assessment_id)


def list_assessments(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Assessment], int]:
    """List assessments for a user. Returns (items, total_count)."""
    count_stmt = (
        select(func.count())
        .select_from(Assessment)
        .where(Assessment.owner_id == owner_id)
    )
    total = session.exec(count_stmt).one()
    stmt = (
        select(Assessment)
        .where(Assessment.owner_id == owner_id)
        .order_by(col(Assessment.created_at).desc())
        .offset(skip)
        .limit(limit)
    )
    items = list(session.exec(stmt).all())
    return items, total


def update_assessment_notes(
    *,
    session: Session,
    assessment_id: uuid.UUID,
    owner_id: uuid.UUID,
    notes: str | None,
) -> Assessment | None:
    """Update notes on an assessment."""
    assessment = session.get(Assessment, assessment_id)
    if not assessment or assessment.owner_id != owner_id:
        return None
    assessment.notes = notes
    session.add(assessment)
    session.commit()
    session.refresh(assessment)
    return assessment


# --- Saved Location CRUD ---


def create_saved_location(
    *,
    session: Session,
    owner_id: uuid.UUID,
    label: str,
    postcode: str,
    latitude: float,
    longitude: float,
    notes: str | None = None,
) -> SavedLocation:
    """Create a saved location."""
    location = SavedLocation(
        owner_id=owner_id,
        label=label,
        postcode=postcode,
        latitude=latitude,
        longitude=longitude,
        notes=notes,
    )
    session.add(location)
    session.commit()
    session.refresh(location)
    return location


def list_saved_locations(
    *,
    session: Session,
    owner_id: uuid.UUID,
) -> list[SavedLocation]:
    """List all saved locations for a user."""
    stmt = (
        select(SavedLocation)
        .where(SavedLocation.owner_id == owner_id)
        .order_by(col(SavedLocation.created_at).desc())
    )
    return list(session.exec(stmt).all())


def get_saved_location(
    *,
    session: Session,
    location_id: uuid.UUID,
) -> SavedLocation | None:
    return session.get(SavedLocation, location_id)


def update_saved_location(
    *,
    session: Session,
    location_id: uuid.UUID,
    owner_id: uuid.UUID,
    label: str | None = None,
    notes: str | None = None,
) -> SavedLocation | None:
    """Update a saved location."""
    location = session.get(SavedLocation, location_id)
    if not location or location.owner_id != owner_id:
        return None
    if label is not None:
        location.label = label
    if notes is not None:
        location.notes = notes
    session.add(location)
    session.commit()
    session.refresh(location)
    return location


def delete_saved_location(
    *,
    session: Session,
    location_id: uuid.UUID,
    owner_id: uuid.UUID,
) -> bool:
    """Delete a saved location. Returns True if deleted."""
    location = session.get(SavedLocation, location_id)
    if not location or location.owner_id != owner_id:
        return False
    session.delete(location)
    session.commit()
    return True


# --- Vehicle Profile CRUD ---


def list_vehicle_profiles(*, session: Session) -> list[VehicleProfile]:
    """List all custom vehicle profiles."""
    stmt = select(VehicleProfile).order_by(col(VehicleProfile.name))
    return list(session.exec(stmt).all())


def get_vehicle_profile(
    *, session: Session, vehicle_id: uuid.UUID
) -> VehicleProfile | None:
    return session.get(VehicleProfile, vehicle_id)


def create_vehicle_profile(
    *,
    session: Session,
    name: str,
    vehicle_class: str,
    width_m: float,
    length_m: float,
    height_m: float,
    weight_kg: int,
    turning_radius_m: float,
    mirror_width_m: float = 0.25,
) -> VehicleProfile:
    """Create a custom vehicle profile."""
    vehicle = VehicleProfile(
        name=name,
        vehicle_class=vehicle_class,
        width_m=width_m,
        length_m=length_m,
        height_m=height_m,
        weight_kg=weight_kg,
        turning_radius_m=turning_radius_m,
        mirror_width_m=mirror_width_m,
    )
    session.add(vehicle)
    session.commit()
    session.refresh(vehicle)
    return vehicle


def delete_vehicle_profile(
    *, session: Session, vehicle_id: uuid.UUID
) -> bool:
    """Delete a custom vehicle profile. Returns True if deleted."""
    vehicle = session.get(VehicleProfile, vehicle_id)
    if not vehicle:
        return False
    session.delete(vehicle)
    session.commit()
    return True


# --- Route CRUD ---


def create_route(
    *,
    session: Session,
    owner_id: uuid.UUID,
    waypoints_json: str,
    route_geom: str | None = None,
    total_distance_m: float | None = None,
    total_duration_s: float | None = None,
    overall_rating: str | None = None,
    results_json: str | None = None,
) -> Route:
    """Persist a route."""
    route = Route(
        owner_id=owner_id,
        waypoints_json=waypoints_json,
        route_geom=route_geom,
        total_distance_m=total_distance_m,
        total_duration_s=total_duration_s,
        overall_rating=overall_rating,
        results_json=results_json,
    )
    session.add(route)
    session.commit()
    session.refresh(route)
    return route


def create_route_leg(
    *,
    session: Session,
    route_id: uuid.UUID,
    leg_index: int,
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
    origin_postcode: str | None = None,
    origin_label: str | None = None,
    dest_postcode: str | None = None,
    dest_label: str | None = None,
    leg_geom: str | None = None,
    distance_m: float | None = None,
    duration_s: float | None = None,
    overall_rating: str | None = None,
    results_json: str | None = None,
) -> RouteLeg:
    """Persist a route leg."""
    leg = RouteLeg(
        route_id=route_id,
        leg_index=leg_index,
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        origin_postcode=origin_postcode,
        origin_label=origin_label,
        dest_lat=dest_lat,
        dest_lon=dest_lon,
        dest_postcode=dest_postcode,
        dest_label=dest_label,
        leg_geom=leg_geom,
        distance_m=distance_m,
        duration_s=duration_s,
        overall_rating=overall_rating,
        results_json=results_json,
    )
    session.add(leg)
    session.commit()
    session.refresh(leg)
    return leg


def get_route(
    *, session: Session, route_id: uuid.UUID
) -> Route | None:
    return session.get(Route, route_id)


def list_routes(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Route], int]:
    """List routes for a user. Returns (items, total_count)."""
    count_stmt = (
        select(func.count())
        .select_from(Route)
        .where(Route.owner_id == owner_id)
    )
    total = session.exec(count_stmt).one()
    stmt = (
        select(Route)
        .where(Route.owner_id == owner_id)
        .order_by(col(Route.created_at).desc())
        .offset(skip)
        .limit(limit)
    )
    items = list(session.exec(stmt).all())
    return items, total


def delete_route(
    *, session: Session, route_id: uuid.UUID, owner_id: uuid.UUID
) -> bool:
    """Delete a route. Returns True if deleted."""
    route = session.get(Route, route_id)
    if not route or route.owner_id != owner_id:
        return False
    session.delete(route)
    session.commit()
    return True


# --- Questionnaire CRUD ---


def create_questionnaire(
    *,
    session: Session,
    owner_id: uuid.UUID,
    token: str,
    route_id: uuid.UUID | None = None,
    assessment_id: uuid.UUID | None = None,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    pickup_postcode: str | None = None,
    destination_postcode: str | None = None,
    prefilled_json: str | None = None,
) -> Questionnaire:
    """Create a new questionnaire."""
    q = Questionnaire(
        owner_id=owner_id,
        token=token,
        route_id=route_id,
        assessment_id=assessment_id,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        pickup_postcode=pickup_postcode,
        destination_postcode=destination_postcode,
        prefilled_json=prefilled_json,
    )
    session.add(q)
    session.commit()
    session.refresh(q)
    return q


def get_questionnaire_by_token(
    *, session: Session, token: str
) -> Questionnaire | None:
    """Fetch a questionnaire by its public access token."""
    stmt = select(Questionnaire).where(Questionnaire.token == token)
    return session.exec(stmt).first()


def get_questionnaire(
    *, session: Session, questionnaire_id: uuid.UUID
) -> Questionnaire | None:
    return session.get(Questionnaire, questionnaire_id)


def list_questionnaires(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Questionnaire], int]:
    """List questionnaires for a user."""
    count_stmt = (
        select(func.count())
        .select_from(Questionnaire)
        .where(Questionnaire.owner_id == owner_id)
    )
    total = session.exec(count_stmt).one()
    stmt = (
        select(Questionnaire)
        .where(Questionnaire.owner_id == owner_id)
        .order_by(col(Questionnaire.created_at).desc())
        .offset(skip)
        .limit(limit)
    )
    items = list(session.exec(stmt).all())
    return items, total


def submit_questionnaire_response(
    *,
    session: Session,
    token: str,
    responses_json: str,
) -> Questionnaire | None:
    """Submit customer responses to a questionnaire."""
    from datetime import datetime, timezone

    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        return None
    q.responses_json = responses_json
    q.status = "submitted"
    q.submitted_at = datetime.now(timezone.utc)
    session.add(q)
    session.commit()
    session.refresh(q)
    return q


# --- Job CRUD ---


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
    """Update a job. Only allows updates by the owner."""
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
    """Delete a job. Returns True if deleted."""
    job = session.get(Job, job_id)
    if not job or job.owner_id != owner_id:
        return False
    session.delete(job)
    session.commit()
    return True


# --- Driver Feedback CRUD ---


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
    """List all feedback for a job."""
    stmt = (
        select(DriverFeedback)
        .where(DriverFeedback.job_id == job_id)
        .order_by(col(DriverFeedback.created_at).desc())
    )
    return list(session.exec(stmt).all())


def get_driver_feedback(
    *, session: Session, feedback_id: uuid.UUID
) -> DriverFeedback | None:
    return session.get(DriverFeedback, feedback_id)
