# ==============================================================================
# BIG PICTURE
# ==============================================================================
#
# This module is an ETL (Extract-Transform-Load) pipeline that imports UK
# government Energy Performance Certificate (EPC) data into the application's
# database.
#
# WHY EPCs MATTER FOR VEHICLE ACCESS / REMOVALS:
#   EPC records contain physical property attributes that are critical for
#   planning vehicle access and removal operations:
#
#   - Floor level (Ground, 1st, 2nd, Basement):
#       Tells removal companies which floor they need to carry furniture
#       to or from. A 3rd-floor flat with no lift is a very different job
#       than a ground-floor bungalow.
#
#   - Property type (House, Flat, Bungalow, Maisonette):
#       Affects the approach strategy. Flats often have shared stairwells
#       and narrow corridors; bungalows are single-storey; maisonettes
#       span two floors but with a private entrance.
#
#   - Built form (Detached, Semi-Detached, Terraced, End-Terrace):
#       Indicates parking and turning space availability. A detached house
#       usually has a driveway; a mid-terrace property may only have
#       on-street parking with no room to turn a large van.
#
#   - Construction age band (e.g. "England and Wales: 1930-1949"):
#       Older buildings often have narrower doorways, tighter staircases,
#       and less accessible layouts compared to modern builds.
#
# DATA SOURCE:
#   https://epc.opendatacommunities.org/
#   The UK government publishes bulk CSV downloads of EPC data, organised
#   by local authority. Quarterly refresh is recommended to pick up newly
#   lodged certificates. Each CSV contains ~20+ columns; this ETL extracts
#   only the subset relevant to property access assessment.
#
# IDEMPOTENCY:
#   Every EPC record has a unique LMK_KEY (Lodgement Marker Key). The
#   upsert logic uses this key to ensure re-running the ETL on the same
#   CSV file won't create duplicate rows — it updates existing records
#   instead.
#
# TABLE OWNERSHIP:
#   The PropertyEpc SQLModel table is defined in THIS file (not in
#   models.py) because it is only used by this ETL module and the
#   property_access service. Keeping it co-located avoids polluting the
#   main models module with ETL-specific schema.
#
# USAGE:
#   docker compose exec backend python -m app.etl.epc_register \
#       --file /path/to/domestic-epc-certificates.csv
#
#   Add --dry-run to validate parsing without writing to the database.
# ==============================================================================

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

# engine is the SQLAlchemy engine configured in app.core.db — it knows
# how to connect to the PostgreSQL + PostGIS database defined in compose.
from app.core.db import engine

logger = logging.getLogger(__name__)

# Constant identifying this data source in logs and any provenance tracking.
# Useful if other data sources (e.g. Ordnance Survey) are added later.
SOURCE_NAME = "gov_uk_epc"


# --------------------------------------------------------------------------
# DATABASE MODEL
# --------------------------------------------------------------------------
# This SQLModel class maps directly to the "propertyepc" table in PostgreSQL.
# It lives here (not in models.py) because it is tightly coupled to this
# ETL pipeline and the property_access service — no other part of the app
# needs to know about EPC records.
# --------------------------------------------------------------------------
class PropertyEpc(SQLModel, table=True):
    """Domestic EPC record for a property."""

    # Auto-incrementing primary key; None on creation so the DB assigns it.
    id: int | None = Field(default=None, primary_key=True)

    # LMK_KEY is the GOV.UK "Lodgement Marker Key" — a unique identifier
    # for each EPC lodgement. We index it and enforce uniqueness so that
    # re-importing the same CSV performs an UPDATE rather than an INSERT
    # (idempotent upsert pattern).
    lmk_key: str = Field(max_length=100, unique=True, index=True)  # GOV.UK unique key

    # Composite address built from ADDRESS1 + ADDRESS2 + ADDRESS3 columns.
    # Capped at 500 chars to prevent unbounded storage from malformed data.
    address: str = Field(max_length=500)

    # UK postcode, indexed for fast spatial lookups (e.g. "SW1A 1AA").
    # Stored uppercase for consistency.
    postcode: str = Field(max_length=10, index=True)

    # BUILDING_REFERENCE_NUMBER — a secondary reference from the EPC data.
    # Not always populated, hence nullable.
    building_reference: str | None = Field(default=None, max_length=100)

    # PROPERTY_TYPE values: House, Flat, Bungalow, Maisonette, Park home.
    # Critical for access assessment — flats have stairs/lifts, bungalows
    # are single-storey, etc.
    property_type: str | None = Field(default=None, max_length=50)  # House, Flat, Bungalow, Maisonette

    # BUILT_FORM values: Detached, Semi-Detached, Mid-Terrace, End-Terrace,
    # Enclosed Mid-Terrace, Enclosed End-Terrace.
    # Indicates how much surrounding space is available for vehicle parking
    # and manoeuvring.
    built_form: str | None = Field(default=None, max_length=50)  # Detached, Semi-Detached, Terraced, etc.

    # FLOOR_LEVEL — which floor the property is on. Values include:
    # "Ground", "1", "2", "3", "Basement", "mid floor", "top floor".
    # Higher floors without lift access significantly increase removal effort.
    floor_level: str | None = Field(default=None, max_length=50)  # Ground, 1, 2, Basement, etc.

    # Total internal floor area in square metres. Gives a rough sense of
    # how much furniture/contents to expect in a removal job.
    total_floor_area: float | None = None  # m²

    # CONSTRUCTION_AGE_BAND — e.g. "England and Wales: 1930-1949",
    # "England and Wales: 2007-2011". Older properties tend to have
    # narrower doorways, tighter staircases, and less accessible layouts.
    construction_age_band: str | None = Field(default=None, max_length=100)  # e.g. "1976-1982"

    # CURRENT_ENERGY_RATING — a letter grade A (most efficient) to G (least).
    # Not directly used for access, but kept for completeness.
    current_energy_rating: str | None = Field(default=None, max_length=5)  # A-G

    # POTENTIAL_ENERGY_RATING — what the rating could be after improvements.
    potential_energy_rating: str | None = Field(default=None, max_length=5)

    # NUMBER_HABITABLE_ROOMS — excludes kitchens/bathrooms. Another proxy
    # for job size in a removal context.
    number_habitable_rooms: int | None = None

    # TENURE — "owner-occupied", "rented (social)", "rented (private)", etc.
    # May affect scheduling (tenants may have fixed move-out dates).
    tenure: str | None = Field(default=None, max_length=100)  # owner-occupied, rented, etc.

    # INSPECTION_DATE — when the EPC survey was carried out (YYYY-MM-DD string).
    # Useful for judging data freshness — EPCs are valid for 10 years.
    inspection_date: str | None = Field(default=None, max_length=20)  # YYYY-MM-DD

    # MAIN_HEATING_DESCRIPTION — e.g. "Boiler and radiators, mains gas".
    # Not directly access-related but kept for potential future use.
    main_heating: str | None = Field(default=None, max_length=200)


# --------------------------------------------------------------------------
# CSV PARSING (EXTRACT + TRANSFORM)
# --------------------------------------------------------------------------

def _parse_csv(file_path: Path) -> list[dict[str, Any]]:
    """Parse GOV.UK EPC bulk CSV into property records.

    Reads every row from the CSV and transforms each into a dict that
    matches the PropertyEpc column schema. Rows that fail validation
    (missing LMK_KEY or POSTCODE) are silently dropped.
    """
    records = []

    # GOV.UK CSVs are UTF-8 with BOM (byte-order mark), hence "utf-8-sig"
    # which transparently strips the leading \ufeff character.
    with open(file_path, newline="", encoding="utf-8-sig") as f:
        # csv.DictReader automatically uses the first row as column headers,
        # matching the GOV.UK column names (LMK_KEY, ADDRESS1, etc.).
        reader = csv.DictReader(f)

        for row in reader:
            # Transform each CSV row into a cleaned dict; returns None if
            # the row is missing required fields.
            record = _extract_epc_record(row)
            if record:
                records.append(record)

    return records


def _extract_epc_record(row: dict[str, Any]) -> dict[str, Any] | None:
    """Extract a property EPC record from a CSV row.

    Performs field-level cleaning and validation on a single CSV row.
    Returns None if the row is unusable (missing LMK_KEY or POSTCODE),
    since we cannot upsert without a unique key or perform spatial
    lookups without a postcode.
    """
    # --- Required fields ---

    # LMK_KEY is the unique identifier for each EPC lodgement.
    # The `or ""` guard handles the case where the CSV cell is literally
    # empty or the key is absent from the dict.
    lmk_key = str(row.get("LMK_KEY", "") or "").strip()

    # POSTCODE is required for spatial lookups — we index and query by it.
    postcode = str(row.get("POSTCODE", "") or "").strip()

    # Reject rows that lack either required field — they cannot be
    # meaningfully stored or queried.
    if not lmk_key or not postcode:
        return None

    # --- Address assembly ---
    # GOV.UK splits the address across three columns (ADDRESS1, ADDRESS2,
    # ADDRESS3). We concatenate non-empty parts with ", " to form a single
    # human-readable address string. Example:
    #   ADDRESS1="Flat 3", ADDRESS2="14 High Street", ADDRESS3="Anytown"
    #   → "Flat 3, 14 High Street, Anytown"
    parts = []
    for key in ("ADDRESS1", "ADDRESS2", "ADDRESS3"):
        val = str(row.get(key, "") or "").strip()
        if val:
            parts.append(val)
    address = ", ".join(parts) if parts else "Unknown"

    # --- Numeric field: total floor area ---
    # TOTAL_FLOOR_AREA is provided as a string in the CSV (e.g. "85.5").
    # We attempt to parse it as a float; if the value is missing or
    # malformed, we store None rather than failing the whole row.
    floor_area = None
    try:
        raw_area = str(row.get("TOTAL_FLOOR_AREA", "") or "").strip()
        if raw_area:
            floor_area = float(raw_area)
    except ValueError:
        # Malformed numeric data (e.g. "N/A") — silently skip this field.
        pass

    # --- Numeric field: habitable rooms ---
    # NUMBER_HABITABLE_ROOMS sometimes contains float-like strings
    # (e.g. "3.0") in the CSV, so we parse as float first, then truncate
    # to int. This avoids ValueError on "3.0" that int("3.0") would raise.
    rooms = None
    try:
        raw_rooms = str(row.get("NUMBER_HABITABLE_ROOMS", "") or "").strip()
        if raw_rooms:
            rooms = int(float(raw_rooms))  # float first to handle "3.0" → 3
    except (ValueError, TypeError):
        # Malformed data — skip this field.
        pass

    # --- Assemble the output dict ---
    # Each key matches a column name on the PropertyEpc model.
    # String fields are cleaned via _clean_str which strips whitespace
    # and truncates to the DB column's max_length.
    return {
        "lmk_key": lmk_key,
        "address": address[:500],          # Truncate to match DB column limit
        "postcode": postcode.upper(),      # Normalise to uppercase (e.g. "sw1a 1aa" → "SW1A 1AA")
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
    """Clean a string value: strip whitespace, truncate, return None if empty.

    This is a defensive helper applied to every optional string field
    extracted from the CSV. It handles three edge cases that commonly
    appear in GOV.UK bulk data:
      1. The value is Python None (column absent or explicitly null).
      2. The value is an empty or whitespace-only string.
      3. The value exceeds the database column's max_length.

    Returns None for cases 1 and 2 so the DB stores NULL rather than
    an empty string, keeping queries simpler (WHERE col IS NOT NULL).
    """
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    # Truncate to the database column's maximum length to prevent
    # insertion errors on unexpectedly long values.
    return cleaned[:max_len]


# --------------------------------------------------------------------------
# DATABASE UPSERT (LOAD)
# --------------------------------------------------------------------------

def upsert_properties(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert EPC records into the PropertyEpc table.

    Uses lmk_key for idempotent upserts: if a record with the same
    lmk_key already exists, its fields are updated in place (but only
    non-None values are overwritten, preserving any manually curated
    data). If no match exists, a new row is inserted.

    Args:
        records:  List of dicts, each with keys matching PropertyEpc columns.
                  Typically produced by _parse_csv().
        dry_run:  If True, parse and validate but do NOT commit changes to
                  the database. Useful for testing CSV imports without
                  side effects.

    Returns:
        A dict of counters: {"created": N, "updated": N, "skipped": N}.
    """
    # Counters for reporting — logged at the end of the ETL run.
    stats = {"created": 0, "updated": 0, "skipped": 0}

    # Open a single database session for the entire batch. All inserts
    # and updates are batched into one transaction and committed at the
    # end, which is much faster than committing per-record.
    with Session(engine) as session:
        for record in records:
            lmk_key = record.get("lmk_key")

            # Safety check: skip records that somehow lack an lmk_key
            # (should not happen if _extract_epc_record is working, but
            # defence-in-depth is good practice for ETL code).
            if not lmk_key:
                stats["skipped"] += 1
                continue

            # --- Check if this EPC lodgement already exists in the DB ---
            # Query by the unique lmk_key to decide INSERT vs UPDATE.
            existing = session.exec(
                select(PropertyEpc).where(PropertyEpc.lmk_key == lmk_key)
            ).first()

            if existing:
                # --- UPDATE path ---
                # The EPC already exists. Overwrite its fields with the
                # new CSV values, but only where the new value is not None.
                # This means a CSV with a blank FLOOR_LEVEL won't erase a
                # previously imported non-blank value.
                for key, value in record.items():
                    if value is not None:
                        setattr(existing, key, value)
                if not dry_run:
                    # session.add() on an already-tracked object marks it
                    # as dirty so SQLAlchemy will emit an UPDATE on commit.
                    session.add(existing)
                stats["updated"] += 1
            else:
                # --- INSERT path ---
                # No existing record — create a new PropertyEpc row.
                prop = PropertyEpc(**record)
                if not dry_run:
                    session.add(prop)
                stats["created"] += 1

        # Commit the entire batch in one transaction. If anything fails,
        # the whole batch is rolled back (atomicity).
        if not dry_run:
            session.commit()

    return stats


# --------------------------------------------------------------------------
# CLI ENTRY POINT
# --------------------------------------------------------------------------

def main() -> None:
    """Command-line entry point for the EPC ETL pipeline.

    Parses arguments, validates the input file, runs the Extract-Transform
    phase (_parse_csv), then the Load phase (upsert_properties), and logs
    a summary of what was created/updated/skipped.

    Invoked via:
        python -m app.etl.epc_register --file /path/to/epc.csv [--dry-run]
    """
    # Set up argument parser with two options:
    #   --file      (required) path to the GOV.UK EPC CSV file
    #   --dry-run   (optional) parse only, don't write to the database
    parser = argparse.ArgumentParser(description="Import EPC register data")
    parser.add_argument("--file", required=True, help="Path to EPC CSV file")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    # Configure root logger so INFO-level messages appear on stdout.
    logging.basicConfig(level=logging.INFO)

    # --- Input validation ---

    file_path = Path(args.file)

    # Check the file actually exists before attempting to parse.
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)

    # Sanity-check the file extension. GOV.UK distributes EPC data as .csv
    # files; anything else is likely a mistake (e.g. user passed a .zip).
    if file_path.suffix.lower() != ".csv":
        logger.error("Expected CSV file, got: %s", file_path.suffix)
        sys.exit(1)

    # --- EXTRACT + TRANSFORM ---
    # Parse the CSV into a list of cleaned dicts ready for database insertion.
    records = _parse_csv(file_path)
    logger.info("Parsed %d EPC records from %s", len(records), file_path.name)

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    # --- LOAD ---
    # Upsert parsed records into the PropertyEpc table.
    stats = upsert_properties(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


# Allow running this module directly: python -m app.etl.epc_register
if __name__ == "__main__":
    main()
