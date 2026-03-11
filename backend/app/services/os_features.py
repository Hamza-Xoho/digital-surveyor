"""OS Features API service — fetches MasterMap road edges and building footprints.

Queries the Ordnance Survey Features API (WFS) for TopographicArea and
TopographicLine features within a bounding box around given BNG coordinates.
Handles pagination (100 features/page max), caching (90-day TTL), and
coordinate transforms for frontend display.

BIG PICTURE
===========

What is OS MasterMap?
    Ordnance Survey (OS) MasterMap is the most detailed and accurate mapping
    product for Great Britain.  It captures every real-world object — road
    edges, buildings, fences, walls, kerb lines, paths, and more — at
    sub-metre accuracy.  Each object is a precisely surveyed polygon or line,
    unlike the simplified geometry you see on Google Maps or OpenStreetMap.
    For our road-width measurements we *need* this level of precision: a
    typical UK road is only ~6 m wide, so the edges must be located to
    within centimetres.

What is WFS?
    WFS (Web Feature Service) is an OGC (Open Geospatial Consortium) standard
    API for querying geographic features over HTTP.  You send a bounding box
    and feature type, and the server returns the matching geometries as
    GeoJSON (or GML).  Ordnance Survey hosts a WFS endpoint on the OS Data
    Hub that serves MasterMap features.

Where does this module fit in the pipeline?
    This module is called during **Stage 2** of the assessment pipeline
    (see pipeline.py).  After Stage 1 geocodes the user's postcode to a
    coordinate, Stage 2 calls the functions here to download the detailed
    road geometry in the area around that point.  The downloaded features
    are then passed to width_analysis.py (Stage 3), which uses the line
    features (road edges / kerb lines) to calculate carriageway widths.

TopographicArea vs TopographicLine
    MasterMap divides features into two main layer types:

    - **TopographicArea** — polygon (filled shape) features.  Roads show up
      as area features: the polygon represents the road *surface*.  Buildings,
      pavements, and general surfaces are also area features.  We use these
      mainly for visual display on the map and for identifying which polygons
      are road surfaces.

    - **TopographicLine** — line (linear) features.  These represent the
      *edges* of real-world objects: kerb lines, road edges, fence lines,
      building outlines, etc.  We use these for the actual width measurement
      because width_analysis.py needs the precise left-edge and right-edge
      lines to compute the perpendicular distance between them.
"""

import logging
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.core.config import settings
from app.schemas.geodata import BoundingBox
from app.services.cache import get_cached, set_cached
from app.services.geocoding import bng_to_latlng

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# The base URL for the Ordnance Survey Features API (WFS endpoint).
# Requires an API key obtained from the OS Data Hub (https://osdatahub.os.uk/).
OS_FEATURES_URL = "https://api.os.uk/features/v1/wfs"

# Cache time-to-live in days.  Road geometry changes very slowly — roads are
# not rebuilt every week — so 90 days is safe.  This also protects our OS Data
# Hub API quota: each WFS request counts against a monthly transaction limit,
# so avoiding redundant calls saves real money.
CACHE_TTL_DAYS = 90

# The OS WFS endpoint enforces a hard limit of 100 features per response.
# To retrieve more, we must paginate using the `startIndex` parameter.
MAX_FEATURES_PER_PAGE = 100

# Safety cap on the number of pages we will request.  With 100 features per
# page this means we download at most 1,000 features.  In practice, a 200 m
# radius around a UK postcode rarely exceeds a few hundred features, so this
# limit is just a safeguard against runaway loops or unexpectedly dense areas.
MAX_PAGES = 10  # Safety limit

# ---------------------------------------------------------------------------
# DescriptiveGroup filtering
# ---------------------------------------------------------------------------
# Every MasterMap feature has a `DescriptiveGroup` property that classifies it
# into a high-level category.  The full set includes many groups we do not
# care about for road-width assessment:
#
#   "Vegetation"          — grass, trees, hedges
#   "Inland Water"        — rivers, ponds, canals
#   "Natural Environment" — cliffs, beaches, rock
#   "Structure"           — bridges, tunnels (complex 3-D objects)
#   "Rail"                — railway lines
#   "Landform"            — contours, slopes
#   ...and others
#
# We keep only the groups relevant to vehicle access assessment:
#   "Road Or Track"   — carriageways, access roads, tracks
#   "Building"        — for context: vehicles must fit past buildings
#   "Path"            — footpaths, cycle paths (sometimes shared-use)
#   "General Surface" — car parks, forecourts, driveways
KEEP_DESCRIPTIVE_GROUPS = {
    "Road Or Track",
    "Building",
    "Path",
    "General Surface",
}


# ---------------------------------------------------------------------------
# WFS pagination helper
# ---------------------------------------------------------------------------

async def _fetch_wfs_features(
    type_names: str,
    bbox: BoundingBox,
    api_key: str,
) -> list[dict[str, Any]]:
    """
    Fetch features from OS Features API with pagination.

    The WFS protocol supports paging via `count` (page size) and `startIndex`
    (offset).  We request up to MAX_PAGES pages of MAX_FEATURES_PER_PAGE
    features each, accumulating results into a single list.

    Args:
        type_names: WFS typeName — the layer to query.  We use either
                    "Topography_TopographicArea" (polygon features like road
                    surfaces) or "Topography_TopographicLine" (linear features
                    like kerb lines and road edges).
        bbox: Bounding box in BNG (British National Grid) coordinates,
              expressed as min-easting, min-northing, max-easting, max-northing.
        api_key: OS Data Hub API key (from settings / environment variable).

    Returns:
        List of raw GeoJSON feature dicts, with coordinates still in BNG
        (EPSG:27700).  Caller is responsible for any filtering or coordinate
        transformation.
    """
    all_features: list[dict] = []
    # `start_index` is the WFS pagination offset.  On each page we advance it
    # by the number of features we actually received.
    start_index = 0

    async with httpx.AsyncClient(timeout=30.0) as client:
        for _page in range(MAX_PAGES):
            # Check our internal quota tracker before making a request.
            # The OS Data Hub has monthly transaction limits; if we have used
            # them up, we stop early rather than getting a 429 error.
            if not quota_manager.check("os_features"):
                logger.warning("OS Features API quota reached (page %d)", _page)
                break

            # Build the WFS GetFeature request.  Key parameters:
            #   service / version / request — standard WFS boilerplate
            #   typeNames   — which MasterMap layer to query
            #   outputFormat — we ask for GeoJSON (the default is GML)
            #   srsName     — coordinate reference system for the response;
            #                  EPSG:27700 is British National Grid (metres)
            #   bbox        — spatial filter: "minX,minY,maxX,maxY"
            #   count       — page size (max 100 per OS API rules)
            #   startIndex  — pagination offset (0 = first page)
            #   key         — OS Data Hub API key
            params = {
                "service": "WFS",
                "version": "2.0.0",
                "request": "GetFeature",
                "typeNames": type_names,
                "outputFormat": "GEOJSON",
                "srsName": "EPSG:27700",
                "bbox": bbox.to_wfs_bbox(),
                "count": MAX_FEATURES_PER_PAGE,
                "startIndex": start_index,
                "key": api_key,
            }

            resp = await client.get(OS_FEATURES_URL, params=params)
            resp.raise_for_status()

            data = resp.json()
            features = data.get("features", [])

            # If the page is empty, the server has no more features — stop.
            if not features:
                break

            all_features.extend(features)
            # Advance the offset by however many features we got on this page.
            start_index += len(features)

            # If we got fewer features than the page size, we have reached
            # the last page and there is no point requesting another one.
            if len(features) < MAX_FEATURES_PER_PAGE:
                break

    return all_features


# ---------------------------------------------------------------------------
# Feature filtering
# ---------------------------------------------------------------------------

def _filter_features(
    features: list[dict[str, Any]],
    keep_groups: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter features by their DescriptiveGroup property.

    Each MasterMap feature has a `DescriptiveGroup` string in its properties
    (e.g. "Road Or Track", "Building", "Vegetation").  We discard any feature
    whose group is not in the `keep_groups` set, because categories like
    "Vegetation" or "Inland Water" are irrelevant to vehicle access.
    """
    if keep_groups is None:
        keep_groups = KEEP_DESCRIPTIVE_GROUPS
    return [
        f
        for f in features
        if f.get("properties", {}).get("DescriptiveGroup", "") in keep_groups
    ]


# ---------------------------------------------------------------------------
# BNG -> WGS84 coordinate transformation helpers
# ---------------------------------------------------------------------------
#
# OS MasterMap features are delivered in BNG (British National Grid,
# EPSG:27700) — a projected coordinate system measured in metres that is
# specific to Great Britain.  Our frontend uses Leaflet, which expects
# geographic coordinates in WGS84 (EPSG:4326) — the familiar
# latitude/longitude system used by GPS and web maps worldwide.
#
# We therefore need to transform every coordinate pair from
# (easting, northing) in metres to (longitude, latitude) in degrees.
# The `bng_to_latlng` utility (from geocoding.py) handles the actual
# maths (a Helmert datum transformation plus a Transverse Mercator
# projection inversion).
#
# GeoJSON stores coordinates as [longitude, latitude] (note: lon first!),
# which is why we return [lon, lat] even though bng_to_latlng returns
# (lat, lon).

def _transform_coord_pair(pair: list[float]) -> list[float]:
    """Transform a single [easting, northing] pair to [longitude, latitude].

    Input:  [easting, northing]  — BNG metres (EPSG:27700)
    Output: [longitude, latitude] — WGS84 degrees (EPSG:4326)

    Note the axis order: GeoJSON uses [lon, lat], *not* [lat, lon].
    """
    lat, lon = bng_to_latlng(pair[0], pair[1])
    return [lon, lat]


def _transform_ring(ring: list[list[float]]) -> list[list[float]]:
    """Transform a polygon ring (list of coordinate pairs) from BNG to WGS84.

    A "ring" is a closed sequence of coordinate pairs that defines the
    boundary of a polygon.  The first ring of a Polygon geometry is the
    outer boundary; any subsequent rings are holes (e.g. a courtyard
    inside a building footprint).
    """
    return [_transform_coord_pair(c) for c in ring if len(c) >= 2]


def _transform_features_to_wgs84(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Transform feature coordinates from BNG (EPSG:27700) to WGS84 (EPSG:4326).

    Handles every GeoJSON geometry type that MasterMap can produce:

    - **Point**            — a single [x, y] pair.  Rare in MasterMap but
                             possible for point features like spot heights.
    - **LineString**       — an ordered list of [x, y] pairs forming a line.
                             Road edges and kerb lines are typically LineStrings.
    - **MultiLineString**  — a list of LineStrings grouped into one feature.
                             Occurs when a single real-world line is split by
                             a tile boundary or intersection.
    - **Polygon**          — a list of rings (outer boundary + optional holes).
                             Road surfaces, building footprints, and car parks
                             are Polygons.
    - **MultiPolygon**     — a list of Polygons grouped into one feature.
                             Occurs when a single real-world area (e.g. a
                             building complex) has disjoint parts.

    Each type nests coordinates to a different depth, so we need separate
    handling for each:
        Point           -> [x, y]                         depth 0 (flat pair)
        LineString      -> [[x, y], ...]                  depth 1
        MultiLineString -> [[[x, y], ...], ...]           depth 2
        Polygon         -> [[[x, y], ...], ...]           depth 2 (rings)
        MultiPolygon    -> [[[[x, y], ...], ...], ...]    depth 3
    """
    transformed = []
    for feature in features:
        geom = feature.get("geometry", {})
        geom_type = geom.get("type", "")
        coords = geom.get("coordinates", [])

        # Shallow-copy the feature and geometry dicts so we do not mutate the
        # originals (the caller may still hold references to them).
        new_feature = {**feature}
        new_geom = {**geom}

        # --- Point: single coordinate pair ---
        if geom_type == "Point" and len(coords) >= 2:
            new_geom["coordinates"] = _transform_coord_pair(coords)

        # --- LineString: list of coordinate pairs ---
        elif geom_type == "LineString":
            new_geom["coordinates"] = [
                _transform_coord_pair(c) for c in coords if len(c) >= 2
            ]

        # --- MultiLineString: list of lines, each a list of pairs ---
        elif geom_type == "MultiLineString":
            new_geom["coordinates"] = [
                [_transform_coord_pair(c) for c in line if len(c) >= 2]
                for line in coords
            ]

        # --- Polygon: list of rings, each ring a list of pairs ---
        elif geom_type == "Polygon":
            new_geom["coordinates"] = [_transform_ring(ring) for ring in coords]

        # --- MultiPolygon: list of polygons, each a list of rings ---
        elif geom_type == "MultiPolygon":
            new_geom["coordinates"] = [
                [_transform_ring(ring) for ring in polygon]
                for polygon in coords
            ]

        new_feature["geometry"] = new_geom
        transformed.append(new_feature)

    return transformed


# ---------------------------------------------------------------------------
# Public convenience wrapper for bulk transformation
# ---------------------------------------------------------------------------

def get_features_wgs84(feature_collection: dict[str, Any]) -> dict[str, Any]:
    """Transform all features in a FeatureCollection from BNG to WGS84.

    This is a convenience wrapper used by the API routes to convert an entire
    cached FeatureCollection (which is stored in BNG to match the OS source)
    into WGS84 for the frontend Leaflet map.
    """
    features = feature_collection.get("features", [])
    transformed = _transform_features_to_wgs84(features)
    return {
        "type": "FeatureCollection",
        "features": transformed,
    }


# ---------------------------------------------------------------------------
# Public fetch functions — called by the assessment pipeline (Stage 2)
# ---------------------------------------------------------------------------
#
# There are two separate fetch functions because we need *both* layer types:
#
#   fetch_area_features()  — fetches TopographicArea (polygon) features.
#       These give us the filled shapes of road surfaces, buildings, car
#       parks, etc.  They are displayed on the map as shaded overlays so
#       the user can see the road layout.
#
#   fetch_line_features()  — fetches TopographicLine (linear) features.
#       These give us the precise road edges and kerb lines.
#       width_analysis.py uses these lines to compute the perpendicular
#       distance across the road (i.e. the carriageway width).
#
# Both functions follow the same pattern:
#   1. Check for a cached result (keyed on rounded easting/northing/radius).
#   2. If not cached, call the WFS API via _fetch_wfs_features().
#   3. Filter the raw features to keep only relevant DescriptiveGroups.
#   4. Cache the result for CACHE_TTL_DAYS (90 days).
#   5. Return a GeoJSON FeatureCollection dict (still in BNG coordinates;
#      the caller converts to WGS84 when needed for the frontend).

async def fetch_area_features(
    easting: float,
    northing: float,
    radius: int = 200,
) -> dict[str, Any]:
    """
    Fetch OS MasterMap TopographicArea features (polygons) around coordinates.

    These are filled polygon shapes representing real-world surfaces:
    road carriageways, building footprints, car parks, footpaths, etc.

    Args:
        easting:  BNG easting in metres (x coordinate).
        northing: BNG northing in metres (y coordinate).
        radius:   Half-side length of the bounding box in metres.  Default
                  200 m gives a 400 m x 400 m search area, which is enough
                  to capture most residential streets and junctions.

    Returns:
        GeoJSON FeatureCollection dict with coordinates in BNG (EPSG:27700).
    """
    api_key = settings.OS_API_KEY
    if not api_key:
        # Graceful degradation: if no API key is configured (e.g. in local
        # development or tests), return an empty collection with a note
        # rather than crashing.
        return {"type": "FeatureCollection", "features": [], "note": "OS_API_KEY not configured"}

    # Build a square bounding box centred on the given point.
    bbox = BoundingBox.from_centre(easting, northing, radius)

    # Cache key is based on integer-rounded coordinates and the radius.
    # Rounding avoids cache misses from floating-point jitter (e.g.
    # 432100.0001 vs 432100.0002 should hit the same cache entry).
    cache_key = f"os_area:{int(easting)}:{int(northing)}:{radius}"

    cached = get_cached(cache_key)
    if cached:
        return cached

    # Query the WFS for TopographicArea features (polygon layer).
    raw_features = await _fetch_wfs_features(
        "Topography_TopographicArea", bbox, api_key
    )
    # Drop features whose DescriptiveGroup is not in our keep-set
    # (e.g. discard "Vegetation", "Inland Water", etc.).
    filtered = _filter_features(raw_features)

    result = {
        "type": "FeatureCollection",
        "features": filtered,
        "feature_count": len(filtered),
        # Record the CRS so downstream code knows these are still in BNG.
        "crs": "EPSG:27700",
    }

    # Cache for 90 days — roads do not move, and each WFS request
    # consumes our OS Data Hub quota.
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


async def fetch_line_features(
    easting: float,
    northing: float,
    radius: int = 200,
) -> dict[str, Any]:
    """
    Fetch OS MasterMap TopographicLine features (road edges, kerb lines).

    These are linear features representing the precise edges of roads,
    kerb lines, fence lines, etc.  width_analysis.py uses the road-edge
    lines from this collection to measure carriageway width by computing
    the perpendicular distance between opposing edges.

    Args:
        easting:  BNG easting in metres (x coordinate).
        northing: BNG northing in metres (y coordinate).
        radius:   Half-side length of the bounding box in metres.

    Returns:
        GeoJSON FeatureCollection dict with coordinates in BNG (EPSG:27700).
    """
    api_key = settings.OS_API_KEY
    if not api_key:
        return {"type": "FeatureCollection", "features": [], "note": "OS_API_KEY not configured"}

    bbox = BoundingBox.from_centre(easting, northing, radius)
    cache_key = f"os_line:{int(easting)}:{int(northing)}:{radius}"

    cached = get_cached(cache_key)
    if cached:
        return cached

    # Query the WFS for TopographicLine features (linear layer).
    raw_features = await _fetch_wfs_features(
        "Topography_TopographicLine", bbox, api_key
    )

    # For line features we apply a narrower filter than for areas.
    # We only keep "Road Or Track" and "Path" lines because those are the
    # edges relevant to width measurement.  We do NOT keep "Building" lines
    # here — building outlines are useful as area polygons for context, but
    # their edge lines would confuse the width calculation algorithm.
    road_lines = [
        f
        for f in raw_features
        if f.get("properties", {}).get("DescriptiveGroup", "") in {"Road Or Track", "Path"}
    ]

    result = {
        "type": "FeatureCollection",
        "features": road_lines,
        "feature_count": len(road_lines),
        "crs": "EPSG:27700",
    }

    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result
