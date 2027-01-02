"""What dashboard clients see when an inventory snapshot is published."""

import asyncio
import json
import re
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import State
from src.config.settings import default_settings
from src.exceptions import ExitRequest
from src.models import DropsCampaign
from src.models.drop import DropClaimLedger
from src.services.game_order import TemporaryGameOrder
from src.services.inventory_service import InventoryService
from src.utils.async_helpers import AwaitableValue
from src.web.gui_manager import WebGUIManager


INVENTORY_EVENTS = ("inventory_clear", "inventory_batch_update", "campaign_add")
NOW = datetime.now(UTC)
# `sample_campaigns` with something to show, in inventory order.
SHOWN = ["expired", "upcoming", "sooner", "later", "unlinked"]


class SocketServer:
    """Fake Socket.IO server: records what goes over the wire."""

    def __init__(self):
        self.events = []
        self.holding = None
        self.on_inventory = lambda: None

    async def emit(self, event, data, **_):
        # The real server can wait for an earlier event to finish enqueueing.
        await asyncio.sleep(0)
        self.events.append((event, json.loads(json.dumps(data))))
        if event not in ("campaign_add", "inventory_batch_update"):
            return
        self.on_inventory()
        if self.holding is not None:
            holding, self.holding = self.holding, None
            holding.set()
            await asyncio.Event().wait()

    def inventory_events(self):
        return [event for event, _ in self.events if event in INVENTORY_EVENTS]

    def client_view(self):
        """Replay the events the way web/static/app.js applies them."""
        campaigns = {}
        for event, data in self.events:
            if event == "inventory_clear":
                campaigns = {}
            elif event == "campaign_add":
                campaigns[data["id"]] = data
            elif event == "inventory_batch_update":
                campaigns = {campaign["id"]: campaign for campaign in data["campaigns"]}
        return list(campaigns.values())


def make_miner(**settings):
    twitch = SimpleNamespace(
        settings=SimpleNamespace(**{**default_settings, **settings}), _drops={}, _campaigns={},
        inventory=[], wanted_games=[], channels={}, watching_channel=AwaitableValue(),
        game_order=TemporaryGameOrder(), _mnt_triggers=deque(), _mnt_task=None,
        _maintenance_service=SimpleNamespace(run_maintenance_task=AsyncMock()),
        _state=State.INVENTORY_FETCH, request_games_update=lambda: None,
        clear_game_order=lambda: None, is_mining_time=lambda: True,
        _manual_target_channel=None, drop_claims=DropClaimLedger(),
    )
    twitch.gui = WebGUIManager(twitch)
    socket = SocketServer()
    twitch.gui.set_socketio(socket)
    service = InventoryService(twitch)
    service.fetch_reward_campaigns = AsyncMock(return_value=[])
    return SimpleNamespace(twitch=twitch, socket=socket, service=service)


def make_campaign(
    twitch, campaign_id, *, game=(1, "Alpha"), starts=-1.0, ends=1.0, linked=True,
    minutes=(30,), benefits=None, acl=(), status="ACTIVE",
):
    """Build a real campaign; `starts`/`ends` are days from now, 0 minutes is a subscription."""
    starts_at = (NOW + timedelta(days=starts)).isoformat()
    ends_at = (NOW + timedelta(days=ends)).isoformat()
    drops = [
        {
            "id": f"{campaign_id}-{index}", "name": f"Drop {index}",
            "startAt": starts_at, "endAt": ends_at, "requiredMinutesWatched": required,
            "preconditionDrops": [],
            "benefitEdges": [{"benefit": {
                "id": f"benefit-{campaign_id}-{index}", "name": f"Reward {index}",
                "distributionType": benefits[index] if benefits else "DIRECT_ENTITLEMENT",
                "imageAssetURL": "https://example.test/reward.png",
            }}],
        }
        for index, required in enumerate(minutes)
    ]
    return DropsCampaign(twitch, {
        "id": campaign_id, "name": f"Campaign {campaign_id}", "status": status,
        "game": {"id": str(game[0]), "name": game[1], "boxArtURL": "https://example.test/box.jpg"},
        "self": {"isAccountConnected": linked}, "accountLinkURL": "https://example.test/link",
        "startAt": starts_at, "endAt": ends_at,
        "allow": {"channels": [{"id": str(i), "name": f"channel{i}"} for i in acl]},
        "timeBasedDrops": drops,
    }, {})


def sample_campaigns(twitch):
    """Input order differs from inventory order; one campaign has nothing to show."""
    return [
        make_campaign(twitch, "unlinked", linked=False, ends=2),
        make_campaign(twitch, "later", ends=5, minutes=(30, 60)),
        make_campaign(twitch, "subscription-only", ends=3, minutes=(0,)),
        make_campaign(twitch, "upcoming", starts=1, ends=4),
        make_campaign(twitch, "sooner", ends=2, minutes=(0, 30)),
        make_campaign(twitch, "expired", starts=-3, ends=-1),
    ]


async def drain():
    for _ in range(5):
        await asyncio.sleep(0)


async def publish(miner, campaigns):
    await miner.service._publish_inventory(campaigns, time.monotonic())
    await drain()


async def as_added_one_by_one(campaigns):
    """The payloads `add_campaign` sends for these campaigns, in this order."""
    miner = make_miner()
    for campaign in campaigns:
        await miner.twitch.gui.inv.add_campaign(campaign)
    return miner.socket.client_view()


@pytest.mark.asyncio
async def test_clients_end_up_with_every_visible_campaign_in_inventory_order():
    miner = make_miner()
    campaigns = sample_campaigns(miner.twitch)

    await publish(miner, campaigns)

    view = miner.socket.client_view()
    assert view == await as_added_one_by_one(miner.twitch.inventory)
    visible = [c.id for c in miner.twitch.inventory if c.id != "subscription-only"]
    assert [campaign["id"] for campaign in view] == visible
    assert len(miner.twitch.inventory) == 6


@pytest.mark.asyncio
async def test_status_counter_runs_from_zero_to_the_campaign_count():
    miner = make_miner()

    await publish(miner, sample_campaigns(miner.twitch))

    counters = [
        (int(match[1]), int(match[2]))
        for event, data in miner.socket.events
        if event == "status_update" and (match := re.search(r"\((\d+)/(\d+)\)", data["status"]))
    ]
    assert counters == [(done, 6) for done in range(7)]


async def add_one(miner, campaign_id):
    """A single add outside a reload reaches clients as its own `campaign_add`."""
    campaign = make_campaign(miner.twitch, campaign_id)
    before = len(miner.socket.events)
    await miner.twitch.gui.inv.add_campaign(campaign)
    await drain()
    assert miner.socket.events[before:] == [
        ("campaign_add", (await as_added_one_by_one([campaign]))[0])
    ]


@pytest.mark.asyncio
async def test_single_add_outside_a_reload_emits_campaign_add():
    miner = make_miner()
    await add_one(miner, "before-any-publish")
    await publish(miner, sample_campaigns(miner.twitch))
    await add_one(miner, "after-publish")


@pytest.mark.asyncio
async def test_exit_during_publish_raises():
    miner = make_miner()

    async def exit_while_fetching():
        miner.twitch._state = State.EXIT
        return []

    miner.service.fetch_reward_campaigns = exit_while_fetching

    with pytest.raises(ExitRequest):
        await publish(miner, sample_campaigns(miner.twitch))


@pytest.mark.asyncio
async def test_exit_while_the_inventory_is_sent_raises_without_reward_alerts():
    miner = make_miner()
    alert = AsyncMock()
    queued = (SimpleNamespace(announce_grant=alert), 1)
    miner.service._reward_ledger.pending_alerts.append(queued)
    await publish(miner, sample_campaigns(miner.twitch))
    alert.assert_awaited_once_with(1)  # a publish that runs to the end sends it

    alert.reset_mock()
    miner.service._reward_ledger.pending_alerts.append(queued)
    miner.socket.on_inventory = lambda: setattr(miner.twitch, "_state", State.EXIT)
    with pytest.raises(ExitRequest):
        await publish(miner, sample_campaigns(miner.twitch))
    alert.assert_not_awaited()


async def fail_publish(miner):
    campaigns = sample_campaigns(miner.twitch)
    del campaigns[1].link_url  # this campaign can no longer be serialized
    with pytest.raises(AttributeError):
        await publish(miner, campaigns)
    return [campaign_id for campaign_id in SHOWN if campaign_id != "later"]


async def cancel_publish(miner):
    holding = miner.socket.holding = asyncio.Event()
    task = asyncio.create_task(publish(miner, sample_campaigns(miner.twitch)))
    await asyncio.wait_for(holding.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return SHOWN


async def cancel_while_adding(miner, *, done):
    status = miner.twitch.gui.status
    update = status.update

    def cancel(text):
        update(text)
        if f"({done}/6)" in text:
            asyncio.current_task().cancel()

    status.update = cancel
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(
            miner.service._publish_inventory(sample_campaigns(miner.twitch), time.monotonic()))
    status.update = update
    return SHOWN


async def exit_publish(miner):
    miner.twitch._state = State.EXIT
    with pytest.raises(ExitRequest):
        await publish(miner, sample_campaigns(miner.twitch))
    miner.twitch._state = State.INVENTORY_FETCH
    return SHOWN


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", [
    fail_publish, cancel_publish, exit_publish,
    *(pytest.param(partial(cancel_while_adding, done=i), id=f"cancel-at-{i}") for i in range(7)),
])
async def test_interrupted_publish_leaves_later_updates_working(interrupt):
    miner = make_miner()
    shown = await interrupt(miner)
    await drain()

    # The dashboard keeps every campaign the interrupted publish could still serialize.
    assert miner.socket.inventory_events() == ["inventory_clear", "inventory_batch_update"]
    assert [campaign["id"] for campaign in miner.socket.client_view()] == shown
    await add_one(miner, "single-right-after")
    miner.socket.events.clear()
    await publish(miner, sample_campaigns(miner.twitch))

    assert miner.socket.client_view() == await as_added_one_by_one(miner.twitch.inventory)
    assert [campaign["id"] for campaign in miner.socket.client_view()] == SHOWN
    await add_one(miner, "single-after-reload")


@pytest.mark.asyncio
async def test_publish_sends_one_clear_then_one_batch():
    miner = make_miner()

    for _ in range(2):  # the first load and a reload
        miner.socket.events.clear()
        await publish(miner, sample_campaigns(miner.twitch))
        assert miner.socket.inventory_events() == ["inventory_clear", "inventory_batch_update"]


@pytest.mark.asyncio
async def test_batch_carries_every_visible_campaign_as_add_campaign_serializes_it():
    miner = make_miner()

    await publish(miner, sample_campaigns(miner.twitch))

    batches = [data for event, data in miner.socket.events if event == "inventory_batch_update"]
    expected = await as_added_one_by_one(miner.twitch.inventory)
    assert batches == [{"campaigns": expected}]


@pytest.mark.asyncio
async def test_reload_with_no_campaigns_left_empties_the_dashboard():
    miner = make_miner()
    await publish(miner, sample_campaigns(miner.twitch))
    miner.socket.events.clear()

    await publish(miner, [])

    assert miner.socket.inventory_events() == ["inventory_clear", "inventory_batch_update"]
    assert ("inventory_batch_update", {"campaigns": []}) in miner.socket.events
    assert miner.socket.client_view() == []
