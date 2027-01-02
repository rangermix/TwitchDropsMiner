"""An excluded game is browsable on demand, never an automatic candidate."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import State
from src.config.settings import default_settings
from src.models.channel import Channel
from src.models.game import Game
from src.services.idle_watch import IdleChannel
from src.web import app as web
from tests.test_banned_channels import _ban_response
from tests.test_chat_presence import Chat
from tests.test_priority_fallback import _campaign, _drop
from tests.test_reward_campaigns import OTHER, _build, _channel
from tests.test_watched_channel_recovery import GAME, LIVE, _reloading_miner


@pytest.fixture
def excluded(tmp_path, monkeypatch):
    client, _ = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client._state = State.IDLE
    client.watching_channel.clear()
    client.wanted_games = []
    vars(client.settings).update(deepcopy(default_settings))
    client.settings.games_to_watch = []
    client.settings.excluded_games = ["TEST GAME"]
    client.settings.priority_list_only = False
    campaign = _campaign("eligible", GAME["name"], settings=client.settings)
    client.inventory = [campaign]
    client._campaigns = {campaign.id: campaign}
    client._drops = dict(campaign.timed_drops)
    client._campaign_alerts = MagicMock()
    client.manual_channels.refresh()
    client.get_live_streams.return_value = [_channel(client, GAME, drops_enabled=True)]
    return client


@pytest.mark.asyncio
async def test_browse_does_not_track_or_watch_and_explicit_pick_starts_from_idle(excluded):
    client = excluded
    picker = client.manual_channels
    before = deepcopy(vars(client.settings))
    assert client.get_manual_mode_info()["excluded_games"] == [{"id": 1, "name": GAME["name"]}]
    client.get_live_streams.assert_not_awaited()
    chosen, = await picker.lookup(1)
    assert not client.channels and not client.wanted_games
    assert not client.can_watch(chosen) and not client.is_manual_mode()
    client.websocket.add_topics.assert_not_called()
    assert await picker.lookup(1, 999) is None
    assert not client._games_update_pending
    assert await picker.lookup(1, chosen.id) == [chosen]
    await asyncio.wait_for(client._run(), 2)
    assert client.watching_channel.get_with_default(None) is chosen
    assert client.channels == {chosen.id: chosen}
    assert client._inventory_service.get_active_campaign(chosen) is client.inventory[0]
    assert client.can_watch(chosen, drop=client.inventory[0].first_drop)
    assert not client.wanted_games and vars(client.settings) == before
    sibling = _channel(client, GAME, channel_id=2, drops_enabled=True)
    assert not client.can_watch(sibling) and not client.should_switch(sibling)
    chosen._stream = None
    assert not client.can_keep_watching(chosen)
    assert not client.can_keep_watching(sibling)
    client.exit_manual_mode("offline")
    assert not client.is_manual_mode()
    assert not client.watching_channel.has_value()
    assert not client.can_watch(sibling)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "paused", "resume", "reset", "hours", "logout", "disabled", "stale", "ended", "banned", "offline",
])
async def test_late_selection_cannot_bypass_current_eligibility(excluded, change):
    client = excluded
    channel, = await client.manual_channels.lookup(1)

    async def discover(*args, **kwargs):
        if change == "paused":
            client._paused = True
        elif change == "resume":
            client.set_paused(True)
            client.set_paused(False)
        elif change == "reset":
            client.clear_manual_mode("newer selection")
        elif change == "hours":
            client.is_mining_time = lambda: False
        elif change == "logout":
            client._changing_auth = True
        elif change == "disabled":
            client.settings.mining_benefits = {"DIRECT_ENTITLEMENT": False}
        elif change == "stale":
            client.settings.excluded_games.clear()
        elif change == "ended":
            client.inventory[0].ends_at = datetime.now(UTC) - timedelta(seconds=1)
        elif change == "banned":
            channel.update_ban_status(_ban_response(1, {"isPermanent": True}))
        elif change == "offline":
            channel._stream = None
        return [channel]

    client.get_live_streams.side_effect = discover
    assert await client.manual_channels.lookup(1, channel.id) is None
    assert not client.is_manual_mode() and not client._games_update_pending


@pytest.mark.asyncio
async def test_cache_and_account_cleanup_drain_pending_lookup(excluded):
    started = asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    excluded.get_live_streams.side_effect = slow
    pick = asyncio.create_task(excluded.manual_channels.lookup(1, 1))
    await asyncio.wait_for(started.wait(), 1)
    assert await excluded.manual_channels.lookup(1) is None
    await excluded._stop_channel_tasks()
    with pytest.raises(asyncio.CancelledError):
        await pick
    assert not excluded._channel_tasks and not excluded.is_manual_mode()


@pytest.mark.asyncio
async def test_preview_checks_acl_without_mutating_tracked_channels(excluded):
    client = excluded
    campaign = _campaign("acl", GAME["name"], settings=client.settings, acl=(1,))
    client.inventory = [campaign]
    client.gql_request = AsyncMock(return_value=LIVE)
    candidate, = await client.manual_channels.lookup(1)
    assert candidate.id == 1 and candidate.online
    assert not next(iter(campaign.allowed_channels)).online
    client.get_live_streams.assert_not_awaited()
    assert not client.channels
    client._channel_service.filter_banned_channels.return_value = []
    client._channel_service.filter_banned_channels.side_effect = None
    assert await client.manual_channels.lookup(1, 1) is None


@pytest.mark.parametrize("policy", ["strict", "listed", "ignored", "not_linked", "upcoming", "ended"])
def test_preview_only_lists_currently_eligible_exclusions(excluded, policy):
    client = excluded
    if policy == "strict":
        client.settings.priority_list_only = True
    elif policy == "listed":
        client.settings.games_to_watch = [GAME["name"].lower()]
    elif policy == "ignored":
        client.settings.drop_name_blacklist = ["reward"]
    elif policy == "not_linked":
        client.inventory = [_campaign("locked", GAME["name"], settings=client.settings, linked=False)]
    elif policy == "upcoming":
        client.inventory[0].starts_at = datetime.now(UTC) + timedelta(minutes=5)
    elif policy == "ended":
        client.inventory[0].ends_at = datetime.now(UTC) - timedelta(seconds=1)
    client.manual_channels.refresh()
    assert not client.manual_channels.games
    assert client.get_manual_mode_info() == {"active": False}


@pytest.mark.asyncio
async def test_same_game_hand_pick_survives_exclusion(excluded):
    client = excluded
    channel = client.get_live_streams.return_value[0]
    client._state = State.GAMES_UPDATE
    client.wanted_games = [Game(GAME)]
    client.watching_channel.set(channel)
    client.gql_request = AsyncMock(return_value=LIVE)
    client._channel_service.record_watch(channel, picked=True)
    await asyncio.wait_for(client._run(), 2)
    assert client.is_manual_mode() and client.can_watch(channel)
    client.exit_manual_mode()
    assert not client.can_watch(channel) and client.wanted_games == []


@pytest.mark.asyncio
async def test_exclusion_does_not_promote_an_automatic_watch(excluded):
    client = excluded
    channel = client.get_live_streams.return_value[0]
    client._state = State.GAMES_UPDATE
    client.wanted_games = [Game(GAME)]
    client.watching_channel.set(channel)
    client.gui.channels.clear_watching.side_effect = lambda: asyncio.get_running_loop().call_soon(client.close)
    await asyncio.wait_for(client._run(), 2)
    assert not client.watching_channel.has_value()
    assert not client.is_manual_mode() and not client.can_watch(channel)
    client.get_live_streams.assert_not_awaited()


def test_cache_reset_clears_picker_on_connected_dashboards(excluded):
    excluded.gui.broadcast_manual_mode_change.reset_mock()
    excluded._inventory_service.clear_cached_state()
    excluded.gui.broadcast_manual_mode_change.assert_called_once_with({"active": False})


@pytest.mark.asyncio
async def test_manual_special_event_still_requires_allowlisted_channel(excluded):
    client = excluded
    game_id = 509663
    campaign = _campaign("event", "Special Events", game_id=game_id, settings=client.settings, acl=(1,))
    client.settings.excluded_games = ["Special Events"]
    client.inventory = [campaign]
    client.manual_channels.refresh()
    client.gql_request = AsyncMock(return_value=LIVE)
    chosen, = await client.manual_channels.lookup(game_id, 1)
    assert chosen.game != campaign.game
    assert client.can_keep_watching(chosen)
    assert not client.can_keep_watching(_channel(client, GAME, channel_id=2))
    assert client.get_manual_mode_info()["game_name"] == "Special Events"


@pytest.mark.asyncio
async def test_one_explicit_pick_obeys_tracking_cap_and_does_not_reprioritize_preview(excluded, monkeypatch):
    client = excluded
    monkeypatch.setattr("src.core.client.MAX_CHANNELS", 2)
    existing = [_channel(client, channel_id=i) for i in (5, 6)]
    client.channels.update({channel.id: channel for channel in existing})
    chosen, = await client.manual_channels.lookup(1)
    assert list(client.channels.values()) == existing
    await client.manual_channels.lookup(1, chosen.id)
    kept = client._limit_tracked_channels([*existing, chosen], set(existing), None)
    assert len(kept) == 2 and chosen in kept
    client.websocket.remove_topics.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("special", [False, True])
async def test_reclick_preserves_one_off_campaign_but_another_pick_retargets(excluded, special):
    client = excluded
    if special:
        client.inventory = [_campaign("event", "Special Events", game_id=509663, settings=client.settings, acl=(1,))]
        client.settings.excluded_games = ["Special Events"]
        client.manual_channels.refresh()
        client.gql_request = AsyncMock(return_value=LIVE)
    campaign = client.inventory[0]
    chosen, = await client.manual_channels.lookup(campaign.game.id, 1)
    await asyncio.wait_for(client._run(), 2)
    assert client.can_keep_watching(chosen)

    async def click(channel):
        client.gui.channels.get_selection.return_value = channel
        client._state = State.CHANNEL_SWITCH
        await asyncio.wait_for(client._run(), 2)
        assert client.watching_channel.get_with_default(None) is channel
        assert client.can_keep_watching(channel)

    await click(chosen)
    assert client._manual_excluded_game == campaign.game
    other = _channel(client, OTHER, channel_id=2, drops_enabled=True)
    client.inventory.append(_campaign("normal", other.game.name, game_id=other.game.id, settings=client.settings))
    client.wanted_games.append(other.game)
    client.channels[other.id] = other
    await click(other)
    assert client._manual_excluded_game is None and not client.can_watch(chosen)
    assert client.get_manual_mode_info()["game_name"] == other.game.name


@pytest.mark.asyncio
async def test_fast_pause_resume_revokes_accepted_one_off_before_schedule_can_run(excluded):
    chosen, = await excluded.manual_channels.lookup(1, 1)
    excluded.set_paused(True)
    excluded.set_paused(False)
    assert not excluded.is_manual_mode()
    assert excluded._channel_service.picked_channel_id is None
    assert not excluded.can_watch(chosen)


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "invalid"), [
    ("viewers", "123"), ("viewers", -1), ("viewers", True), ("broadcast_id", 0),
    ("title", {}), ("_login", "not a login"), ("_display_name", []), ("id", -1), ("game_name", []),
])
async def test_malformed_preview_row_cannot_reach_selection_or_sorting(excluded, field, invalid):
    channel = excluded.get_live_streams.return_value[0]
    if field == "game_name":
        channel.game.name = invalid
    else:
        setattr(channel if field in ("id", "_login", "_display_name") else channel._stream, field, invalid)
    assert await excluded.manual_channels.lookup(1) == []
    assert await excluded.manual_channels.lookup(1, channel.id) is None
    assert not excluded.is_manual_mode()


@pytest.mark.asyncio
async def test_new_ban_during_preview_wakes_selection_and_releases_to_automatic_game(excluded):
    client = excluded
    chosen, = await client.manual_channels.lookup(1, 1)
    await asyncio.wait_for(client._run(), 2)
    assert client.watching_channel.get_with_default(None) is chosen
    client._state = State.CHANNEL_SWITCH
    client._state_change.clear()
    fallback = _channel(client, OTHER, channel_id=2, drops_enabled=True)
    client.inventory.append(_campaign("fallback", fallback.game.name, game_id=7, settings=client.settings))
    client.settings.games_to_watch = [fallback.game.name]
    del client._channel_service.filter_banned_channels
    client.gql_request = AsyncMock(side_effect=lambda operation: [
        _ban_response(1, {"isPermanent": True}), _ban_response(2, None),
    ] if isinstance(operation, list) else LIVE)
    client.get_live_streams.return_value = [_channel(client, GAME, drops_enabled=True)]
    assert not await client.manual_channels.lookup(1)
    assert chosen.banned
    assert client._state_change.is_set() and client._games_update_pending
    client.get_live_streams.return_value = [fallback]
    await asyncio.wait_for(client._run(), 2)
    assert client.watching_channel.get_with_default(None) is fallback
    assert not client.is_manual_mode() and chosen.banned


@pytest.mark.asyncio
@pytest.mark.parametrize("still_allowed", [False, True])
async def test_refresh_does_not_credit_a_disabled_campaign_in_the_same_manual_game(excluded, still_allowed):
    client = excluded
    client.settings.mining_benefits = {"BADGE": False, "DIRECT_ENTITLEMENT": True}
    chosen, = await client.manual_channels.lookup(1, 1)
    allowed = _campaign("allowed", GAME["name"], settings=client.settings, acl=(1 if still_allowed else 2,))
    disabled = _campaign("disabled", GAME["name"], settings=client.settings, acl=(1,),
                         drops=[_drop("badge", benefit_type="BADGE")])
    client.inventory = [disabled, allowed]
    client._drops = {**disabled.timed_drops, **allowed.timed_drops}
    client.manual_channels.refresh()
    assert client.can_keep_watching(chosen) is still_allowed
    assert not client.can_watch(chosen, drop=disabled.first_drop)
    assert client._inventory_service.get_active_campaign(chosen) is (allowed if still_allowed else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("broadcast_id", ["1", "2"])
async def test_reward_allowlist_keeps_manual_directory_flag_only_for_same_stream(excluded, broadcast_id):
    client = excluded
    other = _build(twitch=client)
    other.sitewide = False
    other.allowed_channels = [Channel(client, id=1, login="c1", acl_based=True, verify_drops=True)]
    client.inventory.append(other)
    client._campaigns[other.id] = other
    client._drops.update(other.timed_drops)
    live = deepcopy(LIVE)
    live["data"]["user"]["stream"]["id"] = broadcast_id
    client.gql_request = AsyncMock(return_value=live)
    await client.manual_channels.lookup(1, 1)
    client.gui.channels.clear_watching.side_effect = lambda: asyncio.get_running_loop().call_soon(client.close)
    await asyncio.wait_for(client._run(), 2)
    assert client.is_manual_mode() is (broadcast_id == "1")
    assert client.watching_channel.has_value() is (broadcast_id == "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("strict,listed", [(True, False), (True, True), (False, False), (False, True)])
async def test_cross_game_opt_in_cannot_queue_exclusions_or_restrict_a_manual_pick(excluded, strict, listed):
    client = excluded
    client.settings.priority_list_only = strict
    client.settings.games_to_watch = [GAME["name"]] if listed else []
    client.settings.cross_game_rewards = ["BADGE"]
    campaign = _campaign("mixed", GAME["name"], settings=client.settings, drops=[
        _drop("ordinary"), _drop("badge", benefit_type="BADGE"),
    ])
    client.inventory = [campaign]
    client._drops = dict(campaign.timed_drops)
    client.manual_channels.refresh()
    client.wanted_games = client._stream_selector.get_wanted_games(client.settings, client.inventory)
    assert bool(client.wanted_games) is listed
    if listed or strict:
        assert not client.manual_channels.games
        assert await client.manual_channels.lookup(1, 1) is None
    else:
        chosen, = await client.manual_channels.lookup(1, 1)
        assert client.can_watch(chosen, drop=campaign.timed_drops["ordinary"])
        assert client.can_watch(chosen, drop=campaign.timed_drops["badge"])
        assert not client.wanted_games


@pytest.mark.asyncio
async def test_ignore_releases_one_off_to_preferred_automatic_stream(excluded):
    client = excluded
    client.settings.preferred_channels = ["c2"]
    client.settings.preferred_stream_tags = ["ja"]
    client.settings.games_to_watch = [OTHER["name"]]
    client.settings.reward_priority = ["EMOTE", "BADGE", "DIRECT_ENTITLEMENT", "UNKNOWN"]
    client.inventory.append(_campaign("listed", OTHER["name"], game_id=7, settings=client.settings,
                                      drops=[_drop("emote", benefit_type="EMOTE")]))
    chosen, = await client.manual_channels.lookup(1, 1)
    preferred = _channel(client, OTHER, channel_id=2, drops_enabled=True)
    popular = _channel(client, OTHER, channel_id=3, drops_enabled=True)
    popular.viewers = 50_000
    preferred._stream.read_tags({"language": "ja", "freeformTags": []})
    popular._stream.read_tags({"language": "en", "freeformTags": []})
    client.get_live_streams.return_value = [popular, preferred]
    await asyncio.wait_for(client._run(), 2)
    assert client.watching_channel.get_with_default(None) is chosen
    assert client._inventory_service.get_active_campaign(chosen) is client.inventory[0]
    assert not client.should_switch(preferred)
    client.settings.ignored_campaigns = [client.inventory[0].id]
    assert not client.can_keep_watching(chosen)
    client._state = State.GAMES_UPDATE
    await asyncio.wait_for(client._run(), 2)
    assert client.watching_channel.get_with_default(None) is preferred
    assert not client.is_manual_mode() and not client.manual_channels.games


@pytest.mark.asyncio
async def test_idle_ban_blocks_manual_pick_until_confirmed_clear(excluded):
    client = excluded
    del client._channel_service.filter_banned_channels
    idle = IdleChannel(client, id=1, login="c1")
    client.gql_request = AsyncMock(side_effect=[
        [_ban_response(1, {"isPermanent": True})], TimeoutError(), [_ban_response(1, None)],
    ])
    await client._channel_service.update_idle_bans([idle])
    assert idle.banned
    assert await client.manual_channels.lookup(1, 1) is None
    assert not client.is_manual_mode()
    chosen, = await client.manual_channels.lookup(1, 1)
    assert client.can_keep_watching(chosen) and not idle.banned


@pytest.mark.asyncio
@pytest.mark.parametrize("join_chat", [False, True])
async def test_api_preview_leaves_idle_watching_alone_until_explicit_pick(excluded, monkeypatch, join_chat):
    client = excluded
    client.settings.idle_channels = ["sample"]
    client.settings.join_chat = join_chat
    client._auth_state.user_id = 42
    client._auth_state.access_token = "sample-secret"
    client._auth_state._logged_in.set()
    server = Chat()
    client.get_session = AsyncMock(return_value=server)
    client._state_change.clear()
    streams = AsyncMock(side_effect=[[LIVE], [_ban_response(1, None)]])

    async def gql(ops):
        return await streams(ops) if isinstance(ops, list) else await server.gql(ops)

    client.gql_request = gql
    monkeypatch.setattr(web, "twitch_client", client)
    monkeypatch.setattr(web, "gui_manager", client.gui)
    watching = asyncio.Event()

    async def send_watch(channel):
        watching.set()
        return True

    monkeypatch.setattr(IdleChannel, "send_watch", send_watch)
    idle = client._watch_service.idle
    task = asyncio.create_task(idle.until_drops())
    try:
        await asyncio.wait_for(watching.wait(), 2)
        if join_chat:
            await asyncio.wait_for(server.joined.wait(), 2)
            assert server.sent[-1] == "JOIN #sample"
        old = idle.channel
        details = await web.manual_channels(web.ManualChannelRequest(game_id=1))
        assert details == {"channels": [{"id": 1, "name": "c1"}]}
        assert idle.channel is old and idle.may_watch(old) and not client.channels
        assert len(server.connections) == int(join_chat) and not server.closed.is_set()
        await web.manual_channels(web.ManualChannelRequest(game_id=1, channel_id=1))
        assert not idle.may_watch(old) and not idle.may_act(old, "join_chat")
        if join_chat:
            await asyncio.wait_for(server.closed.wait(), 1)
        await asyncio.wait_for(client._run(), 2)
        assert await asyncio.wait_for(task, 2) is client.watching_channel.get_with_default(None)
        assert idle.channel is None and client.is_manual_mode()
        assert len(server.connections) == int(join_chat)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
