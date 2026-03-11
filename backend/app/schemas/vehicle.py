# ─────────────────────────────────────────────────────────────────────
# BIG PICTURE
# ─────────────────────────────────────────────────────────────────────
# This module defines the Pydantic schemas for **vehicle profiles** —
# the central configuration object that drives every route assessment.
#
# A vehicle profile captures two kinds of data:
#
#   1. PHYSICAL DIMENSIONS (width, height, length, weight, etc.)
#      These describe the vehicle itself.  The constraint scanner uses
#      them to decide whether the vehicle physically fits under a bridge,
#      through a narrow lane, or around a tight corner.
#
#   2. SCORING THRESHOLDS (gradient limits, clearance margins, etc.)
#      These tune the Green / Amber / Red rating system.  A heavy HGV
#      might flag a 12% gradient as AMBER, while a light Transit van
#      could handle the same hill comfortably.  Thresholds let users
#      calibrate the system to their specific fleet vehicle.
#
# Schemas defined here:
#   - VehicleProfileCreate : input payload when creating/updating a profile
#   - VehicleProfileRead   : output payload returned by the API (adds id)
#   - VehicleProfileList   : paginated list wrapper for the /vehicles endpoint
#
# These schemas mirror the VehicleProfile SQLModel in models.py but
# intentionally exclude server-managed fields (id, created_at) from
# the create payload so clients cannot set them directly.
# ─────────────────────────────────────────────────────────────────────

import uuid

from pydantic import BaseModel


class VehicleProfileCreate(BaseModel):
    """Input schema for creating or updating a vehicle profile.

    Fields fall into two groups: physical dimensions (used by the
    constraint scanner to measure fit) and scoring thresholds (used
    to decide Green/Amber/Red severity ratings).
    """

    # ── Identification ────────────────────────────────────────────
    # Human-readable label for the profile (e.g. "Ford Transit L3H3")
    name: str
    # Broad classification bucket (e.g. "van", "rigid", "artic").
    # Used in UI grouping and default-threshold lookups.
    vehicle_class: str

    # ── Physical Dimensions ───────────────────────────────────────
    # Body width in metres, excluding mirrors.  This is the bare
    # chassis width — mirrors are added separately via mirror_width_m
    # so the effective width formula is:
    #   total = width_m + (2 * mirror_width_m) + width_clearance_m
    width_m: float
    # Bumper-to-bumper length in metres.  Used to check whether the
    # vehicle can negotiate tight junctions and turning circles.
    length_m: float
    # Height from ground to highest fixed point (roof / beacon bar)
    # in metres.  The scanner adds height_margin_m on top of this
    # to create a safe comparison against bridge clearances.
    height_m: float
    # Gross vehicle weight in kilograms (not tonnes).  Compared
    # against weight-restricted roads and bridges with posted limits.
    weight_kg: int
    # Kerb-to-kerb turning radius in metres.  Determines whether the
    # vehicle can navigate roundabouts and sharp bends on the route.
    turning_radius_m: float

    # ── Optional / Extended Dimensions ────────────────────────────
    # How far each side mirror protrudes beyond the body, in metres.
    # Doubled and added to width_m when calculating total vehicle width.
    # Default 0.25m (25cm) is typical for commercial vehicles.
    mirror_width_m: float = 0.25
    # Distance between front and rear axle centres, in metres.
    # Optional — used for more precise swept-path analysis when
    # available, but the scanner can fall back to turning_radius_m.
    wheelbase_m: float | None = None
    # Maximum weight on a single axle, in kilograms.  Some bridges
    # have per-axle limits rather than gross weight limits.
    # Optional because many users only know the gross weight.
    axle_weight_kg: int | None = None

    # ── Scoring Thresholds ────────────────────────────────────────
    # These thresholds control when the constraint scanner triggers
    # AMBER (caution) or RED (no-go) ratings.  Defaults are tuned
    # for a typical medium-duty commercial vehicle.

    # Extra metres added to height_m before comparing against bridge
    # clearances.  Accounts for vehicle bounce on uneven roads,
    # tyre pressure variation, and measurement uncertainty.
    # Default 0.15m (15cm) is a conservative safety buffer.
    height_margin_m: float = 0.15
    # Road gradient (slope) percentage that triggers an AMBER rating.
    # Slopes at or above this value are flagged as cautionary.
    # Default 12% — roughly a 1-in-8 hill, challenging for laden HGVs.
    gradient_amber_pct: float = 12
    # Road gradient percentage that triggers a RED (no-go) rating.
    # Slopes at or above this value are considered unsafe.
    # Default 18% — roughly a 1-in-5.5 hill, dangerous for most
    # commercial vehicles due to braking and rollback risks.
    gradient_red_pct: float = 18
    # Minimum side clearance (in metres) required between the vehicle
    # (including mirrors) and road-edge obstacles like walls or hedges.
    # Added once (not per side) to the total width calculation.
    # Default 0.30m (30cm) gives a reasonable passing margin.
    width_clearance_m: float = 0.30
    # UK driving licence category required to operate this vehicle
    # (e.g. "C", "C+E", "B").  Purely informational — displayed in
    # reports but not used in scoring logic.
    licence_category: str | None = None


class VehicleProfileRead(VehicleProfileCreate):
    """Output schema returned by the API when reading a vehicle profile.

    Inherits every field from VehicleProfileCreate and adds the
    server-generated UUID primary key.  The Config.from_attributes
    flag allows Pydantic to populate this schema directly from a
    SQLModel/SQLAlchemy ORM instance (attribute access, not dict).
    """

    # Server-generated UUID primary key, assigned on creation.
    id: uuid.UUID

    class Config:
        # Allow construction from ORM model attributes (SQLModel rows)
        # rather than requiring a plain dict.
        from_attributes = True


class VehicleProfileList(BaseModel):
    """Paginated list response for the GET /vehicles endpoint.

    Wraps a list of VehicleProfileRead objects together with a total
    count so the frontend can render pagination controls.
    """

    # The page of vehicle profiles returned by the current query.
    data: list[VehicleProfileRead]
    # Total number of profiles matching the query (across all pages),
    # used by the frontend to calculate total page count.
    count: int
