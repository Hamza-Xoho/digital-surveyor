# ---------------------------------------------------------------------------
# BIG PICTURE
# ---------------------------------------------------------------------------
# This module defines every HTTP endpoint for **user management** in the
# Digital Surveyor API.  It is mounted under the `/users` prefix by the
# top-level router and exposes three logical groups of operations:
#
#   1. **Admin-only CRUD** (GET /, POST /, PATCH /{id}, DELETE /{id})
#      Restricted to superusers via the ``get_current_active_superuser``
#      dependency.  Allows an administrator to list, create, modify, and
#      remove any user account in the system.
#
#   2. **Self-service /me endpoints** (GET /me, PATCH /me, PATCH /me/password,
#      DELETE /me)
#      Available to any authenticated user so they can inspect, update, or
#      delete *their own* account without needing superuser privileges.
#
#   3. **Open registration** (POST /signup)
#      A public endpoint (no auth required) that lets a new visitor create
#      their own account.  Whether this endpoint is reachable depends on
#      deploy-time configuration, but the route itself has no auth guard.
#
# IMPORTANT domain notes
# ----------------------
# - All primary keys are UUIDs (``uuid.uuid4``), not auto-incrementing ints.
# - Email addresses are unique at the DB level; the code also performs an
#   application-level check before INSERT to provide a friendly 400/409.
# - Passwords are never stored in plaintext.  They go through
#   ``get_password_hash`` (Argon2 via *pwdlib*) before persistence.
# - When a user is deleted, related domain objects (assessments, routes,
#   vehicles, jobs, saved locations, questionnaires) are cleaned up via
#   ``ON DELETE CASCADE`` foreign-key constraints defined in the SQLModel
#   models.  The ``delete_user`` admin endpoint additionally performs an
#   explicit Assessment delete as a safety net.
# ---------------------------------------------------------------------------

import uuid
from typing import Any

# FastAPI building blocks: router factory, dependency injection helper, and
# the standard exception class used to return 4xx / 5xx errors as JSON.
from fastapi import APIRouter, Depends, HTTPException

# SQLModel query helpers:
#   col()    – wraps a column for type-safe expressions (e.g. ORDER BY)
#   delete() – builds a DELETE statement (used for cascade cleanup)
#   func     – access to SQL functions like COUNT(*)
#   select() – builds a SELECT statement
from sqlmodel import col, delete, func, select

# Application-level CRUD helpers that encapsulate common DB patterns such as
# "look up a user by email" or "create a user with a hashed password".
from app import crud

# Dependency-injection utilities resolved by FastAPI at request time:
#   CurrentUser                  – the authenticated User ORM instance
#   SessionDep                   – an open SQLModel Session (auto-committed)
#   get_current_active_superuser – guard that raises 403 if the caller is not
#                                  a superuser
from app.api.deps import (
    CurrentUser,
    SessionDep,
    get_current_active_superuser,
)

# Runtime settings (loaded once from env / .env file).  Used here to decide
# whether the email subsystem is active (SMTP host + sender configured).
from app.core.config import settings

# Cryptographic helpers:
#   get_password_hash  – hash a plaintext password (Argon2/bcrypt)
#   verify_password    – compare a plaintext password against a stored hash;
#                        returns (bool, updated_hash_or_None) – the second
#                        element is non-None when the hash algorithm was
#                        upgraded (rehash on verify).
from app.core.security import get_password_hash, verify_password

# Pydantic / SQLModel schemas exchanged with clients:
#   Assessment   – ORM model for survey assessments (used in cascade delete)
#   Message      – generic {"message": "..."} response envelope
#   UpdatePassword – request body for password-change endpoint
#   User / UserCreate / UserPublic / UserRegister / UsersPublic /
#   UserUpdate / UserUpdateMe – the full family of input/output schemas
#   that control what fields are accepted and what fields are exposed.
from app.models import (
    Assessment,
    Message,
    UpdatePassword,
    User,
    UserCreate,
    UserPublic,
    UserRegister,
    UsersPublic,
    UserUpdate,
    UserUpdateMe,
)

# Email utilities – only called when ``settings.emails_enabled`` is True.
#   generate_new_account_email – builds the HTML welcome email body
#   send_email                 – delivers an email via the configured SMTP relay
from app.utils import generate_new_account_email, send_email

# ---------------------------------------------------------------------------
# Router setup
# ---------------------------------------------------------------------------
# All routes defined in this module share the "/users" URL prefix and the
# "users" OpenAPI tag so they are grouped together in the Swagger/ReDoc docs.
router = APIRouter(prefix="/users", tags=["users"])


# ---------------------------------------------------------------------------
# GET /users/  –  List all users  (superuser only)
# ---------------------------------------------------------------------------
# The ``dependencies`` list runs ``get_current_active_superuser`` as a
# request-scoped guard *before* the handler executes.  If the caller is
# not a superuser the dependency raises HTTP 403 and this function is
# never reached.
@router.get(
    "/",
    dependencies=[Depends(get_current_active_superuser)],
    response_model=UsersPublic,
)
def read_users(session: SessionDep, skip: int = 0, limit: int = 100) -> Any:
    """
    Retrieve users.
    """

    # Step 1: Get the total count of users.  This is returned alongside the
    # page of results so the frontend can render pagination controls without
    # needing a separate request.
    count_statement = select(func.count()).select_from(User)
    count = session.exec(count_statement).one()

    # Step 2: Fetch the requested page of users, ordered newest-first by
    # their creation timestamp.  ``skip`` and ``limit`` implement cursor-free
    # offset pagination (acceptable for admin dashboards with moderate user
    # counts).
    statement = (
        select(User).order_by(col(User.created_at).desc()).offset(skip).limit(limit)
    )
    users = session.exec(statement).all()

    # Wrap the list and total count in the UsersPublic response schema so
    # the JSON response has a consistent ``{ data: [...], count: N }`` shape.
    return UsersPublic(data=users, count=count)


# ---------------------------------------------------------------------------
# POST /users/  –  Create a new user  (superuser only)
# ---------------------------------------------------------------------------
# This is the *admin* user-creation path.  For self-service signup by
# unauthenticated visitors, see POST /users/signup below.
@router.post(
    "/", dependencies=[Depends(get_current_active_superuser)], response_model=UserPublic
)
def create_user(*, session: SessionDep, user_in: UserCreate) -> Any:
    """
    Create new user.
    """
    # Guard: email addresses must be unique across the platform.  We check at
    # the application layer first so we can return a clear 400 instead of
    # letting the database UNIQUE constraint produce a cryptic 500.
    user = crud.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system.",
        )

    # Delegate to the CRUD helper which hashes the password and persists the
    # new User row.  The plaintext password never touches the database.
    user = crud.create_user(session=session, user_create=user_in)

    # If the email subsystem is configured (SMTP host + sender address), send
    # the new user a welcome email containing their login credentials.
    # In development this typically goes to a local Mailcatcher instance.
    if settings.emails_enabled and user_in.email:
        email_data = generate_new_account_email(
            email_to=user_in.email, username=user_in.email, password=user_in.password
        )
        send_email(
            email_to=user_in.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
    return user


# ---------------------------------------------------------------------------
# PATCH /users/me  –  Update own profile  (any authenticated user)
# ---------------------------------------------------------------------------
# Unlike PATCH /{user_id} (superuser only), this lets a regular user change
# *their own* mutable fields (currently full_name and email, as defined by
# the UserUpdateMe schema).  Password changes have a separate endpoint.
@router.patch("/me", response_model=UserPublic)
def update_user_me(
    *, session: SessionDep, user_in: UserUpdateMe, current_user: CurrentUser
) -> Any:
    """
    Update own user.
    """

    # If the user wants to change their email, verify the new address is not
    # already taken by a *different* user.  HTTP 409 Conflict is returned if
    # so, which the frontend can display as a form-level validation error.
    if user_in.email:
        existing_user = crud.get_user_by_email(session=session, email=user_in.email)
        if existing_user and existing_user.id != current_user.id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )

    # ``exclude_unset=True`` ensures that only fields explicitly sent by the
    # client are included in the dict.  This means omitting a field in the
    # JSON body is *not* the same as setting it to null – it simply leaves
    # the existing value untouched (true PATCH semantics).
    user_data = user_in.model_dump(exclude_unset=True)

    # Apply the partial update to the ORM instance in-place.  SQLModel's
    # ``sqlmodel_update`` sets each key-value pair as an attribute.
    current_user.sqlmodel_update(user_data)

    # Persist the changes and refresh the instance so any DB-level defaults
    # or triggers are reflected in the returned object.
    session.add(current_user)
    session.commit()
    session.refresh(current_user)
    return current_user


# ---------------------------------------------------------------------------
# PATCH /users/me/password  –  Change own password  (any authenticated user)
# ---------------------------------------------------------------------------
# Separated from the profile-update endpoint because password changes
# require the caller to prove they know the *current* password first
# (re-authentication step), and because the password field is not part of
# the UserUpdateMe schema.
@router.patch("/me/password", response_model=Message)
def update_password_me(
    *, session: SessionDep, body: UpdatePassword, current_user: CurrentUser
) -> Any:
    """
    Update own password.
    """
    # Re-authenticate: verify that the supplied current password matches the
    # stored hash.  ``verify_password`` returns a tuple of
    # (matched: bool, updated_hash: str | None).  The second element is
    # non-None when the hashing algorithm was upgraded (rehash-on-verify),
    # but we discard it here because we are about to overwrite the hash
    # anyway with the new password.
    verified, _ = verify_password(body.current_password, current_user.hashed_password)
    if not verified:
        raise HTTPException(status_code=400, detail="Incorrect password")

    # Prevent no-op password "changes" which would be confusing and could
    # mask a UI bug where the same value lands in both form fields.
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=400, detail="New password cannot be the same as the current one"
        )

    # Hash the new password (Argon2 by default) and persist it.
    hashed_password = get_password_hash(body.new_password)
    current_user.hashed_password = hashed_password
    session.add(current_user)
    session.commit()
    return Message(message="Password updated successfully")


# ---------------------------------------------------------------------------
# GET /users/me  –  Read own profile  (any authenticated user)
# ---------------------------------------------------------------------------
# The simplest endpoint in this module.  The ``CurrentUser`` dependency
# already resolved the authenticated user from the JWT token, so we just
# return it.  FastAPI serialises it through the ``UserPublic`` response
# model, which strips sensitive fields like ``hashed_password``.
@router.get("/me", response_model=UserPublic)
def read_user_me(current_user: CurrentUser) -> Any:
    """
    Get current user.
    """
    return current_user


# ---------------------------------------------------------------------------
# DELETE /users/me  –  Delete own account  (regular users only)
# ---------------------------------------------------------------------------
# Allows a non-superuser to permanently remove their own account.
# Superusers are blocked from using this endpoint to prevent accidental
# loss of the last admin account, which would lock everyone out of the
# admin panel.
@router.delete("/me", response_model=Message)
def delete_user_me(session: SessionDep, current_user: CurrentUser) -> Any:
    """
    Delete own user.
    """
    # Safety rail: superusers must be deleted through the admin endpoint
    # (DELETE /{user_id}) by a *different* superuser, ensuring at least one
    # admin always remains.
    if current_user.is_superuser:
        raise HTTPException(
            status_code=403, detail="Super users are not allowed to delete themselves"
        )

    # Deleting the User row triggers ON DELETE CASCADE on all related tables
    # (assessments, routes, vehicles, jobs, saved_locations, questionnaires),
    # so no manual cleanup is needed here.
    session.delete(current_user)
    session.commit()
    return Message(message="User deleted successfully")


# ---------------------------------------------------------------------------
# POST /users/signup  –  Public self-registration  (no auth required)
# ---------------------------------------------------------------------------
# This is the open-registration endpoint hit by the sign-up form.  Unlike
# POST /users/ it does NOT require an auth token, so any visitor can create
# an account.  The ``UserRegister`` schema is intentionally narrower than
# ``UserCreate`` (no ``is_superuser`` flag) to prevent privilege escalation.
@router.post("/signup", response_model=UserPublic)
def register_user(session: SessionDep, user_in: UserRegister) -> Any:
    """
    Create new user without the need to be logged in.
    """
    # Uniqueness check – same rationale as in ``create_user`` above.
    user = crud.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system",
        )

    # Promote the narrower UserRegister payload into a full UserCreate
    # instance.  ``model_validate`` copies over the shared fields (email,
    # password, full_name) and fills any extra UserCreate fields with their
    # defaults (e.g. is_superuser=False, is_active=True).
    user_create = UserCreate.model_validate(user_in)

    # Persist the user – password is hashed inside ``crud.create_user``.
    user = crud.create_user(session=session, user_create=user_create)
    return user


# ---------------------------------------------------------------------------
# GET /users/{user_id}  –  Read a specific user by UUID
# ---------------------------------------------------------------------------
# Access rules:
#   - Any authenticated user may fetch *their own* record (user_id == self).
#   - Only superusers may fetch *other* users' records.
# This two-tier check avoids duplicating the GET /me endpoint while still
# allowing admin tools to look up arbitrary users by ID.
@router.get("/{user_id}", response_model=UserPublic)
def read_user_by_id(
    user_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> Any:
    """
    Get a specific user by id.
    """
    # Look up the target user by primary key (UUID).
    user = session.get(User, user_id)

    # Fast path: if the caller is requesting their own profile, return
    # immediately – no privilege check needed.
    if user == current_user:
        return user

    # If the caller is NOT a superuser, they have no right to view other
    # users' profiles.
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="The user doesn't have enough privileges",
        )

    # If the superuser asked for a UUID that does not exist, return 404.
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# ---------------------------------------------------------------------------
# PATCH /users/{user_id}  –  Update any user  (superuser only)
# ---------------------------------------------------------------------------
# The admin counterpart of PATCH /me.  Because the ``UserUpdate`` schema
# includes fields like ``password`` and ``is_superuser``, only admins may
# call this.  The ``get_current_active_superuser`` dependency enforces that.
@router.patch(
    "/{user_id}",
    dependencies=[Depends(get_current_active_superuser)],
    response_model=UserPublic,
)
def update_user(
    *,
    session: SessionDep,
    user_id: uuid.UUID,
    user_in: UserUpdate,
) -> Any:
    """
    Update a user.
    """

    # Fetch the target user; 404 if the UUID does not match any row.
    db_user = session.get(User, user_id)
    if not db_user:
        raise HTTPException(
            status_code=404,
            detail="The user with this id does not exist in the system",
        )

    # If the admin is changing the email, ensure the new address is not
    # already claimed by a different user (same uniqueness guard used
    # throughout this module).
    if user_in.email:
        existing_user = crud.get_user_by_email(session=session, email=user_in.email)
        if existing_user and existing_user.id != user_id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )

    # Delegate the actual field updates (including password re-hashing if a
    # new password was provided) to the CRUD helper.
    db_user = crud.update_user(session=session, db_user=db_user, user_in=user_in)
    return db_user


# ---------------------------------------------------------------------------
# DELETE /users/{user_id}  –  Delete any user  (superuser only)
# ---------------------------------------------------------------------------
# Permanently removes a user and all their associated data.  The calling
# superuser cannot delete *themselves* via this endpoint (same self-delete
# guard as DELETE /me) to prevent accidental admin lockout.
@router.delete("/{user_id}", dependencies=[Depends(get_current_active_superuser)])
def delete_user(
    session: SessionDep, current_user: CurrentUser, user_id: uuid.UUID
) -> Message:
    """
    Delete a user.
    """
    # Look up the target; 404 if the UUID is unknown.
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Prevent a superuser from deleting their own account through the admin
    # endpoint.  They should use DELETE /me if they truly want to leave, and
    # even that blocks superusers – so this is an intentional dead end that
    # keeps at least one admin alive.
    if user == current_user:
        raise HTTPException(
            status_code=403, detail="Super users are not allowed to delete themselves"
        )

    # Explicitly delete all Assessments owned by this user *before* deleting
    # the user row.  Although the Assessment model declares
    # ``ondelete="CASCADE"`` on its ``owner_id`` FK, this explicit DELETE
    # acts as a belt-and-suspenders safety net – it guarantees cleanup even
    # if the DB engine's cascade behaviour is misconfigured or if an ORM
    # session flush order causes an integrity error.
    statement = delete(Assessment).where(col(Assessment.owner_id) == user_id)
    session.exec(statement)

    # Now delete the user itself.  The remaining child tables (routes,
    # vehicles, jobs, saved_locations, questionnaires) are cleaned up by
    # their own ON DELETE CASCADE foreign-key constraints at the DB level.
    session.delete(user)
    session.commit()
    return Message(message="User deleted successfully")
