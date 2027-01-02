"""Opt-in idle watching: listed channels are watched only while nothing can be mined."""

import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from src.api.gql_client import _private_discovery
from src.config import State
from src.config.settings import IdleChannelSettings, Settings, default_settings
from src.exceptions import GQLException
from src.models.channel import Channel
from src.services.channel_service import ChannelService
from src.services.idle_watch import IdleChannel, IdleWatch
from src.services.watch_service import WatchService
from src.utils import AwaitableValue
from src.web import app as web_app
from src.web.app import SettingsUpdate
from src.web.managers.settings import SettingsManager
from tests.javascript_helpers import NODE
from tests.test_priority_fallback_frontend import PRIORITY_SETUP
from tests.test_session_lifecycle import miner as real_miner
from tests.test_special_game_watch import TEST_GAME, _campaign, _channel
from tests.test_telegram_frontend import run_javascript


def user(number, *, live=True, broadcast=None):
    return {"data": {"user": {
        "id": str(number), "displayName": f"Name{number}",
        "stream": {"id": str(broadcast or number * 10), "viewersCount": 5} if live else None,
        "broadcastSettings": {"game": None, "title": "title"},
    }}}


class Miner:
    """The parts of Twitch that idle watching reads, with Twitch itself faked."""

    def __init__(self, monkeypatch, logins):
        self.rows = {"one": user(1), "two": user(2), "three": user(3)}
        self.sent, self.status, self.lines = [], ["Idle"], []
        self.settings = SimpleNamespace(idle_channels=logins)
        self.channels = {}
        self._manual_target_channel = None
        self.watching_channel = AwaitableValue()
        self.mining_time = self._inventory_loaded = True
        self._state_change = asyncio.Event()
        self._watching_restart = asyncio.Event()
        self._channel_service = ChannelService(self)
        self.gui = MagicMock()
        self.gui.status.get = lambda: self.status[-1]
        self.gui.status.update = self.status.append
        self.print = self.lines.append
        self.is_mining_time = lambda: self.mining_time
        self.gql_request = AsyncMock(side_effect=self.answer)
        self._watch_service = WatchService(self)
        self.idle = self._watch_service.idle
        self.unwatchable, self.bans = set(), set()
        self.ticks = asyncio.Event()
        monkeypatch.setattr(IdleWatch, "TICK", 0)
        monkeypatch.setattr(IdleChannel, "send_watch", self.send_watch(self))

    async def answer(self, operations):
        return [
            {"data": {"user": {"id": op["variables"]["channelID"], "self": {
                "banStatus": {"isPermanent": True} if op["variables"]["channelID"] in self.bans else None,
            }}}} if "query" in op else self.rows[op["variables"]["channel"]]
            for op in operations
        ]

    @property
    def lookups(self):
        """How often the live state was read."""
        return sum("query" not in call.args[0][0] for call in self.gql_request.await_args_list)

    @staticmethod
    def send_watch(miner):
        async def send_watch(channel):
            await asyncio.sleep(0)
            if not channel._watch_current(channel._stream):
                return False
            miner.sent.append(channel.login)
            miner.ticks.set()
            return channel.login not in miner.unwatchable
        return send_watch

    async def watched(self, count=1):
        """Let idle watching send `count` more requests and return their channels."""
        start = len(self.sent)
        async with asyncio.timeout(5):
            while len(self.sent) < start + count:
                self.ticks.clear()
                await self.ticks.wait()
        return self.sent[start:start + count]


async def spin(rounds=50):
    for _ in range(rounds):
        await asyncio.sleep(0)


@pytest_asyncio.fixture
async def start(monkeypatch):
    tasks = []

    def begin(*logins):
        miner = Miner(monkeypatch, list(logins))
        miner.task = asyncio.create_task(miner.idle.until_drops())
        tasks.append(miner.task)
        return miner

    yield begin
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_empty_list_sends_nothing_sets_no_timer_and_changes_no_status(start, monkeypatch):
    timers = []
    monkeypatch.setattr("src.services.idle_watch.asyncio.wait_for", lambda *args, **kw: timers.append(args))
    miner = start()
    await spin()
    assert not miner.gql_request.called and not miner.sent and not timers
    assert miner.status == ["Idle"] and not miner.lines
    channel = object()
    miner.watching_channel.set(channel)
    assert await miner.task is channel


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [user(1, live=False), {"data": {"user": None}}])
async def test_the_first_live_channel_is_watched_outside_the_drops_selection(start, first):
    miner = start("one", "two")
    miner.rows["one"] = first  # offline, or a name that does not exist
    assert await miner.watched(3) == ["two"] * 3
    assert miner.lookups == 1
    assert miner.status[-1] == "Idle watching: Name2" and miner.lines == ["Idle watching: Name2"]
    # Everything that belongs to mining reads this value.
    assert not miner.watching_channel.has_value()
    miner.gui.channels.display.assert_not_called()


@pytest.mark.asyncio
async def test_drops_take_over_while_an_idle_request_is_still_running(start, monkeypatch):
    miner = start("one")
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def blocked(channel):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(IdleChannel, "send_watch", blocked)
    await asyncio.wait_for(entered.wait(), 5)
    assert miner.idle.channel is None and miner.status == ["Idle"] and not miner.lines
    channel = object()
    miner.watching_channel.set(channel)
    assert await asyncio.wait_for(miner.task, 5) is channel
    assert cancelled.is_set() and miner.idle.channel is None


@pytest.mark.asyncio
@pytest.mark.parametrize("close", ["pause", "searching", "drops", "removed"])
async def test_no_request_goes_out_once_idle_watching_is_not_allowed(start, close):
    miner = start("one")
    await miner.watched()
    channel = miner.idle.channel
    assert channel._watch_current(channel._stream)
    if close == "pause":
        miner.mining_time = False
    elif close == "searching":
        miner._state_change.set()
    elif close == "drops":
        miner.watching_channel.set(object())
    else:
        miner.settings.idle_channels = []
    assert not channel._watch_current(channel._stream)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["pause", "searching", "first_inventory"])
async def test_idle_watching_waits_until_the_miner_knows_there_is_nothing_to_mine(start, blocker):
    miner = start("one")
    if blocker == "pause":
        miner.mining_time = False
    elif blocker == "searching":
        miner._state_change.set()
    else:
        miner._inventory_loaded = False
    await spin()
    assert not miner.gql_request.called and not miner.sent
    miner.mining_time = miner._inventory_loaded = True
    miner._state_change.clear()
    assert await miner.watched() == ["one"]


@pytest.mark.asyncio
async def test_an_ended_stream_is_read_again_and_the_next_channel_follows(start):
    miner = start("one", "two")
    await miner.watched()
    miner.rows["one"] = user(1, live=False)
    miner.unwatchable.add("one")
    assert "two" in await miner.watched(3)
    assert miner.status[-1] == "Idle watching: Name2"
    miner.rows["two"] = user(2, live=False)
    miner.unwatchable.add("two")
    await spin()
    assert miner.status[-1] == "Idle" and miner.idle.channel is None


@pytest.mark.asyncio
async def test_a_live_channel_that_cannot_be_watched_does_not_block_the_next(start, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("src.services.idle_watch.monotonic", lambda: clock[0])
    miner = start("one", "two", "three")
    miner.unwatchable.update(("one", "two"))
    assert await miner.watched(8) == ["one"] * 3 + ["two"] * 3 + ["three"] * 2
    assert miner.lines == ["Idle watching: Name3"]
    clock[0] += IdleWatch.RETRY_AFTER
    assert "one" in await miner.watched(2)


@pytest.mark.asyncio
@pytest.mark.parametrize(("third", "after"), [
    ("succeeds", ["one", "one", "one", "two"]),  # the count starts again
    ("is stopped by a reload", ["one", "two", "two", "two"]),  # not a failure of the channel
])
async def test_three_failures_in_a_row_skip_a_channel(start, monkeypatch, third, after):
    monkeypatch.setattr("src.services.idle_watch.monotonic", lambda: 1000.0)
    miner = start("one", "two")
    miner.unwatchable.add("one")
    watch, attempts = IdleChannel.send_watch, []

    async def send_watch(channel):
        attempts.append(channel.login)
        if len(attempts) != 3:
            return await watch(channel)
        if third == "succeeds":
            return True
        miner._state_change.set()
        return False

    monkeypatch.setattr(IdleChannel, "send_watch", send_watch)
    await miner.watched(2)
    await spin()
    miner._state_change.clear()
    while len(attempts) < 7:
        await miner.watched()
    assert attempts[:7] == ["one"] * 3 + after


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    GQLException("login in the text"), TimeoutError(), [], [None], [{"data": None}],
    [{"data": {"user": None}, "errors": [{"message": "server error"}]}],
])
async def test_an_unreliable_answer_keeps_the_channel_and_logs_no_name(start, caplog, reply):
    miner = start("one")
    await miner.watched()
    miner.gql_request.side_effect = reply if isinstance(reply, Exception) else lambda ops: reply
    before = miner.lookups
    miner.idle.wake()
    assert await miner.watched(4) == ["one"] * 4
    assert miner.lookups == before + 1
    assert "login in the text" not in caplog.text and "one" not in re.findall(r"\w+", caplog.text)


@pytest.mark.asyncio
async def test_listed_names_stay_out_of_the_raw_graphql_log(start, monkeypatch):
    miner = start("one")
    private = []

    async def answer(operations):
        private.append(_private_discovery.get())
        return await miner.answer(operations)

    async def send_watch(channel):
        private.append(_private_discovery.get())
        miner.ticks.set()
        return True

    monkeypatch.setattr(IdleChannel, "send_watch", send_watch)
    miner.gql_request.side_effect = answer
    await asyncio.wait_for(miner.ticks.wait(), 5)
    assert private == [True] * 3  # live state, bans, playlist token
    assert not _private_discovery.get()


@pytest.mark.asyncio
async def test_failures_before_an_outage_do_not_count_against_the_channel(start, monkeypatch):
    monkeypatch.setattr("src.services.idle_watch.monotonic", lambda: 1000.0)
    miner = start("one", "two")
    miner.unwatchable.add("one")
    await miner.watched()
    miner.gql_request.side_effect = TimeoutError
    assert await miner.watched(6) == ["one"] * 6
    assert miner.lookups == 2  # an outage is not asked about on every tick


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, {"data": None}, {"data": {"user": {
    "id": "1", "displayName": "Name1", "stream": {"id": "10", "viewersCount": 5}, "broadcastSettings": None,
}}}, {"data": {"user": {
    "id": "1", "displayName": "Name1", "stream": {"id": float("inf"), "viewersCount": 5},
    "broadcastSettings": {"game": None, "title": "title"},
}}}])
async def test_one_malformed_row_does_not_block_the_other_channels(start, bad):
    miner = start("one", "two")
    miner.rows["one"] = bad
    assert await miner.watched(2) == ["two"] * 2


@pytest.mark.asyncio
async def test_cancelling_the_watch_loop_stops_idle_watching(start):
    """A pause, closing hours and sign-out all cancel the watch loop."""
    miner = start("one")
    await miner.watched()
    miner.task.cancel()
    await asyncio.gather(miner.task, return_exceptions=True)
    sent, lookups = len(miner.sent), miner.lookups
    miner.idle.wake()
    await spin()
    assert len(miner.sent) == sent and miner.lookups == lookups and miner.idle.channel is None
    assert miner.status[-1] == "Idle"


@pytest.mark.asyncio
async def test_a_late_success_cannot_overwrite_a_newer_status(start, monkeypatch):
    miner = start("one")

    async def removed(channel):
        miner.settings.idle_channels = []
        miner.status.append("Paused")
        miner.idle.wake()
        return True

    monkeypatch.setattr(IdleChannel, "send_watch", removed)
    await spin()
    assert miner.status == ["Idle", "Paused"] and not miner.lines
    assert miner.idle.channel is None


@pytest.mark.asyncio
async def test_a_changed_list_applies_at_once_and_an_empty_one_stops(start):
    miner = start("one", "two")
    await miner.watched()
    miner.settings.idle_channels = ["two", "one"]
    miner._watch_service.restart_watching()
    assert "two" in await miner.watched(2)
    miner.settings.idle_channels = []
    miner._watch_service.restart_watching()
    await spin()
    count, requests = len(miner.sent), miner.gql_request.await_count
    await spin()
    assert len(miner.sent) == count and miner.gql_request.await_count == requests
    assert miner.idle.channel is None and miner.status[-1] == "Idle"
    miner.settings.idle_channels = ["three"]
    miner._watch_service.restart_watching()
    assert await miner.watched() == ["three"]


@pytest.mark.asyncio
async def test_a_disabled_list_does_not_reuse_old_streams_during_an_outage(start):
    miner = start("one")
    await miner.watched()
    miner.settings.idle_channels = []
    miner.idle.wake()
    await spin()
    sent = miner.sent.copy()
    miner.gql_request.side_effect = TimeoutError
    miner.settings.idle_channels = ["one"]
    miner.idle.wake()
    await spin()
    assert miner.sent == sent and miner.idle.channel is None


@pytest.mark.asyncio
async def test_a_list_cleared_during_a_lookup_skips_the_ban_request(start):
    miner = start("one")

    async def cleared(operations):
        miner.settings.idle_channels = []
        miner.idle.wake()
        return await miner.answer(operations)

    miner.gql_request.side_effect = cleared
    await spin()
    assert miner.gql_request.await_count == 1 and not miner.sent and not miner.lines


@pytest.mark.asyncio
async def test_an_outage_uses_the_new_order_of_the_remaining_live_channels(start):
    miner = start("one", "two")
    await miner.watched()
    miner.gql_request.side_effect = TimeoutError
    miner.settings.idle_channels = ["two", "one"]
    miner.idle.wake()
    assert (await miner.watched(3))[-1] == "two"


@pytest.mark.asyncio
async def test_a_failed_ban_check_cannot_revive_a_confirmed_offline_channel(start):
    miner = start("one", "two")
    await miner.watched()
    miner.gql_request.side_effect = [[user(1, live=False), user(2)], TimeoutError()]
    miner.idle.wake()
    await spin()
    assert miner.idle.channel is None or miner.idle.channel.login == "two"


@pytest.mark.asyncio
async def test_a_list_reordered_during_a_poll_does_not_announce_the_old_choice(start, monkeypatch):
    miner = start("one", "two")
    watch = IdleChannel.send_watch

    async def reordered(channel):
        if channel.login == "one":
            miner.settings.idle_channels = ["two", "one"]
            miner.idle.wake()
            return True
        return await watch(channel)

    monkeypatch.setattr(IdleChannel, "send_watch", reordered)
    assert await miner.watched() == ["two"]
    assert miner.lines == ["Idle watching: Name2"]


@pytest.mark.asyncio
async def test_a_channel_removed_during_an_outage_makes_room_for_the_next(start):
    miner = start("one", "two")
    await miner.watched()
    miner.gql_request.side_effect = TimeoutError
    miner.settings.idle_channels = ["two"]
    miner._watch_service.restart_watching()
    assert "two" in await miner.watched(2)


@pytest.mark.asyncio
async def test_a_known_ban_is_respected(start):
    miner = start()
    banned = IdleChannel(miner, id=1, login="one")
    miner.bans.add("1")
    assert not await miner._channel_service.filter_banned_channels([banned])
    miner.settings.idle_channels = ["one", "two"]
    miner.gql_request.side_effect = lambda ops: [user(1), user(2)] if "query" not in ops[0] else [{}, {}]
    miner.idle.wake()
    assert await miner.watched() == ["two"]


@pytest.mark.asyncio
async def test_a_channel_that_banned_the_account_is_skipped_outside_the_drops_ban_list(start):
    miner = start("one", "two")
    miner.bans.add("1")
    assert await miner.watched(2) == ["two"] * 2
    assert miner._channel_service.banned_channels == []


def ban_reply(status, channel_id="1"):
    return {"data": {"user": {"id": channel_id, "self": {"banStatus": status}}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [
    [ban_reply({"isPermanent": True}, "2")],
    [ban_reply({"isPermanent": True}, "2"), ban_reply(None)],
    [None, {"data": {"user": {"id": []}}}, ban_reply({"isPermanent": True}, "2")],
    [ban_reply(None, "2"), ban_reply({"isPermanent": True}, "2")],
    [ban_reply({"isPermanent": True}, "2"), ban_reply(None, "2")],
])
async def test_partial_and_reordered_ban_replies_match_by_id(monkeypatch, rows):
    miner = Miner(monkeypatch, ["one", "two"])
    miner.gql_request.side_effect = [[user(1), user(2)], rows]
    live = await miner.idle._live_channels(["one", "two"], [])
    assert [ch.id for ch in live] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["idle", "drops"])
async def test_ban_and_lift_cross_only_matching_idle_and_drop_channels(monkeypatch, first):
    miner = Miner(monkeypatch, ["one", "two"])
    service = miner._channel_service
    confirmed = {"isPermanent": True}

    async def idle(answer):
        miner.gql_request.side_effect = [[user(1), user(2)], answer]
        return [ch.id for ch in await miner.idle._live_channels(["one", "two"], [])]

    async def drops(answer):
        miner.gql_request.side_effect = [answer]
        channels = [Channel(miner, id=1, login="one"), Channel(miner, id=3, login="three")]
        result = await service.filter_banned_channels(channels)
        looked_up = {op["variables"]["channelID"] for op in miner.gql_request.await_args.args[0]}
        assert looked_up == {"1", "3"}  # idle-only ID 2 never enters drop discovery
        return [ch.id for ch in result]

    if first == "idle":
        assert await idle([ban_reply(confirmed), ban_reply(confirmed, "2")]) == []
        assert not service.banned_channels
        assert await drops(TimeoutError()) == [3]
        assert await drops([ban_reply(None)]) == [1, 3]
        assert await idle(TimeoutError()) == [1]
    else:
        assert await drops([ban_reply(confirmed), ban_reply(confirmed, "3")]) == []
        assert await idle(TimeoutError()) == [2]
        assert await idle([ban_reply(None)]) == [1, 2]
        assert [ch.id for ch in service.banned_channels] == [3]
        assert await drops(TimeoutError()) == [1]


@pytest.mark.asyncio
async def test_idle_ban_blocks_real_online_callback_and_lift_restores_it(tmp_path, monkeypatch):
    client = real_miner(tmp_path, monkeypatch)
    client.settings = MagicMock(
        games_to_watch=[], priority_list_only=True, excluded_games=[], reward_priority=[],
        prefer_followed_channels=False, prefer_small_streamers=False, mining_hours={"mode": "always"},
        idle_channels=["one", "two"],
    )
    _campaign(client, TEST_GAME, acl=False)
    client.gui.channels.get_selection.return_value = None
    tracked = _channel(client, TEST_GAME, id=1)
    unrelated = _channel(client, TEST_GAME, id=3)
    client.channels.update({1: tracked, 3: unrelated})
    assert client.can_watch(tracked)
    client.gql_request = AsyncMock(side_effect=[
        [user(1), user(2)], [ban_reply({"isPermanent": True}), ban_reply({"isPermanent": True}, "2")],
        [user(1), user(2)], [ban_reply(None)],
    ])
    idle = client._watch_service.idle
    assert await idle._live_channels(["one", "two"], []) == []
    client.on_channel_update(tracked, None, tracked._stream)
    assert not client.watching_channel.has_value() and not client.can_watch(tracked)
    assert client.can_watch(unrelated) and set(client.channels) == {1, 3}
    assert [ch.id for ch in await idle._live_channels(["one", "two"], [])] == [1]
    client.on_channel_update(tracked, None, tracked._stream)
    assert client.watching_channel.get_with_default(None) is tracked


@pytest.mark.asyncio
async def test_idle_ban_syncs_retained_objects_even_when_not_tracked(tmp_path, monkeypatch):
    client = real_miner(tmp_path, monkeypatch)
    client.settings.idle_channels = ["one"]
    watched = _channel(client, TEST_GAME, id=1)
    manual = _channel(client, TEST_GAME, id=1)
    client.watching_channel.set(watched)
    client._manual_target_channel = manual
    client.gql_request = AsyncMock(side_effect=[
        [user(1)], [ban_reply({"isPermanent": True})],
        [user(1)], TimeoutError(),
        [user(1)], [ban_reply(None)],
    ])
    for expected in (True, True, False):
        await client._watch_service.idle._live_channels(["one"], [])
        assert watched.banned is manual.banned is expected
        assert not client.channels


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["idle", "drops"])
async def test_late_lift_cannot_override_a_newer_ban_for_the_same_id(monkeypatch, first):
    miner = Miner(monkeypatch, ["one", "two"])
    service = miner._channel_service
    entered, release = asyncio.Event(), asyncio.Event()
    candidate = Channel(miner, id=1, login="one")

    async def answer(ops):
        if "query" not in ops[0]:
            return await miner.answer(ops)
        if not entered.is_set():
            entered.set()
            await release.wait()
            return [ban_reply(None), ban_reply({"isPermanent": True}, "2")]
        return [ban_reply({"isPermanent": True})]

    miner.gql_request.side_effect = answer

    async def check(source, both):
        if source == "idle":
            miner.settings.idle_channels = ["one", "two"] if both else ["one"]
            return await miner.idle._live_channels(miner.settings.idle_channels, [])
        channels = [candidate, Channel(miner, id=2, login="two")] if both else [candidate]
        return await service.filter_banned_channels(channels)

    old = asyncio.create_task(check(first, True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert await check("drops" if first == "idle" else "idle", False) == []
    finally:
        release.set()
    assert await old == []  # ID 2 from the old batch still applies, its stale lift of ID 1 does not.
    assert candidate.banned
    miner.gql_request.side_effect = TimeoutError
    assert await service.filter_banned_channels([Channel(miner, id=1, login="one")]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("token_reply", [
    [], None, {"data": []}, {"data": {"streamPlaybackAccessToken": []}},
    {"data": {"streamPlaybackAccessToken": {"signature": "sig", "value": []}}},
    {"errors": [{"message": "error"}], "data": {"streamPlaybackAccessToken": {"signature": "s", "value": "v"}}},
])
async def test_bad_playback_response_does_not_stop_idle_or_block_the_next_channel(start, monkeypatch, token_reply):
    miner = start("one", "two")
    fallback = IdleChannel.send_watch
    miner.request = MagicMock(side_effect=AssertionError("No HTTP request without valid playback data"))

    async def poll(channel):
        if channel.login == "one":
            return await Channel.send_watch(channel)
        return await fallback(channel)

    async def answer(ops):
        return await miner.answer(ops) if isinstance(ops, list) else token_reply

    monkeypatch.setattr(IdleChannel, "send_watch", poll)
    miner.gql_request.side_effect = answer
    await spin(150)
    assert miner.sent and set(miner.sent) == {"two"}
    assert miner.lines == ["Idle watching: Name2"]
    miner.request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [
    [], [None], [{}], [{"data": None}], [ban_reply({"isPermanent": "false"})],
    [{**ban_reply(None), "errors": [{"message": "unavailable"}]}],
    [{"data": {"user": {"id": "2", "self": {"banStatus": None}}}}],
])
async def test_idle_only_bans_outlast_offline_streams_and_incomplete_replies(monkeypatch, partial):
    miner = Miner(monkeypatch, ["one"])
    miner.gql_request.side_effect = [
        [user(1)], [ban_reply({"isPermanent": True})],
        [user(1, live=False)], [user(1)], partial, [user(1)], [ban_reply(None)],
    ]
    for _ in range(3):
        assert await miner.idle._live_channels(["one"], []) == []
    assert [ch.login for ch in await miner.idle._live_channels(["one"], [])] == ["one"]
    assert not miner._channel_service.banned_channels


@pytest.mark.asyncio
async def test_idle_only_bans_expire_even_when_the_next_response_is_incomplete(monkeypatch):
    now = [0]
    monkeypatch.setattr("src.models.channel.time", lambda: now[0])
    miner = Miner(monkeypatch, ["one"])
    miner.gql_request.side_effect = [
        [user(1)], [ban_reply({"isPermanent": False, "expiresAt": "1970-01-01T00:01:00Z"})],
        [user(1)], [{}], [user(1)], [{}],
    ]
    assert await miner.idle._live_channels(["one"], []) == []
    assert await miner.idle._live_channels(["one"], []) == []
    now[0] = 60
    assert [ch.login for ch in await miner.idle._live_channels(["one"], [])] == ["one"]


@pytest.mark.asyncio
async def test_idle_only_bans_are_account_specific(tmp_path, monkeypatch):
    client = real_miner(tmp_path, monkeypatch)
    client.settings.idle_channels = ["one"]
    client.gql_request = AsyncMock(side_effect=[
        [user(1)], [ban_reply({"isPermanent": True})], [user(1)], [{}], [user(1)], [{}],
    ])
    idle = client._watch_service.idle
    assert await idle._live_channels(["one"], []) == []
    assert await idle._live_channels(["one"], []) == []
    async with client.authentication_change():
        pass
    assert [ch.login for ch in await idle._live_channels(["one"], [])] == ["one"]


@pytest.mark.asyncio
async def test_status_returns_after_a_reload_without_a_second_console_line(start):
    miner = start("one")
    await miner.watched()
    miner._state_change.set()
    miner.status.append("Gathering channels...")
    await spin()
    assert miner.status[-1] == "Gathering channels..."
    miner.status.append("Idle")
    miner._state_change.clear()
    await miner.watched()
    assert miner.status[-1] == "Idle watching: Name1" and len(miner.lines) == 1


@pytest.mark.parametrize(("value", "expected"), [
    ([], []),
    ([" One ", "ONE", "two_2"], ["one", "two_2"]),
    ([f"c{i}" for i in range(20)], [f"c{i}" for i in range(20)]),
])
def test_valid_lists_are_normalized(value, expected):
    assert IdleChannelSettings.normalize(value) == expected


@pytest.mark.parametrize("value", [
    None, "one", [1], [""], ["two words"], ["https://twitch.tv/one"], ["\u212aelvin"], ["a" * 26],
    [f"c{i}" for i in range(21)],
])
def test_invalid_lists_are_rejected(value):
    with pytest.raises(ValueError):
        IdleChannelSettings.normalize(value)


@pytest.mark.parametrize(("saved", "expected"), [
    ({}, []), ({"idle_channels": ["One"]}, ["one"]), ({"idle_channels": ["not valid"]}, []),
    ({"idle_channels": None}, []),
])
def test_saved_list_loads_and_a_bad_one_turns_idle_watching_off(tmp_path, monkeypatch, caplog, saved, expected):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    assert default_settings["idle_channels"] == []
    assert Settings().idle_channels == expected
    assert "not valid" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("saved", "expected"), [
    (-1, 0), (2**52, 0), (2**53, 0), (True, 0), ("1", 0), (2**52 - 1, 2**52 - 1), (8, 8),
])
async def test_loaded_list_remains_visible_and_editable_after_a_bad_revision(
    tmp_path, monkeypatch, saved, expected,
):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"idle_channels": ["One"], "idle_channels_revision": saved}), encoding="utf-8")
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    settings = Settings()
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), on_change=MagicMock())
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    snapshot = manager.get_settings()
    assert snapshot["idle_channels"] == ["one"]
    assert type(snapshot["idle_channels_revision"]) is int
    assert snapshot["idle_channels_revision"] == expected
    reply = await web_app.update_settings(SettingsUpdate(idle_channels=[]))
    assert reply["settings"]["idle_channels_revision"] == expected + 1
    assert Settings().idle_channels == []


@pytest.mark.asyncio
@pytest.mark.parametrize("logins", [[], ["one"]])
async def test_the_real_miner_tracks_nothing_extra_and_hands_back_to_drops(tmp_path, monkeypatch, logins):
    client = real_miner(tmp_path, monkeypatch)
    client.settings = MagicMock(
        games_to_watch=[], priority_list_only=True, excluded_games=[], reward_priority=[],
        prefer_followed_channels=False, prefer_small_streamers=False, mining_hours={"mode": "always"},
        idle_channels=logins,
    )
    client.gui.channels.get_selection.return_value = None
    client._ensure_api_clients = MagicMock()
    client.get_auth = AsyncMock(return_value=SimpleNamespace(user_id=42))
    client.websocket.start = AsyncMock()
    client.websocket.add_topics = MagicMock()
    client._mining_schedule_loop = AsyncMock()
    client.fetch_inventory = AsyncMock()
    client.gql_request = AsyncMock(return_value=[user(1)])
    sent = []

    async def send_watch(channel):
        sent.append(channel)
        return True

    monkeypatch.setattr("src.models.channel.Channel.send_watch", send_watch)
    monkeypatch.setattr(IdleWatch, "TICK", 0.001)
    run = asyncio.create_task(client._run())
    try:
        async with asyncio.timeout(5):
            while client._state is not State.IDLE or client._state_change.is_set() or len(sent) < len(logins):
                await asyncio.sleep(0.001)
        await asyncio.sleep(0.01)
        assert client.gql_request.await_count == 2 * len(logins)  # live state and bans
        assert {channel.login for channel in sent} == set(logins)
        assert not client.channels and not client.watching_channel.has_value()
        # Only the two account topics of the miner itself.
        assert [len(call.args[0]) for call in client.websocket.add_topics.call_args_list] == [2]

        campaign = _campaign(client, TEST_GAME, acl=False)
        client.inventory, client.wanted_games = [campaign], [campaign.game]
        drops = _channel(client, TEST_GAME, id=300)
        client.channels[drops.id] = drops
        client.on_channel_update(drops, None, drops._stream)
        assert client.watching_channel.get_with_default(None) is drops
        async with asyncio.timeout(5):
            while sent[-1:] != [drops]:
                await asyncio.sleep(0.001)
        assert client._watch_service.idle.channel is None
        before = len(sent)
        await asyncio.sleep(0.02)
        assert all(channel is drops for channel in sent[before - 1:])
    finally:
        run.cancel()
        client._watching_task.cancel()
        await asyncio.gather(run, client._watching_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_list_is_validated_saved_and_restored_after_a_failed_save(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json")
    settings, changed, console = Settings(), MagicMock(), MagicMock()
    manager = SettingsManager(AsyncMock(), settings, console, on_change=changed)
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    reply = await web_app.update_settings(SettingsUpdate(idle_channels=["One", "two", "ONE"]))
    assert reply["settings"]["idle_channels"] == ["one", "two"] == Settings().idle_channels
    assert reply["settings"]["idle_channels_revision"] == 1
    console.print.assert_called_once_with("Setting changed: idle_channels = 2 listed")
    with pytest.raises(web_app.HTTPException) as rejected:
        await web_app.update_settings(SettingsUpdate(idle_channels=["not valid"], dark_mode=True))
    assert rejected.value.status_code == 422 and not settings.dark_mode
    with monkeypatch.context() as patch:
        patch.setattr(settings, "save", MagicMock(side_effect=OSError))
        with pytest.raises(OSError):
            manager.update_settings({"idle_channels": []})
    assert settings.idle_channels == ["one", "two"] and settings.idle_channels_revision == 1
    changed.assert_called_once_with()


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_the_dashboard_saves_only_this_list_and_keeps_a_rejected_one_to_correct():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        PRIORITY_SETUP + r"""
const box = document.getElementById('idle-channels');
const settings = (names, revision) => ({games_to_watch: [], idle_channels: names, idle_channels_revision: revision});
updateSettingsUI(settings(['one'], 1), true);
assert.equal(box.value, 'one');
assert.equal(box.disabled, false);
state.translations.gui.settings = {...state.translations.gui.settings, idle_channels_save_error: 'names only'};
const writes = [];
global.fetch = async (url, options) => {
    writes.push(JSON.parse(options.body));
    return writes.length === 1 ? {ok: false, status: 422}
        : {ok: true, json: async () => ({success: true, settings: settings(['one', 'two'], 2)})};
};
(async () => {
    box.value = 'not valid';
    await saveListSetting('idle_channels');
    assert.deepEqual(toasts, [['names only', 'error']]);
    assert.equal(box.value, 'not valid', 'a typo can be corrected');
    assert.deepEqual(state.settings.idle_channels, ['one']);
    box.value = 'one\nTwo';
    await saveListSetting('idle_channels');
    assert.deepEqual(writes, [{idle_channels: ['not valid']}, {idle_channels: ['one', 'Two']}]);
    assert.equal(box.value, 'one\ntwo');
    updateSettingsUI(settings(['one'], 1), true); // a late broadcast
    assert.deepEqual(state.settings.idle_channels, ['one', 'two']);
    state.translations.gui.auth = {request_failed: 'retry'};
    for (const fail of [async () => ({ok: false, status: 500}), async () => {throw new Error('offline');}]) {
        global.fetch = fail;
        box.value = 'valid';
        await saveListSetting('idle_channels');
        assert.deepEqual(toasts.at(-1), ['retry', 'error']);
        assert.equal(box.value, 'one\ntwo');
    }
    updateSettingsUI(settings(['three'], 3), true);
    assert.equal(box.value, 'three', 'a reconnect replaces an unchanged list');
    box.value = 'editing';
    updateSettingsUI(settings(['two'], 4), true);
    assert.equal(box.value, 'editing', 'a reconnect preserves newer typing');
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )
