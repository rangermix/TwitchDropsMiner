"""Viewer counts of many channels reach the dashboard in one event."""

import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.web.managers import channels as channels_module
from src.web.managers.channels import ChannelListManager
from tests.javascript_helpers import APP_JS, NODE, extract_javascript_function


def _channel(id, viewers=10, online=True):
    return SimpleNamespace(
        id=id, name=f"c{id}", login=f"c{id}", url="", game=None, viewers=viewers,
        online=online, drops_enabled=True, acl_based=False,
    )


@pytest.fixture
def shown(monkeypatch):
    """A manager that shows three channels, and the events it sent after that."""
    monkeypatch.setattr(channels_module, "VIEWERS_SECONDS", 0.01)
    emit = AsyncMock()
    manager = ChannelListManager(MagicMock(emit=emit))
    manager.track = [_channel(1), _channel(2), _channel(3)]
    return manager, emit


async def _events(manager, emit, change):
    manager.batch_update(manager.track)
    await asyncio.sleep(0)
    emit.reset_mock()
    change()
    await asyncio.sleep(0.05)
    return [call.args for call in emit.await_args_list]


@pytest.mark.asyncio
async def test_viewer_counts_are_sent_together(shown):
    manager, emit = shown

    def change():
        for viewers in (20, 30):
            for channel in manager.track[:2]:
                channel.viewers = viewers
                manager.display(channel)

    assert await _events(manager, emit, change) == [("channel_viewers", {1: 30, 2: 30})]
    assert [data["viewers"] for data in manager.get_channels()] == [30, 30, 10]
    # The next change starts a new round.
    manager.display(_channel(3, viewers=40))
    await asyncio.sleep(0.05)
    assert emit.await_args.args == ("channel_viewers", {3: 40})


@pytest.mark.asyncio
async def test_a_new_count_is_sent_after_an_older_channel_event(shown, monkeypatch):
    manager, emit = shown
    due = asyncio.Event()
    monkeypatch.setattr(
        channels_module, "asyncio", SimpleNamespace(sleep=lambda _: due.wait(), create_task=asyncio.create_task))
    channel = manager.track[0]

    def view(viewers):
        channel.viewers = viewers
        manager.display(channel)

    manager.batch_update(manager.track)
    view(20)
    await asyncio.sleep(0)
    emit.reset_mock()
    due.set()  # the waiting counts are due while two more events arrive
    channel.drops_enabled = False
    manager.display(channel)
    view(30)
    await asyncio.sleep(0.01)
    sent = [call.args for call in emit.await_args_list]
    assert [event for event, _ in sent] == ["channel_update", "channel_viewers"]
    assert sent[0][1]["viewers"] == 20 and sent[1][1] == {1: 30}


@pytest.mark.asyncio
async def test_other_changes_go_out_at_once_and_are_not_undone(shown):
    manager, emit = shown

    def change():
        manager.display(_channel(1, viewers=20))
        manager.display(_channel(1, viewers=None, online=False))
        manager.display(_channel(2, viewers=20))
        manager.remove(_channel(2))

    events = await _events(manager, emit, change)
    assert [event for event, _ in events] == [
        "channel_update", "channel_remove", "channel_viewers",
    ]
    assert events[0][1]["online"] is False
    # The count that waited is neither put back on the offline channel nor on the removed one.
    assert events[2][1] == {1: None}


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_page_redraws_once_and_ignores_unknown_channels():
    source = extract_javascript_function(APP_JS.read_text(encoding="utf-8"), "updateViewers")
    script = f"""
{source}
const state = {{channels: {{1: {{id: 1, viewers: 1}}, 2: {{id: 2, viewers: 2}}}}}};
let draws = 0;
function renderChannels() {{ draws += 1; }}
updateViewers({{1: 10, 2: null, 9: 90}});
process.stdout.write(JSON.stringify([draws, state.channels]));
"""
    done = subprocess.run([NODE, "-"], check=True, capture_output=True, input=script, text=True)
    assert json.loads(done.stdout) == [
        1, {"1": {"id": 1, "viewers": 10}, "2": {"id": 2, "viewers": None}},
    ]
