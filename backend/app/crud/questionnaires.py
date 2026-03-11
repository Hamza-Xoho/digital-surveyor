# =============================================================================
# Questionnaire CRUD
# =============================================================================

import uuid

from sqlmodel import Session, col, func, select

from app.models import Questionnaire


def create_questionnaire(
    *,
    session: Session,
    owner_id: uuid.UUID,
    token: str,
    route_id: uuid.UUID | None = None,
    assessment_id: uuid.UUID | None = None,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    pickup_postcode: str | None = None,
    destination_postcode: str | None = None,
    prefilled_json: str | None = None,
) -> Questionnaire:
    """Create a new questionnaire."""
    q = Questionnaire(
        owner_id=owner_id,
        token=token,
        route_id=route_id,
        assessment_id=assessment_id,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        pickup_postcode=pickup_postcode,
        destination_postcode=destination_postcode,
        prefilled_json=prefilled_json,
    )
    session.add(q)
    session.commit()
    session.refresh(q)
    return q


def get_questionnaire_by_token(
    *, session: Session, token: str
) -> Questionnaire | None:
    """Fetch a questionnaire by its public access token."""
    stmt = select(Questionnaire).where(Questionnaire.token == token)
    return session.exec(stmt).first()


def get_questionnaire(
    *, session: Session, questionnaire_id: uuid.UUID
) -> Questionnaire | None:
    """Fetch a questionnaire by its primary key."""
    return session.get(Questionnaire, questionnaire_id)


def list_questionnaires(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Questionnaire], int]:
    """List questionnaires for a user.  Returns (items, total_count)."""
    count_stmt = (
        select(func.count())
        .select_from(Questionnaire)
        .where(Questionnaire.owner_id == owner_id)
    )
    total = session.exec(count_stmt).one()
    stmt = (
        select(Questionnaire)
        .where(Questionnaire.owner_id == owner_id)
        .order_by(col(Questionnaire.created_at).desc())
        .offset(skip)
        .limit(limit)
    )
    items = list(session.exec(stmt).all())
    return items, total


def submit_questionnaire_response(
    *,
    session: Session,
    token: str,
    responses_json: str,
) -> Questionnaire | None:
    """Submit customer responses to a questionnaire."""
    from datetime import datetime, timezone

    q = get_questionnaire_by_token(session=session, token=token)
    if not q:
        return None
    q.responses_json = responses_json
    q.status = "submitted"
    q.submitted_at = datetime.now(timezone.utc)
    session.add(q)
    session.commit()
    session.refresh(q)
    return q
