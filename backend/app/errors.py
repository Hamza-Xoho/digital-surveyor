# =============================================================================
# BIG PICTURE
# =============================================================================
# This module defines the domain-specific exception hierarchy for the Digital
# Surveyor application -- a geospatial tool that assesses whether large/heavy
# vehicles can physically access a given UK address.
#
# WHY a custom hierarchy?
#   The assessment pipeline calls several external APIs (postcodes.io for
#   geocoding, Ordnance Survey Data Hub for mapping data, HERE for routing,
#   and Overpass/OSM for road geometry) and processes Environment Agency LiDAR
#   elevation tiles.  Each stage can fail in domain-meaningful ways that the
#   FastAPI route handlers need to distinguish so they can return the right
#   HTTP status code and user-facing message.
#
# HOW it works:
#   Every exception inherits from a single base class,
#   DigitalSurveyorError.  Route handlers can therefore write one broad
#   `except DigitalSurveyorError` clause to catch *all* domain failures,
#   or narrow `except` clauses for individual subclasses when finer-grained
#   handling is needed (e.g. returning 404 for PostcodeNotFoundError vs 502
#   for ExternalAPIError).
#
# ADDING NEW EXCEPTIONS:
#   1. Create a new class that inherits from DigitalSurveyorError (or a
#      more specific subclass if appropriate).
#   2. Give it a descriptive docstring.
#   3. Register the corresponding HTTP mapping in the route-level error
#      handlers (see app/api/routes/).
# =============================================================================

"""Domain-specific exception hierarchy for Digital Surveyor."""


# ---------------------------------------------------------------------------
# Base exception
# ---------------------------------------------------------------------------
# All domain exceptions descend from this class.  Catching
# DigitalSurveyorError in a route handler is a convenient way to handle
# every domain failure in a single except clause without accidentally
# swallowing unrelated Python exceptions (KeyError, TypeError, etc.).
class DigitalSurveyorError(Exception):
    """Base exception for all domain errors."""


# ---------------------------------------------------------------------------
# Postcode-related errors
# ---------------------------------------------------------------------------

# Raised when a syntactically valid UK postcode is sent to postcodes.io
# (the free geocoding API) but the API returns no matching coordinates.
# This typically means the postcode is real but has been terminated, or it
# exists in a part of the UK that postcodes.io does not yet cover.
# Route handlers usually map this to HTTP 404.
class PostcodeNotFoundError(DigitalSurveyorError):
    """Postcode could not be geocoded."""


# Raised *before* any network call is made, during local regex validation.
# UK postcodes follow a well-known pattern (e.g. "SW1A 1AA"); if the
# user-supplied string does not match, we fail fast rather than wasting a
# round-trip to postcodes.io.
# Route handlers usually map this to HTTP 422 (Unprocessable Entity).
class InvalidPostcodeError(DigitalSurveyorError):
    """Postcode failed format validation."""


# ---------------------------------------------------------------------------
# External service errors
# ---------------------------------------------------------------------------

# Raised when any third-party API call fails -- whether due to a non-2xx
# HTTP response, a network timeout, rate-limiting (HTTP 429), or an
# unexpected payload.  The affected services include:
#   - postcodes.io    (geocoding)
#   - OS Data Hub      (Ordnance Survey mapping / feature data)
#   - HERE API         (route geometry and turn-by-turn navigation)
#   - Overpass API     (OpenStreetMap road width / restriction queries)
# The original error message is typically passed through so route handlers
# can include it in the 502 (Bad Gateway) response for easier debugging.
class ExternalAPIError(DigitalSurveyorError):
    """An external API (OS, HERE, postcodes.io) returned an error."""


# ---------------------------------------------------------------------------
# LiDAR / elevation data errors
# ---------------------------------------------------------------------------

# The assessment pipeline uses Environment Agency LiDAR Digital Terrain
# Model (DTM) tiles to check ground slope and clearance heights.  These
# tiles are 1 m-resolution rasters that only cover England; coverage in
# Scotland, Wales, and Northern Ireland is patchy or absent.  This error
# is raised when the requested coordinates fall outside every available
# tile, meaning slope analysis cannot be performed.
# Route handlers may treat this as a partial success (the rest of the
# assessment can still complete) or as a 404 depending on context.
class LiDARTileNotFoundError(DigitalSurveyorError):
    """No LiDAR tile covers the requested coordinates."""


# ---------------------------------------------------------------------------
# Pipeline-level errors
# ---------------------------------------------------------------------------

# Catch-all for unrecoverable failures that occur during the 7-stage
# assessment pipeline but do not fit neatly into the categories above.
# Examples: a database write failure mid-pipeline, an internal assertion
# error, or a stage returning data in an unexpected shape.
# Route handlers typically map this to HTTP 500.
class PipelineError(DigitalSurveyorError):
    """Assessment pipeline encountered an unrecoverable error."""
