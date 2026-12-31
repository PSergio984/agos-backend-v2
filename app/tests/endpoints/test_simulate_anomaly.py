"""Access control for the simulation endpoint, using the real auth dependency."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.security import create_access_token, create_responder_token
from app.core.state import FusionAnalysisState, fusion_state_manager
from app.schemas import AlertThresholdsResponse

URL = "/api/v1/simulate-anomaly"


@pytest.fixture()
def fusion_state(monkeypatch):
    state = FusionAnalysisState(location_id=1)
    monkeypatch.setitem(fusion_state_manager._fusion_analysis_states, 1, state)
    monkeypatch.setattr(state, "_broadcast_and_notify", AsyncMock())
    monkeypatch.setattr(
        "app.core.state.cache_service.get_alert_thresholds",
        AsyncMock(return_value=AlertThresholdsResponse(tier_1_max=45, tier_2_min=46, tier_2_max=75, tier_3_min=76)),
    )
    return state


def _snapshot(state: FusionAnalysisState) -> tuple:
    return (
        state.weather_status, state.blockage_status, state.water_level_status,
        state.fusion_analysis, state.fusion_data.model_copy(deep=True),
    )


def _patch_admin(monkeypatch, admin) -> None:
    monkeypatch.setattr(
        "app.api.v1.dependencies.admin_user_crud.get", AsyncMock(return_value=admin)
    )


def _admin(**overrides) -> SimpleNamespace:
    return SimpleNamespace(**{
        "is_superuser": False, "is_enabled": True, "force_password_change": False,
        **overrides,
    })


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _admin_token() -> str:
    return create_access_token({"sub": "admin-1"}, expires_delta=timedelta(minutes=5))


def _assert_refused(client, state, headers, status_code) -> None:
    before = _snapshot(state)
    response = client.post(URL, headers=headers)
    assert response.status_code == status_code
    assert _snapshot(state) == before
    state._broadcast_and_notify.assert_not_awaited()


def test_no_token_matches_other_admin_routes(anon_client, fusion_state):
    expected = anon_client.get("/api/v1/system-settings/alert_thresholds").status_code
    assert expected in (401, 403)
    _assert_refused(anon_client, fusion_state, {}, expected)


def test_invalid_token_refused(anon_client, fusion_state):
    _assert_refused(anon_client, fusion_state, _bearer("not-a-jwt"), 401)


def test_responder_token_refused(anon_client, fusion_state, monkeypatch):
    # A responder id has no admin_users row, so admin auth answers 401.
    _patch_admin(monkeypatch, None)
    _assert_refused(
        anon_client, fusion_state, _bearer(create_responder_token("resp-1")), 401
    )


@pytest.mark.parametrize("flags", [{"is_enabled": False}, {"force_password_change": True}])
def test_blocked_admin_account_forbidden(anon_client, fusion_state, monkeypatch, flags):
    _patch_admin(monkeypatch, _admin(**flags))
    _assert_refused(anon_client, fusion_state, _bearer(_admin_token()), 403)


def test_admin_token_changes_state(anon_client, fusion_state, monkeypatch):
    _patch_admin(monkeypatch, _admin())
    response = anon_client.post(URL, headers=_bearer(_admin_token()))
    assert response.status_code == 200
    assert response.json() == {"status": "anomaly triggered"}
    assert fusion_state.water_level_status.water_level_cm == 190.0
    assert fusion_state.blockage_status.status == "clear"
    assert fusion_state.weather_status.weather_condition == "Clear"
    assert fusion_state.fusion_analysis is not None


def test_health_stays_public(anon_client):
    response = anon_client.get("/api/v1/health")
    # MagicMock db and stopped scheduler: degraded, but answered without auth.
    assert response.status_code == 503
    assert set(response.json()["components"]) == {
        "database", "scheduler", "websocket_connections",
    }
