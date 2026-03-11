# =============================================================================
# BIG PICTURE
# =============================================================================
#
# This module is the **vehicle profile loader** for the Digital Surveyor
# pipeline. It reads a JSON file containing the physical specifications of
# every vehicle type that a UK furniture-removal company might send to a job
# (Luton vans, 7.5 t box trucks, 18 t pantechnicons, etc.).
#
# Each vehicle profile carries dimensions and weights that downstream modules
# compare against real-world road constraints:
#
#   height_m          -> checked against bridge clearances & maxheight signs
#   width_m           -> checked against OS MasterMap kerb-edge road widths
#   length_m          -> affects turning-circle feasibility at dead-ends
#   weight_kg         -> checked against weight-limited bridges & maxweight signs
#   turning_radius_m  -> compared to available turning space at cul-de-sacs
#
# The JSON file (backend/app/data/vehicles.json) is the **single source of
# truth** consumed by:
#   - Valhalla routing engine  (truck costing options for route calculation)
#   - Constraint scanner       (flags bridges, width pinches, weight limits)
#   - Scoring module           (red / amber / green ratings per constraint)
#   - Frontend vehicle selector (dropdown list shown to the surveyor)
#
# Because vehicle data never changes at runtime, the file is loaded once and
# cached in memory via lru_cache. Every subsequent call is a near-zero-cost
# dictionary lookup — there is no repeated disk I/O.
# =============================================================================

"""Vehicle profile loader — single source of truth."""

import json
from functools import lru_cache
from pathlib import Path

# ---------------------------------------------------------------------------
# Resolve the absolute path to the vehicles JSON file at import time.
# Path(__file__) gives us *this* Python file; we walk up two levels
# (services/ -> app/) then into data/ to find vehicles.json.
# Using .resolve() ensures symlinks and relative segments are normalised,
# making the path reliable regardless of the working directory.
# ---------------------------------------------------------------------------
VEHICLES_PATH = Path(__file__).resolve().parent.parent / "data" / "vehicles.json"


# ---------------------------------------------------------------------------
# lru_cache(maxsize=1) guarantees the JSON file is read from disk exactly
# once for the lifetime of the process. After the first call, every
# subsequent invocation returns the same in-memory object instantly.
#
# maxsize=1 is sufficient because there are no arguments — the cache only
# ever stores a single entry (the full vehicle list).
#
# The return type is tuple[dict, ...] rather than list[dict] because
# lru_cache requires its cached return values to be hashable so they can
# be stored in the internal cache dictionary. Python lists are mutable and
# therefore unhashable; tuples are immutable and hashable, so wrapping the
# list in tuple() satisfies lru_cache's contract.
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def load_all_vehicles() -> tuple[dict, ...]:
    """Load vehicle profiles from JSON. Cached after first call."""
    with open(VEHICLES_PATH) as f:
        # json.load returns a list of dicts (one per vehicle class).
        # We immediately convert to a tuple so the result is hashable
        # and safe to cache via lru_cache (see note above).
        return tuple(json.load(f))


def get_vehicles(vehicle_classes: list[str] | None = None) -> list[dict]:
    """Get vehicles, optionally filtered by class name."""

    # Convert the cached tuple back to a mutable list so callers can
    # freely append, sort, or modify their copy without corrupting the
    # shared cache. This is a shallow copy — the individual dicts are
    # still the same objects, but since nothing in the pipeline mutates
    # them this is safe and avoids the overhead of a deep copy.
    all_vehicles = list(load_all_vehicles())

    # If the caller supplied an explicit list of vehicle classes
    # (e.g. ["luton_van", "box_truck_7t"]), return only matching
    # profiles. This is used when the surveyor selects specific
    # vehicle types for an assessment rather than evaluating all of
    # them. The "vehicle_class" key is a slug-style identifier that
    # matches the value stored in the assessment record.
    if vehicle_classes:
        return [v for v in all_vehicles if v["vehicle_class"] in vehicle_classes]

    # No filter supplied — return every vehicle profile. This is the
    # default path used by the frontend vehicle selector dropdown,
    # which needs the full catalogue so the user can pick from it.
    return all_vehicles
