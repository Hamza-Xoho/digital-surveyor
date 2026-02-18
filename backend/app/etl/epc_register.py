"""ETL: EPC (Energy Performance Certificate) register → property_epc table.

Imports domestic EPC data from GOV.UK bulk CSV downloads. Used for
property access assessment (floor level, building type, construction age).

Usage:
    docker compose exec backend python -m app.etl.epc_register --file /path/to/epc.csv

Data source:
    https://epc.opendatacommunities.org/ — bulk CSV downloads by local authority.
    Quarterly refresh recommended.

Expected CSV columns (GOV.UK standard format):
    LMK_KEY, ADDRESS1, ADDRESS2, ADDRESS3, POSTCODE, BUILDING_REFERENCE_NUMBER,
    PROPERTY_TYPE, BUILT_FORM, INSPECTION_DATE, LODGEMENT_DATE, CURRENT_ENERGY_RATING,
    POTENTIAL_ENERGY_RATING, FLOOR_LEVEL, TOTAL_FLOOR_AREA, NUMBER_HABITABLE_ROOMS,
    MAIN_HEATING_DESCRIPTION, CONSTRUCTION_AGE_BAND, TENURE, TRANSACTION_TYPE,
    ENVIRONMENT_IMPACT_CURRENT, ENVIRONMENT_IMPACT_POTENTIAL, CO2_EMISSIONS_CURRENT
"""

import argparse
import csv
import logging
import sys
from pathlib import Path
from typing import Any

from sqlmodel import Field, Session, SQLModel, select

from app.core.db import engine

logger = logging.getLogger(__name__)

SOURCE_NAME = "gov_uk_epc"


class PropertyEpc(SQLModel, table=True):
    """Domestic EPC record for a property."""

    id: int | None = Field(default=None, primary_key=True)
    lmk_key: str = Field(max_length=100, unique=True, index=True)  # GOV.UK unique key
    address: str = Field(max_length=500)
    postcode: str = Field(max_length=10, index=True)
    building_reference: str | None = Field(default=None, max_length=100)
    property_type: str | None = Field(default=None, max_length=50)  # House, Flat, Bungalow, Maisonette
    built_form: str | None = Field(default=None, max_length=50)  # Detached, Semi-Detached, Terraced, etc.
    floor_level: str | None = Field(default=None, max_length=50)  # Ground, 1, 2, Basement, etc.
    total_floor_area: float | None = None  # m²
    construction_age_band: str | None = Field(default=None, max_length=100)  # e.g. "1976-1982"
    current_energy_rating: str | None = Field(default=None, max_length=5)  # A-G
    potential_energy_rating: str | None = Field(default=None, max_length=5)
    number_habitable_rooms: int | None = None
    tenure: str | None = Field(default=None, max_length=100)  # owner-occupied, rented, etc.
    inspection_date: str | None = Field(default=None, max_length=20)  # YYYY-MM-DD
    main_heating: str | None = Field(default=None, max_length=200)


def _parse_csv(file_path: Path) -> list[dict[str, Any]]:
    """Parse GOV.UK EPC bulk CSV into property records."""
    records = []
    with open(file_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            record = _extract_epc_record(row)
            if record:
                records.append(record)
    return records


def _extract_epc_record(row: dict[str, Any]) -> dict[str, Any] | None:
    """Extract a property EPC record from a CSV row."""
    lmk_key = str(row.get("LMK_KEY", "") or "").strip()
    postcode = str(row.get("POSTCODE", "") or "").strip()

    if not lmk_key or not postcode:
        return None

    # Build address from ADDRESS1, ADDRESS2, ADDRESS3
    parts = []
    for key in ("ADDRESS1", "ADDRESS2", "ADDRESS3"):
        val = str(row.get(key, "") or "").strip()
        if val:
            parts.append(val)
    address = ", ".join(parts) if parts else "Unknown"

    # Parse total floor area
    floor_area = None
    try:
        raw_area = str(row.get("TOTAL_FLOOR_AREA", "") or "").strip()
        if raw_area:
            floor_area = float(raw_area)
    except ValueError:
        pass

    # Parse habitable rooms
    rooms = None
    try:
        raw_rooms = str(row.get("NUMBER_HABITABLE_ROOMS", "") or "").strip()
        if raw_rooms:
            rooms = int(float(raw_rooms))
    except (ValueError, TypeError):
        pass

    return {
        "lmk_key": lmk_key,
        "address": address[:500],
        "postcode": postcode.upper(),
        "building_reference": _clean_str(row.get("BUILDING_REFERENCE_NUMBER"), 100),
        "property_type": _clean_str(row.get("PROPERTY_TYPE"), 50),
        "built_form": _clean_str(row.get("BUILT_FORM"), 50),
        "floor_level": _clean_str(row.get("FLOOR_LEVEL"), 50),
        "total_floor_area": floor_area,
        "construction_age_band": _clean_str(row.get("CONSTRUCTION_AGE_BAND"), 100),
        "current_energy_rating": _clean_str(row.get("CURRENT_ENERGY_RATING"), 5),
        "potential_energy_rating": _clean_str(row.get("POTENTIAL_ENERGY_RATING"), 5),
        "number_habitable_rooms": rooms,
        "tenure": _clean_str(row.get("TENURE"), 100),
        "inspection_date": _clean_str(row.get("INSPECTION_DATE"), 20),
        "main_heating": _clean_str(row.get("MAIN_HEATING_DESCRIPTION"), 200),
    }


def _clean_str(value: Any, max_len: int) -> str | None:
    """Clean a string value: strip whitespace, truncate, return None if empty."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def upsert_properties(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert EPC records into the PropertyEpc table.

    Uses lmk_key for idempotent upserts.
    """
    stats = {"created": 0, "updated": 0, "skipped": 0}

    with Session(engine) as session:
        for record in records:
            lmk_key = record.get("lmk_key")
            if not lmk_key:
                stats["skipped"] += 1
                continue

            existing = session.exec(
                select(PropertyEpc).where(PropertyEpc.lmk_key == lmk_key)
            ).first()

            if existing:
                for key, value in record.items():
                    if value is not None:
                        setattr(existing, key, value)
                if not dry_run:
                    session.add(existing)
                stats["updated"] += 1
            else:
                prop = PropertyEpc(**record)
                if not dry_run:
                    session.add(prop)
                stats["created"] += 1

        if not dry_run:
            session.commit()

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Import EPC register data")
    parser.add_argument("--file", required=True, help="Path to EPC CSV file")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    file_path = Path(args.file)
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    if file_path.suffix.lower() != ".csv":
        logger.error("Expected CSV file, got: %s", file_path.suffix)
        sys.exit(1)

    records = _parse_csv(file_path)
    logger.info("Parsed %d EPC records from %s", len(records), file_path.name)

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    stats = upsert_properties(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


if __name__ == "__main__":
    main()
