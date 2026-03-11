"""Overpass route enrichment — query OSM tags for specific way IDs.

BIG PICTURE:
This module is part of the route planning pipeline (used by route_pipeline.py).
When the system plans a vehicle route, it needs to know about physical constraints
along each leg — low bridges, weight-restricted roads, narrow lanes, etc.

The pipeline flow is:
  1. A route polyline is generated (e.g. from an origin to a destination).
  2. Valhalla's trace_attributes API maps that polyline back to the actual
     OpenStreetMap (OSM) way IDs that the route traverses.
  3. THIS MODULE takes those way IDs and queries the Overpass API to fetch
     the detailed tags (metadata) for each road segment.
  4. Downstream code inspects those tags to flag constraints that would
     prevent or hinder a large/heavy vehicle from using the route.

Unlike overpass.py (which fetches features within a geographic radius),
this service queries SPECIFIC OSM way IDs. This is a targeted enrichment
step: we already know which roads the route uses, we just need their
physical attributes.

Key tags of interest:
  - maxheight: height restrictions (e.g. low bridges, tunnels)
  - maxweight: weight limits on roads or bridges
  - maxwidth: width restrictions
  - hgv: heavy goods vehicle access rules ("no", "destination", etc.)
  - surface: road surface type (asphalt, gravel, unpaved, etc.)
  - parking:lane:*: on-street parking tags that affect effective road width
    (parked cars narrow the usable carriageway for large vehicles)
"""

import logging
from typing import Any

# httpx is the async HTTP client used throughout the backend (replaces requests
# for async-compatible code in FastAPI services).
import httpx

# quota_manager enforces daily/hourly rate limits on external API calls to
# prevent hitting third-party usage caps (Overpass, Valhalla, etc.)
from app.core.api_quotas import quota_manager

# get_cached / set_cached provide a simple key-value cache layer (backed by
# the database or in-memory store) to avoid redundant Overpass calls for
# routes that have already been enriched.
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

# The public Overpass API endpoint. Overpass is a read-only API for querying
# OpenStreetMap data using a custom query language (Overpass QL).
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# OSM road data rarely changes, so we can cache enrichment results for a long time.
# 30 days strikes a balance between freshness and avoiding redundant API calls.
CACHE_TTL_DAYS = 30

# Maximum number of way IDs to include in a single Overpass query.
# Long routes can traverse hundreds or thousands of OSM ways. Sending all of
# them in one query can cause the Overpass server to time out (it has a 30-second
# default limit). Batching into chunks of 500 keeps each request well within
# the timeout window.
MAX_WAYS_PER_QUERY = 500


async def enrich_route_edges(
    way_ids: list[int],
) -> dict[int, dict[str, Any]]:
    """Query Overpass for detailed tags on specific OSM way IDs.

    BIG PICTURE:
    This is the main entry point called by route_pipeline.py after Valhalla
    has identified which OSM ways a planned route traverses. The returned
    tag dictionaries are scanned downstream to detect constraints (low
    bridges, weight limits, narrow roads, etc.) that might block or
    impede the survey vehicle.

    Args:
        way_ids: List of OSM way IDs (from Valhalla trace_attributes).
                 These are integer IDs that uniquely identify road segments
                 in the OpenStreetMap database.

    Returns:
        Dict mapping way_id -> tag dict. Tags include:
        maxheight, maxweight, maxwidth, hgv, surface, lanes,
        parking:lane:left, parking:lane:right, name, highway, etc.
        Only tags that are present on the OSM way are included; missing
        tags are simply absent from the dict (not set to None).
    """
    # Early return for empty input — nothing to enrich if Valhalla returned
    # no way IDs (e.g. a very short route or a geocoding-only request).
    if not way_ids:
        return {}

    # Deduplicate way IDs because Valhalla may return the same way ID
    # multiple times if the route doubles back on itself or if adjacent
    # edges share the same underlying OSM way.
    unique_ids = list(set(way_ids))

    # Check cache first — we use a single cache key for the entire set of
    # way IDs so that repeating the same route (or a route with the same
    # road segments) doesn't re-query Overpass.
    cache_key = _build_cache_key(unique_ids)
    cached = get_cached(cache_key)
    if cached:
        logger.debug("Overpass enrichment cache hit (%d ways)", len(unique_ids))
        # Cache stores keys as strings (JSON doesn't support integer keys),
        # so we convert them back to int for a consistent return type.
        return {int(k): v for k, v in cached.items()}

    # Accumulator for tag results across all batches.
    all_tags: dict[int, dict[str, Any]] = {}

    # Process way IDs in batches of MAX_WAYS_PER_QUERY to avoid Overpass
    # API timeouts. Each batch is an independent Overpass request.
    for i in range(0, len(unique_ids), MAX_WAYS_PER_QUERY):
        batch = unique_ids[i : i + MAX_WAYS_PER_QUERY]
        batch_tags = await _query_way_tags(batch)
        # Merge batch results into the overall accumulator.
        all_tags.update(batch_tags)

    # Cache the combined result. JSON requires string keys, so we convert
    # integer way IDs to strings before caching. They get converted back
    # to int on cache retrieval (see above).
    set_cached(cache_key, {str(k): v for k, v in all_tags.items()}, ttl_days=CACHE_TTL_DAYS)

    return all_tags


def _build_cache_key(way_ids: list[int]) -> str:
    """Build a deterministic cache key from sorted way IDs.

    BIG PICTURE:
    We need a cache key that uniquely identifies a set of way IDs regardless
    of the order they were returned by Valhalla. The full comma-separated
    list of IDs could be thousands of characters long (imagine a route with
    800 way IDs), which would be unwieldy as a cache key. Instead, we hash
    the sorted list with SHA-256 and take the first 16 hex characters,
    giving us a short, collision-resistant key.

    Sorting ensures that the same set of way IDs always produces the same
    hash, regardless of the order Valhalla returned them.
    """
    import hashlib

    # Sort to ensure deterministic ordering — {1,3,2} and {3,1,2} must
    # produce the same cache key since they represent the same set of ways.
    sorted_ids = sorted(way_ids)

    # Join into a comma-separated string for hashing.
    id_str = ",".join(str(wid) for wid in sorted_ids)

    # SHA-256 produces a 64-char hex digest; we only need the first 16 chars
    # for practical uniqueness (64 bits = ~1.8e19 possible values).
    key_hash = hashlib.sha256(id_str.encode()).hexdigest()[:16]

    # Prefix with "overpass:enrich:" so this cache namespace is clearly
    # distinguishable from other cached data (e.g. "overpass:radius:...").
    return f"overpass:enrich:{key_hash}"


async def _query_way_tags(way_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Execute a single Overpass query for way tags.

    BIG PICTURE:
    This constructs and sends an Overpass QL query that fetches all tags
    for the given way IDs. The Overpass QL language is specific to the
    OpenStreetMap ecosystem — it's the standard way to query OSM data
    without downloading the entire planet file.

    The query uses "out tags;" which means "return only the tags, not the
    full geometry (node coordinates)." This keeps the response small and fast
    since we only care about metadata like maxheight, surface, etc.
    """
    # Build a comma-separated list of way IDs for the Overpass QL "id:" filter.
    # Example: "way(id:12345,67890,11111);" selects those specific ways.
    id_list = ",".join(str(wid) for wid in way_ids)

    # Overpass QL query:
    #   [out:json]    — return results as JSON (not XML, which is the default)
    #   [timeout:30]  — server-side timeout to prevent runaway queries
    #   way(id:...)   — select ways by their OSM IDs
    #   out tags;     — output only the tags (no geometry), keeping response small
    query = f"""
    [out:json][timeout:30];
    way(id:{id_list});
    out tags;
    """

    # Check API quota before making the request. The quota_manager tracks
    # how many Overpass calls we've made recently to stay within rate limits
    # imposed by the public Overpass API (or our own self-imposed limits).
    if not quota_manager.check("overpass"):
        logger.warning("Overpass API quota reached, skipping enrichment for %d ways", len(way_ids))
        # Return empty rather than raising — the pipeline can continue without
        # enrichment data; it just won't detect constraints on these ways.
        return {}

    try:
        # Use an async HTTP client with a 30-second timeout matching the
        # Overpass server-side timeout. The query is sent as POST form data
        # (the "data" field), which is the standard way to call the Overpass API.
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(OVERPASS_URL, data={"data": query})
            # Raise an exception for 4xx/5xx HTTP status codes.
            resp.raise_for_status()
            # Parse the JSON response body.
            data = resp.json()
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Network-level failures (DNS resolution, TCP connect, read timeout).
        # Log and return empty — enrichment is non-critical and the pipeline
        # should degrade gracefully rather than crash.
        logger.warning("Overpass enrichment unavailable: %s", e)
        return {}
    except httpx.HTTPStatusError as e:
        # HTTP errors (429 Too Many Requests, 500 Internal Server Error, etc.)
        # The Overpass API returns 429 when rate-limited and 504 on timeout.
        logger.warning("Overpass enrichment error %d", e.response.status_code)
        return {}

    # Parse the Overpass JSON response. The "elements" array contains one
    # object per matched OSM element, each with "type", "id", and "tags".
    result: dict[int, dict[str, Any]] = {}
    for element in data.get("elements", []):
        # Filter to only "way" elements (the query should only return ways,
        # but defensive filtering is good practice with external APIs).
        if element.get("type") == "way":
            way_id = element["id"]
            tags = element.get("tags", {})
            # Extract only the tags relevant to vehicle constraint detection,
            # discarding unrelated OSM metadata (e.g. "source", "created_by").
            result[way_id] = _extract_relevant_tags(tags)

    return result


def _extract_relevant_tags(tags: dict[str, str]) -> dict[str, Any]:
    """Extract constraint-relevant tags from raw OSM tags.

    BIG PICTURE:
    OSM ways can have dozens of tags (name, source, tiger:cfcc, etc.), but
    only a subset matter for vehicle access assessment. This function acts
    as a filter, keeping only the tags that downstream constraint-checking
    code cares about. This reduces memory usage and makes the cached data
    more compact.

    The tags are organized into categories:
      1. Physical restrictions: height/weight/width limits (hard blockers)
      2. Access restrictions: HGV/vehicle access rules (legal blockers)
      3. Road properties: surface, lanes, width (soft constraints)
      4. Parking: on-street parking narrows effective road width
      5. Bridge/tunnel: structural context for restrictions
    """
    result: dict[str, Any] = {}

    # --- Physical restrictions ---
    # These represent hard physical limits on a road (e.g. a bridge with
    # a 4.5m height clearance). Values are parsed from strings like "4.5m"
    # into floats for numeric comparison against the survey vehicle's dimensions.
    # We keep both the parsed float ("maxheight") and the raw string
    # ("maxheight_raw") so the UI can display the original OSM value.
    if "maxheight" in tags:
        # Parse the height limit (e.g. "4.5", "4.5 m", "14'6\"") into a float.
        result["maxheight"] = _parse_metric(tags["maxheight"])
        # Preserve the original string for display purposes and debugging.
        result["maxheight_raw"] = tags["maxheight"]
    if "maxweight" in tags:
        # Parse the weight limit (e.g. "7.5", "7.5t", "7.5 tonnes") into a float.
        result["maxweight"] = _parse_metric(tags["maxweight"])
        result["maxweight_raw"] = tags["maxweight"]
    if "maxwidth" in tags:
        # Parse the width limit into a float.
        result["maxwidth"] = _parse_metric(tags["maxwidth"])
        result["maxwidth_raw"] = tags["maxwidth"]
    if "maxlength" in tags:
        # Length restrictions are less common but relevant for articulated vehicles.
        result["maxlength"] = _parse_metric(tags["maxlength"])
    if "maxspeed" in tags:
        # Speed limits are kept as raw strings because they can include units
        # and special values like "national" or "walk".
        result["maxspeed"] = tags["maxspeed"]

    # --- Access restrictions ---
    # These are legal/regulatory tags that control which vehicle types can
    # use the road. "hgv=no" means heavy goods vehicles are prohibited.
    # "hgv=destination" means HGVs can only use the road if their destination
    # is on it. These are checked against the survey vehicle's classification.
    for key in ("hgv", "motor_vehicle", "access", "vehicle"):
        if key in tags:
            result[key] = tags[key]

    # --- Road properties ---
    # These describe the road's physical characteristics:
    #   highway: road classification (motorway, primary, residential, etc.)
    #   name: street name for display in the UI
    #   surface: pavement type (asphalt, gravel, unpaved) — affects suitability
    #   lanes: number of traffic lanes — relates to road capacity/width
    #   width: explicit road width in metres (rarely tagged but very useful)
    #   oneway: "yes" if traffic flows in one direction only
    for key in ("highway", "name", "surface", "lanes", "width", "oneway"):
        if key in tags:
            result[key] = tags[key]

    # --- Parking tags ---
    # On-street parking significantly reduces the effective width of a road.
    # OSM uses tags like "parking:lane:left=parallel" or "parking:lane:right=no"
    # to indicate whether cars are parked along the sides. Downstream logic
    # can use these to estimate the actual drivable width: for example, a
    # 7m-wide road with parking on both sides might only have ~4m of usable
    # carriageway — too narrow for a large survey vehicle.
    for key in tags:
        if key.startswith("parking:lane"):
            result[key] = tags[key]

    # --- Bridge/tunnel info ---
    # Bridges and tunnels are the most common locations for height and weight
    # restrictions. Capturing these tags helps the UI show context alongside
    # any constraints (e.g. "maxheight=4.5m on bridge" vs just "maxheight=4.5m").
    # "layer" indicates vertical stacking of roads (e.g. a bridge over a river).
    for key in ("bridge", "tunnel", "layer"):
        if key in tags:
            result[key] = tags[key]

    return result


def _parse_metric(value: str) -> float | None:
    """Parse an OSM metric value (e.g., '4.5', '4.5 m', '4.5m', '15 t').

    BIG PICTURE:
    OSM is crowd-sourced, so contributors enter metric values in many different
    formats. A bridge height might be tagged as "4.5", "4.5m", "4.5 m",
    "4.5 metres", or even "4.5 meters". This function normalises all those
    variants into a plain float (4.5) so downstream code can do numeric
    comparisons against the survey vehicle's dimensions (e.g. vehicle height
    of 3.8m vs bridge clearance of 4.5m).

    Returns float or None if parsing fails (e.g. for imperial values like
    "14'6\"" or malformed entries). None signals to downstream code that
    the restriction exists but couldn't be parsed — it should still be
    flagged for manual review.
    """
    try:
        # Normalise to lowercase and strip whitespace so "4.5 M" and "4.5m"
        # are treated the same way.
        cleaned = value.strip().lower()

        # Remove known unit suffixes one at a time. removesuffix() only removes
        # the suffix if it's actually present (Python 3.9+), so this is safe
        # to call with any suffix. We strip() again after each removal to
        # handle cases like "4.5 m" where there's a space before the unit.
        for suffix in ("m", "t", "kg", "metres", "meters", "tonnes", "tons"):
            cleaned = cleaned.removesuffix(suffix).strip()

        # Convert the remaining numeric string to a float.
        # e.g. "4.5m" -> cleaned="4.5" -> float(4.5)
        return float(cleaned)
    except (ValueError, AttributeError):
        # ValueError: the string isn't a valid number after suffix removal
        #   (e.g. imperial format "14'6\"", or free-text like "below default").
        # AttributeError: value was unexpectedly not a string (defensive).
        return None
