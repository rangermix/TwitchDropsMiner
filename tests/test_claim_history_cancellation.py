"""A confirmed Twitch claim must survive cancelled announcement work."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from src.drop_history import DropHistory
from tests.test_watch_drop_filtering import _campaign, _drop


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["dashboard", "telegram", "discord"])
async def test_confirmed_claim_is_saved_before_announcement_cancellation(tmp_path, stage):
    campaign = _campaign("history", [_drop("earned", "Reward", 30)])
    drop = campaign.timed_drops["earned"]
    drop.update_claim("instance")
    client = campaign._twitch
    client.drop_history = DropHistory(tmp_path)
    client.gql_request = AsyncMock(
        return_value={"data": {"claimDropRewards": {"status": "ELIGIBLE_FOR_ALL"}}}
    )
    client.gui.broadcast_wanted_items_now = AsyncMock()
    drop._send_telegram_notification = AsyncMock()
    drop._send_discord_notification = AsyncMock()
    reached = asyncio.Event()

    async def interrupted():
        reached.set()
        await asyncio.Event().wait()

    if stage == "dashboard":
        client.gui.broadcast_wanted_items_now = interrupted
    else:
        setattr(drop, f"_send_{stage}_notification", interrupted)

    task = asyncio.create_task(drop.claim())
    try:
        await asyncio.wait_for(reached.wait(), 1)
        assert drop.is_claimed
        assert [entry["id"] for entry in DropHistory(tmp_path).get_entries()] == [drop.id]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [entry["id"] for entry in DropHistory(tmp_path).get_entries()] == [drop.id]
        assert await drop.claim()
        client.gql_request.assert_awaited_once()
        assert DropHistory(tmp_path).total_count == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancellation_before_claim_confirmation_does_not_record_history(tmp_path):
    campaign = _campaign("history", [_drop("earned", "Reward", 30)])
    drop = campaign.timed_drops["earned"]
    drop.update_claim("instance")
    client = campaign._twitch
    client.drop_history = DropHistory(tmp_path)
    reached = asyncio.Event()

    async def pending_claim(*_args, **_kwargs):
        reached.set()
        await asyncio.Event().wait()

    client.gql_request = pending_claim
    task = asyncio.create_task(drop.claim())
    try:
        await asyncio.wait_for(reached.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not drop.is_claimed
        assert DropHistory(tmp_path).total_count == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
