"""HTTP behavior owned by the framework stack: headers, rate limits, login."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import uuid

import jwt
import pytest

from app.core.config import settings
from app.core.rate_limiter import limiter
from app.core.security import get_password_hash

LOGIN = "/api/v1/auth/login"
CREDENTIALS = {"phone_number": "09001234567", "password": "correct-password"}


@pytest.fixture(autouse=True)
def fresh_limits():
    limiter.reset()
    yield
    limiter.reset()


def test_security_headers_on_responses(anon_client):
    response = anon_client.get("/")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["x-xss-protection"] == "1; mode=block"
    assert (
        response.headers["permissions-policy"]
        == "camera=(), microphone=(), geolocation=()"
    )


def test_login_returns_tokens(anon_client):
    user = SimpleNamespace(
        id=uuid.uuid4(),
        hashed_password=get_password_hash(CREDENTIALS["password"]),
        is_superuser=False,
        is_enabled=True,
        force_password_change=False,
    )
    with (
        patch("app.services.auth_service.admin_user_crud") as users,
        patch("app.services.auth_service.refresh_token_crud") as tokens,
    ):
        users.get_by_phone = AsyncMock(return_value=user)
        users.update_last_login = AsyncMock()
        tokens.create = AsyncMock()
        response = anon_client.post(LOGIN, json=CREDENTIALS)
        rejected = anon_client.post(LOGIN, json={**CREDENTIALS, "password": "wrong"})

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["refresh_token"]
    payload = jwt.decode(
        body["access_token"], settings.SECRET_KEY, algorithms=[settings.ALGORITHM]
    )
    assert payload["sub"] == str(user.id)

    assert rejected.status_code == 401
    assert rejected.json() == {"detail": "Invalid credentials"}
    assert rejected.headers["www-authenticate"] == "Bearer"


def test_login_rate_limited_per_forwarded_client(anon_client):
    with patch("app.services.auth_service.admin_user_crud") as users:
        users.get_by_phone = AsyncMock(return_value=None)

        def login(ip: str):
            return anon_client.post(
                LOGIN, json=CREDENTIALS, headers={"X-Forwarded-For": ip}
            )

        assert [login("203.0.113.1").status_code for _ in range(5)] == [401] * 5
        limited = login("203.0.113.1")
        assert limited.status_code == 429
        assert limited.json() == {"error": "Rate limit exceeded: 5 per 1 minute"}
        assert login("203.0.113.2").status_code == 401


def test_json_body_accepted_without_content_type(anon_client):
    """Field devices may omit the header; FastAPI >=0.132 rejects that by default."""
    with patch("app.services.auth_service.admin_user_crud") as users:
        users.get_by_phone = AsyncMock(return_value=None)
        response = anon_client.post(LOGIN, content=json.dumps(CREDENTIALS))

    assert "content-type" not in response.request.headers
    assert response.status_code == 401
