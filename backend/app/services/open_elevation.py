"""Open Elevation API fallback — free elevation data when LiDAR tiles unavailable.

BIG PICTURE
-----------
The primary source of elevation data in this project is LiDAR (see lidar.py),
which gives us extremely precise 1-metre-resolution terrain models from the
Environment Agency.  However, LiDAR coverage is INCOMPLETE:

  - England: good coverage (~85 %) from the Environment Agency DEFRA programme
  - Scotland, Wales, Northern Ireland: patchy or absent — these national
    agencies publish their own LiDAR, but the project currently only
    ingests the EA tiles.

When a site falls outside available LiDAR tile coverage (the common case for
Scotland/Wales/NI, plus gaps in rural England), we still need *some* elevation
data to judge whether the approach road is steep or flat.  That is where this
module comes in.

It queries free online elevation APIs that serve SRTM (Shuttle Radar
Topography Mission) data.  SRTM has a resolution of roughly 30 metres — so
30x coarser than LiDAR's 1 m — but it covers virtually the entire globe and
is "good enough" to distinguish a flat road (< 2 % gradient) from a steep
one (> 8 %) which is all the vehicle-access scoring system needs.

TWO-API FALLBACK CHAIN
----------------------
Neither free elevation API is 100 % reliable, so we chain two providers for
redundancy:

  1. Open-Meteo Elevation API (primary)
     - Fast, no API key required, generous daily quota (~10 000 req/day).
     - Tends to be more reliable.
     - GET endpoint: pass lat/lon as query parameters.

  2. Open Elevation API (backup)
     - Community-hosted, also free and keyless.
     - Slower and sometimes goes down for maintenance.
     - POST endpoint: pass a JSON body with a list of locations.

Both ultimately return SRTM-derived elevation in metres above sea level.
If the primary API returns too few valid results (< 50 % of requested
points), we automatically call the backup and merge the two responses,
keeping Open-Meteo values where they exist and filling gaps from
Open Elevation.

The ``source`` field in every result dict is set to ``"elevation_api"``
so that the frontend and scoring pipeline can tell the data came from
this coarser API path rather than high-resolution LiDAR.

Uses the Open-Meteo Elevation API (free, no key required) to get elevation
at coordinates. Falls back to Open Elevation API if Open-Meteo is unavailable.

Both services return SRTM-derived elevation data at ~30m resolution,
which is coarser than Environment Agency 1m LiDAR but sufficient for
gradient classification (steep vs. flat approach roads).
"""

import logging
import math
import statistics
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.services.results import empty_gradient_result

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# API endpoint URLs
# ---------------------------------------------------------------------------

# Open-Meteo: our preferred (primary) elevation service.
# Free tier allows ~10 000 requests/day with no API key.
# Accepts multiple coordinates in a single GET request via comma-separated
# latitude and longitude query parameters.
OPEN_METEO_URL = "https://api.open-meteo.com/v1/elevation"

# Open Elevation: community-hosted backup.
# No API key needed, but the server is volunteer-run and sometimes unreliable.
# Uses a POST endpoint with a JSON body listing the coordinates.
OPEN_ELEVATION_URL = "https://api.open-elevation.com/api/v1/lookup"


# ---------------------------------------------------------------------------
# Primary API: Open-Meteo
# ---------------------------------------------------------------------------

async def _get_elevation_open_meteo(
    points: list[tuple[float, float]],
) -> list[float | None]:
    """Fetch elevations from Open-Meteo API.

    Args:
        points: List of (latitude, longitude) tuples

    Returns:
        List of elevation values (metres) or None for failures
    """
    if not points:
        return []

    # --- Quota check ---
    # Before making any HTTP call, ask the central quota manager whether
    # we are still within the daily/per-second limits for this API.
    # quota_manager.check() atomically increments the counter if allowed.
    # If the quota is exhausted it returns False, and we skip the request
    # entirely — returning None for every point so the caller knows to
    # try the backup API instead.
    if not quota_manager.check("open_meteo"):
        logger.warning("Open-Meteo API quota reached, skipping elevation fetch")
        return [None] * len(points)

    # Open-Meteo expects comma-separated lat/lon strings.
    # We round to 6 decimal places (~0.11 m precision) which is more than
    # enough for 30 m SRTM data and keeps the URL short.
    lats = ",".join(str(round(p[0], 6)) for p in points)
    lons = ",".join(str(round(p[1], 6)) for p in points)

    try:
        # 15-second timeout: generous enough for a slow server,
        # short enough that the user does not wait forever.
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                OPEN_METEO_URL,
                params={"latitude": lats, "longitude": lons},
            )
            resp.raise_for_status()
            data = resp.json()

        # The response JSON has an "elevation" key containing a list of
        # numbers (metres above sea level) in the same order as the input.
        elevations = data.get("elevation", [])
        return [float(e) if e is not None else None for e in elevations]

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Network-level failures: server unreachable or request timed out.
        logger.warning("Open-Meteo elevation API unavailable: %s", e)
        return [None] * len(points)
    except (httpx.HTTPStatusError, KeyError, ValueError) as e:
        # HTTP errors (4xx/5xx) or unexpected response shapes.
        logger.warning("Open-Meteo elevation API error: %s", e)
        return [None] * len(points)


# ---------------------------------------------------------------------------
# Backup API: Open Elevation
# ---------------------------------------------------------------------------

async def _get_elevation_open_elevation(
    points: list[tuple[float, float]],
) -> list[float | None]:
    """Fetch elevations from Open Elevation API (backup).

    This is the second-choice API.  It is only called when Open-Meteo
    returns too few valid results (see ``get_elevations()`` below).

    Args:
        points: List of (latitude, longitude) tuples

    Returns:
        List of elevation values (metres) or None for failures
    """
    if not points:
        return []

    # Same quota-gating pattern as the primary API.
    # Open Elevation has much tighter limits (25/day, 800/month) because
    # the community server is less robust — see api_quotas.py for details.
    if not quota_manager.check("open_elevation"):
        logger.warning("Open Elevation API quota reached, skipping backup elevation fetch")
        return [None] * len(points)

    # Open Elevation expects a POST body with a JSON array of
    # {"latitude": ..., "longitude": ...} objects.
    locations = [{"latitude": p[0], "longitude": p[1]} for p in points]

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                OPEN_ELEVATION_URL,
                json={"locations": locations},
            )
            resp.raise_for_status()
            data = resp.json()

        # Response shape: {"results": [{"latitude": ..., "longitude": ..., "elevation": 42.0}, ...]}
        results = data.get("results", [])
        return [float(r.get("elevation", 0)) for r in results]

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("Open Elevation API unavailable: %s", e)
        return [None] * len(points)
    except (httpx.HTTPStatusError, KeyError, ValueError) as e:
        logger.warning("Open Elevation API error: %s", e)
        return [None] * len(points)


# ---------------------------------------------------------------------------
# Unified elevation fetcher with automatic failover
# ---------------------------------------------------------------------------

async def get_elevations(
    points: list[tuple[float, float]],
) -> list[float | None]:
    """Get elevations for a list of (lat, lon) points.

    Tries Open-Meteo first, falls back to Open Elevation API.

    The failover logic works in two stages:
      1. Call Open-Meteo for ALL points.
      2. Count how many came back as None (missing).
         - If more than half are missing, call the backup API as well.
         - Merge the two lists: keep Open-Meteo values where present,
           fill gaps from the backup.
    This means we only burn a backup API call when the primary truly
    failed, conserving the backup's tighter quota.
    """
    # Stage 1: try the primary (Open-Meteo) API.
    elevations = await _get_elevation_open_meteo(points)

    # Stage 2: evaluate quality — how many points got a valid elevation?
    valid_count = sum(1 for e in elevations if e is not None)
    if valid_count < len(points) // 2:
        # More than half the points are missing. Fall back to the backup API
        # rather than returning a half-empty dataset.
        logger.info("Open-Meteo returned too few results, trying Open Elevation API")
        backup = await _get_elevation_open_elevation(points)

        # Merge: keep Open-Meteo values where they exist; fill the gaps
        # with the backup values. This way we get the best of both worlds.
        for i in range(len(elevations)):
            if elevations[i] is None and i < len(backup):
                elevations[i] = backup[i]

    return elevations


# ---------------------------------------------------------------------------
# Gradient profile computation (mirrors lidar.get_gradient_profile)
# ---------------------------------------------------------------------------

async def get_gradient_profile_from_api(
    path_coords_wgs84: list[tuple[float, float]],
    sample_interval_m: float = 10.0,
) -> dict[str, Any]:
    """Compute gradient profile using free elevation APIs.

    This function does the same job as ``lidar.get_gradient_profile()`` —
    walk along a road path, sample elevation at each vertex, and compute
    the gradient (slope) between consecutive samples — but with two key
    differences:

      1. COORDINATE SYSTEM: LiDAR works in British National Grid (BNG),
         where coordinates are already in metres, so distance between two
         points is a simple Pythagorean calculation.  Here we work in
         WGS84 (latitude/longitude in degrees), so we must use the
         haversine formula (see ``_haversine_m()``) to get the true
         ground distance in metres.

      2. RESOLUTION: SRTM gives us ~30 m resolution vs LiDAR's 1 m.
         The ``sample_interval_m`` parameter defaults to 10 m, but in
         practice the effective resolution is capped at ~30 m by the
         source data.  Finer intervals just re-sample the same SRTM cell.

    The result dict intentionally matches the shape returned by
    ``lidar.get_gradient_profile()`` so that the rest of the pipeline
    (scoring, frontend charting) can consume either interchangeably.
    The ``source`` field is set to ``"elevation_api"`` so consumers can
    tell the data came from SRTM rather than LiDAR.

    Args:
        path_coords_wgs84: List of (latitude, longitude) along approach road.
            These come from the Valhalla routing engine as decoded polyline
            vertices.
        sample_interval_m: Desired distance between samples (minimum ~30 m
            due to SRTM resolution — using a smaller interval is harmless
            but will not yield genuinely higher-resolution data).

    Returns:
        Dict matching the lidar gradient result format:
        {
            "samples": [...],
            "max_gradient_pct": float,
            "mean_gradient_pct": float,
            "steep_segments": [...],
            "source": "elevation_api",
            "note": "Elevation from SRTM (~30m resolution)",
        }
    """
    # Need at least two points to compute any gradient (rise / run).
    if len(path_coords_wgs84) < 2:
        return empty_gradient_result("Need at least 2 coordinates", source="elevation_api")

    # --- Step 1: Fetch elevation for every vertex along the road path ---
    elevations = await get_elevations(path_coords_wgs84)

    # --- Step 2: Walk along the path, accumulating distance and gradient ---
    # This is the same algorithm as lidar.get_gradient_profile(), but using
    # haversine for distance instead of Euclidean (because our coordinates
    # are in degrees, not metres).
    samples: list[dict[str, Any]] = []
    cumulative_distance = 0.0  # running total of ground distance in metres

    for i, (lat, lon) in enumerate(path_coords_wgs84):
        if i > 0:
            # Compute the ground distance from the previous point to this one
            # using the haversine formula (great-circle distance on a sphere).
            prev_lat, prev_lon = path_coords_wgs84[i - 1]
            segment_dist = _haversine_m(prev_lat, prev_lon, lat, lon)
            cumulative_distance += segment_dist

        # Look up the elevation we fetched earlier for this vertex.
        elev = elevations[i] if i < len(elevations) else None
        if elev is None:
            # If the API failed to return elevation for this point, skip it
            # rather than inserting a gap.  The gradient will simply be
            # computed over a longer span to the next valid point.
            continue

        # --- Gradient calculation ---
        # gradient_pct = |rise / run| * 100
        #   rise = difference in elevation (metres) between consecutive samples
        #   run  = ground distance (metres) between those same samples
        # We use absolute value because for vehicle access assessment we care
        # about steepness regardless of whether the road goes uphill or downhill.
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
            # Include the original WGS84 coordinates so the frontend can
            # plot each sample point on the map.  (In the LiDAR version,
            # the equivalent fields are ``easting`` and ``northing``.)
            "latitude": lat,
            "longitude": lon,
        })

    if not samples:
        return empty_gradient_result("No valid elevation samples from API", source="elevation_api")

    # Collect all non-zero gradients for summary statistics.
    # Zero-gradient samples (flat or the very first sample) are excluded
    # so they do not dilute the mean.
    gradients = [s["gradient_pct"] for s in samples if s["gradient_pct"] > 0]

    if not gradients:
        # Every sample was flat (0 % gradient) — perfectly fine, just means
        # the road is level.  Return a valid result with zero stats.
        return {
            "samples": samples,
            "max_gradient_pct": 0.0,
            "mean_gradient_pct": 0.0,
            "steep_segments": [],
            # --- Source tagging ---
            # "source" tells the frontend and scoring system where this
            # elevation data came from.  Possible values across the codebase:
            #   "lidar"         — Environment Agency 1 m DTM (lidar.py)
            #   "elevation_api" — SRTM ~30 m via this module
            # This lets the UI show a data-quality indicator and lets the
            # scoring engine optionally apply wider confidence margins for
            # coarser data.
            "source": "elevation_api",
        }

    # --- Step 3: Identify steep segments ---
    # A "steep segment" is a contiguous run of samples where the gradient
    # exceeds 5 %.  This matches the threshold used in lidar.py.
    # The frontend draws these as red/amber highlights on the elevation
    # profile chart to warn the surveyor.
    steep_segments: list[dict[str, Any]] = []
    in_steep = False       # state flag: are we currently inside a steep run?
    steep_start = 0.0      # distance_m where the current steep run began

    for s in samples:
        if s["gradient_pct"] > 5.0:
            if not in_steep:
                # Entering a new steep segment — record where it starts.
                steep_start = s["distance_m"]
                in_steep = True
        elif in_steep:
            # Exiting a steep segment — record it with its peak gradient.
            steep_segments.append({
                "start_m": steep_start,
                "end_m": s["distance_m"],
                # Find the worst (highest) gradient within this segment.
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
        # Source tag — see comment above for meaning.
        "source": "elevation_api",
        # Human-readable note included in the API response JSON so that
        # anyone inspecting the raw data understands the resolution caveat.
        "note": "Elevation from SRTM (~30m resolution)",
    }


# ---------------------------------------------------------------------------
# Haversine distance formula
# ---------------------------------------------------------------------------

def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance between two WGS84 points in metres.

    WHY HAVERSINE?
    WGS84 coordinates (the global GPS coordinate system) are expressed in
    degrees of latitude and longitude, not in metres.  You cannot simply do
    ``sqrt((lat2-lat1)**2 + (lon2-lon1)**2)`` because:
      - 1 degree of latitude  ~ 111 320 m (roughly constant)
      - 1 degree of longitude ~ 111 320 m * cos(latitude)  (shrinks toward poles)
    So a naive Euclidean distance in degrees is meaningless.

    The haversine formula calculates the shortest path between two points
    on the surface of a sphere (the "great-circle" distance).  It models
    the Earth as a perfect sphere of radius 6 371 km, which introduces
    up to ~0.3 % error vs the true WGS84 ellipsoid.  For the short
    distances we deal with (road segments of 10-500 m) this is negligible.

    CONTRAST WITH lidar.py:
    In lidar.py the coordinates are in British National Grid (BNG), which
    is a projected coordinate system already in metres, so distance is a
    simple Pythagorean formula:  sqrt((e2-e1)**2 + (n2-n1)**2).
    Here in open_elevation.py we have WGS84, so we need haversine instead.

    FORMULA BREAKDOWN (for reference):
      a = sin(dlat/2)^2 + cos(lat1) * cos(lat2) * sin(dlon/2)^2
      c = 2 * atan2(sqrt(a), sqrt(1-a))
      d = R * c

    Where:
      dlat, dlon = differences in latitude and longitude (in radians)
      R          = mean Earth radius (6 371 000 m)
      d          = great-circle distance in metres
    """
    R = 6_371_000  # Mean Earth radius in metres

    # Convert degree differences to radians (trig functions need radians).
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)

    # Haversine intermediate value 'a':
    # Combines the latitude and longitude differences, accounting for the
    # fact that longitude lines converge toward the poles (hence the
    # cos(lat) terms).
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2) ** 2
    )

    # Convert 'a' to the actual arc distance on the sphere.
    # atan2 is used instead of asin for better numerical stability when
    # the two points are nearly antipodal (not our case, but good practice).
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
