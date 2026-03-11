# =============================================================================
# BIG PICTURE
# =============================================================================
# This module provides TraceLogger, the structured event recorder for the
# Digital Surveyor pipeline.  Every vehicle-access assessment runs through
# 7 stages (Geocoding -> OS Features -> Gradient Analysis -> Width Analysis
# -> Turning Analysis -> Route Restrictions -> Scoring).  TraceLogger is
# created once per assessment in pipeline.py and threaded through every
# service function so that each step can record what it did, why, and how
# long it took.
#
# The 10 event types are:
#   stage_start / stage_end   -- bracket each pipeline stage
#   input / output            -- data entering / leaving a stage
#   api_call                  -- external HTTP requests (OS, HERE, postcodes.io)
#   decision                  -- branching logic (cache hit? fallback used?)
#   data_transform            -- coordinate conversion, filtering, merging
#   scoring                   -- threshold comparisons that produce ratings
#   warning / error           -- non-fatal and fatal issues
#
# Key design choices:
#   * Monotonic timestamps (time.monotonic) so elapsed_ms is immune to
#     NTP clock adjustments or daylight-saving jumps.
#   * API key redaction (_redact_url / _redact_params) ensures no secrets
#     leak to the frontend trace viewer or AI insights.
#   * GeoJSON summarisation (_safe_display) compresses FeatureCollections
#     into a human-readable one-liner instead of dumping megabytes of
#     coordinate data into the trace JSON.
#   * to_dict() computes a summary block (stage durations, cache ratio)
#     consumed by the frontend trace-viewer.html timeline and by the
#     Ollama-powered AI insights feature.
# =============================================================================

"""Pipeline trace logger -- captures every step of an assessment for debugging.

Usage:
    trace = TraceLogger(postcode="BN1 1AB")
    trace.stage("Geocoding")
    trace.input("postcode", "BN1 1AB")
    trace.api_call("postcodes.io", url, params, status=200, cached=False, duration_ms=123)
    trace.output("coordinates", {"lat": 50.86, "lon": -0.08})
    trace.decision("Cache miss -- calling postcodes.io API")
    trace.end_stage()

The trace is returned as a list of events, each with a timestamp and category.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import Any


class TraceLogger:
    """Collects structured trace events during a pipeline assessment."""

    def __init__(self, postcode: str = ""):
        # Short 8-char hex ID for correlating logs without exposing full UUIDs.
        self.trace_id = str(uuid.uuid4())[:8]

        # The postcode being assessed -- stored so to_dict() can label the trace.
        self.postcode = postcode

        # Monotonic clock reference for computing elapsed_ms.
        # time.monotonic() is used instead of time.time() because it is
        # immune to NTP adjustments and daylight-saving jumps, giving us
        # reliable duration measurements even if the system clock is corrected
        # mid-assessment.
        self.started_at = time.monotonic()

        # Wall-clock start time for display purposes only (not used for durations).
        self.started_at_utc = datetime.now(timezone.utc).isoformat()

        # Ordered list of all recorded events.  Each event is a dict with at
        # minimum a "type" key and an "elapsed_ms" timestamp.
        self.events: list[dict[str, Any]] = []

        # Track which stage is currently open so we can auto-close it when the
        # next stage starts (prevents forgotten end_stage() calls).
        self._current_stage: str | None = None

        # Monotonic timestamp of when the current stage started, used to compute
        # per-stage duration_ms in end_stage().
        self._stage_start: float | None = None

        # Kill-switch: when False, all logging methods become no-ops.
        # Useful for unit tests or performance-sensitive paths.
        self.enabled = True

    def _elapsed_ms(self) -> float:
        """Milliseconds since trace started.

        Uses monotonic clock difference so the value is always non-negative
        and never affected by system clock changes.
        """
        return round((time.monotonic() - self.started_at) * 1000, 1)

    # ── Stage lifecycle ─────────────────────────────────────────────────

    def stage(self, name: str, detail: str = "") -> None:
        """Mark the start of a pipeline stage.

        If a previous stage is still open, it is automatically closed first.
        This "auto-close" behaviour means callers never need to worry about
        forgetting an end_stage() call -- starting the next stage handles it.
        """
        if not self.enabled:
            return

        # Auto-close previous stage so stages never overlap.
        if self._current_stage:
            self.end_stage()

        # Record which stage we are in, so all subsequent events (input,
        # output, api_call, etc.) are tagged with this stage name.
        self._current_stage = name

        # Snapshot monotonic time so end_stage() can compute duration.
        self._stage_start = time.monotonic()

        self.events.append({
            "type": "stage_start",
            "stage": name,
            # Optional human-readable context, e.g. "Using cached geocode result"
            "detail": detail,
            # Elapsed time since the trace began (not since the stage began).
            "elapsed_ms": self._elapsed_ms(),
        })

    def end_stage(self, summary: str = "") -> None:
        """Mark the end of the current pipeline stage.

        Computes the stage's duration from _stage_start and resets the
        current-stage tracking so subsequent events are not mis-attributed.
        """
        if not self.enabled or not self._current_stage:
            return

        # Compute how long this stage took using monotonic clock difference.
        duration_ms = round((time.monotonic() - self._stage_start) * 1000, 1) if self._stage_start else 0

        self.events.append({
            "type": "stage_end",
            "stage": self._current_stage,
            # Duration of just this stage (not total elapsed).
            "duration_ms": duration_ms,
            # Optional wrap-up message, e.g. "Found 12 road segments".
            "summary": summary,
            "elapsed_ms": self._elapsed_ms(),
        })

        # Clear stage tracking so events after this are not tagged to a stage.
        self._current_stage = None
        self._stage_start = None

    # ── Data flow events ────────────────────────────────────────────────

    def input(self, name: str, value: Any, truncate: bool = True) -> None:
        """Log an input value being fed into a stage.

        The value is passed through _safe_display() to prevent huge GeoJSON
        blobs or large lists from bloating the trace.
        """
        if not self.enabled:
            return

        # Summarise / truncate the value so the trace stays readable.
        display_value = self._safe_display(value, truncate)

        self.events.append({
            "type": "input",
            "stage": self._current_stage,
            # Descriptive label, e.g. "postcode", "search_radius_m".
            "name": name,
            "value": display_value,
            "elapsed_ms": self._elapsed_ms(),
        })

    def output(self, name: str, value: Any, truncate: bool = True) -> None:
        """Log an output value produced by a stage.

        Same truncation logic as input() -- large GeoJSON and lists are
        compressed to one-line summaries.
        """
        if not self.enabled:
            return

        # Summarise / truncate the value so the trace stays readable.
        display_value = self._safe_display(value, truncate)

        self.events.append({
            "type": "output",
            "stage": self._current_stage,
            # Descriptive label, e.g. "coordinates", "road_segments".
            "name": name,
            "value": display_value,
            "elapsed_ms": self._elapsed_ms(),
        })

    # ── External API call logging ───────────────────────────────────────

    def api_call(
        self,
        service: str,
        url: str = "",
        params: dict | None = None,
        status: int | None = None,
        cached: bool = False,
        duration_ms: float = 0,
        response_summary: str = "",
        error: str = "",
    ) -> None:
        """Log an external API call (OS Data Hub, HERE, postcodes.io, etc.).

        URLs and query params are redacted via _redact_url / _redact_params
        so that API keys are never stored in the trace.  The 'cached' flag
        lets the frontend show cache hit/miss stats.
        """
        if not self.enabled:
            return

        # Build the event dict incrementally -- only include fields that
        # have meaningful values to keep the trace compact.
        event: dict[str, Any] = {
            "type": "api_call",
            "stage": self._current_stage,
            # Which external service was called (used as a label in the UI).
            "service": service,
            "elapsed_ms": self._elapsed_ms(),
            # Whether this result came from the cache (avoids double-counting
            # when computing latency stats).
            "cached": cached,
        }

        if url:
            # Strip API keys from the URL before storing.
            # e.g. "...?key=abc123&limit=50" becomes "...?key=***&limit=50"
            clean_url = self._redact_url(url)
            event["url"] = clean_url

        if params:
            # Strip sensitive keys from the parameter dict.
            event["params"] = self._redact_params(params)

        if status is not None:
            # HTTP status code (200, 404, 500, etc.).
            event["status"] = status

        if duration_ms:
            # Round to one decimal place for consistent display.
            event["duration_ms"] = round(duration_ms, 1)

        if response_summary:
            # Short human-readable description of the response, e.g.
            # "12 features returned" -- avoids storing the full response body.
            event["response_summary"] = response_summary

        if error:
            # Error message if the call failed.
            event["error"] = error

        self.events.append(event)

    # ── Logic / branching events ────────────────────────────────────────

    def decision(self, message: str) -> None:
        """Log a decision point (fallback chosen, threshold comparison, etc.).

        Useful for understanding *why* a particular code path was taken,
        e.g. "No OS features within 500m -- expanding search to 1000m".
        """
        if not self.enabled:
            return
        self.events.append({
            "type": "decision",
            "stage": self._current_stage,
            "message": message,
            "elapsed_ms": self._elapsed_ms(),
        })

    def data_transform(self, description: str, input_summary: str = "", output_summary: str = "") -> None:
        """Log a data transformation (filtering, coordinate conversion, etc.).

        Captures both the before-and-after shape of the data so reviewers
        can tell what was filtered out or reformatted.
        """
        if not self.enabled:
            return
        self.events.append({
            "type": "data_transform",
            "stage": self._current_stage,
            # What the transform does, e.g. "Filter roads within 200m buffer".
            "description": description,
            # Before-snapshot, e.g. "42 road segments".
            "input_summary": input_summary,
            # After-snapshot, e.g. "18 road segments within buffer".
            "output_summary": output_summary,
            "elapsed_ms": self._elapsed_ms(),
        })

    def scoring(self, check_name: str, value: Any, threshold: Any, rating: str, detail: str = "") -> None:
        """Log a scoring decision.

        Records the raw measured value, the threshold it was compared against,
        and the resulting rating (e.g. "suitable", "marginal", "unsuitable").
        This is what populates the Scoring stage breakdown in the trace viewer.
        """
        if not self.enabled:
            return
        self.events.append({
            "type": "scoring",
            "stage": self._current_stage,
            # Name of the check, e.g. "road_width", "gradient", "turning_radius".
            "check_name": check_name,
            # The measured value, e.g. 3.2 (metres).
            "value": value,
            # The threshold used for comparison, e.g. 3.7 (metres).
            "threshold": threshold,
            # The resulting rating string, e.g. "suitable", "marginal".
            "rating": rating,
            # Optional explanation, e.g. "Width 3.2m < 3.7m minimum for HGV".
            "detail": detail,
            "elapsed_ms": self._elapsed_ms(),
        })

    # ── Warnings and errors ─────────────────────────────────────────────

    def warning(self, message: str) -> None:
        """Log a warning (non-fatal issue that may affect result quality)."""
        if not self.enabled:
            return
        self.events.append({
            "type": "warning",
            "stage": self._current_stage,
            "message": message,
            "elapsed_ms": self._elapsed_ms(),
        })

    def error(self, message: str) -> None:
        """Log an error (something that caused a stage or the pipeline to fail)."""
        if not self.enabled:
            return
        self.events.append({
            "type": "error",
            "stage": self._current_stage,
            "message": message,
            "elapsed_ms": self._elapsed_ms(),
        })

    # ── Serialisation ───────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        """Return the complete trace as a serialisable dict.

        This is the JSON payload consumed by:
          1. The frontend trace-viewer.html (renders a timeline with
             expandable stages).
          2. The AI insights endpoint (sends compressed events to Ollama).

        It computes a summary block with per-stage durations and cache
        hit/miss ratios so consumers do not have to walk the event list.
        """
        # Snapshot the total elapsed time before we potentially auto-close
        # the last stage (which would add a small amount to elapsed_ms).
        total_ms = self._elapsed_ms()

        # If the caller forgot to close the last stage, close it now so
        # the stage_summary is complete.
        if self._current_stage:
            self.end_stage()

        # Build a compact list of stage durations by scanning for stage_end
        # events.  This powers the "stage breakdown" bar chart in the UI.
        stages: list[dict[str, Any]] = []
        for event in self.events:
            if event["type"] == "stage_end":
                stages.append({
                    "name": event["stage"],
                    "duration_ms": event["duration_ms"],
                    "summary": event.get("summary", ""),
                })

        # Compute cache statistics across all API calls.  The frontend uses
        # these to display a hit/miss ratio badge.
        api_calls = [e for e in self.events if e["type"] == "api_call"]
        cache_hits = sum(1 for a in api_calls if a.get("cached"))
        cache_misses = sum(1 for a in api_calls if not a.get("cached"))

        return {
            "trace_id": self.trace_id,
            "postcode": self.postcode,
            # Wall-clock start time (ISO 8601) for display only.
            "started_at": self.started_at_utc,
            # Total pipeline duration in milliseconds.
            "total_duration_ms": total_ms,
            # Per-stage duration breakdown.
            "stage_summary": stages,
            # Aggregate API call statistics.
            "api_calls_total": len(api_calls),
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            # The raw event list -- the full trace timeline.
            "events": self.events,
        }

    # ── Helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _safe_display(value: Any, truncate: bool = True) -> Any:
        """Make a value safe to display in trace output.

        Without this, a single FeatureCollection with thousands of
        coordinate pairs would balloon the trace JSON to many megabytes.
        Instead we produce compact summaries:
          - FeatureCollection -> "FeatureCollection(42 features: {LineString: 30, ...})"
          - Large dict         -> "dict(5 keys: [key1, key2, ...])"
          - Large list         -> "list(42 items, first: ...)"
          - Primitives         -> returned as-is
          - Other objects      -> str() conversion
        """
        if isinstance(value, dict):
            # Special-case GeoJSON FeatureCollections: count features and
            # tally geometry types so reviewers can see at a glance what
            # spatial data is flowing through the pipeline.
            if "features" in value and isinstance(value.get("features"), list):
                feature_count = len(value["features"])
                # Count geometry types (Point, LineString, Polygon, etc.)
                # but only inspect the first 20 features to avoid O(n) cost
                # on very large collections.
                geo_types = {}
                for f in value["features"][:20]:
                    gt = f.get("geometry", {}).get("type", "unknown")
                    geo_types[gt] = geo_types.get(gt, 0) + 1
                return f"FeatureCollection({feature_count} features: {geo_types})"

            # For non-GeoJSON dicts, show key names if the serialised form
            # would exceed 500 characters.
            if truncate and len(str(value)) > 500:
                keys = list(value.keys())
                return f"dict({len(keys)} keys: {keys})"

            # Small dicts are returned verbatim -- they are readable as-is.
            return value

        if isinstance(value, list):
            # Long lists are collapsed to show count + first element as a
            # preview.  Threshold of 10 keeps the trace compact.
            if truncate and len(value) > 10:
                return f"list({len(value)} items, first: {value[0]})"
            return value

        # Primitives (str, int, float, bool, None) are safe to display directly.
        if isinstance(value, (str, int, float, bool, type(None))):
            return value

        # Fallback: convert unknown types to their string representation.
        return str(value)

    @staticmethod
    def _redact_url(url: str) -> str:
        """Remove API keys from URLs.

        Matches common query-parameter names used by OS Data Hub, HERE, and
        other geo APIs (key, apiKey, apikey, token) and replaces their values
        with '***'.  This prevents secrets from leaking into trace output
        that is sent to the frontend or stored in logs.
        """
        import re
        # Pattern: paramName=<everything up to the next & or end of string>
        # Replacement keeps the param name visible for debugging but hides
        # the actual secret value.
        return re.sub(r'(key|apiKey|apikey|token)=[^&]+', r'\1=***', url)

    @staticmethod
    def _redact_params(params: dict) -> dict:
        """Remove API keys from parameter dicts.

        Any key whose name appears in the `sensitive` set gets its value
        replaced with '***'.  The set covers the naming conventions used
        by the OS Data Hub ("key"), HERE ("apiKey"/"apikey"), and generic
        OAuth-style APIs ("token", "api_key").
        """
        sensitive = {"key", "apiKey", "apikey", "token", "api_key"}
        return {
            # Replace the value with "***" if the key name is sensitive,
            # otherwise pass the value through unchanged.
            k: "***" if k in sensitive else v
            for k, v in params.items()
        }
