"""Dashboard emit tasks stay referenced until they finish."""

from __future__ import annotations

import asyncio
import gc
import weakref

import pytest

from src.web.managers import broadcaster


@pytest.mark.asyncio
async def test_pending_task_survives_collection_and_is_released_when_done(monkeypatch):
    monkeypatch.setattr(broadcaster, "_tasks", set())

    async def wait_forever():
        # Only the coroutine references this future, so nothing else keeps the task alive.
        await asyncio.get_running_loop().create_future()

    reference = weakref.ref(broadcaster.track_task(wait_forever()))
    await asyncio.sleep(0)
    gc.collect()

    task = reference()
    assert task is not None and not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not broadcaster._tasks


@pytest.mark.asyncio
async def test_unretrieved_exception_is_still_reported(monkeypatch):
    monkeypatch.setattr(broadcaster, "_tasks", set())
    reported: list[str] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: reported.append(str(context["exception"]))
    )

    async def fail():
        raise RuntimeError("emit failed")

    broadcaster.track_task(fail())
    await asyncio.sleep(0)  # run the task
    await asyncio.sleep(0)  # run its done callback
    gc.collect()

    assert not broadcaster._tasks
    assert reported == ["emit failed"]
