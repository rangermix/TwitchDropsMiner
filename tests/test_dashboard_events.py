"""Late claim and socket shutdown callbacks must not replace newer dashboard state."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from src.config import WS_TOPICS_LIMIT, WebsocketTopic
from src.services.message_handlers import MessageHandlerService
from src.services.watch_service import WatchService
from src.utils.async_helpers import AwaitableValue
from src.web.gui_manager import WebGUIManager
from src.web.managers.campaigns import CampaignProgressManager
from src.web.managers.status import WebsocketStatusManager
from src.websocket.pool import WebsocketPool
from tests.test_drop_claim_correctness import _campaign, _drop, _twitch


@pytest.fixture
def dashboard():
    twitch = _twitch()
    twitch.watching_channel = AwaitableValue()
    events = AsyncMock()
    twitch.gui.progress = CampaignProgressManager(events)
    twitch.gui.display_drop = WebGUIManager.display_drop.__get__(twitch.gui)
    return twitch, events


@pytest.mark.asyncio
@pytest.mark.parametrize("display", ["idle", "matching", "reloaded", "other", "same id, other campaign"])
async def test_claim_only_stops_progress_for_the_finished_drop(dashboard, display):
    twitch, events = dashboard
    claimed = _campaign(twitch, _drop("a", minutes=59)).timed_drops["a"]
    twitch._drops = {"a": claimed}
    current = None
    if display == "matching":
        current = claimed
    elif display == "other":
        current = _campaign(twitch, _drop("b", minutes=12)).timed_drops["b"]
    elif display != "idle":
        current = _campaign(twitch, _drop("a", minutes=59)).timed_drops["a"]
        if display == "same id, other campaign":
            current.campaign.id = "other"
    if current is not None:
        current.display()
    await asyncio.sleep(0)
    before = twitch.gui.progress.get_current_drop()
    events.emit.reset_mock()

    with patch("src.services.message_handlers.asyncio.sleep", AsyncMock()):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "instance"},
        })
    await asyncio.sleep(0)
    assert claimed.is_claimed
    if display in ("matching", "reloaded"):
        assert twitch.gui.progress.get_current_drop() is None
        events.emit.assert_awaited_once_with("drop_progress_stop", {})
    else:
        assert twitch.gui.progress.get_current_drop() == before
        events.emit.assert_not_awaited()
    twitch.request_inventory_refresh.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("replan", ["none", "new drop", "switch", "pause"])
async def test_delayed_claim_follow_up_respects_newer_watch(dashboard, replan):
    twitch, events = dashboard
    twitch.watching_channel.set(SimpleNamespace(id=7))
    twitch._watch_service = WatchService(twitch)
    twitch._watch_service.stall = MagicMock()
    twitch._watching_restart = asyncio.Event()
    twitch.restart_watching = twitch._watch_service.restart_watching
    campaign = _campaign(twitch, _drop("a", minutes=59), _drop("b", minutes=12))
    campaign.can_earn = MagicMock(return_value=True)
    twitch._drops = campaign.timed_drops
    first, next_drop = twitch._drops["a"], twitch._drops["b"]
    first.display()
    await asyncio.sleep(0)
    events.emit.reset_mock()

    async def during_wait(delay):
        assert delay == 4
        if replan == "switch":
            twitch.watching_channel.set(SimpleNamespace(id=8))
        elif replan == "pause":
            twitch.watching_channel.clear()
        elif replan == "new drop":
            next_drop.display()

    with patch("src.services.message_handlers.asyncio.sleep", during_wait):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "instance"},
        })
    await asyncio.sleep(0)
    if replan == "new drop":
        assert twitch.gui.progress.get_current_drop()["drop_id"] == "b"
        assert events.emit.await_args_list == [
            call("drop_progress_stop", {}), call("drop_progress", twitch.gui.progress.get_current_drop()),
        ]
    else:
        assert twitch.gui.progress.get_current_drop() is None
    assert twitch._watching_restart.is_set() is (replan == "none")
    assert twitch.gql_request.await_count == (1 if replan in ("switch", "pause") else 2)


def _topic(index):
    return WebsocketTopic("Channel", "StreamState", index, AsyncMock())


@pytest.mark.asyncio
async def test_pool_shrink_recycles_topics_and_late_stop_cannot_overwrite_reused_slot():
    events = AsyncMock()
    status = WebsocketStatusManager(events)
    pool = WebsocketPool(SimpleNamespace(gui=SimpleNamespace(websockets=status)))
    pool.add_topics(_topic(index) for index in range(WS_TOPICS_LIMIT + 1))
    first, old = pool.websockets
    first.set_status("Connected")
    old.set_status("Connected")
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["total_topics"] == WS_TOPICS_LIMIT + 1

    # Recycle the tail topic into the first socket and immediately reuse index 1.
    pool.remove_topics([next(iter(first.topics))])
    assert len(pool.websockets) == 1
    pool.add_topics([_topic(100)])
    replacement = pool.websockets[1]
    replacement.set_status("Reconnected")
    await asyncio.sleep(0)
    updates = [call.args[1] for call in events.emit.await_args_list]
    assert any(data["total_websockets"] == 1 and data["total_topics"] == WS_TOPICS_LIMIT for data in updates)
    assert updates[-1]["status"] == "Reconnected"
    assert updates[-1]["total_topics"] == WS_TOPICS_LIMIT + 1
    events.emit.reset_mock()
    old.set_status("Disconnected", refresh_topics=True)
    await old.stop(remove=True)
    await asyncio.sleep(0)
    events.emit.assert_not_awaited()

    pool.remove_topics(list(replacement.topics))
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["total_websockets"] == 1
    assert events.emit.await_args.args[1]["total_topics"] == WS_TOPICS_LIMIT
    pool.remove_topics(list(first.topics))
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["total_websockets"] == 0
    assert events.emit.await_args.args[1]["total_topics"] == 0


@pytest.mark.asyncio
async def test_pool_keeps_status_on_pause_but_clears_it_with_topics():
    events = AsyncMock()
    status = WebsocketStatusManager(events)
    pool = WebsocketPool(SimpleNamespace(gui=SimpleNamespace(websockets=status)))
    pool.add_topics([_topic(1), _topic(2)])
    socket = pool.websockets[0]
    socket.set_status("Connected")
    await pool.stop()
    socket.set_status("Restarted")
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["total_topics"] == 2
    assert events.emit.await_args.args[1]["status"] == "Restarted"
    await pool.stop(clear_topics=True)
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["total_websockets"] == 0
    assert events.emit.await_args.args[1]["total_topics"] == 0
    pool.add_topics([_topic(3)])
    pool.websockets[0].set_status("New")
    socket.set_status("Old")
    await asyncio.sleep(0)
    assert events.emit.await_args.args[1]["status"] == "New"
    assert events.emit.await_args.args[1]["total_topics"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shrink_first", [False, True])
async def test_account_change_drains_retiring_socket_even_after_interrupted_shutdown(shrink_first):
    status = WebsocketStatusManager(AsyncMock())
    twitch = SimpleNamespace(gui=SimpleNamespace(websockets=status), identity=1)
    pool = WebsocketPool(twitch)
    entered, release = asyncio.Event(), asyncio.Event()
    closing, closed = asyncio.Event(), asyncio.Event()
    observed = []

    async def callback(user_id, data):
        entered.set()
        await release.wait()
        observed.append(twitch.identity)

    async def close():
        closing.set()
        await closed.wait()

    topic = WebsocketTopic("User", "Drops", 1, callback)
    pool.add_topics([topic])
    old = pool.websockets[0]
    old._ws.set(SimpleNamespace(close=close))
    old._handle_message({"data": {"topic": str(topic), "message": "{}"}})
    await asyncio.wait_for(entered.wait(), 2)
    callbacks = tuple(old._callback_tasks)
    try:
        if shrink_first:
            pool.remove_topics([str(topic)])
            await asyncio.wait_for(closing.wait(), 2)
        task = asyncio.create_task(pool.stop(clear_topics=True))
        await asyncio.wait_for(closing.wait(), 2)
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The transport finishes independently. A new connection already owns index zero.
        old._ws.clear()
        closed.set()
        pool.add_topics([_topic(9)])
        replacement = pool.websockets[0]
        assert replacement is not old
        replacement.set_status("New")
        await asyncio.sleep(0)
        assert status._websockets[0]["status"] == "New"
        await asyncio.wait_for(pool.stop(clear_topics=True), 2)
        twitch.identity = 2
        release.set()
        await asyncio.gather(*callbacks, return_exceptions=True)
        assert observed == []
        assert old.topics == {}
        assert status._websockets == {}
    finally:
        closed.set()
        for task in callbacks:
            task.cancel()
        await asyncio.gather(*callbacks, return_exceptions=True)
