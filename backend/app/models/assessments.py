# =============================================================================
# Assessment & SavedLocation models
# =============================================================================
# An Assessment is the core output of Digital Surveyor: can vehicle X
# physically reach postcode Y?  SavedLocation is a user bookmark for
# frequently-assessed postcodes.
# =============================================================================

import uuid
from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, Relationship, SQLModel

from app.models.base import get_datetime_utc
from app.models.users import User


class VehicleProfile(SQLModel, table=True):
    """Physical dimensions and assessment thresholds for a class of vehicle.

    Removal companies typically operate a handful of vehicle types (e.g.
    "3.5t Luton Van", "7.5t Box Truck", "18t Artic").  Each profile stores
    the real-world measurements that the pipeline uses to decide whether a
    road/bridge/junction can accommodate the vehicle.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # Human-readable label shown in the UI dropdown (e.g. "3.5t Luton Van").
    name: str = Field(max_length=100)
    # Broad category used to bucket vehicles for reporting / filtering
    # (e.g. "van", "rigid", "articulated").
    vehicle_class: str = Field(max_length=50)
    # --- Physical dimensions (all metric) ---
    # Body width in metres — compared against road width data.
    width_m: float
    # Bumper-to-bumper length — affects turning calculations.
    length_m: float
    # Overall height including any roof box / luton peak — compared against
    # bridge clearance data from Network Rail and OSM.
    height_m: float
    # Gross vehicle weight in kilograms — compared against bridge and road
    # weight restriction data.
    weight_kg: int
    # Kerb-to-kerb turning radius in metres — used by the turning-circle
    # analysis stage to check tight junctions and cul-de-sacs.
    turning_radius_m: float
    # Additional width added by wing mirrors.  Defaults to 0.25 m (a
    # typical figure for commercial vehicles).  The pipeline adds this to
    # width_m when checking clearance through narrow gaps.
    mirror_width_m: float = 0.25
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class Assessment(SQLModel, table=True):
    """Result of running the 7-stage pipeline for one postcode + vehicle combo.

    An assessment answers the question: "Can vehicle X physically get to
    postcode Y?"  The pipeline analyses road width, gradient, turning radius,
    height restrictions, weight limits, and general access conditions, then
    rolls everything up into a single traffic-light rating.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # UK postcode being assessed (e.g. "SW1A 1AA").  Indexed because users
    # frequently search / filter assessments by postcode.
    postcode: str = Field(max_length=10, index=True)
    # WGS-84 lat/lon — the geographic coordinates of the postcode centroid.
    latitude: float
    longitude: float
    # British National Grid easting/northing (EPSG:27700).
    easting: float
    northing: float
    # Full pipeline output serialised as a JSON string.
    results_json: str
    # Traffic-light summary: "Green", "Amber", or "Red".
    overall_rating: str = Field(max_length=10)
    # Free-text notes the user can attach after reviewing the assessment.
    notes: str | None = Field(default=None, max_length=2000)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="assessments")


class SavedLocation(SQLModel, table=True):
    """A bookmarked postcode that the user wants to revisit later.

    Useful for removal companies that frequently service the same areas —
    they can save "Warehouse", "Depot", or a customer's address for quick
    re-assessment without re-typing the postcode.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # User-chosen label (e.g. "Head Office", "Customer: Smith").
    label: str = Field(max_length=200)
    # The saved UK postcode, indexed for fast lookups.
    postcode: str = Field(max_length=10, index=True)
    # WGS-84 coordinates for map pin placement.
    latitude: float
    longitude: float
    # Optional notes about this location (e.g. "Use rear entrance").
    notes: str | None = Field(default=None, max_length=2000)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="saved_locations")
