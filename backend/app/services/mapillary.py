"""Mapillary integration — fetch street-level imagery near locations.

Uses the Mapillary API v4 to find images within a radius of given coordinates.
Returns image metadata and URLs for embedding in reports and UI.

BIG PICTURE
-----------
Mapillary is a crowd-sourced street-level imagery platform — think Google
Street View, but built entirely from photos contributed by the community
(cyclists, drivers, pedestrians with dashcams / phone mounts / action cameras).
Anyone can upload geotagged photos, and Mapillary stitches them into
explorable sequences along roads and paths.

Why this matters for Digital Surveyor:
    A logistics manager planning an abnormal-load delivery (e.g. a 40-metre
    wind-turbine blade on a low-loader) needs to know the *actual* condition
    of the road — is there a tight bend with a stone wall?  Low-hanging tree
    branches?  A narrow bridge?  Rather than sending someone to drive the
    route in person, we pull Mapillary imagery for key waypoints along the
    proposed route and embed those photos in the assessment report.  This
    lets the manager visually verify road width, overhead clearance, surface
    quality, and potential obstructions without leaving the office.

    The images appear in two places:
    1. The web UI's assessment detail view (inline thumbnails the user can
       click to expand).
    2. The generated PDF report, so it can be shared with councils and
       highway authorities as supporting evidence.

How the API works at a high level:
    Mapillary exposes a "Graph API" (inspired by Facebook's Graph API, since
    Meta acquired Mapillary).  You query the ``/images`` endpoint with a
    geographic bounding box, and it returns a list of "features" — each one
    representing a single photograph.  Each feature includes the photo's GPS
    coordinates, thumbnail URLs at various resolutions, the compass bearing
    the camera was pointing, the capture date, and whether the image is a
    full 360-degree panorama.

    Authentication uses a simple access token passed as a query parameter.
    The free tier is generous (10k requests/minute) but we still respect
    quotas via our shared ``quota_manager`` to be a good API citizen.
"""

import logging
from typing import Any

import httpx

# quota_manager is a singleton that tracks how many API calls we've made
# today / this month for each external service.  We call quota_manager.check()
# BEFORE making any HTTP request; it returns False if we've hit the limit,
# preventing us from being rate-limited or banned by the upstream API.
# See app/core/api_quotas.py for the Mapillary-specific limits (8k/day, 10 RPS).
from app.core.api_quotas import quota_manager

# settings holds all environment-based configuration.  We need
# settings.MAPILLARY_TOKEN — the API access token issued by Mapillary.
# If this token isn't configured, the service gracefully returns an empty
# list instead of crashing.
from app.core.config import settings

# get_cached / set_cached read and write to the ``geocache`` PostgreSQL table.
# This avoids re-fetching the same images every time someone runs an assessment
# for the same location.  Street-level imagery rarely changes (photos stay up
# for years), so a 30-day TTL is very reasonable.
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Base URL for the Mapillary Graph API v4.  All endpoints live under this
# root (e.g. /images, /image/{id}, /map_features).  We only use /images.
MAPILLARY_API_URL = "https://graph.mapillary.com"

# Cache key prefix — combined with coordinates, radius, and limit to create
# a unique key like "mapillary:51.507400,-0.127800:50:5".  This ensures that
# different search parameters produce different cache entries.
CACHE_PREFIX = "mapillary"

# How long cached imagery data stays valid (in days).  Street-level photos
# are uploaded once and rarely removed, so 30 days is conservative.  This
# avoids unnecessary API calls for repeated assessments at the same location.
CACHE_TTL_DAYS = 30

# Default search radius in metres.  50m is enough to catch images on the
# road itself and both sides, without pulling in photos from parallel
# streets or distant buildings.
DEFAULT_RADIUS_M = 50

# Default maximum number of images to return per location.  5 gives a good
# spread of angles without overwhelming the report with photos.
DEFAULT_LIMIT = 5


async def fetch_street_images(
    lat: float,
    lon: float,
    radius_m: int = DEFAULT_RADIUS_M,
    limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """Fetch Mapillary street-level images near a location.

    Args:
        lat: Latitude of the point of interest.
        lon: Longitude of the point of interest.
        radius_m: Search radius in metres (default 50).
        limit: Maximum number of images to return (default 5).

    Returns:
        List of image dicts with keys: id, thumb_url, original_url, captured_at,
        compass_angle, lat, lon, is_pano.
    """
    # -----------------------------------------------------------------------
    # Guard: if no API token is configured, skip silently.  This lets
    # developers run the app without a Mapillary account — assessments will
    # simply have no street imagery attached.
    # -----------------------------------------------------------------------
    if not settings.MAPILLARY_TOKEN:
        logger.debug("MAPILLARY_TOKEN not configured, skipping image fetch")
        return []

    # -----------------------------------------------------------------------
    # Cache lookup — build a deterministic key from the request parameters.
    # The lat/lon are rounded to 6 decimal places (~0.11 m precision), which
    # is more than enough for our purposes and ensures consistent cache hits
    # even if floating-point rounding produces slightly different values.
    # -----------------------------------------------------------------------
    cache_key = f"{CACHE_PREFIX}:{lat:.6f},{lon:.6f}:{radius_m}:{limit}"
    cached = get_cached(cache_key)
    if cached is not None:
        # Cache hit — return immediately without consuming any API quota.
        return cached

    # -----------------------------------------------------------------------
    # Quota check — make sure we haven't exceeded our daily/per-second limits
    # for Mapillary.  This call both checks AND increments the counter
    # atomically, so we don't need a separate "record usage" step later.
    # If the quota is exhausted, we return an empty list rather than risking
    # a 429 (Too Many Requests) from Mapillary.
    # -----------------------------------------------------------------------
    if not quota_manager.check("mapillary"):
        logger.warning("Mapillary API quota reached, skipping image fetch")
        return []

    # -----------------------------------------------------------------------
    # Convert a circular search radius (in metres) into a rectangular
    # bounding box (bbox) expressed in decimal degrees of latitude/longitude.
    #
    # Why this isn't straightforward:
    #   Latitude and longitude are angular measurements on a sphere.  One
    #   degree of LATITUDE is always approximately 111 km (the distance
    #   between two parallels is nearly constant everywhere on Earth).
    #
    #   However, one degree of LONGITUDE varies with latitude because the
    #   meridians converge toward the poles.  At the equator, 1 degree of
    #   longitude is also ~111 km, but at 51 degrees N (London), it's only
    #   about 111 km * cos(51 deg) = ~70 km.  At the poles, it shrinks to 0.
    #
    #   The formula is:
    #       lat_offset = radius_m / 111,000
    #       lon_offset = radius_m / (111,000 * cos(latitude))
    #
    #   The max(..., 0.01) guard prevents division by zero at the poles
    #   (cos(90 deg) = 0), though in practice this app only serves UK
    #   locations (~50-60 deg N).
    #
    # The result is a bbox string in Mapillary's expected format:
    #   "min_lon,min_lat,max_lon,max_lat"
    # -----------------------------------------------------------------------
    import math

    lat_offset = radius_m / 111_000
    lon_offset = radius_m / (111_000 * max(math.cos(math.radians(lat)), 0.01))
    bbox = f"{lon - lon_offset},{lat - lat_offset},{lon + lon_offset},{lat + lat_offset}"

    # -----------------------------------------------------------------------
    # Build the query parameters for Mapillary's Graph API /images endpoint.
    #
    # Key parameters:
    #   access_token  — our API key (passed as a query param, not a header).
    #   fields        — which properties to return for each image.  Mapillary
    #                   requires you to explicitly list the fields you want
    #                   (like GraphQL).  We request:
    #       id             — unique image identifier (used to build deep links
    #                        back to Mapillary's web viewer).
    #       thumb_1024_url — URL of a 1024px-wide thumbnail (used as the
    #                        "original" / full-size image in our report).
    #       thumb_256_url  — URL of a 256px-wide thumbnail (used for inline
    #                        previews in the UI to keep page loads fast).
    #       captured_at    — Unix timestamp (ms) of when the photo was taken.
    #                        Useful for showing "captured 3 months ago" in the
    #                        report, so the reader knows how current it is.
    #       compass_angle  — the compass direction (0-360 degrees) the camera
    #                        was pointing when the photo was taken.  0 = North,
    #                        90 = East, 180 = South, 270 = West.  This is
    #                        important for logistics assessments: if you're
    #                        checking clearance on the LEFT side of a road
    #                        heading northbound, you want an image with a
    #                        compass angle of roughly 0 (facing north) so
    #                        the left side of the frame shows the left side
    #                        of the road.
    #       geometry       — GeoJSON Point with the image's [lon, lat] coords.
    #                        Note: GeoJSON uses [longitude, latitude] order
    #                        (the opposite of most human conventions).
    #       is_pano        — boolean indicating whether this is a 360-degree
    #                        panoramic image.  Panoramas are especially useful
    #                        for route assessments because the user can look
    #                        in any direction from a single viewpoint.
    #   bbox           — the geographic bounding box we computed above.
    #   limit          — maximum number of images to return.
    # -----------------------------------------------------------------------
    params = {
        "access_token": settings.MAPILLARY_TOKEN,
        "fields": "id,thumb_1024_url,thumb_256_url,captured_at,compass_angle,geometry,is_pano",
        "bbox": bbox,
        "limit": limit,
    }

    # -----------------------------------------------------------------------
    # Make the HTTP request to Mapillary.
    # We use httpx (an async HTTP client) with a 15-second timeout.  If the
    # request fails for any reason (network error, 4xx, 5xx), we log a
    # warning and return an empty list — missing street imagery is non-fatal
    # and shouldn't block the rest of the assessment pipeline.
    # -----------------------------------------------------------------------
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{MAPILLARY_API_URL}/images", params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        logger.warning("Mapillary API request failed for (%s, %s)", lat, lon)
        return []

    # -----------------------------------------------------------------------
    # Parse the API response.
    #
    # Mapillary returns a JSON object with a "data" array.  Each element in
    # the array represents one image and has the fields we requested.  The
    # structure looks like:
    #
    #   {
    #     "data": [
    #       {
    #         "id": "1234567890",
    #         "thumb_256_url": "https://scontent-...",
    #         "thumb_1024_url": "https://scontent-...",
    #         "captured_at": 1654012800000,
    #         "compass_angle": 142.5,
    #         "geometry": {
    #           "type": "Point",
    #           "coordinates": [-0.1278, 51.5074]   // [lon, lat] !!
    #         },
    #         "is_pano": false
    #       },
    #       ...
    #     ]
    #   }
    #
    # We flatten each feature into a simpler dict for downstream consumers
    # (the report generator and the frontend API response), swapping the
    # GeoJSON [lon, lat] order back to the more intuitive [lat, lon].
    # -----------------------------------------------------------------------
    images = []
    for feature in data.get("data", []):
        # Extract the GeoJSON geometry.  The coordinates array is [lon, lat]
        # per the GeoJSON specification (RFC 7946).  We guard against missing
        # geometry with sensible fallbacks.
        geom = feature.get("geometry", {})
        coords = geom.get("coordinates", [0, 0]) if geom else [0, 0]

        images.append({
            # Unique Mapillary image ID — can be used to construct a direct
            # link: https://www.mapillary.com/app/?pKey={id}
            "id": feature.get("id"),
            # 256px thumbnail — used for fast-loading inline previews in the
            # web UI's assessment detail panel.
            "thumb_url": feature.get("thumb_256_url", ""),
            # 1024px image — used as the "full size" version when the user
            # clicks to expand, and embedded in the PDF report.
            "original_url": feature.get("thumb_1024_url", ""),
            # Unix timestamp (ms) of when the photo was captured.  Shown in
            # reports so readers know how recent the imagery is.
            "captured_at": feature.get("captured_at"),
            # Compass bearing (0-360 degrees) the camera was facing.
            # 0 = North, 90 = East, 180 = South, 270 = West.
            # This tells the logistics manager which direction along the road
            # the photo is looking, so they can correlate it with the route
            # direction and understand which side of the road is which.
            "compass_angle": feature.get("compass_angle"),
            # Latitude of where the photo was taken.
            # Note: GeoJSON coordinates are [lon, lat], so index [1] is lat.
            "lat": coords[1] if len(coords) > 1 else lat,
            # Longitude of where the photo was taken.
            # Note: GeoJSON coordinates are [lon, lat], so index [0] is lon.
            "lon": coords[0] if coords else lon,
            # True if this is a 360-degree panoramic image.  Panoramas are
            # rendered with a special viewer in the frontend that lets the
            # user drag to look around, which is ideal for junction and
            # roundabout assessments.
            "is_pano": feature.get("is_pano", False),
        })

    # -----------------------------------------------------------------------
    # Cache the results so subsequent requests for the same location don't
    # hit the Mapillary API again.  The TTL is 30 days because street-level
    # imagery is essentially static — new photos may be added over time, but
    # existing ones don't change or disappear frequently.
    # -----------------------------------------------------------------------
    set_cached(cache_key, images, ttl_days=CACHE_TTL_DAYS)

    return images


async def fetch_images_for_route(
    waypoints: list[dict[str, Any]],
    radius_m: int = DEFAULT_RADIUS_M,
    limit_per_point: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch street-level images for each waypoint in a route.

    This is the main entry point used by the assessment pipeline.  Given a
    list of waypoints (key locations along the delivery route — e.g. tight
    bends, narrow bridges, junctions), it fetches Mapillary imagery near
    each one and returns them grouped by waypoint label.

    The result is included in the assessment report, letting the logistics
    manager see actual photos of the most challenging points along the route
    without having to drive it themselves.

    Args:
        waypoints: List of waypoint dicts with lat/lon keys (and an
                   optional "label" key used as the dict key in the result).
        radius_m: Search radius per waypoint.
        limit_per_point: Max images per waypoint (default 3 — enough to
                         show the road from a few angles without bloating
                         the report).

    Returns:
        Dict mapping waypoint label to list of image dicts.
        Example: {"Bridge on A4130": [<image1>, <image2>, <image3>]}
    """
    results: dict[str, list[dict[str, Any]]] = {}

    for wp in waypoints:
        # Use the waypoint's label if provided (e.g. "Narrow bridge on B3400"),
        # otherwise fall back to a lat/lon string for identification.
        label = wp.get("label", f"{wp['lat']:.4f},{wp['lon']:.4f}")
        images = await fetch_street_images(
            lat=wp["lat"],
            lon=wp["lon"],
            radius_m=radius_m,
            limit=limit_per_point,
        )
        results[label] = images

    return results
