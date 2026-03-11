# =============================================================================
# BIG PICTURE
# =============================================================================
# This module is the single source of truth for ALL configuration in the
# Digital Surveyor backend.  Digital Surveyor is a FastAPI application that
# helps removal companies assess whether their large vehicles (e.g. 7.5-tonne
# lorries) can safely reach a UK address.  It pulls together several external
# services -- Ordnance Survey mapping, HERE truck routing, Mapillary street-
# level imagery, LiDAR elevation data, and a local LLM -- to produce an
# automated "vehicle access assessment".
#
# Pydantic Settings (BaseSettings) is used so that every value listed here
# can be overridden by an environment variable or a `.env` file, which keeps
# secrets out of source control and makes Docker Compose configuration easy.
#
# The class is instantiated exactly once at module level (`settings`) and
# imported everywhere else in the backend, guaranteeing a single validated
# configuration object for the lifetime of the process.
# =============================================================================

import secrets
import warnings
from typing import Annotated, Any, Literal

from pydantic import (
    AnyUrl,
    BeforeValidator,
    EmailStr,
    HttpUrl,
    PostgresDsn,
    computed_field,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing_extensions import Self


# ---------------------------------------------------------------------------
# Helper: CORS origin parser
# ---------------------------------------------------------------------------
# The BACKEND_CORS_ORIGINS env var can be supplied in two ways:
#   1. A comma-separated string:   "http://localhost,http://example.com"
#   2. A JSON array:               '["http://localhost","http://example.com"]'
# This function normalises both forms into a Python list so Pydantic can
# validate each entry as an AnyUrl.  It runs *before* Pydantic's own
# validation thanks to the BeforeValidator annotation on the field.
def parse_cors(v: Any) -> list[str] | str:
    # If it's a plain string that does NOT start with "[" (i.e. not JSON),
    # split on commas and strip whitespace from each origin.
    if isinstance(v, str) and not v.startswith("["):
        return [i.strip() for i in v.split(",") if i.strip()]
    # Otherwise it's either already a list or a JSON-encoded string --
    # return as-is and let Pydantic handle the JSON parsing.
    elif isinstance(v, list | str):
        return v
    raise ValueError(v)


class Settings(BaseSettings):
    # ---- Pydantic Settings metadata -----------------------------------------
    # Tells Pydantic where to find the .env file and how to handle it.
    model_config = SettingsConfigDict(
        # Use top level .env file (one level above ./backend/)
        # This matches the Docker Compose project root layout.
        env_file="../.env",
        # Treat empty string env vars as "not set" so defaults kick in.
        env_ignore_empty=True,
        # Silently ignore env vars that don't match any field, rather than
        # raising a validation error.  Useful because the same .env feeds
        # both backend and frontend services.
        extra="ignore",
    )

    # ---- Core API settings --------------------------------------------------
    # URL prefix for all v1 endpoints (e.g. /api/v1/assessments).
    API_V1_STR: str = "/api/v1"

    # Secret used to sign JWT access tokens.  A random key is generated at
    # startup if none is provided, which is fine for local dev but must be
    # overridden in staging/production (see _enforce_non_default_secrets).
    SECRET_KEY: str = secrets.token_urlsafe(32)

    # 60 minutes * 24 hours * 8 days = 8 days
    # Generous expiry so developers aren't constantly re-authenticating
    # during local testing.  Production deployments should shorten this.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 8

    # The URL where the React frontend is served.  Used to build the
    # all_cors_origins list and for links in password-reset emails.
    FRONTEND_HOST: str = "http://localhost:5173"

    # Controls security strictness.  "local" allows placeholder secrets
    # with a warning; any other value raises an error (see validators below).
    ENVIRONMENT: Literal["local", "staging", "production"] = "local"

    # ---- CORS ---------------------------------------------------------------
    # Additional allowed origins beyond FRONTEND_HOST.  Parsed by the
    # parse_cors helper above so the .env value can be a comma-separated
    # string or a JSON array.
    BACKEND_CORS_ORIGINS: Annotated[
        list[AnyUrl] | str, BeforeValidator(parse_cors)
    ] = []

    @computed_field  # type: ignore[prop-decorator]
    @property
    def all_cors_origins(self) -> list[str]:
        """Merge explicit CORS origins with the frontend host.

        Trailing slashes are stripped because browsers send the Origin
        header without one, and a mismatch would cause CORS failures.
        The frontend host is always included so the React dev server can
        talk to the API even if BACKEND_CORS_ORIGINS is empty.
        """
        return [str(origin).rstrip("/") for origin in self.BACKEND_CORS_ORIGINS] + [
            self.FRONTEND_HOST
        ]

    # ---- Project metadata ---------------------------------------------------
    # Human-readable project name; used in email sender names, Sentry, etc.
    PROJECT_NAME: str

    # Optional Sentry DSN for error tracking in staging/production.
    SENTRY_DSN: HttpUrl | None = None

    # ---- Database (PostgreSQL 16 + PostGIS) ---------------------------------
    # Individual connection parts are stored separately so they can be set
    # independently in Docker Compose (POSTGRES_USER, POSTGRES_PASSWORD, etc.)
    # and then assembled into a full DSN by the computed field below.
    POSTGRES_SERVER: str
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str = ""
    POSTGRES_DB: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def SQLALCHEMY_DATABASE_URI(self) -> PostgresDsn:
        """Build a complete PostgreSQL DSN from individual connection parts.

        Uses the 'postgresql+psycopg' scheme so SQLAlchemy uses the modern
        psycopg 3 driver (async-capable), which is required by the PostGIS
        spatial queries that power vehicle-access assessments.
        """
        return PostgresDsn.build(
            scheme="postgresql+psycopg",
            username=self.POSTGRES_USER,
            password=self.POSTGRES_PASSWORD,
            host=self.POSTGRES_SERVER,
            port=self.POSTGRES_PORT,
            path=self.POSTGRES_DB,
        )

    # ---- Valhalla Routing Engine --------------------------------------------
    # Valhalla is an open-source turn-by-turn routing engine.  It runs as a
    # separate Docker container and is used to calculate truck-specific routes
    # (respecting height/weight restrictions, road class, etc.) from the
    # office depot to the assessment address.
    VALHALLA_URL: str = "http://valhalla:8002"

    # ---- Default office / depot location ------------------------------------
    # The company's home depot in Burgess Hill, West Sussex (16 Curf Way).
    # Used as the start point when calculating driving routes to the
    # customer's property.  Lat/lon in WGS84 (EPSG:4326).
    DEFAULT_OFFICE_LAT: float = 50.9581
    DEFAULT_OFFICE_LON: float = -0.1278

    # ---- Geospatial API keys ------------------------------------------------
    # OS_API_KEY: Ordnance Survey Data Hub -- provides OS MasterMap
    #   topographic data (building outlines, road widths, land parcels)
    #   which is the authoritative UK mapping dataset.
    OS_API_KEY: str = ""

    # HERE_API_KEY: HERE Maps truck routing API -- provides lorry-specific
    #   route calculations that respect vehicle dimensions, weight limits,
    #   bridge heights, and road restrictions that generic car routing misses.
    HERE_API_KEY: str = ""

    # MAPILLARY_TOKEN: Mapillary street-level imagery API -- used to fetch
    #   crowd-sourced photos near the target address so assessors can visually
    #   verify road width, overhanging trees, bollards, etc.
    MAPILLARY_TOKEN: str = ""

    # LIDAR_TILES_PATH: Filesystem path (inside the Docker container) to
    #   pre-downloaded UK Environment Agency LiDAR elevation tiles.  These
    #   provide sub-metre terrain height data used to detect steep gradients
    #   and low clearances that could block large vehicles.
    LIDAR_TILES_PATH: str = "/app/lidar-data"

    # ---- Ollama (local LLM) -------------------------------------------------
    # Ollama hosts a local large language model used for AI-powered "trace
    # analysis" -- it reads a structured trace of all the data gathered
    # during an assessment and produces a natural-language summary of risks
    # and recommendations.
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    # The default model; llama3.2 provides a good balance of speed and
    # quality for the structured summarisation task.
    OLLAMA_MODEL: str = "llama3.2:latest"
    # Maximum seconds to wait for an Ollama LLM response.  CPU inference
    # can be very slow, so the default is generous (5 minutes).  Override
    # via OLLAMA_TIMEOUT_S in .env for faster GPUs or CI.
    OLLAMA_TIMEOUT_S: float = 300.0

    # ---- Email / SMTP -------------------------------------------------------
    # Used to send password-reset emails.  In local dev the app typically
    # points at MailCatcher (a fake SMTP server) via Docker Compose.
    SMTP_TLS: bool = True       # Use STARTTLS upgrade on the connection
    SMTP_SSL: bool = False      # Use implicit SSL (mutually exclusive with TLS)
    SMTP_PORT: int = 587        # Standard STARTTLS submission port
    SMTP_HOST: str | None = None
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None

    # The "From" address shown in outgoing emails.
    EMAILS_FROM_EMAIL: EmailStr | None = None
    # The display name next to the "From" address; defaults to PROJECT_NAME
    # if not explicitly set (see _set_default_emails_from validator).
    EMAILS_FROM_NAME: str | None = None

    @model_validator(mode="after")
    def _set_default_emails_from(self) -> Self:
        """Fall back to the project name for the email sender display name.

        This runs after all fields are populated so PROJECT_NAME is
        guaranteed to be available.  It means operators only need to
        configure EMAILS_FROM_EMAIL in .env; the display name is
        automatic unless they want something different.
        """
        if not self.EMAILS_FROM_NAME:
            self.EMAILS_FROM_NAME = self.PROJECT_NAME
        return self

    # How long a password-reset link stays valid (48 hours by default).
    EMAIL_RESET_TOKEN_EXPIRE_HOURS: int = 48

    @computed_field  # type: ignore[prop-decorator]
    @property
    def emails_enabled(self) -> bool:
        """Quick check used by the email-sending service to decide whether
        to attempt delivery.  Both an SMTP host and a sender address must
        be configured; otherwise the app silently skips email sending
        (useful for local development without MailCatcher).
        """
        return bool(self.SMTP_HOST and self.EMAILS_FROM_EMAIL)

    # ---- Auth / bootstrap user ----------------------------------------------
    # A dummy address used by automated tests that need a valid email.
    EMAIL_TEST_USER: EmailStr = "test@example.com"

    # The very first admin user, created automatically by the prestart
    # script if it doesn't already exist.  This bootstraps the system so
    # there is always at least one account that can log in and manage others.
    FIRST_SUPERUSER: EmailStr
    FIRST_SUPERUSER_PASSWORD: str

    # ---- Security validators ------------------------------------------------
    def _check_default_secret(self, var_name: str, value: str | None) -> None:
        """Guard against deploying with the placeholder value "changethis".

        In "local" mode this only emits a warning (so developers can get
        started quickly), but in staging/production it raises a hard error
        to prevent insecure deployments.
        """
        if value == "changethis":
            message = (
                f'The value of {var_name} is "changethis", '
                "for security, please change it, at least for deployments."
            )
            if self.ENVIRONMENT == "local":
                warnings.warn(message, stacklevel=1)
            else:
                raise ValueError(message)

    @model_validator(mode="after")
    def _enforce_non_default_secrets(self) -> Self:
        """Run the placeholder check against every secret that absolutely
        must be changed before a non-local deployment.

        Checked secrets:
          - SECRET_KEY:               protects JWT token integrity
          - POSTGRES_PASSWORD:        database access
          - FIRST_SUPERUSER_PASSWORD: initial admin account
        """
        self._check_default_secret("SECRET_KEY", self.SECRET_KEY)
        self._check_default_secret("POSTGRES_PASSWORD", self.POSTGRES_PASSWORD)
        self._check_default_secret(
            "FIRST_SUPERUSER_PASSWORD", self.FIRST_SUPERUSER_PASSWORD
        )

        return self


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------
# Instantiated once when any module first imports `settings`.  Pydantic
# validates every field, reads the .env file, runs the model validators,
# and raises immediately if anything is misconfigured -- so the app fails
# fast at startup rather than at request time.
settings = Settings()  # type: ignore
