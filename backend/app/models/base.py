# =============================================================================
# Shared base utilities for all model modules.
#
# Contains the UTC datetime factory used as the default for every
# ``created_at`` / ``updated_at`` column across the application.
# Keeping it here avoids circular imports between domain modules.
# =============================================================================

from datetime import datetime, timezone

from sqlmodel import SQLModel  # noqa: F401 — re-exported for Alembic metadata


def get_datetime_utc() -> datetime:
    """Return the current moment in UTC.

    Used as the default_factory for every ``created_at`` / ``updated_at``
    column so that timestamps are consistently timezone-aware UTC values
    regardless of the server's local clock setting.
    """
    return datetime.now(timezone.utc)
