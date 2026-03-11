# =============================================================================
# BIG PICTURE
# =============================================================================
#
# This module defines the FastAPI routes for **vehicle profiles** — the
# physical descriptions of trucks, vans, and other vehicles whose ability
# to reach a delivery address is being assessed.
#
# There are TWO flavours of vehicle profile in the system:
#
# 1. **Default (built-in) profiles**
#    Pre-defined in a JSON file (e.g. "Standard 18t Box", "Large Van").
#    They are loaded once at startup via the `vehicles` service and served
#    read-only. No authentication is needed to browse them because they
#    are public reference data.
#
# 2. **Custom profiles**
#    User-created profiles stored in the PostgreSQL database. These let a
#    surveyor define bespoke vehicles that aren't covered by the defaults
#    (e.g. an unusual low-loader with non-standard dimensions). All custom
#    profile endpoints require an authenticated user.
#
# Each profile carries physical dimensions and operational thresholds:
#
#   width_m          -> overall body width; compared to road width
#   height_m         -> overall height; compared to bridge clearances
#   length_m         -> overall length; affects turning feasibility
#   weight_kg        -> gross vehicle weight; checked against weight limits
#   turning_radius_m -> minimum turning circle; checked at cul-de-sacs
#   mirror_width_m   -> side-mirror protrusion added to effective width
#
# These values are fed into the scoring engine, which produces a
# Green / Amber / Red rating for every constraint encountered on the
# route (bridge heights, narrow pinch-points, weight-restricted roads,
# tight turning spaces, etc.).
#
# Route overview:
#   GET  /vehicles/               -> list all default profiles (public)
#   GET  /vehicles/{vehicle_class} -> get one default profile by slug (public)
#   GET  /vehicles/custom/list    -> list authenticated user's custom profiles
#   POST /vehicles/custom         -> create a custom profile (auth required)
#   DELETE /vehicles/custom/{id}  -> delete a custom profile (auth required)
# =============================================================================

"""Vehicle profile endpoints — static defaults + custom profiles."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

# CurrentUser is a FastAPI dependency that extracts and validates the
# authenticated user from the JWT bearer token in the request header.
# SessionDep is a dependency that provides a SQLModel database session,
# automatically opened/closed per request.
from app.api.deps import CurrentUser, SessionDep

# CRUD helpers live in a central module rather than inline here, keeping
# route handlers thin and business logic reusable in tests and services.
from app.crud import (
    create_vehicle_profile,
    delete_vehicle_profile,
    list_vehicle_profiles,
)

# get_vehicles  -> returns a filtered list of default profiles by class slug.
# load_all_vehicles -> returns the full cached tuple of every default profile.
# Both read from a JSON file that is loaded once and cached via lru_cache.
from app.services.vehicles import get_vehicles, load_all_vehicles

# ---------------------------------------------------------------------------
# Create the router instance.  All routes in this module are grouped under
# the "/vehicles" URL prefix and tagged "vehicles" so they appear together
# in the auto-generated OpenAPI / Swagger UI documentation.
# ---------------------------------------------------------------------------
router = APIRouter(prefix="/vehicles", tags=["vehicles"])


# ===========================================================================
# DEFAULT (BUILT-IN) VEHICLE PROFILE ENDPOINTS
# ===========================================================================
# These endpoints serve the pre-defined vehicle catalogue that ships with
# the application.  They are read-only and do NOT require authentication,
# because the data is static reference material visible to everyone.
# ===========================================================================


@router.get("/")
def list_vehicles() -> Any:
    """List all default vehicle profiles."""
    # load_all_vehicles() returns an immutable tuple (for lru_cache
    # compatibility).  We wrap it in list() so the JSON response is a
    # standard JSON array rather than relying on FastAPI's tuple handling.
    return list(load_all_vehicles())


@router.get("/{vehicle_class}")
def get_vehicle(vehicle_class: str) -> Any:
    """Get a single vehicle profile by class name."""
    # vehicle_class is a slug like "luton_van" or "box_truck_18t".
    # get_vehicles() accepts a list of slugs, so we pass a single-element
    # list and expect at most one result back.
    matches = get_vehicles([vehicle_class])

    # If no profile matches the slug, return 404 so the frontend can
    # display a meaningful "not found" message rather than an empty body.
    if not matches:
        raise HTTPException(
            status_code=404, detail=f"Vehicle class '{vehicle_class}' not found"
        )

    # Return the first (and only) matching profile dict.
    return matches[0]


# ===========================================================================
# CUSTOM VEHICLE PROFILE ENDPOINTS
# ===========================================================================
# Custom profiles let authenticated users define vehicles beyond the
# built-in catalogue.  They are persisted in the database (VehicleProfile
# table) and require a valid JWT token on every request.
# ===========================================================================

# --- Custom vehicle profiles ---


# ---------------------------------------------------------------------------
# Pydantic request-body schema for creating a custom vehicle profile.
# Field constraints enforce physically plausible values and protect the
# database from garbage data:
#
#   - max_length on strings prevents unbounded text storage.
#   - gt=0 ensures all dimensions are positive (a zero-width truck is
#     meaningless and would break downstream division/comparison logic).
#   - Upper bounds (le=10, le=30, etc.) are generous but prevent clearly
#     impossible values like a 999-metre-long vehicle.
# ---------------------------------------------------------------------------
class VehicleCreate(BaseModel):
    # Human-readable label shown in the UI (e.g. "My Custom Flatbed")
    name: str = Field(max_length=100)

    # Machine-readable slug used as a key in assessments (e.g. "custom_flatbed_01")
    vehicle_class: str = Field(max_length=50)

    # --- Physical dimensions ---
    # width_m: body width in metres (excluding mirrors; mirrors added separately).
    width_m: float = Field(gt=0, le=10)

    # length_m: overall length bumper-to-bumper in metres.
    length_m: float = Field(gt=0, le=30)

    # height_m: overall height in metres (roof / highest fixed point).
    height_m: float = Field(gt=0, le=10)

    # weight_kg: gross vehicle weight in kilograms.
    # Stored as int because official UK weight plates use whole kilograms.
    weight_kg: int = Field(gt=0, le=100000)

    # --- Operational thresholds ---
    # turning_radius_m: minimum turning circle radius in metres.
    # Used to decide whether the vehicle can turn around at a cul-de-sac.
    turning_radius_m: float = Field(gt=0, le=30)

    # mirror_width_m: side-mirror protrusion on each side in metres.
    # Added to width_m to compute the effective swept width when checking
    # narrow road pinch-points. Defaults to 0.25 m (a typical wing mirror).
    mirror_width_m: float = Field(default=0.25, ge=0, le=1)


@router.get("/custom/list")
def list_custom_vehicles(
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """List all custom vehicle profiles."""
    # Query the database for all VehicleProfile rows.
    # Note: currently returns ALL custom profiles, not filtered by user.
    # The CurrentUser dependency is still required to ensure only
    # authenticated users can see the custom catalogue.
    #
    # We manually build dicts rather than returning the SQLModel objects
    # directly so that:
    #   1. The UUID `id` is serialised as a string (JSON has no native UUID).
    #   2. We have explicit control over which fields appear in the response,
    #      avoiding accidental exposure of internal DB columns.
    return [
        {
            "id": str(v.id),
            "name": v.name,
            "vehicle_class": v.vehicle_class,
            "width_m": v.width_m,
            "length_m": v.length_m,
            "height_m": v.height_m,
            "weight_kg": v.weight_kg,
            "turning_radius_m": v.turning_radius_m,
            "mirror_width_m": v.mirror_width_m,
            "created_at": v.created_at,
        }
        for v in list_vehicle_profiles(session=session)
    ]


@router.post("/custom")
def create_custom_vehicle(
    body: VehicleCreate,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Create a custom vehicle profile."""
    # Delegate to the CRUD layer, which constructs a VehicleProfile
    # SQLModel instance, adds it to the session, commits, and returns
    # the persisted object (now carrying a server-generated UUID and
    # timestamps).
    vehicle = create_vehicle_profile(
        session=session,
        name=body.name,
        vehicle_class=body.vehicle_class,
        width_m=body.width_m,
        length_m=body.length_m,
        height_m=body.height_m,
        weight_kg=body.weight_kg,
        turning_radius_m=body.turning_radius_m,
        mirror_width_m=body.mirror_width_m,
    )

    # Return the newly created profile as a plain dict.
    # Same manual serialisation strategy as list_custom_vehicles —
    # UUID -> str, and only the fields the frontend needs.
    return {
        "id": str(vehicle.id),
        "name": vehicle.name,
        "vehicle_class": vehicle.vehicle_class,
        "width_m": vehicle.width_m,
        "length_m": vehicle.length_m,
        "height_m": vehicle.height_m,
        "weight_kg": vehicle.weight_kg,
        "turning_radius_m": vehicle.turning_radius_m,
        "mirror_width_m": vehicle.mirror_width_m,
    }


@router.delete("/custom/{vehicle_id}")
def delete_custom_vehicle(
    vehicle_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Delete a custom vehicle profile."""
    # FastAPI automatically parses the path parameter into a uuid.UUID,
    # returning a 422 Validation Error if the string isn't a valid UUID.
    # This prevents malformed IDs from ever reaching the database layer.
    deleted = delete_vehicle_profile(session=session, vehicle_id=vehicle_id)

    # delete_vehicle_profile returns False if no row matched the UUID
    # (already deleted or never existed).  Surface this as a 404 so the
    # frontend can inform the user rather than silently succeeding.
    if not deleted:
        raise HTTPException(status_code=404, detail="Vehicle profile not found")

    # Return a simple acknowledgement. The frontend uses the 200 status
    # code (not the body) to confirm success and remove the card from
    # the vehicle list UI.
    return {"message": "Deleted"}
