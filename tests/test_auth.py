from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.conftest import TEST_ADMIN_PASSWORD, TEST_ADMIN_USERNAME


def test_login_and_me(anon_client):
    response = anon_client.post("/api/v1/auth/login",
                                data={"username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD})
    assert response.status_code == 200
    token = response.json()["access_token"]
    me = anon_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    data = me.json()
    assert data["username"] == TEST_ADMIN_USERNAME and data["role"] == "admin" and data["can_create_projects"]


@pytest.mark.parametrize("username,password", [
    (TEST_ADMIN_USERNAME, "wrong-password"),
    ("someone-else", TEST_ADMIN_PASSWORD),
])
def test_login_rejects_bad_credentials(anon_client, username, password):
    response = anon_client.post("/api/v1/auth/login", data={"username": username, "password": password})
    assert response.status_code == 401


@pytest.mark.parametrize("method,path", [
    ("get", "/api/v1/projects"),
    ("post", "/api/v1/projects"),
    ("get", "/api/v1/agents"),
    ("get", "/api/v1/auth/me"),
])
def test_protected_routes_require_token(anon_client, method, path):
    assert getattr(anon_client, method)(path).status_code == 401


def test_rejects_tampered_and_expired_tokens(anon_client):
    from app.core.config import settings

    forged = jwt.encode({"sub": "admin", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                        "another-secret-that-is-long-enough-000000", algorithm="HS256")
    expired = jwt.encode({"sub": "admin", "exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
                         settings.jwt_secret, algorithm="HS256")
    for token in (forged, expired, "not-a-jwt"):
        response = anon_client.get("/api/v1/projects", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401


def test_startup_refuses_weak_configuration(monkeypatch):
    from app.core import security

    monkeypatch.setattr(security.settings, "jwt_secret", "short")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        security.validate_security_settings()
