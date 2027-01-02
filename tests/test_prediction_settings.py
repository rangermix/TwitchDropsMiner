"""One atomic, account-specific and revision-checked prediction opt-in."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from src.config.settings import PredictionPolicy, Settings
from src.web import app as web_app
from src.web.app import SettingsUpdate
from src.web.managers.settings import SettingsManager


def policy(**kwargs):
    return {**PredictionPolicy.DEFAULT, "user_id": 42, "enabled": True, **kwargs}


def submitted(**kwargs):
    return {**policy(**kwargs), "instance_id": "server-a"}


@pytest.fixture
def path(monkeypatch, tmp_path):
    target = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", target)
    return target


@pytest.mark.asyncio
async def test_explicit_account_opt_in_round_trip_and_stale_requests(path, monkeypatch):
    settings = Settings()
    assert not settings.predictions_enabled
    wake = MagicMock()
    user = 42
    events = AsyncMock()
    manager = SettingsManager(
        events, settings, MagicMock(), on_idle_change=wake, current_user=lambda: user, server_instance="server-a"
    )
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    request = SettingsUpdate(predictions=submitted(strategy="most_points", percent=4, maximum=250))
    response = await web_app.update_settings(request)
    saved = {**request.predictions, "revision": 1}
    assert response["settings"]["predictions"] == saved
    assert Settings().predictions == {key: value for key, value in saved.items() if key != "instance_id"}
    assert Settings().predictions_enabled
    wake.assert_called_once_with()
    await asyncio.sleep(0)
    events.emit.assert_awaited_once()
    for user in (42, None, 99):
        if user != 42:
            public = manager.get_settings()["predictions"]
            assert not public["enabled"] and public["user_id"] == (user or 0)
            assert public["percent"] == 4 and "42" not in json.dumps(public)
        with pytest.raises(HTTPException) as exc:
            await web_app.update_settings(SettingsUpdate(
                predictions=submitted(revision=0 if user == 42 else 1), dark_mode=True,
            ))
        assert exc.value.status_code == 422 and exc.value.detail == "invalid_settings"
        assert settings.predictions == Settings().predictions and not settings.dark_mode
    user = 42
    manager.update_settings({"predictions": {**saved, "enabled": False}})
    assert not Settings().predictions_enabled and Settings().predictions["revision"] == 2
    assert wake.call_count == 2


@pytest.mark.asyncio
async def test_save_failure_does_not_authorize_spending(path):
    settings = Settings()
    wake = MagicMock()
    manager = SettingsManager(
        AsyncMock(), settings, MagicMock(), on_idle_change=wake, current_user=lambda: 42, server_instance="server-a"
    )
    settings.save = MagicMock(side_effect=OSError("disk full"))
    with pytest.raises(OSError):
        manager.update_settings({"predictions": submitted(), "dark_mode": True})
    assert settings.predictions == PredictionPolicy.DEFAULT and not settings.dark_mode
    assert not path.exists()
    wake.assert_not_called()


@pytest.mark.parametrize("bad", [
    None, True, {}, {"enabled": True}, policy(extra=2), policy(user_id=0), policy(user_id=True),
    policy(enabled=1), policy(enabled="true"), policy(strategy="smart"), policy(strategy=[]),
    policy(percent=0), policy(percent=101), policy(percent=True), policy(percent="2"), policy(percent=3.5),
    policy(maximum=9), policy(maximum=250_001), policy(maximum="100"), policy(maximum=20.0),
    policy(revision=True), policy(revision=-1), policy(revision=2**53), policy(user_id=2**53),
])
def test_bad_file_or_update_never_enables_fallback_spending(path, bad):
    path.write_text(json.dumps({"predictions": bad, "dark_mode": True}), encoding="utf-8")
    settings = Settings()
    assert settings.predictions == PredictionPolicy.DEFAULT and settings.dark_mode
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), current_user=lambda: 42, server_instance="server-a")
    with pytest.raises(ValueError):
        posted = {**bad, "instance_id": "server-a"} if isinstance(bad, dict) else bad
        manager.update_settings({"predictions": posted, "dark_mode": False})
    assert settings.predictions == PredictionPolicy.DEFAULT and settings.dark_mode


def test_out_of_range_next_revision_cannot_enable_an_uneditable_policy(path):
    settings = Settings()
    settings.predictions["revision"] = 2**52 - 1
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), current_user=lambda: 42, server_instance="server-a")
    with pytest.raises(ValueError):
        manager.update_settings({"predictions": submitted(revision=2**52 - 1)})
    assert not settings.predictions_enabled and not path.exists()


def test_late_enable_after_restart_does_not_apply_to_same_revision(path):
    settings = Settings()
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), current_user=lambda: 42, server_instance="server-b")
    stale = submitted()
    assert manager.get_settings()["predictions"]["revision"] == stale["revision"]
    with pytest.raises(ValueError):
        manager.update_settings({"predictions": stale})
    assert not settings.predictions_enabled and not path.exists()
