# ==============================================================================
# BIG PICTURE
# ==============================================================================
# This module is the database seed / bootstrap entry-point for the Digital
# Surveyor backend.  It is executed as a standalone script by the Docker
# "prestart" container *after* the database is confirmed to be reachable but
# *before* the FastAPI application starts serving requests.
#
# Its single responsibility is to ensure that a superuser (admin) account
# exists in the database so that an operator can log in immediately after a
# fresh deployment.  The superuser's email and password are read from the
# environment variables FIRST_SUPERUSER and FIRST_SUPERUSER_PASSWORD (surfaced
# through `app.core.config.settings`).
#
# Flow:
#   Docker prestart container
#     -> runs `python -m app.initial_data`  (hits the __main__ guard below)
#       -> main()  logs start/end markers
#         -> init()  opens a DB session and delegates to init_db()
#           -> init_db() (in app/core/db.py) checks whether the superuser
#              row already exists; if not, it hashes the password and inserts
#              the row via the CRUD helper.
#
# NOTE: This script must NOT alter table schemas.  Schema changes are managed
# exclusively by Alembic migrations.
# ==============================================================================

import logging

from sqlmodel import Session

# Import the shared SQLAlchemy engine (connection pool to PostgreSQL+PostGIS)
# and the `init_db` helper that creates the first superuser if missing.
from app.core.db import engine, init_db

# Configure the root logger so that INFO-level messages (and above) are
# printed to stdout.  This is important because Docker captures stdout and
# makes it visible via `docker compose logs prestart`, giving operators
# immediate feedback that the seed step ran (or failed).
logging.basicConfig(level=logging.INFO)

# Create a module-level logger whose name matches the fully-qualified module
# path (e.g. "app.initial_data").  Using __name__ rather than a hard-coded
# string means log output will automatically update if the module is ever
# renamed or relocated.
logger = logging.getLogger(__name__)


def init() -> None:
    """Open a short-lived database session and run the seed logic.

    The `with` block ensures the session is properly closed (and any
    uncommitted work is rolled back) even if `init_db` raises an exception.
    We deliberately keep this function separate from `main()` so that the
    session management is isolated from the logging / orchestration concerns.
    """
    # Session(engine) creates a new SQLAlchemy/SQLModel session bound to the
    # shared engine.  The context manager guarantees that `session.close()` is
    # called on exit, releasing the underlying database connection back to the
    # pool.
    with Session(engine) as session:
        # Delegate to the actual seed logic in core/db.py.  This will:
        #   1. Query for a user row matching FIRST_SUPERUSER email.
        #   2. If none is found, create a new superuser with a hashed password.
        init_db(session)


def main() -> None:
    """Top-level orchestrator: log before/after markers and run the seed.

    The log messages serve as bookends so that operators can quickly confirm
    in the Docker logs that the seed step started and finished successfully.
    If `init()` raises, the "Initial data created" line will be absent,
    making failures easy to spot.
    """
    logger.info("Creating initial data")
    init()
    logger.info("Initial data created")


# Standard Python entry-point guard.  This block is only executed when the
# module is invoked directly (e.g. `python -m app.initial_data` from the
# Docker prestart container).  It will NOT run when the module is imported
# by another module, which prevents accidental side-effects during testing
# or when the FastAPI app starts.
if __name__ == "__main__":
    main()
