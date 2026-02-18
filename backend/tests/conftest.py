from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, delete

from app.core.config import settings
from app.core.db import engine, init_db
from app.main import app
from app.models import AppSetting, Assessment, Route, RouteConstraint, RouteLeg, SavedLocation, User, VehicleProfile
from tests.utils.user import authentication_token_from_email
from tests.utils.utils import get_superuser_token_headers


@pytest.fixture(scope="session", autouse=True)
def db() -> Generator[Session, None, None]:
    # Ensure all SQLModel tables exist (handles new tables not yet in alembic)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        init_db(session)
        yield session
        session.execute(delete(AppSetting))
        session.execute(delete(RouteConstraint))
        session.execute(delete(RouteLeg))
        session.execute(delete(Route))
        session.execute(delete(SavedLocation))
        session.execute(delete(VehicleProfile))
        session.execute(delete(Assessment))
        session.execute(delete(User))
        session.commit()


@pytest.fixture(scope="module")
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def superuser_token_headers(client: TestClient) -> dict[str, str]:
    return get_superuser_token_headers(client)


@pytest.fixture(scope="module")
def normal_user_token_headers(client: TestClient, db: Session) -> dict[str, str]:
    return authentication_token_from_email(
        client=client, email=settings.EMAIL_TEST_USER, db=db
    )
