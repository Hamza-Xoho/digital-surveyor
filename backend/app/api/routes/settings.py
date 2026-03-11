# ---------------------------------------------------------------------------
# BIG PICTURE
# ---------------------------------------------------------------------------
# This module provides the admin-only Settings API for the Digital Surveyor
# application.  The app relies on three external geospatial / mapping APIs:
#
#   1. OS Data Hub  (Ordnance Survey)  -- UK mapping data
#   2. HERE          (HERE Technologies) -- geocoding & routing
#   3. Mapillary     (Meta / Mapillary) -- street-level imagery
#
# Each service requires an API key (or token) to authenticate requests.
# Rather than hard-coding keys or requiring a container rebuild, this module
# lets a superuser manage them at runtime through two mechanisms:
#
#   * In-memory: The global `settings` singleton (from app.core.config) is
#     updated immediately so all downstream code picks up the new key.
#
#   * Persistent: Each key is also written to the `appsetting` database
#     table (key-value store) so it survives container restarts.  At
#     startup, `load_persisted_settings()` reads the table and patches
#     the settings singleton BEFORE any API calls are made.
#
# For security, key values are never returned in full to the frontend;
# they are masked so only the first and last 4 characters are visible
# (e.g. "sk-l****ab12").
#
# A companion `/api-quotas` endpoint exposes the current usage counters
# for every external API, letting admins monitor consumption against
# daily/monthly limits without leaving the app.
#
# All routes in this module are protected by the `get_current_active_superuser`
# dependency -- non-admin users receive a 403.
# ---------------------------------------------------------------------------

"""Settings endpoints — manage API keys and system configuration (superuser only)."""

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session, select

# Dependency that extracts the current user from the JWT token and raises
# 403 if the user is not an active superuser.  Applied at the *router*
# level so every route defined here inherits the check automatically.
from app.api.deps import get_current_active_superuser

# Global singleton that tracks per-API usage counts (daily & monthly).
# It exposes helper methods to record a call and to retrieve a summary
# dict consumed by the /api-quotas endpoint.
from app.core.api_quotas import quota_manager

# The pydantic-settings singleton holding all runtime config (loaded
# initially from environment variables / .env file).  We mutate its
# attributes in-place when API keys are updated so every part of the
# application immediately sees the new values.
from app.core.config import settings

# SQLAlchemy engine instance — used to open ad-hoc sessions for
# persisting and loading API keys outside the normal request lifecycle.
from app.core.db import engine

# SQLModel table class for the `appsetting` database table — a simple
# key-value store used to persist runtime configuration.
from app.models import AppSetting

# Module-level logger.  Messages from this module appear under the
# "app.api.routes.settings" namespace in the log output.
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Router setup
# ---------------------------------------------------------------------------
# All routes registered on this router share:
#   - URL prefix "/settings" (appended to the global API prefix, e.g.
#     /api/v1/settings/api-keys)
#   - The "settings" OpenAPI tag for documentation grouping
#   - Superuser authentication enforced before any handler runs
# ---------------------------------------------------------------------------
router = APIRouter(
    prefix="/settings",
    tags=["settings"],
    dependencies=[Depends(get_current_active_superuser)],
)

# ---------------------------------------------------------------------------
# Mapping from database key names to settings attribute names.
#
# The *keys* are the strings stored in the `appsetting.key` column.
# The *values* are the corresponding attribute names on the `settings`
# singleton.  Today they happen to be identical, but the mapping is kept
# explicit so either side can be renamed independently in the future.
# ---------------------------------------------------------------------------
_API_KEY_MAP = {
    "OS_API_KEY": "OS_API_KEY",          # Ordnance Survey Data Hub
    "HERE_API_KEY": "HERE_API_KEY",      # HERE geocoding / routing
    "MAPILLARY_TOKEN": "MAPILLARY_TOKEN",  # Mapillary street imagery
}


# ---------------------------------------------------------------------------
# Utility: key masking
# ---------------------------------------------------------------------------
def _mask_key(key: str) -> str:
    """Return a masked version of an API key for display purposes.

    Examples:
        "" -> ""                        (empty key: not configured)
        "short"  -> "*****"             (<=8 chars: fully masked)
        "sk-longapikey123" -> "sk-l****y123"  (show first 4 + last 4)

    This prevents accidental exposure of raw keys in the admin UI or
    API responses while still letting the admin confirm *which* key is
    configured.
    """
    # Empty string means the key is not configured at all.
    if not key:
        return ""

    # Very short keys cannot be partially revealed without giving away
    # too much information, so we mask them entirely.
    if len(key) <= 8:
        return "*" * len(key)

    # For longer keys, reveal the first 4 and last 4 characters and
    # replace everything in between with asterisks.  This provides a
    # recognisable fingerprint without exposing the secret.
    return key[:4] + "*" * (len(key) - 8) + key[-4:]


# ---------------------------------------------------------------------------
# Pydantic schemas for request / response bodies
# ---------------------------------------------------------------------------

class ApiKeyStatus(BaseModel):
    """Response model returned by GET and PUT /api-keys.

    Contains the masked value for each key plus a boolean flag indicating
    whether the key is configured (non-empty).  The frontend uses the
    booleans to show a green/red status indicator and the masked strings
    as display labels.
    """
    os_api_key: str           # Masked OS Data Hub key (display only)
    here_api_key: str         # Masked HERE key (display only)
    mapillary_token: str      # Masked Mapillary token (display only)
    os_configured: bool       # True if OS_API_KEY is non-empty
    here_configured: bool     # True if HERE_API_KEY is non-empty
    mapillary_configured: bool  # True if MAPILLARY_TOKEN is non-empty


class ApiKeyUpdate(BaseModel):
    """Request body for PUT /api-keys.

    All fields are optional (None means "don't change this key").  This
    lets the frontend submit a partial update -- e.g. changing only the
    HERE key without touching the others.
    """
    os_api_key: str | None = None
    here_api_key: str | None = None
    mapillary_token: str | None = None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_api_key_status() -> ApiKeyStatus:
    """Build current API key status from settings.

    Reads the live values from the in-memory `settings` singleton,
    masks each one, and assembles the response model.  Called by both
    the GET and PUT handlers to ensure consistent output.
    """
    return ApiKeyStatus(
        # Mask each key so raw secrets are never sent over the wire.
        os_api_key=_mask_key(settings.OS_API_KEY),
        here_api_key=_mask_key(settings.HERE_API_KEY),
        mapillary_token=_mask_key(settings.MAPILLARY_TOKEN),
        # bool() on a non-empty string is True; on "" or None is False.
        os_configured=bool(settings.OS_API_KEY),
        here_configured=bool(settings.HERE_API_KEY),
        mapillary_configured=bool(settings.MAPILLARY_TOKEN),
    )


def _upsert_setting(session: Session, key: str, value: str) -> None:
    """Insert or update a single AppSetting row.

    Performs an "upsert" pattern:
      - If a row with the given key already exists, update its value
        and refresh `updated_at` so we know when it last changed.
      - If no row exists yet, create a new one (the default
        `updated_at` is set automatically by the model factory).

    The caller is responsible for committing the session.
    """
    # Import here to avoid a circular import at module load time.
    # `get_datetime_utc` returns a timezone-aware UTC datetime.
    from app.models import get_datetime_utc

    # Try to find an existing row for this key.
    existing = session.exec(
        select(AppSetting).where(AppSetting.key == key)
    ).first()

    if existing:
        # UPDATE path — overwrite the value and bump the timestamp.
        existing.value = value
        existing.updated_at = get_datetime_utc()
    else:
        # INSERT path — create a brand-new row; ID and updated_at
        # are set by the model's default factories.
        session.add(AppSetting(key=key, value=value))


def _persist_api_key(setting_key: str, value: str) -> None:
    """Save a single API key to the database.

    Opens a short-lived session, upserts the row, and commits.  If the
    database is unreachable (e.g. during development without a DB) the
    exception is swallowed and a warning is logged.  The key will still
    live in memory for the current process lifetime -- it just won't
    survive a restart.
    """
    try:
        with Session(engine) as session:
            _upsert_setting(session, setting_key, value)
            session.commit()
    except Exception:
        # Graceful degradation: the admin's key update still takes
        # effect in memory even if the DB write fails.  The warning
        # includes the full traceback (exc_info=True) for debugging.
        logger.warning(
            "Failed to persist %s to database — key saved in memory only",
            setting_key,
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# Startup hook — called from app/main.py at application boot
# ---------------------------------------------------------------------------

def load_persisted_settings() -> None:
    """Load API keys from the AppSetting table into the settings object.

    Called once at startup, AFTER the database is available.
    Keys in the DB override the (usually empty) .env values.

    This is the counterpart of `_persist_api_key`: that function writes
    keys to the DB when they are updated via the API; this function reads
    them back when the server starts.  Together they ensure that keys
    entered through the admin UI persist across container restarts without
    needing to edit environment variables or rebuild images.
    """
    try:
        with Session(engine) as session:
            # Iterate over every known API-key mapping and attempt to
            # restore it from the database.
            for db_key, attr_name in _API_KEY_MAP.items():
                row = session.exec(
                    select(AppSetting).where(AppSetting.key == db_key)
                ).first()
                # Only overwrite the in-memory setting if the DB row
                # exists AND has a non-empty value.  This prevents an
                # empty DB row from clobbering a valid .env-based key.
                if row and row.value:
                    # Dynamically set the attribute on the settings
                    # singleton (e.g. settings.OS_API_KEY = "...").
                    setattr(settings, attr_name, row.value)
                    # Log a confirmation with the masked value so the
                    # admin can verify the correct key was loaded
                    # without exposing the raw secret in the logs.
                    logger.info(
                        "[Settings] Restored %s from database (%s)",
                        db_key,
                        _mask_key(row.value),
                    )
    except Exception:
        # If the database is unreachable (e.g. during testing or if the
        # prestart migration hasn't run yet), fall back silently to
        # whatever values are already in the settings (from .env).
        logger.warning(
            "[Settings] Could not load settings from DB — using .env values",
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------

@router.get("/api-keys", response_model=ApiKeyStatus)
def get_api_key_status() -> ApiKeyStatus:
    """
    Get the current status of configured API keys.
    Keys are masked for security — only first/last 4 chars shown.

    Used by the admin Settings page to display a table of API keys with
    green/red indicators showing which services are ready to use.
    """
    return _build_api_key_status()


@router.put("/api-keys", response_model=ApiKeyStatus)
def update_api_keys(keys: ApiKeyUpdate) -> ApiKeyStatus:
    """
    Update API keys at runtime. Only non-null fields are updated.
    Changes are persisted to the database and survive container restarts.

    The update is a two-step process for each key:
      1. Write to the in-memory `settings` singleton (immediate effect).
      2. Persist to the `appsetting` DB table (survives restarts).

    If persistence fails, the in-memory update still stands -- the admin
    just gets a warning in the logs that the key won't survive a restart.
    """
    # Each block checks for None (meaning "caller didn't send this field")
    # rather than falsy, because an empty string "" is a valid intent to
    # *clear* a key.

    if keys.os_api_key is not None:
        # Step 1: Update the live config so all subsequent OS Data Hub
        # calls use the new key immediately.
        settings.OS_API_KEY = keys.os_api_key
        # Step 2: Write to DB for restart survival.
        _persist_api_key("OS_API_KEY", keys.os_api_key)

    if keys.here_api_key is not None:
        settings.HERE_API_KEY = keys.here_api_key
        _persist_api_key("HERE_API_KEY", keys.here_api_key)

    if keys.mapillary_token is not None:
        settings.MAPILLARY_TOKEN = keys.mapillary_token
        _persist_api_key("MAPILLARY_TOKEN", keys.mapillary_token)

    # Return the updated (masked) status so the frontend can refresh its
    # display without a separate GET call.
    return _build_api_key_status()


@router.get("/api-quotas")
def get_api_quotas() -> dict:
    """
    Get current API quota usage for all external APIs.
    Shows daily/monthly usage and limits for each provider.

    Delegates to the `quota_manager` singleton, which maintains in-memory
    counters (periodically flushed to the DB) for every registered
    external API.  The returned dict typically contains entries like:
        {
            "os_data_hub": {"daily_count": 42, "daily_limit": 1000, ...},
            "here":        {"monthly_count": 150, "monthly_limit": 5000, ...},
            ...
        }
    The frontend renders these as progress bars on the Settings > Quotas
    tab.
    """
    return quota_manager.get_all_usage()
