# ---------------------------------------------------------------------------
# BIG PICTURE
# ---------------------------------------------------------------------------
# This module defines the "utils" API router — a small collection of
# administrative / operational endpoints that are not part of the core
# business logic (assessments, users, etc.) but are essential for running
# the application reliably in production.
#
# Endpoints provided:
#
#   GET  /utils/health-check/   Liveness probe.  Returns True so that
#                                Docker, Kubernetes, or any external
#                                monitoring tool can verify the API
#                                process is up and able to serve HTTP.
#
#   POST /utils/test-email/     Superuser-only.  Sends a test email to a
#                                given address.  Useful for verifying that
#                                the SMTP configuration (host, port, creds,
#                                TLS) is correct after deployment or when
#                                troubleshooting mail delivery issues.
#
#   POST /utils/purge-cache/    Superuser-only.  Manually purges expired
#                                rows from the GeoCache table.  The cache
#                                stores responses from expensive external
#                                geospatial APIs (OS Data Hub, HERE maps,
#                                Overpass / OpenStreetMap).  Each entry has
#                                a TTL (expires_at timestamp), but this
#                                endpoint lets an admin force cleanup
#                                without waiting for a background job.
# ---------------------------------------------------------------------------

from fastapi import APIRouter, Depends

# EmailStr is a Pydantic type that validates the input is a well-formed
# email address (e.g. "user@example.com").  FastAPI uses this for automatic
# request-body validation so we reject obviously bad addresses before any
# work is done.
from pydantic.networks import EmailStr

# Dependency that extracts the current user from the JWT token in the
# Authorization header AND verifies they have the is_superuser flag set.
# If not, it raises a 403 Forbidden before the endpoint body runs.
from app.api.deps import get_current_active_superuser

# Message is a lightweight SQLModel schema (not backed by a DB table)
# used as the standard JSON response envelope: {"message": "..."}
from app.models import Message

# purge_expired_cache opens a DB session, deletes all GeoCache rows whose
# expires_at is in the past, commits, and returns the count of deleted rows.
from app.services.cache import purge_expired_cache

# generate_test_email renders an HTML template with the project name and
# target address; send_email dispatches it via the configured SMTP server.
from app.utils import generate_test_email, send_email

# ---------------------------------------------------------------------------
# Router setup
# ---------------------------------------------------------------------------
# All endpoints in this file will be mounted under the "/utils" URL prefix
# (e.g. /api/v1/utils/health-check/).  The "utils" tag groups them together
# in the auto-generated OpenAPI / Swagger documentation.
router = APIRouter(prefix="/utils", tags=["utils"])


# ---------------------------------------------------------------------------
# POST /utils/test-email/
# ---------------------------------------------------------------------------
# Purpose: Allow a superuser to trigger a test email so they can confirm
#          the SMTP pipeline works end-to-end (template rendering, relay,
#          inbox delivery).
#
# Access control: The `dependencies` list runs get_current_active_superuser
#   *before* the handler.  If the caller is not authenticated or not a
#   superuser, FastAPI short-circuits with a 403 and never calls test_email().
#
# Status 201: We use 201 ("Created") instead of the default 200 because
#   the request has the side-effect of creating an outbound email — it is
#   not idempotent.
@router.post(
    "/test-email/",
    dependencies=[Depends(get_current_active_superuser)],
    status_code=201,
)
def test_email(email_to: EmailStr) -> Message:
    """
    Test emails.
    """
    # Build the email subject + HTML body from the Jinja2 template stored
    # in the email-templates directory.  The returned EmailData object
    # contains .subject and .html_content attributes.
    email_data = generate_test_email(email_to=email_to)

    # Hand off to the SMTP layer.  This is a synchronous (blocking) call —
    # acceptable here because test emails are rare, admin-only operations.
    send_email(
        email_to=email_to,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )

    # Return a simple confirmation message.  The caller can also check the
    # target inbox (or mailcatcher in dev) for the actual email.
    return Message(message="Test email sent")


# ---------------------------------------------------------------------------
# GET /utils/health-check/
# ---------------------------------------------------------------------------
# Purpose: Minimal liveness probe.  Docker HEALTHCHECK, Kubernetes
#   livenessProbe, or an uptime monitor hits this endpoint periodically.
#   A 200 + True response means the ASGI server (uvicorn) is alive and
#   accepting connections.
#
# Notes:
#   - No authentication required — health checks must be callable by
#     infrastructure tooling that does not possess a JWT.
#   - This is intentionally async (non-blocking) so it never holds up
#     the event loop even under heavy load.
#   - It does NOT check database connectivity; a separate "readiness"
#     probe would be needed for that.
@router.get("/health-check/")
async def health_check() -> bool:
    # Returning a plain boolean (True).  FastAPI serializes this as JSON:
    # the response body will be the literal `true`.
    return True


# ---------------------------------------------------------------------------
# POST /utils/purge-cache/
# ---------------------------------------------------------------------------
# Purpose: Let a superuser manually evict stale entries from the GeoCache
#   table.  The GeoCache stores serialized JSON responses from costly
#   external geospatial APIs:
#     - Ordnance Survey Data Hub (address/geometry lookups)
#     - HERE (route analysis for vehicle access)
#     - Overpass / OpenStreetMap (road width, bridge height, weight limits)
#
#   Each cached row has an expires_at timestamp; once past that time the
#   data is considered stale.  This endpoint removes all such stale rows
#   so fresh data will be fetched on the next request.
#
# Why manual purge?  In development or after changing TTL settings, an
#   admin may want to force-clear the cache immediately rather than
#   waiting for the next scheduled cleanup or individual TTL expiry.
#
# Access control: Same superuser guard as test-email — non-admins get 403.
@router.post(
    "/purge-cache/",
    dependencies=[Depends(get_current_active_superuser)],
)
def purge_cache() -> Message:
    """Purge all expired geo-cache entries (admin only)."""
    # Delegate to the service layer.  purge_expired_cache() opens its own
    # DB session, deletes rows where expires_at < now(UTC), commits, and
    # returns the integer count of rows that were removed.
    count = purge_expired_cache()

    # Report back how many rows were purged so the admin has visibility
    # into cache size / churn.  A count of 0 is normal — it means there
    # were no expired entries at the time of the call.
    return Message(message=f"Purged {count} expired cache entries")
