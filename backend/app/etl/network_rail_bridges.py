# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is an ETL (Extract-Transform-Load) pipeline that imports railway
# bridge height data published by Network Rail into the application's database.
#
# WHY THIS MATTERS:
#   "Bridge strikes" -- where vehicles collide with low railway bridges -- are
#   a serious and surprisingly common safety problem in the UK. Network Rail
#   publishes data about every railway bridge, including the clearance height
#   (how much vertical space a vehicle has to pass underneath). This ETL
#   ingests that data so the route-planning pipeline can warn drivers of
#   height-restricted bridges along their planned route.
#
# WHAT IT DOES:
#   1. EXTRACT: Reads an XLSX or CSV file containing bridge records. Each row
#      has a bridge reference (ELR = Engineer's Line Reference, a unique rail
#      network code), geographic coordinates, clearance height in metres,
#      the structure's name, and the road passing under it.
#
#   2. TRANSFORM: Normalises each row into a dict with a deterministic
#      source_id of the form "nr:{ELR}". This ID is the key to idempotent
#      upserts -- re-running the import updates existing records instead of
#      creating duplicates.
#
#   3. LOAD: Upserts each record into the Constraint table (defined in
#      models.py) with constraint_type="height" and source="network_rail".
#      The route pipeline later queries this table to flag low bridges along
#      planned routes.
#
# HOW TO RUN:
#   docker compose exec backend python -m app.etl.network_rail_bridges \
#       --file /path/to/bridges.xlsx [--dry-run]
#
# DATA SOURCE:
#   Network Rail periodically publishes bridge height datasets. The column
#   names can vary between releases, so they are configurable via the
#   DEFAULT_COLUMNS mapping below (or via CLI arguments if extended).
# =============================================================================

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

# Identifies this ETL's records in the Constraint table. Used as the `source`
# field value, allowing queries like "give me all constraints from Network Rail"
# and making it easy to purge/reload just this source's data.
SOURCE_NAME = "network_rail"

# -------------------------------------------------------------------------
# Column mapping: logical name -> expected header in the Network Rail file.
#
# Network Rail spreadsheets don't always use the same headers across releases,
# so this dict lets us decouple our internal field names (left) from whatever
# the spreadsheet columns are called (right). If Network Rail changes a column
# name in a future release, only this dict needs updating.
#
#   "reference"  -> ELR (Engineer's Line Reference): a unique identifier for
#                   each section of the rail network, used as part of source_id
#   "latitude"   -> Geographic latitude in decimal degrees (WGS84)
#   "longitude"  -> Geographic longitude in decimal degrees (WGS84)
#   "height_m"   -> Clearance height in metres -- the maximum vehicle height
#                   that can safely pass under the bridge
#   "name"       -> Human-readable structure name (e.g. "Acton Lane Bridge")
#   "road"       -> The road that passes under the bridge (e.g. "A40")
# -------------------------------------------------------------------------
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
    # openpyxl is an optional dependency -- it's only needed when processing
    # Excel files. We import it lazily so the module doesn't crash at import
    # time if openpyxl isn't installed (e.g. when only CSVs are used).
    try:
        import openpyxl
    except ImportError:
        logger.error("openpyxl required for XLSX parsing: pip install openpyxl")
        return []

    # read_only=True streams the file in chunks rather than loading the
    # entire workbook into memory. Network Rail files can be large (tens
    # of thousands of bridges), so this keeps memory usage reasonable.
    wb = openpyxl.load_workbook(file_path, read_only=True)
    # Grab the active (first) worksheet -- Network Rail files typically have
    # a single sheet containing all bridge records.
    ws = wb.active
    if ws is None:
        return []

    # Materialise all rows into a list. values_only=True gives us raw cell
    # values (strings, numbers) rather than openpyxl Cell objects.
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    # The first row contains column headers. We strip whitespace and coerce
    # to str because openpyxl may return None for empty header cells.
    header = [str(h).strip() if h else "" for h in rows[0]]
    records = []

    # Process every data row (skip the header at index 0).
    for row in rows[1:]:
        # Zip the header names with this row's values to create a
        # {column_name: value} dict, then extract a normalised bridge record.
        row_dict = dict(zip(header, row))
        record = _extract_bridge_record(row_dict, columns)
        if record:
            records.append(record)

    # Close the workbook to release the file handle. Important in read_only
    # mode because openpyxl keeps the underlying ZIP file open otherwise.
    wb.close()
    return records


def _parse_csv(file_path: Path, columns: dict[str, str]) -> list[dict[str, Any]]:
    """Parse Network Rail CSV file into bridge records."""
    records = []
    # encoding="utf-8-sig" handles the BOM (Byte Order Mark) that Windows-
    # generated CSV files sometimes include. Without this, the first column
    # header would have an invisible \ufeff prefix and fail to match.
    with open(file_path, newline="", encoding="utf-8-sig") as f:
        # DictReader automatically maps each row to a dict using the header.
        reader = csv.DictReader(f)
        for row in reader:
            # Reuse the same extraction logic as the XLSX parser so both
            # formats produce identical output.
            record = _extract_bridge_record(row, columns)
            if record:
                records.append(record)
    return records


def _extract_bridge_record(
    row: dict[str, Any], columns: dict[str, str]
) -> dict[str, Any] | None:
    """Extract a bridge record from a row using column mappings.

    Returns None if the row has missing, invalid, or nonsensical data
    (e.g. zero coordinates or non-positive clearance height).
    """
    # --- Validate the three essential numeric fields ---
    # All three must be present and parseable as floats. If any conversion
    # fails, this row is garbage and we silently skip it.
    try:
        lat = float(row.get(columns["latitude"], 0))
        lon = float(row.get(columns["longitude"], 0))
        height = float(row.get(columns["height_m"], 0))
    except (ValueError, TypeError):
        # Row has non-numeric data in a numeric field -- skip it.
        return None

    # A latitude or longitude of exactly 0 means the coordinate is missing
    # (no UK bridge is at 0,0 -- that's in the Gulf of Guinea). A clearance
    # height of 0 or negative is also nonsensical.
    if lat == 0 or lon == 0 or height <= 0:
        return None

    # --- Extract optional text fields ---
    # The ELR reference, used to build the deterministic source_id.
    ref = str(row.get(columns["reference"], ""))
    # Structure name and road name are optional -- not all spreadsheet rows
    # have them. We use .get() on the columns dict itself because these keys
    # might be absent from a custom column mapping.
    name = str(row.get(columns.get("name", ""), ""))
    road = str(row.get(columns.get("road", ""), ""))

    # --- Build a human-readable description ---
    # This gets stored in the Constraint table and shown to the user in the
    # UI when they inspect a flagged bridge on their route.
    description = f"Railway bridge: {name}" if name else "Railway bridge"
    if road:
        description += f" over {road}"

    return {
        # "nr:{ELR}" is the deterministic key for upserts. Using the ELR
        # means re-importing the same data will update the existing row
        # instead of creating a duplicate. The "nr:" prefix namespaces it
        # so it can't collide with source_ids from other ETL sources (e.g.
        # OSM data might use "osm:{way_id}").
        "source_id": f"nr:{ref}" if ref else None,
        "latitude": lat,
        "longitude": lon,
        # Round to 2 decimal places (i.e. centimetre precision) to avoid
        # floating-point noise from the spreadsheet.
        "max_height_m": round(height, 2),
        # Truncate to 500 chars to respect the Constraint model's
        # description field limit (max_length=500 in models.py).
        "description": description[:500],
    }


def upsert_bridges(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert bridge records into the Constraint table.

    Uses source_id for idempotent upserts — re-running the ETL
    updates existing records rather than creating duplicates.
    """
    # Running tally of what happened to each record.
    stats = {"created": 0, "updated": 0, "skipped": 0}

    # Open a single database session for the entire batch. We commit once at
    # the end rather than per-row, which is much faster for large imports
    # (thousands of bridges).
    with Session(engine) as session:
        for record in records:
            source_id = record.get("source_id")
            # Records without a source_id can't be upserted (we'd have no
            # key to match on), so skip them.
            if not source_id:
                stats["skipped"] += 1
                continue

            # Look up whether a Constraint with this source_id already exists.
            # This is the "idempotent upsert" logic: if it exists, update it
            # in place; if not, create a new row.
            existing = session.exec(
                select(Constraint).where(Constraint.source_id == source_id)
            ).first()

            if existing:
                # --- UPDATE path ---
                # The bridge already exists in the DB (from a previous import).
                # Overwrite its mutable fields with the latest data from the
                # spreadsheet. We don't touch source, source_id, or
                # constraint_type because those are identity fields.
                existing.latitude = record["latitude"]
                existing.longitude = record["longitude"]
                existing.max_height_m = record["max_height_m"]
                existing.description = record["description"]
                if not dry_run:
                    # session.add() marks the object as dirty so SQLModel will
                    # include it in the next commit.
                    session.add(existing)
                stats["updated"] += 1
            else:
                # --- CREATE path ---
                # This is a brand-new bridge we haven't seen before. Create a
                # full Constraint row with all required fields.
                constraint = Constraint(
                    # "height" distinguishes these from other constraint types
                    # like "weight", "width", or "access" restrictions.
                    constraint_type="height",
                    # Tag the source so we can filter/purge by origin.
                    source=SOURCE_NAME,
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    max_height_m=record["max_height_m"],
                    description=record["description"],
                    # The deterministic key for future upserts.
                    source_id=source_id,
                    # Network Rail data is authoritative, so we mark it as
                    # verified=True (as opposed to user-submitted constraints
                    # which start unverified).
                    verified=True,
                )
                if not dry_run:
                    session.add(constraint)
                stats["created"] += 1

        # Commit all changes in a single transaction. If anything fails, the
        # entire batch rolls back -- we never end up with a half-imported
        # dataset.
        if not dry_run:
            session.commit()

    return stats


def main() -> None:
    """CLI entry point for running the ETL as a standalone script."""
    # Set up argument parsing for the command-line interface.
    parser = argparse.ArgumentParser(description="Import Network Rail bridge heights")
    # --file: path to the Network Rail data file (XLSX or CSV).
    parser.add_argument("--file", required=True, help="Path to XLSX or CSV file")
    # --dry-run: parse and validate the file without writing anything to the
    # database. Useful for checking data quality before committing.
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    # Configure root logger so our log messages actually appear on stdout.
    logging.basicConfig(level=logging.INFO)

    # --- Validate the input file ---
    file_path = Path(args.file)
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    # --- Dispatch to the appropriate parser based on file extension ---
    if file_path.suffix.lower() in (".xlsx", ".xls"):
        # Excel format -- requires openpyxl (lazily imported inside _parse_xlsx).
        records = _parse_xlsx(file_path, DEFAULT_COLUMNS)
    elif file_path.suffix.lower() == ".csv":
        # CSV format -- uses the stdlib csv module, no extra deps needed.
        records = _parse_csv(file_path, DEFAULT_COLUMNS)
    else:
        logger.error("Unsupported file format: %s", file_path.suffix)
        sys.exit(1)

    logger.info("Parsed %d bridge records from %s", len(records), file_path.name)

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    # --- Load into the database ---
    # upsert_bridges handles the create-or-update logic and returns a stats
    # dict like {"created": 42, "updated": 7, "skipped": 1}.
    stats = upsert_bridges(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


if __name__ == "__main__":
    main()
