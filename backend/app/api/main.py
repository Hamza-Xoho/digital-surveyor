# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the top-level API router registry for the FastAPI application.
# It acts as the single "switchboard" that wires every route module (login,
# users, assessments, vehicles, etc.) into one parent APIRouter.  The
# application's main FastAPI instance (created elsewhere) mounts this router,
# which in turn fans out to the 12 individual route modules.
#
# The application is a UK vehicle access assessment tool -- it helps users
# determine whether a given vehicle can physically navigate a proposed route
# (considering width, height, weight restrictions, bridge clearances, etc.).
#
# SECURITY NOTE:
# The `private` router exposes developer-only endpoints (e.g. creating users
# without authentication).  It is conditionally included ONLY when the
# ENVIRONMENT setting equals "local".  This guard ensures that unauthenticated
# user-creation endpoints can never be reached in staging or production.
# =============================================================================

# --- Standard library / third-party imports -----------------------------------
from fastapi import APIRouter  # FastAPI's composable router; lets us group related endpoints and nest them

# --- Internal route module imports --------------------------------------------
# Each module below defines its own APIRouter with domain-specific endpoints.
# `settings` is imported under the alias `settings_routes` to avoid shadowing
# the `settings` config object imported on the next line.
from app.api.routes import assessments, jobs, locations, login, private, questionnaires, routes, settings as settings_routes, trace_ai, users, utils, vehicles

# --- Application configuration -----------------------------------------------
# `settings` is the Pydantic Settings instance holding all env-driven config
# (database URL, environment name, secrets, etc.).  We only use it here to
# check ENVIRONMENT for the conditional private-router inclusion below.
from app.core.config import settings

# --- Create the top-level API router -----------------------------------------
# This is the single parent router that aggregates every route module.
# The main FastAPI app will mount this router (typically under the "/api/v1"
# prefix), so all child routes inherit that prefix automatically.
api_router = APIRouter()

# --- Register each route module with the parent router -----------------------
# The order here does not affect routing priority; FastAPI matches by path
# and method, not by registration order.  We group them logically:

# Authentication: handles login / token issuance
api_router.include_router(login.router)

# User management: CRUD for user accounts (requires auth)
api_router.include_router(users.router)

# Utility endpoints: health checks, test-email, etc.
api_router.include_router(utils.router)

# Assessments: the core domain -- creating and retrieving vehicle access assessments
api_router.include_router(assessments.router)

# Vehicles: CRUD for vehicle profiles (dimensions, weight, turning circle)
api_router.include_router(vehicles.router)

# Locations: geographic points of interest used in route planning
api_router.include_router(locations.router)

# Routes: the road/path segments a vehicle must traverse
api_router.include_router(routes.router)

# Questionnaires: structured data-collection forms tied to assessments
api_router.include_router(questionnaires.router)

# Jobs: background / long-running tasks (e.g. geospatial analysis pipelines)
api_router.include_router(jobs.router)

# Settings: application-level settings exposed to the frontend
# Note: imported as `settings_routes` to avoid name collision with the
# `settings` config object from app.core.config.
api_router.include_router(settings_routes.router)

# Trace AI: AI-powered route tracing / analysis endpoints
api_router.include_router(trace_ai.router)


# --- Conditional: development-only routes ------------------------------------
# SECURITY GUARD: The `private` router contains endpoints that bypass normal
# authentication (e.g. creating seed users for local development).  Including
# it in staging or production would be a serious security hole, so we gate it
# behind an explicit environment check.  Only when ENVIRONMENT is set to
# "local" (typically via the .env file or docker-compose override) will these
# endpoints be reachable.
if settings.ENVIRONMENT == "local":
    api_router.include_router(private.router)  # dev-only: unauthenticated user creation, test helpers, etc.
