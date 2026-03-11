# =============================================================================
# models package — backward-compatible re-export hub
# =============================================================================
# This __init__.py re-exports every symbol that was previously available from
# the monolithic models.py file.  All existing imports like:
#
#     from app.models import User, Assessment, Token
#
# continue to work unchanged.
#
# The actual definitions are now split into focused domain modules:
#   - base.py          — get_datetime_utc() and SQLModel re-export
#   - users.py         — User, UserCreate, UserUpdate, UserPublic, etc.
#   - assessments.py   — VehicleProfile, Assessment, SavedLocation
#   - routing.py       — Route, RouteLeg, Constraint, RouteConstraint
#   - jobs.py          — Questionnaire, Job, DriverFeedback
#   - infrastructure.py — GeoCache, ApiQuotaUsage, AppSetting
#   - schemas.py       — Message, Token, TokenPayload, NewPassword
# =============================================================================

from app.models.base import SQLModel, get_datetime_utc  # noqa: F401

from app.models.users import (  # noqa: F401
    UpdatePassword,
    User,
    UserBase,
    UserCreate,
    UserPublic,
    UserRegister,
    UserUpdate,
    UserUpdateMe,
    UsersPublic,
)

from app.models.assessments import (  # noqa: F401
    Assessment,
    SavedLocation,
    VehicleProfile,
)

from app.models.routing import (  # noqa: F401
    Constraint,
    Route,
    RouteConstraint,
    RouteLeg,
)

from app.models.jobs import (  # noqa: F401
    DriverFeedback,
    Job,
    Questionnaire,
)

from app.models.infrastructure import (  # noqa: F401
    ApiQuotaUsage,
    AppSetting,
    GeoCache,
)

from app.models.schemas import (  # noqa: F401
    Message,
    NewPassword,
    Token,
    TokenPayload,
)
