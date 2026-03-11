# =============================================================================
# Infrastructure / caching / configuration models
# =============================================================================
# These tables support the system's operational needs: caching expensive API
# responses, tracking API quota usage, and storing runtime configuration.
# =============================================================================

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime
from sqlmodel import Field, SQLModel

from app.models.base import get_datetime_utc


class GeoCache(SQLModel, table=True):
    """Cache for expensive geospatial API responses (geocoding, routing, etc.).

    Each entry is keyed by a deterministic cache_key (typically a hash of the
    request parameters) and expires after a configurable TTL.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    cache_key: str = Field(unique=True, index=True, max_length=255)
    data_json: str
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))  # type: ignore
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class ApiQuotaUsage(SQLModel, table=True):
    """Persisted API quota counters — survives backend restarts.

    One row per API. Updated periodically by the quota manager's
    background flush, and loaded once at startup.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    api_name: str = Field(unique=True, index=True, max_length=50)
    daily_count: int = 0
    monthly_count: int = 0
    last_daily_reset: date = Field(sa_type=Date())  # type: ignore
    last_monthly_reset: date = Field(sa_type=Date())  # type: ignore
    updated_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )


class AppSetting(SQLModel, table=True):
    """Key-value store for app configuration that must survive restarts.

    Used for API keys entered via the settings UI.  One row per setting key.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    key: str = Field(unique=True, index=True, max_length=100)
    value: str = Field(max_length=2000)
    updated_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
