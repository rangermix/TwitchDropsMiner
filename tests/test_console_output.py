from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import uvicorn

from src.web import app
from src.web.managers.console import ConsoleOutputManager


@pytest.mark.asyncio
async def test_identical_keyed_messages_are_collapsed():
    broadcaster = AsyncMock()
    output = ConsoleOutputManager(broadcaster)

    with patch("src.web.managers.console.logger") as logger:
        output.print("Waiting", collapse_key="status.no_campaign")
        output.print("Waiting", collapse_key="status.no_campaign")
        await asyncio.sleep(0)

    assert len(output.get_history()) == 1
    broadcaster.emit.assert_awaited_once()
    logger.info.assert_called_once_with("Waiting")


@pytest.mark.asyncio
async def test_lines_older_than_a_day_leave_the_history():
    now = [1000.0]
    output = ConsoleOutputManager(AsyncMock(), clock=lambda: now[0])

    output.print("a")
    now[0] += 86400
    assert len(output.get_history()) == 1, "exactly a day old is still kept"
    now[0] += 1
    output.print("b")
    await asyncio.sleep(0)

    history = output.get_history()
    assert len(history) == 1 and history[0].endswith("| b")


@pytest.mark.asyncio
async def test_an_aged_out_collapsed_line_can_appear_again():
    now = [1000.0]
    broadcaster = AsyncMock()
    output = ConsoleOutputManager(broadcaster, clock=lambda: now[0])

    output.print("Waiting", collapse_key="status.no_campaign")
    now[0] += 86401
    output.print("Waiting", collapse_key="status.no_campaign")
    await asyncio.sleep(0)

    assert len(output.get_history()) == 1
    assert broadcaster.emit.await_count == 2


@pytest.mark.asyncio
async def test_history_prunes_without_a_new_message():
    now = [1000.0]
    output = ConsoleOutputManager(AsyncMock(), echo=False, clock=lambda: now[0])
    output.print("a")
    await asyncio.sleep(0)
    now[0] += 86401
    assert output.get_history() == []


@pytest.mark.asyncio
async def test_intervening_message_resets_collapsing():
    broadcaster = AsyncMock()
    output = ConsoleOutputManager(broadcaster)

    output.print("Waiting", collapse_key="status.no_campaign")
    output.print("Campaign refresh started")
    output.print("Waiting", collapse_key="status.no_campaign")
    await asyncio.sleep(0)

    assert len(output.get_history()) == 3
    assert broadcaster.emit.await_count == 3


@pytest.mark.asyncio
async def test_changed_text_with_same_key_is_emitted():
    broadcaster = AsyncMock()
    output = ConsoleOutputManager(broadcaster)

    output.print("Waiting", collapse_key="status.no_campaign")
    output.print("En attente", collapse_key="status.no_campaign")
    await asyncio.sleep(0)

    assert len(output.get_history()) == 2
    assert broadcaster.emit.await_count == 2


@pytest.mark.asyncio
async def test_unkeyed_duplicates_keep_existing_behavior():
    broadcaster = AsyncMock()
    output = ConsoleOutputManager(broadcaster)

    output.print("Ordinary message")
    output.print("Ordinary message")
    await asyncio.sleep(0)

    assert len(output.get_history()) == 2
    assert broadcaster.emit.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("by_signal", [False, True])
async def test_exit_keeps_dashboard_open_for_final_console_lines(monkeypatch, by_signal):
    delivered = []
    closed = False

    async def close_connections(self, sockets=None):
        nonlocal closed
        closed = True

    async def emit(event, data):
        # Socket.IO has to schedule its writers before Uvicorn closes connections.
        await asyncio.sleep(0)
        if not closed:
            delivered.append(data["message"])

    monkeypatch.setattr(uvicorn.Server, "shutdown", close_connections)
    server = app.DashboardServer(uvicorn.Config(app.socket_app))
    monkeypatch.setattr(app, "_server_instance", server)
    output = ConsoleOutputManager(AsyncMock(emit=emit))
    if by_signal:
        # Uvicorn can see the signal before the miner has queued its last lines.
        server.should_exit = True
        shutdown = asyncio.create_task(server.shutdown())
        await asyncio.sleep(0)
    output.print("Fatal error")
    output.print("Exiting")
    if not by_signal:
        await app.shutdown_server()
        assert server.should_exit
        shutdown = asyncio.create_task(server.shutdown())
    await asyncio.wait_for(shutdown, timeout=1)

    assert delivered == output.get_history()
    assert closed


@pytest.mark.asyncio
async def test_cancelling_dashboard_grace_still_closes_connections(monkeypatch):
    close = AsyncMock()
    monkeypatch.setattr(uvicorn.Server, "shutdown", close)
    server = app.DashboardServer(uvicorn.Config(app.socket_app))
    shutdown = asyncio.create_task(server.shutdown())
    await asyncio.sleep(0)
    shutdown.cancel()
    with pytest.raises(asyncio.CancelledError):
        await shutdown
    assert server.force_exit
    close.assert_awaited_once()
