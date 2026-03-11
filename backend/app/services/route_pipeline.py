"""Route planning pipeline — orchestrates geocoding, routing, and persistence.

Phase 1: Geocode → prepend office → Valhalla route → persist.
Phase 2: trace_attributes → Overpass enrichment → corridor width → gradient →
         constraint scanning → scoring → persist constraints.
"""

# =============================================================================
# BIG PICTURE
# =============================================================================
#
# This module is the **route planning pipeline orchestrator** for the Digital
# Surveyor — a UK vehicle access assessment system.
#
# The system helps logistics companies determine whether a given vehicle (e.g.
# LWB van, 7.5-tonne rigid, 18-tonne articulated) can physically travel from
# the company depot to a pickup address and onward to a destination.  "Can it
# fit?" is the core question: low bridges, narrow roads, weight limits, steep
# gradients, and HGV restrictions can all block a particular vehicle.
#
# The pipeline runs in two phases:
#
#   Phase 1 (fast, user-facing):
#     1. Geocode the user-supplied UK postcodes (pickup + destination) into
#        lat/lon coordinates.
#     2. Prepend the company office (Burgess Hill, West Sussex) as the first
#        waypoint — every route starts at the depot.
#     3. Call the Valhalla open-source routing engine with a truck profile to
#        compute the driving route.  Valhalla already avoids roads that trucks
#        cannot use, but its data is not exhaustive — Phase 2 fills the gaps.
#     4. Persist the Route and RouteLeg rows to the database and return the
#        response immediately so the user sees the map quickly.
#
#   Phase 2 (detailed analysis per leg):
#     1. Valhalla trace_attributes — map-matches the polyline back onto the
#        road network to retrieve OSM way IDs for every road segment.
#     2. Overpass enrichment — queries OpenStreetMap (via the Overpass API) to
#        fetch physical constraint tags (maxheight, maxweight, hgv=no, etc.)
#        for each way ID.
#     3. Corridor width analysis — estimates the road width along the last
#        500 m of each leg's approach to the destination (the tricky bit).
#     4. LiDAR gradient analysis — calculates the road slope along the last
#        500 m using UK Environment Agency LiDAR elevation data.
#     5. Constraint scanning — compares every enrichment result against the
#        current vehicle's physical dimensions and weight to detect constraint
#        hits (e.g. "bridge height 4.0 m, vehicle height 4.2 m").
#     6. Scoring — aggregates constraint hits into a per-vehicle traffic-light
#        rating: GREEN (clear), AMBER (marginal / caution), RED (blocked).
#
# Key domain concepts:
#
#   * Waypoints: Office → Pickup → Destination.  A route always has exactly
#     three waypoints and therefore two "legs".
#   * Vehicle classes: Each physical vehicle type gets its own route analysis
#     because constraints differ — a van fits under a 3.0 m bridge but an
#     18-tonner does not.
#   * Legs: For N waypoints there are N-1 legs.  Each leg is analysed
#     independently, and the overall route rating is the *worst* rating
#     across all legs.
#   * Edge locations: A mapping from OSM way_id to a (lat, lon) position
#     along the polyline, used by the frontend to place constraint markers
#     on the map at the right spot.
#   * RouteConstraint: A database record representing a single detected
#     constraint hit (e.g. "low bridge at way 12345, 4.0 m clearance,
#     vehicle needs 4.2 m") — stored per leg and per vehicle.
#
# =============================================================================

import json
import logging
import uuid
from typing import Any

from sqlmodel import Session

from app.core.config import settings
from app.crud import create_route, create_route_leg
from app.services.constraint_scanner import scan_leg_constraints
from app.services.corridor_analysis import analyse_corridor_width
from app.services.geocoding import geocode_postcode
from app.services.lidar import get_gradient_along_polyline
from app.services.overpass_enrichment import enrich_route_edges
from app.services.scoring import score_route_leg
from app.services.valhalla import (
    compute_truck_route,
    decode_polyline,
    trace_route_attributes,
)
from app.services.vehicles import get_vehicles

logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Public entry point
# -----------------------------------------------------------------------------

async def plan_route(
    *,
    session: Session,
    owner_id: uuid.UUID,
    pickup_postcode: str,
    destination_postcode: str,
    vehicle_classes: list[str] | None = None,
    scan_constraints: bool = True,
) -> list[dict]:
    """Plan a multi-waypoint truck route for each vehicle type.

    Steps:
    1. Geocode pickup and destination postcodes.
    2. Prepend office as first waypoint.
    3. Call Valhalla truck routing for each vehicle type.
    4. Optionally scan constraints along route legs.
    5. Persist Route + RouteLeg + RouteConstraint records.
    6. Return structured responses.

    Returns a list of route results, one per vehicle class.
    """
    # --- Step 1: Geocode postcodes into lat/lon ---
    # Uses the postcodes.io API (free, UK-only) to resolve postcodes like
    # "BN6 9EH" into WGS84 coordinates that Valhalla can route on.
    pickup = await geocode_postcode(pickup_postcode)
    destination = await geocode_postcode(destination_postcode)

    # --- Step 2: Build the ordered list of waypoints ---
    # The office (company depot at Burgess Hill) is always the first waypoint.
    # This ensures every route starts from the same origin so that the full
    # journey — including the initial drive from the depot — is analysed for
    # vehicle constraints.  The office coordinates are stored in settings so
    # they can be changed per deployment.
    waypoints = [
        {
            "lat": settings.DEFAULT_OFFICE_LAT,
            "lon": settings.DEFAULT_OFFICE_LON,
            "label": "Office (Burgess Hill)",
            "postcode": None,
        },
        {
            "lat": pickup["latitude"],
            "lon": pickup["longitude"],
            "label": f"Pickup ({pickup['postcode']})",
            "postcode": pickup["postcode"],
        },
        {
            "lat": destination["latitude"],
            "lon": destination["longitude"],
            "label": f"Destination ({destination['postcode']})",
            "postcode": destination["postcode"],
        },
    ]

    # --- Step 3: Resolve which vehicle profiles to route for ---
    # If the caller specified particular classes (e.g. ["lwb_van", "7_5t"]),
    # use those; otherwise fall back to *all* known vehicle profiles so the
    # user can compare access ratings side by side.
    vehicles = get_vehicles(vehicle_classes)
    if not vehicles:
        vehicles = get_vehicles()  # Fall back to all vehicles

    # --- Step 4: Route independently for each vehicle ---
    # Each vehicle type may have different dimensions, weights, and Valhalla
    # costing parameters (height, width, weight, axle_load, etc.), so each
    # one gets its own Valhalla route call and constraint analysis pass.
    results = []
    for vehicle in vehicles:
        result = await _plan_single_vehicle_route(
            session=session,
            owner_id=owner_id,
            waypoints=waypoints,
            vehicle=vehicle,
            scan_constraints=scan_constraints,
        )
        results.append(result)

    return results


# -----------------------------------------------------------------------------
# Per-vehicle route planning (Phase 1 + Phase 2)
# -----------------------------------------------------------------------------

async def _plan_single_vehicle_route(
    *,
    session: Session,
    owner_id: uuid.UUID,
    waypoints: list[dict],
    vehicle: dict,
    scan_constraints: bool = True,
) -> dict:
    """Plan and persist a route for a single vehicle type.

    This function handles both Phase 1 (routing + persistence) and Phase 2
    (constraint analysis) for one vehicle class.  It is called once per
    vehicle by `plan_route`.
    """
    # --- Phase 1a: Call Valhalla truck routing engine ---
    # Valhalla computes the shortest/fastest truck-legal route between the
    # waypoints.  The vehicle dict contains costing options (height, width,
    # weight) that Valhalla uses to prefer roads suitable for the truck.
    route_result = await compute_truck_route(waypoints, vehicle)

    # If Valhalla cannot find a route (e.g. waypoint on a pedestrian-only
    # street), return an error payload so the caller can display it.
    if "error" in route_result:
        return {
            "vehicle_class": vehicle["vehicle_class"],
            "vehicle_name": vehicle["name"],
            "error": route_result["error"],
            "waypoints": waypoints,
        }

    # --- Phase 1b: Persist the top-level Route record ---
    # The Route model stores the overall journey metadata (total distance,
    # total duration, waypoints JSON).  Individual leg details and constraint
    # results are stored in child RouteLeg / RouteConstraint rows.
    db_route = create_route(
        session=session,
        owner_id=owner_id,
        waypoints_json=json.dumps(waypoints),
        total_distance_m=route_result["summary"]["total_distance_m"],
        total_duration_s=route_result["summary"]["total_duration_s"],
    )

    # --- Process each leg ---
    # For N waypoints we get N-1 legs from Valhalla.  Typically that is
    # two legs: Office→Pickup and Pickup→Destination.  Each leg is analysed
    # and scored independently because a constraint on one leg does not
    # necessarily affect the other.
    legs_response = []

    # Tracks the worst rating seen across all legs.  Initialised to GREEN;
    # any AMBER or RED leg will ratchet this value downward.  This becomes
    # the overall route rating — if even one leg is RED, the whole route
    # is RED for this vehicle.
    worst_leg_rating = "GREEN"

    for leg_data in route_result.get("legs", []):
        leg_idx = leg_data["leg_index"]

        # Identify the origin and destination waypoints for this leg.
        # Leg 0 runs from waypoint[0] to waypoint[1], leg 1 from [1] to [2],
        # and so on.  The guard on `leg_idx + 1` is defensive — it should
        # never trigger given valid Valhalla output.
        origin_wp = waypoints[leg_idx]
        dest_wp = waypoints[leg_idx + 1] if leg_idx + 1 < len(waypoints) else waypoints[-1]

        # The encoded polyline is Valhalla's compressed representation of the
        # route geometry (Google Encoded Polyline format with 6-digit
        # precision).  We store it as-is for compact persistence and decode
        # it into a list of (lat, lon) tuples for constraint analysis and
        # for sending to the frontend's Leaflet map.
        encoded_shape = leg_data.get("shape", "")

        # Decode the polyline into a list of (lat, lon) coordinate pairs.
        # This decoded form is needed by corridor width analysis, gradient
        # analysis, and edge location mapping.
        polyline: list[tuple[float, float]] = []
        if encoded_shape:
            try:
                polyline = decode_polyline(encoded_shape)
            except Exception:
                logger.warning("Failed to decode polyline for leg %d", leg_idx)

        # --- Phase 2: Constraint scanning ---
        # If `scan_constraints` is True and we have a valid polyline, run the
        # full constraint analysis pipeline on this leg.  This is the
        # expensive part — it makes external API calls to Valhalla
        # (trace_attributes), Overpass (OSM tags), and reads local LiDAR data.
        leg_constraints: list[dict[str, Any]] = []
        leg_rating = None
        leg_score: dict[str, Any] = {}

        if scan_constraints and polyline:
            try:
                leg_constraints, leg_score = await _scan_leg(
                    session=session,
                    encoded_shape=encoded_shape,
                    polyline=polyline,
                    vehicle=vehicle,
                )
                # Extract the traffic-light rating (GREEN / AMBER / RED) from
                # the score dict.
                leg_rating = leg_score.get("overall_rating")
            except Exception:
                # Constraint scanning is best-effort — if it fails, we still
                # return the route geometry so the user can see the map.
                # The leg just won't have constraint annotations.
                logger.exception("Constraint scanning failed for leg %d", leg_idx)

        # Update the worst-case rating tracker.  Because RED < AMBER < GREEN
        # in severity, _worst_rating always keeps the more severe value.
        if leg_rating:
            worst_leg_rating = _worst_rating(worst_leg_rating, leg_rating)

        # --- Phase 1c: Persist the RouteLeg record ---
        # Each leg is stored with its origin/destination coordinates, the
        # encoded polyline geometry, distance, duration, and the computed
        # overall rating for this vehicle.
        db_leg = create_route_leg(
            session=session,
            route_id=db_route.id,
            leg_index=leg_idx,
            origin_lat=origin_wp["lat"],
            origin_lon=origin_wp["lon"],
            origin_postcode=origin_wp.get("postcode"),
            origin_label=origin_wp.get("label"),
            dest_lat=dest_wp["lat"],
            dest_lon=dest_wp["lon"],
            dest_postcode=dest_wp.get("postcode"),
            dest_label=dest_wp.get("label"),
            leg_geom=encoded_shape,
            distance_m=leg_data.get("distance_m"),
            duration_s=leg_data.get("duration_s"),
            overall_rating=leg_rating,
        )

        # Persist any detected constraints (low bridges, narrow roads, weight
        # limits, steep gradients, etc.) as RouteConstraint child rows linked
        # to this leg.  These are displayed as map markers and in the
        # constraint detail panel on the frontend.
        if leg_constraints:
            _persist_constraints(session, db_leg.id, vehicle, leg_constraints)

        # Build the leg response dict that will be returned to the API caller.
        # It includes the decoded polyline (for Leaflet rendering), the raw
        # constraint list (for marker placement), and the score breakdown
        # (for the traffic-light badge and detail panel).
        legs_response.append({
            "id": str(db_leg.id),
            "leg_index": leg_idx,
            "origin_lat": origin_wp["lat"],
            "origin_lon": origin_wp["lon"],
            "origin_postcode": origin_wp.get("postcode"),
            "origin_label": origin_wp.get("label"),
            "dest_lat": dest_wp["lat"],
            "dest_lon": dest_wp["lon"],
            "dest_postcode": dest_wp.get("postcode"),
            "dest_label": dest_wp.get("label"),
            "distance_m": leg_data.get("distance_m"),
            "duration_s": leg_data.get("duration_s"),
            "overall_rating": leg_rating,
            "polyline": polyline,
            "constraints": leg_constraints,
            "score": leg_score,
        })

    # --- Final step: Update the Route's overall rating ---
    # The overall route rating is the worst rating across all legs.  If
    # constraint scanning was disabled, we leave the rating as None.
    overall_rating = worst_leg_rating if scan_constraints else None
    db_route.overall_rating = overall_rating
    session.add(db_route)
    session.commit()
    session.refresh(db_route)

    # Return the complete route response for this vehicle class.
    return {
        "id": str(db_route.id),
        "vehicle_class": vehicle["vehicle_class"],
        "vehicle_name": vehicle["name"],
        "waypoints": waypoints,
        "legs": legs_response,
        "total_distance_m": route_result["summary"]["total_distance_m"],
        "total_duration_s": route_result["summary"]["total_duration_s"],
        "overall_rating": overall_rating,
        "created_at": db_route.created_at,
    }


# -----------------------------------------------------------------------------
# Phase 2: Full constraint analysis pipeline for a single leg
# -----------------------------------------------------------------------------

async def _scan_leg(
    *,
    session: Session,
    encoded_shape: str,
    polyline: list[tuple[float, float]],
    vehicle: dict,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the full constraint pipeline on a single leg.

    Steps:
    1. Valhalla trace_attributes → edge data + OSM way IDs
    2. Overpass enrichment → OSM tags per way
    3. Corridor width analysis → width along approach
    4. LiDAR gradient analysis → gradient along road
    5. Constraint scanner → all constraint hits
    6. Scoring → per-vehicle rating

    Returns:
        (constraints_list, score_dict)
    """
    # --- Step 1: Valhalla trace_attributes ---
    # "trace_attributes" is Valhalla's map-matching endpoint.  Given an
    # encoded polyline, it snaps the geometry to the road network and
    # returns a list of "edges" — road segments the route traverses.  Each
    # edge carries metadata including the OSM way_id.  This is the critical
    # bridge between the *routing* world (polylines, turn-by-turn) and the
    # *OSM tagging* world (maxheight, maxweight, hgv restrictions).
    edges = await trace_route_attributes(encoded_shape)

    # Extract the list of OSM way IDs from the edge data.  Some edges may
    # lack a way_id (e.g. internal Valhalla connector edges), so we filter
    # those out.
    way_ids = [e.get("way_id") for e in edges if e.get("way_id")]

    # Build a lookup table mapping each way_id to an approximate (lat, lon)
    # location along the polyline.  The frontend uses these positions to
    # place constraint markers on the map at the right spot.
    edge_locations = _build_edge_locations(edges, polyline)

    # --- Step 2: Overpass enrichment ---
    # Query the Overpass API (OpenStreetMap's query engine) to fetch physical
    # constraint tags for every way_id along the route.  Tags we care about
    # include:
    #   - maxheight (bridge clearance, e.g. "4.0")
    #   - maxweight (weight restriction, e.g. "7.5")
    #   - hgv (HGV access, e.g. "no", "destination")
    #   - width (carriageway width)
    #   - maxwidth (legal width limit)
    #   - highway (road classification, e.g. "residential", "trunk")
    # These tags are the raw material for constraint detection.
    enriched_tags: dict[int, dict[str, Any]] = {}
    if way_ids:
        try:
            enriched_tags = await enrich_route_edges(way_ids)
        except Exception:
            # If the Overpass API is down or rate-limited, we continue without
            # OSM tags.  Corridor width and gradient analysis can still run
            # independently, so the user gets at least partial results.
            logger.warning("Overpass enrichment failed, continuing without OSM tags")

    # --- Step 3: Corridor width analysis (last 500 m approach) ---
    # Estimates the effective road width along the final 500 metres of the
    # leg.  This "approach" section is typically where the road narrows
    # (residential streets, access roads to industrial estates, etc.) and is
    # the most likely bottleneck for large vehicles.
    #
    # The analysis combines OSM width tags (from enriched_tags) with
    # geospatial corridor measurement.  The result includes the minimum
    # detected width and a list of "narrow segments" that may flag a
    # constraint.
    corridor_result: dict[str, Any] | None = None
    try:
        corridor_result = await analyse_corridor_width(
            polyline_wgs84=polyline,
            approach_distance_m=500.0,
            enriched_tags=enriched_tags,
            way_ids=way_ids,
        )
    except Exception:
        logger.warning("Corridor width analysis failed")

    # --- Step 4: LiDAR gradient analysis (last 500 m approach) ---
    # Uses UK Environment Agency LiDAR elevation data (typically 1 m or 2 m
    # resolution Digital Terrain Models) to calculate the road gradient along
    # the final 500 m.  Steep gradients (> ~12-15%) can be impassable for
    # fully loaded HGVs, especially in wet or icy conditions.
    #
    # The result includes the maximum gradient percentage and a profile of
    # gradient samples along the approach.
    gradient_result: dict[str, Any] | None = None
    try:
        gradient_result = get_gradient_along_polyline(
            polyline_wgs84=polyline,
            approach_distance_m=500.0,
        )
    except Exception:
        logger.warning("Gradient analysis failed")

    # --- Step 5: Constraint scanning ---
    # The constraint scanner takes all the enrichment data gathered above
    # and compares it against the current vehicle's physical parameters
    # (height, width, weight, axle_load, turning_circle, etc.) to detect
    # every constraint hit along the leg.
    #
    # Each detected constraint is a dict describing the type of constraint
    # (e.g. "low_bridge", "narrow_road", "weight_limit", "steep_gradient",
    # "hgv_restriction"), its severity (GREEN/AMBER/RED), the measured value
    # from the data, the threshold from the vehicle spec, and a human-readable
    # description.
    constraints = scan_leg_constraints(
        enriched_tags=enriched_tags,
        edge_locations=edge_locations,
        vehicle=vehicle,
        corridor_result=corridor_result,
        gradient_result=gradient_result,
        session=session,
    )

    # --- Step 6: Scoring ---
    # Aggregates the list of individual constraint hits into a single
    # traffic-light rating for this leg and this vehicle.  The rating is
    # the worst severity across all constraints:
    #   - GREEN: no constraints, vehicle can pass freely
    #   - AMBER: marginal constraints, driver should exercise caution
    #   - RED: blocking constraint, vehicle should not attempt this route
    # The score dict also carries per-category breakdowns so the frontend
    # can show which specific categories drove the rating.
    score = score_route_leg(vehicle, constraints)

    return constraints, score


# -----------------------------------------------------------------------------
# Helper: Map OSM way IDs to (lat, lon) positions along the polyline
# -----------------------------------------------------------------------------

def _build_edge_locations(
    edges: list[dict],
    polyline: list[tuple[float, float]],
) -> dict[int, tuple[float, float]]:
    """Map way_ids to approximate (lat, lon) locations along the polyline.

    Uses the edge index to estimate position along the polyline.

    Why this exists: Valhalla's trace_attributes response gives us OSM way IDs
    but not precise geographic positions for each way.  We need positions so
    the frontend can place constraint markers on the Leaflet map.  Since we
    know the edge list and the polyline are co-ordered (they describe the same
    path), we can interpolate: edge i of N maps to roughly position i/N along
    the decoded polyline.  This is an approximation but is accurate enough
    for map marker placement.
    """
    if not edges or not polyline:
        return {}

    locations: dict[int, tuple[float, float]] = {}
    total_edges = len(edges)

    for i, edge in enumerate(edges):
        way_id = edge.get("way_id")
        if not way_id:
            continue

        # Calculate the fractional position of this edge within the edge list
        # (0.0 at the start, 1.0 at the end).  Then map that fraction to an
        # index into the decoded polyline's coordinate array.  This gives us
        # an approximate lat/lon for where this OSM way appears on the route.
        frac = i / max(total_edges - 1, 1)
        idx = min(int(frac * (len(polyline) - 1)), len(polyline) - 1)
        lat, lon = polyline[idx]
        locations[way_id] = (lat, lon)

    return locations


# -----------------------------------------------------------------------------
# Helper: Persist constraint hits to the database
# -----------------------------------------------------------------------------

def _persist_constraints(
    session: Session,
    leg_id: uuid.UUID,
    vehicle: dict,
    constraints: list[dict[str, Any]],
) -> None:
    """Persist RouteConstraint records for a leg.

    Each detected constraint hit is stored as a separate RouteConstraint row
    linked to the parent RouteLeg.  This allows the frontend to query and
    display all constraint details for a given leg and vehicle, and enables
    historical analysis of which routes and addresses are problematic.

    The import of RouteConstraint is deferred (inside the function body) to
    avoid circular import issues — models may transitively import services
    during startup.
    """
    from app.models import RouteConstraint

    for c in constraints:
        rc = RouteConstraint(
            leg_id=leg_id,
            # The type of constraint, e.g. "low_bridge", "narrow_road",
            # "weight_limit", "steep_gradient", "hgv_restriction".
            constraint_type=c.get("constraint_type", "unknown"),
            # Severity level: GREEN (informational), AMBER (caution), or
            # RED (blocking).
            severity=c.get("severity", "AMBER"),
            # Which vehicle class this constraint applies to — the same road
            # may be GREEN for a van but RED for an 18-tonner.
            vehicle_class=vehicle.get("vehicle_class", ""),
            # The actual measured value from OSM / corridor / LiDAR data
            # (e.g. bridge clearance of 4.0 m).
            measured_value=c.get("measured_value"),
            # The vehicle's requirement threshold (e.g. vehicle height of
            # 4.2 m) — the constraint fires when measured < threshold (or
            # the reverse, depending on constraint type).
            threshold_value=c.get("threshold_value"),
            # Human-readable explanation shown in the UI, e.g. "Bridge
            # clearance 4.0 m is below vehicle height 4.2 m".
            detail=c.get("description", ""),
        )
        session.add(rc)

    session.commit()


# -----------------------------------------------------------------------------
# Helper: Compare two traffic-light ratings and return the more severe one
# -----------------------------------------------------------------------------

def _worst_rating(current: str, new: str) -> str:
    """Return the worst of two ratings.

    The rating hierarchy is RED > AMBER > GREEN (lower number = more severe).
    This function is used to accumulate the worst-case rating across all legs
    in a route: if any single leg is RED, the entire route is RED for that
    vehicle, because the vehicle cannot bypass a single leg's constraint.
    """
    # Lower numeric value = more severe rating.
    order = {"RED": 0, "AMBER": 1, "GREEN": 2}
    if order.get(new, 2) < order.get(current, 2):
        return new
    return current
