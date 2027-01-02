from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web.managers.campaigns import CampaignProgressManager
from tests.test_pause import make_twitch
from tests.test_reward_campaigns import GTA, OTHER, _build, _channel, _drop, _regular
from tests.test_special_game_watch import CHANNEL_ID, SPECIAL_EVENTS, _campaign


pytestmark = pytest.mark.asyncio


@pytest.fixture
def status(monkeypatch):
    twitch = make_twitch()
    progress = CampaignProgressManager(MagicMock(emit=AsyncMock()))
    twitch.gui.progress = progress
    twitch.gui.display_drop = lambda drop, countdown=True, subone=False: progress.update(
        drop, drop.remaining_minutes * 60 - 60 * subone)
    twitch.gui.status.get.return_value = "Watching"
    twitch.gui.login.get_status.return_value = {"status": "Logged in"}
    monkeypatch.setattr(web_app, "gui_manager", twitch.gui)
    monkeypatch.setattr(web_app, "twitch_client", twitch)
    client = TestClient(web_app.app)

    def publish(*campaigns):
        twitch.inventory = list(campaigns)
        twitch._drops = {drop.id: drop for campaign in campaigns for drop in campaign.drops}

    def read():
        # No X-TDM-Request header is needed for reads.
        response = client.get("/api/status")
        assert response.status_code == 200
        return response.json()

    regular = _regular(twitch, GTA)
    publish(regular)
    twitch.wanted_games = [regular.game]
    channel = _channel(twitch, drops_enabled=True)
    return SimpleNamespace(
        twitch=twitch, channel=channel, drop=regular.first_drop,
        read=read, publish=publish, watch=twitch.watching_channel.set,
    )


async def test_status_reports_the_drop_being_mined(status):
    status.drop.display()
    status.watch(status.channel)
    data = status.read()
    assert data["current_drop"] == {
        "drop_id": "d1", "drop_name": "d1", "campaign_id": "regular",
        "campaign_name": "Regular", "game_name": GTA["displayName"], "current_minutes": 10,
        "required_minutes": 30, "progress": 10 / 30, "remaining_seconds": 1200,
        "channel": status.channel.name,
    }
    assert set(data) == {"status", "login", "manual_mode", "pause", "current_drop"}
    status.twitch.gui.progress.stop_timer()
    assert status.read()["current_drop"] is None


async def test_status_has_no_drop_while_nothing_is_mined(status):
    assert status.read()["current_drop"] is None
    status.watch(status.channel)
    assert status.read()["current_drop"] is None


async def test_status_ignores_a_drop_shown_before_a_channel_is_watched(status):
    status.drop.display()
    assert status.read()["current_drop"] is None


async def test_status_does_not_pair_a_new_channel_with_the_previous_channels_drop(status):
    status.drop.display()
    status.watch(_channel(status.twitch, game=OTHER, channel_id=2, drops_enabled=True))
    assert status.read()["current_drop"] is None


async def test_status_does_not_report_a_claimed_drop_that_is_still_shown(status):
    status.drop.display()
    status.watch(status.channel)
    status.drop.is_claimed = True
    assert status.read()["current_drop"] is None


async def test_pause_hides_progress_before_the_watch_loop_stops(status):
    status.drop.display()
    status.watch(status.channel)
    status.twitch.set_paused(True)
    data = status.read()
    assert data["pause"]["paused"] and status.twitch.watching_channel.get_with_default(None) is status.channel
    assert data["current_drop"] is None


async def test_status_hides_progress_outside_mining_hours(status):
    status.drop.display()
    status.watch(status.channel)
    status.twitch.settings.mining_hours = {"mode": "range", "start": "10:00", "end": "11:00"}
    with patch("src.core.client.window_status", return_value=(False, 60.0)):
        assert status.read()["current_drop"] is None


@pytest.mark.parametrize("change", ["banned", "unwanted", "offline"])
async def test_status_hides_an_ineligible_channel(status, change):
    status.drop.display()
    status.watch(status.channel)
    if change == "banned":
        status.channel.update_ban_status({"data": {"user": {
            "id": str(status.channel.id), "self": {"banStatus": {"isPermanent": True}},
        }}})
    elif change == "unwanted":
        status.twitch.wanted_games.clear()
    else:
        status.channel._stream = None
    assert not status.twitch.can_watch(status.channel)
    assert status.read()["current_drop"] is None


@pytest.mark.parametrize("change", ["removed", "claimed", "updated"])
async def test_refresh_hides_old_progress_until_the_new_drop_is_displayed(status, change):
    status.watch(status.channel)
    replacement = _regular(status.twitch, GTA)
    drop = replacement.first_drop
    assert drop.id == status.drop.id and drop is not status.drop
    drop.is_claimed = change == "claimed"
    drop.update_minutes(19)
    status.drop.display()
    assert status.read()["current_drop"]["current_minutes"] == 10
    if change == "removed":
        status.publish(_build(twitch=status.twitch))
    else:
        status.publish(replacement)
    assert status.read()["current_drop"] is None
    if change == "updated":
        drop.display()
        assert status.read()["current_drop"]["current_minutes"] == 19


async def test_status_checks_the_specific_drop_on_a_channel_without_drops(status):
    reward = _build(twitch=status.twitch)
    status.publish(status.drop.campaign, reward)
    flagless = _channel(status.twitch, channel_id=2)
    status.watch(flagless)
    assert status.twitch.can_watch(flagless) and not status.drop.campaign.can_progress_on(flagless)
    status.drop.display()
    assert status.read()["current_drop"] is None
    _drop(reward).display()
    assert status.read()["current_drop"]["drop_id"] == _drop(reward).id


async def test_other_wanted_campaign_does_not_make_the_displayed_drop_wanted(status):
    event = _campaign(status.twitch, SPECIAL_EVENTS)
    status.publish(event, status.drop.campaign)
    channel = _channel(status.twitch, channel_id=CHANNEL_ID, drops_enabled=True)
    status.watch(channel)
    status.twitch.wanted_games = [event.game]
    assert status.twitch.can_watch(channel) and status.drop.can_earn(channel)
    status.drop.display()
    assert status.read()["current_drop"] is None
    event.first_drop.display()
    assert status.read()["current_drop"]["drop_id"] == event.first_drop.id


async def test_estimated_minutes_stay_inside_the_documented_range(status):
    status.watch(status.channel)
    status.drop.update_minutes(29)
    for _ in range(4):
        status.drop.campaign.bump_minutes(status.channel)
    result = status.read()["current_drop"]
    assert result["remaining_seconds"] >= 0 and result["current_minutes"] <= result["required_minutes"]
