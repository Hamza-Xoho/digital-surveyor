# =============================================================================
# BIG PICTURE
# =============================================================================
#
# This module is the heart of the Digital Surveyor's analysis pipeline. Its job
# is to answer the question: "Is this road wide enough for my vehicle?"
#
# HOW IT WORKS (end-to-end):
#
#   1. INPUT: The caller provides a GeoJSON FeatureCollection of line features
#      from the Ordnance Survey MasterMap TopographicLine layer. For roads,
#      these lines represent individual kerb edges — the physical boundary
#      where the pavement (sidewalk) meets the road surface. A typical road
#      has TWO kerb-edge lines, one on each side.
#
#   2. PAIRING: We identify which lines are "opposing kerb edges" of the same
#      road. Two lines are considered a pair if they are roughly parallel
#      (bearing within 15 degrees) and separated by a plausible road width
#      (2-15 metres — covering everything from narrow lanes to dual
#      carriageways in residential UK areas).
#
#   3. MEASURING: For each pair, we take 20 perpendicular width samples along
#      the road. At each sample point on one edge, we find the closest point
#      on the opposing edge and measure the distance. This gives us a profile
#      of how the road width varies along its length.
#
#   4. PINCH POINTS: The narrowest 10% of all measurements are flagged as
#      "pinch points" — locations where the road narrows dangerously (due to
#      parked cars, bollards, road furniture, or natural narrowing). These are
#      the critical bottlenecks for vehicle access.
#
#   5. VEHICLE FIT CHECK: The minimum measured width is compared against the
#      vehicle's total width (body + wing mirrors on both sides) plus a
#      safety clearance margin. The result is a traffic-light rating:
#      GREEN (plenty of room), AMBER (tight but passable), RED (won't fit).
#
#   6. OUTPUT: All measurements are returned along with a GeoJSON
#      FeatureCollection of measurement lines, so the frontend can draw them
#      on the map — giving the user a visual indication of exactly where
#      each width reading was taken.
#
# COORDINATE SYSTEM:
#   All geometry is in British National Grid (BNG, EPSG:27700). BNG uses
#   metres as its unit, so distance calculations (Shapely's .distance(),
#   .length, etc.) return values directly in metres — no geodesic
#   corrections or projections are needed.
#
# KEY DEPENDENCIES:
#   - Shapely: computational geometry library for all spatial operations
#     (distances, interpolation, nearest-point projection).
#   - app.services.results.empty_width_result: factory for a standardised
#     "no data" response when analysis cannot proceed.
#
# =============================================================================

"""Road width analysis — computes actual road widths from OS MasterMap edge lines.

This is the core computation of the Digital Surveyor. Given opposing kerb-edge
line features from OS MasterMap TopographicLine data, it computes perpendicular
distances between them to determine the road width at multiple sample points.

Uses Shapely for all geometry operations. All coordinates are in
British National Grid (EPSG:27700) metres.
"""

import math
import statistics
from typing import Any

# Shapely is the standard Python library for planar geometry operations.
# - LineString: an ordered sequence of (x, y) coordinates forming a polyline.
# - Point: a single (x, y) coordinate.
# - mapping(): converts a Shapely geometry object back into a GeoJSON-compatible dict.
from shapely.geometry import LineString, Point, mapping

# empty_width_result returns a standardised "no data available" dict so that
# callers always get a consistent response shape, even when analysis fails.
from app.services.results import empty_width_result


def _line_bearing(line: LineString) -> float:
    """Compute overall bearing of a linestring in degrees (0-180, undirected).

    WHY THIS EXISTS:
    To determine if two kerb-edge lines are roughly parallel, we need to know
    their compass direction. Road edges on opposite sides of the same road
    point in roughly the same (or exactly opposite) direction. By reducing
    the bearing to the 0-180 range ("undirected"), we collapse both cases
    into a single comparison — two edges heading north and south both get
    a bearing near 0/180.

    HOW IT WORKS:
    We compute the bearing from the line's first coordinate to its last
    coordinate using atan2(dx, dy). The convention here follows compass
    bearings: north = 0 degrees, east = 90 degrees, measured clockwise.
    In BNG coordinates, x increases eastward and y increases northward,
    so atan2(dx, dy) gives the correct compass bearing.
    """
    coords = list(line.coords)
    # A line needs at least two points to have a direction.
    if len(coords) < 2:
        return 0.0

    # dx = easting difference (east-west displacement)
    # dy = northing difference (north-south displacement)
    # In BNG: x = easting, y = northing.
    dx = coords[-1][0] - coords[0][0]
    dy = coords[-1][1] - coords[0][1]

    # atan2(dx, dy) gives compass bearing: 0 = north, 90 = east.
    # The % 360 ensures the result is in the [0, 360) range.
    bearing = math.degrees(math.atan2(dx, dy)) % 360

    # Normalise to 0-180 (undirected).
    # A road edge digitised south-to-north (bearing ~0) and one digitised
    # north-to-south (bearing ~180) are really parallel — collapsing to
    # 0-180 removes this ambiguity so they compare as equal.
    if bearing > 180:
        bearing -= 180
    return bearing


def _bearing_diff(b1: float, b2: float) -> float:
    """Angular difference between two bearings (0-90 range).

    WHY THIS EXISTS:
    When comparing two undirected bearings (each in 0-180 range), we need
    the smallest angle between them. For example, bearings of 5 and 175
    are actually only 10 degrees apart (both nearly north-south), not 170
    degrees apart. This function handles that wraparound correctly.

    The result is always in the [0, 90] range because two undirected lines
    can differ by at most 90 degrees (perpendicular).
    """
    # The modulo 180 handles wraparound in the undirected bearing space.
    diff = abs(b1 - b2) % 180
    # If the raw difference exceeds 90, the lines are actually closer to
    # each other than the naive subtraction suggests (e.g., 5 vs 175 = 170,
    # but the real angular gap is 180 - 170 = 10 degrees).
    if diff > 90:
        diff = 180 - diff
    return diff


def find_opposing_edge_pairs(
    line_features: list[dict[str, Any]],
    bearing_tolerance: float = 15.0,
    min_distance: float = 2.0,
    max_distance: float = 15.0,
) -> list[tuple[LineString, LineString]]:
    """
    Find pairs of lines that represent opposing kerb edges of the same road.

    Logic:
    1. Convert GeoJSON features to Shapely LineStrings.
    2. Compute bearing for each line.
    3. Find pairs with similar bearing (within tolerance), roughly parallel,
       and separated by 2-15m (typical UK road width range).

    Returns list of (left_edge, right_edge) tuples.

    WHY THIS EXISTS:
    OS MasterMap provides individual kerb-edge lines, not "roads" as
    polygons. To measure road width we must first figure out WHICH two
    lines form the left and right edges of the same road segment. This
    function solves that matching problem using geometric heuristics:
      - Parallel lines (bearing difference < 15 degrees) are likely edges
        of the same road.
      - Lines separated by 2-15m are within the plausible width range for
        UK residential roads. Anything <2m is probably a footpath or noise;
        anything >15m is likely two different roads.
      - Lines shorter than 3m are discarded as noise (mapping artefacts,
        short connectors between junctions, etc.).

    Each line is matched to at most one partner (greedy, closest-first),
    preventing a single wide kerb from being paired with multiple edges.

    PARAMETERS:
      bearing_tolerance: max angular difference (degrees) to consider two
          lines as "roughly parallel". 15 degrees is generous enough to
          handle gently curving roads.
      min_distance / max_distance: acceptable separation range (metres)
          between midpoints of candidate edge pairs.
    """
    # Phase 1: Convert raw GeoJSON features into Shapely LineStrings and
    # pre-compute each line's bearing. We filter out non-LineString geometries,
    # degenerate lines (fewer than 2 coordinates), and very short segments
    # (<3m) that are likely mapping noise.
    lines_with_bearing: list[tuple[LineString, float]] = []

    for feature in line_features:
        geom = feature.get("geometry", {})
        # OS MasterMap TopographicLine features should all be LineStrings,
        # but the GeoJSON may contain other geometry types (points, polygons)
        # that we need to skip.
        if geom.get("type") != "LineString":
            continue
        coords = geom.get("coordinates", [])
        # A valid line needs at least two coordinate pairs.
        if len(coords) < 2:
            continue
        line = LineString(coords)
        if line.length < 3.0:  # Skip very short segments
            # Segments under 3 metres are typically junction connectors,
            # digitisation artefacts, or fragments too short to give a
            # meaningful width measurement.
            continue
        bearing = _line_bearing(line)
        lines_with_bearing.append((line, bearing))

    # Phase 2: Greedy nearest-neighbour pairing.
    # For each unmatched line, find its best partner: the closest unmatched
    # line that is roughly parallel and within the acceptable distance range.
    pairs: list[tuple[LineString, LineString]] = []
    # 'used' tracks indices of lines already assigned to a pair, so each
    # line participates in at most one pair.
    used: set[int] = set()

    for i, (line_a, bearing_a) in enumerate(lines_with_bearing):
        if i in used:
            continue
        best_match: int | None = None
        best_dist = float("inf")

        for j, (line_b, bearing_b) in enumerate(lines_with_bearing):
            # j <= i: avoid duplicate comparisons (A,B) and (B,A).
            # j in used: skip lines already paired with someone else.
            if j <= i or j in used:
                continue

            # Check bearings are roughly parallel.
            # If the angular difference exceeds the tolerance, these lines
            # are not oriented in the same direction and are unlikely to be
            # opposite edges of the same road.
            if _bearing_diff(bearing_a, bearing_b) > bearing_tolerance:
                continue

            # Check distance between midpoints.
            # We use the midpoint of each line as a representative location.
            # interpolate(0.5, normalized=True) returns the point exactly
            # halfway along the line (by length).
            mid_a = line_a.interpolate(0.5, normalized=True)
            mid_b = line_b.interpolate(0.5, normalized=True)
            dist = mid_a.distance(mid_b)

            # The distance must fall within the plausible UK road width range
            # (min_distance to max_distance). Among valid candidates, we
            # prefer the closest one (most likely to be the directly opposing
            # edge rather than a parallel road further away).
            if min_distance <= dist <= max_distance and dist < best_dist:
                best_dist = dist
                best_match = j

        if best_match is not None:
            pairs.append((lines_with_bearing[i][0], lines_with_bearing[best_match][0]))
            # Mark both lines as used so they cannot be paired again.
            used.add(i)
            used.add(best_match)

    return pairs


def sample_perpendicular_widths(
    edge_left: LineString,
    edge_right: LineString,
    n_samples: int = 20,
) -> list[dict[str, Any]]:
    """
    Sample perpendicular distances between two opposing road edges.

    For each sample point on edge_left:
    1. Interpolate a point at regular intervals.
    2. Find nearest point on edge_right.
    3. Compute distance = road width at that point.

    Returns list of measurement dicts.

    WHY THIS EXISTS:
    Road width is not constant — it varies along the road's length due to
    road geometry, parked cars creating effective narrowing, and road
    furniture (bollards, planters, bus stops). Taking multiple samples
    (default 20) along the road reveals this variation and, crucially,
    identifies the narrowest points (pinch points) that determine whether
    a vehicle can actually pass.

    HOW THE SAMPLING WORKS:
    We walk along edge_left at evenly-spaced intervals (0%, ~5%, ~10%, ...
    100% of the line's length). At each position, we project that point
    onto edge_right using Shapely's .project() method, which finds the
    nearest location on edge_right. The Euclidean distance between the
    two points is the measured road width at that position.

    This is a "perpendicular" measurement because the nearest-point
    projection naturally produces a line roughly perpendicular to the
    road edges (exactly perpendicular for perfectly parallel edges).

    Each measurement dict contains:
      - fraction: position along edge_left (0.0 = start, 1.0 = end)
      - width_m: the measured width in metres
      - left_point: [easting, northing] of the point on the left edge
      - right_point: [easting, northing] of the point on the right edge
    The left/right points are kept so we can later draw measurement lines
    on the map.
    """
    widths: list[dict[str, Any]] = []

    for i in range(n_samples):
        # Compute the fractional position along edge_left: 0.0 at the start,
        # 1.0 at the end. The max(..., 1) prevents division by zero when
        # n_samples is 1.
        frac = i / max(n_samples - 1, 1)

        # Interpolate a point at position 'frac' along edge_left.
        # normalized=True means frac is a proportion (0-1) of total length,
        # not an absolute distance in metres.
        pt_left = edge_left.interpolate(frac, normalized=True)

        # Find nearest point on right edge.
        # .project(pt_left) returns the distance along edge_right to the
        # point on edge_right closest to pt_left. We then .interpolate()
        # that distance to get the actual Point object.
        nearest_dist_along = edge_right.project(pt_left)
        pt_right = edge_right.interpolate(nearest_dist_along)

        # The Euclidean distance between pt_left and pt_right is the road
        # width at this sample location. Because we're in BNG (metres),
        # this distance is directly in metres — no conversion needed.
        width = pt_left.distance(pt_right)

        widths.append({
            "fraction": round(frac, 3),
            "width_m": round(width, 2),
            # Store both endpoints so we can draw measurement lines on
            # the map later (as GeoJSON LineStrings from left to right).
            "left_point": [pt_left.x, pt_left.y],
            "right_point": [pt_right.x, pt_right.y],
        })

    return widths


def _measurements_to_geojson(measurements: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert width measurements to GeoJSON lines for map display.

    WHY THIS EXISTS:
    The frontend needs to draw the measurement lines on the Leaflet map
    so the user can see exactly WHERE each width reading was taken. This
    function converts our internal measurement dicts into a standard
    GeoJSON FeatureCollection of LineString features. Each feature is a
    short line connecting the left-edge point to the right-edge point,
    annotated with the measured width and fractional position as properties.

    The frontend can then style these lines by width (e.g. red for narrow,
    green for wide) to give an immediate visual indication of problem areas.
    """
    features = []
    for m in measurements:
        # Create a LineString from the left-edge point to the right-edge point.
        # This is the measurement "ruler" line that the user sees on the map.
        line = LineString([m["left_point"], m["right_point"]])
        features.append({
            "type": "Feature",
            # mapping() converts a Shapely geometry to a GeoJSON-compatible dict
            # with "type" and "coordinates" keys.
            "geometry": mapping(line),
            "properties": {
                # width_m: the measured road width at this point, in metres.
                "width_m": m["width_m"],
                # fraction: position along the road (0.0 = start, 1.0 = end),
                # useful for ordering or labelling measurements.
                "fraction": m["fraction"],
            },
        })
    # Return a standard GeoJSON FeatureCollection wrapping all measurement lines.
    return {
        "type": "FeatureCollection",
        "features": features,
    }


def compute_road_widths(line_features_geojson: dict[str, Any]) -> dict[str, Any]:
    """
    Main entry point — compute road widths from OS MasterMap line features.

    Args:
        line_features_geojson: GeoJSON FeatureCollection of TopographicLine features

    Returns:
        {
            "min_width_m": 3.2,
            "max_width_m": 5.1,
            "mean_width_m": 4.1,
            "sample_count": 40,
            "pinch_points": [{"location": [e, n], "width_m": 3.2}],
            "measurements": [...],
            "measurement_lines_geojson": {...},
        }

    WHY THIS EXISTS:
    This is the orchestrator function that ties the whole pipeline together.
    It is called by the assessment pipeline (pipeline.py) after the OS
    MasterMap TopographicLine features have been fetched for the target
    area. It runs the full analysis sequence: pairing -> sampling ->
    statistics -> pinch-point detection -> GeoJSON generation.

    If any step fails to produce data (no features, no pairs found, no
    measurements), it returns a standardised empty result with a
    human-readable reason string so the frontend can display an
    appropriate message rather than crashing.
    """
    # Extract the list of GeoJSON Feature dicts from the FeatureCollection.
    features = line_features_geojson.get("features", [])

    # Guard: if the OS MasterMap query returned no line features for this
    # location, there is nothing to analyse.
    if not features:
        return empty_width_result("No line features available for width computation")

    # Step 1: Identify which pairs of lines represent opposing kerb edges
    # of the same road segment.
    pairs = find_opposing_edge_pairs(features)

    # Guard: if no valid opposing-edge pairs could be found, the area may
    # not contain recognisable road edges (e.g. unpaved tracks, pedestrian
    # areas, or insufficient OS MasterMap coverage).
    if not pairs:
        return empty_width_result("Could not find opposing road edge pairs")

    # Step 2: For every edge pair, take 20 perpendicular width samples.
    # Multiple pairs may exist if the route covers several road segments,
    # so we collect all measurements into one flat list.
    all_measurements: list[dict[str, Any]] = []
    for left, right in pairs:
        samples = sample_perpendicular_widths(left, right)
        all_measurements.extend(samples)

    # Guard: should not happen if pairs were found, but defensive check.
    if not all_measurements:
        return empty_width_result("No width measurements from edge pairs")

    # Step 3: Compute summary statistics across ALL measurements from all pairs.
    width_values = [m["width_m"] for m in all_measurements]
    min_w = min(width_values)       # Narrowest point across the whole route
    max_w = max(width_values)       # Widest point across the whole route
    mean_w = statistics.mean(width_values)  # Average width

    # Step 4: Identify pinch points — the narrowest 10% of all measurements.
    # These are the critical bottlenecks that determine vehicle access.
    #
    # HOW: Sort all widths ascending, find the value at the 10th-percentile
    # index, then select all measurements at or below that threshold.
    # The max(1, ...) ensures we always flag at least one pinch point.
    threshold = sorted(width_values)[max(1, len(width_values) // 10) - 1]
    pinch_points = [
        # Each pinch point records its BNG location (from the left-edge sample
        # point) and the measured width at that location.
        {"location": m["left_point"], "width_m": m["width_m"]}
        for m in all_measurements
        if m["width_m"] <= threshold
    ]

    # Step 5: Assemble the final result dict.
    return {
        "min_width_m": round(min_w, 2),
        "max_width_m": round(max_w, 2),
        "mean_width_m": round(mean_w, 2),
        # sample_count tells the caller (and the user) how many individual
        # width readings underpin these statistics — more samples = more
        # confidence in the result.
        "sample_count": len(all_measurements),
        "pinch_points": pinch_points,
        # Raw measurements array — used by the frontend to render individual
        # data points and tooltips on the map.
        "measurements": all_measurements,
        # GeoJSON FeatureCollection of measurement lines — fed directly to
        # Leaflet's GeoJSON layer on the frontend map to visualise where
        # each width reading was taken.
        "measurement_lines_geojson": _measurements_to_geojson(all_measurements),
    }


def check_vehicle_width_fit(
    road_min_width: float,
    vehicle_width: float,
    mirror_width: float = 0.25,
    clearance_margin: float = 0.5,
) -> dict[str, Any]:
    """
    Check if a vehicle fits on the road.

    Returns:
        {
            "fits": True/False,
            "total_vehicle_width_m": 2.75,
            "required_width_m": 3.25,
            "available_width_m": 3.8,
            "clearance_m": 0.55,
            "rating": "GREEN" / "AMBER" / "RED",
        }

    Thresholds:
        clearance > 0.5m   → GREEN
        clearance 0-0.5m   → AMBER
        clearance < 0       → RED (doesn't fit)

    WHY THIS EXISTS:
    This is the final "go / no-go" decision function. After we know the
    road's minimum width (from compute_road_widths), we compare it against
    the vehicle's TOTAL width — which is the body width PLUS wing mirrors
    on both sides — plus a safety clearance margin.

    The traffic-light rating system gives users an instant, intuitive
    answer:
      GREEN  = comfortable clearance (>0.5m spare). The vehicle can pass
               easily even with some measurement uncertainty.
      AMBER  = tight fit (0-0.5m clearance). The vehicle physically fits
               but the driver will need to be very careful — no room for
               error, parked cars, or pedestrians.
      RED    = the vehicle does not physically fit. Attempting to drive
               through risks damage to the vehicle and/or street furniture.

    PARAMETERS:
      road_min_width:   the minimum measured road width (metres), typically
                        min_width_m from compute_road_widths().
      vehicle_width:    the vehicle body width (metres), excluding mirrors.
      mirror_width:     width of ONE wing mirror (default 0.25m = 25cm).
                        Applied to BOTH sides, adding 0.5m total.
      clearance_margin: minimum acceptable buffer (default 0.5m) between
                        the vehicle's outermost point (mirror tip) and the
                        kerb edge on each side combined. Below this margin
                        the rating downgrades from GREEN to AMBER.
    """
    # Total vehicle width = body + left mirror + right mirror.
    # For example: 2.25m body + 2 * 0.25m mirrors = 2.75m total.
    total_vehicle = vehicle_width + (2 * mirror_width)

    # Clearance = how much space is left between the vehicle's mirrors
    # and the kerb edges. Positive means the vehicle fits; negative
    # means it is physically wider than the road.
    clearance = road_min_width - total_vehicle

    # Traffic-light rating based on clearance thresholds.
    if clearance >= clearance_margin:
        # GREEN: clearance exceeds the safety margin — comfortable passage.
        rating = "GREEN"
    elif clearance >= 0:
        # AMBER: the vehicle fits but clearance is below the safety margin.
        # The driver will need to be careful; any obstruction (parked car,
        # wheelie bin, pedestrian) could block the route.
        rating = "AMBER"
    else:
        # RED: negative clearance — the vehicle is wider than the road.
        # Do not attempt passage.
        rating = "RED"

    return {
        # Boolean flag: True if the vehicle physically fits (clearance >= 0),
        # regardless of whether it's GREEN or AMBER.
        "fits": clearance >= 0,
        # Total vehicle width including mirrors, for display to the user.
        "total_vehicle_width_m": round(total_vehicle, 2),
        # The road width the vehicle IDEALLY needs: body + mirrors + safety margin.
        "required_width_m": round(total_vehicle + clearance_margin, 2),
        # The actual narrowest point of the road, for comparison.
        "available_width_m": round(road_min_width, 2),
        # Signed clearance value. Positive = spare room; negative = too narrow.
        "clearance_m": round(clearance, 2),
        # Human-readable traffic-light rating for the frontend UI.
        "rating": rating,
    }
