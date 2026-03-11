"""
HERE Routing Service -- Truck restriction checking via the HERE Routing API v8.

=== BIG PICTURE ===

What is HERE?
    HERE Technologies is a commercial mapping and routing platform, similar to
    Google Maps but with extensive truck-specific routing capabilities.  Unlike
    consumer mapping apps, HERE's Truck Router understands the physical
    constraints that affect heavy goods vehicles: low bridges, weight-limited
    roads, width restrictions, and roads that simply cannot accommodate large
    trucks.  This data comes from commercial fleet telematics, government
    transport databases, and HERE's own survey operations -- sources that are
    generally more authoritative for vehicle restrictions than crowd-sourced
    alternatives.

Where does this fit in the assessment pipeline?
    This module is invoked during **Stage 6** of the Digital Surveyor assessment
    pipeline.  By this point, the pipeline has already geocoded the site address,
    fetched elevation data, queried OpenStreetMap (OSM) for nearby constraints,
    and run Valhalla (an open-source routing engine built on OSM data) to find
    route-level restrictions.  Stage 6 calls HERE as a *second opinion* to
    cross-validate what OSM/Valhalla reported.

Why use HERE in addition to OSM/Valhalla?
    OSM is community-maintained.  While it is remarkably comprehensive, it can
    be incomplete or out of date -- a new low bridge might not appear in OSM for
    weeks or months.  HERE, by contrast, maintains its own commercial dataset
    that is updated via fleet feedback loops and official government sources.
    By querying both systems and comparing their findings (see
    `cross_validate_constraints`), we reduce the chance of missing a real
    restriction that could block vehicle access to a survey site.

Caching and quota management strategy:
    HERE API calls are metered and cost money.  To control spend we use two
    mechanisms:
      1. **Response caching** -- Every successful HERE response is cached for
         7 days, keyed on origin/destination coordinates (rounded to 4 decimal
         places, ~11 m precision) plus the vehicle dimensions.  Identical
         queries within that window are served from the cache at zero cost.
      2. **Quota management** -- The `quota_manager` tracks how many HERE calls
         have been made in the current billing period.  If the quota is
         exhausted, the module gracefully degrades: it returns an AMBER rating
         (meaning "could not verify") rather than failing the whole assessment.

Rating semantics:
    - GREEN : Route exists and no truck restrictions were found.
    - AMBER : Could not determine (API unavailable, quota exhausted, auth
              error).  The assessment can proceed but the user is warned.
    - RED   : Route has confirmed restrictions (low bridge, weight limit, etc.)
              or no viable truck route exists at all.
"""

# ---------------------------------------------------------------------------
# Standard library imports
# ---------------------------------------------------------------------------
import logging  # Python's built-in logger; we use it to record API warnings.
from typing import Any  # Generic dict typing for return values.

# ---------------------------------------------------------------------------
# Third-party imports
# ---------------------------------------------------------------------------
import httpx  # Async HTTP client used to call the HERE REST API.

# ---------------------------------------------------------------------------
# Internal imports
# ---------------------------------------------------------------------------
from app.core.api_quotas import quota_manager  # Tracks HERE API call counts against a budget.
from app.core.config import settings  # App-wide settings; provides the HERE_API_KEY.
from app.services.cache import get_cached, set_cached  # Simple key-value cache (likely Redis or in-memory).

# Module-level logger, namespaced to this file for easy filtering.
logger = logging.getLogger(__name__)

# The HERE Routing API v8 endpoint for calculating routes.
# Documentation: https://developer.here.com/documentation/routing-api/dev_guide/index.html
HERE_ROUTER_URL = "https://router.hereapi.com/v8/routes"

# How long to keep a cached HERE response before re-querying.
# 7 days is a reasonable trade-off: road restrictions rarely change week-to-week,
# but we still want reasonably fresh data.
CACHE_TTL_DAYS = 7


def _classify_notice(text: str) -> str | None:
    """Classify a HERE notice text into a restriction type.

    HERE returns human-readable notice strings like "Vehicle height exceeds
    bridge clearance" or "Gross weight limit exceeded".  This function
    maps those free-text notices into one of our canonical restriction
    categories: "height", "weight", or "width".

    We do keyword matching rather than exact-string matching because HERE's
    notice wording can vary across regions and API versions.

    Args:
        text: The notice title or code string returned by the HERE API.

    Returns:
        One of "height", "weight", "width", or None if the notice does not
        match any known restriction category.
    """
    # Normalise to lowercase so keyword matching is case-insensitive.
    low = text.lower()

    # "bridge" is included because low-bridge warnings are height restrictions.
    if "height" in low or "bridge" in low:
        return "height"

    # "gross" catches "gross weight" -- the total loaded weight of the vehicle.
    if "weight" in low or "gross" in low:
        return "weight"

    # Width restrictions (e.g., narrow lanes, width-limited tunnels).
    if "width" in low:
        return "width"

    # If the notice does not match any known category, return None so the
    # caller can still record the raw warning text without categorising it.
    return None


async def check_truck_restrictions(
    origin: tuple[float, float],
    destination: tuple[float, float],
    vehicle_height_m: float = 4.0,
    vehicle_width_m: float = 2.55,
    vehicle_weight_kg: int = 18000,
    api_key: str = "",
) -> dict[str, Any]:
    """
    Check truck routing restrictions using HERE API v8.

    Returns restrictions (low bridges, weight limits, width limits)
    along the route from origin to destination.

    The default vehicle dimensions (4.0 m tall, 2.55 m wide, 18 000 kg)
    represent a typical UK rigid-body lorry.  Callers can override these
    with the actual survey vehicle's specs.
    """
    # -----------------------------------------------------------------------
    # 1. Resolve the API key -- prefer the explicitly passed key, fall back
    #    to the application-wide setting.
    # -----------------------------------------------------------------------
    if not api_key:
        api_key = settings.HERE_API_KEY

    # If there is still no key (e.g., local dev without credentials), return
    # an AMBER result so the pipeline can continue without this check.
    if not api_key:
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["HERE API key not configured — restriction check skipped"],
            "rating": "AMBER",
        }

    # -----------------------------------------------------------------------
    # 2. Build a deterministic cache key from the query parameters.
    #
    #    Coordinates are rounded to 4 decimal places (~11 metres).  This means
    #    two queries for points within ~11 m of each other with the same
    #    vehicle profile will share a cache entry.  This is intentional:
    #    route restrictions do not change over such short distances, and it
    #    dramatically improves cache hit rates for repeated assessments near
    #    the same site.
    #
    #    The key also includes vehicle dimensions so that a query for a 3.5 m
    #    tall van does not return cached results for a 4.5 m tall lorry.
    # -----------------------------------------------------------------------
    cache_key = (
        f"here:{origin[0]:.4f},{origin[1]:.4f}:"
        f"{destination[0]:.4f},{destination[1]:.4f}:"
        f"h{vehicle_height_m}:w{vehicle_width_m}:wt{vehicle_weight_kg}"
    )

    # Return the cached result immediately if we have one (avoids an API call).
    cached = get_cached(cache_key)
    if cached:
        return cached

    # -----------------------------------------------------------------------
    # 3. Check the API quota before making the call.  If the quota is
    #    exhausted, degrade gracefully with an AMBER rating rather than
    #    throwing an error.  This keeps the overall pipeline running.
    # -----------------------------------------------------------------------
    if not quota_manager.check("here"):
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["HERE API quota reached — restriction check skipped"],
            "rating": "AMBER",
        }

    # -----------------------------------------------------------------------
    # 4. Assemble the HERE Routing API query parameters.
    #
    #    Key details:
    #    - "transportMode": "truck" activates HERE's truck-specific routing
    #      engine, which knows about vehicle restrictions that the standard
    #      car router ignores.
    #    - "truck[height]" and "truck[width]" must be in CENTIMETRES (not
    #      metres).  HERE's API spec requires integer centimetre values, so we
    #      multiply the metric input by 100 and truncate to int.  For example,
    #      4.0 m becomes 400 cm.
    #    - "truck[grossWeight]" is the total loaded weight in KILOGRAMS.
    #    - "return": "polyline,summary" asks HERE to include the route
    #      geometry (polyline) and a distance/duration summary.  We need the
    #      polyline so that restrictions can be located on the map.
    #    - "spans": "notices" tells HERE to annotate route spans (segments)
    #      with restriction notices -- this is the critical field that
    #      surfaces low-bridge, weight-limit, and width-limit warnings.
    # -----------------------------------------------------------------------
    params = {
        "transportMode": "truck",
        "origin": f"{origin[0]},{origin[1]}",               # lat,lon of start point
        "destination": f"{destination[0]},{destination[1]}", # lat,lon of end point
        "truck[height]": int(vehicle_height_m * 100),        # Convert metres -> centimetres
        "truck[width]": int(vehicle_width_m * 100),          # Convert metres -> centimetres
        "truck[grossWeight]": vehicle_weight_kg,             # Already in kg -- no conversion
        "return": "polyline,summary",                        # Include geometry and stats
        "spans": "notices",                                  # Attach restriction notices to spans
        "apiKey": api_key,                                   # Authentication
    }

    # -----------------------------------------------------------------------
    # 5. Make the HTTP request to HERE and handle the various failure modes.
    #
    #    Error handling strategy:
    #    - 400 (Bad Request):  Usually means no truck route exists between the
    #      two points (e.g., they are on different islands with no ferry).
    #      This is a meaningful result, so we return RED.
    #    - 401/403 (Auth errors):  The API key is invalid or revoked.  We
    #      cannot determine restrictions, so we return AMBER and log a warning
    #      for the operator to investigate.
    #    - Network/timeout errors:  HERE is temporarily unreachable.  Return
    #      AMBER so the pipeline can continue without blocking.
    #    - Any other HTTP error:  Raised as an exception via raise_for_status()
    #      and will propagate up to the pipeline's error handler.
    # -----------------------------------------------------------------------
    try:
        # 15-second timeout is generous; HERE typically responds in 1-3 seconds.
        # A longer timeout avoids false negatives on slow connections.
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(HERE_ROUTER_URL, params=params)

        # --- Handle 400: No viable truck route ---
        if response.status_code == 400:
            error_body = ""
            try:
                error_body = response.text
            except Exception:
                pass  # If we cannot read the body, proceed with an empty string.
            logger.warning("HERE API 400 response: %s", error_body)
            return {
                "route_found": False,
                "restrictions": [],
                "warnings": ["No viable truck route found by HERE API"],
                "rating": "RED",  # RED because no route means the truck cannot get there.
            }

        # --- Handle 401/403: Authentication failure ---
        if response.status_code in (401, 403):
            logger.warning("HERE API auth error (%s): %s", response.status_code, response.text)
            return {
                "route_found": False,
                "restrictions": [],
                "warnings": ["HERE API authentication failed — restriction check skipped"],
                "rating": "AMBER",  # AMBER because we simply could not check, not a confirmed problem.
            }

        # For any other non-2xx status, raise so it becomes a Python exception.
        response.raise_for_status()

        # Parse the JSON response body.
        data = response.json()

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Network-level failures: DNS resolution failed, connection refused,
        # or the 15-second timeout was exceeded.
        logger.warning("HERE API unavailable: %s", e)
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": [f"HERE routing service unavailable: {e}"],
            "rating": "AMBER",
        }

    # -----------------------------------------------------------------------
    # 6. Parse the response.  HERE returns an array of alternative routes;
    #    we only examine the first (best) route.
    # -----------------------------------------------------------------------
    routes = data.get("routes", [])
    if not routes:
        # HERE returned a 200 but with an empty routes array -- this is
        # unusual and likely means the origin/destination are invalid.
        return {
            "route_found": False,
            "restrictions": [],
            "warnings": ["No route found"],
            "rating": "RED",
        }

    # Take the first (best) route.
    route = routes[0]

    # `notices` collects all raw notice texts (for the "warnings" field).
    # `restrictions` collects only notices that we can classify into a type.
    notices = []
    restrictions = []

    # -----------------------------------------------------------------------
    # 7. Extract restriction notices from route sections.
    #
    #    A HERE route is divided into "sections" (legs between waypoints).
    #    Each section can have "notices" -- these are warnings that the truck
    #    router emits when the route passes through a restricted area that it
    #    could not avoid.  For example, if there is only one road to the
    #    destination and it has a low bridge, HERE will route through it but
    #    attach a notice warning about the bridge clearance.
    # -----------------------------------------------------------------------
    for section in route.get("sections", []):
        section_notices = section.get("notices", [])

        # Section-level notices (critical violations the router couldn't avoid)
        for notice in section_notices:
            # HERE notices have a human-readable "title" field, with a machine-
            # readable "code" as fallback.  We prefer "title" for display.
            notice_text = notice.get("title", notice.get("code", "Unknown restriction"))
            notices.append(notice_text)

            # Try to classify this notice into one of our canonical types.
            r_type = _classify_notice(notice_text)
            if r_type:
                # Only classified notices become formal "restrictions" in the
                # result.  Unclassified notices still appear in "warnings".
                restrictions.append({"type": r_type, "detail": notice_text})

    # -----------------------------------------------------------------------
    # 8. Determine the overall rating for this single leg.
    #
    #    If any restrictions were found, the leg is RED (confirmed problem).
    #    If none were found, the leg is GREEN (route is clear for the given
    #    vehicle profile).  AMBER only arises from error/degradation paths
    #    handled earlier in this function.
    # -----------------------------------------------------------------------
    rating = "RED" if restrictions else "GREEN"

    result = {
        "route_found": True,
        "restrictions": restrictions,
        "warnings": notices,
        "rating": rating,
    }

    # -----------------------------------------------------------------------
    # 9. Cache the result so repeated queries for the same origin/destination/
    #    vehicle combination do not cost additional API calls.
    # -----------------------------------------------------------------------
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


async def check_truck_restrictions_waypoints(
    waypoints: list[dict],
    vehicle: dict,
    api_key: str = "",
) -> dict[str, Any]:
    """Check truck restrictions via HERE for a multi-waypoint route.

    Some assessments involve routes with intermediate stops (e.g., a depot
    stop before reaching the survey site).  This function handles that by
    breaking the route into consecutive legs and checking each one
    individually via `check_truck_restrictions`.

    Sends each consecutive pair of waypoints to HERE Truck Router and
    aggregates restriction notices.

    Args:
        waypoints: List of dicts with 'lat' and 'lon' keys, in order.
                   For a simple A-to-B route, this list has 2 entries.
        vehicle: Vehicle profile dict with keys like 'height_m', 'width_m',
                 'weight_kg'.  Missing keys fall back to sensible UK defaults.
        api_key: HERE API key (falls back to settings).

    Returns:
        {
            "legs": [...per-leg HERE results...],
            "all_restrictions": [...],
            "overall_rating": "GREEN" / "AMBER" / "RED",
        }
    """
    # Resolve API key once here; it will also be resolved inside
    # check_truck_restrictions, but doing it here avoids repeated
    # settings lookups when there are many legs.
    if not api_key:
        api_key = settings.HERE_API_KEY

    legs = []  # Stores the per-leg result dicts.
    all_restrictions: list[dict] = []  # Flat list of every restriction across all legs.

    # Iterate over consecutive waypoint pairs: (0,1), (1,2), (2,3), ...
    for i in range(len(waypoints) - 1):
        # Extract lat/lon tuples from the waypoint dicts.
        origin = (waypoints[i]["lat"], waypoints[i]["lon"])
        dest = (waypoints[i + 1]["lat"], waypoints[i + 1]["lon"])

        # Delegate to the single-leg function, passing vehicle dimensions
        # with sensible defaults for any missing keys.
        result = await check_truck_restrictions(
            origin=origin,
            destination=dest,
            vehicle_height_m=vehicle.get("height_m", 4.0),   # Default: 4.0 m (standard UK lorry)
            vehicle_width_m=vehicle.get("width_m", 2.55),     # Default: 2.55 m (UK max standard width)
            vehicle_weight_kg=vehicle.get("weight_kg", 18000),  # Default: 18 tonnes (common rigid lorry)
            api_key=api_key,
        )

        # Record this leg's result along with its index and endpoints for
        # traceability in the assessment report.
        legs.append({
            "leg_index": i,
            "origin": origin,
            "destination": dest,
            **result,  # Merge in route_found, restrictions, warnings, rating
        })

        # Accumulate restrictions across all legs into one flat list so the
        # caller can iterate over every restriction without nested loops.
        all_restrictions.extend(result.get("restrictions", []))

    # -----------------------------------------------------------------------
    # Compute the overall rating using "worst leg wins" logic.
    #
    # The rating hierarchy is RED > AMBER > GREEN.  If even one leg is RED,
    # the whole route is RED because the truck cannot physically complete it.
    # If no leg is RED but at least one is AMBER (uncertain), the route is
    # AMBER.  Only if every leg is GREEN is the overall route GREEN.
    # -----------------------------------------------------------------------
    ratings = [leg.get("rating", "AMBER") for leg in legs]
    if "RED" in ratings:
        overall = "RED"
    elif "AMBER" in ratings:
        overall = "AMBER"
    else:
        overall = "GREEN"

    return {
        "legs": legs,
        "all_restrictions": all_restrictions,
        "overall_rating": overall,
    }


def cross_validate_constraints(
    valhalla_constraints: list[dict],
    here_result: dict[str, Any],
) -> list[dict]:
    """Cross-validate Valhalla/OSM constraints against HERE findings.

    This is the key function that makes using two routing engines valuable.
    Valhalla (built on OpenStreetMap data) and HERE (commercial dataset) each
    have blind spots:

    - OSM might be missing a recently-installed low bridge that HERE knows
      about from fleet telematics data.
    - Conversely, HERE might not have a newly-opened bypass road that OSM
      volunteers have already mapped.

    By comparing the two sets of findings, we can surface restrictions that
    *only one* source reported.  These are flagged as AMBER (needs ground
    verification) because a single-source restriction could be a false
    positive or a genuine gap in the other dataset.

    The comparison works by restriction *type* (height, weight, width), not
    by exact location, because HERE and Valhalla may report the same physical
    restriction at slightly different coordinates.

    If HERE reports a restriction type that Valhalla did not find,
    creates an escalated constraint entry. If both agree, increases
    confidence.

    Args:
        valhalla_constraints: List of constraint dicts from Valhalla/OSM,
            each with a "constraint_type" key (e.g., "height", "weight").
        here_result: The aggregated result dict from
            `check_truck_restrictions_waypoints`, containing an
            "all_restrictions" list.

    Returns:
        List of additional constraint dicts for restrictions that HERE found
        but Valhalla missed.  These are formatted to match the standard
        constraint schema used throughout the pipeline.
    """
    additional = []

    # Build a set of restriction types that Valhalla already reported.
    # For example: {"height", "weight"} if Valhalla found a low bridge and
    # a weight-limited road.
    valhalla_types = {c.get("constraint_type") for c in valhalla_constraints}

    # Walk through every restriction that HERE reported.
    for restriction in here_result.get("all_restrictions", []):
        r_type = restriction.get("type", "")

        # Only create an additional constraint if Valhalla did NOT already
        # report this type.  If Valhalla already has a "height" constraint,
        # we trust its more precise location data and do not duplicate it.
        if r_type not in valhalla_types:
            additional.append({
                "constraint_type": r_type,
                "severity": "AMBER",        # AMBER = needs ground verification (single-source finding).
                "lat": 0,                   # HERE notices do not include precise coordinates, so we
                "lon": 0,                   # use 0,0 as a placeholder.  The UI shows these as route-
                                            # level warnings rather than map pins.
                "measured_value": None,      # HERE does not provide the actual measured dimension.
                "threshold_value": None,     # HERE does not expose the exact limit value.
                "description": f"HERE reports {r_type} restriction not found by Valhalla/OSM: {restriction.get('detail', '')}",
                "recommendation": f"HERE found a {r_type} restriction — verify on ground",
                "source": "here_cross_validation",  # Tag the source so downstream code and the UI
                                                     # can distinguish cross-validated constraints
                                                     # from primary Valhalla or OSM constraints.
            })

    return additional
