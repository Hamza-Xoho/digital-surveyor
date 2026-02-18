# Digital Surveyor

Automated vehicle access assessment for UK removals companies. Enter a UK postcode, get a **Green / Amber / Red** rating for whether each vehicle class can physically reach the property -- computed from real Ordnance Survey geometry, Environment Agency LiDAR elevation, and HERE truck routing data.

**Backend:** Python 3.10+ / FastAPI / PostgreSQL 16 + PostGIS / SQLModel
**Frontend:** React 19 / TypeScript / Vite 7 / TanStack Router + Query / react-leaflet v4 / shadcn/ui
**Infrastructure:** Docker Compose / Traefik

---

## Contents

- [What It Does](#what-it-does)
- [Quick Start](#quick-start)
- [API Keys](#api-keys)
- [Demo Postcodes](#demo-postcodes)
- [Usage](#usage)
  - [Web UI](#web-ui)
  - [REST API](#rest-api)
  - [Endpoints Reference](#endpoints-reference)
  - [Vehicle Profiles](#vehicle-profiles)
- [How It Works](#how-it-works)
  - [Assessment Pipeline](#assessment-pipeline)
  - [Road Width Computation](#road-width-computation)
  - [Gradient Analysis](#gradient-analysis)
  - [Turning Space Assessment](#turning-space-assessment)
  - [Route Restrictions](#route-restrictions)
  - [Scoring](#scoring)
  - [Graceful Degradation](#graceful-degradation)
- [Architecture](#architecture)
  - [Project Structure](#project-structure)
  - [Data Flow](#data-flow)
  - [Backend Services](#backend-services)
  - [Frontend Pages & Components](#frontend-pages--components)
  - [Database Models](#database-models)
  - [Design Patterns](#design-patterns)
- [Configuration](#configuration)
  - [Environment Variables](#environment-variables)
  - [LiDAR Tiles](#lidar-tiles)
- [Development](#development)
  - [Running with Docker (Recommended)](#running-with-docker-recommended)
  - [Running Outside Docker](#running-outside-docker)
  - [Hot Reload](#hot-reload)
  - [Auto-Generated API Client](#auto-generated-api-client)
  - [Database Migrations](#database-migrations)
  - [Pre-commit Hooks](#pre-commit-hooks)
- [Testing](#testing)
  - [Backend Tests (pytest)](#backend-tests-pytest)
  - [Frontend E2E Tests (Playwright)](#frontend-e2e-tests-playwright)
  - [CI/CD Pipelines](#cicd-pipelines)
- [Contributing & Extending](#contributing--extending)
  - [Adding a New Vehicle Class](#adding-a-new-vehicle-class)
  - [Adding a New Assessment Check](#adding-a-new-assessment-check)
  - [Adding a New API Route](#adding-a-new-api-route)
  - [Adding a New Frontend Page](#adding-a-new-frontend-page)
  - [Adding a New External Data Source](#adding-a-new-external-data-source)
  - [Writing Tests for Your Feature](#writing-tests-for-your-feature)
  - [Code Style & Conventions](#code-style--conventions)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## What It Does

Every removals company has sent an 18-tonne truck to a road it can't fit down. The driver arrives, discovers parked cars on both sides of a 3-metre terrace street, and calls the office. The job gets trans-shipped to a smaller van -- three trips instead of one, costing the company hundreds.

Digital Surveyor replaces guesswork with geometry:

1. **Postcode in** -- geocode to exact coordinates via postcodes.io.
2. **OS MasterMap** -- fetch surveyed road-edge geometry within 200m, compute actual road width from opposing kerb lines.
3. **LiDAR elevation** -- read 1m-resolution terrain data, compute approach gradient.
4. **Turning space** -- detect dead-ends, compute available turning radius from road polygon geometry.
5. **Route restrictions** -- query HERE truck routing for low bridges, weight limits, width limits.
6. **Score** -- aggregate all checks into Green/Amber/Red per vehicle class, with a confidence score.

```bash
curl -X POST "http://localhost:8000/api/v1/assessments/quick?postcode=BN2+1TJ"
```

```json
{
  "postcode": "BN2 1TJ",
  "overall_rating": "RED",
  "vehicle_assessments": [
    {
      "vehicle_name": "Luton Van 3.5t",
      "overall_rating": "GREEN",
      "checks": [
        { "name": "Road Width", "rating": "GREEN", "detail": "3.8m available, 2.75m vehicle width, 1.05m clearance" },
        { "name": "Gradient", "rating": "GREEN", "detail": "Max 2.1% gradient, mean 1.4%" },
        { "name": "Turning Space", "rating": "GREEN", "detail": "Not a dead-end" },
        { "name": "Route Restrictions", "rating": "GREEN", "detail": "No restrictions found" }
      ]
    },
    {
      "vehicle_name": "Pantechnicon 18t",
      "overall_rating": "RED",
      "checks": [
        { "name": "Road Width", "rating": "RED", "detail": "3.8m available, 3.05m vehicle width, -0.25m clearance" }
      ]
    }
  ]
}
```

The response includes GeoJSON overlays for roads, buildings, and width measurement lines so the frontend renders everything on an interactive map.

---

## Quick Start

### Prerequisites

| Platform | Install |
|----------|---------|
| **macOS** | [Docker Desktop for Mac](https://www.docker.com/products/docker-desktop/) |
| **Windows** | [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/) (requires WSL 2) |
| **Linux** | `sudo apt install docker.io docker-compose-v2` then `sudo usermod -aG docker $USER` |

Verify:

```bash
docker --version          # Docker 24+ recommended
docker compose version    # Compose v2.20+ recommended
```

### Start the stack

```bash
git clone https://github.com/hamza-xoho/digital-surveyor.git
cd digital-surveyor
cp .env.example .env
docker compose watch
```

> **Important:** Always run `docker compose` from the project root where `.env` exists.

The first build takes 2-5 minutes. Watch for `Uvicorn running on http://0.0.0.0:8000` in the backend logs.

Once running:

| Service | URL | Purpose |
|---------|-----|---------|
| Frontend | http://localhost:5173 | Web UI |
| Backend API | http://localhost:8000 | REST API |
| Swagger Docs | http://localhost:8000/docs | Interactive API explorer |
| Adminer | http://localhost:8080 | Database admin |
| Mailcatcher | http://localhost:1080 | Captured emails (dev only) |

> **Apple Silicon (M1/M2/M3/M4):** Works natively. PostGIS runs under Rosetta 2. In Docker Desktop, enable "Use Rosetta for x86_64/amd64 emulation on Apple Silicon" (Settings > General).

### Default login

```
Email:    admin@digital-surveyor.dev
Password: changethis
```

(Configurable via `FIRST_SUPERUSER` and `FIRST_SUPERUSER_PASSWORD` in `.env`.)

---

## API Keys

The assessment pipeline calls external APIs. Without them the pipeline still runs but returns partial results (see [Graceful Degradation](#graceful-degradation)).

| Key | Required? | Source | Free Tier |
|-----|-----------|--------|-----------|
| `OS_API_KEY` | **Yes** -- without it, no road geometry | [OS Data Hub](https://osdatahub.os.uk/) | 1,000 transactions/month |
| `HERE_API_KEY` | No -- route restriction checks skipped | [HERE Developer](https://developer.here.com/) | 250K transactions/month |
| `MAPILLARY_TOKEN` | No -- reserved for future street-level imagery | [Mapillary](https://www.mapillary.com/developer) | Free |

Add them to `.env`:

```bash
OS_API_KEY=your_os_data_hub_key_here
HERE_API_KEY=your_here_api_key_here
```

Superusers can also configure API keys at runtime via the web UI: **Settings > API Keys**. These persist to the database and survive restarts.

After editing `.env`:

```bash
docker compose down && docker compose watch
```

---

## Demo Postcodes

| Postcode | Scenario | Expected |
|----------|----------|----------|
| `BN3 3EL` | Wide suburban avenue, Hove | All GREEN |
| `BN2 1TJ` | Narrow Brighton terrace | Luton GREEN, 7.5t AMBER, 18t RED |
| `BN1 5FG` | Steep hill approach, Fiveways | Gradient AMBER for trucks |
| `RH16 3AS` | Suburban cul-de-sac, Haywards Heath | 18t AMBER (tight turning) |
| `RH10 1HZ` | Industrial estate, Crawley | All GREEN |
| `BN1 8YJ` | Narrow + steep + dead-end, Hanover | Luton AMBER, 7.5t RED, 18t RED |

---

## Usage

### Web UI

Log in at http://localhost:5173 with the default credentials above.

| Page | What it does |
|------|-------------|
| **Dashboard** | Quick-action cards, API key status (superusers), data source health |
| **Assessments** | 70/30 split: interactive Leaflet map + results panel. Enter a postcode, see overlaid road edges, buildings, width measurements. Toggle between vehicle classes. |
| **Routes** | Multi-waypoint route planner with constraint scanning per leg |
| **Jobs** | Removal job scheduling, crew assignment, departure time optimisation |
| **Vehicles** | Default + custom vehicle profiles with full dimension specs |
| **Settings** | Profile, password, API key wizard (superusers), account deletion |
| **Admin** | User management (superusers only) |

### REST API

```bash
# Quick assessment (no auth required)
curl -X POST "http://localhost:8000/api/v1/assessments/quick?postcode=BN1+5FG"

# Raw OS MasterMap geodata (debugging)
curl "http://localhost:8000/api/v1/assessments/geodata/BN1%205FG"
```

### Endpoints Reference

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/api/v1/assessments/quick?postcode={pc}` | None | Run assessment, return results |
| `POST` | `/api/v1/assessments/?postcode={pc}` | JWT | Run and persist assessment |
| `GET` | `/api/v1/assessments/` | JWT | List saved assessments |
| `GET` | `/api/v1/assessments/{id}` | JWT | Get saved assessment |
| `GET` | `/api/v1/assessments/geodata/{postcode}` | None | Raw OS MasterMap GeoJSON |
| `POST` | `/api/v1/routes/plan` | JWT | Plan a multi-leg route |
| `GET` | `/api/v1/routes/` | JWT | List saved routes |
| `GET` | `/api/v1/routes/{id}` | JWT | Get route with constraints |
| `GET` | `/api/v1/routes/{id}/report.pdf` | JWT | Download route PDF report |
| `POST` | `/api/v1/jobs/` | JWT | Create a removal job |
| `GET` | `/api/v1/jobs/` | JWT | List jobs |
| `POST` | `/api/v1/jobs/optimise` | JWT | Optimise job scheduling |
| `GET` | `/api/v1/jobs/heatmap/*` | JWT | Constraint hotspot data |
| `GET` | `/api/v1/vehicles/` | None | List vehicle profiles |
| `POST` | `/api/v1/vehicles/custom` | JWT | Create custom vehicle |
| `GET` | `/api/v1/settings/api-keys` | Superuser | API key status (masked) |
| `PUT` | `/api/v1/settings/api-keys` | Superuser | Update API keys |
| `POST` | `/api/v1/login/access-token` | None | OAuth2 login |
| `POST` | `/api/v1/users/signup` | None | Register |

Full interactive docs at http://localhost:8000/docs (Swagger UI).

### Vehicle Profiles

Three default vehicles are provided in `backend/app/data/vehicles.json`. Users can also create custom vehicles via the UI or API.

| Vehicle | Width | Height | Weight | Length | Turning Radius | Licence |
|---------|-------|--------|--------|--------|----------------|---------|
| Luton Van 3.5t | 2.25m | 3.2m | 3,500 kg | 6.7m | 6.7m | B |
| Box Truck 7.5t | 2.50m | 3.7m | 7,500 kg | 9.2m | 9.0m | C1 |
| Pantechnicon 18t | 2.55m | 4.0m | 18,000 kg | 10.5m | 12.8m | C |

Each vehicle also defines `mirror_width_m` (0.25m), `gradient_amber_pct`, `gradient_red_pct`, `width_clearance_m` (0.30m), and `height_margin_m` (0.15m). Total vehicle width for fit calculations: `width_m + (2 * mirror_width_m)`.

---

## How It Works

### Assessment Pipeline

```
UK Postcode (e.g. "BN2 1TJ")
  |
  v
1. GEOCODE (geocoding.py)
   postcodes.io -> lat/lon + BNG easting/northing
  |
  v
2. FETCH OS FEATURES (os_features.py) -- parallel
   TopographicArea -> road polygons, building footprints
   TopographicLine -> kerb edges, road edge lines
   Fallback: Overpass API (OpenStreetMap) if OS unavailable
  |
  v
3. LIDAR GRADIENT (lidar.py) -- optional
   Environment Agency 1m DTM GeoTIFF -> elevation profile
   Fallback: Open Elevation API (~30m resolution)
  |
  v
4. ROAD WIDTH (width_analysis.py)
   Opposing kerb-edge pairs -> perpendicular width samples -> min/max/mean
  |
  v
5. TURNING SPACE (turning_analysis.py) -- per vehicle
   Road polygons near junction -> max inscribed circle radius
  |
  v
6. ROUTE RESTRICTIONS (here_routing.py) -- parallel, per vehicle
   HERE Truck Routing API -> low bridges, weight limits, width limits
  |
  v
7. SCORING (scoring.py) -- per vehicle
   Aggregate checks -> Green/Amber/Red + confidence score
```

Steps 2a/2b run in parallel via `asyncio.gather`. Step 6 runs in parallel across all vehicle classes. Pipeline takes 2-5 seconds cached, 5-15 seconds cold.

### Road Width Computation

1. **Find opposing edge pairs** -- Convert OS MasterMap line features to Shapely LineStrings. Match pairs where bearings are within 15 degrees, midpoint separation is 2-15m, and line length exceeds 3m.
2. **Sample perpendicular widths** -- Interpolate 20 points along one edge, find nearest points on the opposite edge, measure distances.
3. **Identify pinch points** -- Flag the narrowest measurements with BNG coordinates for map rendering.

All geometry uses **British National Grid (EPSG:27700)** in metres. WGS84 transform applied only for frontend display. Shared coordinate transformers live in `backend/app/services/geo.py`.

### Gradient Analysis

LiDAR DTM tiles (1m resolution) from the Environment Agency. Elevation sampled along the approach path, gradient computed between consecutive points. Thresholds are **per-vehicle** (defined in `vehicles.json`):

| Vehicle | GREEN | AMBER | RED |
|---------|-------|-------|-----|
| Luton Van 3.5t | 0-12% | 12-18% | >18% |
| Box Truck 7.5t | 0-10% | 10-15% | >15% |
| Pantechnicon 18t | 0-8% | 8-12% | >12% |

### Turning Space Assessment

At dead-ends: select road polygons within 30m of the junction, union them, compute the maximum inscribed circle radius (20x20 grid approximation), compare against the vehicle's turning radius.

### Route Restrictions

HERE Truck Routing API v8. Each vehicle's full dimensions (weight, height, width, length, axle weight) are sent as query parameters. The API returns section-level notices for low bridges, weight restrictions, width restrictions, and other constraints. Notices are classified as warnings with severity indicators.

### Scoring

| Check | GREEN | AMBER | RED |
|-------|-------|-------|-----|
| Road Width | Clearance > 0.5m | 0-0.5m | Vehicle doesn't fit |
| Gradient | Below amber threshold | Between thresholds | Above red threshold |
| Turning | Radius sufficient | -- | Radius insufficient |
| Route Restrictions | None found | -- | Height/weight/width limit |

**Overall rating** = worst individual check. **Confidence** = fraction of checks with real data (0.0-1.0).

### Graceful Degradation

Every external data source is optional. Missing data never crashes the pipeline.

| Missing | Behaviour |
|---------|-----------|
| `OS_API_KEY` not set | Falls back to Overpass API (OpenStreetMap); width defaults to AMBER if neither works |
| No LiDAR tile | Falls back to Open Elevation API; defaults to AMBER if that fails too |
| `HERE_API_KEY` not set | Route restrictions default to AMBER |
| HERE API unreachable | Route restrictions default to AMBER with error detail |
| Not a dead-end | Turning check returns GREEN |
| postcodes.io down | Assessment fails with clear error message |

---

## Architecture

### Project Structure

```
digital-surveyor/
├── compose.yml                    # Docker Compose (production)
├── compose.override.yml           # Dev overrides (ports, hot-reload, Mailcatcher)
├── compose.traefik.yml            # Traefik reverse proxy (production HTTPS)
├── .env.example                   # Configuration template
├── .github/workflows/             # CI/CD (4 pipelines)
│
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml              # Python dependencies (managed with uv)
│   ├── app/
│   │   ├── main.py                 # FastAPI entry point
│   │   ├── models.py               # SQLModel table definitions
│   │   ├── crud.py                 # Database CRUD operations
│   │   ├── errors.py               # Domain exception hierarchy
│   │   │
│   │   ├── core/                   # Config, DB engine, JWT security
│   │   │   ├── config.py           # Pydantic Settings (loads .env)
│   │   │   ├── db.py               # SQLAlchemy engine + session
│   │   │   ├── security.py         # JWT token creation/verification
│   │   │   └── api_quotas.py       # API usage quota tracking
│   │   │
│   │   ├── api/
│   │   │   ├── main.py             # Router aggregator
│   │   │   ├── deps.py             # Dependency injection (get_db, get_current_user)
│   │   │   └── routes/             # REST endpoints (12 modules)
│   │   │       ├── assessments.py  # Assessment CRUD + quick endpoint
│   │   │       ├── routes.py       # Route planning + PDF reports
│   │   │       ├── jobs.py         # Job scheduling + optimisation
│   │   │       ├── vehicles.py     # Vehicle profiles
│   │   │       ├── settings.py     # API key management
│   │   │       ├── login.py        # OAuth2 token flow
│   │   │       ├── users.py        # User CRUD
│   │   │       ├── locations.py    # Saved locations
│   │   │       ├── questionnaires.py # Customer questionnaires
│   │   │       ├── utils.py        # Health check
│   │   │       └── private.py      # Debug endpoints (dev only)
│   │   │
│   │   ├── services/               # Business logic (27 modules)
│   │   │   ├── pipeline.py         # 7-step assessment orchestrator
│   │   │   ├── geocoding.py        # postcodes.io + CRS transforms
│   │   │   ├── os_features.py      # OS Features API WFS client
│   │   │   ├── overpass.py         # OpenStreetMap fallback
│   │   │   ├── width_analysis.py   # Road width from kerb geometry
│   │   │   ├── lidar.py            # LiDAR tile lookup + gradient
│   │   │   ├── open_elevation.py   # Elevation API fallback
│   │   │   ├── turning_analysis.py # Dead-end turning assessment
│   │   │   ├── here_routing.py     # HERE truck routing
│   │   │   ├── scoring.py          # Green/Amber/Red aggregation
│   │   │   ├── geo.py              # Shared BNG <-> WGS84 transformers
│   │   │   ├── results.py          # Shared empty-result builders
│   │   │   ├── cache.py            # GeoCache TTL helpers
│   │   │   ├── vehicles.py         # Vehicle profile loader
│   │   │   ├── route_pipeline.py   # Multi-leg route planning
│   │   │   ├── route_optimisation.py # Job order optimisation
│   │   │   ├── valhalla.py         # Valhalla routing engine
│   │   │   ├── constraint_scanner.py # Route constraint detection
│   │   │   ├── corridor_analysis.py  # Corridor geometry
│   │   │   ├── departure_time.py   # Departure time recommendations
│   │   │   ├── heatmap.py          # Constraint hotspot mapping
│   │   │   ├── parking_suspension.py # Parking restriction detection
│   │   │   ├── property_access.py  # Property access (gates/barriers)
│   │   │   ├── overpass_enrichment.py # OSM data enrichment
│   │   │   ├── mapillary.py        # Street-level imagery
│   │   │   └── pdf_report.py       # WeasyPrint PDF generation
│   │   │
│   │   ├── schemas/                # Pydantic request/response models
│   │   ├── data/vehicles.json      # Default vehicle profiles
│   │   ├── templates/              # Jinja2 (emails, PDF reports)
│   │   ├── alembic/                # Database migration scripts
│   │   │   └── versions/           # 13 sequential migrations
│   │   └── etl/                    # Data ETL pipelines
│   │
│   └── tests/                      # pytest (458 tests)
│       ├── conftest.py             # Fixtures: db, client, auth tokens
│       ├── api/routes/             # Endpoint integration tests
│       ├── services/               # Service unit tests
│       ├── core/                   # Config + security tests
│       ├── crud/                   # Database operation tests
│       └── etl/                    # ETL tests
│
├── frontend/
│   ├── Dockerfile
│   ├── package.json                # React 19, TanStack Router/Query, Leaflet
│   ├── playwright.config.ts        # E2E test configuration
│   ├── src/
│   │   ├── main.tsx                # App entry point
│   │   ├── routeTree.gen.ts        # Auto-generated route tree
│   │   │
│   │   ├── routes/                 # File-based routing (TanStack Router)
│   │   │   ├── __root.tsx          # Root layout
│   │   │   ├── login.tsx           # Login page
│   │   │   ├── signup.tsx          # Registration
│   │   │   ├── recover-password.tsx
│   │   │   ├── reset-password.tsx
│   │   │   ├── _layout.tsx         # Protected layout (auth guard)
│   │   │   └── _layout/
│   │   │       ├── index.tsx       # Dashboard
│   │   │       ├── assessments.tsx # Assessment page
│   │   │       ├── routes.tsx      # Route planning
│   │   │       ├── jobs.tsx        # Job management
│   │   │       ├── vehicles.tsx    # Vehicle profiles
│   │   │       ├── settings.tsx    # User settings
│   │   │       └── admin.tsx       # Admin panel
│   │   │
│   │   ├── components/
│   │   │   ├── Assessment/         # PostcodeSearch, AssessmentPanel, VehicleCard
│   │   │   ├── Map/                # Leaflet + GeoJSON overlays
│   │   │   ├── Route/              # RoutePlanner, RouteSummary
│   │   │   ├── Jobs/               # Job CRUD + optimisation
│   │   │   ├── Vehicles/           # VehicleForm + list
│   │   │   ├── Dashboard/          # QuickAssessment, DataSourceStatus
│   │   │   ├── UserSettings/       # Profile, API key wizard
│   │   │   ├── Admin/              # AddUser, DeleteUser
│   │   │   ├── Sidebar/            # AppSidebar navigation
│   │   │   └── ui/                 # shadcn/ui primitives (Radix + Tailwind)
│   │   │
│   │   ├── hooks/                  # useAssessment, useAuth, useApiKeys, useVehicles, ...
│   │   ├── lib/                    # Shared utilities (validation, leaflet-patch)
│   │   └── client/                 # Auto-generated API client (from OpenAPI spec)
│   │
│   └── tests/                      # Playwright E2E (128 tests)
│       ├── auth.setup.ts           # Auth state setup
│       ├── *.spec.ts               # Test suites (13 files)
│       └── utils/                  # Test helpers
│
├── lidar-data/                     # LiDAR GeoTIFFs (user-downloaded, gitignored)
│   └── download_tiles.py           # Tile download helper
│
├── scripts/                        # Client generation, test runners
│   ├── generate-client.sh
│   └── tests-start.sh
│
└── demo/                           # Demo addresses + pitch materials
```

### Data Flow

```
POST /api/v1/assessments/quick?postcode=BN2+1TJ
 |
 +-- Validate postcode format (UK regex)
 |
 +---> run_full_assessment(postcode)
        |
        +-- 1. Geocode          postcodes.io -> cache (30d TTL)
        +-- 2. OS Features      WFS API -> cache (90d TTL)     [parallel]
        +-- 3. LiDAR            GeoTIFF -> elevation profile    [optional]
        +-- 4. Road Width       Shapely geometry -> min/max/mean
        +-- 5. Turning Space    Road polygons -> inscribed circle
        +-- 6. Route Checks     HERE API -> cache (7d TTL)      [parallel per vehicle]
        +-- 7. Scoring          Aggregate -> rating + confidence
```

### Backend Services

| Module | Purpose | External API |
|--------|---------|-------------|
| `pipeline.py` | Orchestrates the 7-step assessment | -- |
| `geocoding.py` | UK postcode to coordinates | postcodes.io (free) |
| `os_features.py` | Ordnance Survey road/building geometry | OS Data Hub (API key) |
| `overpass.py` | OpenStreetMap fallback for geometry | Overpass API (free) |
| `width_analysis.py` | Road width from kerb-edge pairs | -- (pure geometry) |
| `lidar.py` | Gradient from 1m DTM tiles | -- (local GeoTIFF) |
| `open_elevation.py` | Elevation fallback (~30m resolution) | Open Elevation API (free) |
| `turning_analysis.py` | Dead-end turning radius | -- (pure geometry) |
| `here_routing.py` | Truck route restrictions | HERE (API key) |
| `scoring.py` | Green/Amber/Red per vehicle | -- |
| `geo.py` | Shared BNG/WGS84 coordinate transforms | -- |
| `results.py` | Shared empty-result builders | -- |
| `cache.py` | PostgreSQL-backed TTL cache | -- |
| `route_pipeline.py` | Multi-leg route planning | Valhalla |
| `valhalla.py` | Open-source truck routing engine | Valhalla server |
| `constraint_scanner.py` | Constraint detection along routes | -- |
| `corridor_analysis.py` | Road corridor geometry analysis | -- |
| `heatmap.py` | Constraint hotspot aggregation | -- |
| `pdf_report.py` | Route report PDF generation | -- (WeasyPrint) |

### Frontend Pages & Components

| Page | Route | Key Components |
|------|-------|---------------|
| Dashboard | `/` | `QuickAssessment`, `DataSourceStatus` |
| Assessments | `/assessments` | `PostcodeSearch`, `MapContainer`, `AssessmentPanel`, `VehicleCard` |
| Routes | `/routes` | `RoutePlanner`, `RouteMapContainer`, `RouteSummary` |
| Jobs | `/jobs` | Job CRUD, optimisation, heatmap |
| Vehicles | `/vehicles` | `VehicleForm`, vehicle list |
| Settings | `/settings` | `UserInformation`, API key wizard tabs |
| Admin | `/admin` | `AddUser`, `DeleteUser`, user table |

### Database Models

| Model | Purpose | Key Fields |
|-------|---------|-----------|
| `User` | Authentication + ownership | email, hashed_password, is_superuser |
| `Assessment` | Saved assessment results | postcode, lat/lon, results JSON, overall_rating |
| `SavedLocation` | Bookmarked addresses | label, postcode, owner_id |
| `Route` | Multi-leg route plans | waypoints, geometry WKT, distance, duration |
| `RouteLeg` | Individual route segments | origin/dest coords, constraints |
| `Constraint` | Height/weight/width restrictions | type, value, severity, source |
| `Job` | Removal job scheduling | route_id, customer, date, status, crew |
| `DriverFeedback` | Post-job constraint corrections | constraint_id, actual measurements |
| `Questionnaire` | Customer questionnaires | public token, responses |
| `VehicleProfile` | Custom vehicle specs | dimensions, weight, turning radius |
| `GeoCache` | TTL-based geometry cache | key, data, source, expires_at |
| `ApiQuotaUsage` | Daily/monthly API counters | provider, daily_count, monthly_count |
| `AppSetting` | Key-value config store | key, value (used for persisted API keys) |

### Design Patterns

| Pattern | Where | Purpose |
|---------|-------|---------|
| Pipeline / Orchestrator | `pipeline.py` | Coordinates 7 service calls with parallel execution and graceful fallbacks |
| Graceful Degradation | `scoring.py`, `pipeline.py` | Missing data produces AMBER defaults, never crashes |
| Cache-Aside with TTL | `cache.py` | PostgreSQL-backed cache with per-source TTLs (7/30/90 days) |
| Domain Exceptions | `errors.py` | All domain errors inherit from `DigitalSurveyorError` |
| Adapter | `geocoding.py`, `os_features.py`, `here_routing.py` | Each external API wrapped behind a single async function |
| BNG-native Geometry | `width_analysis.py`, `turning_analysis.py` | All spatial maths in metres (EPSG:27700); WGS84 only for display |
| Shared Utilities | `geo.py`, `results.py` | Common coordinate transforms and empty-result builders to avoid duplication |
| File-based Routing | `frontend/src/routes/` | TanStack Router auto-generates route tree from file structure |
| Auto-generated Client | `frontend/src/client/` | TypeScript API client generated from backend OpenAPI schema |

---

## Configuration

### Environment Variables

All configuration via `.env` in the project root. Copy `.env.example` to get started.

**Core:**

| Variable | Default | Description |
|----------|---------|-------------|
| `ENVIRONMENT` | `local` | `local` / `staging` / `production` |
| `SECRET_KEY` | `changethis` | JWT signing key -- **change in production** |
| `FIRST_SUPERUSER` | `admin@digital-surveyor.dev` | Initial admin email |
| `FIRST_SUPERUSER_PASSWORD` | `changethis` | Initial admin password -- **change in production** |
| `BACKEND_CORS_ORIGINS` | `http://localhost,http://localhost:5173` | Allowed CORS origins (comma-separated) |
| `VITE_API_URL` | `http://localhost:8000` | Frontend API base URL |

**Database:**

| Variable | Default | Description |
|----------|---------|-------------|
| `POSTGRES_SERVER` | `localhost` | Docker overrides to `db` |
| `POSTGRES_PORT` | `5432` | |
| `POSTGRES_DB` | `digital_surveyor` | |
| `POSTGRES_USER` | `digital_surveyor` | |
| `POSTGRES_PASSWORD` | `changethis` | |

**Geospatial APIs:**

| Variable | Description |
|----------|-------------|
| `OS_API_KEY` | Ordnance Survey Data Hub key |
| `HERE_API_KEY` | HERE truck routing key |
| `MAPILLARY_TOKEN` | Reserved for future street-level imagery |
| `LIDAR_TILES_PATH` | Default: `/app/lidar-data` |

**Email (optional, used for password recovery):**

| Variable | Default | Description |
|----------|---------|-------------|
| `SMTP_HOST` | -- | SMTP server |
| `SMTP_PORT` | `587` | |
| `SMTP_USER` | -- | |
| `SMTP_PASSWORD` | -- | |
| `EMAILS_FROM_EMAIL` | `info@example.com` | Sender address |

**Monitoring (optional):**

| Variable | Description |
|----------|-------------|
| `SENTRY_DSN` | Sentry error tracking URL |

### LiDAR Tiles

Gradient analysis requires Environment Agency DTM tiles (free, but large). To find the tile for a postcode's area:

```bash
python lidar-data/download_tiles.py 530739 104456    # BNG easting northing
```

Download tiles from https://environment.data.gov.uk/survey and place `.tif` files in `lidar-data/`. Docker mounts this directory read-only. If no matching tile exists, the pipeline falls back to the Open Elevation API.

---

## Development

### Running with Docker (Recommended)

```bash
cp .env.example .env
docker compose watch     # Starts all services with hot-reload via file sync
```

`docker compose watch` monitors source files and syncs changes into the running containers automatically. This is the recommended development workflow.

Useful commands:

```bash
docker compose logs -f backend          # Follow backend logs
docker compose logs -f frontend         # Follow frontend logs
docker compose exec backend bash        # Shell into backend container
docker compose exec db psql -U digital_surveyor  # PostgreSQL shell
docker compose down                     # Stop all services
docker compose down -v                  # Stop + delete database volume (fresh start)
```

### Running Outside Docker

If you prefer running services directly on your host machine:

```bash
# 1. Keep the database running in Docker
docker compose up db -d

# 2. Backend (separate terminal)
cd backend
pip install uv                          # or: brew install uv
uv sync                                 # Install dependencies
uv run alembic upgrade head             # Run migrations
uv run fastapi dev app/main.py          # Start with hot-reload on :8000

# 3. Frontend (separate terminal)
cd frontend
bun install                             # or: npm install
bun run dev                             # Start Vite dev server on :5173
```

### Hot Reload

- **Backend:** FastAPI auto-reloads on Python file changes (both Docker and local).
- **Frontend:** Vite HMR updates the browser instantly on save.
- **Docker:** `docker compose watch` syncs file changes into containers automatically.

### Auto-Generated API Client

The frontend TypeScript API client is auto-generated from the backend's OpenAPI schema:

```bash
cd frontend
bun run generate-client        # Reads from http://localhost:8000/openapi.json
```

This regenerates `frontend/src/client/`. Run this whenever you change backend API endpoints or response schemas.

### Database Migrations

We use [Alembic](https://alembic.sqlalchemy.org/) for database schema migrations:

```bash
cd backend

# Apply all pending migrations
uv run alembic upgrade head

# Rollback one migration
uv run alembic downgrade -1

# Show current migration state
uv run alembic current

# Auto-generate a new migration after changing models.py
uv run alembic revision --autogenerate -m "description of change"
```

> **Note:** The `prestart` Docker service runs `alembic upgrade head` automatically on every startup, so you don't need to run migrations manually when using Docker.

### Pre-commit Hooks

```bash
cd backend
uv run pre-commit install -f
uv run pre-commit run --all-files
```

Runs `ruff check`, `ruff format`, and `mypy` on every commit.

---

## Testing

All external APIs are mocked in tests -- **no API keys needed** to run the full test suite.

### Backend Tests (pytest)

458 tests covering API routes, services, CRUD operations, and configuration.

```bash
cd backend

# Run all tests
uv run pytest tests/ -v

# Run with coverage report
uv run pytest --cov=app tests/
uv run coverage report --fail-under=90    # Enforces 90% threshold

# Run a specific test file
uv run pytest tests/services/test_width_analysis.py -v

# Run tests matching a name pattern
uv run pytest tests/ -k "test_gradient" -v

# Lint and format
uv run ruff check .
uv run ruff format .

# Type checking
uv run mypy app/
```

**Test fixtures** (in `tests/conftest.py`):
- `db` -- In-memory PostgreSQL session with auto-created tables
- `client` -- FastAPI `TestClient` for endpoint testing
- `superuser_token_headers` -- Pre-authenticated JWT headers for admin tests
- `normal_user_token_headers` -- Pre-authenticated JWT headers for regular user tests

### Frontend E2E Tests (Playwright)

128 Playwright tests covering login, navigation, assessments, routes, jobs, vehicles, settings, and admin workflows.

```bash
# Run inside Docker (recommended -- matches CI environment)
docker compose run --rm playwright npx playwright test

# Run locally (requires the full stack to be running)
cd frontend
bunx playwright test

# Run with UI mode (interactive debugging)
bunx playwright test --ui

# Run a specific test file
bunx playwright test tests/assessment.spec.ts

# Debug a test (step-by-step)
bunx playwright test tests/login.spec.ts --debug

# View the HTML test report
bunx playwright show-report
```

**Auth setup:** Tests use a shared auth state file (`playwright/.auth/user.json`) created by `auth.setup.ts`. All tests run as the superuser by default.

### CI/CD Pipelines

Four GitHub Actions workflows run automatically:

| Workflow | Trigger | What it does |
|----------|---------|-------------|
| `test-backend.yml` | Push/PR to master | pytest with 90% coverage enforcement |
| `playwright.yml` | Push/PR to master | E2E tests across 4 parallel shards, merged HTML report |
| `pre-commit.yml` | Pull requests | Linting + formatting checks |
| `test-docker-compose.yml` | Push/PR to master | Validates Docker build succeeds |

---

## Contributing & Extending

This section is for developers who want to add new features. The codebase is designed to be modular -- most features can be added by creating a new file in the right directory and wiring it into the existing framework.

### Adding a New Vehicle Class

**Difficulty:** Easy | **Files:** 1

Add an entry to `backend/app/data/vehicles.json`:

```json
{
  "name": "Sprinter Van 2.5t",
  "vehicle_class": "sprinter_van",
  "width_m": 2.02,
  "length_m": 5.9,
  "height_m": 2.8,
  "weight_kg": 2500,
  "turning_radius_m": 5.7,
  "mirror_width_m": 0.20,
  "wheelbase_m": 3.4,
  "axle_weight_kg": 1500,
  "height_margin_m": 0.15,
  "gradient_amber_pct": 15,
  "gradient_red_pct": 20,
  "width_clearance_m": 0.30,
  "licence_category": "B"
}
```

The pipeline loads vehicles dynamically -- no code changes needed. The new vehicle will appear in the UI and API immediately after restart.

### Adding a New Assessment Check

**Difficulty:** Medium | **Files:** 3-4

1. **Create a service module** in `backend/app/services/`:

```python
# backend/app/services/my_new_check.py
import logging

logger = logging.getLogger(__name__)

async def check_something(lat: float, lon: float, vehicle: dict) -> dict:
    """Return a check result dict."""
    try:
        # Your analysis logic here
        rating = "GREEN"  # or "AMBER" or "RED"
        detail = "Explanation of the result"
        return {"name": "My Check", "rating": rating, "detail": detail}
    except Exception as e:
        logger.warning("My check failed: %s", e)
        return {"name": "My Check", "rating": "AMBER", "detail": "Check unavailable"}
```

2. **Call it from the pipeline** in `backend/app/services/pipeline.py`:

```python
from app.services.my_new_check import check_something

# Inside run_full_assessment(), add your check call:
my_result = await check_something(lat, lon, vehicle)
checks.append(my_result)
```

3. **Add it to scoring** -- No changes needed! The scoring engine in `scoring.py` is check-agnostic. It takes a list of `{name, rating, detail}` dicts and picks the worst rating.

4. **Write tests** in `backend/tests/services/test_my_new_check.py` (see [Writing Tests](#writing-tests-for-your-feature)).

### Adding a New API Route

**Difficulty:** Medium | **Files:** 2-3

1. **Create a route module** in `backend/app/api/routes/`:

```python
# backend/app/api/routes/my_feature.py
from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.api.deps import get_current_active_superuser, get_db
from app.models import User

router = APIRouter()

@router.get("/")
def list_things(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),  # or get_current_user
):
    return {"items": []}
```

2. **Register the router** in `backend/app/api/main.py`:

```python
from app.api.routes import my_feature
api_router.include_router(my_feature.router, prefix="/my-feature", tags=["my-feature"])
```

3. **Regenerate the frontend API client** to get TypeScript types:

```bash
cd frontend && bun run generate-client
```

### Adding a New Frontend Page

**Difficulty:** Medium | **Files:** 2-3

TanStack Router uses file-based routing. To add a new page:

1. **Create a route file** in `frontend/src/routes/_layout/`:

```tsx
// frontend/src/routes/_layout/my-page.tsx
import { createFileRoute } from "@tanstack/react-router"

export const Route = createFileRoute("/_layout/my-page")({
  component: MyPage,
})

function MyPage() {
  return (
    <div className="container mx-auto p-8">
      <h1 className="text-2xl font-bold">My New Page</h1>
      {/* Your page content */}
    </div>
  )
}
```

2. **Add a sidebar link** in `frontend/src/components/Sidebar/AppSidebar.tsx`:

```tsx
{ title: "My Page", url: "/my-page", icon: SomeIcon }
```

3. **Regenerate the route tree** (happens automatically on `bun run dev`, or manually):

```bash
cd frontend && bunx tsr generate
```

### Adding a New External Data Source

**Difficulty:** Medium-Hard | **Files:** 3-5

Follow this pattern (same as `os_features.py`, `here_routing.py`, etc.):

1. **Create a service module** with an async function that calls the external API via `httpx`:

```python
# backend/app/services/my_api.py
import httpx
import logging
from app.core.config import settings

logger = logging.getLogger(__name__)
_BASE_URL = "https://api.example.com/v1"

async def fetch_data(lat: float, lon: float) -> dict:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(f"{_BASE_URL}/data", params={"lat": lat, "lon": lon})
        resp.raise_for_status()
        return resp.json()
```

2. **Add caching** if the data is slow to fetch -- use `cache.py`:

```python
from app.services.cache import get_cached, set_cached

cached = await get_cached(db, cache_key, source="my_api")
if cached:
    return cached
result = await fetch_data(lat, lon)
await set_cached(db, cache_key, result, source="my_api", ttl_days=30)
```

3. **Add graceful degradation** -- always return a sensible default if the API fails:

```python
try:
    return await fetch_data(lat, lon)
except Exception as e:
    logger.warning("My API failed: %s", e)
    return {"rating": "AMBER", "detail": "Data source unavailable"}
```

4. **Wire into the pipeline** (see [Adding a New Assessment Check](#adding-a-new-assessment-check)).

5. **Mock it in tests** -- never call real APIs in tests:

```python
# tests/services/test_my_api.py
from unittest.mock import AsyncMock, patch

@patch("app.services.my_api.httpx.AsyncClient")
async def test_fetch_data(mock_client):
    mock_client.return_value.__aenter__.return_value.get = AsyncMock(
        return_value=MockResponse(json_data={"result": "ok"})
    )
    result = await fetch_data(51.0, -0.1)
    assert result["result"] == "ok"
```

### Writing Tests for Your Feature

**Backend tests:**

```bash
# Create your test file
touch backend/tests/services/test_my_feature.py

# Run just your tests during development
cd backend && uv run pytest tests/services/test_my_feature.py -v

# Run all tests before committing
uv run pytest tests/ -v
```

Key testing patterns used in this project:

```python
# tests/services/test_my_feature.py
import pytest
from unittest.mock import patch, MagicMock

class TestMyFeature:
    """Tests for my_feature service."""

    def test_happy_path(self):
        result = my_function(valid_input)
        assert result["rating"] == "GREEN"

    def test_graceful_degradation(self):
        """Missing data should return AMBER, not crash."""
        result = my_function(None)
        assert result["rating"] == "AMBER"

    @patch("app.services.my_feature.httpx.AsyncClient")
    def test_api_failure(self, mock_client):
        """API errors should be caught and logged."""
        mock_client.side_effect = Exception("timeout")
        result = my_function(valid_input)
        assert result["rating"] == "AMBER"
```

**E2E tests:**

```bash
# Create your test file
touch frontend/tests/my-feature.spec.ts

# Run just your tests
docker compose run --rm playwright npx playwright test tests/my-feature.spec.ts
```

```typescript
// frontend/tests/my-feature.spec.ts
import { test, expect } from "@playwright/test"

test("my feature works", async ({ page }) => {
  await page.goto("/my-page")
  await expect(page.getByRole("heading", { name: "My Page" })).toBeVisible()
})
```

### Code Style & Conventions

**Backend (Python):**
- Formatter: `ruff format`
- Linter: `ruff check`
- Type checker: `mypy`
- All service functions are `async` and return dicts
- All external API calls use `httpx.AsyncClient` with timeouts
- All geometry calculations use EPSG:27700 (BNG) -- convert to WGS84 only at the boundary
- Shared utilities go in `services/geo.py` (coordinates) or `services/results.py` (empty results)
- Errors are logged via `logging.getLogger(__name__)`, never silently swallowed

**Frontend (TypeScript):**
- Formatter/linter: `biome`
- UI primitives: shadcn/ui (Radix + Tailwind)
- Icons: `lucide-react` (not `react-icons`)
- State: TanStack Query for server state, React state for UI state
- Routing: TanStack Router (file-based in `src/routes/`)
- API calls: Auto-generated client in `src/client/`
- Shared validation: `src/lib/validation.ts`

---

## Troubleshooting

### `Variable not set` errors

Run `docker compose` from the project root where `.env` exists:

```bash
cd digital-surveyor
cp .env.example .env
docker compose watch
```

### `pull access denied for backend`

Docker is trying to pull instead of build. Ensure `compose.override.yml` exists (it sets `pull_policy: build`).

### `no matching manifest for linux/arm64/v8`

Apple Silicon: enable Rosetta in Docker Desktop (Settings > General).

### Database healthcheck fails

PostGIS can be slow on first start (especially under Rosetta). Wait 30-60 seconds:

```bash
docker compose logs db
docker compose logs backend
```

### `password authentication failed`

PostgreSQL sets the password only on first volume creation. If you changed `POSTGRES_PASSWORD` after initialisation:

```bash
docker compose down -v       # Warning: deletes all data
docker compose watch
```

### `value is not a valid email address` on prestart

Pydantic rejects `.local` TLDs. Use `.dev` instead:

```bash
FIRST_SUPERUSER=admin@digital-surveyor.dev
```

### E2E tests have intermittent failures

The Playwright tests run against the Docker stack. If `docker compose run --rm playwright` triggers a backend rebuild, the database gets reset mid-test, causing auth failures. To avoid this:

```bash
# Build first, then test without rebuilding
docker compose build
docker compose up -d
docker compose run --rm playwright npx playwright test
```

### `ModuleNotFoundError` after pulling new code

Dependencies may have changed. Rebuild containers:

```bash
docker compose build --no-cache
docker compose watch
```

---

## License

[MIT](LICENSE)
