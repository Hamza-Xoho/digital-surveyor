"""Parking suspension prompts — detect CPZ zones and council contact info.

Detects controlled parking zones from OSM parking:zone tags near
pickup/destination locations. Provides council contact information
for arranging parking bay suspensions when needed for removal jobs.
"""

import logging
from typing import Any

import httpx

from app.core.api_quotas import quota_manager
from app.services.cache import get_cached, set_cached

logger = logging.getLogger(__name__)

CACHE_PREFIX = "parking_cpz"
CACHE_TTL_DAYS = 30

# Council contacts for common London boroughs and other areas
# In production, this would be a database table maintained via ETL
COUNCIL_CONTACTS: dict[str, dict[str, str]] = {
    "Camden": {
        "council": "London Borough of Camden",
        "phone": "020 7974 4444",
        "url": "https://www.camden.gov.uk/parking-suspensions",
    },
    "Westminster": {
        "council": "City of Westminster",
        "phone": "020 7641 2000",
        "url": "https://www.westminster.gov.uk/parking/suspensions",
    },
    "Islington": {
        "council": "London Borough of Islington",
        "phone": "020 7527 2000",
        "url": "https://www.islington.gov.uk/parking/parking-suspensions",
    },
    "Brighton and Hove": {
        "council": "Brighton & Hove City Council",
        "phone": "01273 290000",
        "url": "https://www.brighton-hove.gov.uk/parking/suspensions",
    },
    "Horsham": {
        "council": "Horsham District Council",
        "phone": "01403 215100",
        "url": "https://www.horsham.gov.uk/parking",
    },
}


async def detect_parking_restrictions(
    lat: float,
    lon: float,
    radius_m: float = 50.0,
) -> dict[str, Any]:
    """Detect parking restrictions near a location using OSM data.

    Queries Overpass for parking:lane, parking:zone, and restriction
    tags within the specified radius.

    Returns:
        Dict with restriction type, CPZ name if applicable,
        and council contact information.
    """
    cache_key = f"{CACHE_PREFIX}:{lat:.5f},{lon:.5f}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    result: dict[str, Any] = {
        "has_restrictions": False,
        "cpz_zone": None,
        "restriction_type": None,
        "council": None,
        "suspension_required": False,
        "detail": "No parking restrictions detected",
    }

    if not quota_manager.check("overpass"):
        logger.debug("Overpass API quota reached, skipping parking restriction check")
        set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
        return result

    try:
        # Query OSM for parking restrictions near the location
        query = f"""
        [out:json][timeout:10];
        (
          way["parking:lane"](around:{radius_m},{lat},{lon});
          way["parking:condition"](around:{radius_m},{lat},{lon});
          node["amenity"="parking"](around:{radius_m},{lat},{lon});
          relation["parking:zone"](around:{radius_m},{lat},{lon});
        );
        out tags;
        """
        resp = httpx.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=10.0,
        )
        resp.raise_for_status()
        elements = resp.json().get("elements", [])

        if not elements:
            set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
            return result

        # Analyse parking tags
        restrictions: list[str] = []
        cpz_zone: str | None = None

        for elem in elements:
            tags = elem.get("tags", {})

            # Check parking:lane tags
            for side in ("left", "right", "both"):
                lane_key = f"parking:lane:{side}"
                if tags.get(lane_key) in ("no_parking", "no_stopping", "restricted"):
                    restrictions.append(f"{side}: {tags[lane_key]}")

            # Check for parking zone
            if "parking:zone" in tags:
                cpz_zone = tags["parking:zone"]
            if "name" in tags and "cpz" in tags.get("name", "").lower():
                cpz_zone = tags["name"]

            # Check parking conditions
            if "parking:condition" in tags:
                restrictions.append(tags["parking:condition"])

        if restrictions or cpz_zone:
            result["has_restrictions"] = True
            result["restriction_type"] = ", ".join(restrictions) if restrictions else "CPZ"
            result["cpz_zone"] = cpz_zone
            result["suspension_required"] = True
            result["detail"] = (
                f"Parking restrictions detected: {result['restriction_type']}. "
                f"{'CPZ zone: ' + cpz_zone + '. ' if cpz_zone else ''}"
                f"A parking bay suspension may be required for the removal vehicle."
            )

            # Try to match council
            result["council"] = _find_council(lat, lon)

    except Exception:
        logger.debug("Parking restriction detection failed for %f,%f", lat, lon)
        result["detail"] = "Parking restriction check unavailable"

    set_cached(cache_key, result, ttl_days=CACHE_TTL_DAYS)
    return result


def _find_council(lat: float, lon: float) -> dict[str, str] | None:
    """Find the local council for a location.

    Uses a simple bounding-box lookup. In production, this would query
    a boundary polygon table from OS Boundary-Line data.
    """
    # Simple heuristic: Brighton area
    if 50.7 < lat < 50.9 and -0.3 < lon < 0.0:
        return COUNCIL_CONTACTS.get("Brighton and Hove")
    # Horsham area
    if 50.9 < lat < 51.2 and -0.5 < lon < -0.2:
        return COUNCIL_CONTACTS.get("Horsham")
    # Central London
    if 51.4 < lat < 51.6 and -0.2 < lon < 0.0:
        return COUNCIL_CONTACTS.get("Camden")

    return None


def get_suspension_advice(
    restrictions: dict[str, Any],
) -> dict[str, Any]:
    """Generate suspension advice from detected restrictions.

    Returns structured advice including lead time, cost estimate,
    and application steps.
    """
    if not restrictions.get("suspension_required"):
        return {
            "required": False,
            "summary": "No parking suspension required at this location.",
        }

    council = restrictions.get("council")
    council_name = council["council"] if council else "local council"
    council_phone = council["phone"] if council else "check council website"

    return {
        "required": True,
        "lead_time_days": 5,
        "estimated_cost_gbp": "20-60",
        "steps": [
            f"Contact {council_name} ({council_phone}) at least 5 working days before the move.",
            "Request a parking bay suspension for the removal vehicle.",
            "Provide the exact address, date, and expected duration.",
            "Pay the suspension fee (typically £20-£60 per day).",
            "Cones will be placed to reserve the space before the move date.",
        ],
        "council": council,
        "summary": (
            f"Parking suspension required. Contact {council_name} "
            f"at least 5 working days before the move. "
            f"Estimated cost: £20-£60."
        ),
    }
