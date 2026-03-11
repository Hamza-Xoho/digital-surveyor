# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the HTTP API layer for vehicle access assessments — the core
# feature of Digital Surveyor.
#
# WHAT THE APP DOES:
#   Digital Surveyor helps UK removals / haulage companies decide whether a
#   particular vehicle (e.g. an 18-tonne rigid HGV, a Luton van) can physically
#   reach a delivery address.  It checks road width, gradient, height barriers,
#   weight limits, turning space, and more.
#
# WHAT THIS FILE DOES:
#   It exposes five FastAPI endpoints mounted at /assessments:
#
#   1. POST /assessments/quick  — "fire and forget" assessment.  No login
#      required.  Runs the full 7-stage pipeline for a UK postcode and returns
#      Green/Amber/Red ratings per vehicle class plus GeoJSON map overlays.
#      Protected by IP-based rate limiting so anonymous users cannot rack up
#      expensive external API calls.
#
#   2. POST /assessments/       — authenticated version of the above.  Runs
#      the same pipeline but also persists the result to PostgreSQL so the
#      user can revisit it later in their assessment history.
#
#   3. GET  /assessments/geodata/{postcode} — debug/verification endpoint.
#      Returns the raw OS MasterMap (Ordnance Survey) GeoJSON features around
#      a postcode in both British National Grid (BNG, EPSG:27700) and WGS84
#      (EPSG:4326, i.e. lat/lon) coordinate systems.  Useful for checking
#      that the OS API integration is returning sensible geometry.
#
#   4. GET  /assessments/       — list the authenticated user's past assessments
#      with pagination (skip/limit).
#
#   5. GET  /assessments/{id}   — retrieve a single past assessment's full
#      result payload by its UUID.
#
#   6. PATCH /assessments/{id}/notes — update the free-text notes field on an
#      existing assessment (e.g. "Narrow access confirmed on site visit").
#
# HOW IT FITS IN THE OVERALL ARCHITECTURE:
#   Frontend  →  this file (HTTP routes)  →  pipeline.py (orchestrator)
#                                          →  crud.py    (database persistence)
#
#   The routes are thin: they validate input, delegate to the pipeline or CRUD
#   layer, translate domain exceptions into HTTP status codes, and shape the
#   JSON response.  No business logic lives here.
#
# ERROR STRATEGY:
#   Domain exceptions (InvalidPostcodeError, PostcodeNotFoundError,
#   ExternalAPIError) are caught and mapped to appropriate HTTP codes:
#     - 400 Bad Request   → invalid or unknown postcode
#     - 502 Bad Gateway   → an upstream API (OS Data Hub, HERE, postcodes.io)
#                           failed or returned an error
#     - 500 Internal      → unexpected/unhandled pipeline failure
#     - 404 Not Found     → assessment UUID doesn't exist or belongs to another user
#     - 429 Too Many Req  → rate limit exceeded (handled by the dependency)
# =============================================================================

"""Assessment endpoints — run new assessments and retrieve history."""

# -- Standard library imports --
import json       # Used to deserialise the results_json column when returning stored assessments
import logging    # Structured logging; each log line is tagged with this module's name
import uuid       # UUIDs are the primary key type for assessments in the database
from typing import Any  # Return type for route handlers (FastAPI serialises dicts to JSON)

# -- FastAPI framework imports --
from fastapi import APIRouter, Depends, HTTPException, Query
# APIRouter    — groups related endpoints under a shared URL prefix and OpenAPI tag
# Depends      — FastAPI's dependency injection mechanism; used here for auth and rate limiting
# HTTPException — raises an HTTP error response (e.g. 400, 404, 502) with a JSON detail body
# Query        — declares a query-string parameter with validation and OpenAPI documentation

# -- Pydantic imports --
from pydantic import BaseModel, Field
# BaseModel — used to define the request body schema for the PATCH /notes endpoint
# Field     — adds validation constraints (e.g. max_length) and metadata to model fields

# -- Application dependency injection types --
from app.api.deps import CurrentUser, SessionDep
# CurrentUser — an Annotated type alias that resolves (via Depends) to the authenticated
#               User ORM object.  Routes that declare this parameter automatically require
#               a valid JWT Bearer token.
# SessionDep  — an Annotated type alias that resolves to a SQLModel Session connected to
#               the PostgreSQL database.  The session is created per-request and closed
#               automatically when the request finishes.

# -- Rate limiting dependency --
from app.core.rate_limit import check_assessment_rate_limit
# A FastAPI dependency function.  When listed in a route's `dependencies=[...]`,
# it runs before the handler and raises HTTP 429 if the client IP has exceeded
# the allowed number of assessment requests per minute (10 in prod, 100 in dev).
# This protects against abuse because each assessment triggers multiple paid
# external API calls (OS Data Hub, HERE routing, etc.).

# -- CRUD (Create/Read/Update/Delete) functions for the Assessment database table --
from app.crud import create_assessment, get_assessment, list_assessments, update_assessment_notes
# These are thin wrappers around SQLModel/SQLAlchemy that handle database
# operations.  Keeping them in crud.py separates persistence logic from HTTP
# concerns, making both easier to test independently.

# -- Domain-specific exception types --
from app.errors import ExternalAPIError, InvalidPostcodeError, PostcodeNotFoundError
# InvalidPostcodeError  — raised when the postcode fails regex validation
#                         (UK postcodes have a specific format, e.g. "SW1A 1AA").
# PostcodeNotFoundError — raised when postcodes.io returns no result for a
#                         syntactically valid postcode (e.g. the postcode has
#                         been decommissioned).
# ExternalAPIError      — raised when any upstream API (OS Data Hub, HERE Maps,
#                         postcodes.io, Open Elevation) returns an HTTP error
#                         or times out.

# -- Geocoding service --
from app.services.geocoding import geocode_postcode
# Converts a UK postcode string (e.g. "BN1 1AB") into a dict containing:
#   - latitude / longitude  (WGS84, for map display)
#   - easting / northing    (British National Grid / OSGB36, for OS API queries)
#   - normalised postcode   (uppercased, spaced correctly)
# Uses the free postcodes.io API under the hood.

# -- Ordnance Survey MasterMap feature services --
from app.services.os_features import fetch_area_features, fetch_line_features, get_features_wgs84
# fetch_area_features — calls the OS MasterMap WFS (Web Feature Service) to
#                       retrieve polygon geometries (buildings, road surfaces,
#                       pavements) within a radius of the given BNG coordinates.
# fetch_line_features — similar, but retrieves line geometries (kerb edges,
#                       fences, walls) used for measuring road widths.
# get_features_wgs84  — reprojects an entire GeoJSON FeatureCollection from
#                       British National Grid (EPSG:27700) to WGS84 (EPSG:4326)
#                       so that Leaflet / web maps can display it.

# -- Pipeline orchestrator --
from app.services.pipeline import run_full_assessment
# The main entry point for the 7-stage assessment pipeline.  Given a postcode,
# it geocodes it, fetches OS/OSM geometry, computes road widths, analyses
# gradients (LiDAR or API), checks turning space, queries HERE for route
# restrictions, and finally scores everything as Green/Amber/Red per vehicle.
# When trace_enabled=True it also returns a detailed execution log.

# Module-level logger.  Log messages from this module appear as
# "app.api.routes.assessments: <message>" in the application logs,
# making it easy to filter assessment-route-specific events.
logger = logging.getLogger(__name__)

# Create a FastAPI APIRouter that groups all assessment-related endpoints.
# - prefix="/assessments" means all routes below are relative to /assessments
#   (the full URL depends on where main.py mounts this router, typically
#   under /api/v1/assessments).
# - tags=["assessments"] groups these endpoints in the auto-generated OpenAPI
#   (Swagger) docs under a collapsible "assessments" section.
router = APIRouter(prefix="/assessments", tags=["assessments"])


# =============================================================================
# ENDPOINT 1: Quick (unauthenticated) assessment
# =============================================================================
# This is the "try before you sign up" endpoint.  No JWT token is needed,
# but rate limiting IS enforced (via the dependency) to prevent abuse.
@router.post("/quick", dependencies=[Depends(check_assessment_rate_limit)])
async def quick_assessment(
    # The UK postcode to assess, passed as a query parameter.
    # "..." means the parameter is required (no default value).
    postcode: str = Query(..., description="UK postcode e.g. BN1 1AB"),

    # Optional filter: if provided, only assess these vehicle classes
    # (e.g. ["Luton Van", "18t Rigid"]).  If None/omitted, all built-in
    # vehicle classes are assessed.
    vehicle_classes: list[str] | None = Query(None, description="Filter by vehicle class names"),

    # When True, the response includes a detailed "trace" array showing
    # every pipeline step — useful for debugging why a particular rating
    # was given.  Adds overhead, so off by default.
    trace: bool = Query(False, description="Include deep pipeline trace in response"),
) -> Any:
    """
    Full access assessment for a UK postcode.
    Returns Green/Amber/Red rating per vehicle class with GeoJSON overlays.
    Add ?trace=true to include a detailed pipeline execution log.
    """
    try:
        # Delegate to the 7-stage pipeline.  This is an async call because the
        # pipeline makes multiple concurrent HTTP requests to external APIs
        # (postcodes.io, OS Data Hub, HERE Maps, Open Elevation).
        result = await run_full_assessment(postcode, vehicle_classes=vehicle_classes, trace_enabled=trace)

    # --- Error handling: map domain exceptions to HTTP status codes ---

    except (InvalidPostcodeError, PostcodeNotFoundError) as e:
        # Client sent a malformed or non-existent postcode — this is a client
        # error, so respond with 400 Bad Request.
        raise HTTPException(status_code=400, detail=str(e))

    except ExternalAPIError as e:
        # One of the upstream APIs (OS, HERE, postcodes.io) failed or timed
        # out.  This is not the client's fault, so respond with 502 Bad Gateway
        # to signal that a dependency is misbehaving.
        raise HTTPException(status_code=502, detail=str(e))

    except Exception:
        # Catch-all for unexpected errors (bugs, edge cases).  Log the full
        # traceback so developers can investigate, but return a generic 500
        # to avoid leaking internal details to the client.
        logger.exception("Assessment pipeline error for postcode %s", postcode)
        raise HTTPException(status_code=500, detail="Assessment pipeline error")

    # If the pipeline succeeded, return the full result dict.  FastAPI
    # automatically serialises it to JSON.  The result contains:
    #   - postcode, latitude, longitude, easting, northing
    #   - overall_rating ("GREEN", "AMBER", or "RED")
    #   - per-vehicle ratings and per-check details
    #   - GeoJSON feature collections for the frontend map
    #   - (optionally) the trace log if ?trace=true
    return result


# =============================================================================
# ENDPOINT 2: Authenticated assessment with persistence
# =============================================================================
# Same as /quick but requires a valid JWT token (via CurrentUser) and saves
# the result to the database so the user can view it in their history.
@router.post("/", dependencies=[Depends(check_assessment_rate_limit)])
async def create_and_persist_assessment(
    # SessionDep injects a database session for this request.
    session: SessionDep,

    # CurrentUser injects the authenticated user.  If the JWT is missing or
    # invalid, FastAPI automatically responds with 401/403 before this
    # handler even runs.
    current_user: CurrentUser,

    # Same query parameters as the /quick endpoint.
    postcode: str = Query(..., description="UK postcode e.g. BN1 1AB"),
    vehicle_classes: list[str] | None = Query(None, description="Filter by vehicle class names"),
    trace: bool = Query(False, description="Include deep pipeline trace in response"),
) -> Any:
    """
    Run a full assessment and persist the results for the authenticated user.
    Add ?trace=true to include a detailed pipeline execution log.
    """
    try:
        # Run the same 7-stage pipeline as the /quick endpoint.
        result = await run_full_assessment(postcode, vehicle_classes=vehicle_classes, trace_enabled=trace)

    # Same exception-to-HTTP mapping as /quick.
    except (InvalidPostcodeError, PostcodeNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ExternalAPIError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception("Assessment pipeline error for postcode %s", postcode)
        raise HTTPException(status_code=500, detail="Assessment pipeline error")

    # -- Persist the result to the database --
    # create_assessment() inserts a row into the "assessment" table.  It stores:
    #   - owner_id: links the assessment to the authenticated user
    #   - postcode: the normalised postcode string (e.g. "BN1 1AB")
    #   - latitude/longitude: WGS84 coordinates for map display
    #   - easting/northing: British National Grid coords (used by OS APIs)
    #   - overall_rating: the worst-case rating across all vehicle classes
    #     ("GREEN", "AMBER", or "RED")
    #   - results: the entire pipeline output, serialised as JSON in a TEXT column
    #     (results_json).  This allows the user to revisit the full detail later
    #     without re-running the (expensive) pipeline.
    assessment = create_assessment(
        session=session,
        owner_id=current_user.id,
        postcode=result["postcode"],
        latitude=result["latitude"],
        longitude=result["longitude"],
        easting=result["easting"],
        northing=result["northing"],
        overall_rating=result["overall_rating"],
        results=result,
    )

    # Return the pipeline result enriched with the database record's ID and
    # creation timestamp, so the frontend can immediately link to the persisted
    # assessment without a separate GET request.
    return {
        "id": str(assessment.id),           # UUID → string for JSON serialisation
        "created_at": assessment.created_at, # datetime of when the row was created
        **result,                            # spread the full pipeline output
    }


# =============================================================================
# ENDPOINT 3: Raw geodata for debugging
# =============================================================================
# This endpoint does NOT run the scoring pipeline.  It only geocodes the
# postcode and fetches the raw Ordnance Survey MasterMap geometry, returning
# it as GeoJSON in both coordinate reference systems (CRS).  Developers and
# testers use this to verify that the OS API integration is returning sensible
# features (correct area, expected geometry types, reasonable feature count).
@router.get("/geodata/{postcode}")
async def get_geodata(postcode: str) -> Any:
    """
    Returns raw OS MasterMap GeoJSON around a postcode.
    For debugging and verifying the OS API integration.
    """
    try:
        # Step 1: Convert the postcode to coordinates.
        # Returns a dict with latitude, longitude, easting, northing, and
        # the normalised postcode string.
        coords = await geocode_postcode(postcode)
    except (InvalidPostcodeError, PostcodeNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ExternalAPIError as e:
        raise HTTPException(status_code=502, detail=str(e))

    # Step 2: Fetch OS MasterMap features using British National Grid coordinates.
    # "Area features" are polygons: buildings, road surfaces, pavements, gardens,
    # water bodies — anything with a 2D footprint.
    area_features = await fetch_area_features(coords["easting"], coords["northing"])

    # "Line features" are linear geometries: kerb edges, fences, walls, hedges.
    # The pipeline uses these to measure road widths (distance between opposing
    # kerb lines).
    line_features = await fetch_line_features(coords["easting"], coords["northing"])

    # Combine both feature sets into a single list for convenience.
    # Each feature is a standard GeoJSON Feature with geometry and properties.
    all_features = area_features.get("features", []) + line_features.get("features", [])

    # Build the response with diagnostic metadata (counts) and the geometry
    # in two coordinate systems.
    return {
        # Echo back the normalised postcode.
        "postcode": coords["postcode"],

        # The centre point in WGS84 (lat/lon) for the frontend to centre the map.
        "centre": {"lat": coords["latitude"], "lon": coords["longitude"]},

        # Feature counts help developers quickly spot issues (e.g. "expected
        # ~200 features but got 0" indicates an OS API key or connectivity problem).
        "feature_count": len(all_features),
        "area_feature_count": len(area_features.get("features", [])),
        "line_feature_count": len(line_features.get("features", [])),

        # The raw GeoJSON FeatureCollection in British National Grid (EPSG:27700).
        # BNG uses eastings/northings in metres — good for distance calculations
        # but cannot be displayed directly on a Leaflet map (which expects lat/lon).
        "features_geojson": {
            "type": "FeatureCollection",
            "features": all_features,
        },

        # The same features reprojected to WGS84 (EPSG:4326) so the frontend
        # can display them on a standard web map (Leaflet / Mapbox / Google Maps).
        # get_features_wgs84() converts each coordinate pair from BNG → lat/lon
        # using the OSGB36 datum transformation.
        "features_geojson_wgs84": get_features_wgs84({
            "type": "FeatureCollection",
            "features": all_features,
        }),
    }


# =============================================================================
# ENDPOINT 4: List authenticated user's past assessments
# =============================================================================
# Returns a paginated summary list — not the full result payloads.  The
# frontend uses this to populate the "Assessment History" page.
@router.get("/")
def list_user_assessments(
    session: SessionDep,
    current_user: CurrentUser,
    # Pagination: skip the first N records (for offset-based paging).
    skip: int = 0,
    # Pagination: return at most this many records.
    limit: int = 100,
) -> Any:
    """List past assessments for the current user."""
    # Fetch a page of assessments owned by this user, ordered newest-first.
    # Also returns the total count so the frontend can render pagination controls.
    items, total = list_assessments(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
    )

    # Shape the response as a summary list.  We intentionally omit the full
    # results_json here to keep the payload small — the user can fetch the
    # full detail for a specific assessment via GET /{assessment_id}.
    return {
        "data": [
            {
                "id": str(a.id),                 # UUID → string
                "postcode": a.postcode,           # e.g. "BN1 1AB"
                "overall_rating": a.overall_rating,  # "GREEN", "AMBER", or "RED"
                "latitude": a.latitude,           # WGS84 latitude
                "longitude": a.longitude,         # WGS84 longitude
                "notes": a.notes,                 # user-editable free-text notes
                "created_at": a.created_at,       # when the assessment was run
            }
            for a in items
        ],
        "count": total,  # total number of assessments (for pagination math)
    }


# =============================================================================
# ENDPOINT 5: Get full detail for a single assessment
# =============================================================================
# Returns the complete pipeline output that was stored at assessment time,
# including per-vehicle ratings, per-check details, and GeoJSON overlays.
@router.get("/{assessment_id}")
def get_assessment_detail(
    session: SessionDep,
    current_user: CurrentUser,
    # FastAPI automatically validates that the path parameter is a valid UUID.
    assessment_id: uuid.UUID,
) -> Any:
    """Get a specific assessment by ID."""
    # Look up the assessment row by its primary key.
    assessment = get_assessment(session=session, assessment_id=assessment_id)

    # Ownership check: users may only view their own assessments.  We also
    # treat "not found" and "belongs to someone else" identically (404) to
    # avoid leaking information about other users' assessment IDs.
    if not assessment or assessment.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Assessment not found")

    # The full pipeline output was stored as a JSON string in the results_json
    # TEXT column.  Deserialise it back into a Python dict so FastAPI can
    # re-serialise it as JSON in the response.
    try:
        results = json.loads(assessment.results_json)
    except (json.JSONDecodeError, TypeError):
        # If the stored JSON is corrupted or None (e.g. from a failed save),
        # return None rather than crashing.  The frontend handles this
        # gracefully by showing "Results unavailable".
        results = None

    return {
        "id": str(assessment.id),
        "postcode": assessment.postcode,
        "overall_rating": assessment.overall_rating,
        "notes": assessment.notes,
        "created_at": assessment.created_at,
        "results": results,  # the full pipeline output dict (or None)
    }


# =============================================================================
# Request body schema for the PATCH /notes endpoint
# =============================================================================
# Using a Pydantic model rather than a raw query parameter because:
#   1. The notes field can be long (up to 2000 chars) — awkward in a URL.
#   2. A JSON body is the conventional way to send data in PATCH requests.
#   3. Pydantic automatically validates max_length and generates OpenAPI schema.
class NotesUpdate(BaseModel):
    # The new notes text.  Can be set to None to clear existing notes.
    # max_length=2000 prevents excessively large notes from bloating the DB.
    notes: str | None = Field(default=None, max_length=2000)


# =============================================================================
# ENDPOINT 6: Update notes on an existing assessment
# =============================================================================
# Allows users to annotate an assessment with free-text notes after the fact,
# e.g. "Confirmed on site visit — access is tight but possible for a Luton van".
# Uses HTTP PATCH because only the notes field is being updated, not the whole
# assessment resource.
@router.patch("/{assessment_id}/notes")
def update_notes(
    # Path parameter: which assessment to update.
    assessment_id: uuid.UUID,
    # Request body: the new notes value (parsed and validated by Pydantic).
    body: NotesUpdate,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Update notes on an assessment."""
    # Delegate to the CRUD layer, which handles the ownership check internally:
    # it returns None if the assessment doesn't exist or belongs to a different
    # user, preventing users from modifying each other's assessments.
    assessment = update_assessment_notes(
        session=session,
        assessment_id=assessment_id,
        owner_id=current_user.id,
        notes=body.notes,
    )

    # If the CRUD function returned None, the assessment either doesn't exist
    # or belongs to another user.  Return 404 in both cases (same rationale
    # as in get_assessment_detail: don't leak other users' IDs).
    if not assessment:
        raise HTTPException(status_code=404, detail="Assessment not found")

    # Return only the fields that changed (id for reference + the updated notes).
    # A minimal response keeps the payload small and makes it clear what was
    # actually modified.
    return {
        "id": str(assessment.id),
        "notes": assessment.notes,
    }
