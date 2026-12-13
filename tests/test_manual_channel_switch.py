"""Live channel callbacks must respect the manual target used by CHANNEL_SWITCH."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import State
from src.models.game import Game
from tests.test_session_lifecycle import miner
from tests.test_special_game_watch import OTHER_GAME, SPECIAL_EVENTS, TEST_GAME, _campaign, _channel


@pytest.fixture
def manual_client(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    client.settings = MagicMock(drop_name_blacklist=[], prefer_followed_channels=False)
    client.is_mining_time = lambda: True
    first = _campaign(client, TEST_GAME, acl=False)
    second = _campaign(client, OTHER_GAME, acl=False)
    client.inventory = [first, second]
    client.wanted_games = [first.game, second.game]
    client.settings.games_to_watch = [first.game.name, second.game.name]
    client.settings.priority_list_only = True
    client.settings.reward_priority = []
    current = _channel(client, OTHER_GAME, id=200)
    client.watching_channel.set(current)
    client.enter_manual_mode(current)
    return client, current


@pytest.mark.parametrize("online_event", [False, True])
def test_live_callback_cannot_replace_manual_game(manual_client, online_event):
    client, current = manual_client
    candidate = _channel(client, TEST_GAME, id=300)
    assert client.can_watch(candidate)
    client.watch = MagicMock()

    client._message_handler_service.on_channel_update(
        candidate, None if online_event else candidate._stream, candidate._stream
    )

    client.watch.assert_not_called()
    assert client.watching_channel.get_with_default(None) is current
    assert client.get_manual_mode_info()["game_name"] == OTHER_GAME["name"]


def test_manual_channel_is_retained_over_higher_priority_same_game_channel(manual_client):
    client, current = manual_client
    current.acl_based = False
    candidate = _channel(client, OTHER_GAME, id=300)
    assert client.can_watch(candidate)
    assert not client.should_switch(candidate)


@pytest.mark.parametrize("current_state", ["offline", "missing", "changed_game"])
def test_manual_failover_waits_for_same_game(manual_client, current_state):
    client, current = manual_client
    if current_state == "offline":
        current._stream = None
    elif current_state == "missing":
        client.watching_channel.clear()
    else:
        current._stream.game = Game(TEST_GAME)

    same_game = _channel(client, OTHER_GAME, id=300)
    other_game = _channel(client, TEST_GAME, id=400)
    assert client.can_watch(same_game)
    assert client.can_watch(other_game)
    assert client.should_switch(same_game)
    assert not client.should_switch(other_game)


def test_leaving_manual_mode_restores_automatic_switching(manual_client):
    client, _ = manual_client
    candidate = _channel(client, TEST_GAME, id=300)
    client.clear_manual_mode()
    assert client.should_switch(candidate)


def test_automatic_mode_keeps_priority_decisions(manual_client):
    client, current = manual_client
    client.clear_manual_mode()
    client.watching_channel.set(_channel(client, TEST_GAME, id=300))
    assert not client.should_switch(current)


@pytest.mark.parametrize("returning_online", [False, True])
def test_watched_stream_changing_to_another_eligible_game_requests_selection(manual_client, returning_online):
    client, current = manual_client
    before = current._stream
    current._stream = _channel(client, TEST_GAME, id=current.id)._stream
    assert client.can_watch(current)
    client._state = State.IDLE
    client.on_channel_update(current, None if returning_online else before, current._stream)
    assert client._state is State.CHANNEL_SWITCH


def test_live_failover_updates_manual_target_and_broadcast(manual_client):
    client, current = manual_client
    current._stream = None
    replacement = _channel(client, OTHER_GAME, id=300)
    client.gui.broadcast_manual_mode_change.reset_mock()
    client.on_channel_update(replacement, None, replacement._stream)
    assert client.watching_channel.get_with_default(None) is replacement
    assert client.get_manual_mode_info()["channel_name"] == replacement.name
    client.gui.broadcast_manual_mode_change.assert_called_once_with(client.get_manual_mode_info())


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["fallback", "automatic", "explicit", "categoryless"])
async def test_selection_after_manual_stream_changes_game(manual_client, choice):
    client, current = manual_client
    current._stream.game = Game(TEST_GAME)
    replacement = _channel(client, OTHER_GAME, id=300)
    client.channels[current.id] = current
    if choice != "automatic":
        client.channels[replacement.id] = replacement
    selected = current if choice == "explicit" else None
    if choice == "categoryless":
        # A participating Special Events stream needs no streamed category.
        _campaign(client, SPECIAL_EVENTS)
        selected = _channel(client, None, drops_enabled=False)
        client.channels[selected.id] = selected
        assert client.can_watch(selected)
    client.gui.channels.get_selection.return_value = selected
    client._state = State.CHANNEL_SWITCH
    client._ensure_api_clients = MagicMock()
    client.request_inventory_refresh = MagicMock()
    client.get_auth = AsyncMock(return_value=SimpleNamespace(user_id=42))
    client.websocket.start = AsyncMock()
    client.websocket.add_topics = MagicMock()
    client._watch_service.watch_loop = AsyncMock(side_effect=client.close)
    client._mining_schedule_loop = AsyncMock()
    client.gui.broadcast_manual_mode_change.reset_mock()
    await asyncio.wait_for(client._run(), 1)
    client.gui.channels.get_selection.assert_called_once()
    expected = replacement if choice == "fallback" else selected or current
    assert client.watching_channel.get_with_default(None) is expected
    assert client.is_manual_mode() is (choice in ("fallback", "explicit"))
    if client.is_manual_mode():
        assert client.get_manual_mode_info()["game_name"] == expected.game.name
    client.gui.broadcast_manual_mode_change.assert_called_once_with(client.get_manual_mode_info())
