"""Inventory "Ignore campaign": stop mining one campaign without touching its game."""

import asyncio
import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from src.config import State
from src.config.settings import IgnoredCampaigns, Settings, default_settings
from src.core.client import Twitch
from src.models.campaign import DropsCampaign
from src.web.gui_manager import WebGUIManager
from src.web.managers.inventory import InventoryManager
from src.web.managers.settings import SettingsManager
from tests.javascript_helpers import NODE
from tests.test_telegram_frontend import run_javascript


web_app = importlib.import_module("src.web.app")


def _twitch(*ignored):
    return SimpleNamespace(
        settings=SimpleNamespace(
            allow_unlinked_campaigns=False, drop_name_blacklist=[], ignored_campaigns=list(ignored),
        ),
        gui=MagicMock(), request_games_update=MagicMock(),
    )


def _drop(drop_id, *, minutes=0, instance=None):
    return {
        "id": drop_id, "name": drop_id,
        "benefitEdges": [{"benefit": {
            "id": f"{drop_id}-b", "name": f"Reward {drop_id}",
            "distributionType": "DIRECT_ENTITLEMENT", "imageAssetURL": "https://example.test/r.png",
        }}],
        "startAt": "2000-01-01T00:00:00Z", "endAt": "2099-01-01T00:00:00Z",
        "preconditionDrops": [], "requiredMinutesWatched": 60,
        "self": {"dropInstanceID": instance, "isClaimed": False, "currentMinutesWatched": minutes},
    }


def _campaign(twitch, *drops):
    return DropsCampaign(twitch, {
        "id": "camp", "name": "Campaign", "game": {"id": "1", "name": "Game"},
        "self": {"isAccountConnected": True}, "accountLinkURL": "https://example.test/link",
        "startAt": "2000-01-01T00:00:00Z", "endAt": "2099-01-01T00:00:00Z", "status": "ACTIVE",
        "allow": {"channels": [], "isEnabled": True}, "timeBasedDrops": list(drops),
    }, {})


def test_ignored_campaign_is_not_mined_but_keeps_claimable_rewards():
    twitch = _twitch("camp")
    campaign = _campaign(twitch, _drop("open", minutes=10), _drop("done", minutes=60, instance="i1"))
    open_drop, done = campaign.timed_drops["open"], campaign.timed_drops["done"]
    assert campaign.ignored and campaign.mining_finished
    assert not campaign.can_earn() and not campaign.can_earn_within(campaign.ends_at)
    assert open_drop.ignore_reason.kind == "campaign" and not open_drop.can_earn()
    assert done.can_claim, "an already earned reward is still claimed"
    twitch.settings.ignored_campaigns = []
    assert not campaign.ignored and open_drop.can_earn(), "the cached policy follows the setting"


def test_other_campaigns_of_the_same_game_are_unaffected():
    campaign = _campaign(_twitch("another-campaign"), _drop("open", minutes=10))
    assert not campaign.ignored and campaign.can_earn()


@pytest.mark.parametrize("value", [None, "camp", ["ok", 5], ["bad id"], ["x" * 101],
                                   ["a"] * (IgnoredCampaigns.MAX_ENTRIES + 1)])
def test_invalid_ignored_campaigns_are_rejected(value):
    with pytest.raises(ValueError):
        IgnoredCampaigns.normalize(value)


def test_saved_list_is_sanitized_on_load(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"ignored_campaigns": ["a-1", 5, "a-1", "bad id", "b_2"]}),
                    encoding="utf-8")
    with patch("src.config.settings.SETTINGS_PATH", path):
        assert Settings().ignored_campaigns == ["a-1", "b_2"]
        assert default_settings["ignored_campaigns"] == []


def test_oversized_saved_list_keeps_the_latest_500_valid_distinct_ids(tmp_path):
    path = tmp_path / "settings.json"
    valid = [f"camp{i}" for i in range(800)]
    saved = valid + ["bad id", 5, "camp0", "camp1", "camp0"]
    path.write_text(json.dumps({"ignored_campaigns": saved}), encoding="utf-8")
    with patch("src.config.settings.SETTINGS_PATH", path):
        assert Settings().ignored_campaigns == valid[-498:] + ["camp1", "camp0"]


def test_ignored_manual_claim_stays_available_without_reenabling_mining():
    twitch = _twitch("camp")
    twitch.settings.auto_claim = {"enabled": True, "games": {}, "campaigns": {"camp": False}}
    campaign = _campaign(twitch, _drop("done", minutes=60, instance="i1"))
    drop = campaign.timed_drops["done"]
    assert drop.claim_held and not drop.can_auto_claim and not drop.can_earn()
    data = InventoryManager(MagicMock(), MagicMock())._serialize_campaign(campaign)
    assert data["ignored"] and data["mining_finished"] and not data["finished"]
    assert data["drops"][0]["claim_held"]
    twitch.settings.ignored_campaigns = []
    assert drop.claim_held and not drop.can_auto_claim
    twitch.settings.auto_claim["campaigns"]["camp"] = True
    twitch.settings.ignored_campaigns = ["camp"]
    assert drop.can_auto_claim and not drop.claim_held


def _manager(*ignored):
    stored = SimpleNamespace(**copy.deepcopy(default_settings), save=MagicMock())
    stored.ignored_campaigns = list(ignored)
    changed = MagicMock()
    return SettingsManager(SimpleNamespace(emit=AsyncMock()), stored, MagicMock(), changed), stored, changed


@pytest.mark.asyncio
async def test_set_campaign_ignored_adds_and_removes_one_id():
    manager, stored, changed = _manager("other")
    assert manager.set_campaign_ignored("camp", True)["ignored_campaigns"] == ["other", "camp"]
    assert manager.set_campaign_ignored("camp", True)["ignored_campaigns"] == ["other", "camp"]
    assert manager.set_campaign_ignored("camp", False)["ignored_campaigns"] == ["other"]
    assert changed.call_count == 2, "each real change refreshes mining selection"


@pytest.mark.asyncio
async def test_a_full_list_drops_the_oldest_ids():
    full = [f"old{i}" for i in range(IgnoredCampaigns.MAX_ENTRIES)]
    manager, stored, _ = _manager(*full)
    result = manager.set_campaign_ignored("new", True)["ignored_campaigns"]
    assert len(result) == IgnoredCampaigns.MAX_ENTRIES
    assert result[0] == "old1" and result[-1] == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [249, 250, 300, 498, 499])
async def test_add_below_limit_does_not_evict_anything(count):
    existing = [f"old{i}" for i in range(count)]
    manager, _, _ = _manager(*existing)
    assert manager.set_campaign_ignored("new", True)["ignored_campaigns"] == [*existing, "new"]


@pytest.mark.asyncio
async def test_concurrent_requests_preserve_other_ids_and_retries_are_idempotent():
    manager, stored, changed = _manager("old", "keep")

    async def toggle(cid, ignored):
        return await web_app.ignore_campaign(web_app.IgnoreCampaignRequest(campaign_id=cid, ignored=ignored))

    with patch.object(web_app, "gui_manager", SimpleNamespace(settings=manager)):
        await asyncio.gather(toggle("a", True), toggle("old", False), toggle("b", True), toggle("a", True))
        assert stored.ignored_campaigns == ["keep", "a", "b"]
        assert changed.call_count == 3
        # A stale general autosave cannot replace the set managed by the dedicated endpoint.
        update = web_app.SettingsUpdate(ignored_campaigns=[], dark_mode=True)
        manager.update_settings(update.model_dump(exclude_unset=True))
        assert stored.ignored_campaigns == ["keep", "a", "b"]
        stored.save.side_effect = OSError("disk")
        with pytest.raises(HTTPException) as exc:
            await toggle("a", False)
        assert exc.value.status_code == 500 and stored.ignored_campaigns == ["keep", "a", "b"]
        assert changed.call_count == 3


@pytest.mark.asyncio
async def test_ignore_while_paused_refreshes_inventory_and_persists_without_resuming(tmp_path):
    with patch("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json"):
        twitch = _twitch()
        twitch.settings = Settings()
        twitch.is_mining_time = lambda: False
        twitch.inventory = [_campaign(twitch, _drop("open"))]
        gui = WebGUIManager(twitch)
        gui.broadcast_wanted_items = MagicMock()
        for ignored in (True, False):
            gui.settings.set_campaign_ignored("camp", ignored)
            data = gui.inv.get_campaigns()[0]
            assert data["ignored"] is ignored and data["drops"][0]["is_ignored"] is ignored
            assert Settings().ignored_campaigns == (["camp"] if ignored else [])
        assert gui.broadcast_wanted_items.call_count == 2
        assert not twitch.is_mining_time()


@pytest.mark.asyncio
@pytest.mark.parametrize("ignore", [True, False])
async def test_ignore_immediately_before_pause_updates_get_and_reconnect(tmp_path, monkeypatch, ignore):
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr("src.core.client.DATA_DIR", tmp_path)
    twitch = Twitch(Settings())
    twitch.gui = gui = WebGUIManager(twitch)
    twitch.settings.games_to_watch = ["Game"]
    twitch.settings.ignored_campaigns = [] if ignore else ["camp"]
    twitch._state = State.CHANNELS_FETCH
    twitch._inventory_loaded = True
    twitch.inventory = [_campaign(twitch, _drop("open"))]
    await gui.inv.add_campaign(twitch.inventory[0])
    assert bool(gui.get_wanted_game_tree()) is ignore
    monkeypatch.setattr(web_app, "gui_manager", gui)
    monkeypatch.setattr(web_app, "twitch_client", twitch)
    monkeypatch.setattr(web_app.sio, "register", MagicMock(return_value=True))
    monkeypatch.setattr(web_app.sio, "emit", AsyncMock())
    monkeypatch.setattr(gui._broadcaster, "emit", AsyncMock())

    await web_app.ignore_campaign(web_app.IgnoreCampaignRequest(campaign_id="camp", ignored=ignore))
    twitch.set_paused(True)
    twitch._activate_pending_games_update()
    assert twitch._games_update_pending and twitch._state is State.CHANNELS_FETCH
    data = (await web_app.get_campaigns())["campaigns"][0]
    assert data["ignored"] is ignore and data["mining_finished"] is ignore
    assert data["drops"][0]["is_ignored"] is ignore
    await web_app.connect("reconnected", {"asgi.scope": {}})
    snapshot = web_app.sio.emit.await_args.args[1]
    assert snapshot["campaigns"] == [data]
    assert snapshot["settings"]["ignored_campaigns"] == (["camp"] if ignore else [])
    assert bool(snapshot["wanted_items"]) is not ignore
    await asyncio.sleep(0)
    gui._broadcaster.emit.assert_any_await("campaign_add", data)
    queues = [event.args[1] for event in gui._broadcaster.emit.await_args_list
              if event.args[0] == "wanted_items_update"]
    assert queues == [snapshot["wanted_items"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("mining", [False, True])
async def test_eviction_updates_only_affected_cards_during_an_inventory_batch(tmp_path, monkeypatch, mining):
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json")
    twitch = _twitch()
    twitch.settings = Settings()
    twitch.settings.ignored_campaigns = ["old", *(f"id{i}" for i in range(499))]
    twitch.is_mining_time = lambda: mining
    twitch.inventory = []
    gui = WebGUIManager(twitch)
    gui.broadcast_wanted_items = MagicMock()
    gui.inv.start_batch()
    for cid in ("old", "keep", "new"):
        campaign = _campaign(twitch, _drop(cid))
        campaign.id = cid
        twitch.inventory.append(campaign)
        await gui.inv.add_campaign(campaign)
    emit = AsyncMock()
    monkeypatch.setattr(gui._broadcaster, "emit", emit)
    with patch.object(gui.inv, "_serialize_campaign", wraps=gui.inv._serialize_campaign) as serialize:
        gui.settings.set_campaign_ignored("new", True)
        assert [call.args[0].id for call in serialize.call_args_list] == ["old", "new"]
        gui.broadcast_wanted_items.assert_called_once_with()
    await asyncio.sleep(0)
    assert not any(call.args[0].startswith(("campaign_", "inventory_")) for call in emit.await_args_list)
    await gui.inv.finalize_batch()
    cards = emit.await_args.args[1]["campaigns"]
    assert [card["ignored"] for card in cards] == [False, False, True]
    assert [card["drops"][0]["is_ignored"] for card in cards] == [False, False, True]


def test_set_campaign_ignored_rejects_an_invalid_id_before_saving():
    manager, stored, _ = _manager()
    with pytest.raises(ValueError):
        manager.set_campaign_ignored("../x", True)
    stored.save.assert_not_called()


@pytest.mark.asyncio
async def test_endpoint_reports_fixed_errors():
    request = web_app.IgnoreCampaignRequest(campaign_id="camp", ignored=True)
    manager = SimpleNamespace(settings=SimpleNamespace(set_campaign_ignored=MagicMock(
        side_effect=[{"ignored_campaigns": ["camp"]}, ValueError("x"), OSError("disk")])))
    with patch.object(web_app, "gui_manager", manager):
        assert await web_app.ignore_campaign(request) == {"success": True, "ignored_campaigns": ["camp"]}
        for detail in ("invalid_campaign", "settings_save_failed"):
            with pytest.raises(HTTPException) as error:
                await web_app.ignore_campaign(request)
            assert error.value.detail == detail


def test_request_model_is_strict():
    from pydantic import ValidationError

    for payload in ({"campaign_id": 5, "ignored": True}, {"campaign_id": "c", "ignored": "yes"}):
        with pytest.raises(ValidationError):
            web_app.IgnoreCampaignRequest(**payload)


FRONTEND = pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
SETUP = r"""
const assert = require('node:assert/strict');
const state = {campaigns: {camp: {id: 'camp', ignored: false}},
               translations: {gui: {inventory: {ignore_campaign_error: '<b>failed</b>'}}}};
const toasts = [];
let renders = 0;
function showToast(message, type) { toasts.push([message, type]); }
function renderInventory() { renders++; }
const document = {activeElement: null, getElementById() { return null; }};
const button = {disabled: false, setAttribute() {}};
"""


@FRONTEND
def test_toggle_sends_one_request_and_updates_the_campaign():
    run_javascript(["toggleCampaignIgnored"], SETUP + r"""
(async () => {
    const bodies = [];
    let finish;
    global.fetch = (url, options) => {
        assert.equal(url, '/api/campaigns/ignore');
        bodies.push(JSON.parse(options.body));
        return new Promise(resolve => { finish = resolve; });
    };
    const pending = toggleCampaignIgnored('camp', button);
    assert.equal(button.disabled, true);
    await toggleCampaignIgnored('camp', button);  // ignored while the first is pending
    finish({ok: true, json: async () => ({success: true, ignored_campaigns: ['camp']})});
    await pending;
    assert.deepEqual(bodies, [{campaign_id: 'camp', ignored: true}]);
    assert.equal(state.campaigns.camp.ignored, true);
    assert.deepEqual(toasts, []);
    global.fetch = async () => ({ok: true, json: async () => ({success: true, ignored_campaigns: ['camp']})});
    await toggleCampaignIgnored('camp', button);  // server did not remove it
    assert.equal(state.campaigns.camp.ignored, true);
    assert.deepEqual(toasts, [['<b>failed</b>', 'error']]);
    assert.ok(renders >= 2);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_translations_exist():
    root = Path(__file__).resolve().parents[1]
    for path in (root / "lang").glob("*.json"):
        inventory = json.loads(path.read_text(encoding="utf-8"))["gui"]["inventory"]
        for key in ("ignored_campaign_reason", "ignore_campaign", "unignore_campaign",
                    "ignore_campaign_error"):
            assert inventory[key].strip(), (path.name, key)
