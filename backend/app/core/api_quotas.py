"""Hardcoded API quota limiter — prevents exceeding free-tier limits.

Tracks daily and monthly usage for each external API. Each service
checks its quota before making an HTTP call. Cache hits do NOT count
against quotas — only actual outgoing requests are metered.

Quotas reset automatically: daily at midnight UTC, monthly on the 1st.
Counters are persisted to the ``apiquotausage`` table so they survive
backend restarts (including Docker rebuilds — the data lives in
PostgreSQL, not the container). A background thread flushes dirty
counters every few seconds to avoid adding latency to API calls.

Usage in service files:
    from app.core.api_quotas import quota_manager

    if not quota_manager.check("here"):
        return <fallback>

    response = await client.get(...)   # actual HTTP call
"""

import atexit
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from datetime import datetime as dt
from threading import Lock, Thread

logger = logging.getLogger(__name__)

_WARN_THRESHOLD = 0.8  # Log warning at 80% usage
_FLUSH_INTERVAL_S = 10  # Seconds between DB flushes


@dataclass
class ApiQuota:
    """Track daily/monthly usage for a single external API."""

    name: str
    daily_limit: int | None = None
    monthly_limit: int | None = None
    per_second_limit: int | None = None

    _daily_count: int = field(default=0, init=False, repr=False)
    _monthly_count: int = field(default=0, init=False, repr=False)
    _last_daily_reset: date = field(
        default_factory=lambda: dt.now(timezone.utc).date(),
        init=False,
        repr=False,
    )
    _last_monthly_reset: date = field(
        default_factory=lambda: dt.now(timezone.utc).date().replace(day=1),
        init=False,
        repr=False,
    )
    _second_timestamps: list[float] = field(
        default_factory=list, init=False, repr=False
    )
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    _dirty: bool = field(default=False, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _maybe_reset(self, today: date) -> None:
        """Reset counters if the day/month has rolled over."""
        if today > self._last_daily_reset:
            if self._daily_count > 0:
                logger.info(
                    "[API Quota] %s daily counter reset (was %d/%s)",
                    self.name,
                    self._daily_count,
                    self.daily_limit or "∞",
                )
            self._daily_count = 0
            self._last_daily_reset = today
            self._dirty = True

        month_start = today.replace(day=1)
        if month_start > self._last_monthly_reset:
            if self._monthly_count > 0:
                logger.info(
                    "[API Quota] %s monthly counter reset (was %d/%s)",
                    self.name,
                    self._monthly_count,
                    self.monthly_limit or "∞",
                )
            self._monthly_count = 0
            self._last_monthly_reset = month_start
            self._dirty = True

    def _check_per_second(self, now: float) -> bool:
        """Return False if per-second limit is breached."""
        if self.per_second_limit is None:
            return True
        cutoff = now - 1.0
        self._second_timestamps = [
            t for t in self._second_timestamps if t > cutoff
        ]
        return len(self._second_timestamps) < self.per_second_limit

    def _emit_warnings(self) -> None:
        """Log a warning when any limit reaches 80%."""
        if self.daily_limit and self._daily_count > 0:
            pct = self._daily_count / self.daily_limit
            if pct >= _WARN_THRESHOLD and (self._daily_count - 1) / self.daily_limit < _WARN_THRESHOLD:
                logger.warning(
                    "[API Quota] %s at %.0f%% of daily limit (%d/%d)",
                    self.name,
                    pct * 100,
                    self._daily_count,
                    self.daily_limit,
                )
        if self.monthly_limit and self._monthly_count > 0:
            pct = self._monthly_count / self.monthly_limit
            if pct >= _WARN_THRESHOLD and (self._monthly_count - 1) / self.monthly_limit < _WARN_THRESHOLD:
                logger.warning(
                    "[API Quota] %s at %.0f%% of monthly limit (%d/%d)",
                    self.name,
                    pct * 100,
                    self._monthly_count,
                    self.monthly_limit,
                )

    # ------------------------------------------------------------------ #
    # public API                                                           #
    # ------------------------------------------------------------------ #

    def check_and_increment(self) -> bool:
        """Check if a request is allowed. If yes, increment counters.

        Returns True if the request may proceed, False if quota exhausted.
        """
        now = time.time()
        today = dt.now(timezone.utc).date()

        with self._lock:
            self._maybe_reset(today)

            # Per-second check
            if not self._check_per_second(now):
                logger.debug(
                    "[API Quota] %s per-second limit hit (%d RPS)",
                    self.name,
                    self.per_second_limit,
                )
                return False

            # Daily check
            if self.daily_limit is not None and self._daily_count >= self.daily_limit:
                logger.warning(
                    "[API Quota] %s daily limit exhausted (%d/%d)",
                    self.name,
                    self._daily_count,
                    self.daily_limit,
                )
                return False

            # Monthly check
            if self.monthly_limit is not None and self._monthly_count >= self.monthly_limit:
                logger.warning(
                    "[API Quota] %s monthly limit exhausted (%d/%d)",
                    self.name,
                    self._monthly_count,
                    self.monthly_limit,
                )
                return False

            # All clear — record the call
            self._daily_count += 1
            self._monthly_count += 1
            self._second_timestamps.append(now)
            self._dirty = True

            self._emit_warnings()

            logger.debug(
                "[API Quota] %s: %d/%s daily, %d/%s monthly",
                self.name,
                self._daily_count,
                self.daily_limit or "∞",
                self._monthly_count,
                self.monthly_limit or "∞",
            )
            return True

    def get_usage(self) -> dict:
        """Return current usage stats for monitoring."""
        today = dt.now(timezone.utc).date()
        with self._lock:
            self._maybe_reset(today)
            return {
                "name": self.name,
                "daily_used": self._daily_count,
                "daily_limit": self.daily_limit,
                "daily_pct": (
                    round(self._daily_count / self.daily_limit * 100, 1)
                    if self.daily_limit
                    else None
                ),
                "monthly_used": self._monthly_count,
                "monthly_limit": self.monthly_limit,
                "monthly_pct": (
                    round(self._monthly_count / self.monthly_limit * 100, 1)
                    if self.monthly_limit
                    else None
                ),
                "per_second_limit": self.per_second_limit,
            }

    def snapshot(self) -> dict:
        """Return a serialisable snapshot for DB persistence."""
        with self._lock:
            return {
                "daily_count": self._daily_count,
                "monthly_count": self._monthly_count,
                "last_daily_reset": self._last_daily_reset,
                "last_monthly_reset": self._last_monthly_reset,
            }

    def restore(
        self,
        daily_count: int,
        monthly_count: int,
        last_daily_reset: date,
        last_monthly_reset: date,
    ) -> None:
        """Restore counters from DB row (called once at startup)."""
        today = dt.now(timezone.utc).date()
        with self._lock:
            self._last_daily_reset = last_daily_reset
            self._last_monthly_reset = last_monthly_reset
            self._daily_count = daily_count
            self._monthly_count = monthly_count
            # Immediately apply any needed resets
            self._maybe_reset(today)
            self._dirty = False


class ApiQuotaManager:
    """Registry of all API quotas — module-level singleton."""

    def __init__(self) -> None:
        self._quotas: dict[str, ApiQuota] = {}
        self._flush_thread: Thread | None = None
        self._stop_flush: bool = False

    def register(self, quota: ApiQuota) -> None:
        self._quotas[quota.name] = quota

    def check(self, api_name: str) -> bool:
        """Check and increment quota for *api_name*. Returns True if allowed."""
        quota = self._quotas.get(api_name)
        if quota is None:
            # Unknown API — allow by default but log
            logger.debug("[API Quota] No quota registered for '%s', allowing", api_name)
            return True
        return quota.check_and_increment()

    def get_usage(self, api_name: str) -> dict | None:
        """Return usage stats for a single API."""
        quota = self._quotas.get(api_name)
        return quota.get_usage() if quota else None

    def get_all_usage(self) -> dict:
        """Return usage stats for every registered API."""
        return {
            name: quota.get_usage()
            for name, quota in sorted(self._quotas.items())
        }

    # ------------------------------------------------------------------ #
    # DB persistence                                                       #
    # ------------------------------------------------------------------ #

    def load_from_db(self) -> None:
        """Load persisted counters from the DB (call once at startup).

        Imports are deferred to avoid circular imports at module load time.
        """
        try:
            from sqlmodel import Session, select

            from app.core.db import engine
            from app.models import ApiQuotaUsage

            with Session(engine) as session:
                rows = session.exec(select(ApiQuotaUsage)).all()
                for row in rows:
                    quota = self._quotas.get(row.api_name)
                    if quota is not None:
                        quota.restore(
                            daily_count=row.daily_count,
                            monthly_count=row.monthly_count,
                            last_daily_reset=row.last_daily_reset,
                            last_monthly_reset=row.last_monthly_reset,
                        )
                        logger.info(
                            "[API Quota] Restored %s from DB: %d daily, %d monthly",
                            row.api_name,
                            row.daily_count,
                            row.monthly_count,
                        )
        except Exception:
            logger.warning(
                "[API Quota] Could not load quota state from DB — starting fresh",
                exc_info=True,
            )

    def flush_to_db(self) -> None:
        """Write all dirty counters to the DB.

        Uses an upsert pattern (select → update or insert) with retry
        for race-condition safety, same as GeoCache.
        """
        dirty_quotas = [
            q for q in self._quotas.values() if q._dirty
        ]
        if not dirty_quotas:
            return

        try:
            from sqlmodel import Session, select

            from app.core.db import engine
            from app.models import ApiQuotaUsage

            now = datetime.now(timezone.utc)

            with Session(engine) as session:
                for quota in dirty_quotas:
                    snap = quota.snapshot()
                    stmt = select(ApiQuotaUsage).where(
                        ApiQuotaUsage.api_name == quota.name
                    )
                    existing = session.exec(stmt).first()
                    if existing:
                        existing.daily_count = snap["daily_count"]
                        existing.monthly_count = snap["monthly_count"]
                        existing.last_daily_reset = snap["last_daily_reset"]
                        existing.last_monthly_reset = snap["last_monthly_reset"]
                        existing.updated_at = now
                    else:
                        session.add(ApiQuotaUsage(
                            api_name=quota.name,
                            daily_count=snap["daily_count"],
                            monthly_count=snap["monthly_count"],
                            last_daily_reset=snap["last_daily_reset"],
                            last_monthly_reset=snap["last_monthly_reset"],
                            updated_at=now,
                        ))
                    quota._dirty = False
                session.commit()
        except Exception:
            logger.debug(
                "[API Quota] DB flush failed — will retry next cycle",
                exc_info=True,
            )

    def start_flush_thread(self) -> None:
        """Start a daemon thread that periodically flushes dirty counters."""
        if self._flush_thread is not None and self._flush_thread.is_alive():
            return

        self._stop_flush = False

        def _run() -> None:
            while not self._stop_flush:
                time.sleep(_FLUSH_INTERVAL_S)
                if self._stop_flush:
                    break
                self.flush_to_db()
            # Final flush on shutdown
            self.flush_to_db()

        self._flush_thread = Thread(target=_run, daemon=True, name="quota-flush")
        self._flush_thread.start()
        logger.info("[API Quota] Background DB flush thread started (every %ds)", _FLUSH_INTERVAL_S)

    def stop_flush_thread(self) -> None:
        """Signal the flush thread to stop (called at shutdown)."""
        self._stop_flush = True
        if self._flush_thread is not None and self._flush_thread.is_alive():
            self._flush_thread.join(timeout=5)


# ------------------------------------------------------------------ #
# Singleton with hardcoded free-tier limits                            #
# ------------------------------------------------------------------ #

quota_manager = ApiQuotaManager()

# HERE Routing — Base Plan: 30k/month, Legacy Freemium: 250k/month, 5 RPS
quota_manager.register(ApiQuota(
    name="here",
    daily_limit=800,
    monthly_limit=24_000,
    per_second_limit=5,
))

# OS Data Hub WFS — ~£1000 free credit/month ≈ 4000 transactions
# Each paginated page counts as 1 transaction
quota_manager.register(ApiQuota(
    name="os_features",
    daily_limit=500,
    monthly_limit=3_200,
    per_second_limit=2,
))

# Mapillary Search API — 10k/min (generous), tiles 50k/day
quota_manager.register(ApiQuota(
    name="mapillary",
    daily_limit=8_000,
    per_second_limit=10,
))

# Overpass API — community resource, ~10k/day recommended
# Shared by overpass.py, overpass_enrichment.py, parking_suspension.py
quota_manager.register(ApiQuota(
    name="overpass",
    daily_limit=8_000,
    per_second_limit=2,
))

# Open-Meteo Elevation — 10k/day, 600/min for non-commercial
quota_manager.register(ApiQuota(
    name="open_meteo",
    daily_limit=8_000,
    per_second_limit=8,
))

# Open Elevation — community-hosted, ~1000/month
quota_manager.register(ApiQuota(
    name="open_elevation",
    daily_limit=25,
    monthly_limit=800,
    per_second_limit=1,
))

# postcodes.io — very permissive, no documented hard limit
quota_manager.register(ApiQuota(
    name="postcodes_io",
    daily_limit=5_000,
    per_second_limit=10,
))


def init_quota_persistence() -> None:
    """Call during app startup to load DB state and start flush thread.

    Should be called from the FastAPI lifespan or startup event,
    AFTER the database is available.
    """
    quota_manager.load_from_db()
    quota_manager.start_flush_thread()


# Ensure final flush on interpreter shutdown
atexit.register(quota_manager.stop_flush_thread)
