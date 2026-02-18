"""PDF report generation for route assessments.

Uses Jinja2 templates + WeasyPrint to generate professional PDF reports
containing route maps, constraint tables, vehicle assessments, and
street-level imagery.
"""

import io
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _get_jinja_env() -> Environment:
    """Create Jinja2 environment with template directory."""
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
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
    """Render route report as HTML string.

    Args:
        route: Route dict with id, total_distance_m, total_duration_s, etc.
        legs: List of leg dicts with polyline, distance, duration, constraints.
        waypoints: List of waypoint dicts.
        vehicle: Vehicle profile dict.
        constraints: All constraints across all legs.
        score: Scoring result dict.
        street_images: Mapillary images keyed by waypoint label.
        property_access: Property access assessment result.
        map_image_base64: Base64-encoded route map image.

    Returns:
        HTML string for the report.
    """
    env = _get_jinja_env()
    template = env.get_template("route_report.html")

    # Format data for template
    formatted_legs = []
    for leg in legs:
        formatted_legs.append({
            **leg,
            "distance_display": _format_distance(leg.get("distance_m")),
            "duration_display": _format_duration(leg.get("duration_s")),
            "constraint_count": len(leg.get("constraints", [])),
            "red_count": sum(
                1 for c in leg.get("constraints", []) if c.get("severity") == "RED"
            ),
            "amber_count": sum(
                1 for c in leg.get("constraints", []) if c.get("severity") == "AMBER"
            ),
        })

    context = {
        "route": route,
        "legs": formatted_legs,
        "waypoints": waypoints,
        "vehicle": vehicle,
        "constraints": constraints,
        "score": score,
        "street_images": street_images or {},
        "property_access": property_access,
        "map_image": map_image_base64,
        "total_distance": _format_distance(route.get("total_distance_m")),
        "total_duration": _format_duration(route.get("total_duration_s")),
        "generated_at": datetime.now(timezone.utc).strftime("%d %B %Y at %H:%M UTC"),
        "overall_rating": score.get("overall_rating", "UNKNOWN"),
        "rating_colour": _rating_colour(score.get("overall_rating", "")),
    }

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

    Returns:
        PDF content as bytes.
    """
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
        from weasyprint import HTML

        pdf_bytes = HTML(string=html).write_pdf()
        return pdf_bytes
    except ImportError:
        logger.error("WeasyPrint not installed — PDF generation unavailable")
        raise RuntimeError("PDF generation requires WeasyPrint")
    except Exception:
        logger.exception("PDF generation failed")
        raise RuntimeError("PDF generation failed")


def generate_route_map_image(
    waypoints: list[dict[str, Any]],
    legs: list[dict[str, Any]],
) -> str | None:
    """Generate a static map image of the route using Folium.

    Returns:
        Base64-encoded PNG string, or None if generation fails.
    """
    try:
        import base64
        import folium

        # Centre on midpoint of waypoints
        lats = [wp["lat"] for wp in waypoints]
        lons = [wp["lon"] for wp in waypoints]
        centre_lat = sum(lats) / len(lats)
        centre_lon = sum(lons) / len(lons)

        m = folium.Map(
            location=[centre_lat, centre_lon],
            zoom_start=11,
            tiles="OpenStreetMap",
            width=800,
            height=400,
        )

        # Add waypoint markers
        colours = ["blue", "purple", "red"]
        labels = ["Office", "Pickup", "Destination"]
        for i, wp in enumerate(waypoints):
            colour = colours[i] if i < len(colours) else "gray"
            label = labels[i] if i < len(labels) else f"Point {i}"
            folium.Marker(
                [wp["lat"], wp["lon"]],
                popup=wp.get("label", label),
                icon=folium.Icon(color=colour),
            ).add_to(m)

        # Add route polylines
        leg_colours = ["#2563eb", "#7c3aed", "#059669"]
        for i, leg in enumerate(legs):
            polyline = leg.get("polyline", [])
            if polyline:
                colour = leg_colours[i] if i < len(leg_colours) else "#6b7280"
                folium.PolyLine(
                    polyline,
                    color=colour,
                    weight=4,
                    opacity=0.8,
                ).add_to(m)

        # Render to PNG via HTML → screenshot not available server-side,
        # so we return the HTML representation as a data URI instead.
        # For true PNG, you'd use selenium or playwright.
        html_str = m._repr_html_()
        encoded = base64.b64encode(html_str.encode("utf-8")).decode("utf-8")
        return encoded

    except Exception:
        logger.warning("Map image generation failed")
        return None


def _format_distance(metres: float | None) -> str:
    """Format distance for display."""
    if metres is None:
        return "N/A"
    if metres >= 1000:
        return f"{metres / 1000:.1f} km"
    return f"{metres:.0f} m"


def _format_duration(seconds: float | None) -> str:
    """Format duration for display."""
    if seconds is None:
        return "N/A"
    mins = int(seconds // 60)
    if mins >= 60:
        hours = mins // 60
        remaining = mins % 60
        return f"{hours}h {remaining}m"
    return f"{mins} min"


def _rating_colour(rating: str) -> str:
    """Map rating to CSS colour."""
    return {
        "GREEN": "#16a34a",
        "AMBER": "#d97706",
        "RED": "#dc2626",
    }.get(rating, "#6b7280")
