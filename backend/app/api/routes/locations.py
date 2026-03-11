"""Saved location endpoints — save and manage frequently assessed locations."""

# =============================================================================
# BIG PICTURE
# =============================================================================
# This module provides the REST API for "saved locations" -- a bookmarking
# feature that lets removal/haulage company users save UK postcodes they
# visit frequently (e.g. their depot, a repeat customer's address).
#
# Why this exists:
#   Surveyors repeatedly assess the same addresses. Rather than re-typing
#   a postcode every time they create a new job or route, they can save it
#   here with a human-friendly label like "Depot" or "Customer Site A" and
#   then reference it later.
#
# What it does:
#   - Full CRUD (Create, Read/List, Update, Delete) for saved locations.
#   - Auto-geocoding: on creation the UK postcode is resolved to lat/lon
#     coordinates via an external geocoding service, so saved locations
#     are immediately plottable on a map.
#   - Per-user scoping: every location is owned by the user who created it;
#     users never see each other's saved locations.
#   - UUID primary keys for all location records.
#
# Endpoints exposed (all under /locations prefix):
#   GET    /           -- list all of the current user's saved locations
#   POST   /           -- create a new saved location (with auto-geocoding)
#   PATCH  /{id}       -- update a location's label or notes
#   DELETE /{id}       -- delete a saved location
# =============================================================================

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

# CurrentUser: a FastAPI dependency that extracts and validates the
#   authenticated user from the JWT token on every request.  Ensures
#   all endpoints in this module are protected -- unauthenticated
#   callers get a 401 before reaching any handler logic.
# SessionDep: a FastAPI dependency that provides a SQLModel database
#   session (backed by PostgreSQL + PostGIS).  Automatically opened
#   at the start of a request and closed/committed at the end.
from app.api.deps import CurrentUser, SessionDep

# CRUD helpers from the centralised CRUD module.  These abstract the
# raw SQL/ORM queries so route handlers stay thin and testable.
from app.crud import (
    create_saved_location,
    delete_saved_location,
    list_saved_locations,
    update_saved_location,
)

# geocode_postcode: async helper that calls an external geocoding API
# (e.g. postcodes.io) to resolve a UK postcode string like "SW1A 1AA"
# into a dict with normalised postcode, latitude, and longitude.
from app.services.geocoding import geocode_postcode

# All routes in this file share the /locations URL prefix and the
# "locations" OpenAPI tag (used for grouping in auto-generated docs).
router = APIRouter(prefix="/locations", tags=["locations"])


# ---------------------------------------------------------------------------
# Request body schemas (Pydantic models)
# ---------------------------------------------------------------------------

class LocationCreate(BaseModel):
    """Schema for creating a new saved location.

    The caller supplies the postcode and a label; the backend handles
    geocoding to derive lat/lon automatically.
    """
    # Human-readable name chosen by the user, e.g. "Head Office", "Depot".
    label: str
    # UK postcode to geocode, e.g. "SW1A 1AA".  This is resolved to lat/lon
    # on the server side so the frontend never needs to call a geocoding API.
    postcode: str
    # Optional free-text notes, e.g. "Ring bell on arrival", "Loading bay at rear".
    notes: str | None = None


class LocationUpdate(BaseModel):
    """Schema for partially updating an existing saved location.

    Only label and notes are mutable.  The postcode (and therefore
    the coordinates) are immutable after creation -- if the user needs
    a different postcode they should delete and re-create.
    """
    # New label, or None to leave unchanged.
    label: str | None = None
    # New notes, or None to leave unchanged.
    notes: str | None = None


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------

@router.get("/")
def list_locations(
    session: SessionDep,       # DB session injected by FastAPI
    current_user: CurrentUser, # Authenticated user extracted from JWT
) -> Any:
    """List saved locations for the current user."""
    # Fetch all locations owned by this user.  The CRUD layer filters by
    # owner_id so users never accidentally see another user's bookmarks.
    locations = list_saved_locations(session=session, owner_id=current_user.id)

    # Serialize each ORM model into a plain dict for the JSON response.
    # UUIDs are cast to strings because JSON has no native UUID type.
    return [
        {
            "id": str(loc.id),         # UUID -> string for JSON serialization
            "label": loc.label,
            "postcode": loc.postcode,
            "latitude": loc.latitude,  # Pre-geocoded latitude (float)
            "longitude": loc.longitude, # Pre-geocoded longitude (float)
            "notes": loc.notes,
            "created_at": loc.created_at,
        }
        for loc in locations
    ]


@router.post("/")
async def create_location(
    body: LocationCreate,      # Validated request body (label + postcode + notes)
    session: SessionDep,       # DB session
    current_user: CurrentUser, # Authenticated user
) -> Any:
    """Save a new location by postcode. Geocodes automatically."""
    # Step 1: Geocode the raw postcode to get normalised postcode + lat/lon.
    # This is async because it makes an HTTP call to an external geocoding
    # API (e.g. postcodes.io).  If the postcode is invalid or the service
    # is unreachable, geocode_postcode raises an appropriate exception.
    coords = await geocode_postcode(body.postcode)

    # Step 2: Persist the new location in the database.
    # We use coords["postcode"] (the normalised form returned by the geocoder)
    # rather than body.postcode (the raw user input) so that stored postcodes
    # are consistently formatted (e.g. "sw1a1aa" -> "SW1A 1AA").
    location = create_saved_location(
        session=session,
        owner_id=current_user.id,        # Tie this location to the current user
        label=body.label,
        postcode=coords["postcode"],     # Normalised postcode from geocoder
        latitude=coords["latitude"],     # Latitude resolved by geocoder
        longitude=coords["longitude"],   # Longitude resolved by geocoder
        notes=body.notes,
    )

    # Step 3: Return the newly created location (including its server-generated
    # id and created_at timestamp) so the frontend can update its UI immediately
    # without needing a follow-up GET request.
    return {
        "id": str(location.id),
        "label": location.label,
        "postcode": location.postcode,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "notes": location.notes,
        "created_at": location.created_at,
    }


@router.patch("/{location_id}")
def update_location(
    location_id: uuid.UUID,    # Path parameter: which location to update
    body: LocationUpdate,      # Validated partial-update body
    session: SessionDep,       # DB session
    current_user: CurrentUser, # Authenticated user
) -> Any:
    """Update a saved location's label or notes."""
    # Attempt the update.  The CRUD layer checks both the location_id AND
    # the owner_id, ensuring users can only modify their own locations
    # (this prevents IDOR -- Insecure Direct Object Reference -- attacks).
    location = update_saved_location(
        session=session,
        location_id=location_id,
        owner_id=current_user.id,  # Ownership check: must belong to this user
        label=body.label,          # None means "don't change"
        notes=body.notes,          # None means "don't change"
    )

    # If the CRUD layer returns None, either the location doesn't exist
    # or it belongs to a different user -- either way, 404 is appropriate
    # (we don't distinguish to avoid leaking info about other users' data).
    if not location:
        raise HTTPException(status_code=404, detail="Location not found")

    # Return the full updated location object so the frontend can reflect
    # changes immediately.
    return {
        "id": str(location.id),
        "label": location.label,
        "postcode": location.postcode,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "notes": location.notes,
        "created_at": location.created_at,
    }


@router.delete("/{location_id}")
def delete_location(
    location_id: uuid.UUID,    # Path parameter: which location to delete
    session: SessionDep,       # DB session
    current_user: CurrentUser, # Authenticated user
) -> Any:
    """Delete a saved location."""
    # Attempt to delete.  Like update, the CRUD layer scopes the delete
    # to the current user's locations to prevent users deleting each
    # other's bookmarks.
    deleted = delete_saved_location(
        session=session,
        location_id=location_id,
        owner_id=current_user.id,  # Ownership check
    )

    # False/None return means the location was not found (or not owned by
    # this user).  Return 404 to stay consistent with update behaviour.
    if not deleted:
        raise HTTPException(status_code=404, detail="Location not found")

    # Return a simple confirmation message.  No body data is needed because
    # the resource no longer exists.
    return {"message": "Location deleted"}
