"""PDF report generation for route assessments.

BIG PICTURE:
    This module is the final output stage of the Digital Surveyor assessment
    pipeline. After a route has been computed, constraints identified (low
    bridges, weight limits, width restrictions), and the vehicle scored for
    suitability, this module packages everything into a polished, printable
    PDF report that a dispatcher can hand to a driver or email to a client.

    The rendering pipeline is:
        1. Collect all assessment data (route, legs, constraints, scores, etc.)
        2. Optionally generate a static route map image via Folium (a Python
           wrapper around Leaflet.js).
        3. Feed all data into a Jinja2 HTML template (route_report.html).
        4. Convert the rendered HTML into a PDF using WeasyPrint (a CSS-based
           HTML-to-PDF renderer -- no browser engine needed).

    WeasyPrint is an optional dependency. If it is not installed, PDF
    generation will raise a RuntimeError with a helpful message, but the rest
    of the application continues to work (e.g. HTML preview still available).

    The report includes:
        - A route map showing each leg in a different colour
        - Constraint tables (low bridges, weight limits, width restrictions)
        - A vehicle suitability rating: GREEN (safe), AMBER (caution), RED (blocked)
        - Street-level imagery from Mapillary for each waypoint
        - Property access assessment (can the vehicle reach the address?)
"""

import io
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Jinja2 is the templating engine that fills in the HTML skeleton with
# assessment data before it gets handed to WeasyPrint for PDF conversion.
from jinja2 import Environment, FileSystemLoader

logger = logging.getLogger(__name__)

# Resolve the templates directory relative to this file's location.
# The template lives at backend/app/templates/route_report.html.
# Using Path.resolve() ensures symlinks and relative segments are normalised.
TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _get_jinja_env() -> Environment:
    """Create a Jinja2 template environment pointing at our templates directory.

    BIG PICTURE:
        Every HTML report render starts here. The Environment object tells
        Jinja2 where to find template files on disk and how to configure
        rendering (e.g. autoescaping to prevent XSS if the HTML were ever
        served in a browser).

    Returns:
        A configured Jinja2 Environment instance.
    """
    return Environment(
        # FileSystemLoader reads templates from the given directory path.
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        # autoescape=True prevents user-supplied strings (e.g. addresses)
        # from being interpreted as HTML, avoiding injection issues.
        autoescape=True,
    )


def generate_route_report_html(
    *,
    route: dict[str, Any],
    legs: list[dict[str, Any]],
    waypoints: list[dict[str, Any]],
    vehicle: dict[str, Any],
    constraints: list[dict[str, Any]],
    score: dict[str, Any],
    street_images: dict[str, list[dict[str, Any]]] | None = None,
    property_access: dict[str, Any] | None = None,
    map_image_base64: str | None = None,
) -> str:
    """Render the complete route assessment report as an HTML string.

    BIG PICTURE:
        This is the main report assembly function. It takes the raw assessment
        data produced by the pipeline (route geometry, constraints discovered,
        vehicle scoring results, Mapillary street images) and merges it all
        into a single HTML document via the Jinja2 template. The resulting
        HTML can be:
            a) Returned directly for in-browser preview, or
            b) Passed to generate_route_report_pdf() for PDF conversion.

        The function pre-processes the data into display-friendly formats
        (e.g. converting metres to "2.4 km") so the template stays clean.

    Args:
        route: Top-level route metadata -- contains id, total_distance_m,
               total_duration_s, and other summary fields.
        legs: List of route legs. Each leg represents one segment of the
              journey (e.g. Office -> Pickup, Pickup -> Destination).
              Each leg dict includes a polyline, distance, duration, and
              a list of constraints encountered on that leg.
        waypoints: List of waypoint dicts. Typically three stops in a
                   removal job: Office (depot), Pickup, Destination.
        vehicle: The vehicle profile dict -- height, weight, width, length.
                 Used to determine which constraints actually affect the vehicle.
        constraints: Flat list of all constraints across all legs (bridges,
                     weight limits, width restrictions, etc.).
        score: The scoring result dict from the assessment engine. Contains
               overall_rating (GREEN/AMBER/RED), per-constraint scores, etc.
        street_images: Mapillary street-level images keyed by waypoint label
                       (e.g. {"Pickup": [{url, thumb_url, ...}], ...}).
                       None if no images were fetched.
        property_access: Property access assessment result dict, describing
                         whether the vehicle can physically reach/park at
                         the pickup and destination addresses. None if not assessed.
        map_image_base64: A base64-encoded route map image (generated by
                          generate_route_map_image). Embedded directly into
                          the HTML as a data URI. None if map generation failed.

    Returns:
        A fully rendered HTML string ready for display or PDF conversion.
    """
    # Initialise the Jinja2 environment and load the HTML template.
    env = _get_jinja_env()
    template = env.get_template("route_report.html")

    # Pre-process each leg into a display-friendly format.
    # The template expects human-readable distance/duration strings and
    # pre-counted constraint severities so it can render summary badges
    # (e.g. "2 RED constraints, 1 AMBER constraint") without logic.
    formatted_legs = []
    for leg in legs:
        formatted_legs.append({
            # Spread the original leg data so all fields remain available.
            **leg,
            # Convert raw metres to "2.4 km" or "850 m" for display.
            "distance_display": _format_distance(leg.get("distance_m")),
            # Convert raw seconds to "1h 23m" or "15 min" for display.
            "duration_display": _format_duration(leg.get("duration_s")),
            # Total number of constraints on this leg (all severities).
            "constraint_count": len(leg.get("constraints", [])),
            # Count of RED constraints -- vehicle is blocked, cannot pass.
            "red_count": sum(
                1 for c in leg.get("constraints", []) if c.get("severity") == "RED"
            ),
            # Count of AMBER constraints -- vehicle can pass but with caution.
            "amber_count": sum(
                1 for c in leg.get("constraints", []) if c.get("severity") == "AMBER"
            ),
        })

    # Build the full template context dictionary. Every key here becomes a
    # variable available inside route_report.html via {{ variable_name }}.
    context = {
        "route": route,
        "legs": formatted_legs,
        "waypoints": waypoints,
        "vehicle": vehicle,
        "constraints": constraints,
        "score": score,
        # Default to empty dict so the template can iterate without None checks.
        "street_images": street_images or {},
        "property_access": property_access,
        # The base64-encoded map image for the <img> tag in the template.
        "map_image": map_image_base64,
        # Pre-formatted summary strings for the report header section.
        "total_distance": _format_distance(route.get("total_distance_m")),
        "total_duration": _format_duration(route.get("total_duration_s")),
        # Human-readable timestamp for the "Report generated at" footer line.
        "generated_at": datetime.now(timezone.utc).strftime("%d %B %Y at %H:%M UTC"),
        # Overall suitability rating: GREEN, AMBER, or RED.
        "overall_rating": score.get("overall_rating", "UNKNOWN"),
        # CSS hex colour matching the rating, used for the coloured rating badge.
        # GREEN=#16a34a, AMBER=#d97706, RED=#dc2626.
        "rating_colour": _rating_colour(score.get("overall_rating", "")),
    }

    # Render the Jinja2 template with all context variables and return the
    # completed HTML string.
    return template.render(**context)


def generate_route_report_pdf(
    *,
    route: dict[str, Any],
    legs: list[dict[str, Any]],
    waypoints: list[dict[str, Any]],
    vehicle: dict[str, Any],
    constraints: list[dict[str, Any]],
    score: dict[str, Any],
    street_images: dict[str, list[dict[str, Any]]] | None = None,
    property_access: dict[str, Any] | None = None,
    map_image_base64: str | None = None,
) -> bytes:
    """Generate a PDF report for a route assessment.

    BIG PICTURE:
        This is the entry point the API layer calls when a user requests a
        downloadable PDF. It delegates to generate_route_report_html() for
        the HTML rendering, then uses WeasyPrint to convert that HTML into
        a print-quality PDF. WeasyPrint uses a CSS-based rendering engine
        (no headless browser required), which keeps the Docker image small.

        WeasyPrint is imported lazily (inside this function, not at module
        level) so that the rest of the application works even if WeasyPrint
        is not installed -- useful in development or test environments where
        PDF generation is not needed.

    Returns:
        The complete PDF file content as raw bytes, ready to be returned
        as a file download response.

    Raises:
        RuntimeError: If WeasyPrint is not installed, or if PDF rendering
                      fails for any other reason.
    """
    # First, render the HTML report using the shared HTML generation function.
    # This keeps the logic DRY -- the same template and formatting is used
    # whether the output is HTML preview or PDF download.
    html = generate_route_report_html(
        route=route,
        legs=legs,
        waypoints=waypoints,
        vehicle=vehicle,
        constraints=constraints,
        score=score,
        street_images=street_images,
        property_access=property_access,
        map_image_base64=map_image_base64,
    )

    try:
        # Lazy import: WeasyPrint is an optional dependency with heavy native
        # library requirements (cairo, pango, etc.). Importing it here means
        # the module loads successfully even when WeasyPrint is absent.
        from weasyprint import HTML

        # WeasyPrint's HTML class parses the HTML string and renders it to
        # PDF bytes using its built-in CSS layout engine. The `string=`
        # parameter tells it to read from a string rather than a URL or file.
        pdf_bytes = HTML(string=html).write_pdf()
        return pdf_bytes
    except ImportError:
        # WeasyPrint is not installed -- this is expected in some environments.
        # Log the error and raise a clear RuntimeError so the API can return
        # a meaningful error message to the user.
        logger.error("WeasyPrint not installed — PDF generation unavailable")
        raise RuntimeError("PDF generation requires WeasyPrint")
    except Exception:
        # Catch-all for any rendering failure (CSS errors, invalid HTML, etc.).
        # logger.exception() captures the full traceback for debugging.
        logger.exception("PDF generation failed")
        raise RuntimeError("PDF generation failed")


def generate_route_map_image(
    waypoints: list[dict[str, Any]],
    legs: list[dict[str, Any]],
) -> str | None:
    """Generate a static map image of the route using Folium.

    BIG PICTURE:
        The PDF report needs a visual map showing the route. This function
        uses Folium (a Python wrapper around Leaflet.js) to create a map
        with waypoint markers and coloured route polylines. Each leg of the
        journey is drawn in a different colour so the driver can visually
        distinguish the segments.

        IMPORTANT: The "image" returned is actually base64-encoded HTML, not
        a true PNG. This is because generating a real PNG screenshot of a
        Leaflet map requires a browser engine (Selenium, Playwright, etc.),
        which is too heavy for server-side use. Instead, the HTML is embedded
        as a data URI in the report. WeasyPrint renders the embedded Leaflet
        HTML during PDF conversion.

    Args:
        waypoints: List of waypoint dicts, each with "lat", "lon", and
                   optionally "label". Typically: Office, Pickup, Destination.
        legs: List of route leg dicts, each with a "polyline" field
              containing a list of [lat, lon] coordinate pairs.

    Returns:
        A base64-encoded string of the map's HTML representation, or None
        if map generation fails for any reason (missing data, import error, etc.).
    """
    try:
        import base64

        # Folium is imported inside this function (lazy import) because it
        # is only needed for map generation and may not be installed in all
        # environments.
        import folium

        # Calculate the geographic centre of all waypoints to use as the
        # initial map centre point. This ensures the map view contains all
        # stops when it first renders.
        lats = [wp["lat"] for wp in waypoints]
        lons = [wp["lon"] for wp in waypoints]
        centre_lat = sum(lats) / len(lats)
        centre_lon = sum(lons) / len(lons)

        # Create the Folium map object. zoom_start=11 gives a reasonable
        # city/region-level view for typical UK removal routes.
        # Width and height are set for the PDF layout dimensions.
        m = folium.Map(
            location=[centre_lat, centre_lon],
            zoom_start=11,
            tiles="OpenStreetMap",
            width=800,
            height=400,
        )

        # --- Add waypoint markers ---
        # Each waypoint gets a coloured marker pin on the map.
        # The colours and labels correspond to the three stops in a typical
        # removal job: Office (blue) -> Pickup (purple) -> Destination (red).
        colours = ["blue", "purple", "red"]
        labels = ["Office", "Pickup", "Destination"]
        for i, wp in enumerate(waypoints):
            # Fall back to "gray" if there are more than 3 waypoints.
            colour = colours[i] if i < len(colours) else "gray"
            # Fall back to generic "Point N" label for extra waypoints.
            label = labels[i] if i < len(labels) else f"Point {i}"
            # Create a Leaflet marker at the waypoint's coordinates.
            # The popup text appears when a user clicks the marker (useful
            # if the HTML map is viewed interactively, though in the PDF
            # it serves as a label).
            folium.Marker(
                [wp["lat"], wp["lon"]],
                popup=wp.get("label", label),
                icon=folium.Icon(color=colour),
            ).add_to(m)

        # --- Add route polylines ---
        # Each leg of the route is drawn as a coloured line on the map.
        # Different colours make it easy to distinguish segments:
        #   Leg 0 (Office -> Pickup):       blue   (#2563eb)
        #   Leg 1 (Pickup -> Destination):  purple (#7c3aed)
        #   Leg 2 (extra leg if present):   green  (#059669)
        leg_colours = ["#2563eb", "#7c3aed", "#059669"]
        for i, leg in enumerate(legs):
            # The polyline is a list of [lat, lon] pairs from the routing
            # engine (e.g. OSRM or GraphHopper).
            polyline = leg.get("polyline", [])
            if polyline:
                # Fall back to gray for any legs beyond the third.
                colour = leg_colours[i] if i < len(leg_colours) else "#6b7280"
                # Draw the polyline on the map with specified styling.
                # weight=4 makes the line thick enough to see in the PDF.
                # opacity=0.8 keeps it slightly transparent so underlying
                # map details (road names, intersections) remain visible.
                folium.PolyLine(
                    polyline,
                    color=colour,
                    weight=4,
                    opacity=0.8,
                ).add_to(m)

        # --- Render map to base64 ---
        # Ideally we would screenshot the map to a real PNG, but that
        # requires a headless browser (Selenium/Playwright) which is too
        # heavy for server-side rendering. Instead, we grab Folium's HTML
        # representation (_repr_html_) and base64-encode it. The template
        # embeds this as a data URI, and WeasyPrint renders it during PDF
        # conversion.
        html_str = m._repr_html_()
        encoded = base64.b64encode(html_str.encode("utf-8")).decode("utf-8")
        return encoded

    except Exception:
        # If anything goes wrong (missing library, bad data, etc.), log a
        # warning and return None. The report will still generate -- just
        # without the map image. This graceful degradation ensures PDF
        # generation does not fail due to a non-critical feature.
        logger.warning("Map image generation failed")
        return None


def _format_distance(metres: float | None) -> str:
    """Format a distance value in metres into a human-readable string.

    Converts raw metre values into user-friendly display strings:
        - >= 1000m becomes "X.X km" (one decimal place)
        - < 1000m  becomes "X m"   (whole number, no decimals)
        - None     becomes "N/A"

    BIG PICTURE:
        Used throughout the report to display leg distances and the total
        route distance in a format familiar to UK drivers.
    """
    if metres is None:
        # Guard against missing data -- show "N/A" rather than crashing.
        return "N/A"
    if metres >= 1000:
        # Distances of 1 km or more are shown in kilometres with one decimal.
        return f"{metres / 1000:.1f} km"
    # Short distances are shown in whole metres.
    return f"{metres:.0f} m"


def _format_duration(seconds: float | None) -> str:
    """Format a duration value in seconds into a human-readable string.

    Converts raw seconds into user-friendly display strings:
        - >= 60 mins becomes "Xh Ym"  (e.g. "1h 23m")
        - < 60 mins  becomes "X min"  (e.g. "15 min")
        - None        becomes "N/A"

    BIG PICTURE:
        Used throughout the report to display leg durations and the total
        route duration. Drivers need to know how long each segment takes.
    """
    if seconds is None:
        # Guard against missing data -- show "N/A" rather than crashing.
        return "N/A"
    # Convert seconds to whole minutes (truncated, not rounded).
    mins = int(seconds // 60)
    if mins >= 60:
        # For longer journeys, show hours and remaining minutes.
        hours = mins // 60
        remaining = mins % 60
        return f"{hours}h {remaining}m"
    # For shorter journeys (under an hour), just show minutes.
    return f"{mins} min"


def _rating_colour(rating: str) -> str:
    """Map a vehicle suitability rating to its CSS hex colour code.

    The rating system uses a traffic-light colour scheme:
        GREEN  (#16a34a) -- safe to proceed, no blocking constraints
        AMBER  (#d97706) -- proceed with caution, some constraints present
        RED    (#dc2626) -- vehicle is blocked, cannot complete route

    BIG PICTURE:
        The rating colour is used in the HTML template to render a coloured
        badge next to the overall suitability verdict (e.g. a green pill
        that says "GREEN -- Safe to proceed"). This function centralises
        the colour mapping so it stays consistent between the report and
        any other part of the system that needs these colours.

    Returns:
        A CSS hex colour string. Falls back to gray (#6b7280) for unknown
        or missing ratings.
    """
    return {
        "GREEN": "#16a34a",   # Tailwind green-600: safe to proceed
        "AMBER": "#d97706",   # Tailwind amber-600: proceed with caution
        "RED": "#dc2626",     # Tailwind red-600:   vehicle blocked
    }.get(rating, "#6b7280")  # Tailwind gray-500:  unknown / fallback
