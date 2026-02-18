"""Shared empty-result builders for analysis services.

Eliminates duplication of empty gradient/width result dicts
across lidar, open_elevation, width_analysis, and overpass modules.
"""

from typing import Any

_EMPTY_GEOJSON_FC: dict[str, Any] = {"type": "FeatureCollection", "features": []}


def empty_gradient_result(
    reason: str,
    source: str = "unknown",
) -> dict[str, Any]:
    """Return a standardised empty gradient result."""
    return {
        "samples": [],
        "max_gradient_pct": 0.0,
        "mean_gradient_pct": 0.0,
        "steep_segments": [],
        "source": source,
        "error": reason,
    }


def empty_width_result(
    reason: str,
    source: str = "os",
) -> dict[str, Any]:
    """Return a standardised empty width result."""
    return {
        "min_width_m": 0.0,
        "max_width_m": 0.0,
        "mean_width_m": 0.0,
        "sample_count": 0,
        "pinch_points": [],
        "measurements": [],
        "measurement_lines_geojson": {**_EMPTY_GEOJSON_FC},
        "source": source,
        "error": reason,
    }
