"""Tests for route planning API endpoints."""

import uuid
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings


class TestPlanRoute:
    def test_requires_auth(self, client: TestClient) -> None:
        response = client.post(
            f"{settings.API_V1_STR}/routes/plan",
            json={
                "pickup_postcode": "BN1 8YJ",
                "destination_postcode": "RH12 3PQ",
            },
        )
        assert response.status_code == 401

    def test_invalid_pickup_postcode(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        response = client.post(
            f"{settings.API_V1_STR}/routes/plan",
            headers=normal_user_token_headers,
            json={
                "pickup_postcode": "INVALID",
                "destination_postcode": "RH12 3PQ",
            },
        )
        assert response.status_code == 422  # Pydantic validation

    def test_invalid_destination_postcode(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        response = client.post(
            f"{settings.API_V1_STR}/routes/plan",
            headers=normal_user_token_headers,
            json={
                "pickup_postcode": "BN1 8YJ",
                "destination_postcode": "NOT_A_POSTCODE",
            },
        )
        assert response.status_code == 422

    def test_missing_fields(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        response = client.post(
            f"{settings.API_V1_STR}/routes/plan",
            headers=normal_user_token_headers,
            json={},
        )
        assert response.status_code == 422


class TestListRoutes:
    def test_requires_auth(self, client: TestClient) -> None:
        response = client.get(f"{settings.API_V1_STR}/routes/")
        assert response.status_code == 401

    def test_authenticated_returns_list(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        response = client.get(
            f"{settings.API_V1_STR}/routes/",
            headers=normal_user_token_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert "data" in data
        assert "count" in data


class TestGetRouteDetail:
    def test_requires_auth(self, client: TestClient) -> None:
        fake_id = str(uuid.uuid4())
        response = client.get(f"{settings.API_V1_STR}/routes/{fake_id}")
        assert response.status_code == 401

    def test_not_found(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        fake_id = str(uuid.uuid4())
        response = client.get(
            f"{settings.API_V1_STR}/routes/{fake_id}",
            headers=normal_user_token_headers,
        )
        assert response.status_code == 404


class TestDeleteRoute:
    def test_requires_auth(self, client: TestClient) -> None:
        fake_id = str(uuid.uuid4())
        response = client.delete(f"{settings.API_V1_STR}/routes/{fake_id}")
        assert response.status_code == 401

    def test_not_found(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ) -> None:
        fake_id = str(uuid.uuid4())
        response = client.delete(
            f"{settings.API_V1_STR}/routes/{fake_id}",
            headers=normal_user_token_headers,
        )
        assert response.status_code == 404
