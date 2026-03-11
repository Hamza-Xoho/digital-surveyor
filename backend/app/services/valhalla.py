# ===========================================================================
# BIG PICTURE
# ===========================================================================
# This module is the **Valhalla routing engine client** -- the component that
# talks to a self-hosted Valhalla server (running in Docker alongside the
# rest of the stack) to compute truck-legal routes across the UK road network.
#
# WHY THIS EXISTS:
#   The Digital Surveyor needs to answer: "Can a specific truck physically
#   reach a destination via legal roads?"  Consumer mapping services (Google
#   Maps, etc.) only plan car routes.  Valhalla is an open-source routing
#   engine that supports a "truck" costing model -- it can avoid roads with
#   height restrictions (low bridges), weight limits, width restrictions, and
#   HGV (Heavy Goods Vehicle) bans, given the truck's physical dimensions.
#
# WHAT THIS MODULE DOES (two main operations):
#   1. compute_truck_route()  -- Given a list of waypoints and a vehicle
#      profile (height, width, length, weight), ask Valhalla for a legal
#      truck route.  Returns per-leg distances, durations, shapes, and
#      turn-by-turn maneuvers.
#   2. trace_route_attributes() -- Given an already-computed route shape
#      (encoded polyline), ask Valhalla to "map-match" it back onto the
#      road network and return per-edge attributes: OSM way IDs, road class,
#      speed limits, surface type, and lane counts.  This is the bridge
#      between a geometric route and the OSM metadata that the constraint
#      scanner (Phase 2) inspects to flag potential access problems.
#
# CACHING:
#   Route computations are expensive (network round-trip to Valhalla,
#   potentially hundreds of ms).  Results are cached for 7 days in the
#   GeoCache (PostgreSQL-backed) using a SHA-256 hash of waypoints + vehicle
#   dimensions as the cache key.  Identical route requests within the TTL
#   are served from cache without hitting Valhalla.
#
# DATA FLOW IN THE PIPELINE:
#   assessment request
#     --> compute_truck_route(waypoints, vehicle)
#       --> Valhalla /route  (returns encoded polyline + legs)
#     --> trace_route_attributes(encoded_shape)
#       --> Valhalla /trace_attributes  (returns per-edge OSM attributes)
#     --> constraint scanner uses edge attributes to flag issues
# ===========================================================================

"""Valhalla routing engine client for truck route planning."""

import hashlib
import json
import logging
from typing import Any

import httpx

from app.core.config import settings
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

# Route results are cached for 7 days.  This is long enough to avoid
# redundant Valhalla calls during iterative assessment workflows, but
# short enough that OSM data updates (road closures, new restrictions)
# eventually propagate through.
CACHE_TTL_DAYS = 7


def decode_polyline(encoded: str, precision: int = 6) -> list[tuple[float, float]]:
    """Decode a Valhalla encoded polyline string into (lat, lon) tuples.

    Valhalla uses precision=6 by default (unlike Google's precision=5).
    """
    # -------------------------------------------------------------------
    # WHAT IS AN ENCODED POLYLINE?
    # A compact ASCII string that represents a sequence of lat/lon points.
    # Instead of transmitting raw floats for every coordinate, the encoder
    # stores *deltas* between successive points, then packs each delta
    # into variable-length chunks of 5 bits per character (offset by 63
    # to keep everything in the printable ASCII range).
    #
    # WHY precision=6?
    # Google's original polyline encoding uses 5 decimal places (~1.1 m
    # accuracy).  Valhalla uses 6 decimal places (~0.11 m accuracy) for
    # better fidelity when snapping to road geometry.  The precision
    # parameter controls the inverse scaling factor applied after decoding.
    # -------------------------------------------------------------------

    # inv is the scaling factor: for precision=6, inv = 0.000001
    # Each decoded integer is multiplied by this to recover the float
    # lat/lon value.
    inv = 1.0 / (10**precision)

    decoded = []

    # previous holds the running cumulative [lat, lon] values.
    # The encoding stores deltas, so we accumulate them to get absolutes.
    previous = [0, 0]

    # i is our cursor into the encoded string.
    i = 0

    while i < len(encoded):
        # Each point has two dimensions: latitude (dim=0) and longitude (dim=1).
        for dim in range(2):
            shift = 0
            result = 0

            # Read a variable-length integer from the encoded string.
            # Each character contributes 5 bits.  If the 6th bit (0x20) is
            # set, there are more characters to read for this value.
            while True:
                # Subtract 63 to undo the ASCII offset applied during encoding.
                char_code = ord(encoded[i]) - 63
                i += 1

                # Mask out the continuation bit (0x20) and OR the remaining
                # 5 bits into the result at the current shift position.
                result |= (char_code & 0x1F) << shift
                shift += 5

                # If the continuation bit is NOT set, this is the last chunk.
                if char_code < 0x20:
                    break

            # The least significant bit is a sign flag.
            # If it is 1, the value is negative (bitwise NOT to invert).
            if result & 1:
                result = ~result

            # Arithmetic right-shift by 1 to remove the sign bit,
            # giving us the actual delta value.
            result >>= 1

            # Accumulate the delta onto the running total for this dimension.
            previous[dim] += result

        # Convert the accumulated integer values to float coordinates
        # by applying the inverse precision factor, and store as (lat, lon).
        decoded.append((previous[0] * inv, previous[1] * inv))

    return decoded


def _build_truck_costing(vehicle: dict) -> dict:
    """Build Valhalla truck costing options from a vehicle profile dict.

    WHY THIS EXISTS:
    Valhalla's "truck" costing model accepts physical dimensions of the
    vehicle so it can avoid roads where the truck would not legally fit.
    For example, if the truck is 4.2 m tall, Valhalla avoids any road
    segment that passes under a bridge with less than 4.2 m clearance.

    The vehicle profile dict comes from vehicles.json (our catalogue of
    truck types) and uses SI units with explicit suffixes (height_m,
    weight_kg).  Valhalla expects slightly different keys and units
    (weight in metric tonnes, not kg), so this function translates.
    """
    costing_options: dict[str, Any] = {}

    # Height in metres -- avoids roads with low bridges / height barriers
    if "height_m" in vehicle:
        costing_options["height"] = vehicle["height_m"]

    # Width in metres -- avoids narrow roads / width restrictions
    if "width_m" in vehicle:
        costing_options["width"] = vehicle["width_m"]

    # Length in metres -- avoids tight turns / length-restricted roads
    if "length_m" in vehicle:
        costing_options["length"] = vehicle["length_m"]

    # Gross vehicle weight -- avoids roads with weight limits.
    # Our vehicle profiles store weight in kilograms, but Valhalla
    # expects weight in metric tonnes (1 tonne = 1000 kg).
    if "weight_kg" in vehicle:
        # Valhalla expects weight in metric tons
        costing_options["weight"] = vehicle["weight_kg"] / 1000.0

    # Axle weight -- some bridges/roads have per-axle weight limits
    # separate from gross vehicle weight.  Same kg-to-tonnes conversion.
    if "axle_weight_kg" in vehicle:
        costing_options["axle_load"] = vehicle["axle_weight_kg"] / 1000.0

    return costing_options


def _build_cache_key(waypoints: list[dict], vehicle: dict) -> str:
    """Build a deterministic cache key for a route request.

    WHY THIS EXISTS:
    We want to avoid calling Valhalla repeatedly for the exact same
    route + vehicle combination.  The cache key must be:
      - Deterministic: same inputs always produce the same key.
      - Unique:  different inputs produce different keys.

    We achieve this by JSON-serialising the waypoints and vehicle
    dimensions with sorted keys (for determinism), then taking the
    first 16 hex chars of a SHA-256 hash.  16 hex chars = 64 bits,
    giving a collision probability of ~1 in 10^18 for practical use.
    """
    # Include only the fields that affect the route.  If two vehicles
    # have the same dimensions, they will get the same cached route
    # even if they differ in name or other metadata -- which is correct.
    key_data = {
        "waypoints": [(w["lat"], w["lon"]) for w in waypoints],
        "vehicle": {
            k: vehicle.get(k)
            for k in ["height_m", "width_m", "length_m", "weight_kg"]
        },
    }

    # sort_keys=True ensures the JSON is deterministic regardless of
    # dict insertion order.
    key_str = json.dumps(key_data, sort_keys=True)

    # Truncate to 16 hex chars to keep cache keys short but unique enough.
    key_hash = hashlib.sha256(key_str.encode()).hexdigest()[:16]

    # Prefix with "valhalla:route:" for namespacing within the GeoCache,
    # so we can distinguish route cache entries from other cached data.
    return f"valhalla:route:{key_hash}"


async def compute_truck_route(
    waypoints: list[dict],
    vehicle: dict,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Compute a truck route via Valhalla.

    Args:
        waypoints: List of dicts with 'lat' and 'lon' keys (minimum 2).
        vehicle: Vehicle profile dict from vehicles.json.
        use_cache: Whether to check/store results in GeoCache.

    Returns:
        Dict with 'legs', 'summary', 'shape' (encoded polyline), and raw 'trip' data.
        On failure, returns dict with 'error' key.
    """
    # ---------------------------------------------------------------
    # WHY THIS FUNCTION EXISTS:
    # This is the primary entry point for route planning.  Given a
    # sequence of waypoints (e.g., depot -> pickup -> delivery site)
    # and the truck's physical dimensions, it asks Valhalla to compute
    # the best legal route and returns a normalised result dict that
    # the rest of the pipeline can consume.
    #
    # A route with N waypoints produces N-1 "legs".  Each leg has its
    # own distance, duration, shape (encoded polyline), and maneuvers
    # (turn-by-turn instructions).
    # ---------------------------------------------------------------

    # Sanity check: a route needs at least an origin and a destination.
    if len(waypoints) < 2:
        return {"error": "At least 2 waypoints required"}

    # --- CACHE LOOKUP ---
    # Check if we've already computed this exact route recently.
    # This avoids redundant Valhalla calls when the user re-runs an
    # assessment or when multiple assessments share the same route.
    if use_cache:
        cache_key = _build_cache_key(waypoints, vehicle)
        cached = get_cached(cache_key)
        if cached:
            logger.debug("Valhalla route cache hit: %s", cache_key)
            return cached

    # --- BUILD VALHALLA REQUEST ---

    # Convert our waypoints to Valhalla's "locations" format.
    # type="break" means the route MUST pass through this exact point
    # (as opposed to "through" which allows the route to pass nearby
    # without actually stopping).  We always use "break" because every
    # waypoint in our system is a meaningful stop (depot, pickup, site).
    locations = [
        {"lat": w["lat"], "lon": w["lon"], "type": "break"}
        for w in waypoints
    ]

    # Translate vehicle dimensions into Valhalla's costing option format.
    costing_options = _build_truck_costing(vehicle)

    # Assemble the full Valhalla /route request body.
    request_body = {
        # The ordered list of points the route must visit.
        "locations": locations,

        # "truck" tells Valhalla to use its HGV routing model, which
        # respects height/weight/width restrictions on the road network.
        "costing": "truck",

        # Pass the vehicle's physical dimensions so Valhalla can avoid
        # roads the truck cannot legally use (low bridges, weight-limited
        # roads, width-restricted streets, etc.).
        "costing_options": {"truck": costing_options},

        # Request distances in kilometres.  We convert to metres later
        # for internal consistency (the pipeline uses metres throughout).
        "units": "kilometers",
        "directions_options": {"units": "kilometers"},

        # "map_snap" tells Valhalla to snap the route shape to the
        # nearest road segments, producing clean road-following geometry
        # rather than straight lines between waypoints.
        "shape_match": "map_snap",
    }

    # --- CALL VALHALLA ---
    try:
        # 30-second timeout is generous; most routes compute in < 2s.
        # Longer timeouts protect against occasional slow responses
        # for very long routes or when Valhalla is under load.
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/route",
                json=request_body,
            )

        # --- HANDLE HTTP ERRORS ---
        # Valhalla returns non-200 for invalid requests (e.g., waypoint
        # in the ocean) or internal errors.  We extract the error message
        # and return it so the caller can display something useful.
        if response.status_code != 200:
            error_data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            error_msg = error_data.get("error", response.text[:200])
            logger.warning("Valhalla route error %d: %s", response.status_code, error_msg)
            return {"error": f"Valhalla routing failed: {error_msg}"}

        data = response.json()

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Valhalla container might be down or restarting.
        # Return a user-friendly error rather than crashing.
        logger.warning("Valhalla service unavailable: %s", e)
        return {"error": f"Valhalla routing service unavailable: {e}"}
    except Exception as e:
        # Catch-all for unexpected errors (malformed JSON, etc.).
        logger.exception("Unexpected error calling Valhalla")
        return {"error": f"Unexpected routing error: {e}"}

    # --- PARSE VALHALLA RESPONSE ---
    # Valhalla wraps everything under a top-level "trip" object.
    trip = data.get("trip", {})

    # "legs" is a list -- one per pair of consecutive waypoints.
    legs_data = trip.get("legs", [])

    # "summary" contains the whole-route aggregate stats (total distance,
    # total duration).
    summary = trip.get("summary", {})

    # --- NORMALISE LEGS ---
    # Transform Valhalla's leg format into our internal format.
    # Key transformation: distances come from Valhalla in km, but the
    # rest of our pipeline works in metres, so we multiply by 1000.
    legs = []
    for i, leg in enumerate(legs_data):
        leg_summary = leg.get("summary", {})

        # The encoded polyline for this specific leg's geometry.
        leg_shape = leg.get("shape", "")

        legs.append({
            "leg_index": i,
            "distance_m": leg_summary.get("length", 0) * 1000,  # km → m
            "duration_s": leg_summary.get("time", 0),
            "shape": leg_shape,
            # Maneuvers are turn-by-turn instructions (e.g., "Turn left
            # onto A404").  Passed through as-is for the frontend to render.
            "maneuvers": leg.get("maneuvers", []),
        })

    # --- BUILD RESULT ---
    # Assemble the normalised result dict that the pipeline consumes.
    result = {
        "legs": legs,
        "summary": {
            # Aggregate stats across all legs, converted to metres.
            "total_distance_m": summary.get("length", 0) * 1000,
            "total_duration_s": summary.get("time", 0),
        },
        # The full route shape as a single encoded polyline (all legs
        # combined).  Used by trace_route_attributes() to map-match
        # the route and by the frontend to draw the route on the map.
        "shape": trip.get("shape", ""),
        # Explicit units marker so consumers know what they're getting.
        "units": "metric",
    }

    # --- CACHE STORE ---
    # Store the result in GeoCache so identical future requests skip
    # the Valhalla call entirely.
    if use_cache:
        set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)

    return result


async def trace_route_attributes(
    encoded_shape: str,
    costing: str = "truck",
    costing_options: dict | None = None,
) -> list[dict]:
    """Call Valhalla trace_attributes to get per-edge road attributes.

    Returns a list of edge dicts with way_id, road_class, names, speed_limit, etc.
    This is the foundation for Phase 2 constraint scanning.
    """
    # -------------------------------------------------------------------
    # WHY THIS FUNCTION EXISTS:
    # After compute_truck_route() gives us a route shape, we need to
    # know *which specific road segments* (edges) that route follows and
    # what their properties are.  Valhalla's /trace_attributes endpoint
    # performs "map-matching": given a polyline, it identifies the
    # corresponding edges in the road graph and returns per-edge
    # attributes sourced from OpenStreetMap data.
    #
    # This is the critical bridge between "a line on a map" and "actual
    # road metadata" -- the constraint scanner in Phase 2 uses these
    # attributes (way_id, road_class, speed_limit, surface, lanes) to
    # detect potential access problems that Valhalla's routing model
    # may not fully capture (e.g., unofficial low-clearance spots,
    # seasonal restrictions, etc.).
    # -------------------------------------------------------------------

    # Build the request for Valhalla's /trace_attributes endpoint.
    request_body = {
        # The route shape to map-match, as an encoded polyline (precision=6).
        "encoded_polyline": encoded_shape,

        # Use the same costing model (truck) so the map-matching respects
        # the same routing constraints.  This ensures the matched edges
        # are consistent with what the route planner would have chosen.
        "costing": costing,

        # "map_snap" tells Valhalla to snap the shape to the nearest
        # road edges, which is what we want since the shape already
        # comes from a routed path.
        "shape_match": "map_snap",

        # We explicitly request only the attributes we need.  The
        # "include" action means "return ONLY these attributes" (as
        # opposed to "exclude" which returns everything except listed).
        "filters": {
            "attributes": [
                # The OpenStreetMap way ID -- used to cross-reference
                # with the Overpass API for additional tag data.
                "edge.way_id",

                # Road classification (motorway, primary, residential, etc.)
                # Used to determine if the route uses appropriate road types.
                "edge.road_class",

                # Street names for display and reporting.
                "edge.names",

                # Posted speed limit in km/h.  Useful for ETA accuracy
                # and for flagging unusually low limits (might indicate
                # a narrow or restricted road).
                "edge.speed_limit",

                # Edge length in km.  Used to calculate how much of the
                # route follows each road class / surface type.
                "edge.length",

                # Road surface (paved, gravel, dirt, etc.).  Important for
                # truck access -- some unpaved roads may be impassable for
                # heavy vehicles, especially in wet conditions.
                "edge.surface",

                # Whether traffic drives on the right on this edge.
                # In the UK this is False (drive on left).  Included for
                # completeness and potential future multi-country support.
                "edge.drive_on_right",

                # Number of lanes.  Single-track roads (1 lane) may be
                # problematic for wide trucks.
                "edge.lanes",

                # The index of the matched edge in the route, used to
                # correlate edges back to the route geometry.
                "matched.edge_index",
            ],
            "action": "include",
        },
    }

    # If the caller provides costing options (e.g., vehicle dimensions),
    # include them so the map-matching uses the same constraints as the
    # original route computation.  This ensures consistency.
    if costing_options:
        request_body["costing_options"] = {costing: costing_options}

    # --- CALL VALHALLA ---
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.VALHALLA_URL}/trace_attributes",
                json=request_body,
            )

        # Non-200 means the map-matching failed (e.g., the shape doesn't
        # match any roads, or the Valhalla server had an internal error).
        # We return an empty list rather than crashing so the pipeline
        # can continue with a warning rather than a hard failure.
        if response.status_code != 200:
            logger.warning(
                "Valhalla trace_attributes error %d: %s",
                response.status_code,
                response.text[:200],
            )
            return []

        data = response.json()

        # Valhalla returns matched edges under the "edges" key.
        # Each edge dict contains the attributes we requested above.
        return data.get("edges", [])

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Valhalla might be down -- degrade gracefully.
        logger.warning("Valhalla trace_attributes unavailable: %s", e)
        return []
    except Exception:
        # Catch-all for unexpected errors.
        logger.exception("Unexpected error in trace_attributes")
        return []
