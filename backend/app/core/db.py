# ==============================================================================
# BIG PICTURE
# ==============================================================================
# This module is the database bootstrap layer for the Digital Surveyor backend.
#
# It does two things:
#   1. Creates the global SQLAlchemy engine that every other module uses to talk
#      to the PostgreSQL 16 + PostGIS database.
#   2. Provides `init_db()`, which is called once during application startup
#      (via `backend_pre_start.py`) to guarantee that a superuser account
#      exists.  This is critical for first-time deployments so an admin can
#      log in immediately without manual SQL.
#
# Schema management (CREATE TABLE, ALTER TABLE, etc.) is handled entirely by
# Alembic migrations -- NOT by SQLModel's `metadata.create_all()`.  The
# commented-out fallback is left here intentionally as a convenience for
# developers who want a quick local setup without running migrations.
# ==============================================================================

from sqlmodel import Session, create_engine, select

from app import crud
from app.core.config import settings

# Import the User model and the Pydantic-compatible creation schema.
# UserCreate carries validation rules (e.g. email format, password strength)
# that are applied before any data hits the database.
from app.models import User, UserCreate

# Build the global SQLAlchemy engine from the database connection string stored
# in `settings.SQLALCHEMY_DATABASE_URI`.  Under the hood this DSN uses the
# psycopg (v3) driver to connect to PostgreSQL 16.
# The engine manages a connection pool and is shared across the entire app;
# individual requests obtain sessions from it via the dependency injection
# system in FastAPI.
engine = create_engine(str(settings.SQLALCHEMY_DATABASE_URI))


# ---- IMPORTANT: SQLModel model registration note ----
# make sure all SQLModel models are imported (app.models) before initializing DB
# otherwise, SQLModel might fail to initialize relationships properly
# for more details: https://github.com/fastapi/full-stack-fastapi-template/issues/28
#
# Why this matters: SQLModel (and SQLAlchemy underneath) build an in-memory
# registry of tables and their foreign-key / relationship links.  If a model
# class hasn't been imported yet when another model that references it is used,
# the relationship descriptor will silently point to nothing.  The import of
# `app.models` above ensures every model file in the package has been executed
# and registered before we do anything with the database.


def init_db(session: Session) -> None:
    """Bootstrap the database with essential seed data.

    Called once at application startup (from backend_pre_start.py).
    Currently its only job is to create the first superuser account if one
    does not already exist.  This guarantees that a fresh deployment always
    has an admin who can log in and configure everything else through the UI.
    """

    # ----- Table creation via Alembic -----
    # Tables should be created with Alembic migrations
    # But if you don't want to use migrations, create
    # the tables un-commenting the next lines
    # from sqlmodel import SQLModel

    # This works because the models are already imported and registered from app.models
    # SQLModel.metadata.create_all(engine)

    # Look up the superuser by the email address configured in settings
    # (typically set via the FIRST_SUPERUSER environment variable).
    # `.first()` returns None if no matching row is found.
    user = session.exec(
        select(User).where(User.email == settings.FIRST_SUPERUSER)
    ).first()

    # If the superuser doesn't exist yet (first deploy, or database was wiped),
    # create it now.  The password comes from the FIRST_SUPERUSER_PASSWORD env
    # var and is hashed inside `crud.create_user` before being persisted.
    if not user:
        # Build a validated creation payload with superuser privileges enabled.
        user_in = UserCreate(
            email=settings.FIRST_SUPERUSER,
            password=settings.FIRST_SUPERUSER_PASSWORD,
            is_superuser=True,
        )
        # Delegate to the CRUD helper which handles password hashing, model
        # instantiation, session.add(), and session.commit() internally.
        user = crud.create_user(session=session, user_create=user_in)
