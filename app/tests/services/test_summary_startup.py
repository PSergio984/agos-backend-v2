import importlib
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace

import pytest

main = importlib.import_module("app.main")
services = importlib.import_module("app.services")


@pytest.fixture()
def startup_mocks(monkeypatch):
    monkeypatch.setattr(main, "init_cloudinary", Mock())
    monkeypatch.setattr(main.weather_service, "start", AsyncMock())
    monkeypatch.setattr(main.weather_service, "stop", AsyncMock())
    monkeypatch.setattr(main.fusion_state_manager, "start_all_states", AsyncMock())
    monkeypatch.setattr(main, "start_scheduler", Mock())
    monkeypatch.setattr(main, "shutdown_scheduler", Mock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))


async def test_startup_starts_scheduler_without_running_backfill(
    startup_mocks, monkeypatch
):
    backfill = AsyncMock()
    monkeypatch.setattr(services.daily_summary_service, "backfill_missing_summaries", backfill)
    async with main.lifespan(main.app):
        backfill.assert_not_awaited()
        main.start_scheduler.assert_called_once()
    main.shutdown_scheduler.assert_called_once()


@pytest.mark.parametrize(
    ("key", "expected"),
    [("", ["IOT_API_KEY is not configured; device requests will be refused"]), ("test-key", [])],
)
async def test_startup_logs_unset_device_key_once(
    startup_mocks, monkeypatch, caplog, key, expected
):
    monkeypatch.setattr(main.settings, "IOT_API_KEY", key)
    async with main.lifespan(main.app):
        pass
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == expected
