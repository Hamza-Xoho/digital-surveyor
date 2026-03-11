# =============================================================================
# Route planning models
# =============================================================================
# A Route is a multi-waypoint journey (e.g. depot -> pickup -> destination).
# It is split into RouteLeg segments, each independently assessed.
# Constraints discovered along each leg are linked via RouteConstraint.
# =============================================================================

import uuid
from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, Relationship, SQLModel

from app.models.base import get_datetime_utc
from app.models.users import User


class Route(SQLModel, table=True):
    """A multi-waypoint route planned through the system.

    Routes typically have 2-3 waypoints for a removal job:
      depot (office) -> pickup address -> delivery address

    Each consecutive pair of waypoints becomes a RouteLeg with its own
    assessment.  The Route stores aggregated results across all legs.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # JSON-serialised array of waypoint objects.
    waypoints_json: str  # JSON array of {lat, lon, postcode, label}
    # WKT LineString of the full route geometry.
    route_geom: str | None = None
    # Total driving distance (metres) and time (seconds) across all legs.
    total_distance_m: float | None = None
    total_duration_s: float | None = None
    # Worst-case rating across all legs.
    overall_rating: str | None = Field(default=None, max_length=10)
    # Aggregated constraint-scan results serialised as JSON.
    results_json: str | None = None
    notes: str | None = Field(default=None, max_length=2000)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="routes")
    # Ordered list of legs; cascade ensures legs are deleted with the route.
    legs: list["RouteLeg"] = Relationship(back_populates="route", cascade_delete=True)


class RouteLeg(SQLModel, table=True):
    """One segment of a Route — a single origin-to-destination pair.

    For a 3-waypoint route (A -> B -> C) there would be two legs:
      leg 0: A -> B
      leg 1: B -> C
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    route_id: uuid.UUID = Field(
        foreign_key="route.id", nullable=False, ondelete="CASCADE"
    )
    leg_index: int  # 0-based position in the route
    # --- Origin coordinates and metadata ---
    origin_lat: float
    origin_lon: float
    origin_postcode: str | None = Field(default=None, max_length=10)
    origin_label: str | None = Field(default=None, max_length=200)
    # --- Destination coordinates and metadata ---
    dest_lat: float
    dest_lon: float
    dest_postcode: str | None = Field(default=None, max_length=10)
    dest_label: str | None = Field(default=None, max_length=200)
    # WKT LineString geometry for this leg.
    leg_geom: str | None = None
    # Driving distance (metres) and time (seconds) for this leg.
    distance_m: float | None = None
    duration_s: float | None = None
    # Per-leg traffic-light rating.
    overall_rating: str | None = Field(default=None, max_length=10)
    # Detailed per-leg constraint scan results as JSON.
    results_json: str | None = None
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    route: Route | None = Relationship(back_populates="legs")
    # Constraints discovered along this leg (junction table entries).
    constraints: list["RouteConstraint"] = Relationship(
        back_populates="leg", cascade_delete=True
    )


class Constraint(SQLModel, table=True):
    """A known physical restriction at a specific geographic point.

    Constraints are imported via ETL from external data sources:
      - Network Rail bridge strike data (height/weight limits)
      - OpenStreetMap highway tags (width restrictions, access gates)
      - Manual entries by operators
    """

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
    source_id: str | None = Field(default=None, max_length=255, index=True)
    verified: bool = False
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class RouteConstraint(SQLModel, table=True):
    """Junction table linking a Constraint to a RouteLeg.

    Records every constraint found along a leg's geometry, including how
    severe it is for the chosen vehicle and the measured vs. threshold values.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    leg_id: uuid.UUID = Field(
        foreign_key="routeleg.id", nullable=False, ondelete="CASCADE"
    )
    constraint_id: uuid.UUID | None = Field(
        default=None, foreign_key="constraint.id", ondelete="SET NULL"
    )
    distance_along_m: float | None = None
    severity: str = Field(max_length=10)  # GREEN, AMBER, RED
    vehicle_class: str | None = Field(default=None, max_length=50)
    constraint_type: str = Field(max_length=50)
    measured_value: float | None = None
    threshold_value: float | None = None
    detail: str | None = Field(default=None, max_length=500)
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    leg: RouteLeg | None = Relationship(back_populates="constraints")
    constraint: Constraint | None = Relationship()
