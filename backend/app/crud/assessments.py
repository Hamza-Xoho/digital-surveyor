# =============================================================================
# Assessment & Saved Location CRUD
# =============================================================================

import json
import uuid

from sqlmodel import Session, col, func, select

from app.models import Assessment, SavedLocation


# ---------------------------------------------------------------------------
# Assessment operations
# ---------------------------------------------------------------------------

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
    """Persist an assessment result.  `results` is serialised to JSON."""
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
    """Fetch a single assessment by its primary key."""
    return session.get(Assessment, assessment_id)


def list_assessments(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Assessment], int]:
    """List assessments for a user.  Returns (items, total_count)."""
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
    """Update notes on an assessment.  Returns None if not found/not owned."""
    assessment = session.get(Assessment, assessment_id)
    if not assessment or assessment.owner_id != owner_id:
        return None
    assessment.notes = notes
    session.add(assessment)
    session.commit()
    session.refresh(assessment)
    return assessment


# ---------------------------------------------------------------------------
# Saved Location operations
# ---------------------------------------------------------------------------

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
    """Create a saved location bookmark."""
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
    """List all saved locations for a user, newest first."""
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
    """Fetch a single saved location by primary key."""
    return session.get(SavedLocation, location_id)


def update_saved_location(
    *,
    session: Session,
    location_id: uuid.UUID,
    owner_id: uuid.UUID,
    label: str | None = None,
    notes: str | None = None,
) -> SavedLocation | None:
    """Update a saved location.  Returns None if not found/not owned."""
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
    """Delete a saved location.  Returns True if deleted."""
    location = session.get(SavedLocation, location_id)
    if not location or location.owner_id != owner_id:
        return False
    session.delete(location)
    session.commit()
    return True
