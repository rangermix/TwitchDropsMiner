"""Optional alert for wanted campaigns that end within 24 hours with unclaimed drops."""

import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.models.game import Game
from src.services.campaign_alert_service import CampaignEndingAlerts
from src.services.discord_service import DiscordNotifier, _escape_embed
from src.services.stream_selector import StreamSelector
from src.services.telegram_service import TelegramNotifier
from tests.javascript_helpers import NODE
from tests.test_priority_fallback import _campaign as real_campaign, _drop, _settings
from tests.test_release_notifications import notification_javascript


NOW = datetime.now(timezone.utc)
WEBHOOK = "https://discord.com/api/webhooks/123/token"
GAME = Game({"id": "1", "name": "Game <b>"})


def _campaign(cid="c1", *, ends_in=timedelta(hours=5), game=GAME, earnable=True, wanted=True,
              active=True):
    drop = SimpleNamespace(
        is_watch_drop=True, is_claimed=False, is_mineable=True, ends_at=NOW + ends_in,
        awaiting_account_link=False, claim_held=False, claim_refused=False, waiting_for_claim=False,
        get_wanted_unclaimed_benefits=lambda benefits: ["Badge"] if wanted and benefits == {"BADGE": True} else [],
    )
    return SimpleNamespace(
        id=cid, name="Camp *one*", game=game, ends_at=NOW + ends_in, active=active,
        can_earn_within=lambda stamp: earnable,
        drops=(drop, drop),
    )


def _twitch(*campaigns, enabled=True, wanted=(GAME,)):
    return SimpleNamespace(
        settings=SimpleNamespace(
            notification_events={"campaign_ending": enabled},
            telegram_bot_token="", telegram_chat_id="", discord_webhook_url=WEBHOOK,
            mining_benefits={"BADGE": True},
        ),
        inventory=list(campaigns), wanted_games=list(wanted), diagnostics=None,
        _auth_state=SimpleNamespace(user_id=10, logged_in=True),
        _changing_auth=False,
        is_mining_time=lambda: True,
    )


@pytest.mark.parametrize("campaign", [
    _campaign(ends_in=timedelta(hours=25)),
    _campaign(game=Game({"id": "2", "name": "Other"})),
    _campaign(earnable=False),
    _campaign(wanted=False),
    _campaign(active=False),
])
def test_only_wanted_mineable_campaigns_ending_soon_are_due(tmp_path, campaign):
    assert CampaignEndingAlerts(_twitch(campaign), tmp_path).due(NOW) == []


@pytest.mark.asyncio
async def test_alerts_once_and_survives_a_restart(tmp_path):
    campaign = _campaign()
    send = AsyncMock(return_value=True)
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        await CampaignEndingAlerts(_twitch(campaign), tmp_path).check()
        await CampaignEndingAlerts(_twitch(campaign), tmp_path).check()
    send.assert_awaited_once_with(campaign, drops_left=2)
    saved = json.loads((tmp_path / CampaignEndingAlerts.FILENAME).read_text(encoding="utf-8"))
    assert list(saved) == ["10:c1"]


@pytest.mark.asyncio
async def test_failed_delivery_is_retried_and_disabled_events_send_nothing(tmp_path):
    campaign = _campaign()
    send = AsyncMock(side_effect=[False, RuntimeError("boom"), True])
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        await CampaignEndingAlerts(_twitch(campaign, enabled=False), tmp_path).check()
        assert send.await_count == 0
        alerts = CampaignEndingAlerts(_twitch(campaign), tmp_path)
        await alerts.check()
        await alerts.check()
        await alerts.check()
        await alerts.check()
    assert send.await_count == 3


@pytest.mark.asyncio
async def test_alerts_for_several_campaigns_are_sent_together(tmp_path):
    started = []

    async def slow(_notifier, campaign, *, drops_left):
        started.append(campaign.id)
        await asyncio.sleep(0.05)
        return True

    alerts = CampaignEndingAlerts(_twitch(_campaign("a"), _campaign("b"), _campaign("c")), tmp_path)
    with patch.object(DiscordNotifier, "notify_campaign_ending", slow):
        await asyncio.wait_for(alerts.check(), 0.12)
    assert sorted(started) == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_expired_entries_are_pruned_and_a_damaged_file_is_ignored(tmp_path):
    path = tmp_path / CampaignEndingAlerts.FILENAME
    path.write_text("{broken", encoding="utf-8")
    assert CampaignEndingAlerts(_twitch(), tmp_path).due(NOW) == []
    path.write_text(json.dumps({
        "old": (NOW - timedelta(hours=1)).isoformat(),
        "naive": "2037-01-01",
        "malformed": "invalid",
    }), encoding="utf-8")
    with patch.object(DiscordNotifier, "notify_campaign_ending", AsyncMock(return_value=True)):
        await CampaignEndingAlerts(_twitch(_campaign()), tmp_path).check()
    assert list(json.loads(path.read_text(encoding="utf-8"))) == ["10:c1"]


@pytest.mark.asyncio
async def test_another_account_can_be_alerted_about_the_same_campaign(tmp_path):
    twitch = _twitch(_campaign())
    alerts = CampaignEndingAlerts(twitch, tmp_path)
    send = AsyncMock(return_value=True)
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        await alerts.check()
        twitch._auth_state.user_id = 20
        await alerts.check()
        twitch._auth_state.user_id = 10
        await alerts.check()
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_scheduled_check_is_non_blocking_and_drains_on_account_change(tmp_path):
    twitch = _twitch(_campaign())
    twitch.settings.telegram_bot_token = "synthetic"
    twitch.settings.telegram_chat_id = "1"
    alerts = CampaignEndingAlerts(twitch, tmp_path)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def slow(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    fast = AsyncMock(return_value=True)
    with (
        patch.object(DiscordNotifier, "notify_campaign_ending", fast),
        patch.object(TelegramNotifier, "notify_campaign_ending", slow),
    ):
        alerts.schedule()
        alerts.schedule()
        await asyncio.wait_for(started.wait(), timeout=1)
        fast.assert_awaited_once()
        await alerts.stop()
    assert stopped.is_set()
    saved = json.loads((tmp_path / CampaignEndingAlerts.FILENAME).read_text(encoding="utf-8"))
    assert list(saved) == ["10:c1"]


@pytest.mark.asyncio
async def test_a_pause_before_scheduled_delivery_suppresses_alert(tmp_path):
    twitch = _twitch(_campaign())
    alerts = CampaignEndingAlerts(twitch, tmp_path)
    send = AsyncMock(return_value=True)
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        alerts.schedule()
        twitch.is_mining_time = lambda: False
        await alerts._task
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_alert_uses_same_wanted_drops_as_queue_and_keeps_sequential_drops(tmp_path):
    settings = _settings("Badge Game", mining_benefits={"BADGE": True, "DIRECT_ENTITLEMENT": False})
    late = NOW + timedelta(hours=3)
    expired_wanted = real_campaign("expired-wanted", "Badge Game", settings=settings, ends_at=late, drops=[
        _drop("expired", benefit_type="BADGE", ends_at=(NOW - timedelta(minutes=1)).isoformat()),
        _drop("excluded-live"),
    ])
    mixed = real_campaign("mixed", "Badge Game", settings=settings, ends_at=late, drops=[
        _drop("badge", benefit_type="BADGE"),
        _drop("sequential", benefit_type="BADGE", precondition_drop_ids=["badge"]),
        _drop("excluded-other"),
    ])
    selector = StreamSelector()
    campaigns = [expired_wanted, mixed]
    wanted = selector.get_wanted_games(settings, campaigns)
    twitch = _twitch(*campaigns, wanted=wanted)
    queue = selector.get_wanted_game_tree(settings, campaigns)[0]["campaigns"]
    assert [(item["id"], [drop["id"] for drop in item["drops"]]) for item in queue] == [
        (mixed.id, ["badge", "sequential"]),
    ]
    send = AsyncMock(return_value=True)
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        await CampaignEndingAlerts(twitch, tmp_path).check()
    send.assert_awaited_once_with(mixed, drops_left=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", ["remove_webhook", "account_change"])
async def test_spawned_delivery_rechecks_settings_and_account(tmp_path, edit):
    twitch = _twitch(_campaign())
    alerts = CampaignEndingAlerts(twitch, tmp_path)
    send = AsyncMock(return_value=True)
    with patch.object(DiscordNotifier, "notify_campaign_ending", send):
        alerts.schedule()
        loop = asyncio.get_running_loop()
        if edit == "remove_webhook":
            loop.call_soon(setattr, twitch.settings, "discord_webhook_url", "")
        else:
            loop.call_soon(setattr, twitch, "_changing_auth", True)
        await alerts._task
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_messages_escape_twitch_text():
    campaign = _campaign()
    telegram = TelegramNotifier("token", "chat")
    telegram._send_message = AsyncMock(return_value=True)
    assert await telegram.notify_campaign_ending(campaign, drops_left=2)
    text = telegram._send_message.await_args.args[0]
    assert "Game &lt;b&gt;" in text and "Drops left:</b> 2" in text
    discord = DiscordNotifier(WEBHOOK)
    discord._send_embed = AsyncMock(return_value=True)
    assert await discord.notify_campaign_ending(campaign, drops_left=2)
    sent = _escape_embed(discord._send_embed.await_args.args[0])  # as _send_embed posts it
    fields = {f["name"]: f["value"] for f in sent["fields"]}
    assert fields["Campaign"] == "Camp \\*one\\*", "escaped exactly once"
    assert fields["Ends"].endswith(" UTC")
    assert fields["Drops left"] == "2"


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_checkbox_renders_and_saves_the_campaign_ending_event():
    script = notification_javascript() + """
const assert = require('node:assert/strict');
const ending = {value: 'campaign_ending', checked: false, disabled: false};
const error = {hidden: true, textContent: ''};
const elements = {'notification-events-error': error, 'notify-campaign_ending': ending};
const document = {getElementById: id => elements[id]};
const state = {settings: {notification_events_revision: 0,
    notification_events: {drop_claimed: true, new_release: false, campaign_ending: true}}, translations: {}};
const reportSettingsError = () => assert.fail('Unexpected save failure');
renderNotificationEvents();
assert.equal(ending.checked, true);
ending.checked = false;
global.fetch = async (_, options) => {
    assert.deepEqual(JSON.parse(options.body), {notification_events: {campaign_ending: false}});
    return {ok: true, json: async () => ({success: true, settings: {notification_events_revision: 1,
        notification_events: {drop_claimed: true, new_release: false, campaign_ending: false}}})};
};
onNotificationEventChange({target: ending}).then(() => {
    assert.equal(ending.checked, false);
    assert.equal(state.settings.notification_events.campaign_ending, false);
}).catch(error => { console.error(error); process.exit(1); });
"""
    result = subprocess.run([NODE, "-"], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_markup_and_translations_exist():
    root = Path(__file__).resolve().parents[1]
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="notify-campaign_ending" value="campaign_ending"' in html
    for path in (root / "lang").glob("*.json"):
        events = json.loads(path.read_text(encoding="utf-8"))["gui"]["settings"]["notification_events"]
        assert events["campaign_ending"].strip(), path.name
