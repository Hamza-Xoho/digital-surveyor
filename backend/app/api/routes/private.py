# =============================================================================
# BIG PICTURE
# =============================================================================
# This module provides a DEVELOPMENT-ONLY API endpoint for creating users
# without any authentication or authorization checks.
#
# Why does this exist?
# During local development, a developer often needs to quickly seed the
# database with test users. Going through the full signup flow (email
# verification, etc.) every time is slow and painful. This endpoint lets
# you POST a JSON body with email/password/full_name and instantly get
# back a fully persisted user.
#
# Safety: This router is conditionally registered in api/main.py ONLY when
# settings.ENVIRONMENT == "local". In staging/production deployments the
# endpoint simply does not exist in the application, so there is zero risk
# of unauthenticated user creation in live environments.
# =============================================================================

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

# SessionDep is a FastAPI dependency (Annotated type) that injects a
# SQLModel Session connected to the PostgreSQL database. It handles
# opening and closing the DB session automatically per-request.
from app.api.deps import SessionDep

# get_password_hash takes a plaintext password and returns a bcrypt hash.
# We never store raw passwords -- only their hashes.
from app.core.security import get_password_hash

from app.models import (
    # User is the SQLModel ORM model mapped to the "user" table in PostgreSQL.
    User,
    # UserPublic is a Pydantic schema that defines which User fields are safe
    # to expose in API responses (e.g. it excludes hashed_password).
    UserPublic,
)

# Create a sub-router scoped to /private with the "private" OpenAPI tag.
# All routes defined below will be prefixed with /api/v1/private/ once
# this router is included in the main api_router (see api/main.py).
router = APIRouter(tags=["private"], prefix="/private")


class PrivateUserCreate(BaseModel):
    """
    Request body schema for the private user-creation endpoint.

    This is intentionally simpler than the public UserCreate / UserRegister
    schemas defined in models.py -- it skips validation constraints like
    min password length because this endpoint is only used by developers
    during local testing who already know what they are doing.

    Note: we use a plain Pydantic BaseModel (not SQLModel) because this
    schema is purely for request validation, not for database mapping.
    """

    email: str  # The new user's email address (used as their login identifier).
    password: str  # Plaintext password; will be hashed before storage.
    full_name: str  # Display name shown in the UI.

    # Whether the user's email is pre-verified. Defaults to False so the
    # developer can test both verified and unverified flows. Note: although
    # this field is accepted in the request body, it is NOT currently passed
    # through to the User model below (see the create_user function). This
    # means the field is effectively unused -- a potential area for future
    # improvement if developers need to create pre-verified test users.
    is_verified: bool = False


# --- Endpoint: POST /private/users/ ---
# Registers this function as the handler for POST requests to /private/users/.
# response_model=UserPublic tells FastAPI to serialize the returned User ORM
# object through the UserPublic schema, which strips sensitive fields like
# hashed_password from the JSON response.
@router.post("/users/", response_model=UserPublic)
def create_user(user_in: PrivateUserCreate, session: SessionDep) -> Any:
    """
    Create a new user.
    """

    # Build a new User ORM instance. We hash the plaintext password here
    # so that only the bcrypt digest is stored in the database -- the raw
    # password is never persisted. Note that fields like is_active and
    # is_superuser are not set here; they inherit their defaults from the
    # UserBase model (is_active=True, is_superuser=False).
    user = User(
        email=user_in.email,
        full_name=user_in.full_name,
        hashed_password=get_password_hash(user_in.password),
    )

    # Add the new user to the current database session (marks it for INSERT)
    # and commit the transaction to persist it in PostgreSQL.
    session.add(user)
    session.commit()

    # Return the ORM object directly; FastAPI will serialize it through the
    # UserPublic response_model, so the client receives a JSON object with
    # id, email, full_name, is_active, is_superuser, and created_at -- but
    # NOT the hashed_password.
    return user
