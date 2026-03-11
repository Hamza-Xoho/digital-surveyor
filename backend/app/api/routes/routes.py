# ===========================================================================
# BIG PICTURE
# ===========================================================================
#
# This module defines the FastAPI REST endpoints for **multi-waypoint truck
# route planning** in the Digital Surveyor system — a tool used by UK
# removal and haulage companies to determine whether specific trucks can
# physically reach a pickup and delivery address.
#
# DOMAIN CONTEXT:
#   A "route" in this system is NOT just driving directions.  It represents
#   a full vehicle-access assessment: can a 7.5-tonne rigid truck drive from
#   our depot in Burgess Hill to the pickup postcode in SW1A 1AA and onward
#   to the destination postcode in OX1 1PT, given low bridges, narrow roads,
#   weight limits, and HGV restrictions along the way?
#
# HOW ROUTES ARE STRUCTURED:
#   - A Route has an ordered list of waypoints (depot → pickup → destination).
#   - Between each consecutive pair of waypoints sits a "RouteLeg" — the
#     driving segment from one waypoint to the next.
#   - Each leg stores its own polyline (the road geometry from Valhalla),
#     distance, duration, and a list of "constraints" (things that might
#     block or impede the truck, e.g. a low bridge at 3.8 m on a road
#     where the truck is 4.0 m tall).
#   - Each constraint has a severity: RED (blocked), AMBER (caution), or
#     GREEN (clear).
#   - The route's overall_rating is the worst-case across all legs —
#     if any leg is RED, the whole route is RED.
#
# ENDPOINTS PROVIDED:
#   POST /routes/plan          — Plan a new route (rate-limited).
#   GET  /routes/              — List the current user's saved routes.
#   GET  /routes/{route_id}    — Get full detail for one route (legs,
#                                 polylines, constraints).
#   GET  /routes/{route_id}/report.pdf — Generate a downloadable PDF
#                                 report with maps, street imagery, and
#                                 property-access analysis.
#   DELETE /routes/{route_id}  — Delete a route and its legs (cascade).
#
# AUTHENTICATION:
#   All endpoints require a valid JWT.  The CurrentUser dependency
#   extracts the authenticated user from the token and is used to scope
#   queries so that users can only see/modify their own routes.
#
# ===========================================================================

"""Route planning endpoints — plan multi-waypoint truck routes."""

import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

# CurrentUser: FastAPI dependency that decodes the JWT and returns the
#   authenticated User model instance.  Used to scope all queries to the
#   logged-in user so they cannot access other users' routes.
# SessionDep: Annotated SQLModel Session dependency that yields a database
#   session from the connection pool, automatically closing it after the
#   request completes.
from app.api.deps import CurrentUser, SessionDep

# Rate-limiter dependency — prevents abuse of the computationally expensive
# route-planning endpoint.  Without this, a single user could hammer the
# Valhalla routing engine, Overpass API, and other external services.
from app.core.rate_limit import check_assessment_rate_limit

# CRUD helpers that encapsulate the raw SQL queries for route persistence.
# These keep the route handler functions thin — all database logic lives
# in app/crud.py rather than being scattered across endpoint functions.
from app.crud import delete_route, get_route, list_routes

# Domain-specific exceptions raised by the pipeline layers:
#   ExternalAPIError    — Valhalla, postcodes.io, or Overpass returned an error.
#   InvalidPostcodeError — The postcode string failed the UK format regex.
#   PostcodeNotFoundError — The postcode is syntactically valid but does not
#                           exist in the postcodes.io database.
from app.errors import ExternalAPIError, InvalidPostcodeError, PostcodeNotFoundError

# Pydantic schemas for request validation and response serialization.
#   RoutePlanRequest   — Validates incoming JSON: pickup_postcode,
#                        destination_postcode, optional vehicle_classes list.
#   RoutePlanResponse  — Shapes the outgoing JSON with legs, polylines, etc.
#   RouteLegResponse   — Sub-schema for individual legs within a route response.
#   RouteListResponse  — Paginated list response with data + count.
from app.schemas.route import (
    RouteLegResponse,
    RouteListResponse,
    RoutePlanRequest,
    RoutePlanResponse,
)

# The high-level pipeline orchestrator.  plan_route() runs the full two-phase
# assessment: Phase 1 geocodes postcodes and computes the Valhalla truck route;
# Phase 2 runs trace_attributes, Overpass enrichment, corridor width analysis,
# gradient analysis, constraint scanning, and scoring.  See route_pipeline.py
# for the detailed breakdown of all 7 stages.
from app.services.route_pipeline import plan_route

# Valhalla polyline decoder — Valhalla returns route geometry as a compact
# encoded polyline string (similar to Google's format but at 6-digit precision).
# decode_polyline() turns it into a list of [lat, lon] pairs that the frontend
# can render on a Leaflet map.
from app.services.valhalla import decode_polyline

# Module-level logger.  All log messages from this module will appear under
# the logger name "app.api.routes.routes", making it easy to filter in
# structured logging or Sentry.
logger = logging.getLogger(__name__)

# Create the FastAPI sub-router.  All endpoints defined here will be
# mounted under /api/v1/routes/ by the parent router in app/api/main.py.
# The "routes" tag groups these endpoints in the auto-generated OpenAPI docs.
router = APIRouter(prefix="/routes", tags=["routes"])


# ---------------------------------------------------------------------------
# POST /routes/plan — Plan a new multi-waypoint truck route
# ---------------------------------------------------------------------------
# This is the primary "do the thing" endpoint.  It kicks off the full
# assessment pipeline: geocode postcodes → build waypoint list → call
# Valhalla for truck routing → run constraint analysis → persist everything.
#
# The rate-limit dependency (check_assessment_rate_limit) is injected via
# FastAPI's `dependencies` parameter rather than as a function argument
# because we don't need its return value — it either passes silently or
# raises an HTTPException(429) to block the request.
# ---------------------------------------------------------------------------
@router.post("/plan", dependencies=[Depends(check_assessment_rate_limit)])
async def plan_new_route(
    body: RoutePlanRequest,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Plan a truck route from office → pickup → destination.

    Geocodes postcodes, computes route via Valhalla for each vehicle type,
    and persists the results.
    """
    try:
        # Delegate to the pipeline orchestrator.  This is an async function
        # because it makes network calls to external services (postcodes.io,
        # Valhalla, Overpass API).  The pipeline creates Route and RouteLeg
        # rows in the database and returns a response dict/list ready to
        # send back to the client.
        results = await plan_route(
            session=session,
            owner_id=current_user.id,
            # The two UK postcodes the user entered in the frontend.
            # The depot/office address is prepended automatically by the
            # pipeline, so the full route becomes: office → pickup → dest.
            pickup_postcode=body.pickup_postcode,
            destination_postcode=body.destination_postcode,
            # Optional list of vehicle classes to assess (e.g. ["7.5t", "18t"]).
            # If None, the pipeline uses a default set of common UK truck sizes.
            vehicle_classes=body.vehicle_classes,
        )
    except (InvalidPostcodeError, PostcodeNotFoundError) as e:
        # Client error — the user typed a bad or non-existent UK postcode.
        # Return 400 so the frontend can show a validation message.
        raise HTTPException(status_code=400, detail=str(e))
    except ExternalAPIError as e:
        # Upstream dependency failure — Valhalla, postcodes.io, or Overpass
        # is down or returned an unexpected response.  502 Bad Gateway
        # signals to the client (and to monitoring) that the problem is
        # with an external service, not with our code.
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        # Catch-all for unexpected errors.  We log the full traceback with
        # logger.exception() so it shows up in error monitoring (e.g. Sentry),
        # but we return a generic message to the client to avoid leaking
        # internal details.
        logger.exception(
            "Route planning error: %s → %s",
            body.pickup_postcode,
            body.destination_postcode,
        )
        raise HTTPException(status_code=500, detail="Route planning pipeline error")

    return results


# ---------------------------------------------------------------------------
# GET /routes/ — List saved routes for the authenticated user
# ---------------------------------------------------------------------------
# Returns a paginated list of route summaries (no leg/constraint detail).
# The frontend uses this to populate the "My Routes" dashboard.
# ---------------------------------------------------------------------------
@router.get("/")
def list_user_routes(
    session: SessionDep,
    current_user: CurrentUser,
    # Pagination parameters — skip = offset, limit = page size.
    # Defaults give the first 100 routes, which covers most users.
    skip: int = 0,
    limit: int = 100,
) -> Any:
    """List saved routes for the current user."""
    # list_routes() returns a tuple of (items, total_count).  The total
    # count is needed for frontend pagination controls even when only a
    # page-worth of items is returned.
    items, total = list_routes(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
    )
    # Build the response dict manually rather than using a Pydantic model
    # because the waypoints are stored as a JSON string in the database
    # (waypoints_json) and need to be deserialized back into a list of dicts.
    return {
        "data": [
            {
                # Convert the UUID to a string for JSON serialization.
                "id": str(r.id),
                # waypoints_json is a TEXT column containing a JSON array of
                # {lat, lon, postcode, label} objects.  We parse it here so
                # the frontend receives a proper array, not a raw string.
                "waypoints": json.loads(r.waypoints_json) if r.waypoints_json else [],
                # Aggregate route metrics — summed across all legs.
                "total_distance_m": r.total_distance_m,
                "total_duration_s": r.total_duration_s,
                # Worst-case rating across all legs: RED > AMBER > GREEN.
                # A single RED leg makes the entire route RED.
                "overall_rating": r.overall_rating,
                # Free-text notes the user may have added to the route.
                "notes": r.notes,
                "created_at": r.created_at,
            }
            for r in items
        ],
        # Total count of routes owned by this user (not just this page).
        "count": total,
    }


# ---------------------------------------------------------------------------
# GET /routes/{route_id} — Full route detail with legs and constraints
# ---------------------------------------------------------------------------
# Returns the complete route including every leg's polyline (for map
# rendering) and every constraint (for the constraint summary table).
# This is the endpoint the frontend calls when the user clicks into a
# specific route from the dashboard.
# ---------------------------------------------------------------------------
@router.get("/{route_id}")
def get_route_detail(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
) -> Any:
    """Get a specific route with legs and constraints."""
    route = get_route(session=session, route_id=route_id)
    # Ownership check — users must not be able to view routes they don't own.
    # We treat "not found" and "not yours" identically (404) to avoid
    # leaking information about the existence of other users' routes.
    if not route or route.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Route not found")

    # Build the legs list.  Each leg is a segment of the route between two
    # consecutive waypoints (e.g. depot→pickup, pickup→destination).
    legs = []
    # Sort legs by leg_index to guarantee the order matches the waypoint
    # sequence, since the ORM may return them in arbitrary order.
    for leg in sorted(route.legs, key=lambda l: l.leg_index):
        # Decode the Valhalla-encoded polyline into [[lat, lon], ...] pairs.
        # The frontend needs these to draw the route line on the Leaflet map.
        polyline = []
        if leg.leg_geom:
            try:
                polyline = decode_polyline(leg.leg_geom)
            except Exception:
                # If decoding fails (e.g. corrupted data), log a warning but
                # don't crash the entire response — the route is still usable
                # without the polyline, just without the drawn path on the map.
                logger.warning("Failed to decode polyline for leg %s", leg.id)

        # Collect all constraints for this leg.  Constraints are things like
        # "low bridge at 3.8m" or "weight limit 7.5t" that may block the
        # vehicle.  Each has a severity (RED/AMBER/GREEN), the measured and
        # threshold values, and a human-readable detail string.
        constraints = []
        for rc in leg.constraints:
            constraints.append({
                "id": str(rc.id),
                # Type of constraint: e.g. "height", "weight", "width", "hgv_restriction".
                "constraint_type": rc.constraint_type,
                # RED = blocked, AMBER = caution, GREEN = clear.
                "severity": rc.severity,
                # Which vehicle class this constraint applies to (e.g. "18t").
                # Different trucks may have different constraint profiles for
                # the same road segment.
                "vehicle_class": rc.vehicle_class,
                # How far along the leg (in metres) this constraint occurs.
                # Used to place constraint markers on the map.
                "distance_along_m": rc.distance_along_m,
                # The actual measurement (e.g. bridge clearance = 3.8m).
                "measured_value": rc.measured_value,
                # The vehicle's requirement (e.g. truck height = 4.0m).
                "threshold_value": rc.threshold_value,
                # Human-readable explanation, e.g. "Bridge clearance 3.8m,
                # vehicle height 4.0m — does not fit".
                "detail": rc.detail,
            })

        legs.append({
            "id": str(leg.id),
            # Zero-based index indicating this leg's position in the route
            # (0 = depot→pickup, 1 = pickup→destination, etc.).
            "leg_index": leg.leg_index,
            # Origin and destination coordinates + labels for this leg.
            "origin_lat": leg.origin_lat,
            "origin_lon": leg.origin_lon,
            "origin_postcode": leg.origin_postcode,
            "origin_label": leg.origin_label,
            "dest_lat": leg.dest_lat,
            "dest_lon": leg.dest_lon,
            "dest_postcode": leg.dest_postcode,
            "dest_label": leg.dest_label,
            # Driving distance and time for this leg only.
            "distance_m": leg.distance_m,
            "duration_s": leg.duration_s,
            # Worst-case constraint severity for this individual leg.
            "overall_rating": leg.overall_rating,
            # Decoded polyline for map rendering.
            "polyline": polyline,
            # All constraints found on this leg.
            "constraints": constraints,
        })

    return {
        "id": str(route.id),
        # Deserialize the stored JSON string of waypoints.
        "waypoints": json.loads(route.waypoints_json) if route.waypoints_json else [],
        "legs": legs,
        # Aggregate metrics across all legs.
        "total_distance_m": route.total_distance_m,
        "total_duration_s": route.total_duration_s,
        "overall_rating": route.overall_rating,
        "notes": route.notes,
        "created_at": route.created_at,
        # results_json stores the raw pipeline output (the full response from
        # plan_route).  This is a denormalized copy kept for debugging and
        # for the PDF report generator which needs the raw assessment data.
        "results": json.loads(route.results_json) if route.results_json else None,
    }


# ---------------------------------------------------------------------------
# GET /routes/{route_id}/report.pdf — Generate a PDF assessment report
# ---------------------------------------------------------------------------
# Produces a professional PDF document that logistics companies can print,
# email to clients, or attach to job sheets.  The report includes:
#   - Route summary (distance, duration, overall rating)
#   - A Folium-generated static map image showing the route
#   - Constraint table with severity indicators
#   - Mapillary street-level photographs of key waypoints
#   - Property access analysis for the destination (driveway width, etc.)
#   - Vehicle specification details
#
# This endpoint is intentionally heavyweight — it calls multiple external
# services (Mapillary API, Folium tile server) and runs WeasyPrint for
# HTML-to-PDF conversion.  It is not rate-limited separately because the
# route must already exist (so the expensive planning has already happened).
# ---------------------------------------------------------------------------
@router.get("/{route_id}/report.pdf")
async def get_route_report_pdf(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
    # Optional query parameter to filter the report to a single vehicle class.
    # Example: ?vehicle_class=18t would show only constraints relevant to an
    # 18-tonne truck.  If omitted, the report uses the first available class.
    vehicle_class: str | None = Query(default=None),
) -> Response:
    """Generate a PDF report for a route assessment.

    Optionally filter by vehicle_class. If not specified, uses the first
    vehicle class available.
    """
    # ---- Lazy imports ----
    # These are imported inside the function rather than at module level for
    # two reasons:
    #   1. They pull in heavy dependencies (WeasyPrint, Folium, Jinja2,
    #      httpx for Mapillary) that are only needed for PDF generation,
    #      not for the much more frequently called plan/list/detail endpoints.
    #   2. It keeps the module's import time fast, which matters for test
    #      startup and for the first request after a cold start.
    from app.services.mapillary import fetch_images_for_route
    from app.services.pdf_report import generate_route_report_pdf, generate_route_map_image
    from app.services.property_access import assess_property_access
    from app.services.vehicles import get_vehicles

    # Fetch the route from the database and verify ownership.
    route = get_route(session=session, route_id=route_id)
    if not route or route.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Route not found")

    # Deserialize waypoints from JSON.  Waypoints are stored as a JSON string
    # because their schema is flexible ({lat, lon, postcode, label}) and they
    # are always read/written as a complete list, never queried individually.
    waypoints = json.loads(route.waypoints_json) if route.waypoints_json else []

    # ---- Collect leg data and constraints for the report ----
    # We iterate through all legs, building two parallel structures:
    #   legs_data      — simplified leg dicts for the PDF template
    #   all_constraints — flat list of every constraint across all legs,
    #                     used for the summary score calculation below.
    legs_data = []
    all_constraints = []

    for leg in sorted(route.legs, key=lambda l: l.leg_index):
        # Decode the polyline for this leg (same logic as get_route_detail).
        polyline = []
        if leg.leg_geom:
            try:
                polyline = decode_polyline(leg.leg_geom)
            except Exception:
                logger.warning("Failed to decode polyline for report leg %s", leg.leg_index)

        # Filter constraints by vehicle_class if the query parameter was
        # provided.  This allows generating a report targeted at a specific
        # truck size rather than showing constraints for all vehicle classes.
        leg_constraints = []
        for rc in leg.constraints:
            # If a vehicle_class filter is active, skip constraints that
            # belong to a different vehicle class.
            if vehicle_class and rc.vehicle_class != vehicle_class:
                continue
            c = {
                "constraint_type": rc.constraint_type,
                "severity": rc.severity,
                "detail": rc.detail,
                "measured_value": rc.measured_value,
                "threshold_value": rc.threshold_value,
                # Include leg_index so the PDF template can label which leg
                # each constraint belongs to (e.g. "Leg 1: Depot → Pickup").
                "leg_index": leg.leg_index,
            }
            leg_constraints.append(c)
            # Also add to the flat list for aggregate scoring.
            all_constraints.append(c)

        legs_data.append({
            "leg_index": leg.leg_index,
            "origin_label": leg.origin_label,
            "dest_label": leg.dest_label,
            "distance_m": leg.distance_m,
            "duration_s": leg.duration_s,
            "overall_rating": leg.overall_rating,
            # Polyline is needed by the map image generator (Folium) to draw
            # the route line on the static map embedded in the PDF.
            "polyline": polyline,
            "constraints": leg_constraints,
        })

    # ---- Resolve vehicle profile ----
    # get_vehicles() returns a list of vehicle specification dicts (name,
    # height, width, length, weight, etc.).  If the user specified a vehicle
    # class filter, we fetch just that one; otherwise we get all available
    # vehicles and pick the first as a fallback.
    vehicles = get_vehicles([vehicle_class] if vehicle_class else None)
    vehicle = vehicles[0] if vehicles else {"name": "Unknown", "vehicle_class": "unknown"}

    # ---- Build the aggregate score summary ----
    # The score summary appears at the top of the PDF report as a traffic-
    # light indicator: RED / AMBER / GREEN.
    #
    # Scoring logic uses worst-case aggregation:
    #   - Any RED constraint → overall RED (route is blocked)
    #   - No REDs but some AMBERs → overall AMBER (proceed with caution)
    #   - No REDs and no AMBERs → GREEN (clear for access)
    red = sum(1 for c in all_constraints if c.get("severity") == "RED")
    amber = sum(1 for c in all_constraints if c.get("severity") == "AMBER")
    overall = "RED" if red else ("AMBER" if amber else "GREEN")

    score = {
        "overall_rating": overall,
        # Total number of constraints found across all legs.
        "constraint_count": len(all_constraints),
        "red_count": red,
        "amber_count": amber,
        # Human-readable recommendation string displayed prominently in
        # the report header.  Examples:
        #   "18t Rigid BLOCKED — 2 critical constraint(s)"
        #   "7.5t Rigid access with caution — 1 warning(s)"
        #   "Clear for LWB Van"
        "recommendation": (
            f"{vehicle['name']} BLOCKED — {red} critical constraint(s)"
            if red
            else (
                f"{vehicle['name']} access with caution — {amber} warning(s)"
                if amber
                else f"Clear for {vehicle['name']}"
            )
        ),
    }

    # ---- Fetch Mapillary street-level imagery ----
    # Mapillary is a crowd-sourced street-view platform (like Google Street
    # View but with an open API).  We fetch up to 2 images per waypoint to
    # embed in the PDF so the logistics team can visually confirm road
    # conditions without visiting the site.
    street_images = {}
    try:
        street_images = await fetch_images_for_route(waypoints, limit_per_point=2)
    except Exception:
        # Non-critical — if Mapillary is down or returns no images, the
        # report is still generated, just without street-view photos.
        logger.warning("Failed to fetch Mapillary images for report")

    # ---- Property access assessment for the destination ----
    # This checks the physical characteristics of the destination property:
    # driveway width, turning circle, bollards, etc.  It's only meaningful
    # if we have at least 3 waypoints (depot, pickup, destination) because
    # the destination is always the last waypoint.
    property_access = None
    if len(waypoints) >= 3:
        # The destination is the final waypoint in the list.
        dest_wp = waypoints[-1]
        try:
            property_access = assess_property_access(
                session=session,
                lat=dest_wp["lat"],
                lon=dest_wp["lon"],
                postcode=dest_wp.get("postcode"),
            )
        except Exception:
            # Non-critical — the report can be generated without property
            # access data.  The PDF template handles None gracefully.
            logger.warning("Property access assessment failed for report")

    # ---- Generate the static map image ----
    # Uses Folium (a Python wrapper around Leaflet.js) to create a map with
    # waypoint markers and the route polyline drawn on it.  The map is
    # rendered to a PNG image and Base64-encoded so it can be embedded
    # directly in the HTML template without needing an external file.
    map_image = generate_route_map_image(waypoints, legs_data)

    # ---- Assemble the route summary dict for the PDF template ----
    # This is a simplified version of the route data — the PDF template
    # only needs a few top-level fields, not the full ORM model.
    route_dict = {
        "id": str(route.id),
        "total_distance_m": route.total_distance_m,
        "total_duration_s": route.total_duration_s,
        "overall_rating": route.overall_rating,
    }

    # ---- Render the PDF ----
    # generate_route_report_pdf() uses Jinja2 to render an HTML template
    # with all the collected data, then converts it to PDF bytes using
    # WeasyPrint.  WeasyPrint is a CSS-based PDF engine that supports
    # modern HTML/CSS for layout, headers/footers, and page breaks.
    try:
        pdf_bytes = generate_route_report_pdf(
            route=route_dict,
            legs=legs_data,
            waypoints=waypoints,
            vehicle=vehicle,
            constraints=all_constraints,
            score=score,
            street_images=street_images,
            property_access=property_access,
            # Base64-encoded PNG of the Folium map, embedded inline in the
            # PDF via a data URI (<img src="data:image/png;base64,...">).
            map_image_base64=map_image,
        )
    except RuntimeError as e:
        # WeasyPrint may raise RuntimeError if the HTML template is invalid
        # or if there's a system-level issue (e.g. missing fonts).
        raise HTTPException(status_code=500, detail=str(e))

    # Return the PDF bytes as a downloadable file.  The Content-Disposition
    # header tells the browser to offer a "Save As" dialog with a sensible
    # default filename (e.g. "route-report-abc123.pdf").
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=route-report-{route_id}.pdf"},
    )


# ---------------------------------------------------------------------------
# DELETE /routes/{route_id} — Delete a route and all its legs/constraints
# ---------------------------------------------------------------------------
# Deletes the route from the database.  The cascade configuration on the
# ORM model ensures that all child RouteLeg and RouteConstraint rows are
# also deleted, so there are no orphaned records.
#
# Only the route's owner can delete it — the CRUD function checks owner_id.
# ---------------------------------------------------------------------------
@router.delete("/{route_id}")
def delete_user_route(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
) -> Any:
    """Delete a route."""
    # delete_route() returns True if a matching route was found and deleted,
    # False if the route doesn't exist or belongs to another user.
    deleted = delete_route(
        session=session, route_id=route_id, owner_id=current_user.id
    )
    if not deleted:
        # Same 404 response whether the route doesn't exist or belongs to
        # someone else — prevents enumeration attacks.
        raise HTTPException(status_code=404, detail="Route not found")
    return {"message": "Route deleted"}
