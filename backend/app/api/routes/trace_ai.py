# ==========================================================================
# BIG PICTURE
# ==========================================================================
#
# This module defines two FastAPI endpoints that let the frontend request
# AI-powered explanations of a pipeline trace using a local Ollama LLM.
#
# WHAT IS A "TRACE"?
#   When the Digital Surveyor pipeline assesses vehicle access to a UK
#   postcode, it records every significant event — API calls, geocoding
#   results, road-width measurements, gradient calculations, scoring
#   decisions, warnings, and errors — into a structured log called a
#   "trace". Think of it as a flight recorder for the assessment pipeline.
#
# WHAT DO THESE ENDPOINTS DO?
#   They take that raw trace and feed it to a locally-running LLM (via
#   Ollama) to produce plain-English explanations of each pipeline stage.
#   The pipeline has ~7 stages (geocoding, road geometry, width analysis,
#   gradient, turning circles, scoring, etc.), and the LLM explains what
#   each stage did, why it matters, and what the data means.
#
# TWO ENDPOINTS — SAME ANALYSIS, DIFFERENT DELIVERY:
#   1. POST /trace/ai-insights (JSON)
#      Runs the full analysis synchronously and returns all insights in a
#      single JSON response. Simple but slow — the user sees nothing until
#      every stage has been analysed, which can take 1-5 minutes on CPU.
#
#   2. POST /trace/ai-insights/stream (SSE)
#      Returns a Server-Sent Events stream. Each stage's insight is pushed
#      to the frontend the moment it completes, so the user sees incremental
#      progress. The frontend trace viewer subscribes to this stream and
#      populates stage-by-stage as results arrive.
#
# WHY SSE (SERVER-SENT EVENTS)?
#   LLM inference on a local machine is slow — each stage can take 10-60
#   seconds. Without streaming, the user stares at a spinner for minutes.
#   SSE lets us push partial results over a single HTTP connection as they
#   become available, giving the UI a "loading stage by stage" feel.
#
# WHY TWO ENDPOINTS?
#   The JSON endpoint is simpler for testing, curl-based debugging, and
#   backwards compatibility. The SSE endpoint is what the production
#   frontend actually uses for a responsive experience.
#
# ARCHITECTURE:
#   Request → This route module → trace_ai service → OllamaClient → Ollama
#
#   This module handles HTTP concerns (request parsing, SSE framing,
#   keepalive, client disconnect detection). The actual trace analysis
#   logic lives in app.services.trace_ai (event compression, prompt
#   building, LLM calls).
#
# ==========================================================================

"""API endpoints for Ollama-powered trace analysis.

Provides both a standard JSON endpoint and a Server-Sent Events (SSE)
streaming endpoint so the frontend can show insights as each stage
completes rather than waiting for the full analysis to finish.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

# analyse_trace: the main analysis orchestrator in the service layer.
#   It groups trace events by stage, compresses them, sends each to the LLM,
#   and returns a dict with per-stage insights + overall summary.
# OllamaClient: a thin async wrapper around Ollama's REST API.
#   Used here in the SSE endpoint to do a quick availability check before
#   starting the full (potentially multi-minute) analysis.
from app.services.trace_ai import analyse_trace, OllamaClient

# Create a sub-router for all trace-related endpoints.
# prefix="/trace" means these endpoints live under /api/v1/trace/...
# tags=["trace"] groups them in the auto-generated OpenAPI/Swagger docs.
router = APIRouter(prefix="/trace", tags=["trace"])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------
# These Pydantic models define the JSON shape of requests and responses.
# FastAPI uses them for automatic validation (rejecting malformed requests),
# serialisation (converting Python dicts to JSON), and documentation
# (generating OpenAPI schemas for the Swagger UI).


# The request body sent by the frontend when requesting AI analysis.
#
# Fields:
#   trace: The full pipeline trace dict, containing "events" (list of
#          event dicts), "postcode" (str), "stage_summary" (list), and
#          optionally "overall_rating" (str).
#   model: Optional LLM model override. Defaults to the model configured
#          in app settings (typically "llama3.2:latest"). Lets the frontend
#          offer a model picker in the future without backend changes.
class TraceInsightRequest(BaseModel):
    trace: dict[str, Any]
    model: str | None = None


# A single stage's AI-generated analysis result.
#
# Fields:
#   analysis: The plain-English explanation produced by the LLM (3-5
#             sentences covering what the stage did, why, how, and what
#             the data means).
#   elapsed_ms: How long the LLM took to generate this analysis, in
#               milliseconds. Displayed in the frontend so users can
#               see which stages are slow to analyse.
class StageInsight(BaseModel):
    analysis: str
    elapsed_ms: float


# The full JSON response returned by the non-streaming endpoint.
#
# Fields:
#   available: Whether Ollama was reachable. If False, the "error" field
#              explains why and the "insights" dict will be empty.
#   model: The LLM model that was used (e.g., "llama3.2:latest").
#   insights: Dict mapping stage names (e.g., "geocoding", "scoring") to
#             their StageInsight results.
#   overall_summary: A 2-3 sentence high-level summary of the entire
#                    pipeline run, synthesised by the LLM after all
#                    per-stage analyses are done.
#   total_elapsed_ms: Wall-clock time for the entire analysis (all stages
#                     plus the overall summary), in milliseconds.
#   error: Present only when available=False. Contains a user-friendly
#          message explaining how to start Ollama.
class TraceInsightResponse(BaseModel):
    available: bool
    model: str = ""
    insights: dict[str, StageInsight] = {}
    overall_summary: str = ""
    total_elapsed_ms: float = 0
    error: str | None = None


# ---------------------------------------------------------------------------
# Standard JSON endpoint (kept for backwards compat / tests)
# ---------------------------------------------------------------------------


@router.post("/ai-insights", response_model=TraceInsightResponse)
async def get_trace_insights(body: TraceInsightRequest) -> TraceInsightResponse:
    """Analyse a pipeline trace using a local Ollama LLM.

    Returns per-stage AI insights and an overall summary.  If Ollama is not
    running the response will have ``available=false`` with a helpful error
    message rather than a server error.
    """
    # Delegate all analysis logic to the service layer.
    # analyse_trace handles: availability check, event grouping/compression,
    # per-stage LLM calls, and overall summary generation.
    # It returns a plain dict that maps 1:1 to TraceInsightResponse fields.
    result = await analyse_trace(body.trace, model=body.model)

    # Unpack the result dict into the Pydantic response model.
    # FastAPI will serialise this to JSON and set Content-Type automatically.
    return TraceInsightResponse(**result)


# ---------------------------------------------------------------------------
# SSE streaming endpoint — insights arrive one stage at a time
# ---------------------------------------------------------------------------


@router.post("/ai-insights/stream")
async def stream_trace_insights(body: TraceInsightRequest, request: Request) -> StreamingResponse:
    """Stream AI insights via Server-Sent Events.

    Each stage insight is sent as an SSE ``stage`` event as soon as it
    completes.  A final ``done`` event carries the overall summary and
    totals.  If Ollama is unavailable a single ``error`` event is sent.

    SSE event types:
    - ``stage``  — ``{stage, analysis, elapsed_ms}``
    - ``done``   — ``{overall_summary, total_elapsed_ms, model}``
    - ``error``  — ``{error, model}``
    """

    # event_stream is an async generator that yields SSE-formatted strings.
    # FastAPI's StreamingResponse will iterate over it, sending each yielded
    # string to the client as part of the HTTP response body. The connection
    # stays open until the generator returns or the client disconnects.
    async def event_stream():
        # --- Quick availability check ---
        # Before starting the (potentially multi-minute) analysis, check if
        # Ollama is even running. If it's not, send a single "error" SSE
        # event and close the stream immediately. This gives the user instant
        # feedback rather than making them wait for a timeout.
        client = OllamaClient(model=body.model)
        if not await client.is_available():
            # Format the error as an SSE "error" event.
            # SSE format: "event: <type>\ndata: <json>\n\n"
            # The double newline at the end marks the end of this event.
            data = json.dumps({
                "error": (
                    "Ollama is not running. Start it with `ollama serve` and "
                    "ensure the model is pulled with `ollama pull llama3.2:latest`."
                ),
                "model": client.model,
            })
            yield f"event: error\ndata: {data}\n\n"
            return  # Close the SSE stream — nothing more to send.

        # --- Set up the producer-consumer pipeline ---
        # We use an asyncio.Queue to decouple the analysis (producer) from
        # the SSE stream (consumer). The analysis runs as a background task,
        # pushing stage results into the queue. The event_stream generator
        # pulls from the queue and yields SSE events.
        #
        # Why a queue instead of direct yielding? Because analyse_trace is
        # a single async function that runs all stages sequentially. We can't
        # yield from inside it. The queue bridges the gap: analyse_trace
        # pushes partial results via the on_stage_done callback, and this
        # generator pulls them out and formats them as SSE events.
        #
        # The None sentinel signals "analysis complete, no more items".
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        # on_stage_done is a callback that analyse_trace calls after each
        # stage's LLM analysis completes. It receives the stage name and
        # the insight dict ({analysis, elapsed_ms}). We push these into the
        # queue so the SSE generator can pick them up.
        async def on_stage_done(stage_name: str, insight: dict[str, Any]) -> None:
            await queue.put({"stage": stage_name, **insight})

        # result_holder is a mutable dict that the background task fills in
        # with the final analysis result (overall_summary, total_elapsed_ms,
        # model). We use a dict (rather than a return value) because
        # asyncio.create_task doesn't directly expose the return value — we
        # need to share data between the task and the generator.
        result_holder: dict[str, Any] = {}

        # run_analysis wraps the analyse_trace call as a background task.
        # When it finishes, it stores the full result and pushes a None
        # sentinel into the queue to signal "all done".
        async def run_analysis():
            result = await analyse_trace(
                body.trace, model=body.model, on_stage_done=on_stage_done,
            )
            # Store the result so the event_stream generator can read it
            # after receiving the sentinel.
            result_holder.update(result)
            await queue.put(None)  # sentinel — tells the consumer to stop

        # Launch the analysis as a background task so it runs concurrently
        # with the SSE event loop below. Without this, we'd have to finish
        # the entire analysis before sending any SSE events.
        task = asyncio.create_task(run_analysis())

        try:
            # --- Main SSE event loop ---
            # Pull items from the queue and yield them as SSE events.
            # This loop runs until we receive the None sentinel (all stages
            # done) or until the client disconnects.
            while True:
                # Check if the frontend closed the connection (e.g., user
                # navigated away or closed the trace viewer). If so, cancel
                # the background analysis task to avoid wasting LLM compute
                # on results nobody will see.
                if await request.is_disconnected():
                    task.cancel()
                    return
                try:
                    # Wait up to 1 second for the next item from the queue.
                    # The 1-second timeout serves two purposes:
                    #   1. It lets us periodically check for client disconnect
                    #      (the loop restarts and hits is_disconnected above).
                    #   2. It lets us send keepalive comments to prevent
                    #      reverse proxies (nginx, Cloudflare) from closing
                    #      the connection due to inactivity.
                    item = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    # No item arrived in 1 second — the LLM is still working
                    # on the current stage. Send an SSE comment (lines starting
                    # with ":" are ignored by EventSource clients) to keep the
                    # connection alive. Without this, nginx's default
                    # proxy_read_timeout (60s) would kill the connection during
                    # long LLM inference.
                    yield ": keepalive\n\n"
                    continue

                if item is None:
                    # --- Sentinel received: analysis complete ---
                    # All stages have been processed and the overall summary
                    # has been generated. Send a "done" SSE event with the
                    # final summary data, then close the stream.
                    data = json.dumps({
                        "overall_summary": result_holder.get("overall_summary", ""),
                        "total_elapsed_ms": result_holder.get("total_elapsed_ms", 0),
                        "model": result_holder.get("model", ""),
                    })
                    yield f"event: done\ndata: {data}\n\n"
                    return  # Close the SSE stream gracefully.
                else:
                    # --- Stage result received ---
                    # A single stage's analysis has completed. Send it as a
                    # "stage" SSE event. The frontend will parse this and
                    # immediately render the insight for that stage, giving
                    # the user incremental progress.
                    # item contains: {stage, analysis, elapsed_ms}
                    data = json.dumps(item)
                    yield f"event: stage\ndata: {data}\n\n"
        except asyncio.CancelledError:
            # The generator itself was cancelled (e.g., the ASGI server is
            # shutting down). Clean up by cancelling the background task.
            task.cancel()

    # Return a StreamingResponse that iterates over the event_stream generator.
    # media_type="text/event-stream" tells the browser this is an SSE stream
    # (the EventSource API requires this Content-Type).
    #
    # Headers:
    #   Cache-Control: no-cache — Prevents any intermediate proxy or browser
    #       from caching the SSE stream. Each request must reach the server.
    #   X-Accel-Buffering: no — Tells nginx to disable response buffering for
    #       this endpoint. Without this, nginx would buffer the entire response
    #       before forwarding it to the client, defeating the purpose of SSE
    #       streaming. This header is specific to nginx (other proxies ignore it).
    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
