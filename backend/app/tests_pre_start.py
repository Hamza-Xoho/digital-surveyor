# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is a database-readiness gate for the test suite.
#
# In a Docker Compose environment the PostgreSQL container and the test-runner
# container start concurrently.  PostgreSQL can take several seconds (or more)
# to finish its initialisation — accepting connections, running init scripts,
# creating extensions like PostGIS, etc.  If pytest launches before the
# database is ready, every test that touches the DB will fail immediately
# with a connection error.
#
# To prevent that race condition, the Docker Compose test service runs THIS
# script *before* invoking pytest.  The script repeatedly tries to open a
# database session and execute a trivial `SELECT 1` query.  It will keep
# retrying for up to 5 minutes (300 attempts, 1 second apart).  Once the
# query succeeds, the script exits and Docker Compose proceeds to run the
# tests — guaranteed that PostgreSQL is accepting connections.
#
# This is the test-suite counterpart of `backend_pre_start.py`, which does
# the same thing for the main application server.
# =============================================================================

import logging

# Engine is the SQLAlchemy low-level connection-pool / dialect object.
# Session and select come from SQLModel (a thin wrapper around SQLAlchemy)
# and give us an ORM-style way to run queries.
from sqlalchemy import Engine
from sqlmodel import Session, select

# tenacity is a general-purpose retry library.  We import individual helpers
# so we can configure exactly how retries behave (when to stop, how long to
# wait between attempts, and what to log before/after each attempt).
from tenacity import after_log, before_log, retry, stop_after_attempt, wait_fixed

# Import the pre-configured SQLAlchemy Engine instance that is shared across
# the application.  It reads the database URL from app settings (which in
# turn come from environment variables set by Docker Compose).
from app.core.db import engine

# Configure the root logger so that every INFO-and-above message is printed
# to stdout.  This is important in a Docker environment because container
# logs are the primary debugging tool.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Retry budget: 60 seconds/minute * 5 minutes = 300 attempts.
# Combined with a 1-second wait between attempts this gives PostgreSQL
# up to 5 minutes to become available — generous enough for slow CI
# runners or first-time image builds that need to run initdb.
max_tries = 60 * 5  # 5 minutes
wait_seconds = 1


# The @retry decorator from tenacity wraps `init()` so that if it raises
# ANY exception the call is automatically retried, subject to the policy
# defined by the keyword arguments:
#   stop  — give up after `max_tries` consecutive failures
#   wait  — pause `wait_seconds` between each attempt
#   before — log an INFO message *before* each attempt (useful for showing
#            that the script is still alive and retrying)
#   after  — log a WARN message *after* each failed attempt (so the
#            operator can see what went wrong on each try)
@retry(
    stop=stop_after_attempt(max_tries),
    wait=wait_fixed(wait_seconds),
    before=before_log(logger, logging.INFO),
    after=after_log(logger, logging.WARN),
)
def init(db_engine: Engine) -> None:
    """Attempt a single lightweight database probe.

    Opens a session, runs ``SELECT 1``, and closes the session.
    If the database is not yet accepting connections (or the query fails
    for any other reason), the exception propagates up to the @retry
    decorator, which will schedule the next attempt.
    """
    try:
        # Try to create session to check if DB is awake
        # Open a short-lived database session using the provided engine.
        # The `with` block ensures the session is properly closed even if
        # the query fails — preventing connection leaks during retries.
        with Session(db_engine) as session:
            # `SELECT 1` is the cheapest possible query: it requires no
            # tables, no permissions beyond connecting, and returns
            # immediately.  A successful result proves that:
            #   1. The TCP connection to PostgreSQL succeeded.
            #   2. The server has finished its startup sequence.
            #   3. The database specified in the connection URL exists.
            session.exec(select(1))
    except Exception as e:
        # Log the actual error (e.g. "connection refused", "database does
        # not exist") at ERROR level so it shows up prominently in the
        # container logs, then re-raise so tenacity knows this attempt
        # failed and should be retried.
        logger.error(e)
        raise e


def main() -> None:
    """Entry point: log start/finish banners and run the readiness probe."""
    # The "Initializing service" / "Service finished initializing" messages
    # bracket the retry loop in the container logs, making it easy to see
    # at a glance how long the database took to become ready.
    logger.info("Initializing service")
    # Pass the application-wide engine to init().  Accepting the engine as
    # a parameter (rather than importing it inside init) makes the function
    # easier to test with a mock or alternate database.
    init(engine)
    logger.info("Service finished initializing")


# Standard Python idiom: only execute main() when the file is run directly
# (e.g. `python -m app.tests_pre_start`), not when it is imported as a
# module by something else.
if __name__ == "__main__":
    main()
