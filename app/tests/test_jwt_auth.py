from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.api.v1.dependencies import _authenticate_admin, require_responder_auth
from app.core.config import settings
from app.core.security import create_access_token, create_responder_token
from app.models.responder_related.responders import ResponderStatus


def _creds(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_create_access_token_round_trip():
    token = create_access_token({"sub": "admin-1"}, expires_delta=timedelta(minutes=5))
    assert isinstance(token, str)
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    assert payload["sub"] == "admin-1"
    assert isinstance(payload["exp"], int)


def test_create_responder_token_sets_type():
    token = create_responder_token("resp-1")
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    assert payload["sub"] == "resp-1"
    assert payload["type"] == "responder"


async def test_authenticate_admin_accepts_valid_token():
    token = create_access_token({"sub": "admin-1"}, expires_delta=timedelta(minutes=5))
    user = SimpleNamespace(
        is_superuser=True, is_enabled=True, force_password_change=False
    )
    with patch(
        "app.api.v1.dependencies.admin_user_crud.get", new=AsyncMock(return_value=user)
    ):
        current = await _authenticate_admin(credentials=_creds(token), db=AsyncMock())
    assert current.id == "admin-1"
    assert current.is_superuser is True


@pytest.mark.parametrize(
    "token",
    [
        create_access_token({"sub": "admin-1"}, expires_delta=timedelta(minutes=-1)),
        jwt.encode({"sub": "admin-1"}, "wrong-secret", algorithm=settings.ALGORITHM),
        jwt.encode({"sub": "admin-1"}, "", algorithm="none"),
        create_access_token({}, expires_delta=timedelta(minutes=5)),
        "not-a-jwt",
    ],
)
async def test_authenticate_admin_rejects_invalid_tokens(token: str):
    with pytest.raises(HTTPException) as exc:
        await _authenticate_admin(credentials=_creds(token), db=AsyncMock())
    assert exc.value.status_code == 401


async def test_authenticate_admin_rejects_empty_secret_key(monkeypatch):
    token = create_access_token({"sub": "admin-1"}, expires_delta=timedelta(minutes=5))
    monkeypatch.setattr(settings, "SECRET_KEY", "")
    with pytest.raises(HTTPException) as exc:
        await _authenticate_admin(credentials=_creds(token), db=AsyncMock())
    assert exc.value.status_code == 401


async def test_require_responder_auth_accepts_valid_token():
    token = create_responder_token("resp-1")
    responder = SimpleNamespace(status=ResponderStatus.ACTIVE)
    with patch("app.crud.responder_crud.get", new=AsyncMock(return_value=responder)):
        current = await require_responder_auth(
            credentials=_creds(token), db=AsyncMock()
        )
    assert current.id == "resp-1"


@pytest.mark.parametrize(
    "token",
    [
        create_access_token({"sub": "resp-1"}, expires_delta=timedelta(minutes=5)),
        create_access_token(
            {"sub": "resp-1", "type": "admin"}, expires_delta=timedelta(minutes=5)
        ),
        create_access_token(
            {"sub": "resp-1", "type": "responder"}, expires_delta=timedelta(minutes=-1)
        ),
    ],
)
async def test_require_responder_auth_rejects_invalid_tokens(token: str):
    with pytest.raises(HTTPException) as exc:
        await require_responder_auth(credentials=_creds(token), db=AsyncMock())
    assert exc.value.status_code == 401


async def test_require_responder_auth_rejects_empty_secret_key(monkeypatch):
    token = create_responder_token("resp-1")
    monkeypatch.setattr(settings, "SECRET_KEY", "")
    with pytest.raises(HTTPException) as exc:
        await require_responder_auth(credentials=_creds(token), db=AsyncMock())
    assert exc.value.status_code == 401
