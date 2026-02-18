"""Overpass route enrichment — query OSM tags for specific way IDs.

Unlike overpass.py (which fetches by radius), this service queries
specific OSM way IDs returned by Valhalla trace_attributes to get
detailed road tags: maxheight, maxweight, maxwidth, hgv access,
surface, lanes, parking restrictions.
"""

import logging
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
CACHE_TTL_DAYS = 30

# Maximum way IDs per Overpass query (avoid timeout on large routes)
MAX_WAYS_PER_QUERY = 500


async def enrich_route_edges(
    way_ids: list[int],
) -> dict[int, dict[str, Any]]:
    """Query Overpass for detailed tags on specific OSM way IDs.

    Args:
        way_ids: List of OSM way IDs (from Valhalla trace_attributes).

    Returns:
        Dict mapping way_id → tag dict. Tags include:
        maxheight, maxweight, maxwidth, hgv, surface, lanes,
        parking:lane:left, parking:lane:right, name, highway, etc.
    """
    if not way_ids:
        return {}

    # Deduplicate
    unique_ids = list(set(way_ids))

    # Check cache first — batch cache key
    cache_key = _build_cache_key(unique_ids)
    cached = get_cached(cache_key)
    if cached:
        logger.debug("Overpass enrichment cache hit (%d ways)", len(unique_ids))
        return {int(k): v for k, v in cached.items()}

    # Query in batches if needed
    all_tags: dict[int, dict[str, Any]] = {}

    for i in range(0, len(unique_ids), MAX_WAYS_PER_QUERY):
        batch = unique_ids[i : i + MAX_WAYS_PER_QUERY]
        batch_tags = await _query_way_tags(batch)
        all_tags.update(batch_tags)

    # Cache the result (store keys as strings for JSON compat)
    set_cached(cache_key, {str(k): v for k, v in all_tags.items()}, ttl_days=CACHE_TTL_DAYS)

    return all_tags


def _build_cache_key(way_ids: list[int]) -> str:
    """Build a deterministic cache key from sorted way IDs."""
    import hashlib
    sorted_ids = sorted(way_ids)
    id_str = ",".join(str(wid) for wid in sorted_ids)
    key_hash = hashlib.sha256(id_str.encode()).hexdigest()[:16]
    return f"overpass:enrich:{key_hash}"


async def _query_way_tags(way_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Execute a single Overpass query for way tags."""
    id_list = ",".join(str(wid) for wid in way_ids)
    query = f"""
    [out:json][timeout:30];
    way(id:{id_list});
    out tags;
    """

    if not quota_manager.check("overpass"):
        logger.warning("Overpass API quota reached, skipping enrichment for %d ways", len(way_ids))
        return {}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(OVERPASS_URL, data={"data": query})
            resp.raise_for_status()
            data = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning("Overpass enrichment unavailable: %s", e)
        return {}
    except httpx.HTTPStatusError as e:
        logger.warning("Overpass enrichment error %d", e.response.status_code)
        return {}

    result: dict[int, dict[str, Any]] = {}
    for element in data.get("elements", []):
        if element.get("type") == "way":
            way_id = element["id"]
            tags = element.get("tags", {})
            result[way_id] = _extract_relevant_tags(tags)

    return result


def _extract_relevant_tags(tags: dict[str, str]) -> dict[str, Any]:
    """Extract constraint-relevant tags from raw OSM tags."""
    result: dict[str, Any] = {}

    # Physical restrictions
    if "maxheight" in tags:
        result["maxheight"] = _parse_metric(tags["maxheight"])
        result["maxheight_raw"] = tags["maxheight"]
    if "maxweight" in tags:
        result["maxweight"] = _parse_metric(tags["maxweight"])
        result["maxweight_raw"] = tags["maxweight"]
    if "maxwidth" in tags:
        result["maxwidth"] = _parse_metric(tags["maxwidth"])
        result["maxwidth_raw"] = tags["maxwidth"]
    if "maxlength" in tags:
        result["maxlength"] = _parse_metric(tags["maxlength"])
    if "maxspeed" in tags:
        result["maxspeed"] = tags["maxspeed"]

    # Access restrictions
    for key in ("hgv", "motor_vehicle", "access", "vehicle"):
        if key in tags:
            result[key] = tags[key]

    # Road properties
    for key in ("highway", "name", "surface", "lanes", "width", "oneway"):
        if key in tags:
            result[key] = tags[key]

    # Parking (affects effective road width)
    for key in tags:
        if key.startswith("parking:lane"):
            result[key] = tags[key]

    # Bridge/tunnel info
    for key in ("bridge", "tunnel", "layer"):
        if key in tags:
            result[key] = tags[key]

    return result


def _parse_metric(value: str) -> float | None:
    """Parse an OSM metric value (e.g., '4.5', '4.5 m', '4.5m', '15 t').

    Returns float or None if parsing fails.
    """
    try:
        # Strip common suffixes
        cleaned = value.strip().lower()
        for suffix in ("m", "t", "kg", "metres", "meters", "tonnes", "tons"):
            cleaned = cleaned.removesuffix(suffix).strip()
        return float(cleaned)
    except (ValueError, AttributeError):
        return None
