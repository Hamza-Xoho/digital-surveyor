"""LiDAR elevation & gradient service — reads Environment Agency DTM GeoTIFFs.

Downloads 1m resolution Digital Terrain Model tiles from the Environment Agency.
Reads elevation at coordinates using rasterio windowed reads.
Computes gradient profiles along approach roads.

BIG PICTURE
===========

What is LiDAR?
    LiDAR (Light Detection And Ranging) is a remote-sensing technology that fires
    rapid laser pulses from an aircraft towards the ground. By measuring the time
    each pulse takes to bounce back, the system builds a dense cloud of 3-D height
    measurements — typically millions of points per square kilometre.

What is a DTM?
    A Digital Terrain Model (DTM) is a cleaned-up grid of ground-level elevations
    derived from the raw LiDAR point cloud. Trees, buildings, and other objects
    above the ground surface are stripped away, leaving the "bare earth" height at
    every grid cell. This is different from a DSM (Digital Surface Model) which
    *includes* those objects. For road-gradient analysis we want the DTM because we
    care about the road surface, not the trees above it.

Why Environment Agency data?
    The Environment Agency of England publishes free, open-data LiDAR surveys
    covering most of England at 1 m resolution (one elevation reading per square
    metre). The data is available as GeoTIFF files — a standard raster image
    format that stores geospatial metadata (coordinate system, pixel size, origin)
    alongside the elevation values. Each GeoTIFF tile covers a 5 km x 5 km area
    referenced by its Ordnance Survey National Grid tile code (e.g. "TQ30").

How this module fits in the pipeline (Stage 3):
    The wider assessment pipeline answers "can a heavy vehicle safely approach this
    property?" Stage 1 checks road widths, Stage 2 checks turning circles, and
    *Stage 3* (this module) checks whether the approach road is too steep. A road
    might be wide enough for an 18-tonne removal lorry but have a 12% hill that
    the lorry's brakes or engine cannot handle safely. We sample elevation along
    the last ~500 m of the approach route, compute the gradient (slope) at each
    point, and flag segments that exceed safe thresholds for the vehicle type.
"""

import logging
import math
import os
import statistics
from typing import Any

# NumPy is used here only for the moving-average smoothing calculation,
# where its array slicing and np.mean() are cleaner than manual loops.
import numpy as np

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# rasterio is a Python library for reading and writing geospatial raster data
# (grid-based data like satellite images, elevation models, etc.). It wraps
# the GDAL/OGR C library. We guard the import because rasterio requires
# native C libraries (libgdal) that may not be installed in all environments
# (e.g. lightweight CI containers). When it is missing, functions in this
# module return graceful error results instead of crashing.
# ---------------------------------------------------------------------------
try:
    import rasterio
    from rasterio.windows import Window  # Window = a rectangular sub-region of a raster

    HAS_RASTERIO = True
except ImportError:
    HAS_RASTERIO = False

from app.core.config import settings
# TO_BNG is a pyproj Transformer that converts WGS84 (lat/lon GPS coordinates)
# to British National Grid (BNG) easting/northing in metres. BNG is the
# coordinate system used by Ordnance Survey and the Environment Agency tiles.
from app.services.geo import TO_BNG
from app.services.results import empty_gradient_result


def _bng_to_tile_ref(easting: float, northing: float) -> str:
    """
    Convert BNG coordinates to 5km OS National Grid tile reference.

    E.g. easting=530000, northing=104000 -> "TQ30"

    How the British National Grid (BNG) tile reference system works:
    ---------------------------------------------------------------
    The BNG divides Great Britain into a hierarchy of squares:

    1. 500 km squares: The top level uses a single letter (S, T, N, O, H, J).
       These are rarely seen directly because they are subdivided further.

    2. 100 km squares: Each 500 km square is divided into a 5x5 grid of 100 km
       squares, each identified by a SECOND letter (A-Z, skipping I). For
       example, "TQ" means column T, row Q — this covers most of London.
       The lookup table ``grid_letters_row`` below maps (easting_index,
       northing_index) to the two-letter code.

    3. 10 km digits: Within each 100 km square, a pair of digits identifies
       a 10 km square. The first digit is the easting (0-9 = 0 km to 90 km
       from the left edge), and the second digit is the northing (0-9 = 0 km
       to 90 km from the bottom edge). So "TQ30" means "30 km east, 0 km
       north within the TQ square".

    The Environment Agency names its 5 km LiDAR tiles using these references
    (e.g. "TQ30_DTM_1m.tif"), so we need this conversion to find the right
    file on disk for any given coordinate.
    """
    # Lookup table: each row represents a 100 km northing band (index 0 = the
    # southernmost band starting at northing 0). Each column represents a
    # 100 km easting band (index 0 = the westernmost band starting at easting 0).
    # The cell value is the two-letter OS grid reference for that 100 km square.
    grid_letters_row = [
        ["SV", "SW", "SX", "SY", "SZ", "TV", "TW"],  # northing 0-99999
        ["SQ", "SR", "SS", "ST", "SU", "TQ", "TR"],  # northing 100000-199999
        ["SL", "SM", "SN", "SO", "SP", "TL", "TM"],  # northing 200000-299999
        ["SF", "SG", "SH", "SJ", "SK", "TF", "TG"],  # northing 300000-399999
        ["SA", "SB", "SC", "SD", "SE", "TA", "TB"],  # northing 400000-499999
        ["NV", "NW", "NX", "NY", "NZ", "OV", "OW"],  # northing 500000-599999
        ["NQ", "NR", "NS", "NT", "NU", "OQ", "OR"],  # northing 600000-699999
        ["NL", "NM", "NN", "NO", "NP", "OL", "OM"],  # northing 700000-799999
        ["NF", "NG", "NH", "NJ", "NK", "OF", "OG"],  # northing 800000-899999
        ["NA", "NB", "NC", "ND", "NE", "OA", "OB"],  # northing 900000-999999
        ["HV", "HW", "HX", "HY", "HZ", "JV", "JW"],  # northing 1000000-1099999
        ["HQ", "HR", "HS", "HT", "HU", "JQ", "JR"],  # northing 1100000-1199999
        ["HL", "HM", "HN", "HO", "HP", "JL", "JM"],  # northing 1200000-1299999
    ]

    # Integer-divide easting/northing by 100 000 to find which 100 km square
    # the coordinate falls in.
    e100 = int(easting / 100000)
    n100 = int(northing / 100000)

    # Bounds check: easting 0..699999 (7 columns), northing 0..1299999 (13 rows)
    if 0 <= e100 < 7 and 0 <= n100 < 13:
        letters = grid_letters_row[n100][e100]
    else:
        # Coordinate is outside the grid covering Great Britain
        return "UNKNOWN"

    # Within the 100 km square, extract the 10 km digit.
    # E.g. easting 534000: 534000 % 100000 = 34000, / 10000 = 3 -> digit "3"
    e_digit = int((easting % 100000) / 10000)
    n_digit = int((northing % 100000) / 10000)

    # Combine to get the tile reference, e.g. "TQ30"
    return f"{letters}{e_digit}{n_digit}"


def find_lidar_tile(easting: float, northing: float, tiles_dir: str | None = None) -> str | None:
    """Find the correct DTM tile file for given BNG coordinates.

    The Environment Agency distributes tiles under several naming conventions
    depending on the dataset vintage and download source. We try the most common
    patterns in order: 1 m DTM (preferred, bare earth), then 1 m DSM (includes
    surface objects — less ideal but usable as a fallback).
    """
    if tiles_dir is None:
        tiles_dir = settings.LIDAR_TILES_PATH

    if not os.path.isdir(tiles_dir):
        return None

    # Convert the numeric BNG coordinates to the OS tile reference string
    tile_ref = _bng_to_tile_ref(easting, northing)

    # Try common naming patterns used by the Environment Agency download portal.
    # DTM = Digital Terrain Model (bare earth — what we want).
    # DSM = Digital Surface Model (includes trees/buildings — fallback only).
    patterns = [
        f"{tile_ref}_DTM_1m.tif",           # Standard 1 m DTM
        f"{tile_ref}_DTM_1M.tif",           # Alternate capitalisation
        f"{tile_ref.lower()}_dtm_1m.tif",   # Lowercase variant
        f"{tile_ref}_DSM_1m.tif",           # Surface model fallback
    ]

    for pattern in patterns:
        path = os.path.join(tiles_dir, pattern)
        if os.path.exists(path):
            return path

    # No matching tile on disk for this location
    return None


def get_elevation(easting: float, northing: float, tile_path: str) -> float:
    """
    Read single elevation value from GeoTIFF at given BNG coordinates.

    Returns elevation in metres above sea level (Ordnance Datum Newlyn).

    How it works under the hood:
        A GeoTIFF is essentially a big 2-D grid (like a spreadsheet) where each
        cell holds an elevation value. The file header stores the geographic
        position of the top-left corner and the cell size (1 m for our tiles),
        so rasterio can convert any (easting, northing) to a (row, col) index
        and read just that single cell without loading the entire file into
        memory (this is called a "windowed read").
    """
    if not HAS_RASTERIO:
        raise RuntimeError("rasterio not installed — cannot read LiDAR tiles")

    with rasterio.open(tile_path) as src:
        # src.index() converts geographic coordinates -> pixel row/col using the
        # GeoTIFF's affine transform (origin + pixel size metadata in the header).
        row, col = src.index(easting, northing)

        # A Window(col_off, row_off, width, height) defines a tiny rectangle —
        # here just 1 pixel wide and 1 pixel tall.
        window = Window(col, row, 1, 1)

        # src.read(1, ...) reads band 1 (elevation). GeoTIFFs can have multiple
        # bands (like RGB images), but DTMs have a single band of float values.
        data = src.read(1, window=window)
        value = float(data[0, 0])

        # NoData check: LiDAR tiles use a sentinel value (often -9999 or very
        # large negatives) for cells with no valid measurement — e.g. over water,
        # or areas the laser survey did not cover. We convert these to NaN so
        # downstream code can skip them gracefully.
        if src.nodata is not None and value == src.nodata:
            return float("nan")

        return value


def get_gradient_profile(
    path_coords: list[tuple[float, float]],
    tile_path: str,
    sample_interval_m: float = 1.0,
) -> dict[str, Any]:
    """
    Sample elevation at regular intervals along a path.
    Compute gradient between consecutive samples.

    Args:
        path_coords: List of (easting, northing) along the approach road
        tile_path: Path to the LiDAR GeoTIFF tile
        sample_interval_m: Distance between elevation samples

    Returns:
        {
            "samples": [
                {"distance_m": 0, "elevation_m": 45.2, "gradient_pct": 0},
                {"distance_m": 1, "elevation_m": 45.25, "gradient_pct": 5.0},
                ...
            ],
            "max_gradient_pct": 7.2,
            "mean_gradient_pct": 3.1,
            "steep_segments": [
                {"start_m": 45, "end_m": 52, "gradient_pct": 7.2}
            ],
        }
    """
    if not HAS_RASTERIO:
        return empty_gradient_result("rasterio not installed")

    if len(path_coords) < 2:
        return empty_gradient_result("Need at least 2 coordinates")

    # Walk along the coordinate list, accumulating distance and sampling
    # elevation at each vertex.
    samples: list[dict[str, Any]] = []
    cumulative_distance = 0.0

    for i, (e, n) in enumerate(path_coords):
        if i > 0:
            # Euclidean distance between consecutive BNG points. Because BNG
            # coordinates are in metres, this gives distance in metres directly
            # (no Haversine formula needed — that's only for lat/lon on a sphere).
            prev_e, prev_n = path_coords[i - 1]
            segment_dist = math.sqrt((e - prev_e) ** 2 + (n - prev_n) ** 2)
            cumulative_distance += segment_dist

        try:
            elev = get_elevation(e, n, tile_path)
        except Exception as exc:
            # Individual sample failures are non-fatal — we just skip that point.
            # Common causes: coordinate slightly outside the tile bounds, or
            # the tile file is corrupted at that location.
            logger.debug("Elevation read failed at (%s, %s): %s", e, n, exc)
            continue

        # Skip NoData pixels (water, survey gaps — see get_elevation() above)
        if math.isnan(elev):
            continue

        # ----------------------------------------------------------------
        # Gradient calculation:
        #
        #   gradient_pct = |rise / run| * 100
        #
        # "Rise" is the elevation difference (metres) between this sample and
        # the previous one. "Run" is the horizontal distance between them.
        # Multiplying by 100 converts the ratio to a percentage — a gradient of
        # 0.05 (5 cm rise per 1 m run) becomes 5%.
        #
        # We use abs() because for vehicle-access purposes we care about the
        # steepness of the slope regardless of whether the vehicle is going
        # uphill or downhill. A 10% downhill gradient is just as dangerous for
        # a loaded lorry's brakes as a 10% uphill gradient is for its engine.
        # ----------------------------------------------------------------
        gradient_pct = 0.0
        if samples:
            prev = samples[-1]
            dist_diff = cumulative_distance - prev["distance_m"]
            if dist_diff > 0:
                elev_diff = elev - prev["elevation_m"]
                gradient_pct = abs(elev_diff / dist_diff) * 100

        samples.append({
            "distance_m": round(cumulative_distance, 1),
            "elevation_m": round(elev, 2),
            "gradient_pct": round(gradient_pct, 1),
            "easting": e,
            "northing": n,
        })

    if not samples:
        return empty_gradient_result("No valid elevation samples")

    # Collect non-zero gradients for summary statistics. The first sample
    # always has gradient 0 (no previous point to compare to), so we exclude it.
    gradients = [s["gradient_pct"] for s in samples if s["gradient_pct"] > 0]

    if not gradients:
        return {
            "samples": samples,
            "max_gradient_pct": 0.0,
            "mean_gradient_pct": 0.0,
            "steep_segments": [],
        }

    # ------------------------------------------------------------------
    # Steep segment detection
    #
    # A "steep segment" is a contiguous run of samples where the gradient
    # exceeds 5%. The 5% threshold is significant because:
    #
    # - The UK Highway Code and highway design standards (DMRB CD 109)
    #   recommend maximum gradients of 5-8% for roads used by heavy goods
    #   vehicles.
    # - Above ~5%, drivers of large vehicles need to use lower gears and
    #   engine braking. Loaded removal lorries can struggle above 8%.
    # - Insurance and logistics companies often flag approaches above 5%
    #   as requiring a site survey before committing to delivery.
    #
    # The output records the start/end distance and the worst (maximum)
    # gradient within each steep segment, so the downstream report can
    # tell the user exactly *where* on the road the problem is.
    # ------------------------------------------------------------------
    steep_segments: list[dict[str, Any]] = []
    in_steep = False        # State flag: are we currently inside a steep run?
    steep_start = 0.0       # Distance (m) where the current steep run began

    for s in samples:
        if s["gradient_pct"] > 5.0:
            if not in_steep:
                # Entering a new steep segment
                steep_start = s["distance_m"]
                in_steep = True
        elif in_steep:
            # We just exited a steep segment — record it.
            # Find the peak gradient within this segment's distance range.
            steep_segments.append({
                "start_m": steep_start,
                "end_m": s["distance_m"],
                "gradient_pct": round(max(
                    ss["gradient_pct"]
                    for ss in samples
                    if steep_start <= ss["distance_m"] <= s["distance_m"]
                ), 1),
            })
            in_steep = False

    return {
        "samples": samples,
        "max_gradient_pct": round(max(gradients), 1),
        "mean_gradient_pct": round(statistics.mean(gradients), 1),
        "steep_segments": steep_segments,
    }


# ---------------------------------------------------------------------------
# Vehicle-specific gradient thresholds (percentage)
#
# Heavier vehicles have STRICTER (lower) thresholds because:
#
# 1. Braking distance: A fully loaded 18-tonne lorry on a steep downhill
#    needs far more stopping distance than a 3.5t van. Brake fade (overheating)
#    is a serious risk on long descents.
#
# 2. Engine power-to-weight ratio: An 18t lorry climbing a 10% hill may
#    stall or need to reverse — dangerous on a narrow residential road.
#
# 3. Tyre grip: Heavy axle loads on a steep, wet road can cause wheelspin
#    (uphill) or skidding (downhill).
#
# Vehicle classes explained:
#   - "pantechnicon_18t": A pantechnicon is a large enclosed removal lorry,
#     typically 18 tonnes gross vehicle weight (GVW). Think of the big trucks
#     used for full house removals. These are the heaviest vehicles we assess.
#   - "truck_7_5t":  A 7.5-tonne medium goods vehicle — the kind used for
#     partial loads, office removals, or bulky deliveries. More manoeuvrable
#     than an 18-tonner but still heavy.
#   - "default": Smaller vehicles (vans, cars with trailers, etc.) that can
#     handle steeper gradients.
#
# The two threshold levels:
#   - "amber": Gradient is challenging — the driver should be warned, and a
#     site-specific risk assessment may be needed.
#   - "red":   Gradient is dangerous / impractical for this vehicle class.
#     The approach should be flagged as unsuitable without specialist measures.
# ---------------------------------------------------------------------------
GRADIENT_THRESHOLDS: dict[str, dict[str, float]] = {
    "pantechnicon_18t": {"amber": 5.0, "red": 8.0},   # Strictest: large removal lorry
    "truck_7_5t": {"amber": 6.0, "red": 10.0},        # Medium: 7.5t truck
    "default": {"amber": 8.0, "red": 12.0},            # Least strict: vans, small vehicles
}


def classify_gradient(gradient_pct: float, vehicle_class: str = "") -> str:
    """
    Classify gradient severity for a vehicle type.

    Uses per-vehicle thresholds — heavier vehicles have stricter limits.
    Returns GREEN, AMBER, or RED (traffic-light rating for reports).

    GREEN = gradient is fine for this vehicle
    AMBER = gradient is concerning, warn the driver / planner
    RED   = gradient is dangerous or impractical for this vehicle
    """
    # Look up thresholds for the specified vehicle class; fall back to the
    # default (least strict) thresholds for unrecognised vehicle types.
    thresholds = GRADIENT_THRESHOLDS.get(vehicle_class, GRADIENT_THRESHOLDS["default"])
    if gradient_pct <= thresholds["amber"]:
        return "GREEN"
    elif gradient_pct <= thresholds["red"]:
        return "AMBER"
    else:
        return "RED"


def get_gradient_along_polyline(
    polyline_wgs84: list[tuple[float, float]],
    tiles_dir: str | None = None,
    approach_distance_m: float = 500.0,
    sample_interval_m: float = 10.0,
) -> dict[str, Any]:
    """Sample gradient along actual road polyline (last N metres of approach).

    Unlike get_gradient_profile() which takes BNG path coords, this function:
    1. Takes WGS84 (lat, lon) polyline from Valhalla
    2. Extracts the last `approach_distance_m` of the polyline
    3. Converts WGS84 -> BNG
    4. Densifies to regular vertex spacing
    5. Samples DTM elevation at each vertex
    6. Computes per-segment gradient along actual road bearing
    7. Applies 3-point moving average smoothing

    Args:
        polyline_wgs84: List of (lat, lon) tuples from decoded Valhalla polyline.
        tiles_dir: Path to LiDAR tile directory. Defaults to settings.LIDAR_TILES_PATH.
        approach_distance_m: How many metres from the end to analyse.
        sample_interval_m: Distance between elevation samples.

    Returns:
        Same format as get_gradient_profile() plus 'smoothed_gradients'.
    """
    if not HAS_RASTERIO:
        return empty_gradient_result("rasterio not installed")

    if len(polyline_wgs84) < 2:
        return empty_gradient_result("Need at least 2 polyline points")

    # Shapely is a geometry library. LineString represents a polyline, and
    # substring() can extract a portion of it by distance along the line.
    try:
        from shapely.geometry import LineString
        from shapely.ops import substring
    except ImportError:
        return empty_gradient_result("shapely not installed")

    # -----------------------------------------------------------------------
    # Step 1: Convert WGS84 (lat, lon) -> BNG (easting, northing).
    #
    # The Valhalla routing engine returns coordinates in WGS84 (the GPS
    # coordinate system, with latitude and longitude in degrees). The LiDAR
    # tiles use British National Grid (BNG), which is a flat Cartesian system
    # in metres. We must convert before we can look up tile files or compute
    # distances. The TO_BNG transformer (from app.services.geo) handles this
    # projection using pyproj.
    # -----------------------------------------------------------------------
    bng_coords = []
    for lat, lon in polyline_wgs84:
        easting, northing = TO_BNG.transform(lon, lat)
        bng_coords.append((easting, northing))

    if len(bng_coords) < 2:
        return empty_gradient_result("Insufficient BNG coords after transform")

    # -----------------------------------------------------------------------
    # Step 2: Extract the last N metres of the polyline (the "approach").
    #
    # We only care about the final stretch of road leading to the property —
    # if the route is 10 km long, the first 9.5 km is irrelevant. The default
    # approach_distance_m of 500 m covers the immediate neighbourhood, which
    # is where steep hills cause real problems for delivery vehicles.
    # -----------------------------------------------------------------------
    line = LineString(bng_coords)
    total_length = line.length  # Length in metres (because BNG is in metres)

    if total_length <= 0:
        return empty_gradient_result("Zero-length polyline")

    # substring(line, start_distance, end_distance) extracts the portion of
    # the LineString between those distances measured along the line.
    start_dist = max(0, total_length - approach_distance_m)
    approach_line = substring(line, start_dist, total_length)

    approach_length = approach_line.length
    if approach_length <= 0:
        return empty_gradient_result("Zero-length approach segment")

    # -----------------------------------------------------------------------
    # Step 3: Densify — create evenly-spaced sample points along the approach.
    #
    # The original polyline vertices from Valhalla are irregularly spaced (they
    # mark where the road curves, not where we want elevation samples). We
    # interpolate new points at regular intervals (default 10 m) so that our
    # gradient calculations are consistent and comparable.
    # -----------------------------------------------------------------------
    num_samples = max(2, int(approach_length / sample_interval_m) + 1)
    sample_coords = []
    for i in range(num_samples):
        # fraction 0.0 = start of approach, 1.0 = end (at the property)
        fraction = i / (num_samples - 1)
        point = approach_line.interpolate(fraction, normalized=True)
        sample_coords.append((point.x, point.y))

    # -----------------------------------------------------------------------
    # Step 4: Find the LiDAR tile covering the middle of our approach segment.
    #
    # We use the midpoint coordinate to look up the tile. This works because
    # a typical 500 m approach fits within a single 5 km tile. If the approach
    # crosses a tile boundary, we would need to handle multiple tiles — that
    # is a known limitation (a TODO for a future phase).
    # -----------------------------------------------------------------------
    mid_e, mid_n = sample_coords[len(sample_coords) // 2]
    tile_path = find_lidar_tile(mid_e, mid_n, tiles_dir)

    if not tile_path:
        return empty_gradient_result(
            f"No LiDAR tile found for BNG ({mid_e:.0f}, {mid_n:.0f})"
        )

    # Step 5: Sample elevations and compute raw gradients using the core
    # profile function.
    result = get_gradient_profile(sample_coords, tile_path, sample_interval_m)

    # -----------------------------------------------------------------------
    # Step 6: Apply 3-point moving average smoothing.
    #
    # Why smooth? Individual 1 m LiDAR elevation readings can contain small
    # noise — a parked car on the road surface, a pothole, a kerb, or even
    # measurement error from the laser pulse. These create spiky gradients
    # (e.g. 0%, 15%, 0%) that do not represent the true road slope.
    #
    # A 3-point moving average replaces each gradient value with the mean of
    # itself and its two immediate neighbours. This damps out single-point
    # spikes while preserving genuine sustained slopes. A window of 3 is a
    # good balance: it removes noise without smearing out real hills.
    #
    # After smoothing, we recalculate the summary statistics (max and mean)
    # from the smoothed values so that the report reflects the true gradient
    # rather than noisy outliers.
    # -----------------------------------------------------------------------
    samples = result.get("samples", [])
    if len(samples) >= 3:
        raw_gradients = [s["gradient_pct"] for s in samples]
        smoothed = _moving_average(raw_gradients, window=3)
        # Store the smoothed value alongside the raw value in each sample
        for i, s in enumerate(samples):
            s["smoothed_gradient_pct"] = round(smoothed[i], 1)

        # Recalculate summary stats from smoothed gradients (excluding zeros,
        # which are just the start-of-path placeholder)
        smoothed_nonzero = [g for g in smoothed if g > 0]
        if smoothed_nonzero:
            result["max_gradient_pct"] = round(max(smoothed_nonzero), 1)
            result["mean_gradient_pct"] = round(
                sum(smoothed_nonzero) / len(smoothed_nonzero), 1
            )

    # Record the analysis parameters in the output so the frontend can display
    # "Analysed last 487.3 m of approach at 10 m intervals" in the report.
    result["approach_distance_m"] = round(approach_length, 1)
    result["sample_interval_m"] = sample_interval_m

    return result


def _moving_average(values: list[float], window: int = 3) -> list[float]:
    """Apply simple moving average with edge handling.

    For a window of 3, each output value is the mean of the point itself plus
    its left and right neighbours:

        smoothed[i] = mean(values[i-1], values[i], values[i+1])

    At the edges of the array (first and last elements), the window is
    truncated so we average only the available neighbours. This avoids padding
    artifacts (e.g. assuming zero gradient beyond the data).

    Example with window=3:
        Input:  [0, 2, 10, 3, 1]
        Output: [1.0, 4.0, 5.0, 4.67, 2.0]
        - Index 0: mean(0, 2)           = 1.0      (no left neighbour)
        - Index 1: mean(0, 2, 10)       = 4.0
        - Index 2: mean(2, 10, 3)       = 5.0
        - Index 3: mean(10, 3, 1)       = 4.67
        - Index 4: mean(3, 1)           = 2.0      (no right neighbour)
    """
    if len(values) <= window:
        # Not enough data points to smooth — return as-is
        return values

    result = []
    half = window // 2  # For window=3, half=1 (look 1 left and 1 right)
    arr = np.array(values)

    for i in range(len(arr)):
        # Clamp the window to array bounds so we don't go out of range
        start = max(0, i - half)
        end = min(len(arr), i + half + 1)  # +1 because slicing is exclusive
        result.append(float(np.mean(arr[start:end])))

    return result
