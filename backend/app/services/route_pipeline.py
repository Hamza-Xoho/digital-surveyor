"""Route planning pipeline — orchestrates geocoding, routing, and persistence.

Phase 1: Geocode → prepend office → Valhalla route → persist.
Phase 2: trace_attributes → Overpass enrichment → corridor width → gradient →
         constraint scanning → scoring → persist constraints.
"""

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
    # 1. Geocode
    pickup = await geocode_postcode(pickup_postcode)
    destination = await geocode_postcode(destination_postcode)

    # 2. Build waypoints: office → pickup → destination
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

    # 3. Get vehicle profiles
    vehicles = get_vehicles(vehicle_classes)
    if not vehicles:
        vehicles = get_vehicles()  # Fall back to all vehicles

    # 4. Route for each vehicle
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


async def _plan_single_vehicle_route(
    *,
    session: Session,
    owner_id: uuid.UUID,
    waypoints: list[dict],
    vehicle: dict,
    scan_constraints: bool = True,
) -> dict:
    """Plan and persist a route for a single vehicle type."""
    # Call Valhalla
    route_result = await compute_truck_route(waypoints, vehicle)

    if "error" in route_result:
        return {
            "vehicle_class": vehicle["vehicle_class"],
            "vehicle_name": vehicle["name"],
            "error": route_result["error"],
            "waypoints": waypoints,
        }

    # Persist route
    db_route = create_route(
        session=session,
        owner_id=owner_id,
        waypoints_json=json.dumps(waypoints),
        total_distance_m=route_result["summary"]["total_distance_m"],
        total_duration_s=route_result["summary"]["total_duration_s"],
    )

    # Process legs
    legs_response = []
    worst_leg_rating = "GREEN"

    for leg_data in route_result.get("legs", []):
        leg_idx = leg_data["leg_index"]

        # Determine origin/dest for this leg
        origin_wp = waypoints[leg_idx]
        dest_wp = waypoints[leg_idx + 1] if leg_idx + 1 < len(waypoints) else waypoints[-1]

        # Store encoded polyline
        encoded_shape = leg_data.get("shape", "")

        # Decode polyline for response and constraint scanning
        polyline: list[tuple[float, float]] = []
        if encoded_shape:
            try:
                polyline = decode_polyline(encoded_shape)
            except Exception:
                logger.warning("Failed to decode polyline for leg %d", leg_idx)

        # Phase 2: Constraint scanning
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
                leg_rating = leg_score.get("overall_rating")
            except Exception:
                logger.exception("Constraint scanning failed for leg %d", leg_idx)

        # Track worst rating across legs
        if leg_rating:
            worst_leg_rating = _worst_rating(worst_leg_rating, leg_rating)

        # Persist leg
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

        # Persist constraints to DB
        if leg_constraints:
            _persist_constraints(session, db_leg.id, vehicle, leg_constraints)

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

    # Update route overall rating
    overall_rating = worst_leg_rating if scan_constraints else None
    db_route.overall_rating = overall_rating
    session.add(db_route)
    session.commit()
    session.refresh(db_route)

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
    # 1. Get edge attributes from Valhalla
    edges = await trace_route_attributes(encoded_shape)
    way_ids = [e.get("way_id") for e in edges if e.get("way_id")]

    # Build edge location map (way_id → approx lat/lon from polyline midpoint)
    edge_locations = _build_edge_locations(edges, polyline)

    # 2. Overpass enrichment
    enriched_tags: dict[int, dict[str, Any]] = {}
    if way_ids:
        try:
            enriched_tags = await enrich_route_edges(way_ids)
        except Exception:
            logger.warning("Overpass enrichment failed, continuing without OSM tags")

    # 3. Corridor width analysis (last 500m approach)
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

    # 4. Gradient analysis (last 500m approach)
    gradient_result: dict[str, Any] | None = None
    try:
        gradient_result = get_gradient_along_polyline(
            polyline_wgs84=polyline,
            approach_distance_m=500.0,
        )
    except Exception:
        logger.warning("Gradient analysis failed")

    # 5. Scan for constraints
    constraints = scan_leg_constraints(
        enriched_tags=enriched_tags,
        edge_locations=edge_locations,
        vehicle=vehicle,
        corridor_result=corridor_result,
        gradient_result=gradient_result,
        session=session,
    )

    # 6. Score
    score = score_route_leg(vehicle, constraints)

    return constraints, score


def _build_edge_locations(
    edges: list[dict],
    polyline: list[tuple[float, float]],
) -> dict[int, tuple[float, float]]:
    """Map way_ids to approximate (lat, lon) locations along the polyline.

    Uses the edge index to estimate position along the polyline.
    """
    if not edges or not polyline:
        return {}

    locations: dict[int, tuple[float, float]] = {}
    total_edges = len(edges)

    for i, edge in enumerate(edges):
        way_id = edge.get("way_id")
        if not way_id:
            continue

        # Estimate position along polyline based on edge index
        frac = i / max(total_edges - 1, 1)
        idx = min(int(frac * (len(polyline) - 1)), len(polyline) - 1)
        lat, lon = polyline[idx]
        locations[way_id] = (lat, lon)

    return locations


def _persist_constraints(
    session: Session,
    leg_id: uuid.UUID,
    vehicle: dict,
    constraints: list[dict[str, Any]],
) -> None:
    """Persist RouteConstraint records for a leg."""
    from app.models import RouteConstraint

    for c in constraints:
        rc = RouteConstraint(
            leg_id=leg_id,
            constraint_type=c.get("constraint_type", "unknown"),
            severity=c.get("severity", "AMBER"),
            vehicle_class=vehicle.get("vehicle_class", ""),
            measured_value=c.get("measured_value"),
            threshold_value=c.get("threshold_value"),
            detail=c.get("description", ""),
        )
        session.add(rc)

    session.commit()


def _worst_rating(current: str, new: str) -> str:
    """Return the worst of two ratings."""
    order = {"RED": 0, "AMBER": 1, "GREEN": 2}
    if order.get(new, 2) < order.get(current, 2):
        return new
    return current
