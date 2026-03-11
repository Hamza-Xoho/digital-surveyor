# =============================================================================
# Route & RouteLeg CRUD
# =============================================================================

import uuid

from sqlmodel import Session, col, func, select

from app.models import Route, RouteLeg


def create_route(
    *,
    session: Session,
    owner_id: uuid.UUID,
    waypoints_json: str,
    route_geom: str | None = None,
    total_distance_m: float | None = None,
    total_duration_s: float | None = None,
    overall_rating: str | None = None,
    results_json: str | None = None,
) -> Route:
    """Persist a route."""
    route = Route(
        owner_id=owner_id,
        waypoints_json=waypoints_json,
        route_geom=route_geom,
        total_distance_m=total_distance_m,
        total_duration_s=total_duration_s,
        overall_rating=overall_rating,
        results_json=results_json,
    )
    session.add(route)
    session.commit()
    session.refresh(route)
    return route


def create_route_leg(
    *,
    session: Session,
    route_id: uuid.UUID,
    leg_index: int,
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
    origin_postcode: str | None = None,
    origin_label: str | None = None,
    dest_postcode: str | None = None,
    dest_label: str | None = None,
    leg_geom: str | None = None,
    distance_m: float | None = None,
    duration_s: float | None = None,
    overall_rating: str | None = None,
    results_json: str | None = None,
) -> RouteLeg:
    """Persist a single leg of a multi-stop route."""
    leg = RouteLeg(
        route_id=route_id,
        leg_index=leg_index,
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        origin_postcode=origin_postcode,
        origin_label=origin_label,
        dest_lat=dest_lat,
        dest_lon=dest_lon,
        dest_postcode=dest_postcode,
        dest_label=dest_label,
        leg_geom=leg_geom,
        distance_m=distance_m,
        duration_s=duration_s,
        overall_rating=overall_rating,
        results_json=results_json,
    )
    session.add(leg)
    session.commit()
    session.refresh(leg)
    return leg


def get_route(
    *, session: Session, route_id: uuid.UUID
) -> Route | None:
    """Fetch a single route by primary key."""
    return session.get(Route, route_id)


def list_routes(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Route], int]:
    """List routes for a user.  Returns (items, total_count)."""
    count_stmt = (
        select(func.count())
        .select_from(Route)
        .where(Route.owner_id == owner_id)
    )
    total = session.exec(count_stmt).one()
    stmt = (
        select(Route)
        .where(Route.owner_id == owner_id)
        .order_by(col(Route.created_at).desc())
        .offset(skip)
        .limit(limit)
    )
    items = list(session.exec(stmt).all())
    return items, total


def delete_route(
    *, session: Session, route_id: uuid.UUID, owner_id: uuid.UUID
) -> bool:
    """Delete a route.  Child RouteLeg rows are cascade-deleted."""
    route = session.get(Route, route_id)
    if not route or route.owner_id != owner_id:
        return False
    session.delete(route)
    session.commit()
    return True
