import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from src.utils import AwaitableValue
from src.web import app as web_app
from src.web.managers.campaigns import CampaignProgressManager
from tests.test_reward_campaigns import GTA, _build, _channel, _regular, _twitch


CHANNEL = SimpleNamespace(name="ExampleStreamer")
OTHER = SimpleNamespace(name="OtherStreamer")


def make_drop():
    drop = SimpleNamespace(
        id="drop-1", name="Drop 1", current_minutes=120, required_minutes=240, progress=0.5, claimed=False,
        campaign=SimpleNamespace(id="campaign-1", name="Winter Drops", game=SimpleNamespace(name="Example Game"),
                                 can_progress_on=lambda channel: True),
    )
    drop.can_earn = lambda channel: channel is CHANNEL and not drop.claimed
    return drop


@pytest.fixture
def status(monkeypatch):
    progress = CampaignProgressManager(MagicMock(emit=AsyncMock()))
    watching = AwaitableValue()
    twitch = SimpleNamespace(
        watching_channel=watching,
        get_manual_mode_info=lambda: {"active": False}, pause_info=lambda: {"paused": False},
    )
    gui = SimpleNamespace(
        progress=progress, status=SimpleNamespace(get=lambda: "Watching"),
        login=SimpleNamespace(get_status=lambda: {"status": "Logged in"}),
    )
    monkeypatch.setattr(web_app, "gui_manager", gui)
    monkeypatch.setattr(web_app, "twitch_client", twitch)
    client = TestClient(web_app.app)

    async def display(drop):
        progress.update(drop, 7200)
        await asyncio.sleep(0)

    async def clear():
        progress.stop_timer()
        await asyncio.sleep(0)

    def read():
        # no X-TDM-Request header: a widget only reads
        response = client.get("/api/status")
        assert response.status_code == 200
        return response.json()

    return SimpleNamespace(
        read=read, watching=watching, display=lambda drop: asyncio.run(display(drop)),
        clear=lambda: asyncio.run(clear()),
    )


def test_status_reports_the_drop_being_mined(status):
    status.display(make_drop())
    status.watching.set(CHANNEL)
    data = status.read()
    assert data["current_drop"] == {
        "drop_id": "drop-1", "drop_name": "Drop 1", "campaign_id": "campaign-1",
        "campaign_name": "Winter Drops", "game_name": "Example Game", "current_minutes": 120,
        "required_minutes": 240, "progress": 0.5, "remaining_seconds": 7200,
        "channel": "ExampleStreamer",
    }
    assert set(data) == {"status", "login", "manual_mode", "pause", "current_drop"}
    status.clear()
    assert status.read()["current_drop"] is None


def test_status_has_no_drop_while_nothing_is_mined(status):
    assert status.read()["current_drop"] is None
    status.watching.set(CHANNEL)
    assert status.read()["current_drop"] is None


def test_status_ignores_a_drop_shown_before_a_channel_is_watched(status):
    status.display(make_drop())
    assert status.read()["current_drop"] is None


def test_status_does_not_pair_a_new_channel_with_the_previous_channels_drop(status):
    status.display(make_drop())
    status.watching.set(OTHER)
    assert status.read()["current_drop"] is None


def test_status_does_not_report_a_claimed_drop_that_is_still_shown(status):
    drop = make_drop()
    status.display(drop)
    status.watching.set(CHANNEL)
    drop.claimed = True
    assert status.read()["current_drop"] is None


def _progress(twitch):
    progress = CampaignProgressManager(MagicMock(emit=AsyncMock()))
    twitch.gui.display_drop = lambda drop, countdown=True, subone=False: progress.update(
        drop, drop.remaining_minutes * 60 - 60 * subone)
    return progress


@pytest.mark.asyncio
async def test_drop_is_not_reported_on_a_channel_without_drops():
    twitch = _twitch()
    regular, reward = _regular(twitch, GTA), _build(twitch=twitch)
    progress = _progress(twitch)
    regular.first_drop.display()
    flagless = _channel(twitch, channel_id=2)
    assert reward.can_progress_on(flagless) and not regular.can_progress_on(flagless)
    result = progress.get_mined_drop(flagless)
    assert result is None


@pytest.mark.asyncio
async def test_estimated_minutes_stay_inside_the_documented_range():
    twitch = _twitch()
    twitch._drops = {}
    regular = _regular(twitch, GTA)
    progress = _progress(twitch)
    channel = _channel(twitch, drops_enabled=True)
    drop = regular.first_drop
    drop.update_minutes(29)
    for _ in range(4):
        regular.bump_minutes(channel)
    result = progress.get_mined_drop(channel)
    assert result["remaining_seconds"] >= 0 and result["current_minutes"] <= result["required_minutes"]
