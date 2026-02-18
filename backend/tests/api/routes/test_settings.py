"""Tests for settings endpoints."""

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import settings
from app.models import AppSetting


class TestApiKeyStatus:
    """Test the /api/v1/settings/api-keys endpoint."""

    def test_get_api_keys_as_superuser(
        self, client: TestClient, superuser_token_headers: dict[str, str]
    ):
        resp = client.get(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "os_configured" in data
        assert "here_configured" in data
        assert "mapillary_configured" in data
        assert isinstance(data["os_configured"], bool)

    def test_get_api_keys_as_normal_user(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ):
        resp = client.get(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 403

    def test_get_api_keys_unauthenticated(self, client: TestClient):
        resp = client.get(f"{settings.API_V1_STR}/settings/api-keys")
        assert resp.status_code == 401


class TestApiKeyPersistence:
    """Test that API keys are persisted to the database."""

    def test_update_api_key_persists_to_db(
        self, client: TestClient, superuser_token_headers: dict[str, str], db: Session
    ):
        """PUT /api-keys should write the key to the AppSetting table."""
        resp = client.put(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
            json={"os_api_key": "test-os-key-12345678"},
        )
        assert resp.status_code == 200
        assert resp.json()["os_configured"] is True

        # Verify it's in the database
        row = db.exec(
            select(AppSetting).where(AppSetting.key == "OS_API_KEY")
        ).first()
        assert row is not None
        assert row.value == "test-os-key-12345678"

        # Clean up: restore original and delete DB row
        settings.OS_API_KEY = ""
        db.delete(row)
        db.commit()

    def test_update_multiple_keys(
        self, client: TestClient, superuser_token_headers: dict[str, str], db: Session
    ):
        """Updating multiple keys persists all of them."""
        resp = client.put(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
            json={
                "os_api_key": "os-key-test",
                "here_api_key": "here-key-test",
                "mapillary_token": "mapillary-token-test",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["os_configured"] is True
        assert data["here_configured"] is True
        assert data["mapillary_configured"] is True

        # Verify all three in DB
        for key in ["OS_API_KEY", "HERE_API_KEY", "MAPILLARY_TOKEN"]:
            row = db.exec(
                select(AppSetting).where(AppSetting.key == key)
            ).first()
            assert row is not None

        # Clean up
        settings.OS_API_KEY = ""
        settings.HERE_API_KEY = ""
        settings.MAPILLARY_TOKEN = ""
        for key in ["OS_API_KEY", "HERE_API_KEY", "MAPILLARY_TOKEN"]:
            row = db.exec(
                select(AppSetting).where(AppSetting.key == key)
            ).first()
            if row:
                db.delete(row)
        db.commit()

    def test_remove_api_key_clears_value(
        self, client: TestClient, superuser_token_headers: dict[str, str], db: Session
    ):
        """Setting a key to empty string removes it effectively."""
        # First set a key
        client.put(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
            json={"here_api_key": "here-key-to-remove"},
        )
        assert settings.HERE_API_KEY == "here-key-to-remove"

        # Now clear it
        resp = client.put(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
            json={"here_api_key": ""},
        )
        assert resp.status_code == 200
        assert resp.json()["here_configured"] is False
        assert settings.HERE_API_KEY == ""

        # Clean up DB
        row = db.exec(
            select(AppSetting).where(AppSetting.key == "HERE_API_KEY")
        ).first()
        if row:
            db.delete(row)
        db.commit()

    def test_masked_key_format(
        self, client: TestClient, superuser_token_headers: dict[str, str], db: Session
    ):
        """Keys should be masked in response (first/last 4 chars visible)."""
        client.put(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
            json={"os_api_key": "abcd1234efgh5678"},
        )
        resp = client.get(
            f"{settings.API_V1_STR}/settings/api-keys",
            headers=superuser_token_headers,
        )
        data = resp.json()
        # 16 chars: first 4 + 8 masked + last 4
        assert data["os_api_key"].startswith("abcd")
        assert data["os_api_key"].endswith("5678")
        assert "*" in data["os_api_key"]

        # Clean up
        settings.OS_API_KEY = ""
        row = db.exec(
            select(AppSetting).where(AppSetting.key == "OS_API_KEY")
        ).first()
        if row:
            db.delete(row)
        db.commit()


class TestLoadPersistedSettings:
    """Test the load_persisted_settings() startup function."""

    def test_load_restores_keys_from_db(self, db: Session):
        """Keys saved in AppSetting are loaded into settings on startup."""
        from app.api.routes.settings import load_persisted_settings

        # Insert a key directly into the DB
        db.add(AppSetting(key="OS_API_KEY", value="restored-os-key"))
        db.commit()

        old_value = settings.OS_API_KEY
        try:
            load_persisted_settings()
            assert settings.OS_API_KEY == "restored-os-key"
        finally:
            # Clean up
            settings.OS_API_KEY = old_value
            row = db.exec(
                select(AppSetting).where(AppSetting.key == "OS_API_KEY")
            ).first()
            if row:
                db.delete(row)
            db.commit()

    def test_load_skips_empty_values(self, db: Session):
        """Empty DB values should not overwrite env-based settings."""
        from app.api.routes.settings import load_persisted_settings

        # Insert an empty value
        db.add(AppSetting(key="HERE_API_KEY", value=""))
        db.commit()

        old_value = settings.HERE_API_KEY
        settings.HERE_API_KEY = "env-value"
        try:
            load_persisted_settings()
            # Empty DB value should NOT overwrite the env value
            assert settings.HERE_API_KEY == "env-value"
        finally:
            settings.HERE_API_KEY = old_value
            row = db.exec(
                select(AppSetting).where(AppSetting.key == "HERE_API_KEY")
            ).first()
            if row:
                db.delete(row)
            db.commit()

    def test_load_handles_db_error_gracefully(self):
        """If DB is unavailable, load should not crash."""
        from app.api.routes.settings import load_persisted_settings

        with patch("app.api.routes.settings.engine") as mock_engine:
            mock_engine.connect.side_effect = Exception("DB down")
            # Should not raise — just logs a warning
            load_persisted_settings()


class TestApiQuotas:
    """Test the /api/v1/settings/api-quotas endpoint."""

    def test_get_api_quotas_as_superuser(
        self, client: TestClient, superuser_token_headers: dict[str, str]
    ):
        resp = client.get(
            f"{settings.API_V1_STR}/settings/api-quotas",
            headers=superuser_token_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "here" in data
        assert "os_features" in data
        assert data["here"]["daily_limit"] == 800

    def test_get_api_quotas_as_normal_user(
        self, client: TestClient, normal_user_token_headers: dict[str, str]
    ):
        resp = client.get(
            f"{settings.API_V1_STR}/settings/api-quotas",
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 403
