# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the "dependency injection hub" for the entire FastAPI backend.
#
# FastAPI's `Depends()` system lets route handlers declare what they need
# (a database session, the current authenticated user, etc.) as function
# parameters.  FastAPI then calls the appropriate provider function
# automatically before each request and injects the result.
#
# Everything defined here is imported by the route modules in
# `app/api/routes/`.  The dependency chain looks like this:
#
#   Route handler
#     -> CurrentUser  (needs an authenticated, active User object)
#         -> get_current_user()
#             -> TokenDep   (extracts Bearer token from Authorization header)
#                 -> reusable_oauth2  (OAuth2 scheme that reads the header)
#             -> SessionDep (provides a per-request database session)
#                 -> get_db()
#
# By centralising these dependencies we avoid duplicating auth logic,
# database session management, and permission checks across every endpoint.
# =============================================================================

from collections.abc import Generator
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from pydantic import ValidationError
from sqlmodel import Session

from app.core import security  # Contains ALGORITHM constant (HS256) and token utilities
from app.core.config import settings  # Pydantic Settings instance with SECRET_KEY, API prefix, etc.
from app.core.db import engine  # The global SQLAlchemy / SQLModel engine (connection pool)
from app.models import TokenPayload, User  # TokenPayload is a Pydantic model for JWT claims; User is the ORM model

# ---------------------------------------------------------------------------
# OAuth2 scheme declaration
# ---------------------------------------------------------------------------
# OAuth2PasswordBearer tells FastAPI two things:
#   1. The URL where clients obtain tokens (used only for OpenAPI docs / Swagger UI).
#   2. That every request using this dependency must carry an
#      `Authorization: Bearer <token>` header.
# It does NOT perform any validation itself -- it merely extracts the raw
# token string so downstream dependencies (get_current_user) can decode it.
reusable_oauth2 = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/login/access-token"
)


# ---------------------------------------------------------------------------
# Database session dependency
# ---------------------------------------------------------------------------
def get_db() -> Generator[Session, None, None]:
    """Yield a SQLModel Session that is automatically closed after the request.

    Using a generator with `yield` turns this into a context-managed
    dependency: FastAPI calls `next()` to get the session before the route
    handler runs, and then resumes the generator (triggering the `with`
    block's cleanup) after the response is sent.  This guarantees the
    database connection is returned to the pool even if the handler raises.
    """
    with Session(engine) as session:
        yield session  # The route handler receives this session object


# ---------------------------------------------------------------------------
# Annotated type aliases  (PEP 593 style)
# ---------------------------------------------------------------------------
# These combine a plain type hint with a Depends() marker so that route
# handlers can simply write `session: SessionDep` instead of the more
# verbose `session: Annotated[Session, Depends(get_db)]`.

# SessionDep -- injects a live database session into any route parameter
# annotated with this type.
SessionDep = Annotated[Session, Depends(get_db)]

# TokenDep -- injects the raw JWT string extracted from the Authorization
# header.  If the header is missing or malformed, FastAPI will automatically
# return a 401 before the route handler is even called.
TokenDep = Annotated[str, Depends(reusable_oauth2)]


# ---------------------------------------------------------------------------
# Current-user resolution
# ---------------------------------------------------------------------------
def get_current_user(session: SessionDep, token: TokenDep) -> User:
    """Decode the JWT, look up the user in the database, and return the User.

    This is the core authentication dependency.  It is NOT called directly
    by route handlers; instead they depend on `CurrentUser` (below), which
    wraps this function via Depends().

    Raises
    ------
    HTTPException 403 -- Token is expired, tampered with, or structurally
                         invalid (caught as InvalidTokenError), OR the
                         payload doesn't match the TokenPayload schema
                         (caught as ValidationError).
    HTTPException 401 -- Token decoded successfully but the `sub` UUID
                         doesn't correspond to any row in the users table
                         (e.g. the user was deleted after the token was issued).
    HTTPException 400 -- User exists but has been deactivated by an admin.
    """
    try:
        # Decode and verify the JWT signature using the app's secret key.
        # `security.ALGORITHM` is "HS256" -- a symmetric HMAC algorithm,
        # meaning the same SECRET_KEY is used for both signing and verifying.
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[security.ALGORITHM]
        )
        # Validate the decoded dict against the TokenPayload Pydantic model.
        # TokenPayload expects at least a `sub` field (the user's UUID).
        # If extra/missing fields violate the schema, ValidationError is raised.
        token_data = TokenPayload(**payload)
    except (InvalidTokenError, ValidationError):
        # Catch both JWT-level errors (bad signature, expired, malformed)
        # and schema-level errors (missing `sub`, wrong types) uniformly.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Could not validate credentials",
        )

    # Look up the user by primary key (UUID stored in the token's `sub` claim).
    # session.get() issues a SELECT by PK and returns None if not found.
    user = session.get(User, token_data.sub)
    if not user:
        # The token was valid but the user no longer exists in the database.
        # Return 401 (Unauthorized) rather than 403 because the identity
        # itself is unrecognisable, not merely lacking permissions.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )
    if not user.is_active:
        # The user exists but has been soft-deactivated (e.g. by an admin).
        # 400 (Bad Request) signals that the request is syntactically fine
        # but semantically invalid given the user's current state.
        raise HTTPException(status_code=400, detail="Inactive user")
    return user  # Fully authenticated and active user object


# CurrentUser -- the dependency that most protected route handlers use.
# Declaring a parameter as `current_user: CurrentUser` triggers the full
# authentication chain (extract token -> decode JWT -> fetch user from DB).
CurrentUser = Annotated[User, Depends(get_current_user)]


# ---------------------------------------------------------------------------
# Superuser guard
# ---------------------------------------------------------------------------
def get_current_active_superuser(current_user: CurrentUser) -> User:
    """Ensure the authenticated user also has superuser (admin) privileges.

    This is used as a dependency on admin-only endpoints (e.g. user
    management).  Because it depends on `CurrentUser`, the full
    authentication pipeline runs first -- so by the time we reach this
    function the user is already known to be valid and active.

    Raises
    ------
    HTTPException 403 -- The user is authenticated but is not a superuser.
    """
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403, detail="The user doesn't have enough privileges"
        )
    return current_user  # Same User object, now confirmed to be a superuser
