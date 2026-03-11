"""Shared coordinate transformers -- BNG <-> WGS84.

Centralises pyproj Transformer instances so they are created once
and reused across geocoding, overpass, and any other module that
needs British National Grid conversions.

BIG PICTURE
-----------
The Digital Surveyor pipeline deals with two different coordinate systems:

1. **WGS84 (EPSG:4326)** -- the global latitude/longitude system used by GPS,
   web maps (Leaflet / Google Maps), and the Overpass API (OpenStreetMap).
   Coordinates look like (51.5074, -0.1278) for central London.

2. **British National Grid (BNG, EPSG:27700)** -- a projected coordinate
   system used by Ordnance Survey and UK planning/surveying authorities.
   Instead of latitude/longitude it uses *easting* and *northing* values
   measured in metres from a fixed origin south-west of the Isles of Scilly.
   Coordinates look like (530034, 180381) for the same London point.

Why do we need both?
  - The **frontend map** and **Overpass queries** work in WGS84 because
    that is what web mapping libraries and OpenStreetMap expect.
  - **UK-specific spatial analysis** (road widths, vehicle swept-path
    calculations, distance buffers) must be done in BNG because BNG is a
    *metric projected* system -- one unit equals one metre on the ground.
    Doing metre-accurate geometry in WGS84 (which uses degrees) would
    produce distorted results at UK latitudes.

So every assessment in the pipeline follows this flow:
  User clicks map (WGS84)  -->  convert to BNG for analysis  -->
  convert results back to WGS84 for display on the map.

This module exists so that the expensive Transformer objects are created
only once at import time (they compile projection math internally) and
shared by every service that needs them -- geocoding, Overpass fetching,
swept-path analysis, etc.
"""

# pyproj is the standard Python binding for the PROJ library, which handles
# transformations between cartographic coordinate reference systems (CRSs).
from pyproj import Transformer

# ---------------------------------------------------------------------------
# Transformer singletons
# ---------------------------------------------------------------------------
# Transformer.from_crs() builds a mathematical pipeline that converts
# coordinates from one CRS to another.  Building it is relatively slow
# (it parses PROJ definition strings), so we do it once at module-load
# time and store the result in a module-level constant.
#
# These objects are thread-safe, so FastAPI's async workers can call them
# concurrently without locks.
#
# "EPSG:4326"  = WGS84 (latitude / longitude in degrees)
# "EPSG:27700" = British National Grid (easting / northing in metres)
#
# always_xy=True is critical: by default pyproj follows the CRS's
# "official" axis order, which for EPSG:4326 is (latitude, longitude).
# Setting always_xy=True forces (x, y) order -- i.e. (longitude, latitude)
# -- for every CRS.  This prevents a very common class of bugs where
# lat and lon get silently swapped, producing points in the wrong place.
# ---------------------------------------------------------------------------

# Converts WGS84 (lon, lat) --> BNG (easting, northing)
TO_BNG = Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)

# Converts BNG (easting, northing) --> WGS84 (lon, lat)
TO_WGS84 = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)


def latlng_to_bng(lat: float, lon: float) -> tuple[float, float]:
    """Convert WGS84 lat/lon to British National Grid easting/northing.

    Used when we receive a point from the frontend map (which works in
    WGS84) and need to do metric spatial analysis in BNG -- for example,
    creating a 50-metre buffer around a site to query nearby roads.

    Parameters
    ----------
    lat : float
        Latitude in decimal degrees (e.g. 51.5074 for London).
    lon : float
        Longitude in decimal degrees (e.g. -0.1278 for London).
        Negative values are west of the Prime Meridian.

    Returns
    -------
    tuple[float, float]
        (easting, northing) in metres on the BNG grid.
    """
    # Note the argument order swap: the caller passes (lat, lon) because
    # that is the natural geographic convention, but TO_BNG.transform()
    # expects (x, y) order -- i.e. (longitude, latitude) -- because we
    # set always_xy=True above.  So we pass (lon, lat) here.
    easting, northing = TO_BNG.transform(lon, lat)
    return easting, northing


def bng_to_latlng(easting: float, northing: float) -> tuple[float, float]:
    """Convert British National Grid to WGS84 lat/lon.

    Used when we have analysis results in BNG (e.g. a calculated route
    or constraint boundary) and need to send them back to the frontend
    map for display in WGS84.

    Parameters
    ----------
    easting : float
        Metres east of the BNG origin (e.g. 530034 for London).
    northing : float
        Metres north of the BNG origin (e.g. 180381 for London).

    Returns
    -------
    tuple[float, float]
        (latitude, longitude) in decimal degrees -- the order the
        frontend and Leaflet expect.
    """
    # TO_WGS84.transform() returns (x, y) = (longitude, latitude) because
    # of always_xy=True.  We unpack into (lon, lat) and then return
    # (lat, lon) to match the conventional geographic order that the rest
    # of the codebase and the frontend expect.
    lon, lat = TO_WGS84.transform(easting, northing)
    return lat, lon
