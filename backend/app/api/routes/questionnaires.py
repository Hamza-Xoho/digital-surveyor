"""Customer questionnaire endpoints.

Questionnaires are auto-generated from route/assessment data and shared
with customers via a unique token URL (no login required to submit).
"""

import json
import logging
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import CurrentUser, SessionDep
from app.crud import (
    create_questionnaire,
    get_questionnaire,
    get_questionnaire_by_token,
    get_route,
    list_questionnaires,
    submit_questionnaire_response,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/questionnaires", tags=["questionnaires"])


class CreateQuestionnaireRequest(BaseModel):
    route_id: uuid.UUID | None = None
    assessment_id: uuid.UUID | None = None
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    pickup_postcode: str | None = None
    destination_postcode: str | None = None


class SubmitQuestionnaireRequest(BaseModel):
    responses: dict[str, Any]


@router.post("/")
def create_new_questionnaire(
    body: CreateQuestionnaireRequest,
    session: SessionDep,
    current_user: CurrentUser,
) -> Any:
    """Create a new questionnaire (auto-generated with pre-filled data)."""
    token = secrets.token_urlsafe(32)

    # Pre-fill from route data if available
    prefilled: dict[str, Any] = {}
    if body.route_id:
        route = get_route(session=session, route_id=body.route_id)
        if route and route.owner_id == current_user.id:
            waypoints = json.loads(route.waypoints_json) if route.waypoints_json else []
            prefilled["waypoints"] = waypoints
            prefilled["total_distance_m"] = route.total_distance_m
            prefilled["total_duration_s"] = route.total_duration_s
            prefilled["overall_rating"] = route.overall_rating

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
        prefilled_json=json.dumps(prefilled) if prefilled else None,
    )

    return {
        "id": str(q.id),
        "token": q.token,
        "status": q.status,
        "created_at": q.created_at,
    }


@router.get("/")
def list_user_questionnaires(
    session: SessionDep,
    current_user: CurrentUser,
    skip: int = 0,
    limit: int = 100,
) -> Any:
    """List questionnaires created by the current user."""
    items, total = list_questionnaires(
        session=session,
        owner_id=current_user.id,
        skip=skip,
        limit=limit,
    )
    return {
        "data": [
            {
                "id": str(q.id),
                "token": q.token,
                "customer_name": q.customer_name,
                "customer_email": q.customer_email,
                "pickup_postcode": q.pickup_postcode,
                "destination_postcode": q.destination_postcode,
                "status": q.status,
                "submitted_at": q.submitted_at,
                "created_at": q.created_at,
            }
            for q in items
        ],
        "count": total,
    }


@router.get("/{questionnaire_id}")
def get_questionnaire_detail(
    session: SessionDep,
    current_user: CurrentUser,
    questionnaire_id: uuid.UUID,
) -> Any:
    """Get questionnaire detail (owner only)."""
    q = get_questionnaire(session=session, questionnaire_id=questionnaire_id)
    if not q or q.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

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
        "prefilled": json.loads(q.prefilled_json) if q.prefilled_json else None,
        "responses": json.loads(q.responses_json) if q.responses_json else None,
        "status": q.status,
        "submitted_at": q.submitted_at,
        "created_at": q.created_at,
    }


# --- Public endpoints (no auth required) ---


@router.get("/public/{token}")
def get_public_questionnaire(
    session: SessionDep,
    token: str,
) -> Any:
    """Get questionnaire for public submission (no auth required).

    Customers use this to view and fill out the form.
    """
    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

    return {
        "id": str(q.id),
        "customer_name": q.customer_name,
        "pickup_postcode": q.pickup_postcode,
        "destination_postcode": q.destination_postcode,
        "prefilled": json.loads(q.prefilled_json) if q.prefilled_json else None,
        "responses": json.loads(q.responses_json) if q.responses_json else None,
        "status": q.status,
        "questions": _generate_questions(q),
    }


@router.post("/public/{token}/submit")
def submit_public_questionnaire(
    session: SessionDep,
    token: str,
    body: SubmitQuestionnaireRequest,
) -> Any:
    """Submit customer responses to a questionnaire (no auth required)."""
    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        raise HTTPException(status_code=404, detail="Questionnaire not found")

    if q.status == "submitted":
        raise HTTPException(status_code=400, detail="Questionnaire already submitted")

    updated = submit_questionnaire_response(
        session=session,
        token=token,
        responses_json=json.dumps(body.responses),
    )

    if not updated:
        raise HTTPException(status_code=500, detail="Failed to submit questionnaire")

    return {"message": "Questionnaire submitted successfully", "status": updated.status}


def _generate_questions(q: Any) -> list[dict[str, Any]]:
    """Generate the question list for a questionnaire.

    Questions are customised based on pre-filled assessment data.
    """
    questions = [
        {
            "id": "property_type",
            "text": "What type of property are you moving from?",
            "type": "select",
            "options": ["House", "Flat", "Bungalow", "Office", "Storage Unit", "Other"],
            "required": True,
        },
        {
            "id": "floor_level",
            "text": "What floor is the property on?",
            "type": "select",
            "options": ["Ground floor", "1st floor", "2nd floor", "3rd floor+", "Basement", "N/A"],
            "required": True,
        },
        {
            "id": "lift_available",
            "text": "Is there a lift available?",
            "type": "select",
            "options": ["Yes", "No", "N/A (ground floor)"],
            "required": True,
        },
        {
            "id": "parking_available",
            "text": "Is there parking available directly outside the property?",
            "type": "select",
            "options": ["Yes - driveway", "Yes - on-street", "Limited", "No - need to carry"],
            "required": True,
        },
        {
            "id": "carry_distance",
            "text": "Approximate carry distance from vehicle to front door (metres)?",
            "type": "select",
            "options": ["0-5m", "5-15m", "15-30m", "30-50m", "50m+"],
            "required": True,
        },
        {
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
        {
            "id": "special_requirements",
            "text": "Any special requirements or notes for the crew?",
            "type": "textarea",
            "required": False,
        },
    ]
    return questions
