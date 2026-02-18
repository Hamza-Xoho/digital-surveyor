"""Settings endpoints — manage API keys and system configuration (superuser only)."""

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session, select

from app.api.deps import get_current_active_superuser
from app.core.api_quotas import quota_manager
from app.core.config import settings
from app.core.db import engine
from app.models import AppSetting

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/settings",
    tags=["settings"],
    dependencies=[Depends(get_current_active_superuser)],
)

# Keys in the AppSetting table that map to settings attributes
_API_KEY_MAP = {
    "OS_API_KEY": "OS_API_KEY",
    "HERE_API_KEY": "HERE_API_KEY",
    "MAPILLARY_TOKEN": "MAPILLARY_TOKEN",
}


def _mask_key(key: str) -> str:
    """Return a masked version of an API key for display purposes."""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]


class ApiKeyStatus(BaseModel):
    os_api_key: str
    here_api_key: str
    mapillary_token: str
    os_configured: bool
    here_configured: bool
    mapillary_configured: bool


class ApiKeyUpdate(BaseModel):
    os_api_key: str | None = None
    here_api_key: str | None = None
    mapillary_token: str | None = None


def _build_api_key_status() -> ApiKeyStatus:
    """Build current API key status from settings."""
    return ApiKeyStatus(
        os_api_key=_mask_key(settings.OS_API_KEY),
        here_api_key=_mask_key(settings.HERE_API_KEY),
        mapillary_token=_mask_key(settings.MAPILLARY_TOKEN),
        os_configured=bool(settings.OS_API_KEY),
        here_configured=bool(settings.HERE_API_KEY),
        mapillary_configured=bool(settings.MAPILLARY_TOKEN),
    )


def _upsert_setting(session: Session, key: str, value: str) -> None:
    """Insert or update a single AppSetting row."""
    from app.models import get_datetime_utc

    existing = session.exec(
        select(AppSetting).where(AppSetting.key == key)
    ).first()
    if existing:
        existing.value = value
        existing.updated_at = get_datetime_utc()
    else:
        session.add(AppSetting(key=key, value=value))


def _persist_api_key(setting_key: str, value: str) -> None:
    """Save a single API key to the database."""
    try:
        with Session(engine) as session:
            _upsert_setting(session, setting_key, value)
            session.commit()
    except Exception:
        logger.warning(
            "Failed to persist %s to database — key saved in memory only",
            setting_key,
            exc_info=True,
        )


def load_persisted_settings() -> None:
    """Load API keys from the AppSetting table into the settings object.

    Called once at startup, AFTER the database is available.
    Keys in the DB override the (usually empty) .env values.
    """
    try:
        with Session(engine) as session:
            for db_key, attr_name in _API_KEY_MAP.items():
                row = session.exec(
                    select(AppSetting).where(AppSetting.key == db_key)
                ).first()
                if row and row.value:
                    setattr(settings, attr_name, row.value)
                    logger.info(
                        "[Settings] Restored %s from database (%s)",
                        db_key,
                        _mask_key(row.value),
                    )
    except Exception:
        logger.warning(
            "[Settings] Could not load settings from DB — using .env values",
            exc_info=True,
        )


@router.get("/api-keys", response_model=ApiKeyStatus)
def get_api_key_status() -> ApiKeyStatus:
    """
    Get the current status of configured API keys.
    Keys are masked for security — only first/last 4 chars shown.
    """
    return _build_api_key_status()


@router.put("/api-keys", response_model=ApiKeyStatus)
def update_api_keys(keys: ApiKeyUpdate) -> ApiKeyStatus:
    """
    Update API keys at runtime. Only non-null fields are updated.
    Changes are persisted to the database and survive container restarts.
    """
    if keys.os_api_key is not None:
        settings.OS_API_KEY = keys.os_api_key
        _persist_api_key("OS_API_KEY", keys.os_api_key)

    if keys.here_api_key is not None:
        settings.HERE_API_KEY = keys.here_api_key
        _persist_api_key("HERE_API_KEY", keys.here_api_key)

    if keys.mapillary_token is not None:
        settings.MAPILLARY_TOKEN = keys.mapillary_token
        _persist_api_key("MAPILLARY_TOKEN", keys.mapillary_token)

    return _build_api_key_status()


@router.get("/api-quotas")
def get_api_quotas() -> dict:
    """
    Get current API quota usage for all external APIs.
    Shows daily/monthly usage and limits for each provider.
    """
    return quota_manager.get_all_usage()
