"""
Main orchestrator for the vehicle access assessment pipeline.

BIG PICTURE:
This module is the "conductor" of the entire application. Given a UK postcode,
it runs a 7-stage pipeline to answer: "Can vehicle X safely reach this address?"
Each stage gathers a different kind of evidence (coordinates, road geometry,
elevation, road widths, turning space, route restrictions) and the final stage
combines them into a Green / Amber / Red rating per vehicle type.

The pipeline follows a cascading-fallback pattern for data sources:
  - OS MasterMap (UK Ordnance Survey, paid) → Overpass/OpenStreetMap (free)
  - LiDAR elevation tiles (high-res local files) → Open Elevation API (free)
  - HERE Routing API (paid, truck restrictions) → skip (default AMBER)

When trace_enabled=True, every decision, API call, data transform, and scoring
step is recorded into a TraceLogger, producing a detailed execution log that
the frontend trace-viewer can visualise.
"""

import asyncio
import logging
import time
from typing import Any

from app.core.config import settings
from app.core.trace import TraceLogger

# -- Import each sub-service that handles one aspect of the assessment --

# Converts postcodes like "BN1 1AB" → latitude/longitude + BNG easting/northing
from app.services.geocoding import geocode_postcode

# Calls HERE Maps truck routing API to detect height/weight/width restrictions
from app.services.here_routing import check_truck_restrictions

# LiDAR = airborne laser scanning; we use it for centimetre-accurate elevation
from app.services.lidar import find_lidar_tile, get_gradient_profile

# Free fallback for elevation when we don't have LiDAR tiles for an area
from app.services.open_elevation import get_gradient_profile_from_api

# Fetches polygon (building/road surfaces) and line (kerb edges) geometry from
# Ordnance Survey's MasterMap WFS.  get_features_wgs84 converts BNG→WGS84.
from app.services.os_features import fetch_area_features, fetch_line_features, get_features_wgs84

# Free OpenStreetMap alternative when OS API key is unavailable or returns empty
from app.services.overpass import (
    compute_road_widths_from_osm,
    fetch_osm_building_features,
    fetch_osm_road_features,
)

# Takes all gathered evidence and produces Green/Amber/Red per check per vehicle
from app.services.scoring import score_vehicle_access

# Detects dead-ends and checks if the road area is large enough for a U-turn
from app.services.turning_analysis import assess_turning_space

# Loads the vehicle catalogue (Transit Van, Luton Van, 18-t Rigid, etc.)
from app.services.vehicles import get_vehicles

# Measures road widths by finding opposing kerb-edge pairs and sampling
# perpendicular distances between them
from app.services.width_analysis import compute_road_widths

logger = logging.getLogger(__name__)


async def run_full_assessment(
    postcode: str,
    vehicle_classes: list[str] | None = None,
    trace_enabled: bool = False,
) -> dict[str, Any]:
    """
    Full assessment pipeline: postcode → Green/Amber/Red for each vehicle.

    Steps:
    1. Geocode postcode
    2. Fetch road/building features (OS MasterMap → Overpass API fallback)
    3. Get gradient profile (LiDAR → Open Elevation API fallback)
    4. Compute road widths
    5. Assess turning space (if dead-end detected)
    6. Check route restrictions via HERE (per vehicle)
    7. Score each vehicle

    Returns complete assessment with data for frontend display.
    If trace_enabled=True, includes a "trace" key with the full pipeline trace.
    """

    # ── Initialise tracing ───────────────────────────────────────────────
    # TraceLogger collects structured events for the trace-viewer UI.
    # When trace_enabled is False, all trace.xxx() calls become no-ops.
    trace = TraceLogger(postcode=postcode)
    trace.enabled = trace_enabled

    # Accumulates which data source was used for each pipeline aspect.
    # This gets included in the response so the frontend can show
    # "Data from: OS MasterMap" vs "Data from: OpenStreetMap" badges.
    data_sources: dict[str, dict[str, Any]] = {}

    # ── Step 1: Geocode ─────────────────────────────────────────────────
    # Convert a human-readable UK postcode (e.g. "BN1 1AB") into machine-
    # usable coordinates.  We need BOTH coordinate systems:
    #   - WGS84 (lat/lon) for web APIs (HERE, Overpass, elevation)
    #   - BNG (easting/northing) for OS MasterMap and LiDAR (UK national grid)
    trace.stage("1. Geocoding", "Convert UK postcode to BNG/WGS84 coordinates")
    trace.input("postcode", postcode)

    t0 = time.monotonic()
    coords = await geocode_postcode(postcode)
    geocode_ms = round((time.monotonic() - t0) * 1000, 1)

    # Unpack both coordinate systems from the geocoding result
    easting = coords["easting"]       # BNG X — metres east of grid origin
    northing = coords["northing"]     # BNG Y — metres north of grid origin
    lat = coords["latitude"]          # WGS84 latitude  (e.g. 50.82)
    lon = coords["longitude"]         # WGS84 longitude (e.g. -0.14)

    # Record this API call in the trace for the trace-viewer timeline
    trace.api_call(
        service="postcodes.io",
        url=f"https://api.postcodes.io/postcodes/{postcode}",
        status=200,
        duration_ms=geocode_ms,
        response_summary=f"lat={lat}, lon={lon}, easting={easting}, northing={northing}",
    )
    trace.output("coordinates", {
        "postcode": coords["postcode"],
        "latitude": lat,
        "longitude": lon,
        "easting": easting,
        "northing": northing,
    })
    trace.end_stage(f"Resolved to ({lat:.4f}, {lon:.4f}) / BNG ({easting}, {northing})")
    data_sources["geocoding"] = {"source": "postcodes.io", "status": "ok"}

    # ── Step 2: Fetch features (OS MasterMap with Overpass fallback) ───
    # "Features" here means geospatial vector data — polygon outlines of
    # buildings and road surfaces ("area features") plus line strings for
    # kerb edges and road centrelines ("line features").
    # This is the raw material for width analysis and turning assessment.
    trace.stage("2. Feature Fetching", "Get road geometry + building footprints")
    trace.input("search_centre", f"BNG ({easting}, {northing}), radius=200m")

    # _fetch_features_with_fallback tries OS MasterMap first (paid, high
    # detail), then falls back to Overpass/OSM (free, less detail).
    area_features, line_features, road_source = await _fetch_features_with_fallback(
        easting, northing, lat, lon, trace
    )

    area_count = len(area_features.get("features", []))
    line_count = len(line_features.get("features", []))
    trace.output("area_features", f"{area_count} polygon features (roads, buildings, paths)")
    trace.output("line_features", f"{line_count} line features (kerb edges, road centrelines)")
    trace.end_stage(f"Source: {road_source['source']} — {area_count} areas, {line_count} lines")
    data_sources["road_geometry"] = road_source

    # ── Step 3: Gradient profile (LiDAR with elevation API fallback) ──
    # Steep roads can be impassable for heavy vehicles, so we measure the
    # slope along the approach to the postcode.
    # LiDAR = Light Detection And Ranging: aircraft-mounted laser scanning
    # that gives centimetre-resolution elevation grids (Digital Terrain Model).
    trace.stage("3. Gradient Analysis", "Get elevation data for slope assessment")
    trace.input("approach_origin", f"BNG ({easting}, {northing})")

    # _get_gradient_with_fallback checks for a local LiDAR tile first
    # (high-res, offline), then falls back to a free elevation API (~30m res).
    gradient_result, gradient_source = await _get_gradient_with_fallback(
        easting, northing, lat, lon, trace
    )

    if gradient_result:
        trace.output("gradient_result", {
            "max_gradient_pct": gradient_result.get("max_gradient_pct"),
            "mean_gradient_pct": gradient_result.get("mean_gradient_pct"),
            "steep_segments": len(gradient_result.get("steep_segments", [])),
        })
        trace.end_stage(
            f"Source: {gradient_source['source']} — "
            f"max {gradient_result.get('max_gradient_pct', '?')}%, "
            f"mean {gradient_result.get('mean_gradient_pct', '?')}%"
        )
    else:
        trace.warning("No gradient data available from any source")
        trace.end_stage("No elevation data available")
    data_sources["elevation"] = gradient_source

    # ── Step 4: Compute road widths ────────────────────────────────────
    # This is one of the most critical checks: "Is the road physically
    # wide enough for this vehicle to pass through?"
    # Two very different methods depending on data source:
    #   - OS MasterMap: precise kerb-edge geometry → compute perpendicular
    #     distances between opposing edges (sub-metre accuracy)
    #   - Overpass/OSM: no kerb edges, only road centrelines → estimate
    #     width from the highway classification tag (e.g. "residential" ≈ 5.5m)
    trace.stage("4. Width Analysis", "Compute road widths from geometry")

    if line_features.get("source") == "overpass_api":
        # OSM-based path: road centrelines carry a "highway" tag (residential,
        # primary, etc.) from which we estimate a typical carriageway width.
        # Less accurate than measured kerb edges, but free and worldwide.
        trace.decision("Data source is Overpass/OSM → using estimated widths from highway tags")
        width_result = compute_road_widths_from_osm(line_features)
        trace.data_transform(
            "OSM highway tag → estimated width",
            f"{line_count} OSM road features",
            f"min={width_result.get('min_width_m', '?')}m, "
            f"max={width_result.get('max_width_m', '?')}m, "
            f"mean={width_result.get('mean_width_m', '?')}m",
        )
        data_sources["width_analysis"] = {
            "source": "osm_estimates",
            "status": "ok",
            "note": "Widths estimated from road classification",
        }
    else:
        # OS MasterMap path: we have actual kerb-edge line geometries.
        # compute_road_widths() finds opposing edge pairs and measures
        # the perpendicular distance between them at regular intervals.
        trace.decision("Data source is OS MasterMap → computing widths from opposing kerb edges")
        width_result = compute_road_widths(line_features)
        if width_result.get("error"):
            trace.warning(f"Width computation issue: {width_result['error']}")
            data_sources["width_analysis"] = {
                "source": "os_mastermap",
                "status": "degraded",
                "note": width_result["error"],
            }
        else:
            pinch_count = len(width_result.get("pinch_points", []))
            trace.data_transform(
                "Opposing kerb edge pairs → perpendicular width samples",
                f"{line_count} line features",
                f"min={width_result.get('min_width_m', '?')}m, "
                f"max={width_result.get('max_width_m', '?')}m, "
                f"mean={width_result.get('mean_width_m', '?')}m, "
                f"{pinch_count} pinch points",
            )
            data_sources["width_analysis"] = {
                "source": "os_mastermap",
                "status": "ok",
            }

    trace.output("width_result", {
        "min_width_m": width_result.get("min_width_m"),
        "max_width_m": width_result.get("max_width_m"),
        "mean_width_m": width_result.get("mean_width_m"),
        "pinch_points": len(width_result.get("pinch_points", [])),
    })
    trace.end_stage(
        f"Width range: {width_result.get('min_width_m', '?')}m – "
        f"{width_result.get('max_width_m', '?')}m"
    )

    # ── Step 5: Assess turning (per vehicle) ───────────────────────────
    # If a road is a dead-end (cul-de-sac), the vehicle must be able to
    # turn around.  This checks whether the open paved area near the
    # postcode is large enough for each vehicle's turning circle.
    trace.stage("5. Turning Space Assessment", "Check if vehicles can turn around at dead-ends")

    # Load the vehicle catalogue — each vehicle has dimensions like
    # width_m, height_m, weight_kg, and turning_radius_m.
    vehicles = get_vehicles(vehicle_classes)
    trace.input("vehicles", [
        f"{v['name']} (class={v['vehicle_class']}, turning_radius={v['turning_radius_m']}m)"
        for v in vehicles
    ])

    turning_results = {}
    for v in vehicles:
        try:
            # assess_turning_space looks at the polygon area features near
            # the postcode, checks for dead-end topology, and if found,
            # measures whether the available space fits the vehicle's
            # minimum turning radius.
            turning = assess_turning_space(
                area_features.get("features", []),
                (easting, northing),  # centre point in BNG coordinates
                v["turning_radius_m"],
            )
            turning_results[v["vehicle_class"]] = turning

            if turning and turning.get("assessed"):
                # Dead-end was detected — log the turning space check result
                trace.scoring(
                    f"Turning: {v['name']}",
                    value=turning.get("available_radius_m"),
                    threshold=turning.get("required_radius_m"),
                    rating=turning.get("rating", "?"),
                    detail=turning.get("detail", ""),
                )
            else:
                # Not a dead-end — through-road, so no U-turn needed
                trace.decision(f"{v['name']}: Not a dead-end — turning space not required")
        except Exception as e:
            logger.warning("Turning analysis failed for %s: %s", v["name"], e)
            trace.error(f"Turning analysis failed for {v['name']}: {e}")
            turning_results[v["vehicle_class"]] = None

    trace.end_stage(f"Assessed {len(vehicles)} vehicles")

    # ── Step 6: Route restrictions (parallel per vehicle via HERE) ─────
    # The HERE Routing API can compute truck routes that respect physical
    # restrictions like low bridges, weight limits, and narrow roads.
    # We run one route calculation per vehicle (in parallel) to detect
    # any restrictions along the approach route from the depot to the site.
    trace.stage("6. Route Restrictions", "Check for height/weight/width restrictions via HERE Routing")

    route_results = {}
    if settings.HERE_API_KEY:
        # The "origin" is the depot / office location from which all vehicles depart.
        # This is configured in settings (e.g. a logistics company's yard).
        origin = (settings.DEFAULT_OFFICE_LAT, settings.DEFAULT_OFFICE_LON)
        trace.input("origin_depot", f"({origin[0]}, {origin[1]})")
        trace.input("destination", f"({lat}, {lon})")
        trace.decision("HERE_API_KEY is configured — running truck restriction checks")

        # Build one async task per vehicle — each calls HERE with that vehicle's
        # specific dimensions (a 3.5m-tall box truck hits different bridges than
        # a 2m-tall Transit van).
        restriction_tasks = []
        for v in vehicles:
            trace.input(
                f"vehicle_params: {v['name']}",
                f"height={v['height_m']}m, width={v['width_m']}m, weight={v['weight_kg']}kg",
            )
            task = check_truck_restrictions(
                origin=origin,
                destination=(lat, lon),
                vehicle_height_m=v["height_m"],
                vehicle_width_m=v["width_m"],
                vehicle_weight_kg=v["weight_kg"],
            )
            restriction_tasks.append((v["vehicle_class"], v["name"], task))

        # Fire all vehicle routing requests concurrently — HERE API handles
        # parallel requests well and this saves significant wall-clock time.
        t0 = time.monotonic()
        results = await asyncio.gather(
            *[t for _, _, t in restriction_tasks],
            return_exceptions=True,  # Don't let one failure crash all others
        )
        here_ms = round((time.monotonic() - t0) * 1000, 1)

        # Process results — each vehicle gets its own route restriction check
        for i, (vc, vname, _) in enumerate(restriction_tasks):
            if isinstance(results[i], Exception):
                # One vehicle's route failed (network error, etc.) — log it
                # but continue with the others.  The scoring stage will treat
                # a missing result as "unknown" (typically AMBER).
                logger.warning("HERE routing failed for %s: %s", vc, results[i])
                trace.error(f"HERE routing failed for {vname}: {results[i]}")
                route_results[vc] = None
            else:
                r = results[i]
                route_results[vc] = r
                restrictions_found = len(r.get("restrictions", []))
                trace.api_call(
                    service=f"HERE Routing ({vname})",
                    url="https://router.hereapi.com/v8/routes",
                    status=200,
                    duration_ms=here_ms,
                    response_summary=(
                        f"route_found={r.get('route_found')}, "
                        f"restrictions={restrictions_found}, "
                        f"rating={r.get('rating')}"
                    ),
                    cached=False,
                )
                # Log individual restrictions (low bridge, weight limit, etc.)
                if restrictions_found > 0:
                    for restr in r["restrictions"]:
                        trace.warning(
                            f"HERE restriction for {vname}: "
                            f"{restr.get('type')} — {restr.get('detail')}"
                        )

        data_sources["route_restrictions"] = {"source": "here_api", "status": "ok"}
        trace.end_stage(f"Checked {len(vehicles)} vehicles via HERE ({here_ms}ms total)")
    else:
        # No HERE API key configured — we can't check route restrictions,
        # so every vehicle defaults to AMBER for this check (unknown risk).
        trace.decision("HERE_API_KEY not configured — skipping route restriction checks")
        trace.warning("All vehicles will get AMBER for route restrictions")
        data_sources["route_restrictions"] = {
            "source": "none",
            "status": "unavailable",
            "note": "HERE_API_KEY not configured",
        }
        trace.end_stage("Skipped — no HERE API key")

    # ── Step 7: Score each vehicle ─────────────────────────────────────
    # This is the "verdict" stage.  All the evidence gathered in steps 1-6
    # is fed into the scoring function, which produces:
    #   - Individual check ratings (width: GREEN, gradient: AMBER, etc.)
    #   - An overall Green/Amber/Red rating per vehicle
    #   - A confidence score and human-readable recommendation
    trace.stage("7. Vehicle Scoring", "Aggregate all checks into final ratings")

    vehicle_assessments = []
    for v in vehicles:
        trace.decision(f"Scoring {v['name']}...")

        # score_vehicle_access runs each check (width fit, gradient, turning,
        # route restrictions) and returns a structured result with per-check
        # ratings and an overall worst-case rating.
        score = score_vehicle_access(
            vehicle=v,
            width_result=width_result,
            gradient_result=gradient_result,
            turning_result=turning_results.get(v["vehicle_class"]),
            route_restrictions=route_results.get(v["vehicle_class"]),
        )

        # Log each individual check so the trace shows the scoring breakdown
        for check in score.get("checks", []):
            trace.scoring(
                check_name=f"{v['name']}: {check['name']}",
                value=check.get("value"),
                threshold=check.get("threshold"),
                rating=check["rating"],
                detail=check.get("detail", ""),
            )

        trace.output(f"score: {v['name']}", {
            "overall_rating": score["overall_rating"],
            "confidence": score.get("confidence"),
            "recommendation": score.get("recommendation"),
        })

        vehicle_assessments.append(score)

    # Determine the overall site rating — use the WORST rating across all
    # vehicles.  If any vehicle is RED, the site is RED.  If any is AMBER
    # (but none RED), the site is AMBER.  Only GREEN if all are GREEN.
    all_ratings = [va["overall_rating"] for va in vehicle_assessments]
    if "RED" in all_ratings:
        overall = "RED"
    elif "AMBER" in all_ratings:
        overall = "AMBER"
    else:
        overall = "GREEN"

    trace.decision(
        f"Overall rating = WORST of all vehicles: {all_ratings} → {overall}"
    )
    trace.end_stage(f"Overall: {overall}")

    # ── Build GeoJSON overlays for frontend ────────────────────────────
    # The frontend map (Leaflet) needs GeoJSON in WGS84 (lon/lat).
    # OS MasterMap data comes in BNG (British National Grid), so we must
    # convert.  OSM data might already have WGS84 coords stashed in a
    # private "_wgs84_coordinates" property (set during fetch).
    if line_features.get("source") == "overpass_api":
        # OSM features may already carry _wgs84_coordinates from the fetch step
        line_wgs84 = _osm_features_to_wgs84(line_features)
        area_wgs84 = _osm_features_to_wgs84(area_features)
    else:
        # OS MasterMap features are in BNG — use the projection converter
        area_wgs84 = get_features_wgs84(area_features)
        line_wgs84 = get_features_wgs84(line_features)

    # Width measurement lines are the perpendicular sampling lines drawn
    # between opposing kerb edges during width analysis — useful for
    # visualising HOW the widths were measured.
    width_lines_wgs84 = get_features_wgs84(
        width_result.get("measurement_lines_geojson", {"type": "FeatureCollection", "features": []})
    )

    # Separate area features into buildings and roads for distinct map layers.
    # "DescriptiveGroup" is an OS MasterMap attribute classifying each polygon.
    buildings = {
        "type": "FeatureCollection",
        "features": [
            f for f in area_wgs84.get("features", [])
            if f.get("properties", {}).get("DescriptiveGroup") == "Building"
        ],
    }

    roads = {
        "type": "FeatureCollection",
        "features": [
            f for f in area_wgs84.get("features", [])
            if f.get("properties", {}).get("DescriptiveGroup") == "Road Or Track"
        ],
    }

    # ── Assemble the final response payload ──────────────────────────
    result = {
        # Location info (used by frontend header + map centering)
        "postcode": coords["postcode"],
        "latitude": lat,
        "longitude": lon,
        "easting": easting,
        "northing": northing,

        # The headline verdict — worst-case across all vehicles
        "overall_rating": overall,

        # Per-vehicle assessment details (rating, checks, recommendation)
        "vehicle_assessments": vehicle_assessments,

        # Width analysis summary for the info panel
        "width_analysis": {
            "min_width_m": width_result["min_width_m"],
            "max_width_m": width_result["max_width_m"],
            "mean_width_m": width_result["mean_width_m"],
            "pinch_points": width_result.get("pinch_points", []),
        },

        # Gradient analysis summary (None if no elevation data available)
        "gradient_analysis": (
            {
                "max_gradient_pct": gradient_result["max_gradient_pct"],
                "mean_gradient_pct": gradient_result["mean_gradient_pct"],
                "steep_segments": gradient_result.get("steep_segments", []),
            }
            if gradient_result
            else None
        ),

        # Which APIs/data sources were used for each aspect — helps the
        # user understand data quality (OS MasterMap > OSM estimates, etc.)
        "data_sources": data_sources,

        # GeoJSON layers for the frontend Leaflet map
        "geojson_overlays": {
            "roads": roads,                        # Road surface polygons
            "buildings": buildings,                 # Building footprint polygons
            "road_lines": line_wgs84,              # Kerb edges / centrelines
            "width_measurements": width_lines_wgs84,  # Perpendicular sampling lines
            "gradient_profile": (                  # Elevation profile polyline
                gradient_result.get("profile_geojson") if gradient_result else None
            ),
        },
    }

    # Attach the full trace log if tracing was requested.
    # This is a large object (hundreds of events) — only included when the
    # user explicitly requests it via ?trace=true query param.
    if trace_enabled:
        result["trace"] = trace.to_dict()

    return result


# ---------------------------------------------------------------------------
# Internal helper: Fetch geospatial features with OS → Overpass fallback
# ---------------------------------------------------------------------------


async def _fetch_features_with_fallback(
    easting: float,
    northing: float,
    lat: float,
    lon: float,
    trace: TraceLogger,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Fetch road/building features with OS → Overpass fallback.

    Returns (area_features, line_features, source_info) where:
      - area_features: GeoJSON FeatureCollection of polygons (roads, buildings)
      - line_features: GeoJSON FeatureCollection of lines (kerb edges)
      - source_info: dict describing which data source was used
    """

    # Try OS MasterMap first if we have an API key.
    # OS MasterMap is the gold standard for UK geospatial data — it provides
    # sub-metre-accurate kerb edge geometries, individual building footprints,
    # and classified features (road, path, building, etc.)
    if settings.OS_API_KEY:
        trace.decision("OS_API_KEY is configured — trying OS MasterMap first")
        try:
            t0 = time.monotonic()
            # Fetch area (polygon) and line features concurrently — they're
            # independent WFS requests to the same API.
            area_features, line_features = await asyncio.gather(
                fetch_area_features(easting, northing),    # buildings, road surfaces
                fetch_line_features(easting, northing),    # kerb edges, centrelines
            )
            os_ms = round((time.monotonic() - t0) * 1000, 1)

            has_areas = len(area_features.get("features", [])) > 0
            has_lines = len(line_features.get("features", [])) > 0

            # Record both API calls in the trace timeline
            trace.api_call(
                service="OS MasterMap (areas)",
                url="https://api.os.uk/features/v1/wfs",
                params={"typeNames": "Topography_TopographicArea", "bbox": f"centred on ({easting}, {northing})"},
                status=200,
                duration_ms=os_ms,
                response_summary=f"{len(area_features.get('features', []))} area features",
            )
            trace.api_call(
                service="OS MasterMap (lines)",
                url="https://api.os.uk/features/v1/wfs",
                params={"typeNames": "Topography_TopographicLine", "bbox": f"centred on ({easting}, {northing})"},
                status=200,
                duration_ms=os_ms,
                response_summary=f"{len(line_features.get('features', []))} line features",
            )

            if has_areas or has_lines:
                # OS MasterMap returned useful data — use it
                source_info = {"source": "os_mastermap", "status": "ok"}
                trace.decision(f"OS MasterMap returned data — using it (areas={has_areas}, lines={has_lines})")
                return area_features, line_features, source_info

            # OS returned empty — could happen for remote areas not yet mapped.
            # Fall through to the Overpass fallback below.
            trace.decision("OS MasterMap returned empty results — falling back to Overpass")
            logger.info("OS API returned empty results, falling back to Overpass")
        except Exception as exc:
            # Network error, auth failure, etc. — fall through to Overpass
            trace.error(f"OS Features API error: {exc}")
            trace.decision("OS MasterMap failed — falling back to Overpass")
            logger.warning("OS Features API error (%s), falling back to Overpass", exc)
    else:
        # No OS API key — this is common for development/free-tier deployments
        trace.decision("OS_API_KEY not configured — using free Overpass API")

    # ── Fallback: Overpass API (free, no key, worldwide) ──────────────
    # Overpass queries the OpenStreetMap database.  OSM data is crowd-sourced
    # and generally less detailed than OS MasterMap (no kerb edges, coarser
    # building outlines), but it's free and covers the whole world.
    logger.info("Using Overpass API for road/building data")
    t0 = time.monotonic()
    # Note: Overpass uses WGS84 (lat/lon), not BNG (easting/northing)
    line_features, area_features = await asyncio.gather(
        fetch_osm_road_features(lat, lon),       # roads as LineString
        fetch_osm_building_features(lat, lon),    # buildings as Polygon
    )
    overpass_ms = round((time.monotonic() - t0) * 1000, 1)

    trace.api_call(
        service="Overpass API (roads)",
        url="https://overpass-api.de/api/interpreter",
        status=200,
        duration_ms=overpass_ms,
        response_summary=f"{len(line_features.get('features', []))} road features",
    )
    trace.api_call(
        service="Overpass API (buildings)",
        url="https://overpass-api.de/api/interpreter",
        status=200,
        duration_ms=overpass_ms,
        response_summary=f"{len(area_features.get('features', []))} building features",
    )

    has_features = (
        len(line_features.get("features", [])) > 0
        or len(area_features.get("features", [])) > 0
    )

    if has_features:
        source_info = {
            "source": "openstreetmap",
            "status": "ok",
            "note": "Using free OpenStreetMap data via Overpass API",
        }
    else:
        # Very remote area or OSM coverage gap — the assessment will
        # still run but width/turning analyses may be unreliable.
        source_info = {
            "source": "openstreetmap",
            "status": "degraded",
            "note": "Overpass API returned no features for this area",
        }
        trace.warning("Overpass API returned no features — map data may be sparse here")

    return area_features, line_features, source_info


# ---------------------------------------------------------------------------
# Internal helper: Get gradient/slope data with LiDAR → API fallback
# ---------------------------------------------------------------------------


async def _get_gradient_with_fallback(
    easting: float,
    northing: float,
    lat: float,
    lon: float,
    trace: TraceLogger,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Get gradient profile with LiDAR → elevation API fallback.

    Returns (gradient_result, source_info) where gradient_result is None
    if no elevation data is available from any source.
    """

    # Check if we have a local LiDAR DTM (Digital Terrain Model) tile
    # that covers this location.  LiDAR tiles are ~1m resolution and give
    # the most accurate slope measurements.  They're stored as GeoTIFF
    # files on disk (typically downloaded from Environment Agency open data).
    tile_path = find_lidar_tile(easting, northing, settings.LIDAR_TILES_PATH)

    if tile_path:
        trace.decision(f"LiDAR tile found: {tile_path}")
        try:
            # Build a simple 100m approach path heading north from the postcode.
            # NOTE: This is a known simplification — ideally we'd sample along
            # the actual road direction, but for now we always go north.
            approach_path = [
                (easting, northing),             # start: the postcode location
                (easting, northing + 100),       # end: 100m due north
            ]
            trace.input("approach_path", f"({easting}, {northing}) → ({easting}, {northing + 100}) [100m NORTH]")
            trace.warning("BUG: approach always samples 100m NORTH regardless of actual road direction")

            # get_gradient_profile reads elevation values from the GeoTIFF
            # along the approach path and computes gradients between points.
            t0 = time.monotonic()
            gradient_result = get_gradient_profile(approach_path, tile_path)
            lidar_ms = round((time.monotonic() - t0) * 1000, 1)

            trace.api_call(
                service="LiDAR DTM (local file)",
                url=str(tile_path),
                status=200,
                duration_ms=lidar_ms,
                response_summary=(
                    f"max_gradient={gradient_result.get('max_gradient_pct', '?')}%, "
                    f"mean={gradient_result.get('mean_gradient_pct', '?')}%"
                ),
            )

            source_info = {
                "source": "lidar_dtm",
                "status": "ok",
                "resolution": "1m",  # LiDAR DTM tiles are typically 1m per pixel
            }
            return gradient_result, source_info
        except Exception as e:
            # LiDAR file might be corrupt, wrong CRS, etc. — fall through
            trace.error(f"LiDAR gradient analysis failed: {e}")
            logger.warning("LiDAR gradient analysis failed: %s", e)
    else:
        trace.decision(f"No LiDAR tile found for BNG ({easting}, {northing}) — using elevation API fallback")

    # ── Fallback: Free elevation API (SRTM-based, ~30m resolution) ────
    # This uses a public API that returns elevation values from NASA's
    # Shuttle Radar Topography Mission data.  It's ~30m resolution — fine
    # for detecting steep hills but won't catch small dips/bumps.
    logger.info("No LiDAR tile, using elevation API fallback")
    try:
        # Build a 100m approach path in WGS84 coordinates.
        # 0.0009 degrees latitude ≈ 100m at UK latitudes (~51°N).
        approach_path_wgs84 = [
            (lat, lon),
            (lat + 0.0009, lon),  # ~100m north
        ]
        trace.input("approach_path_wgs84", f"({lat}, {lon}) → ({lat + 0.0009}, {lon}) [~100m north]")

        # Interpolate sample points along the path — the elevation API
        # gives one elevation value per point, so more points = smoother
        # gradient profile.
        n_points = 10
        points = []
        for i in range(n_points + 1):
            frac = i / n_points  # 0.0, 0.1, 0.2, ... 1.0
            p_lat = approach_path_wgs84[0][0] + frac * (approach_path_wgs84[1][0] - approach_path_wgs84[0][0])
            p_lon = approach_path_wgs84[0][1] + frac * (approach_path_wgs84[1][1] - approach_path_wgs84[0][1])
            points.append((p_lat, p_lon))

        trace.data_transform(
            "Interpolate elevation sample points",
            f"2 endpoints",
            f"{len(points)} sample points along 100m approach",
        )

        t0 = time.monotonic()
        gradient_result = await get_gradient_profile_from_api(points)
        api_ms = round((time.monotonic() - t0) * 1000, 1)

        if gradient_result.get("error"):
            # API returned an error (rate limit, service down, etc.)
            trace.error(f"Elevation API error: {gradient_result['error']}")
            source_info = {
                "source": "elevation_api",
                "status": "degraded",
                "note": gradient_result["error"],
            }
            return None, source_info

        trace.api_call(
            service="Elevation API",
            url="https://api.open-meteo.com/v1/elevation",
            status=200,
            duration_ms=api_ms,
            response_summary=(
                f"max_gradient={gradient_result.get('max_gradient_pct', '?')}%, "
                f"mean={gradient_result.get('mean_gradient_pct', '?')}%"
            ),
        )

        source_info = {
            "source": "elevation_api",
            "status": "ok",
            "resolution": "~30m (SRTM)",
            "note": "Using free elevation API (lower resolution than LiDAR)",
        }
        return gradient_result, source_info

    except Exception as e:
        # Total failure — no elevation data at all.  The assessment will
        # still run; gradient checks will simply be skipped in scoring.
        trace.error(f"Elevation API fallback failed: {e}")
        logger.warning("Elevation API fallback failed: %s", e)
        source_info = {
            "source": "none",
            "status": "unavailable",
            "note": f"No elevation data available: {e}",
        }
        return None, source_info


# ---------------------------------------------------------------------------
# Internal helper: Convert OSM features from BNG back to WGS84
# ---------------------------------------------------------------------------


def _osm_features_to_wgs84(feature_collection: dict[str, Any]) -> dict[str, Any]:
    """Convert OSM features from BNG back to WGS84 for frontend display.

    When Overpass/OSM features are fetched, their coordinates are stored in
    BNG (British National Grid) for consistency with the OS MasterMap path.
    But the frontend Leaflet map expects WGS84 (longitude, latitude).

    Some features carry a "_wgs84_coordinates" property (stashed during fetch)
    which we prefer since it avoids a second coordinate transformation.
    Otherwise we convert BNG → WGS84 on the fly.
    """
    # Lazy import to avoid circular dependency — geocoding module provides
    # the BNG → WGS84 conversion function
    from app.services.geocoding import bng_to_latlng

    features = feature_collection.get("features", [])
    transformed = []

    for feature in features:
        # Shallow copy so we don't mutate the original feature dict
        new_feature = {**feature}
        props = feature.get("properties", {})
        geom = feature.get("geometry", {})
        geom_type = geom.get("type", "")

        # Check if the fetch step already stashed WGS84 coords
        wgs84_coords = props.get("_wgs84_coordinates")
        if wgs84_coords and geom_type == "LineString":
            # Use the pre-computed WGS84 coordinates directly
            new_feature["geometry"] = {
                "type": "LineString",
                "coordinates": wgs84_coords,
            }
        elif geom_type == "LineString":
            # Convert each coordinate pair from BNG (easting, northing)
            # to WGS84 [longitude, latitude] — note GeoJSON uses [lon, lat] order
            coords = geom.get("coordinates", [])
            new_feature["geometry"] = {
                "type": "LineString",
                "coordinates": [
                    [lon, lat]
                    for e, n in coords
                    for lat, lon in [bng_to_latlng(e, n)]
                ],
            }
        elif geom_type == "Polygon":
            # Polygons have nested rings: [outer_ring, hole1, hole2, ...]
            # Each ring is a list of coordinate pairs.
            coords = geom.get("coordinates", [])
            new_rings = []
            for ring in coords:
                new_rings.append([
                    [lon, lat]
                    for e, n in ring
                    for lat, lon in [bng_to_latlng(e, n)]
                ])
            new_feature["geometry"] = {
                "type": "Polygon",
                "coordinates": new_rings,
            }

        # Strip internal properties (prefixed with "_") — these are
        # implementation details not needed by the frontend.
        new_props = {k: v for k, v in props.items() if not k.startswith("_")}
        new_feature["properties"] = new_props
        transformed.append(new_feature)

    return {
        "type": "FeatureCollection",
        "features": transformed,
    }
