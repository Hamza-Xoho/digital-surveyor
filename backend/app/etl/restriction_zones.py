"""ETL: Restriction zones (ULEZ, CAZ, congestion charge) → restriction_zone table.

Imports geofenced restriction zones from GeoJSON files. These zones
have time-based charges or access restrictions that affect route planning.

Usage:
    docker compose exec backend python -m app.etl.restriction_zones --file /path/to/zones.geojson

Data sources:
    - TfL: ULEZ/Congestion Charge zone boundaries
    - GOV.UK: Clean Air Zone boundaries
    - Local councils: LEZ/emission zone boundaries

Note: This creates a separate restriction_zone table (Phase 3).
For Phase 2, the Constraint table handles point-based restrictions only.
Zone data is stored as GeoJSON geometry text (native PostGIS support in Phase 4).
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from sqlmodel import Field, Session, SQLModel, select

from app.core.db import engine

logger = logging.getLogger(__name__)

SOURCE_NAME = "gov_uk"


class RestrictionZone(SQLModel, table=True):
    """Geographic zone with access restrictions or charges."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=200)
    zone_type: str = Field(max_length=50, index=True)  # ulez, caz, congestion_charge, lez
    authority: str = Field(max_length=200)  # TfL, Birmingham CC, etc.
    description: str | None = Field(default=None, max_length=1000)
    geometry_geojson: str | None = None  # GeoJSON geometry as text
    charge_amount: float | None = None  # Daily charge in GBP
    charge_currency: str = Field(default="GBP", max_length=3)
    exempt_vehicles: str | None = Field(default=None, max_length=500)  # JSON list
    active_hours: str | None = Field(default=None, max_length=200)  # e.g. "24/7" or "07:00-22:00"
    source_id: str | None = Field(default=None, max_length=255, index=True)
    source_url: str | None = Field(default=None, max_length=500)


def _parse_geojson_file(file_path: Path) -> list[dict[str, Any]]:
    """Parse a GeoJSON FeatureCollection into zone records."""
    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    features = data.get("features", [])
    records = []

    for feature in features:
        props = feature.get("properties", {})
        geom = feature.get("geometry")

        if not geom:
            continue

        record = {
            "name": props.get("name", props.get("NAME", "Unknown Zone")),
            "zone_type": props.get("zone_type", props.get("type", "unknown")).lower(),
            "authority": props.get("authority", props.get("AUTHORITY", "Unknown")),
            "description": props.get("description", props.get("DESCRIPTION", "")),
            "geometry_geojson": json.dumps(geom),
            "charge_amount": props.get("charge_amount"),
            "exempt_vehicles": json.dumps(props.get("exempt_vehicles", [])),
            "active_hours": props.get("active_hours", "24/7"),
            "source_id": props.get("source_id", props.get("id", "")),
            "source_url": props.get("source_url", ""),
        }
        records.append(record)

    return records


def upsert_zones(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert zone records into the RestrictionZone table."""
    stats = {"created": 0, "updated": 0, "skipped": 0}

    with Session(engine) as session:
        for record in records:
            source_id = record.get("source_id")

            if source_id:
                existing = session.exec(
                    select(RestrictionZone).where(
                        RestrictionZone.source_id == source_id
                    )
                ).first()
            else:
                existing = None

            if existing:
                for key, value in record.items():
                    if value is not None:
                        setattr(existing, key, value)
                if not dry_run:
                    session.add(existing)
                stats["updated"] += 1
            else:
                zone = RestrictionZone(**record)
                if not dry_run:
                    session.add(zone)
                stats["created"] += 1

        if not dry_run:
            session.commit()

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Import restriction zone boundaries")
    parser.add_argument("--file", required=True, help="Path to GeoJSON file")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    file_path = Path(args.file)
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    records = _parse_geojson_file(file_path)
    logger.info("Parsed %d zone records from %s", len(records), file_path.name)

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    stats = upsert_zones(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


if __name__ == "__main__":
    main()
