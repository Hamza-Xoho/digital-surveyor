"""Route planning endpoints — plan multi-waypoint truck routes."""

import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.api.deps import CurrentUser, SessionDep
from app.core.rate_limit import check_assessment_rate_limit
from app.crud import delete_route, get_route, list_routes
from app.errors import ExternalAPIError, InvalidPostcodeError, PostcodeNotFoundError
from app.schemas.route import (
    RouteLegResponse,
    RouteListResponse,
    RoutePlanRequest,
    RoutePlanResponse,
)
from app.services.route_pipeline import plan_route
from app.services.valhalla import decode_polyline

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/routes", tags=["routes"])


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
        results = await plan_route(
            session=session,
            owner_id=current_user.id,
            pickup_postcode=body.pickup_postcode,
            destination_postcode=body.destination_postcode,
            vehicle_classes=body.vehicle_classes,
        )
    except (InvalidPostcodeError, PostcodeNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ExternalAPIError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except Exception:
        logger.exception(
            "Route planning error: %s → %s",
            body.pickup_postcode,
            body.destination_postcode,
        )
        raise HTTPException(status_code=500, detail="Route planning pipeline error")

    return results


@router.get("/")
def list_user_routes(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,
    limit: int = 100,
) -> Any:
    """List saved routes for the current user."""
    items, total = list_routes(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
    )
    return {
        "data": [
            {
                "id": str(r.id),
                "waypoints": json.loads(r.waypoints_json) if r.waypoints_json else [],
                "total_distance_m": r.total_distance_m,
                "total_duration_s": r.total_duration_s,
                "overall_rating": r.overall_rating,
                "notes": r.notes,
                "created_at": r.created_at,
            }
            for r in items
        ],
        "count": total,
    }


@router.get("/{route_id}")
def get_route_detail(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
) -> Any:
    """Get a specific route with legs and constraints."""
    route = get_route(session=session, route_id=route_id)
    if not route or route.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Route not found")

    legs = []
    for leg in sorted(route.legs, key=lambda l: l.leg_index):
        polyline = []
        if leg.leg_geom:
            try:
                polyline = decode_polyline(leg.leg_geom)
            except Exception:
                logger.warning("Failed to decode polyline for leg %s", leg.id)

        constraints = []
        for rc in leg.constraints:
            constraints.append({
                "id": str(rc.id),
                "constraint_type": rc.constraint_type,
                "severity": rc.severity,
                "vehicle_class": rc.vehicle_class,
                "distance_along_m": rc.distance_along_m,
                "measured_value": rc.measured_value,
                "threshold_value": rc.threshold_value,
                "detail": rc.detail,
            })

        legs.append({
            "id": str(leg.id),
            "leg_index": leg.leg_index,
            "origin_lat": leg.origin_lat,
            "origin_lon": leg.origin_lon,
            "origin_postcode": leg.origin_postcode,
            "origin_label": leg.origin_label,
            "dest_lat": leg.dest_lat,
            "dest_lon": leg.dest_lon,
            "dest_postcode": leg.dest_postcode,
            "dest_label": leg.dest_label,
            "distance_m": leg.distance_m,
            "duration_s": leg.duration_s,
            "overall_rating": leg.overall_rating,
            "polyline": polyline,
            "constraints": constraints,
        })

    return {
        "id": str(route.id),
        "waypoints": json.loads(route.waypoints_json) if route.waypoints_json else [],
        "legs": legs,
        "total_distance_m": route.total_distance_m,
        "total_duration_s": route.total_duration_s,
        "overall_rating": route.overall_rating,
        "notes": route.notes,
        "created_at": route.created_at,
        "results": json.loads(route.results_json) if route.results_json else None,
    }


@router.get("/{route_id}/report.pdf")
async def get_route_report_pdf(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
    vehicle_class: str | None = Query(default=None),
) -> Response:
    """Generate a PDF report for a route assessment.

    Optionally filter by vehicle_class. If not specified, uses the first
    vehicle class available.
    """
    from app.services.mapillary import fetch_images_for_route
    from app.services.pdf_report import generate_route_report_pdf, generate_route_map_image
    from app.services.property_access import assess_property_access
    from app.services.vehicles import get_vehicles

    route = get_route(session=session, route_id=route_id)
    if not route or route.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Route not found")

    waypoints = json.loads(route.waypoints_json) if route.waypoints_json else []
    legs_data = []
    all_constraints = []

    for leg in sorted(route.legs, key=lambda l: l.leg_index):
        polyline = []
        if leg.leg_geom:
            try:
                polyline = decode_polyline(leg.leg_geom)
            except Exception:
                logger.warning("Failed to decode polyline for report leg %s", leg.leg_index)

        leg_constraints = []
        for rc in leg.constraints:
            if vehicle_class and rc.vehicle_class != vehicle_class:
                continue
            c = {
                "constraint_type": rc.constraint_type,
                "severity": rc.severity,
                "detail": rc.detail,
                "measured_value": rc.measured_value,
                "threshold_value": rc.threshold_value,
                "leg_index": leg.leg_index,
            }
            leg_constraints.append(c)
            all_constraints.append(c)

        legs_data.append({
            "leg_index": leg.leg_index,
            "origin_label": leg.origin_label,
            "dest_label": leg.dest_label,
            "distance_m": leg.distance_m,
            "duration_s": leg.duration_s,
            "overall_rating": leg.overall_rating,
            "polyline": polyline,
            "constraints": leg_constraints,
        })

    # Get vehicle profile
    vehicles = get_vehicles([vehicle_class] if vehicle_class else None)
    vehicle = vehicles[0] if vehicles else {"name": "Unknown", "vehicle_class": "unknown"}

    # Build score summary
    red = sum(1 for c in all_constraints if c.get("severity") == "RED")
    amber = sum(1 for c in all_constraints if c.get("severity") == "AMBER")
    overall = "RED" if red else ("AMBER" if amber else "GREEN")

    score = {
        "overall_rating": overall,
        "constraint_count": len(all_constraints),
        "red_count": red,
        "amber_count": amber,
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

    # Fetch street imagery
    street_images = {}
    try:
        street_images = await fetch_images_for_route(waypoints, limit_per_point=2)
    except Exception:
        logger.warning("Failed to fetch Mapillary images for report")

    # Property access for destination
    property_access = None
    if len(waypoints) >= 3:
        dest_wp = waypoints[-1]
        try:
            property_access = assess_property_access(
                session=session,
                lat=dest_wp["lat"],
                lon=dest_wp["lon"],
                postcode=dest_wp.get("postcode"),
            )
        except Exception:
            logger.warning("Property access assessment failed for report")

    # Generate map
    map_image = generate_route_map_image(waypoints, legs_data)

    # Generate PDF
    route_dict = {
        "id": str(route.id),
        "total_distance_m": route.total_distance_m,
        "total_duration_s": route.total_duration_s,
        "overall_rating": route.overall_rating,
    }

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
            map_image_base64=map_image,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=route-report-{route_id}.pdf"},
    )


@router.delete("/{route_id}")
def delete_user_route(
    session: SessionDep,
    current_user: CurrentUser,
    route_id: uuid.UUID,
) -> Any:
    """Delete a route."""
    deleted = delete_route(
        session=session, route_id=route_id, owner_id=current_user.id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Route not found")
    return {"message": "Route deleted"}
