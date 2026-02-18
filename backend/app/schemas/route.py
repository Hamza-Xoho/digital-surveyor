"""Route planning request/response schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class RoutePlanRequest(BaseModel):
    pickup_postcode: str = Field(
        ..., pattern=r"^[A-Za-z]{1,2}\d[A-Za-z\d]?\s*\d[A-Za-z]{2}$"
    )
    destination_postcode: str = Field(
        ..., pattern=r"^[A-Za-z]{1,2}\d[A-Za-z\d]?\s*\d[A-Za-z]{2}$"
    )
    vehicle_classes: list[str] | None = None


class RouteLegResponse(BaseModel):
    id: uuid.UUID
    leg_index: int
    origin_lat: float
    origin_lon: float
    origin_postcode: str | None = None
    origin_label: str | None = None
    dest_lat: float
    dest_lon: float
    dest_postcode: str | None = None
    dest_label: str | None = None
    distance_m: float | None = None
    duration_s: float | None = None
    overall_rating: str | None = None
    polyline: list[list[float]] = []  # [[lat, lon], ...]
    constraints: list[dict[str, Any]] = []


class RoutePlanResponse(BaseModel):
    id: uuid.UUID
    waypoints: list[dict[str, Any]]
    legs: list[RouteLegResponse]
    total_distance_m: float | None = None
    total_duration_s: float | None = None
    overall_rating: str | None = None
    vehicle_class: str
    created_at: datetime | None = None


class RouteListItem(BaseModel):
    id: uuid.UUID
    waypoints: list[dict[str, Any]]
    total_distance_m: float | None = None
    total_duration_s: float | None = None
    overall_rating: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


class RouteListResponse(BaseModel):
    data: list[RouteListItem]
    count: int
