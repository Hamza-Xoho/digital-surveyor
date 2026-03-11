# =============================================================================
# BIG PICTURE
# =============================================================================
# This module protects the Digital Surveyor's assessment endpoints from abuse
# by rate-limiting requests on a per-client-IP basis.
#
# WHY it exists:
#   Each assessment triggers multiple expensive external API calls (OS Data Hub,
#   HERE geocoding, Overpass/OSM, LiDAR elevation) that cost real money and
#   have their own upstream rate limits.  Without this guard, a single client
#   could rack up massive bills or exhaust third-party quotas for everyone.
#
# HOW it works:
#   - Sliding-window algorithm: for every client IP we store a list of Unix
#     timestamps representing recent requests.  A new request is allowed only
#     if the number of timestamps still inside the window is below the cap.
#   - Expired timestamps are pruned on every check (_cleanup) so memory stays
#     bounded even under sustained traffic.
#   - A threading Lock makes the shared state safe.  FastAPI is async, but
#     the dict mutations are fast enough that a sync lock is fine here.
#
# HOW it plugs in:
#   `check_assessment_rate_limit` is a FastAPI dependency — route handlers
#   declare it via `Depends(check_assessment_rate_limit)` and it runs before
#   the handler body.  If the limit is exceeded, a 429 HTTP response is
#   returned automatically.
#
# TWO configurations:
#   - Local / dev / test: 100 requests per minute (generous so devs aren't
#     blocked during rapid iteration).
#   - Production: 10 requests per minute (tight to control costs).
# =============================================================================

"""Simple in-memory rate limiter for assessment endpoints.

No external dependencies required. Uses a sliding window approach
with automatic cleanup of expired entries.
"""

import time  # Used to get Unix timestamps for the sliding window
from collections import defaultdict  # Auto-creates empty lists for unseen IPs
from threading import Lock  # Mutex to protect shared mutable state

from fastapi import HTTPException, Request  # HTTPException → 429 response; Request → access client IP

from app.core.config import settings  # App-wide config; we read ENVIRONMENT to pick the right limit


class RateLimiter:
    """Token-bucket style rate limiter keyed by client IP."""
    # NOTE: Despite the docstring saying "token-bucket", the implementation
    # is actually a *sliding window log* — it stores individual request
    # timestamps rather than maintaining a token count.  The practical
    # effect is similar but the sliding window is simpler to reason about.

    def __init__(self, max_requests: int = 10, window_seconds: int = 60):
        # max_requests: how many requests a single client IP may make
        #               within the sliding window before being throttled.
        self.max_requests = max_requests

        # window_seconds: the width of the sliding window in seconds.
        # Timestamps older than (now - window_seconds) are considered expired.
        self.window_seconds = window_seconds

        # _requests: the core data structure.
        # Maps client IP (str) → list of Unix timestamps (float) for recent
        # requests from that IP.  Uses defaultdict so a first-time IP
        # automatically gets an empty list without a KeyError.
        self._requests: dict[str, list[float]] = defaultdict(list)

        # _lock: a threading Lock that serialises access to `_requests`.
        # FastAPI's async event loop can interleave coroutines at every
        # `await`, and if multiple requests from the same IP arrive
        # concurrently we must avoid data races on the shared dict/lists.
        self._lock = Lock()

    def _cleanup(self, key: str, now: float) -> None:
        """Remove expired timestamps."""
        # Calculate the oldest timestamp we still care about.
        # Anything at or before this cutoff is outside the window.
        cutoff = now - self.window_seconds

        # Rebuild the list keeping only timestamps that are strictly
        # newer than the cutoff.  This prevents unbounded memory growth:
        # without it, the list for a busy IP would grow forever.
        self._requests[key] = [t for t in self._requests[key] if t > cutoff]

    def check(self, key: str) -> bool:
        """Check if a request is allowed. Returns True if allowed."""
        # Grab the current time once so cleanup and the new entry share
        # a consistent "now" — avoids subtle off-by-one timing issues.
        now = time.time()

        # Acquire the lock so no other coroutine can read or mutate
        # `_requests` while we're in the middle of cleanup + insert.
        with self._lock:
            # First, throw away any timestamps that have slid out of the window.
            self._cleanup(key, now)

            # If the remaining count is at or above the cap, deny the request.
            if len(self._requests[key]) >= self.max_requests:
                return False  # Caller should respond with HTTP 429

            # Otherwise, record this request's timestamp and allow it through.
            self._requests[key].append(now)
            return True

    def get_client_key(self, request: Request) -> str:
        """Extract client identifier from request."""
        # In production the app sits behind Nginx (or another reverse proxy),
        # which sets X-Forwarded-For to the real client IP.  We take the
        # *first* entry because proxies append; the first is the originator.
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            # "203.0.113.5, 10.0.0.1" → take "203.0.113.5"
            return forwarded.split(",")[0].strip()

        # Fallback: no proxy header → use the direct TCP peer address.
        # `request.client` can be None in certain test harness scenarios,
        # so we guard against that with "unknown".
        client = request.client
        return client.host if client else "unknown"


# ---------------------------------------------------------------------------
# Module-level singleton: one rate limiter shared across all assessment routes
# ---------------------------------------------------------------------------

# Pick the request cap based on the deployment environment.
# Local dev gets 100 req/min so developers aren't constantly throttled
# while iterating; production gets 10 req/min to protect API budgets.
_max_req = 100 if settings.ENVIRONMENT == "local" else 10

# Instantiate the limiter at import time so it lives for the lifetime
# of the process and accumulates state across requests.
assessment_limiter = RateLimiter(max_requests=_max_req, window_seconds=60)


async def check_assessment_rate_limit(request: Request) -> None:
    """FastAPI dependency to enforce rate limits on assessment endpoints."""
    # Usage in a route:
    #   @router.post("/", dependencies=[Depends(check_assessment_rate_limit)])
    #   async def create_assessment(...): ...
    #
    # FastAPI calls this function before the route handler.  If it raises,
    # the handler never executes.

    # Determine which client is making this request (by IP).
    key = assessment_limiter.get_client_key(request)

    # Ask the limiter whether this client is within their quota.
    if not assessment_limiter.check(key):
        # Over the limit — raise a 429 "Too Many Requests" so the client
        # knows to back off.  The detail message is returned in the JSON body.
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please wait before running another assessment.",
        )
