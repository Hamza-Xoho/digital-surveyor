"""Overpass API fallback -- free road geometry from OpenStreetMap.

BIG PICTURE:
    The Digital Surveyor pipeline assesses whether large vehicles (e.g. HGVs,
    skips, cranes) can physically access a UK street address. Stage 2 of the
    pipeline fetches detailed road geometry around the target location.

    The *preferred* data source is Ordnance Survey (OS) MasterMap, which gives
    high-fidelity kerb-edge geometry (separate lines for each side of the road).
    However, OS MasterMap requires a paid API key.

    This module is the FREE FALLBACK for Stage 2. When OS_API_KEY is not
    configured, we query the Overpass API instead. Overpass serves data from
    OpenStreetMap (OSM), a crowd-sourced global mapping project.

    Key trade-offs vs OS MasterMap:
      - OSM roads are "centrelines" (a single line down the middle of the road),
        whereas OS provides separate left/right kerb-edge lines. This means we
        can NOT directly measure road width from geometry; we must ESTIMATE it
        from OSM tags (e.g. highway=residential -> ~5.5 m).
      - OSM data quality varies by area. In the UK it is generally good but
        less authoritative than OS data.
      - The output of this module is shaped identically to OS MasterMap
        TopographicLine GeoJSON so that downstream pipeline stages
        (width analysis, pinch-point detection) work transparently with either
        data source.

    Coordinate systems used:
      - WGS84 (EPSG:4326): lat/lon, used by web APIs (Overpass, Leaflet).
      - BNG (EPSG:27700): British National Grid, a UK-specific projected CRS
        with units in metres. Used for all metric distance calculations
        internally and expected by the rest of the pipeline.

Road widths are estimated from OSM highway classification tags using
UK-standard typical widths (from Manual for Streets / DMRB).
"""

import logging
from typing import Any

# httpx is the async HTTP client used throughout the backend (preferred over
# requests because FastAPI is async).
import httpx

# quota_manager enforces per-API rate/call limits to avoid hammering free
# services like Overpass. If the quota is exhausted, we skip the call gracefully.
from app.core.api_quotas import quota_manager

# Cache layer (backed by an in-memory or Redis store). Overpass results rarely
# change, so we cache aggressively (30 days) to minimise network calls.
from app.services.cache import get_cached, set_cached

# TO_BNG is a pre-configured pyproj Transformer that converts
# WGS84 (lon, lat) -> BNG (easting, northing). Imported once to avoid
# re-creating the transformer on every call.
from app.services.geo import TO_BNG

# empty_width_result() returns a well-formed but zeroed-out width-result dict.
# Used when there is nothing to analyse, so the caller always receives a
# consistent schema.
from app.services.results import empty_width_result

# Module-level logger -- all log messages from this file are prefixed with
# "app.services.overpass" for easy filtering.
logger = logging.getLogger(__name__)

# The public Overpass API endpoint. This is a community-run service;
# there is no API key. We POST Overpass QL queries to this URL.
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# How long (in days) to keep Overpass responses in the cache. OSM road
# geometry changes infrequently, so 30 days is a reasonable balance between
# freshness and avoiding redundant API calls.
CACHE_TTL_DAYS = 30

# ──────────────────────────────────────────────────────────────────────
# OSM highway classification -> estimated carriageway width (metres)
# ──────────────────────────────────────────────────────────────────────
# These values come from two UK government design references:
#   - MfS  = Manual for Streets (urban/residential roads)
#   - DMRB = Design Manual for Roads and Bridges (trunk/motorway roads)
#
# They represent TYPICAL carriageway widths for each OSM "highway" tag
# value. In practice, individual streets may be wider or narrower.
#
# When OSM contributors have tagged a specific "width" value on a way,
# we use that instead (see _osm_to_bng_geojson). This dict is the
# fallback for the common case where no explicit width tag is present.
OSM_ROAD_WIDTH_ESTIMATES: dict[str, float] = {
    # --- Major roads (DMRB standards) ---
    "motorway": 11.0,        # Dual carriageway, typically 2+ lanes each direction
    "motorway_link": 7.3,    # Slip roads connecting to motorways
    "trunk": 7.3,            # A-roads with grade-separated junctions
    "trunk_link": 6.5,       # Slip roads for trunk roads
    "primary": 6.7,          # Major A-roads through towns
    "primary_link": 6.0,     # Connecting links for primary roads
    "secondary": 6.1,        # B-roads and important local roads
    "secondary_link": 5.5,   # Connecting links for secondary roads

    # --- Minor roads (MfS standards) ---
    "tertiary": 5.5,         # Minor through-roads connecting villages
    "tertiary_link": 5.0,    # Connecting links for tertiary roads
    "residential": 5.5,      # Standard UK residential street (MfS 5.5 m typical)
    "living_street": 4.8,    # Shared-space / home-zone streets
    "unclassified": 5.0,     # Minor roads with no specific classification
    "service": 3.7,          # Access roads (car parks, alleys, driveways)
    "track": 3.0,            # Agricultural/forestry tracks (often unpaved)

    # --- Non-vehicle paths (included for completeness but usually filtered out
    # before vehicle-access analysis) ---
    "path": 1.5,             # Generic walking path
    "footway": 1.5,          # Designated pedestrian footway
    "cycleway": 2.0,         # Designated cycle path
    "pedestrian": 3.0,       # Pedestrianised zone (may allow service vehicles)
}


def _build_overpass_query(lat: float, lon: float, radius: int = 200) -> str:
    """Build an Overpass QL query string to fetch highway ways near a point.

    BIG PICTURE:
        Overpass QL is the query language for the Overpass API (like SQL for
        OpenStreetMap). This function constructs a query that says:
        "Give me all OSM 'way' elements tagged with 'highway' within <radius>
        metres of the point (<lat>, <lon>)."

    Args:
        lat:    Latitude  of the target point (WGS84 / EPSG:4326).
        lon:    Longitude of the target point (WGS84 / EPSG:4326).
        radius: Search radius in metres (default 200 m covers a typical
                residential block and approach roads).

    Returns:
        A string of Overpass QL ready to POST to the API.

    Overpass QL breakdown of the template:
        [out:json]          -> return results as JSON (not XML)
        [timeout:25]        -> abort if the server takes >25 s
        way["highway"](...) -> select OSM ways tagged with "highway" within
                               the specified radius around (lat, lon)
        out body;           -> output full element data (tags + node refs)
        >;                  -> "recurse down" -- also fetch the child nodes
                               that make up each way's geometry
        out skel qt;        -> for those child nodes, output only coordinates
                               ("skeleton"), sorted by quadtile for efficiency
    """
    return f"""
    [out:json][timeout:25];
    (
      way["highway"](around:{radius},{lat},{lon});
    );
    out body;
    >;
    out skel qt;
    """


def _osm_to_bng_geojson(elements: list[dict], nodes: dict[int, tuple[float, float]]) -> dict[str, Any]:
    """Convert raw Overpass way elements into a BNG-coordinate GeoJSON FeatureCollection.

    BIG PICTURE:
        The rest of the pipeline expects road geometry as a GeoJSON
        FeatureCollection in British National Grid (EPSG:27700) coordinates,
        with properties like "DescriptiveGroup" matching the OS MasterMap
        TopographicLine schema. This function performs that translation so
        that downstream code (width analysis, pinch-point detection, frontend
        rendering) cannot tell whether data came from OS or OSM.

    Args:
        elements: Raw "elements" array from the Overpass JSON response.
                  Contains both "node" and "way" objects.
        nodes:    Pre-built lookup dict mapping OSM node IDs to (lon, lat)
                  tuples (WGS84). Built by the caller from the same elements
                  list.

    Returns:
        A GeoJSON FeatureCollection dict with LineString features in BNG
        coordinates, plus metadata fields ("crs", "source").
    """
    # Accumulator for the GeoJSON Feature dicts we will build.
    features: list[dict[str, Any]] = []

    for element in elements:
        # Overpass returns both nodes and ways in the same list.
        # We only care about ways (lines/polygons) here; nodes were already
        # extracted into the `nodes` lookup dict by the caller.
        if element.get("type") != "way":
            continue

        # OSM tags are free-form key-value pairs. The "highway" tag tells us
        # what kind of road/path this way represents.
        tags = element.get("tags", {})
        highway = tags.get("highway", "")
        # Skip ways that are not tagged as highways (e.g. buildings, fences)
        # which might slip through if the Overpass query is broadened later.
        if not highway:
            continue

        # --- Coordinate conversion: WGS84 -> BNG ---
        # Each OSM way stores an ordered list of node IDs ("nodes" array).
        # We resolve each ID to its (lon, lat) via the lookup dict, then
        # project to BNG (easting, northing) using the pre-built transformer.
        node_refs = element.get("nodes", [])
        coords_bng: list[list[float]] = []     # Coordinates in BNG for pipeline use
        coords_wgs84: list[list[float]] = []   # Coordinates in WGS84 for frontend map display

        for nid in node_refs:
            if nid in nodes:
                lon, lat = nodes[nid]
                # TO_BNG.transform converts WGS84 (lon, lat) -> BNG (easting, northing).
                # BNG uses metres, which makes distance calculations straightforward.
                easting, northing = TO_BNG.transform(lon, lat)
                coords_bng.append([easting, northing])
                coords_wgs84.append([lon, lat])

        # A valid LineString needs at least 2 points. Skip degenerate ways
        # (single-node or nodes-not-found).
        if len(coords_bng) < 2:
            continue

        # --- Road width determination ---
        # Prefer an explicit "width" tag if the OSM contributor set one
        # (e.g. width=6.5 or width=6.5m). Otherwise fall back to our
        # lookup table of UK-standard estimates by highway classification.
        width_str = tags.get("width", "")
        try:
            # Strip the optional "m" suffix (e.g. "6.5m" -> 6.5) and parse.
            width = float(width_str.replace("m", "").strip())
        except (ValueError, AttributeError):
            # No valid explicit width -- use the estimate table.
            # Default to 5.0 m if the highway type is not in our table.
            width = OSM_ROAD_WIDTH_ESTIMATES.get(highway, 5.0)

        # Collect additional useful OSM tags for reporting / display.
        name = tags.get("name", "")          # Street name, e.g. "High Street"
        surface = tags.get("surface", "")    # e.g. "asphalt", "gravel"
        oneway = tags.get("oneway", "no")    # Traffic direction restriction
        lanes_str = tags.get("lanes", "")    # Number of traffic lanes

        # Build a GeoJSON Feature that mimics OS MasterMap TopographicLine:
        # - "DescriptiveGroup": "Road Or Track" matches the OS schema field
        #   used by downstream filters to identify road features.
        # - "source": "osm" lets downstream code know this is estimated data.
        # - "_wgs84_coordinates": stashed for the frontend map (Leaflet expects
        #   WGS84), avoiding a reverse projection later.
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "LineString",
                # Pipeline expects BNG coordinates for metric calculations.
                "coordinates": coords_bng,
            },
            "properties": {
                # Mimics OS MasterMap's DescriptiveGroup field so the pipeline
                # can filter for road features uniformly.
                "DescriptiveGroup": "Road Or Track",
                "highway": highway,        # OSM highway classification tag
                "name": name,              # Human-readable street name
                "width_m": width,          # Estimated or explicit width in metres
                "surface": surface,        # Road surface material
                "oneway": oneway,          # "yes"/"no"/"-1" (reverse)
                "lanes": lanes_str,        # Number of lanes as string
                "source": "osm",           # Data provenance marker
                # Store WGS84 coords for frontend display (Leaflet uses lat/lon).
                # Prefixed with "_" to indicate it is not part of the canonical
                # pipeline schema.
                "_wgs84_coordinates": coords_wgs84,
            },
        })

    # Return a complete GeoJSON FeatureCollection with CRS metadata.
    # "crs" and "source" are non-standard GeoJSON keys consumed by the
    # pipeline to know what coordinate system the data is in and where
    # it came from.
    return {
        "type": "FeatureCollection",
        "features": features,
        "crs": "EPSG:27700",           # British National Grid
        "source": "overpass_api",       # Distinguishes from "os_mastermap"
    }


def _osm_to_area_geojson(elements: list[dict], nodes: dict[int, tuple[float, float]]) -> dict[str, Any]:
    """Convert closed OSM ways tagged as buildings into BNG Polygon GeoJSON features.

    BIG PICTURE:
        Building footprints are used by the pipeline to detect obstructions
        that might narrow the usable road width (e.g. a building very close
        to the carriageway edge). This function extracts building polygons
        from the same Overpass response used for roads, converting them to
        BNG coordinates so they can be overlaid with road geometry.

    Args:
        elements: Raw Overpass "elements" array (nodes + ways).
        nodes:    Pre-built node ID -> (lon, lat) lookup.

    Returns:
        GeoJSON FeatureCollection of Polygon features (buildings) in BNG.
    """
    features: list[dict[str, Any]] = []

    for element in elements:
        # Only process way elements (not nodes or relations).
        if element.get("type") != "way":
            continue

        tags = element.get("tags", {})
        node_refs = element.get("nodes", [])

        # --- Closed-way check ---
        # In OSM, a "closed way" (polygon) is a way whose first and last
        # node IDs are identical. A valid polygon also needs at least
        # 4 node refs (3 distinct vertices + the closing duplicate).
        if len(node_refs) < 4 or node_refs[0] != node_refs[-1]:
            continue

        # Only include ways explicitly tagged as buildings.
        # The "building" tag value can be "yes", "residential", "commercial", etc.
        building = tags.get("building")
        if not building:
            continue

        # Convert each node's WGS84 coordinates to BNG.
        coords_bng: list[list[float]] = []
        for nid in node_refs:
            if nid in nodes:
                lon, lat = nodes[nid]
                easting, northing = TO_BNG.transform(lon, lat)
                coords_bng.append([easting, northing])

        # Need at least 4 points for a valid GeoJSON Polygon ring
        # (3 vertices + closing point).
        if len(coords_bng) < 4:
            continue

        # Build a GeoJSON Polygon feature matching the pipeline's expected
        # schema. "DescriptiveGroup": "Building" mirrors the OS MasterMap
        # property used by downstream obstruction-detection logic.
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                # GeoJSON Polygons wrap coordinates in an extra list layer:
                # [exterior_ring, ...optional_holes]. We only have the exterior.
                "coordinates": [coords_bng],
            },
            "properties": {
                "DescriptiveGroup": "Building",  # Matches OS MasterMap schema
                "building": building,             # OSM building type tag
                "name": tags.get("name", ""),      # Building name if tagged
                "source": "osm",                   # Data provenance
            },
        })

    return {
        "type": "FeatureCollection",
        "features": features,
        "crs": "EPSG:27700",
        "source": "overpass_api",
    }


async def fetch_osm_road_features(
    lat: float,
    lon: float,
    radius: int = 200,
) -> dict[str, Any]:
    """Fetch road geometries from the Overpass API and return them as BNG GeoJSON.

    BIG PICTURE:
        This is the main entry point called by the pipeline's Stage 2 when
        OS MasterMap is unavailable. It:
          1. Checks the cache (to avoid redundant network calls).
          2. Checks the Overpass API quota (to avoid rate-limit bans).
          3. Sends an Overpass QL query for highway ways near (lat, lon).
          4. Parses the response, converts to BNG GeoJSON, caches, and returns.

        The returned FeatureCollection is format-compatible with OS MasterMap
        TopographicLine output, so compute_road_widths() and the rest of the
        pipeline can consume it without special-casing.

    Args:
        lat:    Target latitude  (WGS84).
        lon:    Target longitude (WGS84).
        radius: Search radius in metres (default 200).

    Returns:
        GeoJSON FeatureCollection dict in BNG coordinates, with a
        "feature_count" field and optional "error" field on failure.
    """
    # --- Cache lookup ---
    # Round lat/lon to 5 decimal places (~1 m precision) for a stable cache
    # key. Queries within ~1 m of each other will share the same cached result.
    cache_key = f"overpass_roads:{round(lat, 5)}:{round(lon, 5)}:{radius}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    # --- Quota check ---
    # The Overpass API is free but rate-limited. The quota_manager tracks how
    # many calls we have made recently and rejects new calls if we are close
    # to hitting the limit.
    if not quota_manager.check("overpass"):
        logger.warning("Overpass API quota reached, skipping road feature fetch")
        return {"type": "FeatureCollection", "features": [], "error": "Overpass API quota reached"}

    # Build the Overpass QL query string.
    query = _build_overpass_query(lat, lon, radius)

    # --- HTTP request to Overpass API ---
    # We POST the query (Overpass QL can be long; POST avoids URL length limits).
    # A 30-second client timeout guards against hung connections.
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(OVERPASS_URL, data={"data": query})
            # Raise an exception for 4xx/5xx HTTP status codes.
            resp.raise_for_status()
            data = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Network-level failures (DNS, TCP timeout, etc.). Return an empty
        # FeatureCollection with an error message so the pipeline can
        # continue gracefully (it will just lack road-width data).
        logger.warning("Overpass API unavailable: %s", e)
        return {"type": "FeatureCollection", "features": [], "error": str(e)}
    except httpx.HTTPStatusError as e:
        # Server returned an error status (e.g. 429 Too Many Requests,
        # 504 Gateway Timeout). Log and return empty.
        logger.warning("Overpass API returned %s: %s", e.response.status_code, e)
        return {"type": "FeatureCollection", "features": [], "error": str(e)}

    # The Overpass JSON response has an "elements" array containing a mix of
    # node objects (with lat/lon) and way objects (with ordered node ID lists).
    elements = data.get("elements", [])

    # --- Build a node lookup dict: OSM node ID -> (lon, lat) ---
    # Ways reference their geometry as an ordered list of node IDs. We need
    # this lookup to resolve each ID to actual coordinates. The dict is
    # passed to _osm_to_bng_geojson() for coordinate conversion.
    nodes: dict[int, tuple[float, float]] = {}
    for el in elements:
        if el.get("type") == "node":
            # Store as (lon, lat) to match the (x, y) convention used by
            # pyproj/GeoJSON (longitude first).
            nodes[el["id"]] = (el["lon"], el["lat"])

    # Convert the raw Overpass elements into a pipeline-compatible BNG
    # GeoJSON FeatureCollection.
    result = _osm_to_bng_geojson(elements, nodes)
    # Attach a convenience count so callers can quickly check how many
    # road features were found without iterating the features list.
    result["feature_count"] = len(result["features"])

    # Cache the result for CACHE_TTL_DAYS (30 days) to avoid redundant
    # Overpass calls for the same location.
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


async def fetch_osm_building_features(
    lat: float,
    lon: float,
    radius: int = 200,
) -> dict[str, Any]:
    """Fetch building footprints from the Overpass API as BNG Polygon GeoJSON.

    BIG PICTURE:
        Building footprints help the pipeline identify obstructions near the
        road edge. This function follows the same pattern as
        fetch_osm_road_features() (cache -> quota -> query -> convert) but
        queries for ways tagged with "building" instead of "highway".

    Args:
        lat:    Target latitude  (WGS84).
        lon:    Target longitude (WGS84).
        radius: Search radius in metres (default 200).

    Returns:
        GeoJSON FeatureCollection of building Polygons in BNG, with
        "feature_count" and optional "error" fields.
    """
    # Cache key uses a different prefix ("overpass_buildings:") to keep
    # building and road caches separate.
    cache_key = f"overpass_buildings:{round(lat, 5)}:{round(lon, 5)}:{radius}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    # Quota check -- shares the "overpass" quota bucket with road fetches
    # because they hit the same external API.
    if not quota_manager.check("overpass"):
        logger.warning("Overpass API quota reached, skipping building feature fetch")
        return {"type": "FeatureCollection", "features": [], "error": "Overpass API quota reached"}

    # Overpass QL query for building ways near the target point.
    # Structure is the same as the highway query but filters on the
    # "building" tag instead of "highway".
    query = f"""
    [out:json][timeout:25];
    (
      way["building"](around:{radius},{lat},{lon});
    );
    out body;
    >;
    out skel qt;
    """

    # --- HTTP request (same pattern as fetch_osm_road_features) ---
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(OVERPASS_URL, data={"data": query})
            resp.raise_for_status()
            data = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("Overpass API unavailable for buildings: %s", e)
        return {"type": "FeatureCollection", "features": [], "error": str(e)}
    except httpx.HTTPStatusError as e:
        logger.warning("Overpass API returned %s for buildings", e.response.status_code)
        return {"type": "FeatureCollection", "features": [], "error": str(e)}

    # Parse elements and build node lookup (same approach as road features).
    elements = data.get("elements", [])
    nodes: dict[int, tuple[float, float]] = {}
    for el in elements:
        if el.get("type") == "node":
            nodes[el["id"]] = (el["lon"], el["lat"])

    # Convert to BNG Polygon GeoJSON using the building-specific converter.
    result = _osm_to_area_geojson(elements, nodes)
    result["feature_count"] = len(result["features"])

    # Cache for 30 days (buildings change even less frequently than roads).
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


def compute_road_widths_from_osm(line_features: dict[str, Any]) -> dict[str, Any]:
    """Compute road-width statistics from OSM data (tags or highway-type estimates).

    BIG PICTURE:
        This function produces "pseudo-measurements" of road width. Unlike the
        OS MasterMap approach -- which measures perpendicular distances between
        opposing kerb-edge polylines to get real widths -- OSM only provides
        centreline geometry. We therefore derive widths from:
          1. Explicit "width" tags set by OSM contributors (best case).
          2. Our lookup table of UK-standard estimates by highway classification
             (most common case).

        The output dict matches the schema of compute_road_widths() (the OS
        MasterMap version) so the pipeline can process either source uniformly.
        Fields include min/max/mean width, individual measurements, and
        pinch points (the narrowest spots, critical for vehicle access checks).

    Args:
        line_features: A GeoJSON FeatureCollection (in BNG) as returned by
                       fetch_osm_road_features().

    Returns:
        A dict with keys: min_width_m, max_width_m, mean_width_m,
        sample_count, pinch_points, measurements,
        measurement_lines_geojson, source, note.
    """
    features = line_features.get("features", [])

    # If there are no features at all, return a zeroed-out result dict
    # so the caller always gets a consistent schema.
    if not features:
        return empty_width_result("No OSM road features available", source="osm")

    # --- Filter to vehicle-accessible roads ---
    # For vehicle access assessment we only care about roads that motor
    # vehicles can legally and physically use. Footways, cycleways, and
    # paths are excluded here because a skip lorry cannot drive on them.
    vehicle_roads = [
        f for f in features
        if f.get("properties", {}).get("highway", "") in {
            "motorway", "motorway_link", "trunk", "trunk_link",
            "primary", "primary_link", "secondary", "secondary_link",
            "tertiary", "tertiary_link", "residential", "living_street",
            "unclassified", "service",
        }
    ]

    # If none of the features matched vehicle-road types (e.g. area is all
    # footpaths), fall back to using ALL features. Some data is better than
    # none for the pipeline's heuristics.
    if not vehicle_roads:
        vehicle_roads = features  # Fall back to all features

    widths: list[float] = []           # Collected width values for statistics
    measurements: list[dict[str, Any]] = []  # Per-road pseudo-measurement records

    for feature in vehicle_roads:
        props = feature.get("properties", {})
        # width_m was set in _osm_to_bng_geojson() from the OSM "width" tag
        # or the highway-type lookup table. Default to 5.0 m if missing.
        width = props.get("width_m", 5.0)
        widths.append(width)

        # --- Create a pseudo-measurement at each road segment's midpoint ---
        # In the OS MasterMap pipeline, measurements are perpendicular cross-
        # sections between left and right kerb edges. Here we fake a single
        # "measurement" at the geometric midpoint of the centreline. The
        # left_point and right_point are both set to the same midpoint
        # because we only have a centreline (no separate edges).
        coords = feature.get("geometry", {}).get("coordinates", [])
        if len(coords) >= 2:
            # Pick the coordinate at the midpoint of the polyline.
            mid_idx = len(coords) // 2
            mid_point = coords[mid_idx]
            measurements.append({
                "fraction": 0.5,            # Normalised position along the line (always midpoint)
                "width_m": round(width, 2), # Estimated road width at this point
                "left_point": mid_point,    # BNG coords (same as right -- centreline only)
                "right_point": mid_point,   # BNG coords (same as left  -- centreline only)
                "highway": props.get("highway", ""),  # OSM highway type for labelling
                "name": props.get("name", ""),         # Street name for labelling
            })

    # If we ended up with no usable width data, return an empty result.
    if not widths:
        return empty_width_result("No width data from OSM features", source="osm")

    # --- Compute summary statistics ---
    min_w = min(widths)
    max_w = max(widths)
    mean_w = sum(widths) / len(widths)

    # --- Identify pinch points ---
    # Pinch points are the narrowest spots along the route, which are the
    # most likely locations where a large vehicle will not fit. We define
    # pinch points as measurements whose width falls at or below the 10th
    # percentile of all measured widths.
    #
    # sorted(widths) gives ascending order. We pick the value at index
    # (count/10 - 1), clamped to at least index 0. Any measurement at or
    # below this threshold is flagged as a pinch point.
    threshold = sorted(widths)[max(1, len(widths) // 10) - 1]
    pinch_points = [
        {"location": m["left_point"], "width_m": m["width_m"]}
        for m in measurements
        if m["width_m"] <= threshold
    ]

    # Return a result dict that matches the schema of the OS MasterMap
    # compute_road_widths() output, enabling downstream code to handle
    # both data sources uniformly.
    return {
        "min_width_m": round(min_w, 2),
        "max_width_m": round(max_w, 2),
        "mean_width_m": round(mean_w, 2),
        "sample_count": len(measurements),
        "pinch_points": pinch_points,
        "measurements": measurements,
        # measurement_lines_geojson is empty because OSM centrelines do not
        # produce real cross-section measurement lines (no opposing edges to
        # connect). The OS MasterMap version populates this with perpendicular
        # line segments between kerb edges for visualisation.
        "measurement_lines_geojson": {"type": "FeatureCollection", "features": []},
        "source": "osm",
        "note": "Widths estimated from OSM highway classification tags",
    }
