"""Parking suspension prompts — detect CPZ zones and council contact info.

Detects controlled parking zones from OSM parking:zone tags near
pickup/destination locations. Provides council contact information
for arranging parking bay suspensions when needed for removal jobs.

BIG PICTURE:
    This service is part of the vehicle-access assessment pipeline.  When a
    removal van (typically a 7.5-tonne box truck) needs to park near a
    property, it must be able to legally occupy kerb-side space long enough
    to load/unload.  In many UK urban areas — especially London boroughs —
    streets fall inside a Controlled Parking Zone (CPZ).  Parking in a CPZ
    without a permit is illegal, so the removal company must arrange a
    "parking bay suspension" with the local council: the council temporarily
    reserves a bay by placing traffic cones, usually for a fee of GBP 20-60
    per day and with at least 5 working days' notice.

    This module:
      1. Queries the Overpass API (OSM) to find parking-restriction tags
         near a given lat/lon (e.g. parking:lane, parking:zone).
      2. If restrictions are found, maps the location to the responsible
         local council using a simple bounding-box lookup (a production
         system would use OS Boundary-Line polygon data instead).
      3. Generates structured advice that dispatchers can use when planning
         the removal job — lead time, cost estimate, step-by-step instructions,
         and council contact details.

    The output feeds into the overall assessment report so the surveyor/
    dispatcher knows *before* the move whether a suspension is needed and
    how to arrange it.
"""

import logging
from typing import Any

# httpx is the async-capable HTTP client used across the backend for
# external API calls (here: Overpass API).
import httpx

# quota_manager enforces per-API rate limits so we don't exceed free-tier
# thresholds on third-party services like Overpass.
from app.core.api_quotas import quota_manager

# Simple key-value caching helpers backed by the database or in-memory store.
# Used here to avoid redundant Overpass queries for the same coordinates.
from app.services.cache import get_cached, set_cached

# Module-level logger — all log messages from this file will be tagged with
# the module path, e.g. "app.services.parking_suspension".
logger = logging.getLogger(__name__)

# Cache key prefix — keeps parking-specific cache entries namespaced so they
# don't collide with cache entries from other services.
CACHE_PREFIX = "parking_cpz"

# CPZ data rarely changes (councils update zones maybe once a year), so a
# 30-day TTL is generous enough to avoid stale data while keeping API usage low.
CACHE_TTL_DAYS = 30

# --------------------------------------------------------------------- #
# Council contact directory                                              #
# --------------------------------------------------------------------- #
# Static lookup of council names, phone numbers, and suspension-application
# URLs for a handful of areas the system currently supports.  In a
# production deployment this would live in a database table populated by an
# ETL job that ingests the UK Local Authority directory.
#
# BIG PICTURE: When the system detects that a destination is inside a CPZ,
# it needs to tell the dispatcher *which council* to contact and *how*.
# This dict provides that information for the councils we've hard-coded so
# far.
COUNCIL_CONTACTS: dict[str, dict[str, str]] = {
    # --- London boroughs ---
    "Camden": {
        "council": "London Borough of Camden",
        "phone": "020 7974 4444",
        "url": "https://www.camden.gov.uk/parking-suspensions",
    },
    "Westminster": {
        "council": "City of Westminster",
        "phone": "020 7641 2000",
        "url": "https://www.westminster.gov.uk/parking/suspensions",
    },
    "Islington": {
        "council": "London Borough of Islington",
        "phone": "020 7527 2000",
        "url": "https://www.islington.gov.uk/parking/parking-suspensions",
    },
    # --- South-east councils outside London ---
    "Brighton and Hove": {
        "council": "Brighton & Hove City Council",
        "phone": "01273 290000",
        "url": "https://www.brighton-hove.gov.uk/parking/suspensions",
    },
    "Horsham": {
        "council": "Horsham District Council",
        "phone": "01403 215100",
        "url": "https://www.horsham.gov.uk/parking",
    },
}


# --------------------------------------------------------------------- #
# Main detection function                                                #
# --------------------------------------------------------------------- #
async def detect_parking_restrictions(
    lat: float,
    lon: float,
    radius_m: float = 50.0,
) -> dict[str, Any]:
    """Detect parking restrictions near a location using OSM data.

    Queries Overpass for parking:lane, parking:zone, and restriction
    tags within the specified radius.

    BIG PICTURE:
        This is the primary entry point called by the assessment pipeline
        for the destination coordinate.  It answers the question: "Will
        the removal vehicle be able to park here legally, or does the
        crew need to arrange a council suspension first?"  The 50 m
        default radius covers the road segments immediately adjacent to
        the property — close enough to be relevant, small enough to
        avoid false positives from neighbouring streets.

    Args:
        lat: Latitude of the destination (WGS-84).
        lon: Longitude of the destination (WGS-84).
        radius_m: Search radius in metres around the point; defaults to
                  50 m, roughly the length of one residential block face.

    Returns:
        Dict with restriction type, CPZ name if applicable,
        and council contact information.
    """
    # Build a cache key rounded to 5 decimal places (~1 m precision).
    # This means two requests for essentially the same spot will share a
    # cached result instead of hitting Overpass again.
    cache_key = f"{CACHE_PREFIX}:{lat:.5f},{lon:.5f}"
    cached = get_cached(cache_key)
    if cached is not None:
        # Cache hit — return the previously computed result immediately.
        return cached

    # Initialise a "no restrictions" result.  Fields are populated below
    # if the Overpass query finds relevant parking tags.
    result: dict[str, Any] = {
        "has_restrictions": False,      # True when any restriction is detected
        "cpz_zone": None,               # Name/ID of the CPZ, if one exists
        "restriction_type": None,       # Human-readable restriction summary
        "council": None,                # Dict from COUNCIL_CONTACTS (or None)
        "suspension_required": False,   # True when suspension is likely needed
        "detail": "No parking restrictions detected",  # Freeform explanation
    }

    # Respect the Overpass API rate limit.  If the quota has been exhausted
    # for the current window, skip the live query and return the default
    # "no restrictions" result rather than risk a 429 response.
    if not quota_manager.check("overpass"):
        logger.debug("Overpass API quota reached, skipping parking restriction check")
        # Cache even the "quota-exceeded" default so we don't keep checking
        # the quota on repeated calls for the same coordinates.
        set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
        return result

    try:
        # ---- Build the Overpass QL query ----
        # We look for four types of OSM elements near the coordinate:
        #   1. Ways tagged with parking:lane — indicates per-side restrictions
        #      (e.g. "no_parking" on the left side of the road).
        #   2. Ways tagged with parking:condition — general restriction type.
        #   3. Nodes tagged amenity=parking — formal parking facilities that
        #      might indicate a managed area.
        #   4. Relations tagged parking:zone — the zone boundary relation
        #      used by some councils to map entire CPZs in OSM.
        # "out tags;" means we only want the tag metadata, not full geometry,
        # keeping the response lightweight and fast.
        query = f"""
        [out:json][timeout:10];
        (
          way["parking:lane"](around:{radius_m},{lat},{lon});
          way["parking:condition"](around:{radius_m},{lat},{lon});
          node["amenity"="parking"](around:{radius_m},{lat},{lon});
          relation["parking:zone"](around:{radius_m},{lat},{lon});
        );
        out tags;
        """

        # POST to the Overpass API interpreter.  We use a synchronous
        # httpx call (not async) because this function is typically called
        # inside an asyncio task that already manages concurrency, and
        # Overpass requests are short-lived (10 s timeout).
        resp = httpx.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=10.0,
        )
        # Raise on HTTP-level errors (4xx / 5xx) so we fall through to
        # the except block for graceful degradation.
        resp.raise_for_status()

        # Extract the list of matched OSM elements from the JSON body.
        elements = resp.json().get("elements", [])

        # If Overpass returned no elements, no restrictions exist within
        # the search radius — cache the default result and return early.
        if not elements:
            set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
            return result

        # ---- Analyse the returned OSM tags ----
        # Collect human-readable restriction descriptions and try to
        # extract a CPZ zone identifier if present.
        restrictions: list[str] = []     # e.g. ["left: no_parking", "residents"]
        cpz_zone: str | None = None      # e.g. "CPZ-C" or "Camden Zone A"

        for elem in elements:
            tags = elem.get("tags", {})

            # -- parking:lane tags --
            # OSM uses parking:lane:left, parking:lane:right, and
            # parking:lane:both to describe restrictions on each side of
            # a road.  Values like "no_parking", "no_stopping", and
            # "restricted" all indicate the removal vehicle cannot park
            # on that side.
            for side in ("left", "right", "both"):
                lane_key = f"parking:lane:{side}"
                if tags.get(lane_key) in ("no_parking", "no_stopping", "restricted"):
                    restrictions.append(f"{side}: {tags[lane_key]}")

            # -- parking:zone tag --
            # If the element is a CPZ relation/way, it will carry a
            # parking:zone tag with the zone identifier (e.g. "C").
            if "parking:zone" in tags:
                cpz_zone = tags["parking:zone"]
            # Some mappers put the full zone name in the "name" tag
            # instead, e.g. "CPZ Zone C".  We detect that by checking
            # if the name contains "cpz" (case-insensitive).
            if "name" in tags and "cpz" in tags.get("name", "").lower():
                cpz_zone = tags["name"]

            # -- parking:condition tag --
            # A more general tag that might contain values like
            # "residents", "ticket", or "disc" — all indicating managed
            # parking that would require a suspension for long stays.
            if "parking:condition" in tags:
                restrictions.append(tags["parking:condition"])

        # If we found any restrictions or a CPZ identifier, update the
        # result dict to reflect that a suspension is needed.
        if restrictions or cpz_zone:
            result["has_restrictions"] = True
            # Join all individual restriction strings into a single
            # comma-separated summary; fall back to "CPZ" if we only
            # detected a zone without specific lane restrictions.
            result["restriction_type"] = ", ".join(restrictions) if restrictions else "CPZ"
            result["cpz_zone"] = cpz_zone
            # Flag that the dispatcher should arrange a suspension.
            result["suspension_required"] = True
            # Build a human-readable detail string for the assessment report.
            result["detail"] = (
                f"Parking restrictions detected: {result['restriction_type']}. "
                f"{'CPZ zone: ' + cpz_zone + '. ' if cpz_zone else ''}"
                f"A parking bay suspension may be required for the removal vehicle."
            )

            # Try to identify the responsible local council so we can
            # include their contact details in the advice.
            result["council"] = _find_council(lat, lon)

    except Exception:
        # Graceful degradation: if Overpass is down, times out, or
        # returns unexpected data, log at debug level (this is a
        # non-critical enrichment step) and return a neutral message
        # rather than crashing the whole assessment.
        logger.debug("Parking restriction detection failed for %f,%f", lat, lon)
        result["detail"] = "Parking restriction check unavailable"

    # Persist the result in the cache regardless of outcome (success,
    # no-results, or error) to avoid hammering the API on retries.
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


# --------------------------------------------------------------------- #
# Council lookup helper                                                  #
# --------------------------------------------------------------------- #
def _find_council(lat: float, lon: float) -> dict[str, str] | None:
    """Find the local council for a location.

    Uses a simple bounding-box lookup. In production, this would query
    a boundary polygon table from OS Boundary-Line data.

    BIG PICTURE:
        Once we know a location is inside a CPZ, the dispatcher needs to
        know *which* council to phone.  UK local-authority boundaries are
        complex polygons, but for this prototype we approximate them with
        crude lat/lon bounding boxes covering the areas we support.  A
        production system would load Ordnance Survey Boundary-Line
        shapefiles into PostGIS and do a proper ST_Contains query.

    Args:
        lat: Latitude (WGS-84) of the destination.
        lon: Longitude (WGS-84) of the destination.

    Returns:
        A council contact dict (name, phone, url) from COUNCIL_CONTACTS,
        or None if the location isn't within any known bounding box.
    """
    # Brighton & Hove: rough bounding box covering the city and suburbs.
    # Lat ~50.7-50.9, Lon ~-0.3 to 0.0 (just west of the prime meridian).
    if 50.7 < lat < 50.9 and -0.3 < lon < 0.0:
        return COUNCIL_CONTACTS.get("Brighton and Hove")

    # Horsham: inland town north of Brighton.
    # Lat ~50.9-51.2, Lon ~-0.5 to -0.2.
    if 50.9 < lat < 51.2 and -0.5 < lon < -0.2:
        return COUNCIL_CONTACTS.get("Horsham")

    # Central London: very rough box covering Camden/Islington area.
    # Lat ~51.4-51.6, Lon ~-0.2 to 0.0.
    # NOTE: London has 33 boroughs; a real implementation would need per-
    # borough polygons from the London Datastore or OS Boundary-Line.
    if 51.4 < lat < 51.6 and -0.2 < lon < 0.0:
        return COUNCIL_CONTACTS.get("Camden")

    # Location is outside all known bounding boxes — return None so the
    # caller can fall back to a generic "contact your local council" message.
    return None


# --------------------------------------------------------------------- #
# Advice generator                                                       #
# --------------------------------------------------------------------- #
def get_suspension_advice(
    restrictions: dict[str, Any],
) -> dict[str, Any]:
    """Generate suspension advice from detected restrictions.

    Returns structured advice including lead time, cost estimate,
    and application steps.

    BIG PICTURE:
        This function takes the raw detection output from
        detect_parking_restrictions() and transforms it into
        *actionable* guidance for the dispatcher.  The dict it returns
        is included in the final assessment report so the dispatcher
        can see at a glance:
          - Whether a suspension is needed at all.
          - How far in advance to book it (5 working days minimum).
          - The approximate cost (GBP 20-60/day).
          - A step-by-step checklist to follow.
        This avoids the dispatcher having to research the process
        themselves and reduces the chance of the crew arriving on
        moving day to find no legal parking available.

    Args:
        restrictions: The dict returned by detect_parking_restrictions().

    Returns:
        A dict with keys: required (bool), summary (str), and — when a
        suspension is needed — lead_time_days, estimated_cost_gbp,
        steps (list of instruction strings), and council (contact dict).
    """
    # If no suspension is required (the most common case for suburban/
    # rural destinations), return a short "all clear" response.
    if not restrictions.get("suspension_required"):
        return {
            "required": False,
            "summary": "No parking suspension required at this location.",
        }

    # Extract council contact details (may be None if the location
    # didn't match any known bounding box in _find_council).
    council = restrictions.get("council")
    # Fall back to generic text when we don't have a specific council.
    council_name = council["council"] if council else "local council"
    council_phone = council["phone"] if council else "check council website"

    # Build the structured advice payload.
    return {
        "required": True,
        # 5 working days is the typical minimum notice period councils
        # require for a bay suspension application.
        "lead_time_days": 5,
        # Cost varies by borough; GBP 20-60/day covers most London boroughs
        # and south-east councils.  Displayed as a range string rather than
        # a numeric field because precision isn't possible without querying
        # each council's current fee schedule.
        "estimated_cost_gbp": "20-60",
        # Step-by-step instructions the dispatcher can follow or forward
        # directly to the customer.
        "steps": [
            f"Contact {council_name} ({council_phone}) at least 5 working days before the move.",
            "Request a parking bay suspension for the removal vehicle.",
            "Provide the exact address, date, and expected duration.",
            "Pay the suspension fee (typically £20-£60 per day).",
            "Cones will be placed to reserve the space before the move date.",
        ],
        # Include the full council contact dict so the front-end can
        # render a clickable link / phone number.
        "council": council,
        # One-line summary for the assessment report header.
        "summary": (
            f"Parking suspension required. Contact {council_name} "
            f"at least 5 working days before the move. "
            f"Estimated cost: £20-£60."
        ),
    }
