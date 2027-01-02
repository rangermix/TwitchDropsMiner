"""Rank eligible automatic streams without changing campaign or manual selection rules."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import MAX_CHANNELS
from src.config.operations import REWARD_CHANNELS_QUERY, STREAM_TAGS_QUERY
from src.config.settings import Settings
from src.exceptions import ExitRequest
from src.models.channel import Channel
from src.services.channel_service import ChannelService
from src.services.watch_service import WatchService
from src.web.managers.settings import SettingsManager
from tests.test_followed_channels import OTHER, WANTED, award, make_twitch
from tests.test_priority_fallback_frontend import PRIORITY_SETUP
from tests.test_telegram_frontend import run_javascript


def live(twitch, cid, viewers=5, **metadata):
    return Channel.from_directory(twitch, {
        "id": str(cid * 10), "viewersCount": viewers, "title": "Example",
        "game": {"id": "1", "name": "Wanted"},
        "broadcaster": {"id": str(cid), "login": f"user{cid}", "displayName": f"Label {cid}"},
        **metadata,
    }, drops_enabled=True)


def test_login_order_then_any_language_or_tag_then_follow_then_viewers():
    twitch = make_twitch()
    service = twitch._channel_service = ChannelService(twitch)
    service._followed_ids = {3, 4}
    twitch.settings.preferred_channels = ["user2", "user1"]
    twitch.settings.preferred_stream_tags = ["it", "MMORPG"]
    candidates = [
        live(twitch, 1, 10), live(twitch, 2, 1), live(twitch, 3, 11),
        live(twitch, 4, 2, language="IT"), live(twitch, 5, 13, freeformTags=[{"name": "mmorpg"}]),
        live(twitch, 6, 20, freeformTags=[None, {"name": "mmorpgs"}]), live(twitch, 7, 15),
    ]
    award(twitch, 1, WANTED, set(candidates))
    assert [ch.id for ch in service.order_for_selection(candidates)] == [2, 1, 4, 5, 3, 6, 7]
    twitch.watching_channel.get_with_default.return_value = candidates[2]
    assert WatchService(twitch).should_switch(candidates[4])
    twitch.watching_channel.get_with_default.return_value = candidates[1]
    assert not WatchService(twitch).should_switch(candidates[3])
    twitch.settings.preferred_channels = ["label"]  # login, never display name
    twitch.settings.preferred_stream_tags = ["not-a-tag"]
    twitch.settings.prefer_small_streamers = True
    assert [ch.id for ch in service.order_for_selection(candidates)] == [4, 3, 2, 1, 5, 7, 6]


@pytest.mark.parametrize("constraint", ["game", "acl", "rewards", "manual", "picked"])
def test_preferences_never_override_higher_priorities_or_different_earnable_drops(constraint):
    twitch = make_twitch(enabled=False)
    service = twitch._channel_service = ChannelService(twitch)
    twitch.settings.preferred_channels = ["user2"]
    twitch.settings.preferred_stream_tags = ["it"]
    current, other = live(twitch, 1, 9), live(twitch, 2, 1, language="IT")
    twitch.watching_channel.get_with_default.return_value = current
    award(twitch, 1, WANTED, {current, other})
    if constraint == "game":
        other._stream.game = OTHER
    elif constraint == "acl":
        current.acl_based = True
    elif constraint == "rewards":
        award(twitch, 2, WANTED, {other})
    elif constraint == "manual":
        twitch._manual_target_channel = current
    else:
        service.record_watch(current, picked=True)
    assert service.order_for_selection([other, current]) == [current, other]
    assert not WatchService(twitch).should_switch(other)


@pytest.mark.asyncio
async def test_discovery_skips_known_offline_wrong_game_and_unconfirmed_drops():
    twitch = make_twitch(enabled=False, streams={1: WANTED, 2: OTHER, 4: WANTED, 5: WANTED},
                         drops={1: True, 2: True, 4: False, 5: True})
    service = ChannelService(twitch)
    known = {live(twitch, 5)}
    twitch.wanted_games = [WANTED]
    assert await service.get_preferred_live_channels(known) == set()
    await service.load_stream_tags(list(known))
    twitch.gql_request.assert_not_awaited()
    twitch.settings.preferred_channels = [f"user{cid}" for cid in range(1, 6)]
    original = twitch.gql_request.side_effect

    async def lookup(request):
        if isinstance(request, dict) and request.get("query") == REWARD_CHANNELS_QUERY:
            assert request["variables"]["logins"] == ["user1", "user2", "user3", "user4"]
            users = [{"id": str(cid), "login": f"user{cid}"} for cid in range(1, 7)]
            return {"data": {"users": [None, *users]}}
        if isinstance(request, list):
            assert len(request) == 4
        return await original(request)

    twitch.gql_request.side_effect = lookup
    found = await service.get_preferred_live_channels(known)
    assert [(ch.id, ch.acl_based, ch.drops_enabled) for ch in found] == [(1, False, True)]
    assert service._followed_ids == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("section,field,value", [
    ("stream", "viewersCount", "123"), ("stream", "viewersCount", -1),
    ("stream", "viewersCount", True), ("stream", "id", 0), ("stream", "id", 10.5),
    ("broadcastSettings", "game", {"id": True, "name": "Wanted"}),
    ("broadcastSettings", "game", {"id": "1", "name": []}),
    ("broadcastSettings", "game", "Wanted"),
])
async def test_malformed_optional_rows_do_not_break_mixed_discovery(section, field, value):
    twitch = make_twitch(enabled=False, streams={1: WANTED, 2: WANTED}, drops={1: True, 2: True})
    twitch.settings.preferred_channels = ["user1", "user2"]
    service = ChannelService(twitch)
    known = {live(twitch, 3, 10)}
    original = twitch.gql_request.side_effect

    async def lookup(request):
        if isinstance(request, dict) and request.get("query") == REWARD_CHANNELS_QUERY:
            return {"data": {"users": [{"id": "1", "login": "user1"}, {"id": "2", "login": "user2"}]}}
        result = await original(request)
        if isinstance(request, list):
            result[0]["data"]["user"][section][field] = value
        elif request["operationName"] == "VideoPlayerStreamInfoOverlayChannel":
            result["data"]["user"][section][field] = value
        return result

    twitch.gql_request.side_effect = lookup
    found = await service.get_preferred_live_channels(known)
    assert {ch.id for ch in found} == {2}
    award(twitch, 1, WANTED, found | known)
    assert [ch.id for ch in service.order_for_selection(found | known)] == [2, 3]
    preferred, = found
    previous = preferred._stream
    assert not await preferred.refresh_stream()
    assert preferred._stream is previous


@pytest.mark.asyncio
async def test_unknown_logins_are_unranked_and_not_queried_by_name():
    twitch = make_twitch(enabled=False)
    service = ChannelService(twitch)
    twitch.settings.preferred_channels = ["user2"]
    twitch.settings.preferred_stream_tags = ["it"]
    unknown = live(twitch, 1, 12)
    unknown._login = None
    preferred = live(twitch, 2, 2, language="it", freeformTags=[])
    acl = Channel.from_acl(twitch, {"id": "3", "name": None, "displayName": "Guest"})
    award(twitch, 1, WANTED, {unknown, preferred})
    assert not await service.get_preferred_live_channels({unknown, preferred, acl})
    await service.load_stream_tags([unknown, preferred, acl])
    assert [ch.id for ch in service.order_for_selection([unknown, preferred])] == [2, 1]
    twitch.gql_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_keeps_only_missing_metadata_for_same_broadcast_and_game():
    twitch = make_twitch(streams={1: WANTED, 2: WANTED})
    service = twitch._channel_service = ChannelService(twitch)
    service._followed_ids = {2}
    twitch.settings.preferred_stream_tags = ["it"]
    current = live(twitch, 1, language="IT", freeformTags=[{"name": "Puzzle"}])
    other = live(twitch, 2, language="FR", freeformTags=[])
    award(twitch, 1, WANTED, {current, other})
    twitch.watching_channel.get_with_default.return_value = current
    assert not WatchService(twitch).should_switch(other)
    assert await current.refresh_stream() and await other.refresh_stream()
    assert not WatchService(twitch).should_switch(other)
    assert current._stream.tags == {"it", "puzzle"}
    discovered = live(twitch, 1, language="DE", freeformTags=[{"name": "Action"}])
    discovered.sync_stream_from(current)
    assert discovered._stream.tags == {"de", "action"}

    original = twitch.gql_request.side_effect
    updates = {"language": "EN"}

    async def refresh(request):
        result = await original(request)
        result["data"]["user"]["stream"].update(updates)
        return result

    twitch.gql_request.side_effect = refresh
    assert await current.refresh_stream()
    assert current._stream.tags == {"en", "puzzle"}
    updates.clear()
    updates["freeformTags"] = []
    assert await current.refresh_stream()
    assert current._stream.tags == {"en"}
    updates.clear()
    updates["id"] = "999"
    assert await current.refresh_stream()
    assert not current._stream.tags


@pytest.mark.asyncio
async def test_malformed_tag_lists_do_not_clear_same_broadcast_preferences():
    twitch = make_twitch(streams={1: WANTED})
    current = live(twitch, 1, language="IT", freeformTags=[{"name": "Italiano"}])
    original = twitch.gql_request.side_effect
    updates = {"language": "it", "freeformTags": [None, {"name": 123}, {"name": "   "}]}

    async def refresh(request):
        result = await original(request)
        result["data"]["user"]["stream"].update(updates)
        return result

    twitch.gql_request.side_effect = refresh
    assert await current.refresh_stream()
    assert current._stream.tags == {"it", "italiano"} and not current._stream.tags_complete
    updates["freeformTags"].append({"name": " Games "})
    assert await current.refresh_stream()
    assert current._stream.tags == {"it", "games"} and not current._stream.tags_complete
    updates["id"] = "222"
    updates["freeformTags"] = [{"name": " "}]
    assert await current.refresh_stream()
    assert current._stream.tags == {"it"} and not current._stream.tags_complete
    updates["freeformTags"] = []
    assert await current.refresh_stream()
    assert current._stream.tags == {"it"} and current._stream.tags_complete


@pytest.mark.asyncio
async def test_late_tag_response_cannot_replace_a_fresher_observation_of_the_same_broadcast():
    twitch = make_twitch(streams={1: WANTED})
    twitch.settings.preferred_stream_tags = ["it"]
    service = ChannelService(twitch)
    channel = live(twitch, 1)
    entered, release = asyncio.Event(), asyncio.Event()
    original = twitch.gql_request.side_effect

    async def lookup(request):
        if request.get("query") == STREAM_TAGS_QUERY:
            entered.set()
            await release.wait()
            stream = {"id": "10", "language": "it", "freeformTags": [{"name": "Games"}]}
            return {"data": {"users": [{"id": "1", "stream": stream}]}}
        result = await original(request)
        result["data"]["user"]["stream"].update(language="de", freeformTags=[{"name": "Music"}])
        return result

    twitch.gql_request.side_effect = lookup
    async with asyncio.TaskGroup() as group:
        group.create_task(service.load_stream_tags([channel]))
        await asyncio.wait_for(entered.wait(), 1)
        assert await channel.refresh_stream()
        release.set()
    assert channel._stream.tags == {"de", "music"} and channel._stream.tags_complete


@pytest.mark.asyncio
async def test_tag_lookup_checks_channel_and_broadcast_and_uses_only_missing_metadata():
    twitch = make_twitch()
    service = ChannelService(twitch)
    twitch.settings.preferred_stream_tags = ["IT"]
    channels = [live(twitch, 1), live(twitch, 2), live(twitch, 3, language="FR", freeformTags=[])]
    twitch.gql_request.side_effect = None
    twitch.gql_request.return_value = {"data": {"users": [
        {"id": "2", "stream": {"id": "19", "language": "IT"}},
        {"id": "1", "stream": {"id": "10", "language": "IT", "freeformTags": [{"name": "Italy"}]}},
        {"id": "3", "stream": {"id": "30", "language": "IT"}},
        None,
    ]}}
    await service.load_stream_tags(channels)
    request = twitch.gql_request.await_args.args[0]
    assert request == {"query": STREAM_TAGS_QUERY, "variables": {"logins": ["user1", "user2"]}}
    assert [ch._stream.tags for ch in channels] == [{"it", "italy"}, set(), {"fr"}]


@pytest.mark.asyncio
async def test_missing_metadata_lookup_is_limited_to_top_tracked_candidates():
    twitch = make_twitch()
    service = ChannelService(twitch)
    twitch.settings.preferred_stream_tags = ["it"]
    twitch.gql_request.side_effect = None
    twitch.gql_request.return_value = {"data": {"users": []}}
    channels = [live(twitch, cid, viewers=cid) for cid in range(1, MAX_CHANNELS + 3)]
    await service.load_stream_tags(channels)
    requests = [call.args[0]["variables"]["logins"] for call in twitch.gql_request.await_args_list]
    assert len(requests) == 2 and max(map(len, requests)) <= 100
    assert [name for batch in requests for name in batch] == [
        f"user{cid}" for cid in range(MAX_CHANNELS + 2, 2, -1)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["invalid", "timeout", "exit", "account", "disable"])
async def test_optional_discovery_is_bounded_private_and_account_scoped(mode, caplog):
    twitch = make_twitch()
    twitch.settings.preferred_channels = ["user1"]
    twitch.settings.preferred_stream_tags = ["it"]
    service = ChannelService(twitch)
    service.PREFERENCE_TIMEOUT = 0.01
    stream = live(twitch, 2)

    async def lookup(request):
        if mode == "timeout":
            await asyncio.sleep(60)
        if mode == "exit":
            raise ExitRequest()
        if mode in ("account", "disable"):
            if mode == "account":
                service.clear_bans()
            elif request["query"] == REWARD_CHANNELS_QUERY:
                twitch.settings.preferred_channels = []
            else:
                twitch.settings.preferred_stream_tags = []
            return {"data": {"users": [
                {"id": "1", "login": "user1"},
                {"id": "2", "stream": {"id": "20", "language": "it"}},
            ]}}
        return {"errors": [{"message": "sensitive"}]}

    twitch.gql_request.side_effect = lookup
    if mode == "exit":
        with pytest.raises(ExitRequest):
            await service.get_preferred_live_channels(set())
        with pytest.raises(ExitRequest):
            await service.load_stream_tags([stream])
        return
    for _ in range(2):
        assert await service.get_preferred_live_channels(set()) == set()
        await service.load_stream_tags([stream])
    # An account reset allows fresh reads. Disabling or an outage stops both lookups.
    assert twitch.gql_request.await_count == (4 if mode == "account" else 2)
    assert not stream._stream.tags and "sensitive" not in caplog.text


@pytest.mark.asyncio
async def test_preferences_normalize_validate_and_persist_independent_revisions(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json")
    settings = Settings()
    on_change, console = MagicMock(), MagicMock()
    manager = SettingsManager(AsyncMock(), settings, console, on_change)
    assert settings.preferred_channels == settings.preferred_stream_tags == []
    for invalid in [["bad-name"], ["x" * 26], ["a", 22], [" "], [str(i) for i in range(21)]]:
        with pytest.raises(ValueError):
            manager.update_settings({"preferred_channels": invalid, "preferred_stream_tags": ["new"]})
    assert not settings.preferred_stream_tags
    manager.update_settings({"preferred_channels": [" User2 ", "user1", "USER2"]})
    manager.update_settings({"preferred_stream_tags": [" MMORPG ", "it", "IT", ""]})
    manager.update_settings({"preferred_stream_tags": ["MMORPG", "it"]})
    loaded = Settings()
    assert loaded.preferred_channels == ["user2", "user1"]
    assert loaded.preferred_stream_tags == ["MMORPG", "it"]
    assert loaded.preferred_channels_revision == loaded.preferred_stream_tags_revision == 1
    assert on_change.call_count == 2
    assert "user2" not in str(console.mock_calls) and "MMORPG" not in str(console.mock_calls)
    monkeypatch.setattr(settings, "save", MagicMock(side_effect=OSError()))
    with pytest.raises(OSError):
        manager.update_settings({"preferred_channels": []})
    assert settings.preferred_channels == loaded.preferred_channels
    assert settings.preferred_channels_revision == 1 and on_change.call_count == 2


@pytest.mark.parametrize("revision", [-1, 2**53, 2**53 - 1])
@pytest.mark.asyncio
async def test_invalid_saved_revisions_keep_both_preferences_visible_and_editable(tmp_path, monkeypatch, revision):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    path.write_text(json.dumps({
        "preferred_channels": ["user1"], "preferred_channels_revision": revision,
        "preferred_stream_tags": ["it"], "preferred_stream_tags_revision": revision,
    }), encoding="utf-8")
    settings = Settings()
    assert settings.preferred_channels_revision == settings.preferred_stream_tags_revision == 0
    assert settings.preferred_channels == ["user1"] and settings.preferred_stream_tags == ["it"]
    manager = SettingsManager(AsyncMock(), settings, MagicMock())
    first = manager.get_settings()
    saved = manager.update_settings({"preferred_channels": ["user2"], "preferred_stream_tags": ["de"]})
    assert saved["preferred_channels_revision"] == saved["preferred_stream_tags_revision"] == 1
    snapshots = [
        {k: v for k, v in data.items() if k.startswith("preferred_")} for data in (first, saved)
    ]
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange"], PRIORITY_SETUP
        + "const snapshots = " + json.dumps(snapshots) + ";" + r"""
const names = document.getElementById('preferred-channels');
const tags = document.getElementById('preferred-stream-tags');
names.disabled = tags.disabled = true;
updateSettingsUI(snapshots[0], true);
assert.ok(!names.disabled && !tags.disabled);
assert.deepEqual([names.value,tags.value], ['user1','it']);
updateSettingsUI(snapshots[1], true);
assert.deepEqual([names.value,tags.value], ['user2','de']);
""",
    )


def test_idle_and_mining_logins_save_independently_even_when_replies_arrive_out_of_order():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        PRIORITY_SETUP + r"""
const idle = document.getElementById('idle-channels');
const ranked = document.getElementById('preferred-channels');
const first = {idle_channels:['idle1'], idle_channels_revision:1,
               preferred_channels:['user1'], preferred_channels_revision:1};
const pending = {};
updateSettingsUI(first, true);
global.fetch = (url, options) => new Promise(resolve => {
    const body = JSON.parse(options.body);
    assert.equal(Object.keys(body).length, 1);
    const key = Object.keys(body)[0];
    pending[key] = () => resolve({ok:true, json:async () => ({success:true, settings:{
        ...first, ...body, [key + '_revision']:2}})});
});
(async () => {
    idle.value = 'idle2';
    ranked.value = 'user2';
    const saveIdle = saveListSetting('idle_channels');
    const saveRanked = saveListSetting('preferred_channels');
    await new Promise(setImmediate);
    pending.preferred_channels();
    await saveRanked;
    pending.idle_channels();
    await saveIdle;
    updateSettingsUI(first, true);
    assert.deepEqual([idle.value, ranked.value], ['idle2', 'user2']);
    assert.deepEqual(state.settings.idle_channels, ['idle2']);
    assert.deepEqual(state.settings.preferred_channels, ['user2']);
})().catch(error => {console.error(error);process.exitCode=1;});
""",
    )


def test_preference_editors_ignore_cross_field_snapshots_and_report_invalid_logins():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        PRIORITY_SETUP + r"""
const logins = document.getElementById('preferred-channels');
const tags = document.getElementById('preferred-stream-tags');
const initial = {preferred_channels:['user1'], preferred_channels_revision:0,
                 preferred_stream_tags:['en'], preferred_stream_tags_revision:0};
state.translations.gui.settings.preferred_channels_invalid = '<b>invalid</b>';
updateSettingsUI(initial, true);
assert.equal(logins.value, 'user1');
assert.equal(tags.value, 'en');
const writes = [];
global.fetch = async (url, options) => {
    writes.push(JSON.parse(options.body));
    if (writes.length === 2) return {ok:false,status:422};
    return {ok:true, json: async () => ({success:true, settings:{...initial,
        preferred_stream_tags:['IT','MMORPG'], preferred_stream_tags_revision:1}})};
};
(async () => {
    logins.value = 'user2';
    tags.value = ' IT\nMMORPG ';
    await saveListSetting('preferred_stream_tags');
    updateSettingsUI(initial, true);
    assert.equal(tags.value, 'IT\nMMORPG');
    assert.equal(logins.value, 'user2');
    logins.value = 'bad-name';
    await saveListSetting('preferred_channels');
    assert.deepEqual(writes, [{preferred_stream_tags:['IT','MMORPG']}, {preferred_channels:['bad-name']}]);
    assert.deepEqual(toasts, [['<b>invalid</b>', 'error']]);
    assert.equal(logins.value, 'user1');
})().catch(error => {console.error(error);process.exitCode=1;});
""",
    )
