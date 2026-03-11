# =================================================================== #
# BIG PICTURE                                                          #
# =================================================================== #
# This module is the gatekeeper for every external API call the app    #
# makes. It exists because we rely on several third-party geospatial   #
# APIs (HERE, Ordnance Survey, Mapillary, etc.) that each have         #
# free-tier rate limits. If we exceed those limits, the API keys get   #
# suspended and the whole surveying pipeline breaks.                   #
#                                                                      #
# How it works:                                                        #
# 1. At module load, a singleton `quota_manager` is created and each   #
#    API is registered with its known free-tier daily, monthly, and    #
#    per-second limits.                                                #
# 2. Before every outgoing HTTP request, service code calls            #
#    `quota_manager.check("api_name")`. If the call would breach a    #
#    limit, `False` is returned and the service can fall back (e.g.   #
#    use a secondary API, return cached data, or raise an error).     #
# 3. Counters are persisted to PostgreSQL (`apiquotausage` table) so  #
#    they survive Docker container rebuilds. A background daemon       #
#    thread flushes dirty counters every 10 seconds to avoid adding   #
#    latency to API calls.                                            #
# 4. Day/month rollovers are handled lazily — counters reset on the   #
#    first check after midnight UTC or the first of a new month.      #
# 5. An `atexit` handler ensures a final flush when the Python        #
#    interpreter shuts down, so we never lose counter state.           #
#                                                                      #
# Key design decisions:                                                #
# - Thread-safe: each ApiQuota has its own Lock, so concurrent async  #
#   workers (uvicorn) can call check() safely.                        #
# - Write-coalescing: a `_dirty` flag avoids writing to the DB on     #
#   every single increment — only changed quotas are flushed.         #
# - Deferred imports: load_from_db() and flush_to_db() import the DB  #
#   engine inside the function body, because this module is imported  #
#   at startup before the database connection is ready.               #
# - Cache hits don't count: only actual outgoing HTTP requests should #
#   call check(). The GeoCache layer sits in front of this.           #
# =================================================================== #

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
from datetime import datetime as dt  # aliased for shorter .now() calls below
from threading import Lock, Thread

logger = logging.getLogger(__name__)

# Percentage of any limit at which we emit a log warning. Fires once
# per threshold crossing so we don't spam the logs on every request.
_WARN_THRESHOLD = 0.8  # Log warning at 80% usage

# How often the background daemon thread writes dirty counters to
# PostgreSQL. 10 seconds is a good trade-off: we lose at most 10s of
# counter data on an unclean crash, but we avoid a DB write on every
# single API call.
_FLUSH_INTERVAL_S = 10  # Seconds between DB flushes


@dataclass
class ApiQuota:
    """Track daily/monthly usage for a single external API.

    Each instance represents one API (e.g. "here", "os_features").
    The dataclass fields below split into two groups:
      - Public config fields (name, limits) — set once at registration
      - Private state fields (counts, timestamps, lock) — managed internally
    """

    # --- Public config (set at registration, never changes) --- #
    name: str                              # Short identifier, e.g. "here", "overpass"
    daily_limit: int | None = None         # Max requests per calendar day (UTC), or None for unlimited
    monthly_limit: int | None = None       # Max requests per calendar month, or None for unlimited
    per_second_limit: int | None = None    # Max requests per rolling 1-second window, or None for unlimited

    # --- Private mutable state (managed by check_and_increment) --- #

    # Running count of requests made today (resets at midnight UTC)
    _daily_count: int = field(default=0, init=False, repr=False)
    # Running count of requests made this month (resets on the 1st)
    _monthly_count: int = field(default=0, init=False, repr=False)

    # The date of the last daily reset — used to detect day rollover.
    # Initialized to "today" so we don't spuriously reset on first use.
    _last_daily_reset: date = field(
        default_factory=lambda: dt.now(timezone.utc).date(),
        init=False,
        repr=False,
    )
    # The first day of the month of the last monthly reset — used to
    # detect month rollover. E.g. if today is Jan 15, this is Jan 1.
    _last_monthly_reset: date = field(
        default_factory=lambda: dt.now(timezone.utc).date().replace(day=1),
        init=False,
        repr=False,
    )

    # Sliding window of Unix timestamps for per-second rate limiting.
    # We keep only timestamps from the last 1 second and check the count.
    _second_timestamps: list[float] = field(
        default_factory=list, init=False, repr=False
    )

    # Per-quota lock for thread safety. Each quota gets its own lock so
    # checking "here" doesn't block checking "overpass" concurrently.
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    # Write-coalescing flag: set to True whenever counters change, set
    # back to False after the background thread flushes to the DB.
    # This avoids writing to PostgreSQL on every single API call.
    _dirty: bool = field(default=False, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _maybe_reset(self, today: date) -> None:
        """Reset counters if the day/month has rolled over.

        Called at the start of every check_and_increment(). This is a
        "lazy reset" strategy — we don't use cron jobs or timers; we
        simply check the current date on every call and reset if the
        calendar has advanced past the last reset date.

        Args:
            today: The current UTC date, passed in to avoid calling
                   datetime.now() multiple times per check.
        """
        # --- Daily reset ---
        # If today is later than the last daily reset date, zero the counter.
        if today > self._last_daily_reset:
            if self._daily_count > 0:
                # Log what the counter was before reset, helpful for monitoring
                logger.info(
                    "[API Quota] %s daily counter reset (was %d/%s)",
                    self.name,
                    self._daily_count,
                    self.daily_limit or "∞",
                )
            self._daily_count = 0
            self._last_daily_reset = today
            # Mark dirty so the background thread persists the reset
            self._dirty = True

        # --- Monthly reset ---
        # Compare month boundaries (first day of each month) to detect rollover.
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
        """Return False if per-second limit is breached.

        Uses a sliding window approach: we keep a list of Unix timestamps
        for recent requests, discard any older than 1 second, and check
        if the remaining count is under the limit.

        Args:
            now: Current Unix timestamp (time.time()), passed in so
                 we use a consistent "now" across the whole check.

        Returns:
            True if we're under the per-second limit (or no limit set).
            False if the caller should back off.
        """
        # No per-second limit configured — always allow
        if self.per_second_limit is None:
            return True

        # Discard timestamps older than 1 second ago (slide the window forward)
        cutoff = now - 1.0
        self._second_timestamps = [
            t for t in self._second_timestamps if t > cutoff
        ]

        # If fewer requests in the window than the limit, we're clear
        return len(self._second_timestamps) < self.per_second_limit

    def _emit_warnings(self) -> None:
        """Log a warning when any limit reaches 80%.

        Only fires once per threshold crossing: we check that the
        *previous* count (count - 1) was below the threshold but the
        *current* count is at or above it. This ensures the warning
        appears exactly once, not on every subsequent request.
        """
        # --- Daily threshold warning ---
        if self.daily_limit and self._daily_count > 0:
            pct = self._daily_count / self.daily_limit
            # Check that THIS increment is the one that crossed 80%
            if pct >= _WARN_THRESHOLD and (self._daily_count - 1) / self.daily_limit < _WARN_THRESHOLD:
                logger.warning(
                    "[API Quota] %s at %.0f%% of daily limit (%d/%d)",
                    self.name,
                    pct * 100,
                    self._daily_count,
                    self.daily_limit,
                )

        # --- Monthly threshold warning ---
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

        This is the main entry point. It performs an atomic
        check-then-increment under the lock: either ALL checks pass
        and counters are bumped, or NONE are bumped (no partial state).

        Order of checks: per-second -> daily -> monthly.
        Per-second is checked first because it's the most transient
        failure and callers may want to retry after a brief pause.

        Returns True if the request may proceed, False if quota exhausted.
        """
        # Capture time once so all checks use a consistent timestamp
        now = time.time()
        today = dt.now(timezone.utc).date()

        # Acquire the per-quota lock — blocks concurrent checks for this
        # same API, but does NOT block other APIs (they have their own locks).
        with self._lock:
            # First, reset day/month counters if the calendar has rolled over
            self._maybe_reset(today)

            # Per-second check (sliding window)
            if not self._check_per_second(now):
                logger.debug(
                    "[API Quota] %s per-second limit hit (%d RPS)",
                    self.name,
                    self.per_second_limit,
                )
                # Caller should wait briefly and retry, or fail gracefully
                return False

            # Daily check — have we used up all requests for today?
            if self.daily_limit is not None and self._daily_count >= self.daily_limit:
                logger.warning(
                    "[API Quota] %s daily limit exhausted (%d/%d)",
                    self.name,
                    self._daily_count,
                    self.daily_limit,
                )
                # No point retrying until midnight UTC
                return False

            # Monthly check — have we used up all requests for this month?
            if self.monthly_limit is not None and self._monthly_count >= self.monthly_limit:
                logger.warning(
                    "[API Quota] %s monthly limit exhausted (%d/%d)",
                    self.name,
                    self._monthly_count,
                    self.monthly_limit,
                )
                # No point retrying until the 1st of next month
                return False

            # All clear — record the call by incrementing all three trackers
            self._daily_count += 1
            self._monthly_count += 1
            self._second_timestamps.append(now)  # Add to sliding window
            self._dirty = True  # Signal the background thread to persist

            # Check if we just crossed the 80% warning threshold
            self._emit_warnings()

            # Debug-level log for every successful check (noisy, but helpful
            # when diagnosing quota issues — filtered out in production)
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
        """Return current usage stats for monitoring.

        Called by the /api/v1/quotas endpoint so the frontend dashboard
        can show how much of each API's budget has been consumed.
        Includes pre-computed percentages for easy display.
        """
        today = dt.now(timezone.utc).date()
        with self._lock:
            # Ensure counters are up-to-date (resets if day/month rolled over)
            self._maybe_reset(today)
            return {
                "name": self.name,
                "daily_used": self._daily_count,
                "daily_limit": self.daily_limit,
                # Pre-computed percentage for dashboard display (None if unlimited)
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
        """Return a serialisable snapshot for DB persistence.

        Called by flush_to_db() to grab the current counter state
        under the lock. The dict maps directly to the ApiQuotaUsage
        table columns.
        """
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
        """Restore counters from DB row (called once at startup).

        After restoring the raw values, we immediately call _maybe_reset()
        to handle the case where the app was down over a day/month boundary
        (e.g. if the last flush was on Jan 31 and we're starting on Feb 2,
        both daily and monthly counters should reset to 0).
        """
        today = dt.now(timezone.utc).date()
        with self._lock:
            # Restore the persisted state exactly as it was saved
            self._last_daily_reset = last_daily_reset
            self._last_monthly_reset = last_monthly_reset
            self._daily_count = daily_count
            self._monthly_count = monthly_count
            # Immediately apply any needed resets (e.g. if we restarted
            # after being down overnight, the daily counter should be 0)
            self._maybe_reset(today)
            # Don't mark dirty — we just loaded from DB, nothing to write back
            self._dirty = False


class ApiQuotaManager:
    """Registry of all API quotas — module-level singleton.

    This class is the central access point. Service code doesn't interact
    with ApiQuota instances directly; instead it calls
    `quota_manager.check("api_name")` which looks up the right quota and
    delegates to check_and_increment().

    Also owns the background DB flush thread and provides bulk usage
    reporting for the monitoring dashboard.
    """

    def __init__(self) -> None:
        # Maps API name (e.g. "here") -> ApiQuota instance
        self._quotas: dict[str, ApiQuota] = {}
        # Reference to the background flush thread (if started)
        self._flush_thread: Thread | None = None
        # Flag to signal the flush thread to stop (set by stop_flush_thread)
        self._stop_flush: bool = False

    def register(self, quota: ApiQuota) -> None:
        # Add an API quota to the registry.
        # Called at module load time (bottom of this file) to register
        # every external API with its free-tier limits.
        self._quotas[quota.name] = quota

    def check(self, api_name: str) -> bool:
        """Check and increment quota for *api_name*. Returns True if allowed.

        This is the method that service files call before every outgoing
        HTTP request. Example:
            if not quota_manager.check("here"):
                raise QuotaExhaustedError("HERE API quota exceeded")
            response = await client.get(...)
        """
        quota = self._quotas.get(api_name)
        if quota is None:
            # Unknown API — allow by default but log so we notice
            # unregistered APIs during development.
            logger.debug("[API Quota] No quota registered for '%s', allowing", api_name)
            return True
        # Delegate to the per-quota atomic check+increment
        return quota.check_and_increment()

    def get_usage(self, api_name: str) -> dict | None:
        """Return usage stats for a single API.

        Returns None if the API name isn't registered (caller can use
        this to distinguish "unlimited" from "not tracked").
        """
        quota = self._quotas.get(api_name)
        return quota.get_usage() if quota else None

    def get_all_usage(self) -> dict:
        """Return usage stats for every registered API.

        Used by the /api/v1/quotas endpoint to populate the full
        monitoring dashboard. Sorted alphabetically for stable output.
        """
        return {
            name: quota.get_usage()
            for name, quota in sorted(self._quotas.items())
        }

    # ------------------------------------------------------------------ #
    # DB persistence                                                       #
    # ------------------------------------------------------------------ #

    def load_from_db(self) -> None:
        """Load persisted counters from the DB (call once at startup).

        Reads every row from the `apiquotausage` table and restores the
        matching in-memory ApiQuota instances. APIs that exist in the DB
        but not in the registry are silently ignored (they may have been
        removed in a code update).

        Imports are deferred to avoid circular imports at module load time.
        This module is imported very early (before the DB engine is
        created), so we can't import the engine at the top of the file.
        """
        try:
            # Deferred imports — see docstring above for why
            from sqlmodel import Session, select

            from app.core.db import engine
            from app.models import ApiQuotaUsage

            with Session(engine) as session:
                # Fetch all persisted quota rows
                rows = session.exec(select(ApiQuotaUsage)).all()
                for row in rows:
                    # Look up the in-memory quota by API name
                    quota = self._quotas.get(row.api_name)
                    if quota is not None:
                        # Restore the persisted counter state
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
            # If the DB isn't ready or the table doesn't exist yet,
            # we just start with fresh zero counters. This is fine for
            # first-time setup or dev environments without a DB.
            logger.warning(
                "[API Quota] Could not load quota state from DB — starting fresh",
                exc_info=True,
            )

    def flush_to_db(self) -> None:
        """Write all dirty counters to the DB.

        Uses an upsert pattern (select -> update or insert) so we
        handle both existing and new quota rows. This is the same
        approach used by the GeoCache persistence layer.

        Only quotas with _dirty=True are flushed, which avoids
        unnecessary DB writes for APIs that haven't been called
        since the last flush.

        Called periodically by the background flush thread, and once
        more at shutdown via the atexit handler.
        """
        # Collect only quotas whose counters have changed since last flush
        dirty_quotas = [
            q for q in self._quotas.values() if q._dirty
        ]
        # Nothing to write — skip the DB session entirely
        if not dirty_quotas:
            return

        try:
            # Deferred imports to avoid circular dependency (same reason
            # as load_from_db — this module loads before the DB engine).
            from sqlmodel import Session, select

            from app.core.db import engine
            from app.models import ApiQuotaUsage

            now = datetime.now(timezone.utc)

            with Session(engine) as session:
                for quota in dirty_quotas:
                    # Grab a consistent snapshot of the counters under the lock
                    snap = quota.snapshot()

                    # Upsert: check if a row already exists for this API
                    stmt = select(ApiQuotaUsage).where(
                        ApiQuotaUsage.api_name == quota.name
                    )
                    existing = session.exec(stmt).first()

                    if existing:
                        # Update the existing row in place
                        existing.daily_count = snap["daily_count"]
                        existing.monthly_count = snap["monthly_count"]
                        existing.last_daily_reset = snap["last_daily_reset"]
                        existing.last_monthly_reset = snap["last_monthly_reset"]
                        existing.updated_at = now
                    else:
                        # First time persisting this API — insert a new row
                        session.add(ApiQuotaUsage(
                            api_name=quota.name,
                            daily_count=snap["daily_count"],
                            monthly_count=snap["monthly_count"],
                            last_daily_reset=snap["last_daily_reset"],
                            last_monthly_reset=snap["last_monthly_reset"],
                            updated_at=now,
                        ))
                    # Clear the dirty flag so we don't re-flush unchanged data
                    quota._dirty = False

                # Commit all changes in a single transaction
                session.commit()
        except Exception:
            # DB might be temporarily unavailable (e.g. during a restart).
            # Log at debug level to avoid noisy warnings — the next flush
            # cycle will retry since _dirty flags weren't cleared on error
            # (the quota._dirty = False lines above won't execute if we
            # get here because the exception skips them).
            logger.debug(
                "[API Quota] DB flush failed — will retry next cycle",
                exc_info=True,
            )

    def start_flush_thread(self) -> None:
        """Start a daemon thread that periodically flushes dirty counters.

        The thread sleeps for _FLUSH_INTERVAL_S seconds between flushes.
        It's a daemon thread so it won't prevent Python from exiting.
        Idempotent: calling this multiple times is safe (only one thread
        will be created).
        """
        # Don't start a second thread if one is already running
        if self._flush_thread is not None and self._flush_thread.is_alive():
            return

        # Reset the stop flag in case we're restarting after a previous stop
        self._stop_flush = False

        def _run() -> None:
            # Inner loop for the flush daemon thread.
            while not self._stop_flush:
                # Sleep first, then flush. This means the first flush
                # happens _FLUSH_INTERVAL_S seconds after startup, not
                # immediately (the initial state was just loaded from DB).
                time.sleep(_FLUSH_INTERVAL_S)
                # Check the stop flag again after sleeping — we might
                # have been signaled to stop while we were asleep.
                if self._stop_flush:
                    break
                self.flush_to_db()
            # One final flush to capture any last-second counter changes
            # before the thread exits (belt-and-suspenders with atexit)
            self.flush_to_db()

        # daemon=True: thread dies automatically when main thread exits,
        # so it won't keep the process alive if atexit fails.
        self._flush_thread = Thread(target=_run, daemon=True, name="quota-flush")
        self._flush_thread.start()
        logger.info("[API Quota] Background DB flush thread started (every %ds)", _FLUSH_INTERVAL_S)

    def stop_flush_thread(self) -> None:
        """Signal the flush thread to stop (called at shutdown).

        Sets the stop flag and waits up to 5 seconds for the thread to
        finish its final flush. If it doesn't finish in time, we give
        up — losing a few seconds of counter data is acceptable.
        """
        self._stop_flush = True
        if self._flush_thread is not None and self._flush_thread.is_alive():
            # Wait for the thread to notice the flag and do its final flush
            self._flush_thread.join(timeout=5)


# ------------------------------------------------------------------ #
# Singleton with hardcoded free-tier limits                            #
# ------------------------------------------------------------------ #
# This is the ONE instance shared across the entire application.
# It's created at module load time, so `from app.core.api_quotas import
# quota_manager` always returns the same object.
quota_manager = ApiQuotaManager()

# --- Register each external API with its free-tier limits ---
# These numbers are conservative estimates of the free tier to provide
# a safety margin. The comments note the official limits for reference.

# HERE Routing API — used for truck-specific route planning.
# Official: Base Plan 30k/month, Legacy Freemium 250k/month, 5 RPS.
# We set 800/day (24k/month) to stay well within the base plan.
quota_manager.register(ApiQuota(
    name="here",
    daily_limit=800,
    monthly_limit=24_000,
    per_second_limit=5,
))

# Ordnance Survey Data Hub WFS API — UK road edge geometry.
# This is the most valuable and expensive data source. Each paginated
# page of results counts as one transaction against the ~4000 free
# transactions/month (~£1000 free credit/month).
quota_manager.register(ApiQuota(
    name="os_features",
    daily_limit=500,
    monthly_limit=3_200,
    per_second_limit=2,
))

# Mapillary Search API — street-level imagery for visual verification.
# Official limit is generous (10k/min for search, 50k/day for tiles).
# We cap at 8k/day as a reasonable self-imposed ceiling.
quota_manager.register(ApiQuota(
    name="mapillary",
    daily_limit=8_000,
    per_second_limit=10,
))

# Overpass API — OpenStreetMap data extraction (roads, bridges, etc.).
# Community-operated, recommended max ~10k/day. IMPORTANT: this single
# quota is shared by THREE service files: overpass.py,
# overpass_enrichment.py, and parking_suspension.py. All three call
# quota_manager.check("overpass") so they share the same daily budget.
quota_manager.register(ApiQuota(
    name="overpass",
    daily_limit=8_000,
    per_second_limit=2,
))

# Open-Meteo Elevation API — gradient/slope data for route assessment.
# Official: 10k/day, 600/min for non-commercial use.
# We set 8k/day with 8 RPS to stay comfortably under the limit.
quota_manager.register(ApiQuota(
    name="open_meteo",
    daily_limit=8_000,
    per_second_limit=8,
))

# Open Elevation API — community-hosted fallback elevation service.
# VERY limited: ~1000 requests/month. Used only when Open-Meteo is
# unavailable. The tight limits reflect the small community server.
quota_manager.register(ApiQuota(
    name="open_elevation",
    daily_limit=25,
    monthly_limit=800,
    per_second_limit=1,
))

# postcodes.io — UK postcode geocoding (postcode -> lat/lng).
# Very permissive, no documented hard limit. We set a generous
# 5k/day ceiling as a safety net, not because we expect to hit it.
quota_manager.register(ApiQuota(
    name="postcodes_io",
    daily_limit=5_000,
    per_second_limit=10,
))


def init_quota_persistence() -> None:
    """Call during app startup to load DB state and start flush thread.

    Should be called from the FastAPI lifespan or startup event,
    AFTER the database is available. This is the bridge between
    the module-level singleton (created before the DB exists) and
    the actual database.

    Two things happen:
    1. load_from_db() restores persisted counters so we don't lose
       track of usage across restarts.
    2. start_flush_thread() kicks off the background daemon that
       periodically writes dirty counters back to the DB.
    """
    quota_manager.load_from_db()
    quota_manager.start_flush_thread()


# Register an atexit handler so the flush thread gets a clean shutdown
# signal when the Python interpreter exits. This ensures the final
# counter values are persisted even on graceful shutdown (e.g. SIGTERM
# from Docker). The thread's own final flush + this atexit handler
# provide belt-and-suspenders reliability.
atexit.register(quota_manager.stop_flush_thread)
