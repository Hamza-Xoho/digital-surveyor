# =============================================================================
# BIG PICTURE
# =============================================================================
# This ETL (Extract-Transform-Load) module pulls vehicle-related physical
# restrictions from OpenStreetMap (OSM) and imports them into our local
# database (the Constraint table).
#
# WHY THIS EXISTS:
#   When planning routes for large vehicles (e.g. HGVs, abnormal loads), you
#   need to know about low bridges, narrow roads, and weight-limited structures.
#   OSM volunteers tag these restrictions on road segments ("ways") using keys
#   like maxheight, maxweight, and maxwidth.  This module harvests ALL such
#   tagged ways within Great Britain, giving UK-wide coverage of physical
#   restrictions that complement our other data source (Network Rail bridge
#   data from the NMRN dataset).
#
# HOW IT WORKS (high-level flow):
#   1. EXTRACT  - Query the public Overpass API (OSM's bulk read API) three
#                 times: once for maxheight ways, once for maxweight, once for
#                 maxwidth.  Each query covers the Great Britain bounding box.
#   2. TRANSFORM - For each returned way, parse the tag value (which may be
#                  in metres, tonnes, feet-and-inches, or bare numbers) into a
#                  numeric value in SI units (metres or kilograms).  Build a
#                  flat dict representing one Constraint row.
#   3. LOAD     - Upsert every record into the Constraint table, keyed on
#                 source_id = "osm:way:<way_id>".  Existing records are
#                 updated; new ones are inserted.  This makes the ETL
#                 idempotent and safe to re-run as OSM data improves.
#
# RUNTIME NOTES:
#   - The Overpass queries cover all of GB, so expect 5-10 minutes on first
#     run depending on server load and network speed.
#   - A --dry-run flag lets you test parsing without writing to the database.
#   - Run via: docker compose exec backend python -m app.etl.osm_restrictions
# =============================================================================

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

# httpx is an async-capable HTTP client; we use its synchronous Client here
# because this ETL runs as a one-shot script, not inside the async FastAPI loop.
import httpx
from sqlmodel import Session, select

from app.core.db import engine
from app.models import Constraint

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# The public Overpass API endpoint.  Overpass is a read-only API that lets you
# run complex queries against the full OSM dataset.  Unlike the main OSM API,
# it supports bounding-box searches and tag filters in a single request.
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# The "source" value we stamp on every Constraint row created by this ETL,
# so we can distinguish OSM-sourced constraints from other sources (e.g.
# Network Rail bridge data which uses source="nmrn").
SOURCE_NAME = "osm"

# Great Britain bounding box in Overpass format: south,west,north,east.
# This rectangle covers mainland GB plus surrounding islands.
# - 49.9 = south of the Isles of Scilly
# - -6.5 = west of Northern Ireland / western Scotland
# - 58.7 = north of mainland Scotland (covers Orkney roughly)
# - 1.8  = east of the Norfolk coast
# Note: this intentionally excludes most of Northern Ireland and the Channel
# Islands to focus on GB road network data.
GB_BBOX = "49.9,-6.5,58.7,1.8"


# ---------------------------------------------------------------------------
# Overpass query construction
# ---------------------------------------------------------------------------

def _build_query(restriction_type: str) -> str:
    """Build Overpass query for a specific restriction type.

    Constructs an Overpass QL query that finds all OSM "ways" (road segments)
    tagged with the given restriction (e.g. "maxheight") within the GB
    bounding box.

    The query uses:
      - [out:json]   — return results as JSON (not XML)
      - [timeout:300] — allow up to 5 minutes for the server-side query
      - [bbox:...]   — restrict to the Great Britain bounding box
      - way["tag"]   — match ways that have this tag, regardless of value
      - out center    — for each way, compute and return its geographic
                        centroid (a single lat/lon point) instead of all
                        the individual nodes.  This is important because a
                        "way" in OSM is a polyline of many nodes; we only
                        need one representative point per restriction.
      - out ... tags  — also include the full tag set so we can read the
                        restriction value and any metadata (name, highway
                        type, bridge/tunnel flags, etc.)
    """
    return f"""
    [out:json][timeout:300][bbox:{GB_BBOX}];
    way["{restriction_type}"];
    out center tags;
    """


# ---------------------------------------------------------------------------
# Data extraction (Overpass API calls)
# ---------------------------------------------------------------------------

def _fetch_restrictions(restriction_type: str) -> list[dict]:
    """Fetch all ways with a specific restriction tag from Overpass.

    Makes a synchronous HTTP POST to the Overpass API with the generated
    query.  POST is preferred over GET because the query string can be long
    and some proxies truncate long URLs.

    Returns a list of "element" dicts straight from the Overpass JSON
    response.  Each element looks roughly like:
        {
          "type": "way",
          "id": 12345678,
          "center": {"lat": 51.5, "lon": -0.1},
          "tags": {"maxheight": "4.5", "highway": "primary", ...}
        }

    Returns an empty list if the query fails (network error, timeout, etc.)
    so that failures for one restriction type don't block the others.
    """
    query = _build_query(restriction_type)
    logger.info("Querying Overpass for %s restrictions...", restriction_type)

    try:
        # Use a fresh httpx Client per call.  The 300-second timeout matches
        # the Overpass server-side timeout so we don't give up before the
        # server does.
        with httpx.Client(timeout=300.0) as client:
            resp = client.post(OVERPASS_URL, data={"data": query})
            resp.raise_for_status()  # Raise on 4xx/5xx HTTP status codes
            data = resp.json()
    except Exception as e:
        # Log but don't crash — we want to continue with the other
        # restriction types even if one query fails.
        logger.error("Overpass query failed for %s: %s", restriction_type, e)
        return []

    # The Overpass JSON response wraps results in an "elements" array.
    elements = data.get("elements", [])
    logger.info("Found %d %s restrictions", len(elements), restriction_type)
    return elements


# ---------------------------------------------------------------------------
# Value parsing (tag string → numeric metres or tonnes)
# ---------------------------------------------------------------------------

def _parse_metric(value: str) -> float | None:
    """Parse OSM metric value.

    OSM tag values for maxheight/maxweight/maxwidth are free-text strings
    entered by volunteer mappers, so they come in many formats:
      - Bare number:      "4.5"          → 4.5
      - With unit suffix: "4.5m"         → 4.5
      - Tonnes:           "7.5t"         → 7.5
      - Verbose:          "4.5 metres"   → 4.5
      - Kilograms:        "3500kg"       → 3500 (caller handles conversion)

    NOTE: Imperial values (e.g. "14'6\"") are NOT handled here.  Those would
    need a separate feet-and-inches parser.  In practice, UK OSM data
    predominantly uses metric values; imperial-only entries will be silently
    skipped (this function returns None for unparseable values).

    Returns:
        The numeric value as a float, or None if parsing fails.
    """
    try:
        # Normalise: strip whitespace and lowercase for case-insensitive
        # suffix matching (e.g. "4.5M" should work the same as "4.5m").
        cleaned = value.strip().lower()

        # Iteratively strip known unit suffixes from the right-hand side.
        # We try multiple suffixes because mappers use inconsistent notation.
        # removesuffix() is a no-op if the suffix isn't present, so it's
        # safe to try them all.
        for suffix in ("m", "t", "kg", "metres", "meters", "tonnes", "tons"):
            cleaned = cleaned.removesuffix(suffix).strip()

        # After stripping suffixes, we should be left with a bare number
        # like "4.5" or "3500".  float() handles ints and decimals.
        return float(cleaned)
    except (ValueError, AttributeError):
        # ValueError: string wasn't a valid number after stripping
        # AttributeError: value was None (shouldn't happen, but defensive)
        return None


# ---------------------------------------------------------------------------
# Data transformation (Overpass element → flat constraint dict)
# ---------------------------------------------------------------------------

def _element_to_constraint(element: dict, restriction_type: str) -> dict | None:
    """Convert an Overpass element to a constraint dict.

    Takes a single Overpass "way" element and transforms it into a flat
    dictionary that matches the columns of the Constraint database table.

    This function:
      1. Extracts the way's centroid coordinates (from "out center")
      2. Parses the restriction value from the tag
      3. Reads additional metadata (name, highway class, bridge/tunnel)
      4. Builds a human-readable description string
      5. Maps the OSM tag name to our internal constraint_type enum

    Returns None if the element is unusable (missing coordinates or
    unparseable restriction value), allowing the caller to silently skip it.
    """
    # OSM way ID — globally unique within OSM, used to build our source_id
    # for idempotent upserts.
    way_id = element.get("id")

    # All OSM metadata lives in the "tags" dict (key-value pairs set by
    # mappers, e.g. {"maxheight": "4.5", "highway": "primary"}).
    tags = element.get("tags", {})

    # "center" is the centroid computed by Overpass's "out center" directive.
    # It gives us a single representative lat/lon for the entire way, which
    # is sufficient for our map display and proximity queries.
    center = element.get("center", {})

    lat = center.get("lat")
    lon = center.get("lon")

    # Skip elements without valid coordinates — this can happen if Overpass
    # couldn't compute a centroid (rare, but possible for degenerate ways).
    if not lat or not lon:
        return None

    # Parse the restriction value from the OSM tag (e.g. "4.5m" → 4.5).
    # If the value is missing or unparseable, skip this element entirely
    # since we can't create a meaningful constraint without a numeric limit.
    value = _parse_metric(tags.get(restriction_type, ""))
    if value is None:
        return None

    # Read optional metadata tags that enrich our constraint description.
    # "name" is the road/bridge name (e.g. "Tower Bridge").
    name = tags.get("name", "")
    # "highway" is the road classification (e.g. "primary", "residential").
    highway = tags.get("highway", "")
    # Check if this way is tagged as a bridge or tunnel — useful context
    # for understanding why a restriction exists (bridges have height limits,
    # tunnels have height/width limits, etc.)
    bridge = tags.get("bridge") == "yes"
    tunnel = tags.get("tunnel") == "yes"

    # Build a human-readable description by assembling parts in order.
    # Example output: "Bridge height limit 4.5m at Tower Bridge (primary)"
    parts = []
    if bridge:
        parts.append("Bridge")
    elif tunnel:
        parts.append("Tunnel")

    # Map the OSM tag name ("maxheight") to our internal constraint_type
    # ("height") and format the limit value with appropriate units.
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
        # Unexpected restriction type — shouldn't happen with our current
        # set of queries, but defensive programming.
        return None

    # Append the road/bridge name and highway classification if available.
    if name:
        parts.append(f"at {name}")
    if highway:
        parts.append(f"({highway})")

    # Assemble the flat dict that maps to Constraint table columns.
    record = {
        # Our internal type: "height", "weight", or "width"
        "constraint_type": constraint_type,
        # Unique identifier for upsert: "osm:way:12345678"
        # This ensures re-running the ETL updates existing records rather
        # than creating duplicates.
        "source_id": f"osm:way:{way_id}",
        # Geographic coordinates from the way's centroid
        "latitude": lat,
        "longitude": lon,
        # Store the raw OSM way ID separately for cross-referencing with OSM
        "osm_way_id": way_id,
        # Human-readable description, truncated to 500 chars to fit the
        # database column limit.
        "description": " ".join(parts)[:500],
    }

    # Set the appropriate numeric column based on restriction type.
    # Only one of these three columns will be populated per record.
    if restriction_type == "maxheight":
        record["max_height_m"] = value
    elif restriction_type == "maxweight":
        # OSM maxweight values are in tonnes, but our database stores
        # weight in kilograms, so we multiply by 1000.
        record["max_weight_kg"] = value * 1000  # tonnes → kg
    elif restriction_type == "maxwidth":
        record["max_width_m"] = value

    return record


# ---------------------------------------------------------------------------
# Orchestration: fetch all three restriction types
# ---------------------------------------------------------------------------

def fetch_all_restrictions() -> list[dict]:
    """Fetch all restriction types from Overpass.

    Iterates over the three OSM restriction tags we care about (maxheight,
    maxweight, maxwidth) and fetches + transforms each one.  This results
    in three separate Overpass API calls — we query them individually rather
    than in a single compound query because:
      1. It keeps each query simpler and faster on the Overpass server.
      2. If one fails, the others still succeed.
      3. It's easier to log progress per restriction type.

    Returns a flat list of constraint dicts ready for upserting.
    """
    all_records = []

    # Query each of the three restriction tags independently.
    for tag in ("maxheight", "maxweight", "maxwidth"):
        # EXTRACT: fetch raw elements from Overpass for this tag
        elements = _fetch_restrictions(tag)
        # TRANSFORM: convert each element to a constraint dict
        for element in elements:
            record = _element_to_constraint(element, tag)
            # Skip elements that couldn't be parsed (None return)
            if record:
                all_records.append(record)

    return all_records


# ---------------------------------------------------------------------------
# Database loading (upsert into Constraint table)
# ---------------------------------------------------------------------------

def upsert_restrictions(records: list[dict], dry_run: bool = False) -> dict[str, int]:
    """Upsert OSM restriction records into Constraint table.

    For each record, checks if a Constraint with the same source_id already
    exists in the database:
      - If YES: update the existing row with fresh data from OSM (coordinates,
        values, and description may have changed if a mapper edited the way).
      - If NO: insert a new Constraint row.

    This upsert-by-source_id approach makes the ETL idempotent: you can run
    it repeatedly without creating duplicate rows, and it picks up any
    corrections that OSM mappers have made since the last run.

    Args:
        records:  List of constraint dicts from fetch_all_restrictions().
        dry_run:  If True, parse and count records but don't write to the
                  database.  Useful for testing the ETL pipeline.

    Returns:
        A stats dict with counts: {"created": N, "updated": N, "skipped": N}
    """
    stats = {"created": 0, "updated": 0, "skipped": 0}

    # Open a single database session for the entire batch.  We commit once
    # at the end rather than per-record to minimise transaction overhead.
    with Session(engine) as session:
        for record in records:
            source_id = record.get("source_id")
            # Defensive check: skip records without a source_id (shouldn't
            # happen, but protects against malformed data).
            if not source_id:
                stats["skipped"] += 1
                continue

            # Look up whether we already have a constraint with this source_id.
            # This is the key to idempotent upserts — the source_id encodes
            # the OSM way ID, so the same real-world restriction always maps
            # to the same database row.
            existing = session.exec(
                select(Constraint).where(Constraint.source_id == source_id)
            ).first()

            if existing:
                # UPDATE path: refresh the existing row with latest OSM data.
                # Coordinates may shift if a mapper corrects the way geometry.
                existing.latitude = record["latitude"]
                existing.longitude = record["longitude"]
                # Only overwrite numeric fields if the new record provides
                # them; otherwise keep the existing value.  This prevents
                # accidentally clearing a field if a future code change
                # omits a key from the record dict.
                existing.max_height_m = record.get("max_height_m", existing.max_height_m)
                existing.max_weight_kg = record.get("max_weight_kg", existing.max_weight_kg)
                existing.max_width_m = record.get("max_width_m", existing.max_width_m)
                existing.description = record["description"]
                existing.osm_way_id = record.get("osm_way_id")
                if not dry_run:
                    # session.add() marks the object as dirty so SQLAlchemy
                    # will include it in the next commit.
                    session.add(existing)
                stats["updated"] += 1
            else:
                # INSERT path: create a brand-new Constraint row.
                constraint = Constraint(
                    constraint_type=record["constraint_type"],
                    source=SOURCE_NAME,  # "osm" — distinguishes from other sources
                    latitude=record["latitude"],
                    longitude=record["longitude"],
                    max_height_m=record.get("max_height_m"),
                    max_weight_kg=record.get("max_weight_kg"),
                    max_width_m=record.get("max_width_m"),
                    description=record["description"],
                    osm_way_id=record.get("osm_way_id"),
                    source_id=source_id,
                    # New OSM imports are marked as unverified.  A human
                    # reviewer or a secondary data source can later flip
                    # this to True once the restriction is confirmed.
                    verified=False,
                )
                if not dry_run:
                    session.add(constraint)
                stats["created"] += 1

        # Commit all changes in one transaction.  This is much faster than
        # committing per-record and ensures atomicity — either all records
        # are written or none are (on error).
        if not dry_run:
            session.commit()

    return stats


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """CLI entry point for running the OSM restrictions ETL.

    Supports a --dry-run flag for testing the extract + transform steps
    without actually writing to the database.  This is useful for verifying
    that Overpass queries return sane data before committing.
    """
    parser = argparse.ArgumentParser(description="Import OSM UK restrictions")
    parser.add_argument("--dry-run", action="store_true", help="Parse without writing to DB")
    args = parser.parse_args()

    # Configure root logger so our log messages (and any from httpx/sqlmodel)
    # are visible on stdout.
    logging.basicConfig(level=logging.INFO)

    # EXTRACT + TRANSFORM: fetch from Overpass and parse into constraint dicts
    records = fetch_all_restrictions()
    logger.info("Total parsed records: %d", len(records))

    if args.dry_run:
        logger.info("DRY RUN — no changes written to database")

    # LOAD: upsert all records into the Constraint table
    stats = upsert_restrictions(records, dry_run=args.dry_run)
    logger.info("ETL complete: %s", stats)


# Allow running as a standalone script:
#   python -m app.etl.osm_restrictions
#   python -m app.etl.osm_restrictions --dry-run
if __name__ == "__main__":
    main()
