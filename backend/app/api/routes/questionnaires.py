"""Customer questionnaire endpoints.

Questionnaires are auto-generated from route/assessment data and shared
with customers via a unique token URL (no login required to submit).
"""

# =============================================================================
# BIG PICTURE
# =============================================================================
# This module provides the FastAPI route handlers for customer questionnaires
# in a UK removal-company vehicle-access assessment tool.
#
# WHAT QUESTIONNAIRES DO:
#   When a removal company plans a route to a customer's property, this system
#   can auto-generate a questionnaire asking the customer about on-site access
#   conditions (parking, road width, floor level, nearby obstacles, etc.).
#   Answers help the crew prepare for the move and avoid surprises on the day.
#
# TWO AUDIENCES, TWO SETS OF ENDPOINTS:
#   1. Authenticated (removal company staff):
#      - POST /questionnaires/          -- create a new questionnaire
#      - GET  /questionnaires/          -- list all their questionnaires
#      - GET  /questionnaires/{id}      -- view a single questionnaire's full details
#
#   2. Public (customer, no login needed):
#      - GET  /questionnaires/public/{token}         -- view & fill out the form
#      - POST /questionnaires/public/{token}/submit  -- submit answers
#
#   The split allows the company to email a link containing the token to the
#   customer; the customer clicks through, fills it in, and submits -- all
#   without needing an account.
#
# DATA FLOW:
#   1. Staff creates a questionnaire, optionally linking it to a Route or
#      Assessment.  If a Route is linked, certain data (waypoints, distance,
#      duration, overall rating) is extracted and stored as "prefilled" JSON
#      so the questionnaire can pre-populate answers the system already knows.
#   2. A cryptographically random token is generated for public access.
#   3. The customer opens the public URL, sees dynamically generated questions
#      (see _generate_questions), and submits their responses.
#   4. Staff can then view the submitted responses on the detail endpoint.
#
# QUESTION GENERATION:
#   _generate_questions() builds the list of questions shown to the customer.
#   Currently it returns a static list, but the function signature accepts the
#   questionnaire object so that future logic can conditionally add/remove
#   questions based on assessment results (e.g., ask about steep hills only
#   when the route gradient was flagged as marginal).
# =============================================================================

import json
import logging
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

# CurrentUser: a dependency that resolves to the authenticated User model
#   instance (via JWT).  Endpoints that include this parameter require a
#   valid auth token.
# SessionDep: a dependency that provides a SQLModel Session, scoped to the
#   request lifetime, for database access.
from app.api.deps import CurrentUser, SessionDep

# CRUD helpers -- thin wrappers around SQLModel queries that keep database
# logic out of this route module.
from app.crud import (
    create_questionnaire,
    get_questionnaire,
    get_questionnaire_by_token,
    get_route,
    list_questionnaires,
    submit_questionnaire_response,
)

logger = logging.getLogger(__name__)

# All routes in this module are grouped under /questionnaires and tagged
# for OpenAPI documentation grouping.
router = APIRouter(prefix="/questionnaires", tags=["questionnaires"])


# ---------------------------------------------------------------------------
# Request body schemas
# ---------------------------------------------------------------------------

class CreateQuestionnaireRequest(BaseModel):
    """Schema for the POST /questionnaires/ request body.

    Every field is optional because the minimal valid questionnaire only
    needs the owner (derived from the auth token).  Linking a route or
    assessment enables pre-filling; customer contact details are stored for
    the company's reference and for sending the questionnaire link.
    """

    # Optional FK to a Route -- if provided, the route's waypoints, distance,
    # duration, and overall rating are extracted and stored as prefilled data.
    route_id: uuid.UUID | None = None

    # Optional FK to an Assessment -- stored for cross-referencing but not
    # currently used for pre-filling (future enhancement).
    assessment_id: uuid.UUID | None = None

    # Customer contact details -- purely informational for the company.
    # Not used for authentication since the public link is token-based.
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None

    # UK postcodes for pickup and destination -- useful for display on the
    # questionnaire form so the customer can confirm the correct move.
    pickup_postcode: str | None = None
    destination_postcode: str | None = None


class SubmitQuestionnaireRequest(BaseModel):
    """Schema for the POST /public/{token}/submit request body.

    `responses` is a free-form dict keyed by question ID (e.g.
    {"parking_available": "Yes - driveway", "floor_level": "2nd floor"}).
    Validation of individual answer values is intentionally loose here --
    the frontend enforces question constraints, and the backend stores
    whatever the customer submits.
    """

    responses: dict[str, Any]


# ===========================================================================
# Authenticated endpoints (require JWT via CurrentUser dependency)
# ===========================================================================


@router.post("/")
def create_new_questionnaire(
    body: CreateQuestionnaireRequest,
    session: SessionDep,
    current_user: CurrentUser,  # Ensures only logged-in staff can create
) -> Any:
    """Create a new questionnaire (auto-generated with pre-filled data)."""

    # Generate a cryptographically secure URL-safe token (43 characters).
    # This token becomes the customer's "password" to access the form --
    # it must be unguessable to prevent unauthorised access.
    token = secrets.token_urlsafe(32)

    # ---- Pre-fill from route data if available ----
    # When the questionnaire is linked to a route, we extract key route
    # metrics so the customer form can show context ("Your move covers
    # 12 km and takes ~25 minutes") and so future question logic can
    # adapt based on route characteristics.
    prefilled: dict[str, Any] = {}
    if body.route_id:
        route = get_route(session=session, route_id=body.route_id)
        # Only use the route if it exists AND belongs to the current user.
        # This prevents one user from referencing another user's route data.
        if route and route.owner_id == current_user.id:
            # waypoints_json is stored as a JSON string on the Route model;
            # parse it so we store structured data in the prefilled dict.
            waypoints = json.loads(route.waypoints_json) if route.waypoints_json else []
            prefilled["waypoints"] = waypoints
            # Distance in metres and duration in seconds -- raw numeric
            # values that the frontend can format for display.
            prefilled["total_distance_m"] = route.total_distance_m
            prefilled["total_duration_s"] = route.total_duration_s
            # overall_rating is a textual grade (e.g. "good", "marginal",
            # "unsuitable") summarising the route's vehicle-access quality.
            prefilled["overall_rating"] = route.overall_rating

    # Persist the questionnaire to the database via the CRUD helper.
    # prefilled_json is serialised here because the model stores it as a
    # JSON string column (not a native JSONB column).
    q = create_questionnaire(
        session=session,
        owner_id=current_user.id,
        token=token,
        route_id=body.route_id,
        assessment_id=body.assessment_id,
        customer_name=body.customer_name,
        customer_email=body.customer_email,
        customer_phone=body.customer_phone,
        pickup_postcode=body.pickup_postcode,
        destination_postcode=body.destination_postcode,
        # Only serialise if there is prefilled data; otherwise store NULL
        # to distinguish "no route linked" from "route linked but empty".
        prefilled_json=json.dumps(prefilled) if prefilled else None,
    )

    # Return the essential fields the frontend needs to display the new
    # questionnaire and construct the shareable customer link.
    return {
        "id": str(q.id),
        "token": q.token,          # Included so the UI can build the public URL
        "status": q.status,        # Will be "pending" for a freshly created record
        "created_at": q.created_at,
    }


@router.get("/")
def list_user_questionnaires(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,       # Pagination offset -- how many records to skip
    limit: int = 100,    # Pagination page size -- max records to return
) -> Any:
    """List questionnaires created by the current user."""

    # The CRUD helper returns a tuple of (items, total_count) so the
    # frontend can render pagination controls even though it may only
    # receive a subset of records.
    items, total = list_questionnaires(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
    )

    # Transform each ORM object into a plain dict for the JSON response.
    # We expose a summary view here (no prefilled/responses data) to keep
    # the list endpoint lightweight.
    return {
        "data": [
            {
                "id": str(q.id),
                "token": q.token,
                "customer_name": q.customer_name,
                "customer_email": q.customer_email,
                "pickup_postcode": q.pickup_postcode,
                "destination_postcode": q.destination_postcode,
                "status": q.status,             # "pending" or "submitted"
                "submitted_at": q.submitted_at, # None until customer submits
                "created_at": q.created_at,
            }
            for q in items
        ],
        "count": total,  # Total matching records (ignoring skip/limit)
    }


@router.get("/{questionnaire_id}")
def get_questionnaire_detail(
    session: SessionDep,
    current_user: CurrentUser,
    questionnaire_id: uuid.UUID,  # Path parameter -- the questionnaire's PK
) -> Any:
    """Get questionnaire detail (owner only)."""

    q = get_questionnaire(session=session, questionnaire_id=questionnaire_id)

    # Two failure cases collapsed into one 404:
    #   1. Questionnaire does not exist at all.
    #   2. Questionnaire exists but belongs to a different user.
    # Returning 404 for both avoids leaking the existence of other users'
    # questionnaires (a common security practice).
    if not q or q.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

    # Full detail view -- includes prefilled data and customer responses
    # (both stored as JSON strings and deserialised here for convenience).
    return {
        "id": str(q.id),
        "token": q.token,
        "route_id": str(q.route_id) if q.route_id else None,
        "assessment_id": str(q.assessment_id) if q.assessment_id else None,
        "customer_name": q.customer_name,
        "customer_email": q.customer_email,
        "customer_phone": q.customer_phone,
        "pickup_postcode": q.pickup_postcode,
        "destination_postcode": q.destination_postcode,
        # Deserialise JSON strings back into dicts/lists so the API consumer
        # receives structured data rather than escaped JSON-in-JSON.
        "prefilled": json.loads(q.prefilled_json) if q.prefilled_json else None,
        "responses": json.loads(q.responses_json) if q.responses_json else None,
        "status": q.status,
        "submitted_at": q.submitted_at,
        "created_at": q.created_at,
    }


# ===========================================================================
# Public endpoints (no auth required) -- accessed by the customer via a
# unique token URL.  These handlers do NOT include CurrentUser in their
# signature, so FastAPI will not enforce JWT authentication.
# ===========================================================================


@router.get("/public/{token}")
def get_public_questionnaire(
    session: SessionDep,
    token: str,  # The URL-safe token that identifies this questionnaire
) -> Any:
    """Get questionnaire for public submission (no auth required).

    Customers use this to view and fill out the form.
    """

    # Look up the questionnaire by its unique token rather than by PK.
    # This is the only identifier the customer has.
    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

    # The public view intentionally omits sensitive fields (token, owner info,
    # route_id, assessment_id, phone) -- the customer only needs to see enough
    # context to confirm it is their move and to answer the questions.
    return {
        "id": str(q.id),
        "customer_name": q.customer_name,
        "pickup_postcode": q.pickup_postcode,
        "destination_postcode": q.destination_postcode,
        # Prefilled data lets the frontend display route context
        # (e.g. "Your move is 12 km, estimated 25 minutes").
        "prefilled": json.loads(q.prefilled_json) if q.prefilled_json else None,
        # If the customer has already partially filled in the form (e.g. they
        # navigated away and came back), their previous responses are returned
        # so the frontend can restore them.
        "responses": json.loads(q.responses_json) if q.responses_json else None,
        "status": q.status,
        # Dynamically generate the question list.  Passing the questionnaire
        # object allows future logic to tailor questions based on route/
        # assessment data (e.g. skip "lift available?" for houses).
        "questions": _generate_questions(q),
    }


@router.post("/public/{token}/submit")
def submit_public_questionnaire(
    session: SessionDep,
    token: str,                         # Identifies the questionnaire
    body: SubmitQuestionnaireRequest,    # Customer's answers
) -> Any:
    """Submit customer responses to a questionnaire (no auth required)."""

    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

    # Prevent double-submission.  Once a questionnaire has been submitted,
    # the customer cannot overwrite their answers.  This avoids accidental
    # re-submissions and ensures the company reviews a stable snapshot.
    if q.status == "submitted":
        raise HTTPException(status_code=400, detail="Questionnaire already submitted")

    # Persist the customer's responses and flip the status to "submitted".
    # The CRUD helper also records submitted_at for audit purposes.
    updated = submit_questionnaire_response(
        session=session,
        token=token,
        # Serialise the responses dict to a JSON string because the model
        # column is a plain text/varchar column, not native JSONB.
        responses_json=json.dumps(body.responses),
    )

    # Defensive check -- should not happen in practice because we already
    # validated the token above, but guards against race conditions.
    if not updated:
        raise HTTPException(status_code=500, detail="Failed to submit questionnaire")

    return {"message": "Questionnaire submitted successfully", "status": updated.status}


# ===========================================================================
# Internal helpers
# ===========================================================================


def _generate_questions(q: Any) -> list[dict[str, Any]]:
    """Generate the question list for a questionnaire.

    Questions are customised based on pre-filled assessment data.

    WHY THIS IS A FUNCTION (not a constant):
        Although the current implementation returns a static list, it accepts
        the questionnaire object ``q`` so that future logic can inspect
        ``q.prefilled_json`` and conditionally include/exclude questions.
        For example:
        - If the route's overall_rating is "marginal" due to gradient, add
          a question about steep hills.
        - If the property type is already known from assessment data, skip
          the "property type" question or pre-select the answer.

    Each question dict has:
        - id:       Unique string key used as the key in the responses dict.
        - text:     Human-readable question shown to the customer.
        - type:     Input type -- "select" (single choice dropdown),
                    "multiselect" (checkboxes), "textarea" (free text),
                    "boolean" (yes/no), or "number" (numeric input).
        - options:  (For select/multiselect) List of allowed answer strings.
        - required: Whether the customer must answer before submitting.
    """

    questions = [
        # ---- Property details ----
        # These first three questions establish the physical characteristics
        # of the property, which affect what equipment and crew size the
        # removal company needs.
        {
            "id": "property_type",
            "text": "What type of property are you moving from?",
            "type": "select",
            "options": ["House", "Flat", "Bungalow", "Office", "Storage Unit", "Other"],
            "required": True,
        },
        {
            # Floor level matters because upper floors require stair carries
            # (slower, more labour) unless a lift is available.
            "id": "floor_level",
            "text": "What floor is the property on?",
            "type": "select",
            "options": ["Ground floor", "1st floor", "2nd floor", "3rd floor+", "Basement", "N/A"],
            "required": True,
        },
        {
            # Paired with floor_level -- a lift on a 3rd-floor flat dramatically
            # changes the logistics compared to a walk-up.
            "id": "lift_available",
            "text": "Is there a lift available?",
            "type": "select",
            "options": ["Yes", "No", "N/A (ground floor)"],
            "required": True,
        },

        # ---- Vehicle access & parking ----
        # These questions address whether the removal van can park close
        # enough to the property for efficient loading/unloading.
        {
            # Parking type affects whether the company needs to reserve a bay
            # or apply for a parking suspension from the local council.
            "id": "parking_available",
            "text": "Is there parking available directly outside the property?",
            "type": "select",
            "options": ["Yes - driveway", "Yes - on-street", "Limited", "No - need to carry"],
            "required": True,
        },
        {
            # Longer carry distances increase move time and physical strain.
            # Distances over 30 m may require additional crew or equipment
            # such as a porters' trolley.
            "id": "carry_distance",
            "text": "Approximate carry distance from vehicle to front door (metres)?",
            "type": "select",
            "options": ["0-5m", "5-15m", "15-30m", "30-50m", "50m+"],
            "required": True,
        },

        # ---- Restrictions & special circumstances ----
        # These questions capture obstacles that are hard to detect from
        # route data alone and require the customer's on-the-ground knowledge.
        {
            # Multiselect because multiple restrictions often apply at once
            # (e.g. narrow hallways AND parking permits needed).
            "id": "access_restrictions",
            "text": "Are there any access restrictions we should know about?",
            "type": "multiselect",
            "options": [
                "Narrow hallways",
                "Tight staircase",
                "Low doorframes",
                "Gate/security access",
                "Parking restrictions/permits needed",
                "Time restrictions (e.g. no deliveries before 9am)",
                "None",
            ],
            "required": True,
        },
        {
            # Heavy or oversized items need special handling, extra crew, or
            # specialist equipment (piano trolley, stair climber, crane).
            # Knowing this in advance lets the company quote accurately.
            "id": "large_items",
            "text": "Do you have any large or heavy items?",
            "type": "multiselect",
            "options": [
                "Piano/grand piano",
                "Pool table",
                "Hot tub",
                "Safe (heavy)",
                "Gym equipment",
                "None of the above",
            ],
            "required": True,
        },

        # ---- Free-text catch-all ----
        {
            # Open-ended field for anything not covered by the structured
            # questions above (e.g. "The driveway has a steep slope" or
            # "Please ring the bell marked 'Flat B'").
            "id": "special_requirements",
            "text": "Any special requirements or notes for the crew?",
            "type": "textarea",
            "required": False,  # Optional so the customer is not blocked
        },
    ]
    return questions
