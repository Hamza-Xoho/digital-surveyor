# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is a Docker pre-start script that acts as a "gate" between the
# backend container and the PostgreSQL database container.
#
# Problem it solves:
#   Docker Compose starts all containers (backend, database, etc.) at roughly
#   the same time. The backend container often boots faster than PostgreSQL,
#   which needs extra time to initialise its data directory, run recovery, and
#   begin accepting connections. If the FastAPI application tried to connect
#   immediately, it would crash with a connection-refused error.
#
# How it works:
#   Before the FastAPI app starts, Docker runs this script (configured via the
#   "prestart" service in compose.override.yml). The script repeatedly attempts
#   a trivial `SELECT 1` query against PostgreSQL. If the query fails, it waits
#   1 second and retries — up to 300 times (5 minutes total). Once the query
#   succeeds, the script exits successfully, signalling that it is safe to
#   launch the main application.
#
# Companion:
#   A sibling script, tests_pre_start.py, performs the same readiness check
#   before the test runner starts, ensuring the test database is also available.
# =============================================================================

import logging

# sqlalchemy.Engine is the low-level connection-pool wrapper around the DB.
# We accept it as a parameter in init() so the function remains testable with
# a substitute engine if needed.
from sqlalchemy import Engine

# SQLModel's Session wraps SQLAlchemy's Session with Pydantic model support.
# `select` builds a SQL SELECT statement in a type-safe way.
from sqlmodel import Session, select

# tenacity is a retry library. We import specific helpers:
#   - retry:              the decorator that adds retry behaviour to a function
#   - stop_after_attempt: stop retrying after N attempts
#   - wait_fixed:         wait a fixed number of seconds between retries
#   - before_log:         log a message *before* each attempt
#   - after_log:          log a message *after* each failed attempt
from tenacity import after_log, before_log, retry, stop_after_attempt, wait_fixed

# Import the pre-configured SQLAlchemy Engine instance created in app.core.db.
# This engine already contains the database URL, pool settings, etc., derived
# from the application's environment / settings.
from app.core.db import engine

# Set up root-level logging so that retry messages (and our own logs) are
# visible in the Docker container's stdout, which `docker compose logs` can
# then display for debugging startup issues.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Retry budget: 60 seconds/minute * 5 minutes = 300 attempts.
# With a 1-second wait between each attempt, the script will keep trying for
# up to 5 minutes before giving up. This is generous enough to cover slow CI
# runners and large database restores while still failing in a reasonable time
# if PostgreSQL is genuinely misconfigured.
max_tries = 60 * 5  # 5 minutes
wait_seconds = 1


# The @retry decorator from tenacity wraps init() so that any unhandled
# exception triggers an automatic retry, subject to the limits defined above.
#   - stop:   give up after 300 attempts
#   - wait:   pause 1 second between attempts
#   - before: log an INFO message before each attempt (useful for seeing
#             "Attempt 1", "Attempt 2", … in the container logs)
#   - after:  log a WARN message after each *failed* attempt, including how
#             long the function has been retrying in total
@retry(
    stop=stop_after_attempt(max_tries),
    wait=wait_fixed(wait_seconds),
    before=before_log(logger, logging.INFO),
    after=after_log(logger, logging.WARN),
)
def init(db_engine: Engine) -> None:
    """Attempt a single lightweight query to verify the database is accepting
    connections.  If the query fails for any reason (connection refused,
    authentication error, timeout, etc.), the exception propagates up to the
    @retry decorator, which decides whether to retry or abort."""
    try:
        # Open a short-lived database session scoped to this `with` block.
        # The context manager ensures the session (and its underlying
        # connection) is properly closed/returned to the pool afterwards,
        # even if an exception occurs.
        with Session(db_engine) as session:
            # Execute `SELECT 1` — the cheapest possible query. We don't care
            # about the result; we only care that the round-trip to PostgreSQL
            # completes without error, proving the DB is alive and reachable.
            # Try to create session to check if DB is awake
            session.exec(select(1))
    except Exception as e:
        # Log the specific error (e.g. "connection refused", "timeout") at
        # ERROR level so operators can diagnose why the DB isn't ready yet.
        logger.error(e)
        # Re-raise so the @retry decorator sees the failure and schedules the
        # next attempt (or gives up if max_tries has been exhausted).
        raise e


def main() -> None:
    """Entry point when the script is executed directly (e.g. by Docker's
    prestart command).  Logs a start/finish banner around the readiness
    check so that it is easy to spot in `docker compose logs`."""
    logger.info("Initializing service")
    # Pass the application's pre-configured engine into init(). If the DB is
    # not yet ready, this call will block (retrying internally) until it either
    # succeeds or exhausts all 300 attempts — at which point tenacity raises
    # a RetryError and the container exits with a non-zero status, preventing
    # the FastAPI app from starting against an unavailable database.
    init(engine)
    logger.info("Service finished initializing")


# Standard Python idiom: only run main() when the file is executed as a
# script (e.g. `python -m app.backend_pre_start`), not when it is imported
# as a module by tests or other code.
if __name__ == "__main__":
    main()
