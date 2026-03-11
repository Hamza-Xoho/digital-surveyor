# =============================================================================
# BIG PICTURE
# =============================================================================
# This ETL (Extract-Transform-Load) module imports geofenced vehicle
# restriction zones from GeoJSON files into the `restriction_zone` database
# table.
#
# In the UK, several cities operate zones that charge or restrict certain
# vehicles:
#
#   - ULEZ (Ultra Low Emission Zone): London's zone that charges vehicles
#     not meeting emission standards (currently 12.50 GBP/day).
#   - CAZ (Clean Air Zones): Government-mandated zones in cities like
#     Birmingham, Bristol, and Bath that charge polluting vehicles.
#   - Congestion Charge: Central London's daily charge (~15 GBP) for
#     driving within the zone during operating hours.
#   - LEZ (Low Emission Zone): Larger London-wide zone targeting older
#     heavy diesel vehicles.
#
# WHY THIS MATTERS FOR ROUTE PLANNING:
#   The route assessment pipeline checks whether a planned route passes
#   through any active restriction zones. If it does, the system warns
#   the user about potential charges, taking into account the zone's
#   operating hours and the user's planned departure time. For example,
#   a route through the Congestion Charge zone on a Sunday would not
#   trigger a warning because the charge only applies Mon-Fri.
#
# DATA FLOW:
#   GeoJSON file  -->  _parse_geojson_file()  -->  list of dicts
#                                                      |
#                                                      v
#                                              upsert_zones()
#                                                      |
#                                                      v
#                                           restriction_zone table
#
# The GeoJSON files contain polygon/multipolygon geometries that define
# zone boundaries. Each feature's properties carry metadata like the zone
# name, charge amount, and operating hours. The geometry is stored as a
# serialised GeoJSON string in the database (native PostGIS spatial
# indexing is planned for Phase 4).
#
# This module can be run as a CLI script:
#   docker compose exec backend python -m app.etl.restriction_zones \
#       --file /path/to/zones.geojson
# =============================================================================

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

from app.core.db import engine  # SQLAlchemy engine shared across the app

# Module-level logger — inherits the app's logging config so ETL output
# appears alongside other backend logs with the correct module name prefix.
logger = logging.getLogger(__name__)

# Default source identifier used when records don't specify their origin.
# "gov_uk" indicates the data originates from GOV.UK open data portals.
SOURCE_NAME = "gov_uk"


# ---------------------------------------------------------------------------
# ORM model — maps directly to the `restriction_zone` database table
# ---------------------------------------------------------------------------
class RestrictionZone(SQLModel, table=True):
    """Geographic zone with access restrictions or charges."""

    # Auto-incrementing primary key managed by PostgreSQL.
    id: int | None = Field(default=None, primary_key=True)

    # Human-readable zone name, e.g. "London ULEZ", "Birmingham CAZ".
    name: str = Field(max_length=200)

    # Category of restriction. Common values: "ulez", "caz",
    # "congestion_charge", "lez". Indexed because the route pipeline
    # frequently filters zones by type.
    zone_type: str = Field(max_length=50, index=True)  # ulez, caz, congestion_charge, lez

    # The governing body responsible for this zone, e.g. "TfL" (Transport
    # for London), "Birmingham City Council". Useful for displaying
    # attribution and linking to official exemption/payment pages.
    authority: str = Field(max_length=200)  # TfL, Birmingham CC, etc.

    # Optional free-text description providing extra context about the zone
    # (e.g. which vehicles are affected, recent boundary changes).
    description: str | None = Field(default=None, max_length=1000)

    # The zone boundary stored as a serialised GeoJSON geometry string.
    # This will be a Polygon or MultiPolygon. Stored as plain text for now;
    # Phase 4 will migrate this to a native PostGIS `geometry` column for
    # spatial queries (ST_Intersects, ST_Contains, etc.).
    geometry_geojson: str | None = None  # GeoJSON geometry as text

    # Daily charge in the local currency. None means the zone is
    # restriction-only (no monetary charge, e.g. some LEZs outright ban
    # non-compliant vehicles rather than charging them).
    charge_amount: float | None = None  # Daily charge in GBP

    # ISO 4217 currency code. Defaults to GBP because all current UK zones
    # charge in pounds sterling, but kept configurable for future expansion.
    charge_currency: str = Field(default="GBP", max_length=3)

    # JSON-encoded list of vehicle categories exempt from the charge,
    # e.g. '["electric", "euro6_diesel", "disabled_badge"]'. Stored as a
    # JSON string because SQLModel doesn't natively support JSON list columns
    # in a portable way across SQLite (tests) and PostgreSQL (production).
    exempt_vehicles: str | None = Field(default=None, max_length=500)  # JSON list

    # When the zone's charge/restriction is in effect. Examples:
    #   "24/7"                — always active (e.g. ULEZ)
    #   "Mon-Fri 07:00-18:00" — weekday business hours (e.g. some CAZs)
    # The route pipeline parses this string to decide whether to warn
    # based on the user's planned departure time.
    active_hours: str | None = Field(default=None, max_length=200)  # e.g. "24/7" or "07:00-22:00"

    # Unique identifier from the original data source, used as the upsert
    # key to avoid duplicate zone records when re-importing updated data.
    # Indexed for fast lookups during the upsert loop.
    source_id: str | None = Field(default=None, max_length=255, index=True)

    # URL pointing to the authoritative data source for this zone, kept
    # for provenance tracking and displayed in the UI as a reference link.
    source_url: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# EXTRACT + TRANSFORM — parse GeoJSON into flat dictionaries
# ---------------------------------------------------------------------------
def _parse_geojson_file(file_path: Path) -> list[dict[str, Any]]:
    """Parse a GeoJSON FeatureCollection into zone records.

    Reads a standard GeoJSON FeatureCollection file and converts each
    Feature into a flat dictionary matching the RestrictionZone columns.
    Features without a geometry are silently skipped (they have no spatial
    data and therefore can't represent a zone boundary).
    """
    # Open with explicit UTF-8 encoding because GeoJSON files from UK
    # government portals occasionally contain place names with non-ASCII
    # characters (e.g. accented borough names).
    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    # A valid GeoJSON FeatureCollection has a top-level "features" array.
    # Default to empty list so we gracefully handle malformed files.
    features = data.get("features", [])
    records = []

    for feature in features:
        # Each GeoJSON Feature has two main parts:
        #   - "properties": key-value metadata about the zone
        #   - "geometry":   the polygon/multipolygon boundary
        props = feature.get("properties", {})
        geom = feature.get("geometry")

        # Skip features that have no geometry — without a boundary polygon,
        # the zone cannot be used for spatial intersection checks against
        # planned routes, so it's useless for our purposes.
        if not geom:
            continue

        # Build a flat dict that maps directly to RestrictionZone columns.
        # Property names vary across data sources (some use uppercase, some
        # lowercase), so we check both variants with fallback defaults.
        record = {
            # Zone name: try "name" first (TfL format), fall back to "NAME"
            # (GOV.UK format), and finally default to "Unknown Zone".
            "name": props.get("name", props.get("NAME", "Unknown Zone")),

            # Zone type: normalise to lowercase so queries can match
            # consistently (e.g. "ULEZ" and "ulez" both become "ulez").
            "zone_type": props.get("zone_type", props.get("type", "unknown")).lower(),

            # Governing authority — same uppercase fallback pattern.
            "authority": props.get("authority", props.get("AUTHORITY", "Unknown")),

            # Optional human-readable description of the zone.
            "description": props.get("description", props.get("DESCRIPTION", "")),

            # Serialise the geometry dict to a JSON string for storage.
            # This preserves the full GeoJSON geometry (type + coordinates)
            # so it can be deserialised later for spatial checks or map
            # rendering on the frontend.
            "geometry_geojson": json.dumps(geom),

            # Daily charge amount (float or None). None means "no charge"
            # or "charge amount not specified in the source data".
            "charge_amount": props.get("charge_amount"),

            # Exempt vehicle categories — serialise the list to JSON text
            # for storage. Defaults to an empty list if not provided.
            "exempt_vehicles": json.dumps(props.get("exempt_vehicles", [])),

            # Operating hours string. Defaults to "24/7" because most UK
            # emission zones (ULEZ, LEZ) operate around the clock.
            "active_hours": props.get("active_hours", "24/7"),

            # Source identifiers for deduplication and provenance tracking.
            "source_id": props.get("source_id", props.get("id", "")),
            "source_url": props.get("source_url", ""),
        }
        records.append(record)

    return records


# ---------------------------------------------------------------------------
# LOAD — upsert parsed records into the database
# ---------------------------------------------------------------------------
def upsert_zones(records: list[dict[str, Any]], dry_run: bool = False) -> dict[str, int]:
    """Upsert zone records into the RestrictionZone table.

    For each record, check if a zone with the same `source_id` already
    exists. If it does, update its fields (to pick up boundary changes or
    charge updates from newer data). If not, insert a new row.

    This upsert-by-source_id strategy means the ETL is idempotent: running
    the same import twice produces the same database state, which is
    important because zone boundary data is periodically republished by
    government sources and we re-import it on each deployment.

    Args:
        records:  List of dicts as returned by _parse_geojson_file().
        dry_run:  If True, parse and validate but don't write to the DB.
                  Useful for CI checks and previewing imports.

    Returns:
        A stats dict with counts of created, updated, and skipped records.
    """
    # Counters to report what the ETL did — logged at the end and useful
    # for monitoring in production (e.g. "created 5, updated 2, skipped 0").
    stats = {"created": 0, "updated": 0, "skipped": 0}

    # Open a single database session for the entire batch. Using one session
    # (and one commit at the end) is more efficient than per-record commits
    # and ensures the import is atomic — either all records land or none do.
    with Session(engine) as session:
        for record in records:
            # Extract the source_id, which serves as the natural key for
            # upsert matching. This is the unique identifier from the
            # original government data source.
            source_id = record.get("source_id")

            # Look up an existing zone by source_id. If the record has no
            # source_id (empty string or None), skip the lookup — we'll
            # always create a new row in that case. This handles edge cases
            # where source data lacks unique identifiers.
            if source_id:
                existing = session.exec(
                    select(RestrictionZone).where(
                        RestrictionZone.source_id == source_id
                    )
                ).first()
            else:
                # No source_id means we can't match to an existing row,
                # so treat this as a brand-new zone every time.
                existing = None

            if existing:
                # UPDATE path: zone already in the DB — patch all non-None
                # fields from the incoming record. We skip None values to
                # avoid overwriting existing data with blanks when the new
                # source file omits optional fields.
                for key, value in record.items():
                    if value is not None:
                        setattr(existing, key, value)
                if not dry_run:
                    # session.add() on an already-tracked object tells
                    # SQLAlchemy to flush the updated attributes on commit.
                    session.add(existing)
                stats["updated"] += 1
            else:
                # CREATE path: no matching zone found — insert a new row.
                zone = RestrictionZone(**record)
                if not dry_run:
                    session.add(zone)
                stats["created"] += 1

        # Commit the entire batch in one transaction. If any record fails
        # validation at the DB level (e.g. constraint violation), the whole
        # import rolls back, preventing partial/inconsistent state.
        if not dry_run:
            session.commit()

    return stats


# ---------------------------------------------------------------------------
# CLI entry point — allows running this module as a standalone script
# ---------------------------------------------------------------------------
def main() -> None:
    """CLI entry point for the restriction zone ETL.

    Parses command-line arguments, reads the specified GeoJSON file, and
    upserts the extracted zone records into the database. Supports a
    --dry-run flag for safe previewing.
    """
    # Set up argument parsing for the CLI interface.
    parser = argparse.ArgumentParser(description="Import restriction zone boundaries")
    # --file is required: path to the GeoJSON FeatureCollection to import.
    parser.add_argument("--file", required=True, help="Path to GeoJSON file")
    # --dry-run is optional: when set, the ETL parses and validates the
    # file but does not write anything to the database.
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    # Configure root logger so our logger.info/error calls produce output.
    # This is only needed when running as a standalone script; when called
    # from the FastAPI app, logging is already configured by the framework.
    logging.basicConfig(level=logging.INFO)

    # Validate the input file exists before attempting to parse it.
    file_path = Path(args.file)
    if not file_path.exists():
        logger.error("File not found: %s", file_path)
        sys.exit(1)  # Exit with non-zero status to signal failure to CI/CD

    # EXTRACT + TRANSFORM: read the GeoJSON and convert to flat records.
    records = _parse_geojson_file(file_path)
    logger.info("Parsed %d zone records from %s", len(records), file_path.name)

    # Log a clear notice when dry-running so the operator knows nothing
    # will be persisted — avoids confusion when reviewing deployment logs.
    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    # LOAD: upsert parsed records into the restriction_zone table.
    stats = upsert_zones(records, dry_run=args.dry_run)
    # Log final stats so operators can verify the import at a glance,
    # e.g. "ETL complete: {'created': 5, 'updated': 2, 'skipped': 0}".
    logger.info("ETL complete: %s", stats)


# When this module is executed directly (python -m app.etl.restriction_zones),
# invoke the CLI entry point. This guard ensures main() is NOT called when
# the module is imported by other code (e.g. the route pipeline importing
# the RestrictionZone model for spatial queries).
if __name__ == "__main__":
    main()
