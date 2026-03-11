# =============================================================================
# BIG PICTURE
# =============================================================================
# This module defines the Pydantic schemas for geospatial data used throughout
# the Digital Surveyor backend.  Three schemas live here:
#
#   1. Coordinate  -- A single geographic point stored in *two* coordinate
#      systems simultaneously: WGS84 (latitude / longitude, the system GPS
#      and web maps use) and British National Grid (BNG, EPSG:27700, which
#      uses eastings / northings measured in metres from an origin south-west
#      of the Isles of Scilly).  Keeping both representations avoids repeated
#      conversions: the frontend and mapping libraries want lat/lon, while
#      UK-specific services (Ordnance Survey APIs, distance calculations)
#      need BNG.
#
#   2. BoundingBox  -- A rectangular search area defined by its south-west
#      and north-east corners in BNG metres.  The class provides two helper
#      methods: one to construct a box from a centre point and a radius, and
#      one to serialise the box into the comma-separated string format that
#      the Ordnance Survey Data Hub WFS API expects.
#
#   3. GeoJSONResponse  -- A thin wrapper matching the GeoJSON
#      FeatureCollection spec (RFC 7946), used as the response model for
#      API endpoints that return map features.
#
# Coordinate systems in play:
#   - WGS84 / EPSG:4326  -- Global standard used by GPS.  Units are degrees
#     of latitude and longitude.  Good for display, poor for distance maths
#     because one degree of longitude varies with latitude.
#   - British National Grid / EPSG:27700  -- A Transverse Mercator projection
#     optimised for Great Britain.  Units are metres, so distances, areas, and
#     bounding boxes can be calculated with simple arithmetic (no spherical
#     trigonometry required).
# =============================================================================

from typing import Any

from pydantic import BaseModel


class Coordinate(BaseModel):
    """A geographic point carrying both WGS84 and BNG representations.

    Storing both systems avoids repeated coordinate transformations:
    - latitude / longitude  are used by the frontend map (Leaflet) and by
      third-party routing APIs (HERE, Google) that expect WGS84.
    - easting / northing    are used by Ordnance Survey APIs, bounding-box
      construction, and any calculation that needs accurate metric distances
      within the UK.
    """

    # WGS84 (EPSG:4326) -- decimal degrees.
    # latitude  runs -90 .. +90  (north positive).
    # longitude runs -180 .. +180 (east positive).
    # Example: central London is roughly (51.5074, -0.1278).
    latitude: float
    longitude: float

    # British National Grid (EPSG:27700) -- metres from the grid origin.
    # easting  increases eastward;  northing increases northward.
    # Example: the same London point is roughly (530034, 180381).
    easting: float
    northing: float


class BoundingBox(BaseModel):
    """An axis-aligned rectangle in BNG metres, used to define spatial queries.

    Ordnance Survey WFS endpoints accept a bounding box to limit the area
    returned.  Because BNG is a metric projection, building a box from a
    centre point + radius is just addition / subtraction -- no trigonometry
    or Earth-radius constants needed.

    Fields define the south-west corner (min_easting, min_northing) and the
    north-east corner (max_easting, max_northing) of the rectangle.
    """

    # South-west corner (lower-left) of the bounding box.
    min_easting: float   # Westernmost edge, in BNG metres
    min_northing: float  # Southernmost edge, in BNG metres

    # North-east corner (upper-right) of the bounding box.
    max_easting: float   # Easternmost edge, in BNG metres
    max_northing: float  # Northernmost edge, in BNG metres

    @classmethod
    def from_centre(cls, easting: float, northing: float, radius: int = 200) -> "BoundingBox":
        """Create a square bounding box centred on a BNG point.

        Because BNG coordinates are in metres, we can simply add and subtract
        the radius to get a square whose sides are 2 * radius metres long.
        The default radius of 200 m gives a 400 m x 400 m search area, which
        is a sensible neighbourhood around a survey point for fetching nearby
        Ordnance Survey features (roads, buildings, boundaries, etc.).

        Args:
            easting:  Centre point easting in BNG metres.
            northing: Centre point northing in BNG metres.
            radius:   Half-width of the square in metres (default 200).

        Returns:
            A BoundingBox spanning ``radius`` metres in each direction from
            the centre.
        """
        return cls(
            min_easting=easting - radius,
            min_northing=northing - radius,
            max_easting=easting + radius,
            max_northing=northing + radius,
        )

    def to_wfs_bbox(self) -> str:
        """Serialise the bounding box into the string format required by OS
        Data Hub WFS ``GetFeature`` requests.

        The Ordnance Survey WFS API expects a ``bbox`` query parameter in the
        form ``minx,miny,maxx,maxy,CRS`` where minx/miny is the south-west
        corner and maxx/maxy is the north-east corner.  We append the spatial
        reference system identifier ``EPSG:27700`` so the server knows these
        values are BNG metres, not WGS84 degrees.

        Returns:
            A comma-separated string like
            ``"529834,180181,530234,180581,EPSG:27700"``.
        """
        return (
            f"{self.min_easting},{self.min_northing},"
            f"{self.max_easting},{self.max_northing},EPSG:27700"
        )


class GeoJSONResponse(BaseModel):
    """Response model for endpoints that return map features.

    Follows the GeoJSON FeatureCollection structure defined by RFC 7946.
    The ``type`` field is always ``"FeatureCollection"`` and ``features``
    holds an array of GeoJSON Feature objects (each with geometry and
    properties).

    ``feature_count`` is a convenience field (not part of the GeoJSON spec)
    added so the frontend can display a count without iterating the list.
    """

    # GeoJSON requires this discriminator field to be "FeatureCollection".
    type: str = "FeatureCollection"

    # The array of GeoJSON Feature dicts.  Each dict typically contains:
    #   "type": "Feature",
    #   "geometry": { "type": "Polygon", "coordinates": [...] },
    #   "properties": { ... }
    # Typed as list[dict[str, Any]] rather than a stricter model because
    # features come from external APIs (OS Data Hub, Overpass) whose schemas
    # vary by layer, and we pass them through to the frontend unchanged.
    features: list[dict[str, Any]] = []

    # Total number of features in the response.  Duplicates len(features)
    # for convenience so the frontend can show "Found N features" without
    # re-counting.  Defaults to 0 for empty results.
    feature_count: int = 0
