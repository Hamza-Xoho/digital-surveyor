# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the FastAPI application entry point for Digital Surveyor — a
# geospatial web application that assesses whether large/heavy vehicles can
# physically access a given UK location by road (checking road widths, weight
# limits, height restrictions, turning radii, etc.).
#
# What this file does, in order:
#   1. Imports and module-level setup (logging, config)
#   2. Defines a helper for generating human-readable OpenAPI operation IDs
#   3. Optionally initialises Sentry error tracking (non-local envs only)
#   4. Declares the ASGI lifespan — startup loads persisted API keys and quota
#      counters from the database; shutdown flushes quota state back to the DB
#   5. Creates the FastAPI application instance
#   6. Registers security-headers middleware (OWASP-recommended HTTP headers)
#   7. Registers CORS middleware (allows the React frontend to call the API)
#   8. Mounts the versioned API router at /api/v1
#
# The app relies on several optional third-party API keys (Ordnance Survey,
# HERE, Mapillary). If any are missing the app still starts — it just logs a
# warning and the affected features degrade gracefully.
# =============================================================================

import logging
from contextlib import asynccontextmanager

import sentry_sdk
from fastapi import FastAPI, Request, Response
from fastapi.routing import APIRoute
from starlette.middleware.cors import CORSMiddleware

# api_router is the top-level FastAPI router that aggregates all sub-routers
# (assessments, settings, users, etc.) defined in app/api/routes/.
from app.api.main import api_router

# settings is a Pydantic BaseSettings singleton that loads configuration from
# environment variables (and .env files).  It exposes database URLs, API keys,
# CORS origins, and other deployment-specific values.
from app.core.config import settings

# Module-level logger — all log messages in this file use this logger so they
# can be filtered/formatted uniformly via Python's logging configuration.
logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# OpenAPI operation ID generator
# -----------------------------------------------------------------------------
# By default FastAPI auto-generates operation IDs like "read_item_items__get",
# which are ugly and hard to use in generated client SDKs.  This function
# produces cleaner IDs in the form "<tag>-<function_name>" (e.g.
# "assessments-create_assessment"), which makes auto-generated TypeScript
# clients (via openapi-ts) much more pleasant to work with.
def custom_generate_unique_id(route: APIRoute) -> str:
    # route.tags is a list; we take the first tag as the namespace prefix.
    # route.name is the Python function name registered as the endpoint.
    return f"{route.tags[0]}-{route.name}"


# -----------------------------------------------------------------------------
# Sentry error-tracking integration (optional)
# -----------------------------------------------------------------------------
# Sentry captures unhandled exceptions and performance traces in deployed
# environments.  We skip it in "local" to avoid noisy dev-machine reports.
# SENTRY_DSN is a URL provided by the Sentry project — if it is not set,
# this block is a no-op.
if settings.SENTRY_DSN and settings.ENVIRONMENT != "local":
    sentry_sdk.init(dsn=str(settings.SENTRY_DSN), enable_tracing=True)


# -----------------------------------------------------------------------------
# Application lifespan (startup + shutdown hooks)
# -----------------------------------------------------------------------------
# FastAPI's lifespan context manager replaces the older @app.on_event()
# pattern.  Everything before `yield` runs at startup; everything after runs
# at shutdown.
@asynccontextmanager
async def lifespan(app: FastAPI):
    # ---- Startup ----
    logger.info("Digital Surveyor starting up (env=%s)", settings.ENVIRONMENT)

    # Load persisted settings (API keys) from database BEFORE checking them.
    # Users can store API keys in the DB via the admin UI so they survive
    # container restarts.  We import lazily here to avoid circular imports
    # (the settings route depends on the DB session, which may not be ready
    # at module-import time).
    from app.api.routes.settings import load_persisted_settings

    load_persisted_settings()

    # Restore quota counters from the database and start a background thread
    # that periodically flushes in-memory counters back to the DB.  This
    # ensures that API usage counts survive application restarts and are
    # accurate even under high request volume (in-memory counters are fast;
    # periodic DB writes keep them durable).
    from app.core.api_quotas import init_quota_persistence, quota_manager

    init_quota_persistence()

    # --- Optional API key availability checks ---
    # Each third-party API key is optional.  If missing, the app still works
    # but certain features are unavailable or fall back to lower-quality
    # alternatives.  We log the impact here so operators can see at a glance
    # what is and isn't configured.

    if not settings.OS_API_KEY:
        # OS (Ordnance Survey) provides high-resolution road geometry for the
        # UK.  Without it, we fall back to the free Overpass/OpenStreetMap API
        # which has lower spatial accuracy and can only estimate road widths
        # from the highway classification tag rather than actual measurements.
        logger.warning(
            "OS_API_KEY not configured — road geometry will use free Overpass API "
            "(lower resolution, estimated widths from OSM highway classification)"
        )
    if not settings.HERE_API_KEY:
        # HERE provides truck-specific routing that knows about weight/height
        # restrictions.  Without it, restriction checks are simply skipped.
        logger.info(
            "HERE_API_KEY not configured — route restriction checks will be skipped"
        )
    if not settings.MAPILLARY_TOKEN:
        # Mapillary provides crowd-sourced street-level imagery (similar to
        # Google Street View).  Without a token the imagery panel in the
        # frontend will be empty.
        logger.info(
            "MAPILLARY_TOKEN not configured — street-level imagery will be unavailable"
        )

    # `yield` hands control to the running application.  Everything after
    # this point executes during graceful shutdown.
    yield

    # ---- Shutdown ----
    # Stop the background quota-flush thread.  This triggers one final write
    # of in-memory counters to the database so no usage data is lost.
    quota_manager.stop_flush_thread()


# -----------------------------------------------------------------------------
# FastAPI application instance
# -----------------------------------------------------------------------------
# This is the ASGI application object that Uvicorn (or Gunicorn w/ Uvicorn
# workers) serves.  Key constructor arguments:
#   - title:                     shown in the Swagger/ReDoc documentation UI
#   - openapi_url:               where the OpenAPI JSON schema is served
#   - generate_unique_id_function: our custom operation-ID generator (above)
#   - lifespan:                  the startup/shutdown context manager (above)
app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    generate_unique_id_function=custom_generate_unique_id,
    lifespan=lifespan,
)


# -----------------------------------------------------------------------------
# Security headers middleware
# -----------------------------------------------------------------------------
# This middleware runs on every HTTP response and injects headers recommended
# by OWASP to mitigate common web vulnerabilities.  It is registered as raw
# Starlette middleware (not a FastAPI dependency) so it applies globally to
# all routes, including static files and error responses.
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response: Response = await call_next(request)

    # Prevent browsers from MIME-sniffing the Content-Type, which can lead
    # to XSS if, for example, a JSON response is reinterpreted as HTML.
    response.headers["X-Content-Type-Options"] = "nosniff"

    # Prevent this site from being embedded in <iframe>/<frame>/<object>
    # tags on other sites, mitigating clickjacking attacks.
    response.headers["X-Frame-Options"] = "DENY"

    # Legacy XSS filter — modern browsers have removed this but it does no
    # harm and older browsers may still benefit from it.
    response.headers["X-XSS-Protection"] = "1; mode=block"

    # Controls how much referrer information is sent when navigating away.
    # "strict-origin-when-cross-origin" sends the full URL for same-origin
    # requests but only the origin (no path) for cross-origin ones.
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

    # HSTS (HTTP Strict Transport Security) tells browsers to only ever
    # connect over HTTPS.  We only enable this in production because local
    # dev and staging may not have valid TLS certificates.  max-age is one
    # year (31 536 000 seconds).
    if settings.ENVIRONMENT == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    return response


# -----------------------------------------------------------------------------
# CORS (Cross-Origin Resource Sharing) middleware
# -----------------------------------------------------------------------------
# The React frontend is served from a different origin (e.g. localhost:5173 in
# dev, or a different subdomain in production).  Without CORS headers the
# browser would block the frontend's fetch() calls to this API.
#
# settings.all_cors_origins is a computed property that merges origins from
# BACKEND_CORS_ORIGINS and FRONTEND_HOST into a single deduplicated list.
# If the list is empty (unlikely but possible), we skip adding the middleware
# entirely — this means the API will reject all cross-origin requests.
if settings.all_cors_origins:
    app.add_middleware(
        CORSMiddleware,
        # Which origins are allowed to make cross-origin requests.
        allow_origins=settings.all_cors_origins,
        # Allow cookies / Authorization headers to be sent cross-origin.
        allow_credentials=True,
        # Explicitly list the HTTP methods the frontend may use.  OPTIONS is
        # included for preflight requests.
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # Only the headers the frontend actually sends — keeping this list
        # tight is a minor security best practice.
        allow_headers=["Authorization", "Content-Type", "Accept"],
    )

# -----------------------------------------------------------------------------
# Mount the API router
# -----------------------------------------------------------------------------
# All endpoint routes are defined in app/api/main.py (which itself includes
# sub-routers for assessments, settings, users, etc.).  We mount them under
# the versioned prefix (default "/api/v1") so that future breaking API changes
# can coexist at /api/v2 without disrupting existing clients.
app.include_router(api_router, prefix=settings.API_V1_STR)
