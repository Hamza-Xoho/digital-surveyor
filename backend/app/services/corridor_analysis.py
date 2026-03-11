"""Corridor width analysis — measures road widths along a route polyline.

BIG PICTURE:
In the quick assessment pipeline, Stage 4 measures road width at a single
point (the destination).  But for route planning, we need to know the width
along the ENTIRE approach — a road might be 6m wide near the junction but
narrow to 3m fifty metres before the property.

This module solves that by analysing a "corridor" — a band around the last
N metres of the route polyline.  The steps are:

  1. Convert the WGS84 (lat/lon) route polyline into BNG (British National
     Grid in metres) so we can do accurate distance calculations.
  2. Extract the last `approach_distance_m` metres of the route (typically
     500m — the final approach to the property).
  3. Buffer this line segment by `buffer_m` (typically 50m) to create a
     rectangular-ish corridor polygon.
  4. Compute the bounding box of the corridor and fetch OS MasterMap line
     features (road edges, kerbs, walls) within it.
  5. Run width analysis on those features to find the narrowest point.
  6. Apply parking deductions — if OSM tags show parking on one or both
     sides, subtract 2m or 4m from the usable width.

The result includes min/max/mean widths, an "effective minimum" (after
parking deductions), and the locations of pinch points (narrowest spots)
for display on the map.

Instead of measuring width in a radius around a point, this analyses the
actual road corridor along the last N metres of the approach to pickup
and destination. Uses Shapely to buffer the polyline, then fetches OS
MasterMap line features within the corridor bounding box. Applies
parking deductions from OSM tags.
"""

import logging
from typing import Any

# Shapely is a Python library for geometric operations (buffers, intersections,
# distances).  LineString represents a route polyline; substring extracts a
# portion of it by distance along the line.
from shapely.geometry import LineString
from shapely.ops import substring

from app.core.config import settings

# BoundingBox is a Pydantic schema used elsewhere for bbox parameters
from app.schemas.geodata import BoundingBox

# TO_BNG is a pyproj Transformer that converts WGS84 (lat/lon) → BNG
# (easting/northing in metres).  BNG is the UK's national coordinate system
# and is essential for accurate distance calculations on UK geography.
from app.services.geo import TO_BNG

# fetch_line_features: calls the OS MasterMap WFS API to get road edge
# geometries (kerbs, walls, fences) within a radius of a point.
from app.services.os_features import fetch_line_features

# Width analysis functions that process OS MasterMap line features:
# - compute_road_widths: main entry point, returns min/max/mean widths
# - find_opposing_edge_pairs: matches left+right road edges
# - sample_perpendicular_widths: measures widths at regular intervals
from app.services.width_analysis import (
    compute_road_widths,
    find_opposing_edge_pairs,
    sample_perpendicular_widths,
)

logger = logging.getLogger(__name__)

# How many metres to deduct from usable road width when parking is present.
# These are UK standard values:
#   - Single side parking: ~2m (one row of parked cars)
#   - Both sides parking: ~4m (parked cars on each side)
PARKING_DEDUCTION_SINGLE = 2.0
PARKING_DEDUCTION_BOTH = 4.0


def _wgs84_to_bng_coords(
    polyline_wgs84: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Convert a WGS84 (lat, lon) polyline to BNG (easting, northing).

    BIG PICTURE: Route polylines from Valhalla (the routing engine) arrive in
    WGS84 (lat/lon degrees).  OS MasterMap data and all distance calculations
    use BNG (metres).  This function bridges the two coordinate systems.

    Note the coordinate order swap: WGS84 is (lat, lon) but pyproj's
    transform expects (lon, lat) → returns (easting, northing).
    """
    return [
        TO_BNG.transform(lon, lat)  # pyproj expects (x=lon, y=lat) → (easting, northing)
        for lat, lon in polyline_wgs84
    ]


def _extract_approach_segment(
    bng_coords: list[tuple[float, float]],
    approach_distance_m: float,
) -> LineString | None:
    """Extract the last N metres of a BNG polyline as a Shapely LineString.

    BIG PICTURE: We only care about the final approach to the property, not
    the entire route.  If the route is 5km but the last 500m is a narrow
    lane, we only need to analyse that 500m.  Shapely's `substring()`
    function handles the distance-based slicing.
    """
    if len(bng_coords) < 2:
        return None

    line = LineString(bng_coords)
    total_length = line.length  # Length in metres (because BNG is in metres)

    if total_length <= 0:
        return None

    # Start slicing from (total_length - approach_distance) to the end.
    # If the route is shorter than approach_distance, we analyse the whole route.
    start_dist = max(0, total_length - approach_distance_m)
    approach = substring(line, start_dist, total_length)

    if approach.length <= 0:
        return None

    return approach


def _compute_parking_deduction(
    enriched_tags: dict[int, dict[str, Any]],
    way_ids: list[int] | None = None,
) -> float:
    """Compute parking deduction from OSM parking:lane tags.

    BIG PICTURE: Parked cars reduce the usable road width significantly.
    A 6m-wide road with parking on both sides has only ~2m of drivable
    space — not enough for most commercial vehicles.

    OSM uses "parking:lane:left", "parking:lane:right", and
    "parking:lane:both" tags to indicate parking presence and style
    (parallel, diagonal, perpendicular).  We check these tags and
    subtract the appropriate amount from the measured road width.

    Returns:
        Deduction in metres: 0.0 (no parking), 2.0 (one side), or 4.0 (both sides).
    """
    if not enriched_tags:
        return 0.0

    # If specific way IDs are provided, only check those ways
    # (these are the ways along the approach segment)
    relevant_tags = enriched_tags
    if way_ids:
        relevant_tags = {wid: enriched_tags[wid] for wid in way_ids if wid in enriched_tags}

    has_left_parking = False
    has_right_parking = False

    for tags in relevant_tags.values():
        # OSM has several tag variants for parking lanes — check all of them.
        # "parking:lane:left" is the newer schema, "parking:lane:left:parking"
        # is an older variant still found in some areas.
        left_val = tags.get("parking:lane:left") or tags.get("parking:lane:left:parking")
        right_val = tags.get("parking:lane:right") or tags.get("parking:lane:right:parking")
        both_val = tags.get("parking:lane:both") or tags.get("parking:lane:both:parking")

        # These values indicate that parking is actually present and occupied.
        # "no_parking" and "no_stopping" would indicate restrictions, not presence.
        parking_values = {"parallel", "diagonal", "perpendicular", "yes"}

        if both_val in parking_values:
            has_left_parking = True
            has_right_parking = True
        if left_val in parking_values:
            has_left_parking = True
        if right_val in parking_values:
            has_right_parking = True

    if has_left_parking and has_right_parking:
        return PARKING_DEDUCTION_BOTH   # 4.0m — parking on both sides
    elif has_left_parking or has_right_parking:
        return PARKING_DEDUCTION_SINGLE  # 2.0m — parking on one side only
    return 0.0


async def analyse_corridor_width(
    polyline_wgs84: list[tuple[float, float]],
    approach_distance_m: float = 500.0,
    buffer_m: float = 50.0,
    enriched_tags: dict[int, dict[str, Any]] | None = None,
    way_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Analyse road width along a route corridor.

    BIG PICTURE: This is the main entry point for corridor-based width
    analysis in the route planning pipeline.  It orchestrates the full
    workflow: coordinate conversion → approach extraction → corridor
    buffering → OS feature fetching → width measurement → parking deduction.

    Steps:
    1. Convert WGS84 polyline → BNG (British National Grid)
    2. Extract last `approach_distance_m` of the polyline
    3. Buffer the approach segment by `buffer_m` to create a corridor
    4. Compute corridor bbox → fetch OS MasterMap line features
    5. Run width analysis on corridor features
    6. Apply parking deductions from OSM tags

    Args:
        polyline_wgs84:      List of (lat, lon) tuples from decoded Valhalla polyline.
        approach_distance_m: How many metres from the end to analyse (default 500m).
        buffer_m:            Buffer distance around polyline for corridor (default 50m).
        enriched_tags:       Optional OSM tags from overpass_enrichment (for parking deductions).
        way_ids:             Optional list of way IDs along the approach segment.

    Returns:
        Dict with width measurements, parking deductions, pinch points, and corridor bbox.
    """
    if len(polyline_wgs84) < 2:
        return _empty_corridor_result("Need at least 2 polyline points")

    # ── Step 1: Convert WGS84 → BNG ───────────────────────────────────
    bng_coords = _wgs84_to_bng_coords(polyline_wgs84)
    if len(bng_coords) < 2:
        return _empty_corridor_result("pyproj not installed or coordinate conversion failed")

    # ── Step 2: Extract the final approach segment ─────────────────────
    approach = _extract_approach_segment(bng_coords, approach_distance_m)
    if approach is None:
        return _empty_corridor_result("Could not extract approach segment")

    # ── Step 3: Buffer the approach line to create a corridor polygon ──
    # buffer() creates a polygon that extends `buffer_m` on each side of
    # the line.  This corridor is where we'll search for road edge features.
    corridor = approach.buffer(buffer_m)
    bounds = corridor.bounds  # (minx, miny, maxx, maxy) in BNG metres

    # ── Step 4: Fetch OS MasterMap line features within the corridor ───
    # Calculate the centre point and radius of the bounding box to use
    # with the OS Features API (which takes centre + radius, not a bbox).
    centre_e = (bounds[0] + bounds[2]) / 2   # Centre easting
    centre_n = (bounds[1] + bounds[3]) / 2   # Centre northing
    # Radius = half the larger dimension + 10m safety margin
    radius = int(max(bounds[2] - bounds[0], bounds[3] - bounds[1]) / 2) + 10

    api_key = settings.OS_API_KEY
    if not api_key:
        return _empty_corridor_result("OS_API_KEY not configured")

    try:
        # fetch_line_features calls the OS MasterMap WFS API to get road
        # edge geometries (kerbs, walls, fences) near the corridor
        line_features = await fetch_line_features(
            easting=centre_e,
            northing=centre_n,
            radius=radius,
        )
    except Exception as exc:
        logger.warning("Failed to fetch corridor line features: %s", exc)
        return _empty_corridor_result(f"OS Features API error: {exc}")

    # ── Step 5: Run width analysis on the fetched features ─────────────
    # compute_road_widths() processes the line features to find opposing
    # road edges and measure the distance between them at regular intervals.
    width_result = compute_road_widths(line_features)

    # ── Step 6: Apply parking deductions from OSM tags ─────────────────
    # Reduces the effective width based on whether parking is present.
    parking_deduction = 0.0
    if enriched_tags:
        parking_deduction = _compute_parking_deduction(enriched_tags, way_ids)

    # effective_min = measured minimum width MINUS parking deduction
    # (clamped to 0 so we don't get negative widths)
    effective_min = max(0.0, width_result.get("min_width_m", 0.0) - parking_deduction)

    return {
        "min_width_m": width_result.get("min_width_m", 0.0),            # Raw narrowest measurement
        "effective_min_width_m": round(effective_min, 2),                # After parking deduction
        "max_width_m": width_result.get("max_width_m", 0.0),            # Widest measurement
        "mean_width_m": width_result.get("mean_width_m", 0.0),          # Average width
        "parking_deduction_m": parking_deduction,                        # How much was deducted
        "sample_count": width_result.get("sample_count", 0),            # Number of width samples taken
        "pinch_points": width_result.get("pinch_points", []),            # Narrowest spots with locations
        "measurements": width_result.get("measurements", []),            # All individual measurements
        "approach_length_m": round(approach.length, 1),                  # How much route was analysed
        "corridor_bbox": {                                               # BNG bounding box of corridor
            "min_easting": bounds[0],
            "min_northing": bounds[1],
            "max_easting": bounds[2],
            "max_northing": bounds[3],
        },
        "error": width_result.get("error"),
    }


def _empty_corridor_result(reason: str) -> dict[str, Any]:
    """Return an empty corridor analysis result with an error reason.

    Used as an early return when the analysis can't proceed (e.g. too few
    polyline points, missing API key, OS API error).  All numeric fields
    are zeroed out so downstream code doesn't need special null handling.
    """
    return {
        "min_width_m": 0.0,
        "effective_min_width_m": 0.0,
        "max_width_m": 0.0,
        "mean_width_m": 0.0,
        "parking_deduction_m": 0.0,
        "sample_count": 0,
        "pinch_points": [],
        "measurements": [],
        "approach_length_m": 0.0,
        "corridor_bbox": None,
        "error": reason,
    }
