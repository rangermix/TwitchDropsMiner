"""CurrentDrop responses must not overwrite observations received while polling."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.config.constants import MAX_EXTRA_MINUTES, UNCREDITED_RETRY
from src.exceptions import GQLException
from src.models.campaign import DropsCampaign
from src.models.drop import DropClaimLedger
from src.services.watch_service import WatchService
from src.utils.async_helpers import AwaitableValue


def make_campaign(twitch, campaign_id="campaign", minutes=10):
    return DropsCampaign(twitch, {
        "id": campaign_id,
        "name": "Campaign",
        "game": {"id": "1", "name": "Game"},
        "self": {"isAccountConnected": True},
        "accountLinkURL": "https://example.test/link",
        "startAt": "2000-01-01T00:00:00Z",
        "endAt": "2099-01-01T00:00:00Z",
        "status": "ACTIVE",
        "allow": {"channels": [], "isEnabled": True},
        "timeBasedDrops": [{
            "id": drop_id,
            "name": drop_id,
            "benefitEdges": [{"benefit": {
                "id": drop_id + "-benefit", "name": "Benefit",
                "distributionType": "DIRECT_ENTITLEMENT",
                "imageAssetURL": "https://example.test/reward.png",
            }}],
            "startAt": "2000-01-01T00:00:00Z",
            "endAt": "2099-01-01T00:00:00Z",
            "preconditionDrops": [],
            "requiredMinutesWatched": 60,
            "self": {
                "dropInstanceID": "claim-" + drop_id,
                "isClaimed": False, "currentMinutesWatched": minutes,
            },
        } for drop_id in ("drop", "sibling")],
    }, {})


@pytest.fixture
def mining_state():
    channel = MagicMock()
    channel.id = 123
    channel.online = True
    channel.banned = False
    channel.drops_enabled = True
    channel.send_watch = AsyncMock(return_value=True)
    selected = AwaitableValue()
    selected.set(channel)
    twitch = SimpleNamespace(
        settings=SimpleNamespace(
            drop_name_blacklist=[], telegram_bot_token="", telegram_chat_id="",
            discord_webhook_url="",
        ),
        gui=MagicMock(),
        is_mining_time=lambda: True,
        watching_channel=selected,
        request_games_update=MagicMock(),
        print=MagicMock(), drop_claims=DropClaimLedger(),
        drop_history=MagicMock(), inventory=[], wanted_games=[],
    )
    twitch.gui.broadcast_wanted_items_now = AsyncMock()
    campaign = make_campaign(twitch)
    channel.game = campaign.game
    twitch._drops = dict(campaign.timed_drops)
    twitch._inventory_service = SimpleNamespace(get_active_campaign=lambda watched, **kw: campaign)
    return twitch, channel, campaign


async def poll(twitch, on_request, *, until=30, returned_minutes=10, response="session"):
    clock = [0.0]
    requests = []

    async def gql_request(operation):
        requests.append(clock[0])
        await on_request(len(requests))
        if response == "error":
            raise GQLException("Test query failure")
        if response == "timeout":
            raise TimeoutError
        if response == "no_user":
            # A "server error" nulls the whole currentUser field.
            return {"data": {"currentUser": None}}
        return {"data": {"currentUser": {"dropCurrentSession": {
            "dropID": "drop", "currentMinutesWatched": returned_minutes,
        } if response == "session" else None}}}

    async def advance(delay):
        clock[0] += delay
        if clock[0] >= until:
            raise asyncio.CancelledError

    twitch.gql_request = gql_request
    service = WatchService(twitch)
    with (
        patch("src.services.watch_service.monotonic", side_effect=lambda: clock[0]),
        patch.object(service, "watch_sleep", side_effect=advance),
        pytest.raises(asyncio.CancelledError),
    ):
        await service.watch_loop()
    return requests


@pytest.mark.asyncio
async def test_current_drop_completion_and_lower_correction_do_not_promote_siblings(mining_state):
    twitch, _, campaign = mining_state
    drop, sibling = campaign.timed_drops.values()
    drop.claim_id = sibling.claim_id = None
    await poll(twitch, AsyncMock(), returned_minutes=60)
    assert drop.completion_reported and not drop.can_earn()
    assert not sibling.completion_reported and sibling.can_earn()
    await poll(twitch, AsyncMock(), returned_minutes=58)
    assert not drop.completion_reported and drop.can_earn()
    assert drop.real_current_minutes == 58 and not twitch.drop_claims.waiting


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["drop", "sibling"])
@pytest.mark.parametrize("minutes", [9, 10, 11])
async def test_newer_observation_wins_even_without_a_value_change(mining_state, source, minutes):
    twitch, channel, campaign = mining_state

    async def observe(request):
        campaign.timed_drops[source].update_minutes(minutes)
        await asyncio.sleep(0)

    assert await poll(twitch, observe, returned_minutes=9 if minutes == 10 else 10) == [20]
    assert [drop.real_current_minutes for drop in campaign.drops] == [minutes, minutes]
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)


@pytest.mark.asyncio
async def test_fresh_poll_can_still_correct_progress_downward(mining_state):
    twitch, channel, campaign = mining_state
    campaign.timed_drops["drop"].update_minutes(11)

    async def observe(request):
        await asyncio.sleep(0)

    assert await poll(twitch, observe) == [20]
    assert [drop.real_current_minutes for drop in campaign.drops] == [10, 10]
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)


@pytest.mark.asyncio
async def test_discarding_stale_poll_does_not_disable_the_next_poll(mining_state):
    twitch, channel, campaign = mining_state

    async def observe(request):
        if request == 1:
            campaign.timed_drops["drop"].update_minutes(11)
        await asyncio.sleep(0)

    assert await poll(twitch, observe, until=90) == [20, 80]
    assert [drop.real_current_minutes for drop in campaign.drops] == [10, 10]
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)


@pytest.mark.asyncio
async def test_inventory_replacement_rejects_old_poll_without_estimating(mining_state):
    twitch, channel, campaign = mining_state
    replacement = make_campaign(twitch, minutes=12)

    async def observe(request):
        twitch._drops = dict(replacement.timed_drops)
        await asyncio.sleep(0)

    assert await poll(twitch, observe) == [20]
    assert [drop.real_current_minutes for drop in replacement.drops] == [12, 12]
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)
    assert all(drop.extra_current_minutes == 0 for drop in replacement.drops)


@pytest.mark.asyncio
async def test_removed_drop_rejects_old_poll_without_estimating(mining_state):
    twitch, channel, campaign = mining_state

    async def observe(request):
        del twitch._drops["drop"]
        await asyncio.sleep(0)

    assert await poll(twitch, observe) == [20]
    assert all(drop.real_current_minutes == 10 for drop in campaign.drops)
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)


@pytest.mark.asyncio
async def test_other_campaign_observation_does_not_suppress_fresh_poll(mining_state):
    twitch, channel, campaign = mining_state
    other = make_campaign(twitch, campaign_id="other")
    campaign.timed_drops["drop"].update_minutes(11)

    async def observe(request):
        other.timed_drops["drop"].update_minutes(12)
        await asyncio.sleep(0)

    assert await poll(twitch, observe) == [20]
    assert [drop.real_current_minutes for drop in campaign.drops] == [10, 10]
    assert [drop.real_current_minutes for drop in other.drops] == [12, 12]


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_succeeds", [True, False])
async def test_sibling_claim_during_poll(mining_state, claim_succeeds):
    twitch, channel, campaign = mining_state
    target = campaign.timed_drops["drop"]
    sibling = campaign.timed_drops["sibling"]
    target.update_minutes(11)
    sibling._claim = AsyncMock(return_value=claim_succeeds)

    async def observe(request):
        await sibling.claim()

    assert await poll(twitch, observe) == [20]
    assert target.real_current_minutes == (11 if claim_succeeds else 10)
    assert sibling.real_current_minutes == (60 if claim_succeeds else 10)
    assert sibling.is_claimed is claim_succeeds
    assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)


@pytest.mark.asyncio
async def test_claim_supersedes_poll_before_notifications_finish(mining_state):
    twitch, channel, campaign = mining_state
    target = campaign.timed_drops["drop"]
    sibling = campaign.timed_drops["sibling"]
    target.update_minutes(11)
    sibling._claim = AsyncMock(return_value=True)
    entered, release = asyncio.Event(), asyncio.Event()
    tasks = []

    async def broadcast():
        entered.set()
        await release.wait()

    twitch.gui.broadcast_wanted_items_now = broadcast

    async def observe(request):
        tasks.append(asyncio.create_task(sibling.claim()))
        await entered.wait()
        assert sibling.is_claimed
        assert not tasks[0].done()

    try:
        assert await poll(twitch, observe) == [20]
        assert target.real_current_minutes == 11
        assert all(drop.extra_current_minutes == 0 for drop in campaign.drops)
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert sibling.real_current_minutes == 60


@pytest.mark.asyncio
async def test_repeated_claim_does_not_suppress_fresh_poll(mining_state):
    twitch, channel, campaign = mining_state
    target = campaign.timed_drops["drop"]
    sibling = campaign.timed_drops["sibling"]
    target.update_minutes(11)
    sibling._claim = AsyncMock(return_value=True)
    assert await sibling.claim()
    revision = campaign.progress_revision

    async def observe(request):
        assert await sibling.claim()
        assert campaign.progress_revision == revision

    assert await poll(twitch, observe) == [20]
    assert target.real_current_minutes == 10
    assert sibling.real_current_minutes == 60


@pytest.mark.asyncio
@pytest.mark.parametrize("response", ["null", "no_user", "error", "timeout"])
@pytest.mark.parametrize("change", ["none", "observation", "unchanged", "replacement", "claim"])
async def test_fallback_uses_only_unchanged_campaign_state(mining_state, response, change):
    twitch, channel, campaign = mining_state
    current = [campaign]
    twitch._inventory_service.get_active_campaign = lambda watched, **kw: current[0]

    async def observe(request):
        if change == "observation":
            campaign.timed_drops["drop"].update_minutes(11)
        elif change == "unchanged":
            campaign.timed_drops["sibling"].update_minutes(10)
        elif change == "replacement":
            current[0] = make_campaign(twitch, minutes=12)
            twitch._drops = dict(current[0].timed_drops)
        elif change == "claim":
            sibling = campaign.timed_drops["sibling"]
            sibling._claim = AsyncMock(return_value=True)
            assert await sibling.claim()
        await asyncio.sleep(0)

    assert await poll(twitch, observe, response=response) == [20]
    expected = 11 if change == "observation" else 12 if change == "replacement" else 10
    assert current[0].timed_drops["drop"].real_current_minutes == expected
    assert all(drop.extra_current_minutes == (1 if change == "none" else 0)
               for drop in current[0].drops)


def _reach_cutoff(drop):
    drop.extra_current_minutes = MAX_EXTRA_MINUTES - 1
    assert drop._bump_minutes(None)


def _reload(twitch, previous, minutes=10, *, capped=True):
    """Rebuild like an inventory reload after the previous drop ran to the cutoff."""
    if capped:
        _reach_cutoff(previous)
    drop = make_campaign(twitch, minutes=minutes).timed_drops["drop"]
    drop.retain_uncredited_hold(previous)
    return drop


def test_second_uncredited_cutoff_holds_the_drop_for_the_retry_period(mining_state, caplog):
    twitch, _, campaign = mining_state
    with caplog.at_level(logging.INFO, logger="TwitchDrops"):
        first = _reload(twitch, campaign.timed_drops["drop"])
        assert first.can_earn() and first._uncredited_until is None  # one cutoff: try again
        held = _reload(twitch, first)
        still = _reload(twitch, held, capped=False)
    assert not held.can_earn() and not still.can_earn()
    assert held.extra_current_minutes == 0 and held.current_minutes == 10
    assert still._uncredited_until == held._uncredited_until
    left = held._uncredited_until - datetime.now(UTC)
    assert timedelta(hours=5, minutes=59) < left <= timedelta(hours=6)
    assert sum("did not credit" in r.getMessage() for r in caplog.records) == 1
    held._uncredited_until = datetime.now(UTC) - timedelta(seconds=1)
    assert held.can_earn()  # the hold ends without waiting for a reload


@pytest.mark.parametrize("case", [
    "progress", "reset", "claimed", "other_campaign", "below_cap", "expired", "ends_soon",
    "campaign_ends_soon",
])
def test_uncredited_hold_is_not_set_or_kept(mining_state, case):
    twitch, _, campaign = mining_state
    first = _reload(twitch, campaign.timed_drops["drop"])
    if case == "expired":
        first = _reload(twitch, first)
        first._uncredited_until = datetime.now(UTC) - timedelta(seconds=1)
        first.extra_current_minutes = 0
    if case == "below_cap":
        first.extra_current_minutes = MAX_EXTRA_MINUTES - 1
    drop = make_campaign(twitch, minutes={"progress": 11, "reset": 0}.get(case, 10))
    reloaded = drop.timed_drops["drop"]
    if case == "claimed":
        reloaded.is_claimed = True
    elif case == "other_campaign":
        reloaded.campaign.id = "other"
    elif case == "ends_soon":
        # 50 minutes left plus one cutoff of slack no longer fit before the end
        reloaded.ends_at = datetime.now(UTC) + timedelta(minutes=60)
    elif case == "campaign_ends_soon":
        reloaded.campaign.ends_at = datetime.now(UTC) + timedelta(minutes=60)
    if case not in ("below_cap", "expired"):
        _reach_cutoff(first)
    reloaded.retain_uncredited_hold(first)
    assert reloaded._uncredited_until is None
    assert reloaded.can_earn() is (case != "claimed")


def test_a_first_cutoff_older_than_the_retry_period_does_not_count(mining_state):
    twitch, _, campaign = mining_state
    first = _reload(twitch, campaign.timed_drops["drop"])
    first._uncredited_since -= UNCREDITED_RETRY
    idle = _reload(twitch, first, capped=False)  # not mined meanwhile: the old cutoff expires
    assert idle._uncredited_since is None
    second = _reload(twitch, idle)
    assert second.can_earn() and second._uncredited_since is not None
    assert not _reload(twitch, second).can_earn()


@pytest.mark.parametrize(("second", "held"), [(350, True), (375, False), (415, False)])
def test_cutoff_spacing_uses_watch_time_not_reload_time(mining_state, monkeypatch, second, held):
    twitch, channel, campaign = mining_state
    start = datetime.now(UTC)
    clock = MagicMock()
    monkeypatch.setattr("src.models.drop.datetime", clock)
    previous = campaign.timed_drops["drop"]
    for cutoff, reload_at in ((15, 300), (second, 600)):
        clock.now.return_value = start + timedelta(minutes=cutoff)
        previous.extra_current_minutes = MAX_EXTRA_MINUTES - 1
        assert previous._bump_minutes(channel)
        clock.now.return_value = start + timedelta(minutes=reload_at)
        previous = _reload(twitch, previous, capped=False)
    assert (previous._uncredited_until is not None) is held


def test_stale_inventory_cannot_inherit_a_confirmed_claims_hold(mining_state):
    twitch, _, campaign = mining_state
    held = _reload(twitch, _reload(twitch, campaign.timed_drops["drop"]))
    assert held._uncredited_until is not None
    # A cancelled announcement can leave partial minutes on the confirmed object.
    held.is_claimed = True
    assert _reload(twitch, held, capped=False)._uncredited_until is None


@pytest.mark.parametrize(("left", "wanted"), [(timedelta(minutes=30), True), (timedelta(hours=2), False)])
def test_a_hold_ends_like_a_later_start(mining_state, left, wanted):
    twitch, _, campaign = mining_state
    held = _reload(twitch, _reload(twitch, campaign.timed_drops["drop"]))
    for drop in held.campaign.drops:  # drops of one campaign reach the cutoff together
        drop._uncredited_until = datetime.now(UTC) + left
    next_hour = datetime.now(UTC) + timedelta(hours=1)
    assert not held.can_earn() and not held.campaign.can_earn()
    assert held.campaign.can_earn_within(next_hour) is wanted
    assert held._uncredited_until in held.campaign.time_triggers


def test_a_first_cutoff_survives_a_reload_without_mining(mining_state):
    twitch, _, campaign = mining_state
    first = _reload(twitch, campaign.timed_drops["drop"])
    idle = _reload(twitch, first, capped=False)  # another game was mined meanwhile
    assert idle._uncredited_since == first._uncredited_since
    assert not _reload(twitch, idle).can_earn()


@pytest.mark.parametrize("end", ["drop", "campaign"])
@pytest.mark.parametrize(("ends_in", "held_for"), [
    (timedelta(minutes=60), None),  # 50 minutes left plus one cutoff no longer fit
    (timedelta(minutes=64), None),
    (timedelta(minutes=66), timedelta(minutes=1)),
    (timedelta(minutes=90), timedelta(minutes=25)),
    (timedelta(days=1), UNCREDITED_RETRY),
])
def test_a_kept_hold_never_covers_the_last_attempt(mining_state, end, ends_in, held_for):
    twitch, _, campaign = mining_state
    held = _reload(twitch, _reload(twitch, campaign.timed_drops["drop"]))
    drop = make_campaign(twitch).timed_drops["drop"]
    (drop if end == "drop" else drop.campaign).ends_at = datetime.now(UTC) + ends_in
    drop.retain_uncredited_hold(held)
    if held_for is None:
        assert drop._uncredited_until is None and drop.can_earn()
        return
    left = drop._uncredited_until - datetime.now(UTC)
    assert held_for - timedelta(minutes=1) < left <= held_for and not drop.can_earn()
    later = make_campaign(twitch).timed_drops["drop"]  # the deadline moves back out
    later.retain_uncredited_hold(drop)
    assert later._uncredited_until == drop._uncredited_until


@pytest.mark.parametrize("end", ["drop", "campaign"])
def test_a_new_hold_never_covers_the_last_attempt(mining_state, end):
    twitch, _, campaign = mining_state
    first = _reload(twitch, campaign.timed_drops["drop"])
    _reach_cutoff(first)
    drop = make_campaign(twitch).timed_drops["drop"]
    (drop if end == "drop" else drop.campaign).ends_at = datetime.now(UTC) + timedelta(minutes=90)
    drop.retain_uncredited_hold(first)
    left = drop._uncredited_until - datetime.now(UTC)
    assert timedelta(minutes=24) < left <= timedelta(minutes=25)
    assert drop._uncredited_until in drop.campaign.time_triggers


def test_a_kept_hold_is_never_extended(mining_state):
    twitch, _, campaign = mining_state
    held = _reload(twitch, _reload(twitch, campaign.timed_drops["drop"]))
    held._uncredited_until = until = datetime.now(UTC) + timedelta(hours=2)
    held.extra_current_minutes = MAX_EXTRA_MINUTES  # even with a stale estimate
    assert _reload(twitch, held, capped=False)._uncredited_until == until


def test_a_released_hold_counts_cutoffs_again(mining_state):
    twitch, _, campaign = mining_state
    held = _reload(twitch, _reload(twitch, campaign.timed_drops["drop"]))
    ends_at = datetime.now(UTC) + timedelta(minutes=60)

    def reload(previous):
        drop = make_campaign(twitch).timed_drops["drop"]
        drop.ends_at = ends_at
        if previous.can_earn():
            _reach_cutoff(previous)
        drop.retain_uncredited_hold(previous)
        return drop

    released = reload(held)
    assert released._uncredited_until is None and released._uncredited_since is None
    first = reload(released)
    assert first._uncredited_since is not None and first.can_earn()
    assert reload(first).can_earn()  # the last attempt leaves no room for a hold


def test_new_minutes_forget_a_first_cutoff(mining_state):
    twitch, _, campaign = mining_state
    first = _reload(twitch, campaign.timed_drops["drop"])
    first._update_real_minutes(1)
    assert first._uncredited_since is None
    once = _reload(twitch, first, minutes=11)  # one cutoff at the new minutes
    assert once.can_earn() and once._uncredited_since is not None
