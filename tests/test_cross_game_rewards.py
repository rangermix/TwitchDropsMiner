"""Strict Mining list exceptions must never admit a whole game for one reward."""

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.config import MAX_EXTRA_MINUTES, State
from src.config.reward_priority import RewardPriority
from src.config.settings import Settings, default_settings
from src.core.client import Twitch
from src.models.drop import DropClaimLedger
from src.services.campaign_alert_service import CampaignEndingAlerts
from src.services.channel_service import ChannelService
from src.services.inventory_service import InventoryService
from src.services.stream_selector import StreamSelector
from src.services.watch_service import WatchService
from src.web.app import SettingsUpdate
from src.web.gui_manager import WebGUIManager
from src.web.managers.settings import SettingsManager
from tests.test_priority_fallback import _campaign, _channel, _drop, _names, _settings


def strict(*games, types=("BADGE",), **kwargs):
    return _settings(*games, priority_list_only=True, cross_game_rewards=list(types),
                     mining_benefits=dict.fromkeys(RewardPriority.TYPES, True), **kwargs)


@pytest.mark.parametrize("kind", ["BADGE", "EMOTE", "UNKNOWN"])
def test_only_selected_enabled_types_are_added_after_explicit_games(kind):
    settings = strict("FIRST", types=[kind], excluded_games=["FIRst", "Straße"],
                      reward_priority=list(RewardPriority.TYPES))
    inventory = [
        _campaign("unlisted", "Extra", game_id=2, settings=settings, drops=[
            _drop(key, benefit_type=key) for key in RewardPriority.TYPES
        ]),
        _campaign("excluded", "STRASSE", game_id=3, settings=settings,
                  drops=[_drop(kind, benefit_type=kind)]),
        _campaign("selected", "First", settings=settings),
    ]
    selector = StreamSelector()
    tree = selector.get_wanted_game_tree(settings, inventory)
    assert _names(tree) == ["FIRST", "Extra"]
    assert [d["id"] for d in tree[1]["campaigns"][0]["drops"]] == [kind]
    assert settings.games_to_watch == ["FIRST"]
    settings.mining_benefits[kind] = False
    assert _names(selector.get_wanted_game_tree(settings, inventory)) == ["FIRST"]
    settings.priority_list_only = False
    assert _names(selector.get_wanted_game_tree(settings, inventory)) == ["FIRST", "Extra"]
    assert len(selector.get_wanted_game_tree(settings, inventory)[1]["campaigns"][0]["drops"]) == 3


def test_closed_or_ineligible_branches_cannot_admit_unrelated_items():
    settings = strict(types=["BADGE", "UNKNOWN"], drop_name_blacklist=["ignored"])
    now = datetime.now(UTC)
    inventory = [
        _campaign("mixed", "Extra", settings=settings, drops=[
            _drop("item"), _drop("ignored badge", benefit_type="BADGE"),
            _drop("subscribe", benefit_type="BADGE", required_minutes=0),
            _drop("future", benefit_type="BADGE", starts_at=(now + timedelta(hours=4)).isoformat()),
            _drop("expired", benefit_type="BADGE", ends_at=(now - timedelta(hours=1)).isoformat()),
            _drop("missing", benefit_type="BADGE", precondition_drop_ids=["absent"]),
        ]),
        _campaign("unlinked", "Unlinked", game_id=2, settings=settings, linked=False,
                  drops=[_drop("other", benefit_type="UNKNOWN")]),
    ]
    selector = StreamSelector()
    assert selector.get_wanted_games(settings, inventory) == []
    settings.allow_unlinked_campaigns = True
    assert selector.get_wanted_games(settings, inventory) == [inventory[1].game]
    assert inventory[1].first_drop.claim_requires_account_link


def test_mixed_activity_targets_real_prerequisites_then_leaves_ordinary_rewards_alone():
    settings = strict()
    badge = _drop("badge", benefit_type="BADGE", precondition_drop_ids=["gate"])
    badge["benefitEdges"] += _drop("gift")["benefitEdges"]
    mixed = _campaign("mixed", "Extra", settings=settings, acl=[1], drops=[
        _drop("unrelated", required_minutes=1), _drop("gate"), badge,
        _drop("remaining", precondition_drop_ids=["badge"]),
    ])
    other = _campaign("other", "Extra", settings=settings, acl=[2])
    twitch = mixed._twitch
    twitch.inventory = [other, mixed]
    twitch._drops = mixed.timed_drops
    selector = StreamSelector()
    twitch.wanted_games = selector.get_wanted_games(settings, twitch.inventory)
    assert twitch.wanted_games == [mixed.game]
    queued = selector.get_wanted_game_tree(settings, twitch.inventory)[0]["campaigns"]
    assert [c["id"] for c in queued] == ["mixed"]
    assert [d["benefits"] for d in queued[0]["drops"]] == [["Reward badge"]]
    target, unrelated = [_channel(twitch, i, {"id": "1", "name": "Extra"}) for i in (1, 2)]
    twitch.watching_channel.get_with_default.return_value = target
    watch = WatchService(twitch)
    assert watch.can_watch(target)
    assert not watch.can_watch(unrelated)
    assert not watch.can_watch(target, drop=mixed.timed_drops["unrelated"])
    assert ChannelService(twitch).mineable_drops(target) == {("mixed", "gate")}
    assert mixed.first_drop.id == "gate"
    mixed.timed_drops["gate"].is_claimed = True
    assert mixed.first_drop.id == "badge"
    assert InventoryService(twitch).get_active_campaign(target) is mixed
    mixed.timed_drops["badge"].is_claimed = True
    assert not mixed.finished
    assert not watch.can_watch(target)
    assert not watch.can_watch(unrelated)
    assert selector.get_wanted_games(settings, twitch.inventory) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("following_type", ["BADGE", "DIRECT_ENTITLEMENT"])
async def test_pending_claim_only_keeps_a_chain_open_for_another_target(following_type):
    settings = strict()
    campaign = _campaign("mixed", "Extra", settings=settings, drops=[
        _drop("badge", benefit_type="BADGE"),
        _drop("next", benefit_type=following_type, precondition_drop_ids=["badge"]),
    ])
    first = campaign.timed_drops["badge"]
    ledger = DropClaimLedger()
    first._ledger = ledger
    try:
        first.report_twitch_minutes(first.required_minutes)
        assert first.automatic_claim_expected
        assert first.claim_unlocks_next is (following_type == "BADGE")
        assert campaign.can_earn() is (following_type == "BADGE")
    finally:
        ledger.clear()


def test_reminder_uses_only_cross_game_targets_and_rechecks_dependencies(tmp_path):
    settings = strict()
    campaign = _campaign("mixed", "Extra", settings=settings, drops=[
        _drop("gate"), _drop("ordinary"), _drop("badge", benefit_type="BADGE", precondition_drop_ids=["gate"]),
    ], ends_at=datetime.now(UTC) + timedelta(hours=1))
    twitch = campaign._twitch
    twitch.inventory = [campaign]
    twitch.wanted_games = [campaign.game]
    alerts = CampaignEndingAlerts(twitch, tmp_path)
    assert alerts.due() == [(campaign, 1)]
    campaign.timed_drops["gate"].claim_refused = True
    assert not alerts.due()
    assert not campaign.can_earn()


def test_unrelated_estimate_cutoff_cannot_interrupt_a_badge():
    settings = strict()
    campaign = _campaign("mixed", "Extra", settings=settings, drops=[
        _drop("item", required_minutes=60), _drop("badge", benefit_type="BADGE"),
    ])
    item, badge = campaign.drops
    channel = _channel(campaign._twitch, 1, {"id": "1", "name": "Extra"})
    item.extra_current_minutes = MAX_EXTRA_MINUTES - 1
    campaign.bump_minutes(channel)
    assert badge.extra_current_minutes == 1
    assert item.extra_current_minutes == MAX_EXTRA_MINUTES - 1
    campaign._twitch.change_state.assert_not_called()
    item.report_twitch_minutes(3)
    assert item.real_current_minutes == 3  # Twitch can still credit incidental rewards.


@pytest.mark.parametrize("nested", [False, True])
def test_late_prerequisite_cannot_admit_an_unreachable_reward(nested):
    settings = strict()
    now = datetime.now(UTC)
    deadline = (now + timedelta(hours=1)).isoformat()
    drops = [_drop("open"), _drop("late", starts_at=(now + timedelta(hours=5)).isoformat())]
    if nested:
        drops += [
            _drop("gate", has_benefit=False, ends_at=deadline, precondition_drop_ids=["open", "late"]),
            _drop("badge", benefit_type="BADGE", precondition_drop_ids=["gate"]),
        ]
    else:
        drops += [_drop("badge", benefit_type="BADGE", ends_at=deadline, precondition_drop_ids=["open", "late"])]
    campaign = _campaign("mixed", "Extra", settings=settings, drops=drops)
    assert not StreamSelector().get_wanted_games(settings, [campaign])
    assert not campaign.can_earn()
    # A real, already-claimed prerequisite no longer delays the rest of the chain.
    campaign.timed_drops["late"].is_claimed = True
    assert StreamSelector().get_wanted_games(settings, [campaign]) == [campaign.game]
    assert campaign.first_drop.id == "open"


@pytest.mark.asyncio
async def test_paused_changes_refresh_the_queue_without_resuming_mining():
    twitch = object.__new__(Twitch)
    twitch.settings = SimpleNamespace(**copy.deepcopy(default_settings), save=MagicMock())
    twitch.inventory = [_campaign("extra", "Extra", settings=twitch.settings,
                                  drops=[_drop("badge", benefit_type="BADGE")])]
    twitch._state = State.IDLE
    twitch._state_change = asyncio.Event()
    twitch._schedule_changed = asyncio.Event()
    twitch._inventory_loaded = True
    twitch.is_mining_time = MagicMock(return_value=False)
    gui = WebGUIManager(twitch)
    gui._broadcaster.emit = AsyncMock()
    gui.inv.refresh_campaigns = MagicMock()
    for types, expected in [(["BADGE"], ["Extra"]), ([], [])]:
        gui.settings.update_settings({"cross_game_rewards": types})
        twitch._activate_pending_games_update()
        await asyncio.sleep(0)
        assert twitch._state is State.IDLE
        assert twitch._games_update_pending
        updates = [call.args[1] for call in gui._broadcaster.emit.await_args_list
                   if call.args[0] == "wanted_items_update"]
        assert [_names(tree) for tree in updates] == [expected]
        gui.inv.refresh_campaigns.assert_not_called()
        gui._broadcaster.emit.reset_mock()


@pytest.mark.asyncio
@pytest.mark.parametrize("mining", [True, False])
async def test_ignore_and_undo_publish_one_current_cross_game_queue(mining):
    settings = SimpleNamespace(**copy.deepcopy(default_settings), save=MagicMock())
    settings.cross_game_rewards = ["BADGE"]
    campaign = _campaign("extra", "Extra", settings=settings, drops=[_drop("badge", benefit_type="BADGE")])
    twitch = campaign._twitch
    twitch.inventory = [campaign]
    twitch.is_mining_time.return_value = mining
    gui = WebGUIManager(twitch)
    gui._broadcaster.emit = AsyncMock()
    await gui.inv.add_campaign(campaign)
    gui._broadcaster.emit.reset_mock()
    for ignored in (True, False):
        with patch.object(gui, "broadcast_wanted_items", wraps=gui.broadcast_wanted_items) as publish:
            gui.settings.set_campaign_ignored("extra", ignored)
            gui.settings.set_campaign_ignored("extra", ignored)  # idempotent retries
            publish.assert_called_once_with()
        # The synchronous snapshot must also be ready before the mining loop next runs.
        assert gui.inv.get_campaigns()[0]["ignored"] is ignored
        await asyncio.sleep(0)
        updates = [call.args[1] for call in gui._broadcaster.emit.await_args_list
                   if call.args[0] == "wanted_items_update"]
        assert [_names(tree) for tree in updates] == [[] if ignored else ["Extra"]]
        gui._broadcaster.emit.reset_mock()


@pytest.mark.parametrize("ordered", [False, True])
def test_explicit_special_event_precedes_cross_game_badge_even_on_same_stream(ordered):
    settings = strict("Selected", reward_priority=list(RewardPriority.TYPES) if ordered else [])
    selected = _campaign("special", "Selected", settings=settings, game_id=509663, acl=[1])
    fallback = _campaign("other", "Extra", settings=settings,
                         drops=[_drop("badge", benefit_type="BADGE", required_minutes=1)])
    twitch = selected._twitch
    twitch.inventory = [fallback, selected]
    twitch.wanted_games = StreamSelector().get_wanted_games(settings, twitch.inventory)
    shared, other = [_channel(twitch, i, {"id": "1", "name": "Extra"}) for i in (1, 2)]
    twitch.watching_channel.get_with_default.return_value = shared
    channels = ChannelService(twitch)
    assert channels.get_mining_priority(shared) < channels.get_mining_priority(other)
    assert InventoryService(twitch).get_active_campaign(shared) is selected


@pytest.mark.parametrize("invalid", [-1, 2**53])
def test_saved_mining_exceptions_remain_editable_after_a_bad_revision(invalid):
    stored = copy.deepcopy(default_settings)
    stored.update(
        cross_game_rewards=["BADGE"], cross_game_rewards_revision=invalid,
        excluded_games=["Keep excluded"], excluded_games_revision=invalid,
        preferred_channels=["one"], preferred_channels_revision=7,
    )
    with patch("src.config.settings.json_load", return_value=stored):
        settings = Settings()
    assert (settings.cross_game_rewards, settings.cross_game_rewards_revision) == (["BADGE"], 0)
    assert (settings.excluded_games, settings.excluded_games_revision) == (["Keep excluded"], 0)
    assert (settings.preferred_channels, settings.preferred_channels_revision) == (["one"], 7)


def test_cross_game_settings_default_round_trip_and_validation():
    stored = copy.deepcopy(default_settings)
    stored.pop("cross_game_rewards", None)
    with patch("src.config.settings.json_load", return_value=stored), patch("src.config.settings.json_save") as save:
        settings = Settings()
        assert settings.cross_game_rewards == []
        settings.cross_game_rewards = ["EMOTE", "UNKNOWN"]
        settings.save()
        assert save.call_args.args[1]["cross_game_rewards"] == ["EMOTE", "UNKNOWN"]
    for invalid in (["DIRECT_ENTITLEMENT"], ["UNKNOWN", "UNKNOWN"], ["BADGE", 1], "BADGE"):
        with pytest.raises(ValueError):
            SettingsUpdate(cross_game_rewards=invalid)


@pytest.mark.asyncio
async def test_bad_settings_and_write_failure_do_not_change_selection():
    stored = SimpleNamespace(**copy.deepcopy(default_settings), save=MagicMock())
    changed = MagicMock()
    manager = SettingsManager(SimpleNamespace(emit=AsyncMock()), stored, MagicMock(), changed)
    with pytest.raises(ValueError):
        manager.update_settings({"cross_game_rewards": ["DIRECT_ENTITLEMENT"], "games_to_watch": ["Game"]})
    assert stored.games_to_watch == []
    stored.save.assert_not_called()
    stored.save.side_effect = OSError("synthetic write failure")
    with pytest.raises(OSError):
        manager.update_settings({"cross_game_rewards": ["EMOTE"]})
    assert stored.cross_game_rewards == []
    assert stored.cross_game_rewards_revision == 0
    changed.assert_not_called()
    stored.save.side_effect = None
    assert manager.update_settings({"cross_game_rewards": ["EMOTE"]})["cross_game_rewards"] == ["EMOTE"]
    assert stored.cross_game_rewards_revision == 1
    changed.assert_called_once()
