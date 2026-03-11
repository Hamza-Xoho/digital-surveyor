# =============================================================================
# Operational models: Job scheduling & Driver Feedback
# =============================================================================
# These models support day-to-day operations: scheduling removal jobs,
# assigning crews, and collecting post-job driver feedback to continuously
# improve the accuracy of constraint data.
# =============================================================================

import uuid
from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, Relationship, SQLModel

from app.models.base import get_datetime_utc
from app.models.users import User


class Questionnaire(SQLModel, table=True):
    """Customer questionnaire linked to a route or assessment.

    Auto-generated with pre-filled answers from assessment data.
    Accessible via unique token (no login required).
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    token: str = Field(max_length=64, unique=True, index=True)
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
    prefilled_json: str | None = None
    responses_json: str | None = None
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
    crew_names: str | None = Field(default=None, max_length=500)
    vehicle_class: str | None = Field(default=None, max_length=50)
    status: str = Field(default="scheduled", max_length=20)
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
    constraint_type: str | None = Field(default=None, max_length=50)
    reported_severity: str | None = Field(default=None, max_length=10)
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = Field(default=None, max_length=2000)
    actual_measurement: float | None = None
    road_condition: str | None = Field(default=None, max_length=50)
    access_difficulty: str | None = Field(default=None, max_length=20)
    parking_available: bool | None = None
    parking_notes: str | None = Field(default=None, max_length=500)
    recommendations: str | None = Field(default=None, max_length=2000)
    overall_rating: int | None = None  # 1-5 star rating
    verified: bool = False
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    job: Job | None = Relationship(back_populates="feedback")
