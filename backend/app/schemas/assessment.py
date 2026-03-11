# =============================================================================
# BIG PICTURE
# =============================================================================
# This module defines the Pydantic request/response schemas for the vehicle
# access assessment API.  The system answers the question: "Can a given vehicle
# safely reach a UK postcode?"
#
# The assessment pipeline works roughly like this:
#   1. The client sends a UK postcode (and optionally a set of vehicle classes).
#   2. The backend geocodes the postcode, then analyses the surrounding road
#      network across several dimensions:
#        - Road WIDTH  (sourced from OS MasterMap polygons or OpenStreetMap)
#        - Road GRADIENT  (derived from LiDAR Digital Terrain Model data)
#        - Turning space  (maximum inscribed circle in the carriageway polygon)
#        - Route restrictions  (height barriers, weight limits, width gates)
#   3. Each measurement is compared against the physical dimensions of one or
#      more vehicle profiles (width, height, weight, turning radius, etc.).
#   4. The result is a traffic-light rating — GREEN (safe), AMBER (marginal),
#      or RED (unsuitable) — per vehicle, plus detailed per-check breakdowns
#      and GeoJSON overlays the frontend can render on a Leaflet map.
#
# Schema hierarchy (response side):
#
#   AssessmentResponse            -- top-level envelope for a single assessment
#     +-- VehicleAssessmentResult -- per-vehicle verdict (one per vehicle class)
#           +-- VehicleCheck      -- individual dimension check (width, gradient, etc.)
#     +-- WidthAnalysis           -- detailed road-width measurements
#     +-- GradientAnalysis        -- detailed gradient/slope measurements
#
#   AssessmentList                -- paginated list wrapper returned by GET /assessments
#
# Schema (request side):
#
#   AssessmentRequest             -- POST body: postcode + optional vehicle filter
# =============================================================================

import uuid
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# REQUEST SCHEMAS
# ---------------------------------------------------------------------------


class AssessmentRequest(BaseModel):
    """Input payload sent by the client to trigger a new access assessment."""

    # The UK postcode to assess.  The regex enforces the standard UK postcode
    # format (e.g. "SW1A 1AA", "M1 1AA", "B33 8TH").  The pattern accepts
    # postcodes with or without the space between outward and inward parts.
    # '...' means this field is required — there is no default.
    postcode: str = Field(
        ..., pattern=r"^[A-Za-z]{1,2}\d[A-Za-z\d]?\s*\d[A-Za-z]{2}$"
    )

    # Optional list of vehicle class identifiers (e.g. ["fire_engine", "hgv"])
    # to restrict which vehicles are evaluated.  When None or omitted the
    # pipeline assesses ALL vehicle classes registered in the database.
    vehicle_classes: list[str] | None = None


# ---------------------------------------------------------------------------
# VEHICLE CHECK SCHEMAS
# ---------------------------------------------------------------------------


class VehicleCheck(BaseModel):
    """Result of a single dimensional check for one vehicle.

    Each check compares a measured road property (e.g. minimum carriageway
    width) against the corresponding vehicle dimension (e.g. vehicle body
    width + required clearance).  The traffic-light rating tells the user
    at a glance whether that specific dimension is problematic.
    """

    # Human-readable label for this check, e.g. "Road Width", "Gradient",
    # "Height Restriction", "Weight Limit".
    name: str

    # Traffic-light outcome: "GREEN" = safe, "AMBER" = marginal / caution,
    # "RED" = the vehicle likely cannot pass safely.
    rating: str  # "GREEN" | "AMBER" | "RED"

    # Prose explanation of the result, e.g.
    # "Minimum road width 3.2 m exceeds vehicle width 2.5 m + 0.5 m clearance."
    detail: str

    # The measured value from the road analysis (e.g. minimum width in metres,
    # max gradient in percent).  None when the measurement is not applicable
    # or data was unavailable (e.g. no LiDAR coverage).
    value: float | None = None

    # The vehicle's corresponding limit for this check (e.g. required width
    # clearance, maximum safe gradient).  None when not applicable.
    threshold: float | None = None


class VehicleAssessmentResult(BaseModel):
    """Aggregated assessment for a single vehicle class at the target postcode.

    Combines all individual VehicleChecks into an overall pass/fail verdict,
    plus a human-readable recommendation the frontend can display directly.
    """

    # Display name of the vehicle, e.g. "Standard Fire Engine", "18-tonne HGV".
    vehicle_name: str

    # Machine-readable class key matching the vehicle profile in the database,
    # e.g. "fire_engine", "hgv_18t".  Used by the frontend to look up icons
    # and additional metadata.
    vehicle_class: str

    # Worst-case rating across all individual checks.  If any single check is
    # RED the overall rating is RED; if any is AMBER (and none RED) it is AMBER;
    # otherwise GREEN.
    overall_rating: str  # "GREEN" | "AMBER" | "RED"

    # Ordered list of individual dimension checks that contributed to the
    # overall rating (width, gradient, height restrictions, weight limits, etc.).
    checks: list[VehicleCheck]

    # Plain-English summary suitable for display, e.g.
    # "Access is possible with caution — road width is marginal at 3.1 m."
    recommendation: str


# ---------------------------------------------------------------------------
# ANALYSIS DETAIL SCHEMAS
# ---------------------------------------------------------------------------


class WidthAnalysis(BaseModel):
    """Detailed road-width measurements for the assessed road segment.

    Width is the single most important factor — many UK residential streets
    and rural lanes are too narrow for large vehicles.  Widths are measured
    by casting perpendicular sample lines across the carriageway polygon
    sourced from OS MasterMap Topography Layer or, as a fallback, inferred
    from OpenStreetMap highway tags.
    """

    # Narrowest measured cross-section in metres — this is the critical
    # "pinch point" value compared against vehicle width + clearance.
    min_width_m: float

    # Widest measured cross-section in metres — useful context: a road can
    # be wide in general but have a single narrow bottleneck.
    max_width_m: float

    # Arithmetic mean of all cross-section samples in metres, giving a sense
    # of the typical carriageway width along the assessed segment.
    mean_width_m: float

    # List of identified pinch points (locations where the width drops below
    # a safety threshold).  Each dict typically contains keys like "width_m",
    # "latitude", "longitude" so the frontend can plot warning markers.
    pinch_points: list[dict[str, Any]] = []

    # GeoJSON FeatureCollection of the perpendicular measurement lines drawn
    # across the carriageway.  The frontend renders these on the map so users
    # can visually verify where measurements were taken.  None when width data
    # is unavailable (e.g. no OS MasterMap coverage and OSM fallback was used
    # without geometry).
    measurement_lines_geojson: dict[str, Any] | None = None


class GradientAnalysis(BaseModel):
    """Detailed gradient (slope) analysis for the assessed road segment.

    Gradient matters because steep hills can be unsafe or impassable for
    heavy vehicles, especially in wet or icy conditions.  Gradient is
    computed from a LiDAR-derived Digital Terrain Model (DTM) by sampling
    elevation at regular intervals along the road centre-line.
    """

    # Steepest gradient encountered along the route, expressed as a
    # percentage (e.g. 12.0 means a 12 % slope — roughly 1 in 8).
    max_gradient_pct: float

    # Average gradient across the full route segment, providing a general
    # sense of hilliness even when the maximum is within acceptable limits.
    mean_gradient_pct: float

    # List of segments where the gradient exceeds a warning threshold.
    # Each dict typically contains "gradient_pct", "start_lat", "start_lng",
    # "end_lat", "end_lng" so the frontend can highlight steep stretches.
    steep_segments: list[dict[str, Any]] = []

    # GeoJSON LineString (or FeatureCollection) representing the elevation
    # profile along the route.  The frontend can use this to draw a gradient
    # profile chart or colour-code the route by steepness.  None when LiDAR
    # data is not available for the area.
    profile_geojson: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# RESPONSE SCHEMAS
# ---------------------------------------------------------------------------


class AssessmentResponse(BaseModel):
    """Full response payload for a single access assessment.

    This is the top-level object returned by POST /assessments (create) and
    GET /assessments/{id} (retrieve).  It bundles the geocoded location,
    per-vehicle verdicts, detailed analysis breakdowns, and map overlay data
    into one self-contained envelope.
    """

    # Server-assigned UUID for this assessment.  None only when the assessment
    # has not yet been persisted (e.g. preview / dry-run mode).
    id: uuid.UUID | None = None

    # The postcode that was assessed, echoed back for client convenience.
    postcode: str

    # WGS 84 (EPSG:4326) latitude of the postcode centroid — used by the
    # frontend to centre the Leaflet map on the assessed location.
    latitude: float

    # WGS 84 (EPSG:4326) longitude of the postcode centroid.
    longitude: float

    # British National Grid easting (EPSG:27700).  The pipeline works
    # internally in BNG because OS MasterMap and LiDAR data are supplied
    # in this coordinate system.  Included in the response for advanced
    # users or downstream GIS integrations.
    easting: float

    # British National Grid northing (EPSG:27700).  See easting note above.
    northing: float

    # Worst-case traffic-light rating across ALL assessed vehicles.  Gives
    # a single "headline" verdict the UI can display prominently.
    overall_rating: str

    # Per-vehicle assessment results.  There is one entry per vehicle class
    # that was evaluated (either all classes or those requested in the
    # AssessmentRequest.vehicle_classes filter).
    vehicle_assessments: list[VehicleAssessmentResult]

    # Detailed width analysis results.  None when width data could not be
    # obtained (e.g. postcode is outside OS MasterMap coverage and no OSM
    # fallback geometry was available).
    width_analysis: WidthAnalysis | None = None

    # Detailed gradient analysis results.  None when LiDAR DTM data is not
    # available for the target area.
    gradient_analysis: GradientAnalysis | None = None

    # Arbitrary GeoJSON overlays keyed by layer name (e.g. "road_polygon",
    # "turning_circle", "restriction_points").  The frontend iterates over
    # this dict and adds each value as a separate Leaflet GeoJSON layer,
    # allowing the map to visualise exactly what data the pipeline used.
    geojson_overlays: dict[str, Any] = {}


class AssessmentList(BaseModel):
    """Paginated list wrapper returned by GET /assessments.

    Wraps a list of AssessmentResponse objects alongside a total count so
    the frontend can implement pagination controls.
    """

    # The page of assessment results.
    data: list[AssessmentResponse]

    # Total number of assessments matching the query (across all pages),
    # enabling the frontend to calculate total page count.
    count: int
