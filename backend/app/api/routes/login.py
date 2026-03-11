# ==============================================================================
# BIG PICTURE
# ==============================================================================
# This module defines the authentication and password-management HTTP endpoints
# for the Digital Surveyor application. It is mounted on the FastAPI router and
# provides four main capabilities:
#
#   1. Token Login (POST /login/access-token)
#      - Implements the OAuth2 "Resource Owner Password Credentials" grant.
#      - Accepts a username (email) + password form submission and, if valid,
#        returns a short-lived JWT access token the client stores and sends
#        as a Bearer header on subsequent API requests.
#
#   2. Token Verification (POST /login/test-token)
#      - A lightweight "whoami" endpoint that simply returns the currently
#        authenticated user's public profile. Used by the frontend to confirm
#        a stored token is still valid (e.g. on app startup / page refresh).
#
#   3. Password Recovery (POST /password-recovery/{email})
#      - Kicks off the "forgot password" flow. Generates a time-limited JWT
#        reset token, renders an HTML email template, and sends it.
#      - SECURITY: always returns the same success message regardless of
#        whether the email exists, to prevent email-enumeration attacks.
#
#   4. Password Reset (POST /reset-password/)
#      - Completes the recovery flow. The client submits the reset token
#        (received via email) together with a new password. The token is
#        verified, the user looked up, and their password hash is updated.
#      - SECURITY: if the user is not found the error says "Invalid token"
#        (not "User not found") to avoid leaking account existence.
#
#   5. Password Recovery HTML Preview (POST /password-recovery-html-content/{email})
#      - A superuser-only diagnostic endpoint that returns the raw HTML of the
#        password-recovery email without actually sending it. Useful for
#        template debugging and QA.
#
# Authentication flow summary:
#   Client  --[email + password]--> /login/access-token --[JWT]--> Client
#   Client  --[Bearer JWT]-------> any protected route ----------> response
#   Client  --[Bearer JWT]-------> /login/test-token ---[user]---> Client
#
# Key dependencies:
#   - `crud.authenticate` performs constant-time password verification
#     (hashes against a DUMMY_HASH even when the user doesn't exist to
#     prevent timing-based user-enumeration attacks).
#   - `security.create_access_token` signs a JWT containing the user ID
#     and an expiry timestamp derived from settings.ACCESS_TOKEN_EXPIRE_MINUTES.
#   - `SessionDep` and `CurrentUser` are FastAPI dependency-injection aliases
#     defined in app.api.deps that provide a SQLModel database session and
#     the currently authenticated User object, respectively.
# ==============================================================================

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
# OAuth2PasswordRequestForm is a built-in FastAPI form schema that parses
# the standard OAuth2 fields: username, password, scope, grant_type, etc.
from fastapi.security import OAuth2PasswordRequestForm

from app import crud
# SessionDep: Annotated type alias that injects a SQLModel Session via Depends.
# CurrentUser: Annotated type alias that extracts + validates the Bearer JWT
#   from the Authorization header, decodes it, fetches the User row from the
#   database, and confirms the user is active — all automatically.
# get_current_active_superuser: dependency guard that raises 403 unless the
#   authenticated user has the is_superuser flag set.
from app.api.deps import CurrentUser, SessionDep, get_current_active_superuser
from app.core import security
from app.core.config import settings
# Model imports:
#   Message          – generic {"message": str} response schema
#   NewPassword      – request body for password reset (token + new_password)
#   Token            – response schema wrapping the JWT string
#   UserPublic       – user profile with sensitive fields (hashed_password) stripped
#   UserUpdate       – partial-update schema used by crud.update_user
from app.models import Message, NewPassword, Token, UserPublic, UserUpdate
from app.utils import (
    generate_password_reset_token,    # Creates a short-lived JWT encoding the user's email
    generate_reset_password_email,    # Renders the Jinja2 HTML email template with the reset link
    send_email,                       # Sends an email via the configured SMTP server
    verify_password_reset_token,      # Decodes + validates the reset JWT; returns email or None
)

# Create a sub-router that groups all endpoints under the "login" tag in the
# OpenAPI docs. This router is included in the main API router elsewhere
# (typically in app/api/main.py).
router = APIRouter(tags=["login"])


# ------------------------------------------------------------------------------
# POST /login/access-token — OAuth2 password-grant token endpoint
# ------------------------------------------------------------------------------
@router.post("/login/access-token")
def login_access_token(
    session: SessionDep, form_data: Annotated[OAuth2PasswordRequestForm, Depends()]
) -> Token:
    """
    OAuth2 compatible token login, get an access token for future requests
    """
    # Attempt to authenticate the user by email + password.
    # crud.authenticate performs a constant-time password hash comparison,
    # even if the user doesn't exist (it hashes against a DUMMY_HASH), to
    # prevent timing-based enumeration of valid email addresses.
    # Returns the User object on success, or None on failure.
    user = crud.authenticate(
        session=session, email=form_data.username, password=form_data.password
    )
    # If authentication failed (wrong email or wrong password), return a
    # generic 400 error. We intentionally don't distinguish between
    # "email not found" and "wrong password" to avoid leaking info.
    if not user:
        raise HTTPException(status_code=400, detail="Incorrect email or password")
    # Even if credentials are correct, an admin may have deactivated this
    # account. Block login for inactive users.
    elif not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    # Build a timedelta from the configured expiry (e.g. 60 minutes).
    # This value is baked into the JWT's "exp" claim by create_access_token.
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    # Return the signed JWT wrapped in the Token response model.
    # The JWT payload contains {"sub": <user.id>, "exp": <timestamp>}.
    # The frontend stores this token and includes it as
    #   Authorization: Bearer <token>
    # on every subsequent API call.
    return Token(
        access_token=security.create_access_token(
            user.id, expires_delta=access_token_expires
        )
    )


# ------------------------------------------------------------------------------
# POST /login/test-token — Token validity check / "whoami" endpoint
# ------------------------------------------------------------------------------
@router.post("/login/test-token", response_model=UserPublic)
def test_token(current_user: CurrentUser) -> Any:
    """
    Test access token
    """
    # The CurrentUser dependency does ALL the heavy lifting here:
    #   1. Extracts the Bearer token from the Authorization header.
    #   2. Decodes and validates the JWT signature + expiry.
    #   3. Looks up the User row by the "sub" claim (user ID).
    #   4. Confirms the user is active.
    # If any step fails, a 401/403 is raised before this line runs.
    # All we need to do is return the user object — FastAPI serialises it
    # through the UserPublic response_model, stripping sensitive fields.
    return current_user


# ------------------------------------------------------------------------------
# POST /password-recovery/{email} — Initiate "forgot password" flow
# ------------------------------------------------------------------------------
@router.post("/password-recovery/{email}")
def recover_password(email: str, session: SessionDep) -> Message:
    """
    Password Recovery
    """
    # Look up whether a user with this email actually exists in the database.
    user = crud.get_user_by_email(session=session, email=email)

    # SECURITY (anti-enumeration): we deliberately return the SAME success
    # message whether the email exists or not. An attacker probing for valid
    # email addresses will get an identical response either way.
    # The email is only sent when the user actually exists.
    if user:
        # Generate a short-lived JWT whose payload encodes the user's email.
        # This token will be embedded in the reset link inside the email.
        password_reset_token = generate_password_reset_token(email=email)
        # Render the HTML email body using a Jinja2 template, injecting the
        # reset token into the link URL and the recipient's display info.
        email_data = generate_reset_password_email(
            email_to=user.email, email=email, token=password_reset_token
        )
        # Dispatch the recovery email via the configured SMTP relay.
        send_email(
            email_to=user.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
    # Uniform response regardless of whether we sent an email.
    # This is the key anti-enumeration measure.
    return Message(
        message="If that email is registered, we sent a password recovery link"
    )


# ------------------------------------------------------------------------------
# POST /reset-password/ — Complete the password-reset flow
# ------------------------------------------------------------------------------
@router.post("/reset-password/")
def reset_password(session: SessionDep, body: NewPassword) -> Message:
    """
    Reset password
    """
    # Decode and validate the reset JWT that the user received via email.
    # Returns the email string encoded in the token, or None if the token
    # is expired, malformed, or has an invalid signature.
    email = verify_password_reset_token(token=body.token)
    if not email:
        raise HTTPException(status_code=400, detail="Invalid token")
    # Look up the user by the email embedded in the (now-validated) token.
    user = crud.get_user_by_email(session=session, email=email)
    if not user:
        # SECURITY: say "Invalid token" instead of "User not found" so we
        # don't reveal whether a particular email is registered. This is the
        # same anti-enumeration principle used in the recovery endpoint.
        raise HTTPException(status_code=400, detail="Invalid token")
    # Prevent password resets for accounts that have been deactivated by
    # an admin. Even though they have a valid token, they shouldn't be
    # allowed to regain access if their account was deliberately disabled.
    elif not user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    # Build a partial-update object containing only the new password.
    # crud.update_user will hash the plaintext password and persist the
    # new hashed_password value to the database.
    user_in_update = UserUpdate(password=body.new_password)
    crud.update_user(
        session=session,
        db_user=user,
        user_in=user_in_update,
    )
    return Message(message="Password updated successfully")


# ------------------------------------------------------------------------------
# POST /password-recovery-html-content/{email} — Superuser-only email preview
# ------------------------------------------------------------------------------
@router.post(
    "/password-recovery-html-content/{email}",
    # Require the caller to be an authenticated superuser. The dependency
    # get_current_active_superuser chains through get_current_user (JWT
    # validation) and then checks is_superuser, raising 403 if not.
    dependencies=[Depends(get_current_active_superuser)],
    # Return raw HTML instead of JSON so the browser can render it directly.
    response_class=HTMLResponse,
)
def recover_password_html_content(email: str, session: SessionDep) -> Any:
    """
    HTML Content for Password Recovery
    """
    # Unlike the public /password-recovery endpoint, this diagnostic endpoint
    # DOES reveal whether the user exists — but that's acceptable because
    # only superusers can call it (enforced by the dependency above).
    user = crud.get_user_by_email(session=session, email=email)

    if not user:
        raise HTTPException(
            status_code=404,
            detail="The user with this username does not exist in the system.",
        )
    # Generate the same reset token and email HTML that the real recovery
    # endpoint would produce, but don't actually send the email.
    password_reset_token = generate_password_reset_token(email=email)
    email_data = generate_reset_password_email(
        email_to=user.email, email=email, token=password_reset_token
    )

    # Return the rendered HTML directly so a superuser (or QA tool) can
    # preview the email template in-browser. The subject line is passed
    # as a custom response header for convenience.
    return HTMLResponse(
        content=email_data.html_content, headers={"subject:": email_data.subject}
    )
