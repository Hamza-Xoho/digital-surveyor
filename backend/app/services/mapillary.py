"""Mapillary integration — fetch street-level imagery near locations.

Uses the Mapillary API v4 to find images within a radius of given coordinates.
Returns image metadata and URLs for embedding in reports and UI.
"""

import logging
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.core.config import settings
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

MAPILLARY_API_URL = "https://graph.mapillary.com"
CACHE_PREFIX = "mapillary"
CACHE_TTL_DAYS = 30
DEFAULT_RADIUS_M = 50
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
    if not settings.MAPILLARY_TOKEN:
        logger.debug("MAPILLARY_TOKEN not configured, skipping image fetch")
        return []

    # Check cache
    cache_key = f"{CACHE_PREFIX}:{lat:.6f},{lon:.6f}:{radius_m}:{limit}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    if not quota_manager.check("mapillary"):
        logger.warning("Mapillary API quota reached, skipping image fetch")
        return []

    # Build bbox from radius
    # Approximate: 1 degree lat ≈ 111km, 1 degree lon ≈ 111km * cos(lat)
    import math

    lat_offset = radius_m / 111_000
    lon_offset = radius_m / (111_000 * max(math.cos(math.radians(lat)), 0.01))
    bbox = f"{lon - lon_offset},{lat - lat_offset},{lon + lon_offset},{lat + lat_offset}"

    params = {
        "access_token": settings.MAPILLARY_TOKEN,
        "fields": "id,thumb_1024_url,thumb_256_url,captured_at,compass_angle,geometry,is_pano",
        "bbox": bbox,
        "limit": limit,
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{MAPILLARY_API_URL}/images", params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        logger.warning("Mapillary API request failed for (%s, %s)", lat, lon)
        return []

    images = []
    for feature in data.get("data", []):
        geom = feature.get("geometry", {})
        coords = geom.get("coordinates", [0, 0]) if geom else [0, 0]

        images.append({
            "id": feature.get("id"),
            "thumb_url": feature.get("thumb_256_url", ""),
            "original_url": feature.get("thumb_1024_url", ""),
            "captured_at": feature.get("captured_at"),
            "compass_angle": feature.get("compass_angle"),
            "lat": coords[1] if len(coords) > 1 else lat,
            "lon": coords[0] if coords else lon,
            "is_pano": feature.get("is_pano", False),
        })

    # Cache result
    set_cached(cache_key, images, ttl_days=CACHE_TTL_DAYS)

    return images


async def fetch_images_for_route(
    waypoints: list[dict[str, Any]],
    radius_m: int = DEFAULT_RADIUS_M,
    limit_per_point: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch street-level images for each waypoint in a route.

    Args:
        waypoints: List of waypoint dicts with lat/lon keys.
        radius_m: Search radius per waypoint.
        limit_per_point: Max images per waypoint.

    Returns:
        Dict mapping waypoint label → list of image dicts.
    """
    results: dict[str, list[dict[str, Any]]] = {}

    for wp in waypoints:
        label = wp.get("label", f"{wp['lat']:.4f},{wp['lon']:.4f}")
        images = await fetch_street_images(
            lat=wp["lat"],
            lon=wp["lon"],
            radius_m=radius_m,
            limit=limit_per_point,
        )
        results[label] = images

    return results
