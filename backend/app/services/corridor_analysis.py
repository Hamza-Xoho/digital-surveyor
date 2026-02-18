"""Corridor width analysis — measures road widths along a route polyline.

Instead of measuring width in a radius around a point, this analyses the
actual road corridor along the last N metres of the approach to pickup
and destination. Uses Shapely to buffer the polyline, then fetches OS
MasterMap line features within the corridor bounding box. Applies
parking deductions from OSM tags.
"""

import logging
from typing import Any

from shapely.geometry import LineString
from shapely.ops import substring

from app.core.config import settings
from app.schemas.geodata import BoundingBox
from app.services.geo import TO_BNG
from app.services.os_features import fetch_line_features
from app.services.width_analysis import (
    compute_road_widths,
    find_opposing_edge_pairs,
    sample_perpendicular_widths,
)

logger = logging.getLogger(__name__)

# Parking lane deductions (metres)
PARKING_DEDUCTION_SINGLE = 2.0
PARKING_DEDUCTION_BOTH = 4.0


def _wgs84_to_bng_coords(
    polyline_wgs84: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Convert WGS84 (lat, lon) polyline to BNG (easting, northing)."""
    return [
        TO_BNG.transform(lon, lat)
        for lat, lon in polyline_wgs84
    ]


def _extract_approach_segment(
    bng_coords: list[tuple[float, float]],
    approach_distance_m: float,
) -> LineString | None:
    """Extract the last N metres of a BNG polyline as a LineString."""
    if len(bng_coords) < 2:
        return None

    line = LineString(bng_coords)
    total_length = line.length

    if total_length <= 0:
        return None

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

    Checks if parking is present on one or both sides. Returns the
    deduction in metres to subtract from the measured road width.
    """
    if not enriched_tags:
        return 0.0

    relevant_tags = enriched_tags
    if way_ids:
        relevant_tags = {wid: enriched_tags[wid] for wid in way_ids if wid in enriched_tags}

    has_left_parking = False
    has_right_parking = False

    for tags in relevant_tags.values():
        left_val = tags.get("parking:lane:left") or tags.get("parking:lane:left:parking")
        right_val = tags.get("parking:lane:right") or tags.get("parking:lane:right:parking")
        both_val = tags.get("parking:lane:both") or tags.get("parking:lane:both:parking")

        parking_values = {"parallel", "diagonal", "perpendicular", "yes"}

        if both_val in parking_values:
            has_left_parking = True
            has_right_parking = True
        if left_val in parking_values:
            has_left_parking = True
        if right_val in parking_values:
            has_right_parking = True

    if has_left_parking and has_right_parking:
        return PARKING_DEDUCTION_BOTH
    elif has_left_parking or has_right_parking:
        return PARKING_DEDUCTION_SINGLE
    return 0.0


async def analyse_corridor_width(
    polyline_wgs84: list[tuple[float, float]],
    approach_distance_m: float = 500.0,
    buffer_m: float = 50.0,
    enriched_tags: dict[int, dict[str, Any]] | None = None,
    way_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Analyse road width along a route corridor.

    Steps:
    1. Convert WGS84 polyline → BNG
    2. Extract last `approach_distance_m` of the polyline
    3. Buffer the approach segment by `buffer_m` to create a corridor
    4. Compute corridor bbox → fetch OS MasterMap line features
    5. Run width analysis on corridor features
    6. Apply parking deductions from OSM tags

    Args:
        polyline_wgs84: List of (lat, lon) tuples from decoded Valhalla polyline.
        approach_distance_m: How many metres from the end to analyse.
        buffer_m: Buffer distance around polyline for corridor.
        enriched_tags: Optional OSM tags from overpass_enrichment (for parking deductions).
        way_ids: Optional list of way IDs along the approach segment.

    Returns:
        {
            "min_width_m": 3.2,
            "effective_min_width_m": 1.2,  # After parking deduction
            "max_width_m": 5.1,
            "mean_width_m": 4.1,
            "parking_deduction_m": 2.0,
            "sample_count": 40,
            "pinch_points": [...],
            "approach_length_m": 350.0,
            "corridor_bbox": {...},
        }
    """
    if len(polyline_wgs84) < 2:
        return _empty_corridor_result("Need at least 2 polyline points")

    # 1. Convert WGS84 → BNG
    bng_coords = _wgs84_to_bng_coords(polyline_wgs84)
    if len(bng_coords) < 2:
        return _empty_corridor_result("pyproj not installed or coordinate conversion failed")

    # 2. Extract approach segment
    approach = _extract_approach_segment(bng_coords, approach_distance_m)
    if approach is None:
        return _empty_corridor_result("Could not extract approach segment")

    # 3. Buffer to create corridor
    corridor = approach.buffer(buffer_m)
    bounds = corridor.bounds  # (minx, miny, maxx, maxy)

    # 4. Fetch OS MasterMap line features within corridor bbox
    centre_e = (bounds[0] + bounds[2]) / 2
    centre_n = (bounds[1] + bounds[3]) / 2
    # Compute radius that covers the whole corridor bbox
    radius = int(max(bounds[2] - bounds[0], bounds[3] - bounds[1]) / 2) + 10

    api_key = settings.OS_API_KEY
    if not api_key:
        return _empty_corridor_result("OS_API_KEY not configured")

    try:
        line_features = await fetch_line_features(
            easting=centre_e,
            northing=centre_n,
            radius=radius,
        )
    except Exception as exc:
        logger.warning("Failed to fetch corridor line features: %s", exc)
        return _empty_corridor_result(f"OS Features API error: {exc}")

    # 5. Run width analysis on corridor features
    width_result = compute_road_widths(line_features)

    # 6. Apply parking deductions
    parking_deduction = 0.0
    if enriched_tags:
        parking_deduction = _compute_parking_deduction(enriched_tags, way_ids)

    effective_min = max(0.0, width_result.get("min_width_m", 0.0) - parking_deduction)

    return {
        "min_width_m": width_result.get("min_width_m", 0.0),
        "effective_min_width_m": round(effective_min, 2),
        "max_width_m": width_result.get("max_width_m", 0.0),
        "mean_width_m": width_result.get("mean_width_m", 0.0),
        "parking_deduction_m": parking_deduction,
        "sample_count": width_result.get("sample_count", 0),
        "pinch_points": width_result.get("pinch_points", []),
        "measurements": width_result.get("measurements", []),
        "approach_length_m": round(approach.length, 1),
        "corridor_bbox": {
            "min_easting": bounds[0],
            "min_northing": bounds[1],
            "max_easting": bounds[2],
            "max_northing": bounds[3],
        },
        "error": width_result.get("error"),
    }


def _empty_corridor_result(reason: str) -> dict[str, Any]:
    """Return empty corridor analysis result with reason."""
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
