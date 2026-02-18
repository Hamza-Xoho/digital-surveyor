"""ETL: OSM UK-wide restrictions → Constraint table.

Bulk-queries Overpass for all maxheight, maxweight, maxwidth tagged ways
in the UK (Great Britain bounding box). Converts to Constraint records.

Usage:
    docker compose exec backend python -m app.etl.osm_restrictions

This is a large query — expect 5-10 minutes on first run.
Subsequent runs update existing records (idempotent via source_id).
"""

import argparse
import logging
import sys

import httpx
from sqlmodel import Session, select

from app.core.db import engine
from app.models import Constraint

logger = logging.getLogger(__name__)

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
SOURCE_NAME = "osm"

# Great Britain bounding box (lat_min, lon_min, lat_max, lon_max)
GB_BBOX = "49.9,-6.5,58.7,1.8"


def _build_query(restriction_type: str) -> str:
    """Build Overpass query for a specific restriction type."""
    return f"""
    [out:json][timeout:300][bbox:{GB_BBOX}];
    way["{restriction_type}"];
    out center tags;
    """


def _fetch_restrictions(restriction_type: str) -> list[dict]:
    """Fetch all ways with a specific restriction tag from Overpass."""
    query = _build_query(restriction_type)
    logger.info("Querying Overpass for %s restrictions...", restriction_type)

    try:
        with httpx.Client(timeout=300.0) as client:
            resp = client.post(OVERPASS_URL, data={"data": query})
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.error("Overpass query failed for %s: %s", restriction_type, e)
        return []

    elements = data.get("elements", [])
    logger.info("Found %d %s restrictions", len(elements), restriction_type)
    return elements


def _parse_metric(value: str) -> float | None:
    """Parse OSM metric value."""
    try:
        cleaned = value.strip().lower()
        for suffix in ("m", "t", "kg", "metres", "meters", "tonnes", "tons"):
            cleaned = cleaned.removesuffix(suffix).strip()
        return float(cleaned)
    except (ValueError, AttributeError):
        return None


def _element_to_constraint(element: dict, restriction_type: str) -> dict | None:
    """Convert an Overpass element to a constraint dict."""
    way_id = element.get("id")
    tags = element.get("tags", {})
    center = element.get("center", {})

    lat = center.get("lat")
    lon = center.get("lon")

    if not lat or not lon:
        return None

    value = _parse_metric(tags.get(restriction_type, ""))
    if value is None:
        return None

    name = tags.get("name", "")
    highway = tags.get("highway", "")
    bridge = tags.get("bridge") == "yes"
    tunnel = tags.get("tunnel") == "yes"

    # Build description
    parts = []
    if bridge:
        parts.append("Bridge")
    elif tunnel:
        parts.append("Tunnel")

    if restriction_type == "maxheight":
        parts.append(f"height limit {value}m")
        constraint_type = "height"
    elif restriction_type == "maxweight":
        parts.append(f"weight limit {value}t")
        constraint_type = "weight"
    elif restriction_type == "maxwidth":
        parts.append(f"width limit {value}m")
        constraint_type = "width"
    else:
        return None

    if name:
        parts.append(f"at {name}")
    if highway:
        parts.append(f"({highway})")

    record = {
        "constraint_type": constraint_type,
        "source_id": f"osm:way:{way_id}",
        "latitude": lat,
        "longitude": lon,
        "osm_way_id": way_id,
        "description": " ".join(parts)[:500],
    }

    if restriction_type == "maxheight":
        record["max_height_m"] = value
    elif restriction_type == "maxweight":
        record["max_weight_kg"] = value * 1000  # tonnes → kg
    elif restriction_type == "maxwidth":
        record["max_width_m"] = value

    return record


def fetch_all_restrictions() -> list[dict]:
    """Fetch all restriction types from Overpass."""
    all_records = []

    for tag in ("maxheight", "maxweight", "maxwidth"):
        elements = _fetch_restrictions(tag)
        for element in elements:
            record = _element_to_constraint(element, tag)
            if record:
                all_records.append(record)

    return all_records


def upsert_restrictions(records: list[dict], dry_run: bool = False) -> dict[str, int]:
    """Upsert OSM restriction records into Constraint table."""
    stats = {"created": 0, "updated": 0, "skipped": 0}

    with Session(engine) as session:
        for record in records:
            source_id = record.get("source_id")
            if not source_id:
                stats["skipped"] += 1
                continue

            existing = session.exec(
                select(Constraint).where(Constraint.source_id == source_id)
            ).first()

            if existing:
                existing.latitude = record["latitude"]
                existing.longitude = record["longitude"]
                existing.max_height_m = record.get("max_height_m", existing.max_height_m)
                existing.max_weight_kg = record.get("max_weight_kg", existing.max_weight_kg)
                existing.max_width_m = record.get("max_width_m", existing.max_width_m)
                existing.description = record["description"]
                existing.osm_way_id = record.get("osm_way_id")
                if not dry_run:
                    session.add(existing)
                stats["updated"] += 1
            else:
                constraint = Constraint(
                    constraint_type=record["constraint_type"],
                    source=SOURCE_NAME,
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    max_height_m=record.get("max_height_m"),
                    max_weight_kg=record.get("max_weight_kg"),
                    max_width_m=record.get("max_width_m"),
                    description=record["description"],
                    osm_way_id=record.get("osm_way_id"),
                    source_id=source_id,
                    verified=False,
                )
                if not dry_run:
                    session.add(constraint)
                stats["created"] += 1

        if not dry_run:
            session.commit()

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Import OSM UK restrictions")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    records = fetch_all_restrictions()
    logger.info("Total parsed records: %d", len(records))

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    stats = upsert_restrictions(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


if __name__ == "__main__":
    main()
