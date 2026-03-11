# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the authentication and security backbone of the Digital
# Surveyor backend. It provides exactly two capabilities:
#
#   1. JWT (JSON Web Token) access-token creation and signing.
#      - Tokens carry the user's UUID as the "subject" claim so that
#        downstream middleware (deps.py) can identify the current user.
#      - Signed with HS256 (symmetric HMAC-SHA256), meaning the same
#        SECRET_KEY both signs and verifies tokens. Guard that key.
#
#   2. Password hashing and verification.
#      - Uses `pwdlib` with a two-hasher chain: Argon2 (preferred,
#        memory-hard, resistant to GPU brute-force) followed by Bcrypt
#        (kept as a fallback so legacy hashes still verify).
#      - On every login, `verify_and_update` checks the password AND
#        returns a new Argon2 hash if the stored hash was Bcrypt.
#        This lets us transparently migrate users to the stronger
#        algorithm without forcing password resets.
#
# Nothing in this file touches the database directly — it is a pure
# utility layer consumed by the auth routes and dependency-injection
# helpers elsewhere in the app.
# =============================================================================

from datetime import datetime, timedelta, timezone
from typing import Any

# PyJWT — lightweight JWT implementation; we only use HS256 here.
import jwt

# pwdlib provides a multi-hasher PasswordHash that can verify a password
# against *any* of its registered hashers, but always hashes new passwords
# with the *first* hasher in the tuple (Argon2 in our case).
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher

# App-wide settings (SECRET_KEY, ACCESS_TOKEN_EXPIRE_MINUTES, etc.)
# loaded from environment / .env via Pydantic BaseSettings.
from app.core.config import settings

# --- Password hashing engine ---
# The order matters: Argon2Hasher is listed first, so *new* hashes will
# always use Argon2. BcryptHasher is second, which means existing Bcrypt
# hashes (e.g. from an earlier version of the app) can still be verified.
# When verify_and_update detects a Bcrypt hash, it returns a fresh Argon2
# hash so the caller can persist the upgrade.
password_hash = PasswordHash(
    (
        Argon2Hasher(),   # preferred — memory-hard, GPU-resistant
        BcryptHasher(),   # fallback — kept for legacy hash compatibility
    )
)


# HS256 = HMAC with SHA-256. Symmetric algorithm: the same SECRET_KEY is
# used to both create and verify tokens. This is simpler than RS256 (asymmetric)
# but requires that SECRET_KEY never leaks.
ALGORITHM = "HS256"


def create_access_token(subject: str | Any, expires_delta: timedelta) -> str:
    """Build a signed JWT access token for the given subject (user UUID).

    The token embeds two standard JWT claims:
      - "exp" — expiration timestamp (UTC), after which the token is rejected.
      - "sub" — subject, the user's UUID as a string. deps.py reads this to
                 load the current User from the database on every request.

    The caller (typically the /login route) passes `expires_delta` which is
    derived from settings.ACCESS_TOKEN_EXPIRE_MINUTES (defaults to 8 days).
    """
    # Compute the absolute expiry time from "now + delta".
    expire = datetime.now(timezone.utc) + expires_delta

    # Build the minimal JWT payload. We deliberately keep it small — no
    # roles or permissions here; those are fetched from the DB per-request
    # to avoid stale claims in long-lived tokens.
    to_encode = {"exp": expire, "sub": str(subject)}

    # Sign the payload with our secret key. jwt.encode returns a compact
    # URL-safe string (header.payload.signature).
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)

    return encoded_jwt


def verify_password(
    plain_password: str, hashed_password: str
) -> tuple[bool, str | None]:
    """Check a plaintext password against a stored hash.

    Returns a tuple of (is_valid, updated_hash):
      - is_valid: True if the password matches the hash.
      - updated_hash: If the existing hash used a *non-preferred* hasher
        (e.g. Bcrypt), this contains a new Argon2 hash that the caller
        should persist to the database. If the hash is already Argon2,
        this is None — no update needed.

    This "verify and upgrade" pattern lets us migrate every user's hash
    to Argon2 organically, one login at a time, with zero downtime.
    """
    return password_hash.verify_and_update(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Hash a new plaintext password using the preferred hasher (Argon2).

    Called during user registration and password-change flows. The result
    is an opaque string (Argon2 PHC format) safe for database storage.
    """
    return password_hash.hash(password)
