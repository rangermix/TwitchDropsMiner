"""Cover saved auto-claim rules and the real automatic claim entry points."""

import asyncio
import importlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from fastapi import HTTPException

from src.api.gql_client import GQLClient
from src.api.http_client import HTTPClient
from src.config import GQL_OPERATIONS, MAX_EXTRA_MINUTES, ClientType, State
from src.config.settings import AutoClaimPolicy, Settings
from src.core.client import Twitch
from src.exceptions import RequestInvalid
from src.models import DropsCampaign
from src.models.game import Game
from src.services.message_handlers import MessageHandlerService
from src.services.stream_selector import StreamSelector
from src.web.managers.inventory import InventoryManager
from src.web.managers.settings import SettingsManager
from tests.test_imported_session import bundle_data, imported, login, transport
from tests.test_reward_campaigns import _claimable as _reward_claimable
from tests.test_reward_campaigns import _twitch as _reward_twitch
from tests.test_watch_drop_filtering import _campaign, _drop


web_app = importlib.import_module("src.web.app")
CLAIM_RESPONSE = {"data": {"claimDropRewards": {"status": "ELIGIBLE_FOR_ALL"}}}


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    return path


@pytest.fixture
def settings_manager(settings_path, monkeypatch):
    manager = SettingsManager(AsyncMock(), Settings(), MagicMock(), on_change=MagicMock())
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    return manager


async def _save_claim_settings(update):
    response = await web_app.update_settings(web_app.SettingsUpdate(auto_claim=update))
    return response["settings"]


def _earned(drop_data, *, claimed=False):
    return {
        **drop_data,
        "self": {
            "dropInstanceID": f"claim-{drop_data['id']}",
            "isClaimed": claimed,
            "currentMinutesWatched": drop_data["requiredMinutesWatched"],
        },
    }


def test_legacy_settings_keep_automatic_claiming(settings_path):
    settings_path.write_text('{"games_to_watch": ["Test Game"]}', encoding="utf-8")
    settings = Settings()
    campaign = _campaign("campaign", [_earned(_drop("source", "Reward", 30))])
    campaign._twitch.settings = settings

    assert settings.games_to_watch == ["Test Game"]
    assert settings.auto_claim_revision == 0
    assert campaign.timed_drops["source"].can_auto_claim


@pytest.mark.asyncio
async def test_sparse_overrides_persist_and_inherit_from_ids(settings_manager):
    first = _campaign("first", [_drop("first-drop", "First drop", 30)])
    second = _campaign("second", [_drop("second-drop", "Second drop", 30)])
    first.game = Game({"id": "1", "name": "Renamed Game"})
    other_game = _campaign("other", [_drop("other-drop", "Other drop", 30)])
    other_game.game = Game({"id": "2", "name": "Test Game"})
    drops = [next(iter(campaign.drops)) for campaign in (first, second, other_game)]

    def modes():
        restored = Settings()
        for drop in drops:
            drop.campaign._twitch.settings = restored
        return [drop.auto_claim_enabled for drop in drops]

    await _save_claim_settings({"enabled": False, "games": {"1": True}})
    assert modes() == [True, True, False]
    saved = await _save_claim_settings({"campaigns": {"first": False}})
    assert saved["auto_claim_revision"] == 2
    assert saved["auto_claim"] == {
        "enabled": False, "games": {"1": True}, "campaigns": {"first": False}
    }
    assert modes() == [False, True, False]

    await _save_claim_settings({"enabled": True, "games": {"1": False}})
    assert modes() == [False, False, True]
    await _save_claim_settings({"campaigns": {"first": True}})
    assert modes() == [True, False, True]
    await _save_claim_settings({"campaigns": {"first": None}})
    assert modes() == [False, False, True]
    saved = await _save_claim_settings({"games": {"1": None}})
    assert saved["auto_claim"] == {"enabled": True, "games": {}, "campaigns": {}}
    assert saved["auto_claim_revision"] == 6
    assert modes() == [True, True, True]

    unchanged = await _save_claim_settings({"enabled": True})
    assert unchanged["auto_claim_revision"] == 6
    assert settings_manager._on_change.call_count == 6
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("update", [
    None,
    {"enabled": "false"},
    {"enabled": 1},
    {"enabled": None},
    {"unknown": True},
    {"games": []},
    {"games": {" ": True}},
    {"games": {"1": False}, "campaigns": {"first": "true"}},
])
async def test_invalid_policy_api_update_has_no_effect(settings_manager, settings_path, update):
    with pytest.raises(HTTPException) as error:
        await _save_claim_settings(update)

    assert error.value.status_code == 422
    assert settings_manager.get_settings()["auto_claim_revision"] == 0
    assert settings_manager.get_settings()["auto_claim"]["enabled"] is True
    assert not settings_path.exists()
    settings_manager._broadcaster.emit.assert_not_awaited()
    settings_manager._on_change.assert_not_called()


@pytest.mark.asyncio
async def test_failed_save_rolls_back_policy_and_revision(settings_manager, settings_path):
    saved = await _save_claim_settings({"enabled": False, "games": {"1": True}})
    await asyncio.sleep(0)
    snapshot = settings_path.read_bytes()
    settings_manager._broadcaster.emit.reset_mock()
    settings_manager._on_change.reset_mock()

    with (
        patch("src.config.settings.json_save", side_effect=OSError("disk full")),
        pytest.raises(HTTPException) as error,
    ):
        await _save_claim_settings({"games": {"1": None}, "campaigns": {"first": False}})

    assert error.value.status_code == 500
    assert settings_manager.get_settings()["auto_claim"] == saved["auto_claim"]
    assert settings_manager.get_settings()["auto_claim_revision"] == saved["auto_claim_revision"]
    assert settings_path.read_bytes() == snapshot
    settings_manager._broadcaster.emit.assert_not_awaited()
    settings_manager._on_change.assert_not_called()


@pytest.mark.asyncio
async def test_websocket_holds_claim_and_keeps_independent_rewards_mineable():
    source = _drop("source", "Reward", 30)
    dependent = _drop("dependent", "Next reward", 30, precondition_drop_ids=["source"])
    successor = _drop("successor", "Last reward", 30, precondition_drop_ids=["dependent"])
    independent = _drop("independent", "Separate reward", 30)
    campaign = _campaign("campaign", [source, dependent, successor, independent])
    twitch = campaign._twitch
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": False})
    twitch.settings.games_to_watch = [campaign.game.name]
    twitch.settings.mining_benefits = {"DIRECT_ENTITLEMENT": True}
    twitch._drops = campaign.timed_drops
    twitch.gql_request = AsyncMock(return_value=CLAIM_RESPONSE)
    twitch.watching_channel.get_with_default.return_value = SimpleNamespace(id=9)
    broadcaster = AsyncMock()
    twitch.gui.inv = InventoryManager(broadcaster, MagicMock())
    await twitch.gui.inv.add_campaign(campaign)
    drop = twitch._drops["source"]
    drop.real_current_minutes = 29
    drop.extra_current_minutes = 1
    assert not drop.claim_held
    assert drop.can_earn()

    websocket = MessageHandlerService(twitch)
    event = {
        "type": "drop-claim", "data": {"drop_id": "source", "drop_instance_id": "claim-source"}
    }
    with patch("src.services.message_handlers.asyncio.sleep", new_callable=AsyncMock) as wait:
        await websocket.process_drops(42, event)
        await websocket.process_drops(42, event)
        wait.assert_not_awaited()

    inventory = twitch.gui.inv.get_campaigns()[0]
    by_id = {entry["id"]: entry for entry in inventory["drops"]}
    assert inventory["game_id"] == "1"
    assert inventory["claimed_drops"] == 0
    assert by_id["source"]["current_minutes"] == 30
    assert by_id["source"]["claim_held"] and by_id["source"]["can_claim"]
    assert by_id["dependent"]["waiting_for_claim"] and by_id["successor"]["waiting_for_claim"]
    assert not by_id["independent"]["waiting_for_claim"]
    assert not drop.can_auto_claim and not drop.can_earn()
    assert not twitch._drops["dependent"].can_earn()
    assert not twitch._drops["successor"].can_earn()
    assert twitch._drops["independent"].can_earn()
    tree = StreamSelector().get_wanted_game_tree(twitch.settings, [campaign])
    assert [entry["id"] for entry in tree[0]["campaigns"][0]["drops"]] == ["independent"]
    assert not await drop.claim()
    twitch.gql_request.assert_not_awaited()
    twitch.print.assert_not_called()
    twitch.drop_history.record.assert_not_called()
    twitch.request_games_update.assert_called_once_with()
    await asyncio.sleep(0)


def _campaign_payload(drops):
    return {
        "id": "campaign",
        "name": "Test Campaign",
        "game": {"id": "1", "name": "Test Game"},
        "self": {"isAccountConnected": True},
        "accountLinkURL": "https://example.test/link",
        "startAt": "2026-01-01T00:00:00Z",
        "endAt": "2099-01-01T00:00:00Z",
        "status": "ACTIVE",
        "allow": {"channels": [], "isEnabled": True},
        "timeBasedDrops": drops,
    }


@pytest.fixture
def twitch_client(tmp_path, settings_path, monkeypatch):
    monkeypatch.setattr("src.core.client.DATA_DIR", tmp_path)
    twitch = Twitch(Settings())
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": False})
    twitch.gui = MagicMock()
    twitch.gui.inv.add_campaign = AsyncMock()
    twitch.gui.inv.finalize_batch = AsyncMock()
    twitch.gui.broadcast_wanted_items_now = AsyncMock()
    return twitch


@pytest.mark.asyncio
async def test_inventory_refresh_keeps_new_claim_event_and_reconciles_manual_claim(twitch_client):
    twitch = twitch_client
    source = _drop("source", "Reward", 30)
    dependent = _drop("dependent", "Next reward", 30, precondition_drop_ids=["source"])
    twitch._inventory_service.fetch_reward_campaigns = AsyncMock(return_value=[])
    twitch._maintenance_service.run_maintenance_task = AsyncMock()
    fetching_campaigns, campaigns_ready = asyncio.Event(), asyncio.Event()
    hold_response = False

    async def request(operation):
        if operation is GQL_OPERATIONS["Inventory"]:
            return {"data": {"currentUser": {"inventory": {
                "dropCampaignsInProgress": [payload], "gameEventDrops": [],
            }}}}
        assert operation is GQL_OPERATIONS["Campaigns"]
        if hold_response:
            fetching_campaigns.set()
            await campaigns_ready.wait()
        return {"data": {"currentUser": {"dropCampaigns": []}}}

    twitch.gql_request = AsyncMock(side_effect=request)
    payload = _campaign_payload([source, dependent])
    await twitch.fetch_inventory()
    original = twitch._drops["source"]
    assert not original.claim_held

    hold_response = True
    reload_inventory = asyncio.create_task(twitch.fetch_inventory())
    try:
        await asyncio.wait_for(fetching_campaigns.wait(), 2)
        await twitch._message_handler_service.process_drops(42, {
            "type": "drop-claim", "data": {"drop_id": "source", "drop_instance_id": "claim-source"}
        })
        campaigns_ready.set()
        await asyncio.wait_for(reload_inventory, 2)
    finally:
        reload_inventory.cancel()
        await asyncio.gather(reload_inventory, return_exceptions=True)

    assert twitch._drops["source"] is not original
    assert twitch._drops["source"].claim_held
    assert twitch._drops["dependent"].waiting_for_claim

    hold_response = False
    payload = _campaign_payload([_earned(source, claimed=True), dependent])
    await twitch.fetch_inventory()
    assert twitch._drops["source"].is_claimed
    assert not twitch._drops["source"].claim_held
    assert not twitch._drops["dependent"].waiting_for_claim
    assert twitch._drops["dependent"].can_earn()
    if twitch._mnt_task is not None:
        await twitch._mnt_task


@pytest.mark.asyncio
async def test_reload_keeps_an_uncredited_cutoff_until_twitch_credits_minutes(twitch_client):
    twitch = twitch_client
    twitch._inventory_service.fetch_reward_campaigns = AsyncMock(return_value=[])
    twitch._maintenance_service.run_maintenance_task = AsyncMock()
    minutes = [10]

    async def request(operation):
        if operation is GQL_OPERATIONS["Inventory"]:
            drop = {**_drop("source", "Reward", 30), "self": {
                "dropInstanceID": None, "isClaimed": False, "currentMinutesWatched": minutes[0],
            }}
            return {"data": {"currentUser": {"inventory": {
                "dropCampaignsInProgress": [_campaign_payload([drop])], "gameEventDrops": [],
            }}}}
        return {"data": {"currentUser": {"dropCampaigns": []}}}

    twitch.gql_request = AsyncMock(side_effect=request)
    await twitch.fetch_inventory()
    for _ in range(2):  # Twitch credited nothing in two cutoffs
        assert twitch._drops["source"].can_earn()
        twitch._drops["source"].extra_current_minutes = MAX_EXTRA_MINUTES - 1
        assert twitch._drops["source"]._bump_minutes(None)
        await twitch.fetch_inventory()
    assert not twitch._drops["source"].can_earn()
    minutes[0] = 11
    await twitch.fetch_inventory()
    assert twitch._drops["source"].can_earn()
    if twitch._mnt_task is not None:
        await twitch._mnt_task


@pytest.mark.asyncio
async def test_reenabling_auto_claim_wakes_inventory_claim_sweep(twitch_client):
    twitch = twitch_client
    campaign = DropsCampaign(twitch, _campaign_payload([_earned(_drop("source", "Reward", 30))]), {})
    twitch.inventory = [campaign]
    twitch._ensure_api_clients = MagicMock()
    twitch.websocket = MagicMock(start=AsyncMock())
    twitch.get_auth = AsyncMock(return_value=SimpleNamespace(user_id=42))
    twitch.fetch_inventory = AsyncMock()
    twitch._watch_service.watch_loop = AsyncMock()
    twitch.gql_request = AsyncMock(return_value=CLAIM_RESPONSE)
    twitch.drop_history = MagicMock()
    manager = SettingsManager(AsyncMock(), twitch.settings, MagicMock(), on_change=twitch.request_games_update)

    swept = asyncio.Event()
    original_change = twitch.change_state

    def change_state(state):
        if state is State.CHANNELS_CLEANUP:
            original_change(State.IDLE)
            swept.set()
        else:
            original_change(state)

    twitch.change_state = change_state
    run = asyncio.create_task(twitch._run())
    try:
        await asyncio.wait_for(swept.wait(), 2)
        twitch.gql_request.assert_not_awaited()
        assert campaign.timed_drops["source"].claim_held

        swept.clear()
        manager.update_settings({"auto_claim": {"campaigns": {"campaign": True}}})
        await asyncio.wait_for(swept.wait(), 2)
        assert campaign.timed_drops["source"].is_claimed
        twitch.gql_request.assert_awaited_once()
        twitch.drop_history.record.assert_called_once_with(campaign.timed_drops["source"], campaign)
    finally:
        twitch.close()
        await asyncio.wait_for(run, 2)
        await twitch._stop_mining_schedule()
        twitch.stop_watching()


@pytest.mark.asyncio
async def test_sitewide_claim_waits_without_consuming_the_claim_attempt():
    twitch = _reward_twitch(auto_claim=AutoClaimPolicy.merge({"enabled": False}))
    campaign = _reward_claimable(twitch, 0)
    drop = next(iter(campaign.drops))
    twitch.gql_request.return_value = CLAIM_RESPONSE

    assert drop.claim_held
    assert not await drop.claim()
    twitch.gql_request.assert_not_awaited()

    twitch.settings.auto_claim["campaigns"][campaign.id] = True
    assert drop.can_auto_claim
    assert await drop.claim()
    twitch.gql_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_claim_stays_ineligible_after_enabling_auto_claim():
    campaign = _campaign("campaign", [_earned(_drop("source", "Reward", 30))])
    drop = campaign.timed_drops["source"]
    campaign.ends_at = datetime.now(UTC) - timedelta(days=2)
    twitch = campaign._twitch
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": False})
    twitch.gql_request = AsyncMock(return_value=CLAIM_RESPONSE)
    assert not drop.claim_held

    twitch.settings.auto_claim["enabled"] = True
    assert not drop.can_auto_claim
    assert not await drop.claim()
    twitch.gql_request.assert_not_awaited()


def _http_reply(payload):
    return SimpleNamespace(
        status=200, read=AsyncMock(return_value=b""), json=AsyncMock(return_value=payload),
        release=MagicMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_layer", ["gql_client", "http_client"])
@pytest.mark.parametrize("disable", [False, True])
async def test_in_flight_claim_retry_rechecks_policy(twitch_client, monkeypatch, retry_layer, disable):
    twitch = twitch_client
    campaign = DropsCampaign(twitch, _campaign_payload([_earned(_drop("source", "Reward", 30))]), {})
    drop = campaign.timed_drops["source"]
    twitch.settings.auto_claim = AutoClaimPolicy.merge({})
    twitch.drop_history = MagicMock()
    if retry_layer == "gql_client":
        initial_failure = _http_reply({"errors": [{"message": "service unavailable"}]})
    else:
        initial_failure = aiohttp.ClientConnectionError("test failure")
    session = SimpleNamespace(
        timeout=aiohttp.ClientTimeout(total=1),
        request=AsyncMock(side_effect=[initial_failure, _http_reply(CLAIM_RESPONSE)]),
    )
    http = HTTPClient(twitch.settings, twitch.gui, twitch, ClientType.ANDROID_APP)
    http.get_session = AsyncMock(return_value=session)
    auth = SimpleNamespace(validate=AsyncMock(return_value=SimpleNamespace(
        browser_active=False, headers=lambda **kwargs: {},
    )))
    twitch.gql_request = GQLClient(http, auth, ClientType.ANDROID_APP).request

    async def during_backoff(_delay):
        if disable:
            twitch.settings.auto_claim["enabled"] = False

    retry_sleep = AsyncMock(side_effect=during_backoff)
    monkeypatch.setattr(f"src.api.{retry_layer}.asyncio", SimpleNamespace(sleep=retry_sleep))

    assert await drop.claim() is not disable
    assert drop.claim_held is disable
    assert session.request.await_count == (1 if disable else 2)
    assert twitch.drop_history.record.call_count == (0 if disable else 1)
    retry_sleep.assert_awaited_once()
    for call in session.request.await_args_list:
        operation = call.kwargs["json"]
        assert set(operation) == {"operationName", "variables", "extensions"}


@pytest.mark.asyncio
@pytest.mark.parametrize("inventory_rebuilt", [False, True])
async def test_canceled_websocket_retry_preserves_claim_ready_progress(twitch_client, inventory_rebuilt):
    twitch = twitch_client
    twitch.settings.auto_claim = AutoClaimPolicy.merge({})
    twitch.drop_history = MagicMock()
    payload = _campaign_payload([_drop("source", "Reward", 30)])
    campaign = DropsCampaign(twitch, payload, {})
    twitch._drops.update(campaign.timed_drops)
    original = twitch._drops["source"]

    async def claim_canceled(operation):
        assert operation["operationName"] == "DropsPage_ClaimDropRewards"
        twitch.settings.auto_claim["enabled"] = False
        if inventory_rebuilt:
            rebuilt = DropsCampaign(twitch, payload, {})
            twitch._drops.update(rebuilt.timed_drops)
        raise RequestInvalid()

    twitch.gql_request = AsyncMock(side_effect=claim_canceled)
    with patch("src.services.message_handlers.asyncio.sleep", new_callable=AsyncMock) as wait:
        await twitch._message_handler_service.process_drops(42, {
            "type": "drop-claim", "data": {"drop_id": "source", "drop_instance_id": "claim-source"}
        })
        wait.assert_not_awaited()

    drop = twitch._drops["source"]
    assert (drop is not original) is inventory_rebuilt
    assert drop.claim_held and drop.current_minutes == drop.required_minutes
    assert not drop.is_claimed
    twitch.gql_request.assert_awaited_once()
    twitch.drop_history.record.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("sitewide", [False, True])
async def test_claim_disabled_while_waiting_for_imported_session(twitch_client, tmp_path, sitewide):
    twitch = twitch_client
    twitch.settings.auto_claim = AutoClaimPolicy.merge({})
    twitch.drop_history = MagicMock()
    campaign = _reward_claimable(twitch, 0) if sitewide else DropsCampaign(
        twitch, _campaign_payload([_earned(_drop("source", "Reward", 30))]), {}
    )
    drop = next(iter(campaign.drops))
    mock_transport = transport()
    browser = imported(tmp_path, [1000], mock_transport)
    await browser.install(bundle_data())
    identity = await browser.authenticate(login())
    mock_transport.request = AsyncMock(return_value=CLAIM_RESPONSE)
    twitch._browser = browser
    auth = SimpleNamespace(validate=AsyncMock(return_value=SimpleNamespace(
        browser_active=True, _twitch=twitch,
    )))
    twitch.gql_request = GQLClient(MagicMock(), auth, ClientType.WEB).request

    authenticating, authenticated = asyncio.Event(), asyncio.Event()

    async def wait_for_session(_login):
        authenticating.set()
        await authenticated.wait()
        return identity

    browser.authenticate = wait_for_session
    pending_claim = asyncio.create_task(drop.claim())
    try:
        await asyncio.wait_for(authenticating.wait(), 2)
        twitch.settings.auto_claim["enabled"] = False
        authenticated.set()
        assert not await asyncio.wait_for(pending_claim, 2)
        assert drop.claim_held
        mock_transport.request.assert_not_awaited()
        twitch.drop_history.record.assert_not_called()

        twitch.settings.auto_claim["enabled"] = True
        assert await drop.claim()
        mock_transport.request.assert_awaited_once()
    finally:
        pending_claim.cancel()
        await asyncio.gather(pending_claim, return_exceptions=True)
