"""Web push with real crypto and throwaway keys; only the HTTP call is mocked."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import http_ece
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import settings
from app.models.notification_template import NotificationType
from app.services.notification_service import notification_service

AUTH_SECRET = b"0123456789abcdef"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _public_point(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _raw(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_numbers().private_value.to_bytes(32, "big")


def _der(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.mark.parametrize("encode_private_key", [_raw, _der])
async def test_send_push_signs_and_encrypts(monkeypatch, encode_private_key):
    vapid_key = ec.generate_private_key(ec.SECP256R1())
    device_key = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setattr(
        settings, "VAPID_PRIVATE_KEY", _b64url(encode_private_key(vapid_key))
    )
    monkeypatch.setattr(settings, "VAPID_CLAIM_EMAIL", "mailto:test@example.com")
    subscription = SimpleNamespace(
        endpoint="https://push.example/device",
        p256dh=_b64url(_public_point(device_key)),
        auth=_b64url(AUTH_SECRET),
    )

    with patch(
        "pywebpush.requests.post", return_value=MagicMock(status_code=201)
    ) as post:
        result = await notification_service.send_push(
            subscription=subscription,
            notif_title="FLOOD ALARM",
            notif_message="Evacuate now",
            notif_type=NotificationType.ALARM,
        )

    assert result == "sent"
    headers = {k.lower(): v for k, v in post.call_args.kwargs["headers"].items()}

    scheme, _, params = headers["authorization"].partition(" ")
    assert scheme == "vapid"
    vapid = dict(part.strip().split("=", 1) for part in params.split(","))
    assert vapid["k"] == _b64url(_public_point(vapid_key))
    claims = jwt.decode(
        vapid["t"],
        vapid_key.public_key(),
        algorithms=["ES256"],
        audience="https://push.example",
    )
    assert claims["sub"] == "mailto:test@example.com"

    assert headers["content-encoding"] == "aes128gcm"
    encrypted = post.call_args.kwargs["data"]
    assert b"FLOOD ALARM" not in encrypted
    decrypted = http_ece.decrypt(
        encrypted, private_key=device_key, auth_secret=AUTH_SECRET, version="aes128gcm"
    )
    assert json.loads(decrypted) == {
        "title": "FLOOD ALARM",
        "message": "Evacuate now",
        "type": NotificationType.ALARM.value,
    }
