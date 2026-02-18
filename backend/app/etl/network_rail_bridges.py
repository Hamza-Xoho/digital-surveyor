"""ETL: Network Rail bridge height data → Constraint table.

Imports bridge strike data from Network Rail XLSX/CSV files.
Each bridge has a location, clearance height, and reference number.

Usage:
    docker compose exec backend python -m app.etl.network_rail_bridges --file /path/to/bridges.xlsx

Data source: Network Rail publishes bridge height data periodically.
The expected columns are configurable but default to common NR formats.
"""

import argparse
import csv
import logging
import sys
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.core.db import engine
from app.models import Constraint

logger = logging.getLogger(__name__)

SOURCE_NAME = "network_rail"

# Expected column mappings (configurable via CLI)
DEFAULT_COLUMNS = {
    "reference": "ELR",
    "latitude": "Latitude",
    "longitude": "Longitude",
    "height_m": "Clearance",
    "name": "Structure Name",
    "road": "Road Name",
}


def _parse_xlsx(file_path: Path, columns: dict[str, str]) -> list[dict[str, Any]]:
    """Parse Network Rail XLSX file into bridge records."""
    try:
        import openpyxl
    except ImportError:
        logger.error("openpyxl required for XLSX parsing: pip install openpyxl")
        return []

    wb = openpyxl.load_workbook(file_path, read_only=True)
    ws = wb.active
    if ws is None:
        return []

    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    header = [str(h).strip() if h else "" for h in rows[0]]
    records = []

    for row in rows[1:]:
        row_dict = dict(zip(header, row))
        record = _extract_bridge_record(row_dict, columns)
        if record:
            records.append(record)

    wb.close()
    return records


def _parse_csv(file_path: Path, columns: dict[str, str]) -> list[dict[str, Any]]:
    """Parse Network Rail CSV file into bridge records."""
    records = []
    with open(file_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            record = _extract_bridge_record(row, columns)
            if record:
                records.append(record)
    return records


def _extract_bridge_record(
    row: dict[str, Any], columns: dict[str, str]
) -> dict[str, Any] | None:
    """Extract a bridge record from a row using column mappings."""
    try:
        lat = float(row.get(columns["latitude"], 0))
        lon = float(row.get(columns["longitude"], 0))
        height = float(row.get(columns["height_m"], 0))
    except (ValueError, TypeError):
        return None

    if lat == 0 or lon == 0 or height <= 0:
        return None

    ref = str(row.get(columns["reference"], ""))
    name = str(row.get(columns.get("name", ""), ""))
    road = str(row.get(columns.get("road", ""), ""))

    description = f"Railway bridge: {name}" if name else "Railway bridge"
    if road:
        description += f" over {road}"

    return {
        "source_id": f"nr:{ref}" if ref else None,
        "latitude": lat,
        "longitude": lon,
        "max_height_m": round(height, 2),
        "description": description[:500],
    }


def upsert_bridges(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert bridge records into the Constraint table.

    Uses source_id for idempotent upserts — re-running the ETL
    updates existing records rather than creating duplicates.
    """
    stats = {"created": 0, "updated": 0, "skipped": 0}

    with Session(engine) as session:
        for record in records:
            source_id = record.get("source_id")
            if not source_id:
                stats["skipped"] += 1
                continue

            # Check for existing record
            existing = session.exec(
                select(Constraint).where(Constraint.source_id == source_id)
            ).first()

            if existing:
                # Update existing
                existing.latitude = record["latitude"]
                existing.longitude = record["longitude"]
                existing.max_height_m = record["max_height_m"]
                existing.description = record["description"]
                if not dry_run:
                    session.add(existing)
                stats["updated"] += 1
            else:
                # Create new
                constraint = Constraint(
                    constraint_type="height",
                    source=SOURCE_NAME,
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    max_height_m=record["max_height_m"],
                    description=record["description"],
                    source_id=source_id,
                    verified=True,
                )
                if not dry_run:
                    session.add(constraint)
                stats["created"] += 1

        if not dry_run:
            session.commit()

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Import Network Rail bridge heights")
    parser.add_argument("--file", required=True, help="Path to XLSX or CSV file")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    file_path = Path(args.file)
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    if file_path.suffix.lower() in (".xlsx", ".xls"):
        records = _parse_xlsx(file_path, DEFAULT_COLUMNS)
    elif file_path.suffix.lower() == ".csv":
        records = _parse_csv(file_path, DEFAULT_COLUMNS)
    else:
        logger.error("Unsupported file format: %s", file_path.suffix)
        sys.exit(1)

    logger.info("Parsed %d bridge records from %s", len(records), file_path.name)

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    stats = upsert_bridges(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


if __name__ == "__main__":
    main()
