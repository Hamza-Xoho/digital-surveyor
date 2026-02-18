import uuid
from datetime import date, datetime, timezone

from pydantic import EmailStr
from sqlalchemy import Date, DateTime
from sqlmodel import Field, Relationship, SQLModel


def get_datetime_utc() -> datetime:
    return datetime.now(timezone.utc)


# Shared properties
class UserBase(SQLModel):
    email: EmailStr = Field(unique=True, index=True, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on creation
class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128)


class UserRegister(SQLModel):
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on update, all are optional
class UserUpdate(UserBase):
    email: EmailStr | None = Field(default=None, max_length=255)  # type: ignore
    password: str | None = Field(default=None, min_length=8, max_length=128)


class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)


class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


# Database model, database table inferred from class name
class User(UserBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    hashed_password: str
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    assessments: list["Assessment"] = Relationship(back_populates="owner", cascade_delete=True)
    saved_locations: list["SavedLocation"] = Relationship(back_populates="owner", cascade_delete=True)
    routes: list["Route"] = Relationship(back_populates="owner", cascade_delete=True)
    jobs: list["Job"] = Relationship(back_populates="owner", cascade_delete=True)


# Properties to return via API, id is always required
class UserPublic(UserBase):
    id: uuid.UUID
    created_at: datetime | None = None


class UsersPublic(SQLModel):
    data: list[UserPublic]
    count: int


# === Digital Surveyor Models ===


class VehicleProfile(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    name: str = Field(max_length=100)
    vehicle_class: str = Field(max_length=50)
    width_m: float
    length_m: float
    height_m: float
    weight_kg: int
    turning_radius_m: float
    mirror_width_m: float = 0.25
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class Assessment(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    postcode: str = Field(max_length=10, index=True)
    latitude: float
    longitude: float
    easting: float
    northing: float
    results_json: str
    overall_rating: str = Field(max_length=10)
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
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    label: str = Field(max_length=200)
    postcode: str = Field(max_length=10, index=True)
    latitude: float
    longitude: float
    notes: str | None = Field(default=None, max_length=2000)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="saved_locations")


# === Route Planning Models ===


class Route(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    waypoints_json: str  # JSON array of {lat, lon, postcode, label}
    route_geom: str | None = None  # WKT LineString of full route
    total_distance_m: float | None = None
    total_duration_s: float | None = None
    overall_rating: str | None = Field(default=None, max_length=10)
    results_json: str | None = None  # Aggregated results across all legs
    notes: str | None = Field(default=None, max_length=2000)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="routes")
    legs: list["RouteLeg"] = Relationship(back_populates="route", cascade_delete=True)


class RouteLeg(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    route_id: uuid.UUID = Field(
        foreign_key="route.id", nullable=False, ondelete="CASCADE"
    )
    leg_index: int  # 0 = office→pickup, 1 = pickup→destination
    origin_lat: float
    origin_lon: float
    origin_postcode: str | None = Field(default=None, max_length=10)
    origin_label: str | None = Field(default=None, max_length=200)
    dest_lat: float
    dest_lon: float
    dest_postcode: str | None = Field(default=None, max_length=10)
    dest_label: str | None = Field(default=None, max_length=200)
    leg_geom: str | None = None  # WKT LineString
    distance_m: float | None = None
    duration_s: float | None = None
    overall_rating: str | None = Field(default=None, max_length=10)
    results_json: str | None = None  # Per-leg constraint scan results
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    route: Route | None = Relationship(back_populates="legs")
    constraints: list["RouteConstraint"] = Relationship(
        back_populates="leg", cascade_delete=True
    )


class Constraint(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    constraint_type: str = Field(max_length=50, index=True)  # height, weight, width, access
    source: str = Field(max_length=100)  # network_rail, osm, manual
    latitude: float
    longitude: float
    max_height_m: float | None = None
    max_weight_kg: float | None = None
    max_width_m: float | None = None
    description: str | None = Field(default=None, max_length=500)
    osm_way_id: int | None = None
    source_id: str | None = Field(default=None, max_length=255, index=True)  # For ETL upsert
    verified: bool = False
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class RouteConstraint(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    leg_id: uuid.UUID = Field(
        foreign_key="routeleg.id", nullable=False, ondelete="CASCADE"
    )
    constraint_id: uuid.UUID | None = Field(
        default=None, foreign_key="constraint.id", ondelete="SET NULL"
    )
    distance_along_m: float | None = None  # Distance from leg start
    severity: str = Field(max_length=10)  # GREEN, AMBER, RED
    vehicle_class: str | None = Field(default=None, max_length=50)
    constraint_type: str = Field(max_length=50)  # height, weight, width, gradient, access, turning
    measured_value: float | None = None  # The actual measured value
    threshold_value: float | None = None  # The threshold that was exceeded
    detail: str | None = Field(default=None, max_length=500)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    leg: RouteLeg | None = Relationship(back_populates="constraints")
    constraint: Constraint | None = Relationship()


class Questionnaire(SQLModel, table=True):
    """Customer questionnaire linked to a route or assessment.

    Auto-generated with pre-filled answers from assessment data.
    Accessible via unique token (no login required).
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    token: str = Field(max_length=64, unique=True, index=True)  # Public access token
    route_id: uuid.UUID | None = Field(
        default=None, foreign_key="route.id", ondelete="SET NULL"
    )
    assessment_id: uuid.UUID | None = Field(
        default=None, foreign_key="assessment.id", ondelete="SET NULL"
    )
    customer_name: str | None = Field(default=None, max_length=200)
    customer_email: str | None = Field(default=None, max_length=255)
    customer_phone: str | None = Field(default=None, max_length=50)
    pickup_postcode: str | None = Field(default=None, max_length=10)
    destination_postcode: str | None = Field(default=None, max_length=10)
    prefilled_json: str | None = None  # JSON with auto-generated answers
    responses_json: str | None = None  # JSON with customer-submitted answers
    status: str = Field(default="pending", max_length=20)  # pending, submitted, reviewed
    submitted_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )


# === Phase 6: Operational Models ===


class Job(SQLModel, table=True):
    """A removal job linking a route to a customer and schedule.

    Tracks crew assignment, scheduling, and job lifecycle status.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    route_id: uuid.UUID | None = Field(
        default=None, foreign_key="route.id", ondelete="SET NULL"
    )
    questionnaire_id: uuid.UUID | None = Field(
        default=None, foreign_key="questionnaire.id", ondelete="SET NULL"
    )
    customer_name: str = Field(max_length=200)
    customer_email: str | None = Field(default=None, max_length=255)
    customer_phone: str | None = Field(default=None, max_length=50)
    pickup_postcode: str = Field(max_length=10, index=True)
    destination_postcode: str = Field(max_length=10)
    scheduled_date: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    departure_time: str | None = Field(default=None, max_length=10)  # HH:MM format
    crew_size: int = Field(default=2)
    crew_names: str | None = Field(default=None, max_length=500)  # Comma-separated
    vehicle_class: str | None = Field(default=None, max_length=50)
    status: str = Field(default="scheduled", max_length=20)  # scheduled, in_progress, completed, cancelled
    notes: str | None = Field(default=None, max_length=2000)
    estimated_duration_s: float | None = None
    actual_duration_s: float | None = None
    completed_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="jobs")
    feedback: list["DriverFeedback"] = Relationship(
        back_populates="job", cascade_delete=True
    )


class DriverFeedback(SQLModel, table=True):
    """Post-job feedback from drivers about route constraints.

    Corrections are stored and used to adjust future assessments.
    Verified feedback can update the constraint database.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    job_id: uuid.UUID = Field(
        foreign_key="job.id", nullable=False, ondelete="CASCADE"
    )
    driver_name: str = Field(max_length=200)
    constraint_type: str | None = Field(default=None, max_length=50)  # height, width, weight, gradient, access
    reported_severity: str | None = Field(default=None, max_length=10)  # GREEN, AMBER, RED
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = Field(default=None, max_length=2000)
    actual_measurement: float | None = None  # e.g. actual bridge height measured
    road_condition: str | None = Field(default=None, max_length=50)  # good, fair, poor
    access_difficulty: str | None = Field(default=None, max_length=20)  # easy, moderate, hard
    parking_available: bool | None = None
    parking_notes: str | None = Field(default=None, max_length=500)
    recommendations: str | None = Field(default=None, max_length=2000)
    overall_rating: int | None = None  # 1-5 star rating
    verified: bool = False  # Whether feedback has been verified and applied
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    job: Job | None = Relationship(back_populates="feedback")


class GeoCache(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    cache_key: str = Field(unique=True, index=True, max_length=255)
    data_json: str
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))  # type: ignore
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class ApiQuotaUsage(SQLModel, table=True):
    """Persisted API quota counters — survives backend restarts.

    One row per API. Updated periodically by the quota manager's
    background flush, and loaded once at startup.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    api_name: str = Field(unique=True, index=True, max_length=50)
    daily_count: int = 0
    monthly_count: int = 0
    last_daily_reset: date = Field(sa_type=Date())  # type: ignore
    last_monthly_reset: date = Field(sa_type=Date())  # type: ignore
    updated_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class AppSetting(SQLModel, table=True):
    """Key-value store for app configuration that must survive restarts.

    Used for API keys entered via the settings UI. One row per setting key.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    key: str = Field(unique=True, index=True, max_length=100)
    value: str = Field(max_length=2000)
    updated_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


# Generic message
class Message(SQLModel):
    message: str


# JSON payload containing access token
class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"


# Contents of JWT token
class TokenPayload(SQLModel):
    sub: str | None = None


class NewPassword(SQLModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)
