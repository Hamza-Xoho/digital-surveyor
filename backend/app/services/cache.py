"""Shared GeoCache read/write helpers.

BIG PICTURE:
Many of the external API calls in this application are expensive — both in
time (network round-trips to OS MasterMap, Overpass, HERE, etc.) and in
cost (OS API has quota limits).  To avoid re-fetching the same data for the
same location, we persist results in a PostgreSQL table called `GeoCache`.

Each cached entry has:
  - cache_key:  a deterministic string (usually "<service>:<postcode>" or
                "<service>:<lat>:<lon>:<radius>") that uniquely identifies
                the request parameters.
  - data_json:  the full API response serialised as JSON.
  - expires_at: a UTC timestamp; entries older than this are stale.

The default TTL is 30 days — road geometry and feature data rarely changes
faster than that.  The pipeline services (os_features, overpass, geocoding,
etc.) call get_cached() before making an API call and set_cached() after a
successful response.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

# SQLModel is the ORM layer — Session manages DB transactions,
# select() builds type-safe SQL queries.
from sqlmodel import Session, select

# engine is the single shared SQLAlchemy engine that connects to the
# PostgreSQL database.  Created once at startup in app.core.db.
from app.core.db import engine

# GeoCache is the SQLModel table model for the `geocache` table.
# Fields: id, cache_key (unique), data_json (TEXT), expires_at (TIMESTAMP).
from app.models import GeoCache

logger = logging.getLogger(__name__)


def get_cached(cache_key: str) -> dict | None:
    """Look up a cached result from the GeoCache table.

    Returns the parsed JSON data if a non-expired entry exists for the
    given key, or None if the key is missing or expired.

    This is called by pipeline services before making expensive API calls
    (e.g. OS MasterMap WFS, Overpass, HERE routing) to avoid redundant
    network requests for data we've already fetched.
    """
    with Session(engine) as session:
        # Look up the row by its unique cache_key
        stmt = select(GeoCache).where(GeoCache.cache_key == cache_key)
        cached = session.exec(stmt).first()

        # Only return the data if it exists AND hasn't expired.
        # We compare against UTC now to avoid timezone mismatches.
        if cached and cached.expires_at > datetime.now(timezone.utc):
            return json.loads(cached.data_json)
    return None


def set_cached(cache_key: str, data: dict, ttl_days: int = 30) -> None:
    """Store a result in the GeoCache table with a time-to-live (TTL).

    Uses a retry loop (max 2 attempts) to handle race conditions: when two
    concurrent assessment requests for the same postcode both miss the cache,
    they'll both try to INSERT at the same time.  The second one will hit a
    unique constraint violation, so we catch it and retry (which will find
    the existing row and UPDATE it instead).

    Args:
        cache_key: Unique identifier for this cached result.
        data:      The API response dict to cache.
        ttl_days:  How many days before this entry expires (default 30).
    """
    # Calculate the expiry timestamp (UTC) — entries older than this
    # will be ignored by get_cached() and cleaned up by purge_expired_cache().
    expires = datetime.now(timezone.utc) + timedelta(days=ttl_days)
    data_str = json.dumps(data)

    for attempt in range(2):
        try:
            with Session(engine) as session:
                # Check if this key already exists (upsert pattern)
                stmt = select(GeoCache).where(GeoCache.cache_key == cache_key)
                existing = session.exec(stmt).first()
                if existing:
                    # UPDATE: refresh the data and extend the expiry
                    existing.data_json = data_str
                    existing.expires_at = expires
                else:
                    # INSERT: create a new cache entry
                    session.add(GeoCache(
                        cache_key=cache_key,
                        data_json=data_str,
                        expires_at=expires,
                    ))
                session.commit()
                return
        except Exception:
            # First attempt failed (likely a race condition / unique
            # constraint violation).  Retry once — the second attempt
            # will find the existing row and UPDATE it.
            if attempt == 0:
                logger.debug("Cache write conflict for %s, retrying", cache_key)
                continue
            # If it still fails after retry, log a warning but don't crash.
            # A failed cache write is non-critical — the pipeline will just
            # re-fetch the data next time.
            logger.warning("Cache write failed for %s after retry", cache_key)


def purge_expired_cache() -> int:
    """Delete all expired cache entries.  Returns count of deleted rows.

    This is a maintenance function — can be called from an admin endpoint
    or a periodic background task to keep the geocache table from growing
    indefinitely.  Entries past their expires_at timestamp are stale and
    safe to remove.
    """
    with Session(engine) as session:
        # Find all rows where expires_at is in the past
        stmt = select(GeoCache).where(GeoCache.expires_at < datetime.now(timezone.utc))
        expired = session.exec(stmt).all()
        count = len(expired)
        for entry in expired:
            session.delete(entry)
        session.commit()
        return count
