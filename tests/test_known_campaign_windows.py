"""Exercise known time boundaries without waiting or contacting Twitch."""

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config import GQL_OPERATIONS, State
from src.models import DropsCampaign
from src.services.maintenance import MaintenanceService
from tests.test_auto_claim import _campaign_payload, settings_path, twitch_client  # noqa: F401
from tests.test_session_lifecycle import miner
from tests.test_special_game_watch import _channel
from tests.test_watch_drop_filtering import _drop


START = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        instant = START

        @classmethod
        def now(cls, tz):
            return cls.instant.astimezone(tz)

        @classmethod
        async def sleep(cls, seconds):
            cls.instant += timedelta(seconds=max(0, seconds))

    for module in ("models.campaign", "models.drop", "services.inventory_service",
                   "services.stream_selector", "services.maintenance"):
        monkeypatch.setattr(f"src.{module}.datetime", Clock)
    monkeypatch.setattr("src.services.maintenance.asyncio", SimpleNamespace(sleep=Clock.sleep))
    return Clock


def configure_window(client, upcoming, *, fallback=False, held=False):
    client.settings.minimum_refresh_interval_minutes = 120
    client.settings.games_to_watch = ["Test Game"]
    client.settings.priority_list_only = True
    start = START + timedelta(minutes=90)
    end = start + timedelta(minutes=20)
    if held:
        # The drop is already active, but a prior hold must be shortened to leave
        # a final attempt: 110 minutes - 5 required - 15 slack = minute 90.
        payload = _campaign_payload([_drop("short", "Short", 5, ends_at=end.isoformat())])
        previous = DropsCampaign(client, payload, {}).timed_drops["short"]
        previous._uncredited_until = START + timedelta(hours=6)
        client._drops[previous.id] = previous
    else:
        payload = _campaign_payload([_drop("short", "Short", 10, starts_at=start.isoformat(), ends_at=end.isoformat())])
        if upcoming:
            payload.update(status="UPCOMING", startAt=start.isoformat(), endAt=end.isoformat())
    campaigns = {payload["id"]: payload}
    if fallback:
        other = _campaign_payload([_drop("long", "Long", 180)])
        other.update(id="backup", game={"id": "2", "name": "Backup"})
        campaigns[other["id"]] = other
        client.settings.games_to_watch.append("Backup")
    mock_inventory(client, campaigns)
    return start, end


def mock_inventory(client, campaigns):
    client.gql_request = AsyncMock(side_effect=[
        {"data": {"currentUser": {"inventory": {"dropCampaignsInProgress": [], "gameEventDrops": []}}}},
        {"data": {"currentUser": {"dropCampaigns": list(campaigns.values())}}},
    ])
    client._inventory_service.fetch_campaigns = AsyncMock(return_value=campaigns)
    client._inventory_service.fetch_reward_campaigns = AsyncMock(return_value=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["claimed", "nonwatch", "expired", "outside"])
async def test_inactive_windows_do_not_schedule_game_searches(
    clock, twitch_client, reason,  # noqa: F811 - imported pytest fixture
):
    client = twitch_client
    client.settings.minimum_refresh_interval_minutes = 120
    start = START + timedelta(minutes=90)
    end = start + timedelta(minutes=20)
    drop = _drop("short", "Short", 10, starts_at=start.isoformat(), ends_at=end.isoformat())
    payload = _campaign_payload([drop])
    if reason == "claimed":
        drop["self"] = {"isClaimed": True, "dropInstanceID": None, "currentMinutesWatched": 10}
    elif reason == "nonwatch":
        drop["requiredMinutesWatched"] = 0
    elif reason == "expired":
        # A stale catalog status must not override a past campaign deadline.
        payload["endAt"] = (START - timedelta(minutes=1)).isoformat()
    else:
        payload["endAt"] = start.isoformat()
    mock_inventory(client, {"campaign": payload})
    client.request_games_update = MagicMock()
    client.request_inventory_refresh = MagicMock()
    await client.fetch_inventory()
    await client._mnt_task
    assert "short" in client._drops
    client.request_games_update.assert_not_called()
    client.request_inventory_refresh.assert_called_once_with()


@pytest.mark.asyncio
async def test_unselected_game_can_be_enabled_before_window(
    clock, twitch_client,  # noqa: F811 - imported pytest fixture
):
    client = twitch_client
    start, _ = configure_window(client, upcoming=True)
    client.settings.games_to_watch = []
    client._maintenance_service.run_maintenance_task = AsyncMock()
    await client.fetch_inventory()
    await client._mnt_task
    assert client._mnt_triggers[0] == start - timedelta(hours=1) + timedelta.resolution
    clock.instant = client._mnt_triggers[0]
    assert not client._stream_selector.get_wanted_games(client.settings, client.inventory)
    client.settings.games_to_watch = ["Test Game"]
    assert client._stream_selector.get_wanted_games(client.settings, client.inventory) == [client.inventory[0].game]


@pytest.mark.asyncio
@pytest.mark.parametrize("upcoming", [False, True])
async def test_inventory_wakes_for_future_drop_or_campaign_without_another_fetch(
    clock, twitch_client, upcoming,  # noqa: F811 - imported pytest fixture
):
    client = twitch_client
    start, end = configure_window(client, upcoming)
    updates = []
    reloads = []

    def games_update():
        games = client._stream_selector.get_wanted_games(client.settings, client.inventory)
        updates.append((clock.instant, [game.name for game in games]))

    client.request_games_update = games_update
    client.request_inventory_refresh = lambda: reloads.append(clock.instant)
    await client.fetch_inventory()
    assert client.gql_request.await_args_list[0].args[0] is GQL_OPERATIONS["Inventory"]
    assert not client._stream_selector.get_wanted_games(client.settings, client.inventory)
    await client._mnt_task
    assert updates == [
        (start - timedelta(hours=1) + timedelta.resolution, ["Test Game"]),
        (start, ["Test Game"]),
        (end, []),
    ]
    assert reloads == [START + timedelta(hours=2)]
    assert client.gql_request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["idle", "automatic", "manual"])
@pytest.mark.parametrize("held", [False, True], ids=["upcoming", "held"])
async def test_known_window_reselects_channels_without_changing_priorities(
    clock, twitch_client, monkeypatch, mode, held,  # noqa: F811 - imported pytest fixture
):
    client = twitch_client
    start, end = configure_window(client, upcoming=True, fallback=mode != "idle", held=held)
    priorities = list(client.settings.games_to_watch)
    monkeypatch.setattr("src.core.client.datetime", clock)
    client.is_mining_time = lambda: True
    client._ensure_api_clients = MagicMock()
    client.get_auth = AsyncMock(return_value=SimpleNamespace(user_id=42))
    client.websocket = MagicMock(start=AsyncMock())
    client._watch_service.watch_loop = AsyncMock()
    client._mining_schedule_loop = AsyncMock()
    client.gui.channels.get_selection.return_value = None
    channel = _channel(client, {"id": "1", "name": "Test Game"})
    backup = _channel(client, {"id": "2", "name": "Backup"}, id=999) if mode != "idle" else None
    if mode == "manual":
        client.enter_manual_mode(backup)
    client.get_live_streams = AsyncMock(
        side_effect=lambda game, **kwargs: [channel] if game == channel.game else [backup]
    )
    client._channel_service.refresh_watched_channel = AsyncMock()
    client._channel_service.filter_banned_channels = AsyncMock(
        side_effect=lambda channels, retained_channels: list(channels)
    )

    # Advance maintenance only after the state machine has finished each transition.
    settled = asyncio.Event()
    wait = client._state_change.wait
    observations = []

    async def wait_for_work():
        if not client._state_change.is_set():
            observations.append((clock.instant, client.watching_channel.get_with_default(None)))
            settled.set()
        await wait()

    async def advance(seconds):
        await settled.wait()
        settled.clear()
        if clock.instant + timedelta(seconds=seconds) > end:
            client.close()
            raise asyncio.CancelledError
        await clock.sleep(seconds)

    monkeypatch.setattr(client._state_change, "wait", wait_for_work)
    monkeypatch.setattr("src.services.maintenance.asyncio.sleep", advance)
    try:
        await asyncio.wait_for(client._run(), 2)
    finally:
        tasks = [task for task in (client._mnt_task, client._watching_task, client._schedule_task) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert observations == [
        (START, backup), (start - timedelta(hours=1) + timedelta.resolution, backup),
        (start, backup if mode == "manual" else channel), (end, backup),
    ]
    assert client.settings.games_to_watch == priorities
    assert client.is_manual_mode() is (mode == "manual")
    assert client.get_live_streams.await_count == (2 if mode == "idle" else 6)
    assert client.gql_request.await_count == 2


@pytest.mark.asyncio
async def test_maintenance_coalesces_late_events_and_prioritizes_reload(clock, monkeypatch):
    deadline = START + timedelta(minutes=30)
    first = START + timedelta(minutes=1)
    client = SimpleNamespace(
        settings=SimpleNamespace(minimum_refresh_interval_minutes=30),
        _mnt_triggers=deque([first, first + timedelta(seconds=1), deadline]),
        change_state=MagicMock(), request_games_update=MagicMock(), request_inventory_refresh=MagicMock(),
    )
    wakes = iter([first - timedelta(seconds=1), first + timedelta(seconds=2), deadline])

    async def wake(seconds):
        assert seconds > 0
        clock.instant = next(wakes)

    monkeypatch.setattr("src.services.maintenance.asyncio.sleep", wake)
    await MaintenanceService(client).run_maintenance_task()
    client.change_state.assert_not_called()
    client.request_games_update.assert_called_once_with()
    client.request_inventory_refresh.assert_called_once_with()


@pytest.mark.asyncio
async def test_cancelling_sleep_does_not_consume_boundary(clock, monkeypatch):
    first = START + timedelta(minutes=5)
    client = SimpleNamespace(
        settings=SimpleNamespace(minimum_refresh_interval_minutes=30),
        _mnt_triggers=deque([first]), request_games_update=MagicMock(), request_inventory_refresh=MagicMock(),
    )
    monkeypatch.setattr("src.services.maintenance.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await MaintenanceService(client).run_maintenance_task()
    assert list(client._mnt_triggers) == [first]
    client.request_games_update.assert_not_called()
    client.request_inventory_refresh.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("state,open_hours,expected", [
    (State.IDLE, True, State.GAMES_UPDATE),
    (State.IDLE, False, State.IDLE),
    (State.INVENTORY_FETCH, True, State.INVENTORY_FETCH),
    (State.EXIT, True, State.EXIT),
])
async def test_wakeup_respects_client_state(clock, monkeypatch, tmp_path, state, open_hours, expected):
    client = miner(tmp_path, monkeypatch)
    client._state = state
    client._inventory_loaded = True
    client.is_mining_time = lambda: open_hours
    client.settings.minimum_refresh_interval_minutes = 30
    client._mnt_triggers.append(START + timedelta(minutes=1))

    async def stop_after_boundary(seconds):
        if clock.instant != START:
            raise asyncio.CancelledError
        await clock.sleep(seconds)

    monkeypatch.setattr("src.services.maintenance.asyncio.sleep", stop_after_boundary)
    with pytest.raises(asyncio.CancelledError):
        await client._maintenance_service.run_maintenance_task()
    assert client._state is state
    assert client._games_update_pending is (state is not State.EXIT)
    client._activate_pending_games_update()
    assert client._state is expected
