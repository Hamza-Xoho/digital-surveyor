"""Shared coordinate transformers — BNG ↔ WGS84.

Centralises pyproj Transformer instances so they are created once
and reused across geocoding, overpass, and any other module that
needs British National Grid conversions.
"""

from pyproj import Transformer

# Thread-safe, reusable transformer singletons
TO_BNG = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)
TO_WGS84 = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)


def latlng_to_bng(lat: float, lon: float) -> tuple[float, float]:
    """Convert WGS84 lat/lon to British National Grid easting/northing."""
    easting, northing = TO_BNG.transform(lon, lat)
    return easting, northing


def bng_to_latlng(easting: float, northing: float) -> tuple[float, float]:
    """Convert British National Grid to WGS84 lat/lon."""
    lon, lat = TO_WGS84.transform(easting, northing)
    return lat, lon
