# ==========================================================================
# BIG PICTURE
# ==========================================================================
#
# This module provides AI-powered explanations of pipeline traces using a
# locally running Ollama LLM (large language model).
#
# WHAT IS A "TRACE"?
#   When the Digital Surveyor pipeline runs an assessment for a UK postcode,
#   it records every significant thing that happens: API calls to external
#   services, coordinate lookups, road-width measurements, gradient
#   calculations, scoring decisions, warnings, and errors. This structured
#   log is called a "trace". It's like a flight recorder for the pipeline.
#
# WHAT DOES THIS MODULE DO WITH THE TRACE?
#   It takes that raw trace and sends it — stage by stage — to a local LLM
#   running on Ollama (think of Ollama as "ChatGPT on your own machine").
#   The LLM reads the compressed trace events and writes a plain-English
#   explanation of what happened, why it matters, and what the data means.
#
# WHY NOT JUST READ THE TRACE DIRECTLY?
#   Raw traces are dense: hundreds of events with HTTP status codes,
#   coordinate pairs, durations in milliseconds, nested JSON. This module
#   compresses, formats, and prompts the LLM so a developer (or end user)
#   gets a friendly 3-5 sentence explanation per stage — no domain
#   expertise required.
#
# KEY DESIGN DECISIONS:
#   1. LOCAL LLM ONLY — Uses Ollama (http://localhost:11434), so there are
#      no API keys, no cloud calls, and no data leaves the machine.
#   2. SEQUENTIAL EXECUTION — Stages are analysed one at a time because
#      Ollama typically runs on a single GPU. Sending requests in parallel
#      would just queue them up and risk timeouts.
#   3. GRACEFUL DEGRADATION — If Ollama isn't running, we return
#      {"available": false} with a helpful error message. No exceptions
#      are thrown, so the rest of the app keeps working fine.
#   4. EVENT COMPRESSION — Traces can be huge. We strip URLs, truncate
#      long values, and cap events per stage to stay within the LLM's
#      context window (~200-350 tokens per stage after compression).
#   5. STREAMING CALLBACKS — A caller can pass an `on_stage_done` callback
#      to receive each stage's analysis as soon as it's ready, enabling
#      real-time progress updates in the UI.
#
# FLOW:
#   analyse_trace()
#     -> Check if Ollama is reachable (graceful degradation)
#     -> Group trace events by pipeline stage
#     -> For each stage:
#          -> Compress events into a compact text block
#          -> Build a tailored prompt asking the LLM to explain this stage
#          -> Send to Ollama and collect the response
#          -> Notify the caller via on_stage_done callback (if provided)
#     -> Build and send a final "overall summary" prompt
#     -> Return all insights in a structured dict
#
# ==========================================================================

"""Ollama LLM-powered trace analysis service.

Takes a pipeline trace dict, compresses events into token-efficient prompts,
calls a local Ollama instance per-stage, and returns structured AI insights.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from typing import Any

# httpx is an async HTTP client (like requests, but with async support).
# We use it to talk to Ollama's REST API.
import httpx

# Settings contains the Ollama base URL and model name, loaded from
# environment variables or .env files.
from app.core.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Ollama client
# ---------------------------------------------------------------------------

class OllamaClient:
    """Thin async wrapper around the Ollama REST API.

    This class handles all communication with the local Ollama server.
    It exposes two operations:
      - is_available(): health check — is the server up?
      - generate(): send a prompt and get back the LLM's text response.

    Why a dedicated class? It encapsulates the base URL, model name, and
    timeout so every call site doesn't have to repeat those details. It
    also centralises error handling — if Ollama is unreachable, the methods
    return safe defaults (False / empty string) instead of raising.
    """

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
    ) -> None:
        # Default to the URL and model from app settings (typically
        # http://localhost:11434 and llama3.2:latest). The caller can
        # override these for testing or multi-model setups.
        self.base_url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        self.model = model or settings.OLLAMA_MODEL
        # Timeout defaults to the configurable OLLAMA_TIMEOUT_S setting
        # (5 minutes by default).  Override via constructor for tests.
        self.timeout = timeout if timeout is not None else settings.OLLAMA_TIMEOUT_S

    async def is_available(self) -> bool:
        """Return *True* if the Ollama server is reachable.

        Hits the /api/tags endpoint, which lists installed models. This is
        a lightweight health check — if it responds with 200 OK, Ollama
        is running and ready. Uses a short 5-second timeout so we don't
        block the whole request if Ollama is down.
        """
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                return resp.status_code == 200
        except (httpx.ConnectError, httpx.TimeoutException, OSError) as exc:
            # Any network-level failure means Ollama isn't reachable.
            # We swallow the exception and return False so the caller
            # can degrade gracefully instead of crashing.
            logger.warning("Ollama health check failed: %s", exc)
            return False

    async def generate(self, prompt: str, system: str = "") -> str:
        """Call Ollama /api/generate and return the response text.

        This is the core LLM call. We send a prompt (the question) and an
        optional system prompt (the persona/instructions) to Ollama. The
        response comes back as JSON with a "response" field containing the
        generated text.

        We set stream=False to get the entire response in one HTTP
        response, rather than streaming token-by-token. This simplifies
        the code — we don't need server-sent events parsing here because
        we stream at the *stage* level (via on_stage_done) rather than
        at the token level.
        """
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            # stream=False means Ollama buffers the full response and
            # sends it back in one go. Simpler to handle than streaming.
            "stream": False,
        }
        # The system prompt sets the LLM's persona and domain context.
        # Only include it if provided (empty system prompts can confuse
        # some models).
        if system:
            payload["system"] = system
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/api/generate",
                    json=payload,
                )
                # raise_for_status() throws on 4xx/5xx HTTP errors, which
                # we catch below to return an empty string gracefully.
                resp.raise_for_status()
                # The Ollama API returns {"response": "...", "done": true, ...}.
                # We extract just the text. If the key is missing for some
                # reason, default to empty string.
                return resp.json().get("response", "")
        except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as exc:
            # If anything goes wrong (Ollama crashed mid-request, model
            # not found, timeout), log the error and return empty string.
            # The caller will display a fallback message like
            # "Analysis unavailable".
            logger.warning(
                "Ollama generate failed (model=%s): %s", self.model, exc,
            )
            return ""


# ---------------------------------------------------------------------------
# Event compression helpers
# ---------------------------------------------------------------------------
# These functions take the raw trace events (which can be hundreds of
# verbose JSON objects) and compress them into a compact, readable text
# format suitable for feeding to the LLM. Without compression, the trace
# would easily blow past the LLM's context window (typically 2048-8192
# tokens for smaller local models).

def _truncate(value: Any, max_len: int = 200) -> str:
    """Stringify and truncate a value for prompt inclusion.

    Trace values can be arbitrarily long — for example, a full GeoJSON
    response or a long error message. We cap at 200 characters by default
    to keep the prompt compact. The "..." suffix signals to the LLM (and
    to anyone reading the compressed trace) that data was cut off.
    """
    s = str(value) if not isinstance(value, str) else value
    if len(s) > max_len:
        return s[:max_len] + "..."
    return s


def group_events_by_stage(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group trace events by their ``stage`` field.

    The pipeline trace is a flat list of events, but each event has a
    "stage" field indicating which pipeline stage it belongs to (e.g.,
    "geocoding", "width_analysis", "gradient", "scoring"). This function
    groups them into a dict keyed by stage name so we can analyse each
    stage independently.

    Events without a stage field are grouped under "_global" — these are
    typically top-level pipeline start/end events that don't belong to
    any specific stage. They get skipped during per-stage analysis.
    """
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        stage = event.get("stage") or "_global"
        groups[stage].append(event)
    return dict(groups)


def compress_stage_events(stage_name: str, events: list[dict[str, Any]]) -> str:
    """Convert a list of stage events into a compact text block for LLM input.

    Drops URLs and params from API calls, truncates values, and caps total
    events to avoid blowing the context window.

    This is the heart of the "event compression" strategy. Each event type
    gets a one-line summary that preserves the essential information (what
    service was called, what status code came back, how long it took, what
    decision was made) while stripping noise (full request URLs, query
    parameters, raw JSON payloads).

    The output format is designed to be human-readable (one line per event)
    so the LLM can parse it easily. Typical output is ~200-350 tokens per
    stage, well within any model's context window.
    """
    # --- Event capping ---
    # If a stage produced more than 20 events (e.g., a geocoding stage
    # that tried multiple fallback APIs), we keep the first 10 and last 5
    # events. The middle gets replaced with a "[...N events omitted...]"
    # marker. This preserves the beginning (setup/inputs) and end
    # (results/outputs) while dropping repetitive middle events.
    if len(events) > 20:
        kept = events[:10] + [{"type": "_omitted", "count": len(events) - 15}] + events[-5:]
    else:
        kept = events

    lines: list[str] = []
    for e in kept:
        etype = e.get("type", "")

        # Synthetic "omitted" marker — tells the LLM that some events
        # were skipped so it doesn't assume the trace is complete.
        if etype == "_omitted":
            lines.append(f"[...{e['count']} events omitted...]")
            continue

        # --- Stage lifecycle events ---
        # "stage_start" marks the beginning of a pipeline stage, with a
        # human-readable description of what the stage does.
        if etype == "stage_start":
            lines.append(f"STAGE: {e.get('stage', '')} — {e.get('detail', '')}")

        # "stage_end" marks completion, with total duration and a short
        # summary of the outcome.
        elif etype == "stage_end":
            lines.append(
                f"STAGE END: {e.get('stage', '')} in {e.get('duration_ms', '?')}ms"
                f" — {e.get('summary', '')}"
            )

        # --- Data flow events ---
        # "input" events record data entering a stage (e.g., the postcode
        # string, coordinate pair, or search radius).
        elif etype == "input":
            lines.append(f"INPUT {e.get('name', '?')} = {_truncate(e.get('value', ''))}")

        # "output" events record data leaving a stage (e.g., resolved
        # coordinates, measured road width, computed gradient).
        elif etype == "output":
            lines.append(f"OUTPUT {e.get('name', '?')} = {_truncate(e.get('value', ''))}")

        # --- External API call events ---
        # These are calls to third-party services (postcodes.io, Overpass,
        # Ordnance Survey, etc.). We record the service name, HTTP status,
        # duration, and whether the response was served from cache. URLs
        # and query params are intentionally NOT included — they contain
        # noise (API keys, long coordinate strings) that would waste tokens.
        elif etype == "api_call":
            cached = "cached" if e.get("cached") else "live"
            lines.append(
                f"API: {e.get('service', '?')} → HTTP {e.get('status', '?')} "
                f"in {e.get('duration_ms', '?')}ms ({cached}). "
                f"{_truncate(e.get('response_summary', ''), 150)}"
            )

        # --- Decision events ---
        # Records when the pipeline makes a choice (e.g., "road is wide
        # enough for a 7.5t truck" or "using fallback geocoder").
        elif etype == "decision":
            lines.append(f"DECISION: {e.get('message', '')}")

        # --- Data transformation events ---
        # Records when data is converted from one form to another (e.g.,
        # converting raw LiDAR elevation points into a gradient percentage,
        # or transforming GeoJSON into a simplified road geometry).
        elif etype == "data_transform":
            lines.append(
                f"TRANSFORM: {e.get('description', '')} "
                f"[{_truncate(e.get('input_summary', ''), 100)} → "
                f"{_truncate(e.get('output_summary', ''), 100)}]"
            )

        # --- Scoring events ---
        # Records individual scoring checks (e.g., "road_width = 3.8m vs
        # threshold 3.5m → PASS"). These are the core outputs of the
        # assessment — each check contributes to the overall pass/fail.
        elif etype == "scoring":
            lines.append(
                f"SCORE: {e.get('check_name', '?')} = {e.get('value', '?')} "
                f"vs threshold {e.get('threshold', '?')} → {e.get('rating', '?')}. "
                f"{_truncate(e.get('detail', ''), 100)}"
            )

        # --- Warning events ---
        # Non-fatal issues (e.g., "LiDAR data unavailable for this area,
        # falling back to estimated gradient").
        elif etype == "warning":
            lines.append(f"WARNING: {e.get('message', '')}")

        # --- Error events ---
        # Actual failures (e.g., "Overpass API returned 503").
        elif etype == "error":
            lines.append(f"ERROR: {e.get('message', '')}")

        # --- Fallback for unknown event types ---
        # Future-proofing: if the pipeline starts emitting new event types
        # we haven't handled yet, we still include them in compressed form.
        else:
            lines.append(f"{etype.upper()}: {_truncate(e, 150)}")

    # Join all lines into a single text block, one event per line.
    # This is the string that gets embedded directly into the LLM prompt.
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------
# These functions construct the prompts we send to the LLM. There are two
# types of prompts:
#   1. SYSTEM PROMPT — Sets the LLM's persona and domain knowledge. Sent
#      with every request. Think of it as "who you are and how to behave".
#   2. USER PROMPTS — The actual questions, built dynamically from the
#      trace data. There's one per stage plus one final overall summary.

# The system prompt establishes the LLM's persona. Key design choices:
#   - "friendly senior developer" tone — approachable but technically accurate
#   - Explicit mention of UK vehicle access domain — gives the LLM context
#     about what "road width" and "gradient" mean in this application
#   - Lists the actual tech stack (FastAPI, PostGIS, etc.) so the LLM can
#     reference them accurately
#   - "3-5 short sentences" constraint — prevents the LLM from writing
#     essay-length responses that would overwhelm the UI
#   - "UK English" — ensures consistent spelling (colour, metres, etc.)
_SYSTEM_PROMPT = (
    "You are a friendly senior developer explaining a geospatial pipeline to "
    "a beginner. This pipeline assesses UK vehicle access — whether large "
    "vehicles (removal vans, 7.5t box trucks) can safely reach residential "
    "addresses. The codebase uses FastAPI, PostGIS, and external APIs "
    "(postcodes.io, Overpass/OSM, Ordnance Survey, LiDAR). "
    "Explain each step like you're pair-programming with a junior developer: "
    "what the code is doing, why it matters, how it works technically, and "
    "what the data means. Use simple language but don't shy away from "
    "mentioning real concepts (HTTP status codes, coordinate systems, "
    "road widths, gradient calculations, GeoJSON, caching). "
    "Use UK English. Be concise — 3-5 short sentences per stage."
)


def build_system_prompt() -> str:
    """Return the system prompt for Ollama.

    Wrapped in a function (rather than using the constant directly) so that
    callers don't depend on a module-level variable, and so we can easily
    add logic later (e.g., customising the prompt per user role).
    """
    return _SYSTEM_PROMPT


def build_stage_prompt(stage_name: str, compressed_events: str, postcode: str) -> str:
    """Build the per-stage analysis prompt.

    This prompt is sent once per pipeline stage (e.g., "geocoding",
    "width_analysis"). It embeds the compressed trace events directly
    into the prompt text and asks the LLM to explain four specific
    aspects: WHAT, WHY, HOW, and DATA.

    The structured format (numbered list of aspects) is deliberate —
    it guides the LLM to cover all four angles rather than writing a
    vague summary. The "code review comment" framing encourages a
    practical, specific tone rather than generic explanations.
    """
    return (
        f"A beginner developer is reading a pipeline trace for postcode "
        f"{postcode} and wants to understand the \"{stage_name}\" stage.\n\n"
        f"Here are the trace events:\n\n"
        f"{compressed_events}\n\n"
        f"Explain this stage in 3-5 sentences a junior developer would "
        f"understand. Cover:\n"
        f"1. WHAT — What is this stage doing in plain English? What part "
        f"of the pipeline is this?\n"
        f"2. WHY — Why does the pipeline need this step? What would break "
        f"without it?\n"
        f"3. HOW — How does it work technically? What API/service/algorithm "
        f"is being used and what did it return?\n"
        f"4. DATA — What do the actual values mean? Reference specific "
        f"numbers from the trace (durations, status codes, coordinates, "
        f"scores) and explain what they tell us.\n\n"
        f"Write like you're leaving a helpful code review comment — "
        f"friendly, specific, and educational."
    )


def build_overall_prompt(
    postcode: str,
    stage_summaries: list[dict[str, Any]],
    overall_rating: str | None,
) -> str:
    """Build the final overall summary prompt.

    After all individual stages have been analysed, this prompt asks the
    LLM to synthesise a high-level summary of the entire pipeline run.
    It receives a compact list of stage names, durations, and summaries
    (not the full compressed events — those were already used in per-stage
    prompts). The LLM is asked to explain the big picture: what the
    pipeline did end-to-end, what the final rating means, and how the
    stages connect to each other.

    This is the "executive summary" — the single paragraph a user would
    read if they only had 30 seconds.
    """
    # Build a compact bullet-point list of stages with their durations
    # and summaries. This gives the LLM enough context to synthesise
    # without re-reading the full trace.
    summary_lines = "\n".join(
        f"- {s.get('name', '?')}: {s.get('duration_ms', '?')}ms — {s.get('summary', '')}"
        for s in stage_summaries
    )
    return (
        f"A beginner developer just ran the full vehicle access assessment "
        f"pipeline for postcode {postcode}.\n\n"
        f"Pipeline stages completed:\n{summary_lines}\n\n"
        f"Overall rating: {overall_rating or 'unknown'}\n\n"
        f"Write a 2-3 sentence summary that helps them understand:\n"
        f"1. What the pipeline just did end-to-end (the big picture)\n"
        f"2. What the overall rating means and what data drove it\n"
        f"3. How the stages fit together — what flowed from one to the next\n\n"
        f"Keep it friendly and educational, like explaining the architecture "
        f"to a new team member on their first day."
    )


# ---------------------------------------------------------------------------
# Main analysis function
# ---------------------------------------------------------------------------

async def analyse_trace(
    trace: dict[str, Any],
    model: str | None = None,
    on_stage_done: Any | None = None,
) -> dict[str, Any]:
    """Analyse a full trace dict and return structured AI insights.

    This is the main entry point for the module. It orchestrates the entire
    analysis flow: checking Ollama availability, grouping and compressing
    events, running per-stage LLM calls, and producing the final summary.

    Parameters
    ----------
    trace : dict
        The full pipeline trace, as produced by the pipeline service. Must
        contain "events" (list of event dicts), "postcode" (str),
        "stage_summary" (list of stage summary dicts), and optionally
        "overall_rating" (str).
    model : str, optional
        Override the LLM model name (defaults to settings.OLLAMA_MODEL,
        typically "llama3.2:latest").
    on_stage_done : async callable, optional
        If provided, called as ``await on_stage_done(stage_name, insight)``
        after each stage finishes. This enables the API layer to stream
        partial results to the frontend (e.g., via Server-Sent Events)
        instead of waiting for all stages to complete.

    Returns
    -------
    dict
        A structured result with keys:
        - "available" (bool): whether Ollama was reachable
        - "model" (str): the model that was used
        - "insights" (dict): per-stage analysis results keyed by stage name
        - "overall_summary" (str): the final synthesised summary
        - "total_elapsed_ms" (float): wall-clock time for the entire analysis
        - "error" (str, optional): present only if Ollama was unavailable
    """
    # Create an Ollama client, optionally overriding the model.
    client = OllamaClient(model=model)
    # Use monotonic clock for timing — it's immune to system clock changes
    # (e.g., NTP adjustments) and is the correct choice for measuring
    # elapsed durations.
    start = time.monotonic()

    # --- Graceful degradation ---
    # Check if Ollama is running before we do anything else. If it's not,
    # return a helpful error message immediately rather than failing
    # halfway through. This is critical for the UX — the frontend can
    # show a "start Ollama" message instead of a cryptic error.
    if not await client.is_available():
        return {
            "available": False,
            "model": client.model,
            "error": (
                "Ollama is not running. Start it with `ollama serve` and "
                "ensure the model is pulled with `ollama pull llama3.2:latest`."
            ),
            "insights": {},
            "overall_summary": "",
            "total_elapsed_ms": 0,
        }

    # Extract the key pieces of the trace we need for analysis.
    postcode = trace.get("postcode", "unknown")
    events = trace.get("events", [])
    # stage_summary is a pre-computed list of {name, duration_ms, summary}
    # dicts — used for the overall summary prompt so the LLM doesn't have
    # to re-read every event.
    stage_summaries = trace.get("stage_summary", [])
    overall_rating = trace.get("overall_rating") or None

    # Edge case: if the trace has no events (e.g., the pipeline was
    # interrupted before it started), return early with a clean result.
    if not events:
        return {
            "available": True,
            "model": client.model,
            "insights": {},
            "overall_summary": "No events to analyse.",
            "total_elapsed_ms": 0,
        }

    # --- Group and compress events ---
    # First, split the flat event list into per-stage groups. Then we'll
    # compress each group into a compact text block for the LLM.
    groups = group_events_by_stage(events)
    system = build_system_prompt()

    # --- Per-stage LLM analysis ---
    # We analyse stages sequentially (one at a time) rather than in
    # parallel. This is intentional for two reasons:
    #   1. Ollama runs on a single GPU — sending multiple requests in
    #      parallel just creates a queue inside Ollama, leading to longer
    #      total wait times and potential timeouts.
    #   2. Sequential execution enables streaming — we can call
    #      on_stage_done after each stage completes, so the frontend can
    #      display results incrementally rather than waiting for all
    #      stages to finish (which could take several minutes on CPU).
    insights: dict[str, dict[str, Any]] = {}
    for stage_name, stage_events in groups.items():
        # Skip "_global" events — these are pipeline-level events (like
        # total start/end) that don't belong to any specific stage.
        if stage_name == "_global":
            continue

        # Compress this stage's events into a compact text block.
        compressed = compress_stage_events(stage_name, stage_events)

        if not compressed.strip():
            # If compression produced nothing (empty stage), skip the LLM
            # call entirely — no point sending an empty prompt.
            insight = {"analysis": "", "elapsed_ms": 0}
        else:
            # Build the prompt, send it to Ollama, and time the response.
            prompt = build_stage_prompt(stage_name, compressed, postcode)
            t0 = time.monotonic()
            analysis = await client.generate(prompt, system=system)
            elapsed = round((time.monotonic() - t0) * 1000, 1)
            insight = {
                # If the LLM returned empty text (e.g., due to an error
                # mid-generation), provide a fallback message.
                "analysis": analysis.strip() or "Analysis unavailable for this stage.",
                "elapsed_ms": elapsed,
            }

        insights[stage_name] = insight

        # Notify the caller that this stage is done. This is how the API
        # route can stream partial results to the frontend (e.g., via SSE
        # or WebSocket) so the user sees progress in real time.
        if on_stage_done is not None:
            await on_stage_done(stage_name, insight)

    # --- Overall summary ---
    # After all stages are done, ask the LLM for a high-level summary of
    # the entire pipeline run. This uses the pre-computed stage_summaries
    # (not the full compressed events) for a concise final prompt.
    overall_prompt = build_overall_prompt(postcode, stage_summaries, overall_rating)
    overall_summary = await client.generate(overall_prompt, system=system)

    # Calculate total wall-clock time for the entire analysis (all stages
    # plus the overall summary). This is reported back so the UI can show
    # "Analysis completed in X seconds".
    total_elapsed = round((time.monotonic() - start) * 1000, 1)

    # Return the full structured result. The API route will serialise this
    # to JSON and send it to the frontend.
    return {
        "available": True,
        "model": client.model,
        "insights": insights,
        "overall_summary": overall_summary.strip() or "Summary unavailable.",
        "total_elapsed_ms": total_elapsed,
    }
