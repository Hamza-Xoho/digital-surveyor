# =============================================================================
# Vehicle Profile CRUD
# =============================================================================

import uuid

from sqlmodel import Session, col, select

from app.models import VehicleProfile


def list_vehicle_profiles(*, session: Session) -> list[VehicleProfile]:
    """List all custom vehicle profiles, sorted alphabetically by name."""
    stmt = select(VehicleProfile).order_by(col(VehicleProfile.name))
    return list(session.exec(stmt).all())


def get_vehicle_profile(
    *, session: Session, vehicle_id: uuid.UUID
) -> VehicleProfile | None:
    """Fetch a single vehicle profile by primary key."""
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
    """Delete a custom vehicle profile.  Returns True if deleted."""
    vehicle = session.get(VehicleProfile, vehicle_id)
    if not vehicle:
        return False
    session.delete(vehicle)
    session.commit()
    return True
