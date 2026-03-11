"""Geocoding service — converts UK postcodes to coordinates.

Uses postcodes.io (free, no API key) as primary source.
Caches results in GeoCache table with 30-day TTL.
Includes BNG <-> WGS84 coordinate transforms via pyproj.

BIG PICTURE — STAGE 1 OF THE ASSESSMENT PIPELINE
=================================================
This module is the *entry point* of the 7-stage vehicle access assessment
pipeline (see pipeline.py).  Before the system can analyse road widths,
gradients, turning space, or route restrictions, it first needs to know
*where* the user is asking about.  Users provide a UK postcode (e.g.
"SW1A 1AA"), and this module resolves it to precise geographic coordinates.

Why geocoding comes first:
  Every subsequent pipeline stage depends on coordinates.  OS MasterMap and
  LiDAR queries need British National Grid (BNG) easting/northing values.
  Overpass, HERE routing, and elevation APIs need WGS84 latitude/longitude.
  The geocoding result provides BOTH coordinate systems in a single call,
  so downstream stages can each use whichever system their data source
  requires without needing to convert on the fly.

Data flow:
  User postcode (e.g. "BN1 1AB")
      |
      v
  normalise_postcode()  -->  "BN1 1AB" (uppercase, single space)
      |
      v
  validate_postcode()   -->  regex check against UK postcode format
      |
      v
  geocode_postcode()    -->  check cache --> call postcodes.io API
      |
      v
  { postcode, latitude, longitude, easting, northing }
      |
      v
  Pipeline stages 2-7 (feature fetching, gradient, widths, turning, routing, scoring)

Why postcodes.io?
  It is a free, open-source API with no API key required.  It covers every
  active UK postcode and returns both WGS84 (lat/lon) and BNG (easting/
  northing) coordinates in a single response, which is exactly what the
  pipeline needs.
"""

# re provides regular expression support, used here to validate UK postcode
# format before making any API calls (fail fast on obviously bad input).
import re

# httpx is an async-capable HTTP client library.  We use it instead of the
# standard library's urllib because the pipeline is async (FastAPI) and we
# need non-blocking network I/O.  httpx.AsyncClient supports timeouts,
# connection pooling, and HTTP/2.
import httpx

# quota_manager is a singleton that tracks how many API calls we've made
# today to each external service.  postcodes.io is very permissive (no hard
# documented limit), but we still enforce a soft daily cap of 5,000 requests
# to be a good citizen.  If the quota is exhausted, we raise an error
# instead of silently hammering the free service.
from app.core.api_quotas import quota_manager

# Domain-specific exceptions that map to HTTP status codes in the API layer:
#   ExternalAPIError      --> 502 Bad Gateway  (upstream service failed)
#   InvalidPostcodeError  --> 422 Unprocessable Entity  (bad user input)
#   PostcodeNotFoundError --> 404 Not Found  (valid format, but no such postcode)
from app.errors import ExternalAPIError, InvalidPostcodeError, PostcodeNotFoundError

# Cache helpers that read from / write to the PostgreSQL `geocache` table.
# get_cached() returns the stored dict if a non-expired entry exists.
# set_cached() persists the result with a TTL so future requests for the
# same postcode skip the API call entirely.  This is critical because the
# same postcode may be assessed multiple times (re-runs, different vehicle
# selections) and postcodes don't move — coordinates for "SW1A 1AA" are
# the same today as they will be in 30 days.
from app.services.cache import get_cached, set_cached

# Coordinate transformation functions.  The UK uses two main coordinate
# systems:
#   - WGS84 (EPSG:4326): Global latitude/longitude used by GPS, web maps,
#     and most web APIs (HERE, Overpass, postcodes.io).
#   - British National Grid / BNG (EPSG:27700): A projected coordinate
#     system used by Ordnance Survey.  Measures distances in metres from a
#     grid origin southwest of the Isles of Scilly.  Used by OS MasterMap
#     and LiDAR tile filenames.
# These two functions convert between the systems using the pyproj library
# (which wraps the PROJ C library for geodetic transformations).
from app.services.geo import bng_to_latlng, latlng_to_bng

# ---------------------------------------------------------------------------
# UK postcode format regex
# ---------------------------------------------------------------------------
# UK postcodes follow a specific alphanumeric pattern defined by Royal Mail.
# The format is: AREA CODE + DISTRICT + (optional space) + SECTOR + UNIT
#   - Area:     1-2 letters       (e.g. "B", "SW", "EC")
#   - District: 1 digit + optional letter/digit  (e.g. "1", "1A", "17")
#   - Sector:   1 digit           (e.g. "1")
#   - Unit:     2 letters         (e.g. "AB")
# Examples: "SW1A 1AA" (Buckingham Palace), "BN1 1AB" (Brighton),
#           "EC2A 4BX" (City of London), "M1 1AE" (Manchester)
# The regex allows optional whitespace between outward and inward parts
# because users often type postcodes without a space (e.g. "SW1A1AA").
# re.IGNORECASE lets us accept lowercase input (normalise_postcode will
# uppercase it later).
UK_POSTCODE_RE = re.compile(
    r"^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$", re.IGNORECASE
)

# Base URL for the postcodes.io lookup endpoint.  The full request URL is
# constructed by appending the postcode: e.g. ".../postcodes/SW1A%201AA".
# postcodes.io is a free, open-source service backed by ONS (Office for
# National Statistics) data.  It requires no API key and has no strict rate
# limit, though we apply our own soft quota as a courtesy.
POSTCODES_IO_URL = "https://api.postcodes.io/postcodes"

# How long to cache a geocoding result in the database (in days).
# 30 days is generous because postcodes almost never change coordinates —
# a postcode is tied to a physical delivery point.  The TTL exists mainly
# to eventually refresh data in case of ONS boundary revisions or to
# reclaim storage for postcodes that are no longer being queried.
CACHE_TTL_DAYS = 30


# ---------------------------------------------------------------------------
# Public API surface — re-exports for backward compatibility
# ---------------------------------------------------------------------------
# Several other modules (e.g. pipeline.py's _osm_features_to_wgs84 helper)
# import coordinate conversion functions from this geocoding module rather
# than directly from app.services.geo.  This __all__ list documents that
# contract and ensures `from app.services.geocoding import bng_to_latlng`
# continues to work even though the function is actually defined in geo.py.
__all__ = [
    "latlng_to_bng",
    "bng_to_latlng",
    "normalise_postcode",
    "validate_postcode",
    "geocode_postcode",
]


def normalise_postcode(postcode: str) -> str:
    """Normalise UK postcode to uppercase with single space.

    UK postcodes have a standard display format: the outward code (area +
    district), a single space, then the inward code (sector + unit).
    For example: "sw1a1aa" -> "SW1A 1AA", "  bn1 1ab " -> "BN1 1AB".

    We normalise before validation and API calls so that cache keys are
    consistent (avoid caching "BN11AB" and "BN1 1AB" as separate entries)
    and so the postcodes.io URL is well-formed.
    """
    # Remove all whitespace and convert to uppercase for consistency.
    clean = postcode.upper().strip().replace(" ", "")

    # UK postcodes are 5-7 characters long.  The inward code is always the
    # last 3 characters (e.g. "1AB" in "SW1A 1AB").  By splitting at -3,
    # we can insert the canonical single space.  If the string is too short
    # to be a real postcode (< 5 chars), we return it as-is and let the
    # validation step reject it.
    if len(clean) < 5:
        return clean

    # Insert a space before the last 3 characters (the inward code).
    # "SW1A1AA" -> "SW1A" + " " + "1AA" -> "SW1A 1AA"
    return clean[:-3] + " " + clean[-3:]


def validate_postcode(postcode: str) -> bool:
    """Check if string looks like a valid UK postcode.

    This is a *format* check only — it verifies the string matches the
    Royal Mail alphanumeric pattern.  It does NOT confirm the postcode
    actually exists (that is postcodes.io's job).  For example, "ZZ99 9ZZ"
    would pass format validation but fail the API lookup.

    We validate before hitting the API to avoid wasting quota on requests
    that will obviously fail, and to give users a faster, more specific
    error message ("Invalid postcode format") rather than a generic
    "postcode not found" from the API.
    """
    return bool(UK_POSTCODE_RE.match(postcode.strip()))


async def geocode_postcode(postcode: str) -> dict:
    """
    Geocode a UK postcode using postcodes.io (free, no API key).

    This is the main function called by the pipeline (Stage 1).  It:
      1. Normalises the postcode string (uppercase, single space)
      2. Validates the format against the UK postcode regex
      3. Checks the database cache for a previous result (avoids API call)
      4. Checks the daily API quota (avoids overwhelming postcodes.io)
      5. Calls the postcodes.io REST API
      6. Extracts both WGS84 and BNG coordinates from the response
      7. Caches the result for 30 days
      8. Returns the coordinate dict

    Returns dict with keys:
        postcode  - The canonical postcode string (e.g. "SW1A 1AA")
        latitude  - WGS84 latitude (decimal degrees, e.g. 51.5014)
        longitude - WGS84 longitude (decimal degrees, e.g. -0.1419)
        easting   - BNG easting in metres (e.g. 529090)
        northing  - BNG northing in metres (e.g. 179645)

    Raises:
        InvalidPostcodeError:  If postcode fails format validation (regex).
        PostcodeNotFoundError: If postcodes.io returns 404 (valid format
                               but the postcode doesn't exist in ONS data).
        ExternalAPIError:      If postcodes.io is unreachable, returns an
                               unexpected HTTP status, or the daily quota
                               is exhausted.
    """
    # Step 1: Normalise so that "sw1a1aa", "SW1A 1AA", and " sw1a 1aa "
    # all resolve to the same canonical form.  This also ensures the cache
    # key is deterministic — we don't want separate cache entries for
    # different whitespace/case variations of the same postcode.
    normalised = normalise_postcode(postcode)

    # Step 2: Quick regex check before doing any I/O.  Catches typos like
    # "ABCDEF" or "12345" immediately with a clear error message.
    if not validate_postcode(normalised):
        raise InvalidPostcodeError(f"Invalid UK postcode: {postcode}")

    # Step 3: Check the database cache.  The cache key format is
    # "geocode:<POSTCODE>" (e.g. "geocode:SW1A 1AA").  If a non-expired
    # entry exists, we return it immediately — no API call needed.
    # This is especially useful when re-running assessments for the same
    # postcode (e.g. with different vehicle selections) or when multiple
    # users assess nearby addresses that share a postcode.
    cache_key = f"geocode:{normalised}"
    cached = get_cached(cache_key)
    if cached:
        return cached

    # Step 4: Check the API quota before making an outgoing request.
    # quota_manager.check("postcodes_io") atomically checks AND increments
    # the daily counter.  If the daily limit (5,000) is already reached,
    # it returns False and we raise an error rather than exceeding the
    # soft cap.  Cache hits (step 3) do NOT count against the quota since
    # no actual HTTP request is made.
    if not quota_manager.check("postcodes_io"):
        raise ExternalAPIError("postcodes.io daily quota reached — try again tomorrow")

    # Step 5: Make the actual HTTP GET request to postcodes.io.
    # The API endpoint is: GET https://api.postcodes.io/postcodes/{postcode}
    # We URL-encode the space in the postcode as %20 for the path segment.
    # A 10-second timeout prevents the pipeline from hanging if the
    # upstream service is slow or unresponsive.  httpx.AsyncClient is used
    # because this function is async (called from the async pipeline).
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # URL-encode the space: "SW1A 1AA" -> "SW1A%201AA"
            url = f"{POSTCODES_IO_URL}/{normalised.replace(' ', '%20')}"
            resp = await client.get(url)
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Network-level failure: DNS resolution failed, connection refused,
        # or the 10-second timeout elapsed.  Wrap in our domain exception
        # so the API layer can return a 502 Bad Gateway to the frontend.
        raise ExternalAPIError(f"postcodes.io unavailable: {e}") from e

    # Step 6: Interpret the HTTP response.
    # postcodes.io returns:
    #   200 + JSON body  -> postcode found, coordinates in body
    #   404              -> valid-looking postcode but not in the ONS dataset
    #                       (e.g. terminated postcode, or simply doesn't exist)
    #   Other status     -> unexpected server error (500, 429 rate limit, etc.)
    if resp.status_code == 404:
        raise PostcodeNotFoundError(f"Postcode not found: {normalised}")
    if resp.status_code != 200:
        raise ExternalAPIError(
            f"postcodes.io returned HTTP {resp.status_code} for {normalised}"
        )

    # Parse the JSON response.  The postcodes.io response structure is:
    # {
    #   "status": 200,
    #   "result": {
    #     "postcode": "SW1A 1AA",
    #     "latitude": 51.501009,
    #     "longitude": -0.141588,
    #     "eastings": 529090,    <-- note: plural "eastings"/"northings"
    #     "northings": 179645,
    #     ... (many other fields we don't need: admin_district, nhs_ha, etc.)
    #   }
    # }
    data = resp.json()
    result_data = data["result"]

    # Extract only the fields the pipeline needs.  We normalise the key
    # names from postcodes.io's plural form ("eastings"/"northings") to
    # our singular form ("easting"/"northing") for consistency with how
    # BNG coordinates are conventionally referred to in the codebase.
    result = {
        "postcode": result_data["postcode"],       # Canonical postcode string
        "latitude": result_data["latitude"],        # WGS84 decimal degrees
        "longitude": result_data["longitude"],      # WGS84 decimal degrees
        "easting": result_data["eastings"],         # BNG metres (X axis)
        "northing": result_data["northings"],       # BNG metres (Y axis)
    }

    # Step 7: Persist the result to the GeoCache table with a 30-day TTL.
    # Next time someone geocodes this same postcode (within 30 days), we'll
    # return the cached result from step 3 without hitting the API.  This
    # is safe because postcode coordinates are essentially static — the
    # geographic centre of a postcode's delivery points doesn't move.
    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)

    return result
