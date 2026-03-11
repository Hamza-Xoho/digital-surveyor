# =============================================================================
# User models — authentication & ownership
# =============================================================================
# The User table is the root of the ownership hierarchy.  Every other
# user-scoped entity (Assessment, Route, Job, SavedLocation) has a
# foreign key back to User with CASCADE delete.
# =============================================================================

import uuid
from datetime import datetime

from pydantic import EmailStr
from sqlalchemy import DateTime
from sqlmodel import Field, Relationship, SQLModel

from app.models.base import get_datetime_utc


# Shared properties that appear in BOTH the database row and all API schemas.
# By inheriting from this base, the create / update / public schemas stay in
# sync with the actual table columns automatically.
class UserBase(SQLModel):
    # Indexed + unique so we can look users up by email quickly and prevent
    # duplicate registrations.
    email: EmailStr = Field(unique=True, index=True, max_length=255)
    # Soft-delete flag — when False the user cannot log in, but their data
    # (assessments, routes, jobs) is preserved for auditing.
    is_active: bool = True
    # Grants access to admin-only endpoints (user management, system settings).
    is_superuser: bool = False
    # Optional display name; not used for auth, just for UI greeting.
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on creation — adds the plaintext password
# which will be hashed before storage.  The min_length / max_length constraints
# enforce basic password policy at the schema level.
class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128)


# Self-service registration schema — deliberately omits is_active and
# is_superuser so that callers cannot grant themselves elevated privileges.
class UserRegister(SQLModel):
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on update, all are optional.
# ``email`` is re-declared as Optional (with ``None`` default) so that a
# PATCH request can omit it without triggering Pydantic validation errors.
class UserUpdate(UserBase):
    email: EmailStr | None = Field(default=None, max_length=255)  # type: ignore
    password: str | None = Field(default=None, min_length=8, max_length=128)


# A restricted update schema for non-admin users editing their own profile.
# They can change their name and email but NOT their role flags.
class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)


# Dedicated schema for the "change my password" endpoint.  Requires the
# current password so that a stolen session token alone cannot reset it.
class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


# Database model, database table inferred from class name ("user").
# This is the actual PostgreSQL table.  The UUID primary key avoids
# sequential integer IDs that could leak user counts.
class User(UserBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # The bcrypt-hashed password — plaintext is NEVER stored.
    hashed_password: str
    # Timezone-aware creation timestamp; used for audit trails and sorting.
    created_at: datetime | None = Field(
        default_factory=get_datetime_utc,
        sa_type=DateTime(timezone=True),  # type: ignore
    )
    # ORM relationships — cascade_delete=True means deleting a user
    # automatically removes all their child records (assessments, saved
    # locations, routes, jobs) in a single transaction.
    assessments: list["Assessment"] = Relationship(back_populates="owner", cascade_delete=True)  # noqa: F821
    saved_locations: list["SavedLocation"] = Relationship(back_populates="owner", cascade_delete=True)  # noqa: F821
    routes: list["Route"] = Relationship(back_populates="owner", cascade_delete=True)  # noqa: F821
    jobs: list["Job"] = Relationship(back_populates="owner", cascade_delete=True)  # noqa: F821


# Properties to return via API — exposes the UUID and created_at but
# deliberately hides hashed_password so it never leaks to the frontend.
class UserPublic(UserBase):
    id: uuid.UUID
    created_at: datetime | None = None


# Paginated list wrapper used by the "GET /users" admin endpoint.
class UsersPublic(SQLModel):
    data: list[UserPublic]
    count: int
