# ---------------------------------------------------------------------------
# BIG PICTURE
# ---------------------------------------------------------------------------
# This module provides canonical "empty result" factory functions for the
# two core measurements the Digital Surveyor pipeline computes:
#
#   1. Gradient analysis  -- how steep is the road leading to the property?
#   2. Width analysis     -- is the road wide enough for a large removal vehicle?
#
# Multiple upstream services attempt each measurement using different data
# sources (e.g. LiDAR DTM elevation vs. a free Open Elevation API for
# gradients; OS MasterMap kerb edges vs. OSM centreline estimates for
# widths).  When any of those services FAIL -- missing coverage, API
# errors, no geometry returned -- they still need to hand back a result
# dict with the correct keys so that downstream code (the aggregation
# pipeline, the API serialiser, the frontend map layers) never has to
# guard against missing keys.
#
# By centralising the empty-result shapes here, we:
#   - Guarantee every consumer sees the same key set, regardless of which
#     service produced the result.
#   - Avoid copy-paste duplication of dict literals across lidar.py,
#     open_elevation.py, width_analysis.py, and overpass.py.
#   - Make it trivial to add a new key to a result type -- one change
#     here propagates everywhere.
#
# The module is intentionally tiny and dependency-free so it can be
# imported from any service without circular-import risk.
# ---------------------------------------------------------------------------

"""Shared empty-result builders for analysis services.

Eliminates duplication of empty gradient/width result dicts
across lidar, open_elevation, width_analysis, and overpass modules.
"""

from typing import Any

# A valid but empty GeoJSON FeatureCollection.  This is used as the default
# value for any result field that normally contains a GeoJSON layer (e.g.
# the measurement lines drawn across a road for width analysis).  Returning
# a structurally valid FeatureCollection -- rather than None or an empty
# dict -- means the frontend map component can always call
# `L.geoJSON(data)` without crashing, even when no real features exist.
_EMPTY_GEOJSON_FC: dict[str, Any] = {"type": "FeatureCollection", "features": []}


def empty_gradient_result(
    reason: str,
    source: str = "unknown",
) -> dict[str, Any]:
    """Return a standardised empty gradient result."""

    # `reason` is a human-readable explanation of why the gradient could not
    # be computed (e.g. "No LiDAR DTM coverage for this tile").  It is
    # stored in the "error" key so the frontend can show a meaningful
    # message instead of just zeros.

    # `source` identifies which upstream service attempted the computation.
    # Typical values are "lidar" (UK Environment Agency LiDAR DTM tiles)
    # or "open_elevation" (the free Open Elevation API used as a fallback).
    # Defaults to "unknown" because gradient analysis has multiple possible
    # providers, and the caller should always specify which one failed.

    return {
        # `samples` would normally be a list of elevation sample points
        # along the route, each with lat/lon and an elevation value.
        # Empty here because no data was available.
        "samples": [],

        # `max_gradient_pct` is the steepest gradient found along the
        # route, expressed as a percentage (e.g. 12.0 means a 12% slope).
        # A large vehicle may struggle above ~16%.  Zero signals "not
        # computed" rather than "perfectly flat".
        "max_gradient_pct": 0.0,

        # `mean_gradient_pct` is the average gradient across all sampled
        # segments.  Useful for an overall difficulty rating.
        "mean_gradient_pct": 0.0,

        # `steep_segments` would normally list individual route segments
        # whose gradient exceeds a configurable threshold.  Each segment
        # includes start/end coordinates and the gradient percentage so
        # they can be highlighted on the map.
        "steep_segments": [],

        # Which data source attempted (and failed) the computation.
        "source": source,

        # Why the computation failed -- surfaced to the user in the UI.
        "error": reason,
    }


def empty_width_result(
    reason: str,
    source: str = "os",
) -> dict[str, Any]:
    """Return a standardised empty width result."""

    # `reason` explains why the width could not be measured (e.g.
    # "No OS MasterMap polygons found within the search radius").

    # `source` identifies which width-analysis strategy was used.
    # Defaults to "os" (Ordnance Survey MasterMap), because that is the
    # primary / most accurate width source.  The other common value is
    # "osm" (OpenStreetMap via Overpass), used as a fallback when OS
    # data is unavailable.

    return {
        # `min_width_m` is the narrowest measured road width in metres.
        # This is the single most important number for the access
        # assessment: if it's below the vehicle width (typically ~3 m for
        # a large removal lorry), the route may be impassable.
        "min_width_m": 0.0,

        # `max_width_m` is the widest measured point.  Useful for
        # identifying potential passing places on narrow roads.
        "max_width_m": 0.0,

        # `mean_width_m` is the average width across all cross-section
        # samples.  Gives a general sense of whether the road is
        # comfortably wide or borderline.
        "mean_width_m": 0.0,

        # `sample_count` is how many cross-section measurements were
        # taken.  Zero here confirms that no measurements were possible.
        # A higher count in a successful result means higher confidence.
        "sample_count": 0,

        # `pinch_points` would normally list coordinates where the road
        # narrows below the vehicle-width threshold.  These are
        # highlighted on the map with warning markers.
        "pinch_points": [],

        # `measurements` is the raw list of individual width samples,
        # each containing a distance value and the coordinates of the
        # two kerb/edge points used to compute it.
        "measurements": [],

        # `measurement_lines_geojson` is a GeoJSON FeatureCollection of
        # LineString features -- one per cross-section measurement line
        # drawn perpendicular to the road centreline.  The frontend
        # renders these on the Leaflet map so the user can see exactly
        # where each width sample was taken.  We spread a copy of the
        # empty FeatureCollection (via {**_EMPTY_GEOJSON_FC}) so that
        # each result gets its own dict instance and mutations in one
        # result can never leak into another.
        "measurement_lines_geojson": {**_EMPTY_GEOJSON_FC},

        # Which data source attempted (and failed) the computation.
        "source": source,

        # Why the computation failed -- surfaced to the user in the UI.
        "error": reason,
    }
