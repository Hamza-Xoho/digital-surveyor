# =============================================================================
# BIG PICTURE — Dead-End Turning Space Assessment (Pipeline Stage 5)
# =============================================================================
#
# When a large removal vehicle (e.g. a 7.5-tonne box truck or an 18-tonne
# articulated lorry) travels down a dead-end road or cul-de-sac, it must be
# able to turn around to leave. This module answers the question:
#   "Is the road surface at this dead-end wide enough for the vehicle to
#    make a U-turn?"
#
# HOW IT WORKS:
#   1. We are given a junction point (the dead-end location) and a set of
#      OS MasterMap road area polygons — these are real-world shapes of the
#      road surface (not just centre lines), sourced from Ordnance Survey.
#   2. We find all road/track polygons within a 30m search radius of the
#      junction point, because the usable turning area may span multiple
#      adjacent road surface polygons.
#   3. We merge those polygons into a single shape using Shapely's
#      unary_union, giving us one combined turning area.
#   4. We compute the "maximum inscribed circle" — the largest circle that
#      fits entirely inside that merged polygon. This tells us how much
#      room the vehicle has to swing around.
#   5. We compare that inscribed circle's radius against the vehicle's
#      required turning radius (e.g. ~8m for a box truck, ~12m for an
#      artic). If the available space >= the required radius, the vehicle
#      can turn; otherwise it cannot.
#   6. We return a GeoJSON Feature of the turning circle so the frontend
#      can display it on the map, along with a GREEN/RED traffic-light
#      rating.
#
# COORDINATE SYSTEM:
#   All geometry is in British National Grid (EPSG:27700), which uses
#   metres as its unit. This means distance and area calculations are
#   direct — no spherical corrections or haversine formulas needed.
#
# APPROXIMATION NOTE:
#   Computing the exact maximum inscribed circle of an arbitrary polygon
#   is computationally expensive (it involves Voronoi diagrams of the
#   polygon edges). Instead, we use a grid-sampling approximation: lay a
#   20x20 grid of candidate points across the polygon's bounding box,
#   keep only those inside the polygon, and find the one furthest from
#   any edge. This is fast and accurate enough for road-width assessment.
# =============================================================================

import logging
from typing import Any

# Shapely is the core computational geometry library used throughout.
# - shape()   : converts GeoJSON geometry dicts into Shapely geometry objects
# - Point     : represents a single (x, y) coordinate
# - Polygon   : represents an area bounded by a ring of coordinates
# - mapping() : converts a Shapely geometry back into a GeoJSON-compatible dict
from shapely.geometry import shape, Point, Polygon, mapping

# unary_union merges a collection of geometries into their geometric union.
# Overlapping or touching polygons become a single polygon; disjoint ones
# become a MultiPolygon. We use it to combine adjacent road surface polygons
# into one unified turning area.
from shapely.ops import unary_union

logger = logging.getLogger(__name__)


def compute_max_inscribed_circle_radius(polygon: Polygon) -> tuple[float, Point]:
    """
    Approximate the maximum inscribed circle radius of a polygon.
    Uses iterative point sampling to find the point furthest from any edge.
    """
    # Get the axis-aligned bounding box of the polygon: (minx, miny, maxx, maxy).
    # This defines the rectangular region we will sample candidate centre points from.
    bounds = polygon.bounds

    # Initialise with zero radius and the polygon's centroid as a fallback centre.
    # The centroid is a reasonable starting guess but may not be the optimal point,
    # especially for irregular or L-shaped road areas.
    best_radius = 0.0
    best_centre = polygon.centroid

    # We lay a 20x20 grid of evenly-spaced sample points across the bounding box.
    # 400 candidate points is a good balance between accuracy and speed for typical
    # road polygons. More samples would give marginal improvement at higher cost.
    n_samples = 20
    for i in range(n_samples):
        for j in range(n_samples):
            # Calculate the (x, y) position of this sample point.
            # The "+ 0.5" offsets each point to the centre of its grid cell,
            # avoiding edge effects from points landing exactly on the bounding box edges.
            x = bounds[0] + (bounds[2] - bounds[0]) * (i + 0.5) / n_samples
            y = bounds[1] + (bounds[3] - bounds[1]) * (j + 0.5) / n_samples
            pt = Point(x, y)

            # Only consider points that are actually inside the polygon.
            # Many grid points will fall outside if the polygon is irregular
            # (e.g. an L-shaped junction or a curved cul-de-sac).
            if polygon.contains(pt):
                # The distance from this interior point to the polygon's boundary
                # is the radius of the largest circle centred here that still fits
                # entirely within the polygon. We want the point that maximises
                # this distance — that's the centre of the maximum inscribed circle.
                dist = polygon.boundary.distance(pt)
                if dist > best_radius:
                    best_radius = dist
                    best_centre = pt

    # Round to 2 decimal places (i.e. centimetre precision in BNG metres).
    return round(best_radius, 2), best_centre


def assess_turning_space(
    road_area_features: list[dict],
    junction_point: tuple[float, float],
    vehicle_turning_radius: float,
    search_radius: float = 30.0,
) -> dict[str, Any]:
    """
    At dead-ends, check if there is enough space to turn the vehicle.

    1. Find road area polygons near the junction point.
    2. Merge them into a single turning area polygon.
    3. Compute max inscribed circle.
    4. Compare against vehicle turning radius.
    """
    # Convert the (easting, northing) junction coordinate into a Shapely Point
    # so we can use geometric operations (e.g. distance calculations) on it.
    junction_pt = Point(junction_point)

    # --- Step 1: Collect nearby road surface polygons ---
    # We iterate through all OS MasterMap features and keep only those that:
    #   (a) are classified as "Road" or "Track" (via the DescriptiveGroup property), and
    #   (b) are within the search radius (default 30m) of the junction point.
    # The 30m radius accounts for the fact that the usable turning area often
    # extends beyond the immediate junction — e.g. across a widened hammer-head
    # or into the mouth of a cul-de-sac.
    nearby_road_polys = []
    for f in road_area_features:
        # Check the OS MasterMap DescriptiveGroup property to filter for road surfaces.
        # We accept both "Road Or Track" and standalone "Road" / "Track" values,
        # since the property content varies across OS datasets.
        group = f.get("properties", {}).get("DescriptiveGroup", "")
        if "Road" not in group and "Track" not in group:
            continue
        try:
            # Convert the GeoJSON geometry dict into a Shapely geometry object
            # so we can perform spatial operations on it.
            geom = shape(f["geometry"])

            # Keep this polygon only if it is within the search radius of the
            # junction. distance() returns the minimum distance between the two
            # geometries, in metres (since we are in BNG / EPSG:27700).
            if geom.distance(junction_pt) <= search_radius:
                nearby_road_polys.append(geom)
        except Exception:
            # Silently skip any features with invalid or unparseable geometry.
            # This is defensive — real-world OS data occasionally contains
            # corrupt or degenerate geometries.
            continue

    # If we found no road polygons nearby, we cannot perform the assessment.
    # We return can_turn=True (optimistic assumption) with an AMBER rating to
    # flag that the result is uncertain rather than a definitive failure.
    if not nearby_road_polys:
        return {
            "assessed": False,
            "is_dead_end": False,
            "available_radius_m": 0,
            "required_radius_m": vehicle_turning_radius,
            "can_turn": True,  # Assume OK if we can't assess
            "rating": "AMBER",
            "detail": "No road polygons found near junction — cannot assess turning",
            "turning_circle_geojson": None,
        }

    # --- Step 2: Merge nearby road polygons into one turning area ---
    # unary_union combines all the collected polygons into a single geometry.
    # If they overlap or touch, the result is one Polygon; if some are disjoint,
    # the result is a MultiPolygon.
    merged = unary_union(nearby_road_polys)

    # If the merge produced a MultiPolygon (disjoint road surfaces), we pick
    # the largest polygon by area. The rationale is that the primary turning
    # area is almost always the biggest contiguous road surface near the junction.
    if merged.geom_type == "MultiPolygon":
        # Use the largest polygon
        merged = max(merged.geoms, key=lambda g: g.area)

    # --- Step 3: Compute the maximum inscribed circle ---
    # This tells us the largest circle that fits entirely within the merged
    # road surface polygon. Its radius represents the maximum turning space
    # available to the vehicle.
    radius, centre = compute_max_inscribed_circle_radius(merged)

    # --- Step 4: Compare available space against required turning radius ---
    # If the inscribed circle radius >= the vehicle's turning radius, the
    # vehicle can physically complete a U-turn within the road surface.
    can_turn = radius >= vehicle_turning_radius

    # Traffic-light rating: GREEN means the vehicle can turn, RED means it cannot.
    # (AMBER is only used above when assessment was not possible.)
    rating = "GREEN" if can_turn else "RED"

    # --- Step 5: Build GeoJSON for the turning circle visualisation ---
    # We buffer the centre point by the vehicle's required turning radius to
    # create a circle polygon. This is what gets drawn on the map so the user
    # can visually see the turning circle overlaid on the road surface.
    # Note: we use the *required* radius (not the available one) so the user
    # can see exactly how much space the vehicle needs.
    turning_circle = centre.buffer(vehicle_turning_radius)

    # Return the full assessment result. The frontend uses this to:
    #   - Display the turning circle on the Leaflet map (turning_circle_geojson)
    #   - Show the traffic-light rating (GREEN/RED)
    #   - Present the detail string explaining available vs required space
    return {
        "assessed": True,
        "is_dead_end": True,
        "available_radius_m": radius,
        "required_radius_m": vehicle_turning_radius,
        "can_turn": can_turn,
        "rating": rating,
        "detail": (
            f"Available: {radius}m radius, Required: {vehicle_turning_radius}m — "
            f"{'sufficient' if can_turn else 'INSUFFICIENT'}"
        ),
        # The GeoJSON Feature wraps the turning circle polygon with metadata
        # properties so the map layer can style it appropriately (e.g. green
        # fill if can_turn, red fill if not).
        "turning_circle_geojson": {
            "type": "Feature",
            "geometry": mapping(turning_circle),
            "properties": {
                "radius_m": vehicle_turning_radius,
                "available_radius_m": radius,
                "can_turn": can_turn,
            },
        },
    }
