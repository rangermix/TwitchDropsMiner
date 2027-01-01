"""Recover missed claim events without replaying a confirmed claim after a reload."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.auth.session_bundle import SessionError
from src.config.reward_priority import RewardPriority
from src.config.settings import AutoClaimPolicy
from src.drop_history import DropHistory
from src.exceptions import GQLException, RequestException, RequestInvalid
from src.models.campaign import DropsCampaign
from src.models.drop import CLAIM_EVENT_GRACE, DropClaimLedger
from src.services.message_handlers import MessageHandlerService
from src.utils.async_helpers import AwaitableValue


CLAIMED = {"data": {"claimDropRewards": {"status": "ELIGIBLE_FOR_ALL"}}}


def _twitch():
    twitch = SimpleNamespace(
        settings=SimpleNamespace(
            allow_unlinked_campaigns=False, drop_name_blacklist=[], telegram_bot_token="",
            telegram_chat_id="", discord_webhook_url="",
        ),
        gui=MagicMock(), print=MagicMock(), drop_history=MagicMock(),
        request_games_update=MagicMock(), request_inventory_refresh=MagicMock(),
        drop_claims=DropClaimLedger(), _drops={},
        get_auth=AsyncMock(return_value=SimpleNamespace(user_id="42")),
        gql_request=AsyncMock(return_value=CLAIMED),
    )
    twitch.gui.broadcast_wanted_items_now = AsyncMock()
    return twitch


def _drop(drop_id, *, minutes=0, subs=None, instance=None):
    data = {
        "id": drop_id, "name": drop_id,
        "benefitEdges": [{"benefit": {
            "id": f"{drop_id}-b", "name": f"Reward {drop_id}",
            "distributionType": "DIRECT_ENTITLEMENT", "imageAssetURL": "https://example.test/r.png",
        }}],
        "startAt": "2000-01-01T00:00:00Z", "endAt": "2099-01-01T00:00:00Z",
        "preconditionDrops": [], "requiredMinutesWatched": 60,
        "self": {"dropInstanceID": instance, "isClaimed": False, "currentMinutesWatched": minutes},
    }
    if subs is not None:
        data["requiredSubs"] = subs
    return data


def _campaign(twitch, *drops, linked=True):
    return DropsCampaign(twitch, {
        "id": "camp", "name": "Campaign", "game": {"id": "1", "name": "Game"},
        "self": {"isAccountConnected": linked}, "accountLinkURL": "https://example.test/link",
        "startAt": "2000-01-01T00:00:00Z", "endAt": "2099-01-01T00:00:00Z", "status": "ACTIVE",
        "allow": {"channels": [], "isEnabled": True}, "timeBasedDrops": list(drops),
    }, {})


@pytest.mark.parametrize("value", [0, 1, None, "1", True])
def test_watch_time_alone_does_not_disprove_subscription_eligibility(value):
    campaign = _campaign(_twitch(), _drop("watch", subs=value))
    assert campaign.timed_drops["watch"].is_watch_drop


@pytest.mark.asyncio
async def test_missing_event_refreshes_inventory_once_without_inventing_a_claim():
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=59)).timed_drops["drop"]
    twitch._drops = {"drop": drop}
    with patch("src.models.drop.asyncio.get_running_loop") as loop:
        drop.report_twitch_minutes(60)
        drop.report_twitch_minutes(60)
    assert drop.completion_reported and not drop.can_earn()
    loop.return_value.call_later.assert_called_once()
    delay, refresh = loop.return_value.call_later.call_args.args
    assert delay == CLAIM_EVENT_GRACE
    twitch.request_inventory_refresh.assert_not_called()
    # Replacement during the grace period must not lose the pending refresh.
    replacement = _campaign(twitch, _drop("drop", minutes=59)).timed_drops["drop"]
    twitch._drops["drop"] = replacement
    replacement.reconcile_claim()
    assert replacement.completion_reported and not replacement.can_earn()
    assert replacement.current_minutes == 60
    refresh()
    twitch.request_inventory_refresh.assert_called_once()
    assert not replacement.can_claim and replacement.claim_id is None
    twitch.gql_request.assert_not_awaited()
    current = _campaign(twitch, _drop("drop", minutes=60, instance="from-twitch")).timed_drops["drop"]
    twitch._drops["drop"] = current
    assert current.can_auto_claim and await current.claim()
    twitch.gql_request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("case, replans", [
    ("chained", False), ("last", True), ("auto claim off", True), ("not linked", True),
    ("claim known", True),
])
async def test_completion_replans_only_when_no_automatic_claim_unlocks_a_next_drop(case, replans):
    # A re-plan between completion and claim sees no earnable drop: it ends Manual Mode and switches game.
    twitch = _twitch()
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": case != "auto claim off"})
    twitch.settings.allow_unlinked_campaigns = True
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    following["self"]["isClaimed"] = case == "last"
    first = _campaign(
        twitch, _drop("a", minutes=59, instance="known" if case == "claim known" else None),
        following, linked=case != "not linked",
    ).timed_drops["a"]
    twitch._drops = {"a": first}
    first.report_twitch_minutes(60)
    assert first._claim_completion_observed
    assert twitch.request_games_update.called is replans
    # Any other re-plan or channel update in the gap keeps the campaign too.
    in_an_hour = datetime.now(UTC) + timedelta(hours=1)
    earnable = case in ("chained", "claim known")
    assert first.campaign.can_earn() is earnable
    assert first.campaign.can_earn_within(in_an_hour) is earnable
    twitch.drop_claims.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("change, waits", [
    ({}, True),
    ({"startAt": "2098-01-01T00:00:00Z"}, False),
    ({"endAt": "2001-01-01T00:00:00Z"}, False),
    ({"requiredMinutesWatched": 0, "requiredSubs": 1}, False),
])
async def test_only_a_next_watch_drop_that_is_open_now_is_worth_waiting_for(change, waits):
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]} | change
    first = _campaign(twitch, _drop("a", minutes=59), following).timed_drops["a"]
    first.report_twitch_minutes(60)
    assert first.campaign.can_earn() is waits
    assert twitch.request_games_update.called is not waits
    twitch.drop_claims.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_type", ["BADGE", "DIRECT_ENTITLEMENT"])
async def test_pending_claim_uses_the_next_drops_reward_type_and_deadline(first_type):
    twitch = _twitch()
    twitch.settings.reward_priority = list(RewardPriority.TYPES)
    twitch.settings.mining_benefits = dict.fromkeys(RewardPriority.TYPES, True)
    policy = RewardPriority(twitch.settings)
    # The prerequisite would win on type or, for matching types, its earlier deadline.
    prerequisite = _drop("a", minutes=59) | {"endAt": "2098-01-01T00:00:00Z"}
    prerequisite["benefitEdges"][0]["benefit"]["distributionType"] = first_type
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    campaign = _campaign(twitch, prerequisite, following)
    twitch._drops = dict(campaign.timed_drops)
    first, second = campaign.timed_drops["a"], campaign.timed_drops["b"]
    assert policy.campaign_key(campaign) == policy.drop_key(first)
    first.report_twitch_minutes(60)
    assert policy.campaign_key(campaign) == policy.drop_key(second)
    first.update_claim("from-twitch")

    async def respond(_operation):
        assert first.automatic_claim_expected and second.opens_after_claim
        assert policy.campaign_key(campaign) == policy.drop_key(second)
        return CLAIMED

    twitch.gql_request.side_effect = respond
    assert await first.claim()
    assert policy.campaign_key(campaign) == policy.drop_key(second)


@pytest.mark.asyncio
async def test_next_drop_with_two_prerequisites_waits_until_both_claims_are_on_the_way():
    twitch = _twitch()
    campaign = _campaign(
        twitch, _drop("a", minutes=59), _drop("other", minutes=59),
        _drop("b") | {"preconditionDrops": [{"id": "a"}, {"id": "other"}]},
    )
    first, other = campaign.timed_drops["a"], campaign.timed_drops["other"]
    first.report_twitch_minutes(60)
    assert not first.claim_unlocks_next and campaign.can_earn()
    other.report_twitch_minutes(60)
    assert first.claim_unlocks_next and other.claim_unlocks_next and campaign.can_earn()
    twitch.drop_claims.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("case, waits", [
    ("claimed", True), ("no event in time", False), ("needs account link", False),
])
async def test_other_prerequisite_must_be_claimed_or_still_get_its_claim(case, waits):
    twitch = _twitch()
    first, other = _drop("a", minutes=59), _drop("other", minutes=59)
    first["benefitEdges"][0]["benefit"]["distributionType"] = "BADGE"
    other["self"]["isClaimed"] = case == "claimed"
    campaign = _campaign(
        twitch, first, other, _drop("b") | {"preconditionDrops": [{"id": "a"}, {"id": "other"}]},
        linked=case != "needs account link",
    )
    twitch._drops = dict(campaign.timed_drops)
    with patch("src.models.drop.asyncio.get_running_loop") as loop:
        campaign.timed_drops["other"].report_twitch_minutes(60)
        if case == "no event in time":
            loop.return_value.call_later.call_args.args[1]()
        campaign.timed_drops["a"].report_twitch_minutes(60)
    assert campaign.timed_drops["a"].claim_unlocks_next is waits
    assert campaign.can_earn() is waits


@pytest.mark.asyncio
async def test_unrelated_replan_and_reload_keep_the_campaign_until_the_grace_period_ends():
    twitch = _twitch()

    def load():
        campaign = _campaign(
            twitch, _drop("a", minutes=59), _drop("other", minutes=59),
            _drop("b") | {"preconditionDrops": [{"id": "a"}]},
        )
        twitch._drops = dict(campaign.timed_drops)
        for drop in campaign.drops:
            drop.reconcile_claim()
        return campaign

    campaign = load()
    with patch("src.models.drop.asyncio.get_running_loop") as loop:
        campaign.timed_drops["a"].report_twitch_minutes(60)
        twitch.request_games_update.assert_not_called()
        # A drop outside the chain finishes in the same minute and does re-plan.
        campaign.timed_drops["other"].report_twitch_minutes(60)
    twitch.request_games_update.assert_called_once()
    assert campaign.can_earn()
    campaign = load()
    assert campaign.can_earn() and campaign.first_drop is None
    # Without a claim event the campaign must not stay earnable forever.
    loop.return_value.call_later.call_args_list[0].args[1]()
    twitch.request_inventory_refresh.assert_called_once()
    assert not campaign.can_earn()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_chain_survives_prerequisite_deadline_during_claim_only_while_pending(success):
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    campaign = _campaign(twitch, _drop("a", minutes=59), following)
    first = campaign.timed_drops["a"]
    twitch._drops = dict(campaign.timed_drops)
    first.report_twitch_minutes(60)
    first.update_claim("from-twitch")
    later = datetime.now(UTC) + timedelta(hours=1)

    async def respond(_operation):
        # A re-plan can land after the prerequisite closes but before Twitch replies.
        first.ends_at = datetime.now(UTC) - timedelta(seconds=1)
        assert not first.can_earn()
        assert campaign.can_earn() and campaign.can_earn_within(later)
        return CLAIMED if success else {"data": {"claimDropRewards": {"status": "NOPE"}}}

    twitch.gql_request.side_effect = respond
    assert await first.claim() is success
    assert campaign.can_earn() is success
    assert campaign.can_earn_within(later) is success
    assert not first.automatic_claim_expected
    twitch.gql_request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, claimed", [
    (CLAIMED, True),
    ({"data": {"claimDropRewards": {"status": "NOPE"}}}, False),
    (SessionError("REQUEST"), False),
])
async def test_failed_claim_reloads_inventory_instead_of_watching_a_finished_drop(reply, claimed):
    # The claim ID makes the finished drop look earnable again, but watching it earns nothing.
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    first = _campaign(twitch, _drop("a", minutes=59), following).timed_drops["a"]
    twitch._drops, twitch.watching_channel = {"a": first}, AwaitableValue()
    twitch.restart_watching = MagicMock()
    twitch.gql_request.side_effect = [reply]
    first.report_twitch_minutes(60)
    with patch("src.services.message_handlers.asyncio.sleep", AsyncMock()):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "from-twitch"},
        })
    assert first.is_claimed is claimed
    assert twitch.restart_watching.called is claimed
    assert twitch.request_inventory_refresh.called is not claimed


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["in_flight", "lost_before", "lost_now", "reward"])
async def test_retry_without_a_refusal_keeps_the_drop_earnable(case):
    twitch = _twitch()
    if case == "reward":  # Repeatable rewards have no shared claim ledger.
        del twitch.drop_claims
        twitch.gql_request.return_value = {"data": {"claimDropRewards": {"status": "NOPE"}}}
    first = _campaign(twitch, _drop("a", minutes=60, instance="from-twitch")).timed_drops["a"]
    if case == "in_flight":
        twitch.drop_claims.in_flight.add(first._claim_key)
    elif case == "lost_before":
        twitch.drop_claims.uncertain_at[first._claim_key] = 1.0
    elif case == "lost_now":
        twitch.gql_request.side_effect = SessionError("REQUEST")
    await first.retry_claim()
    assert twitch.gql_request.await_count == (case in ("lost_now", "reward"))
    assert not first.claim_refused and first.can_earn()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    GQLException("service error"), {}, {"data": None}, {"data": {"claimDropRewards": None}},
    {"data": {"claimDropRewards": {}}}, {"data": {"claimDropRewards": {"status": " "}}},
    {"data": {"claimDropRewards": {"status": 1}}},
    {"data": {"claimDropRewards": {"status": "bad status"}}},
    {"data": {"claimDropRewards": {"status": "PENDING"}}},
    {"data": {"claimDropRewards": {"status": "UNKNOWN"}}},
    {"errors": [{}], "data": {"claimDropRewards": {"status": "NOPE"}}},
])
async def test_unclear_claim_reply_waits_for_a_new_inventory_before_retry(reply):
    twitch = _twitch()
    twitch.gql_request.side_effect = [reply, CLAIMED]
    payload = _drop("a", minutes=60, instance="from-twitch")
    first = _campaign(twitch, payload).timed_drops["a"]
    with patch("src.models.drop.monotonic", return_value=10.0):
        await first.retry_claim()
    assert not first.claim_refused and first.can_earn()
    stale = _campaign(twitch, payload).timed_drops["a"]
    stale.reconcile_claim(10.0)
    await stale.retry_claim()
    twitch.gql_request.assert_awaited_once()
    fresh = _campaign(twitch, payload).timed_drops["a"]
    fresh.reconcile_claim(11.0)
    await fresh.retry_claim()
    assert fresh.is_claimed and twitch.gql_request.await_count == 2


@pytest.mark.asyncio
async def test_cancelled_dispatch_is_neither_a_refusal_nor_an_ambiguous_write():
    twitch = _twitch()
    twitch.gql_request.side_effect = [RequestInvalid(), CLAIMED]
    drop = _campaign(twitch, _drop("a", minutes=60, instance="from-twitch")).timed_drops["a"]
    await drop.retry_claim()
    assert not drop.claim_refused and drop.can_earn()
    await drop.retry_claim()
    assert drop.is_claimed


@pytest.mark.asyncio
async def test_event_refusal_waits_for_a_new_fetch_even_if_the_drop_was_replaced():
    twitch = _twitch()
    payload = _drop("a", minutes=60, instance="from-twitch")
    first = _campaign(twitch, payload).timed_drops["a"]
    stale = _campaign(twitch, payload).timed_drops["a"]
    twitch._drops, twitch.watching_channel = {"a": first}, AwaitableValue()
    refusal = {"data": {"claimDropRewards": {"status": "NOPE"}}}

    async def replace_while_pending(_operation):
        twitch._drops["a"] = stale
        return refusal

    twitch.gql_request.side_effect = replace_while_pending
    with (
        patch("src.services.message_handlers.asyncio.sleep", AsyncMock()),
        patch("src.models.drop.monotonic", return_value=10.0),
    ):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "from-twitch"},
        })
    twitch.gql_request.side_effect = [refusal, refusal]
    stale.reconcile_claim(9.0)
    await stale.retry_claim()
    assert not stale.claim_refused
    fresh = _campaign(twitch, payload).timed_drops["a"]
    fresh.reconcile_claim(11.0)
    await fresh.retry_claim()
    assert fresh.claim_refused


@pytest.mark.asyncio
async def test_later_successful_retry_clears_the_refusal():
    twitch = _twitch()
    twitch.gql_request.side_effect = [{"data": {"claimDropRewards": {"status": "NOPE"}}}, CLAIMED]
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    campaign = _campaign(twitch, _drop("a", minutes=60, instance="from-twitch"), following)
    first, second = campaign.timed_drops.values()
    assert first.can_earn()
    await first.retry_claim()
    assert first.claim_refused and not first.can_earn()
    twitch.drop_claims.in_flight.add(first._claim_key)
    await first.retry_claim()
    assert first.claim_refused and not second.opens_after_claim and second.waiting_for_claim
    twitch.drop_claims.in_flight.clear()
    await first.retry_claim()
    assert first.is_claimed and not first.claim_refused
    assert second.can_earn() and not second.waiting_for_claim


@pytest.mark.asyncio
async def test_error_while_looking_for_the_next_drop_still_reloads_inventory():
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    first = _campaign(twitch, _drop("a", minutes=59), following).timed_drops["a"]
    twitch._drops, twitch.watching_channel = {"a": first}, AwaitableValue()
    twitch.watching_channel.set(SimpleNamespace(id=1))
    twitch._watch_service = MagicMock()
    twitch.gql_request.side_effect = [
        {"data": {"claimDropRewards": {"status": "NOPE"}}}, RuntimeError("progress check"),
    ]
    first.report_twitch_minutes(60)
    with (
        patch("src.services.message_handlers.asyncio.sleep", AsyncMock()),
        pytest.raises(RuntimeError),
    ):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "from-twitch"},
        })
    twitch.request_inventory_refresh.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    SessionError("LOGIN_MISSING"), RequestException("claim"), TimeoutError(),
])
async def test_error_during_a_claim_still_reloads_inventory(error):
    # Completion skipped its re-plan for this claim, so nothing else would leave the finished drop.
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    first = _campaign(twitch, _drop("a", minutes=59), following).timed_drops["a"]
    twitch._drops, twitch.watching_channel = {"a": first}, AwaitableValue()
    twitch.gql_request.side_effect = error
    first.report_twitch_minutes(60)
    twitch.request_games_update.assert_not_called()
    with pytest.raises(type(error)):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "from-twitch"},
        })
    twitch.request_inventory_refresh.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_claim_ends_in_sleep", [1, 2])
async def test_duplicate_claim_event_does_not_reload_inventory_after_the_first_claim_succeeds(
    first_claim_ends_in_sleep,
):
    twitch = _twitch()
    following = _drop("b") | {"preconditionDrops": [{"id": "a"}]}
    first = _campaign(
        twitch, _drop("a", minutes=60, instance="from-twitch"), following,
    ).timed_drops["a"]
    twitch._drops, twitch.watching_channel = {"a": first}, AwaitableValue()
    twitch.watching_channel.set(SimpleNamespace(id=1, game=first.campaign.game))
    twitch._watch_service, twitch.restart_watching = MagicMock(), MagicMock()
    entered, resume = asyncio.Event(), asyncio.Event()

    async def respond(_operation):
        if entered.is_set():
            return {"data": {"currentUser": {"dropCurrentSession": {
                "dropID": "b" if first.is_claimed else "a",
            }}}}
        entered.set()
        await resume.wait()
        return CLAIMED

    twitch.gql_request.side_effect = respond
    pending = asyncio.create_task(first.claim())
    await asyncio.wait_for(entered.wait(), 2)

    sleeps = 0

    async def finish_first_claim(_delay):
        nonlocal sleeps
        sleeps += 1
        if sleeps == first_claim_ends_in_sleep:
            resume.set()
            await pending

    with patch("src.services.message_handlers.asyncio.sleep", finish_first_claim):
        await MessageHandlerService(twitch).process_drops(1, {
            "type": "drop-claim", "data": {"drop_id": "a", "drop_instance_id": "from-twitch"},
        })
    assert first.is_claimed
    twitch.request_inventory_refresh.assert_not_called()
    twitch.restart_watching.assert_called_once()


@pytest.mark.asyncio
async def test_real_event_cancels_refresh_and_respects_disabled_auto_claim():
    twitch = _twitch()
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": False})
    drop = _campaign(twitch, _drop("drop", minutes=59)).timed_drops["drop"]
    twitch._drops, twitch.watching_channel = {"drop": drop}, AwaitableValue()
    drop.report_twitch_minutes(60)
    timer = twitch.drop_claims.waiting[("camp", "drop")]
    await MessageHandlerService(twitch).process_drops(1, {
        "type": "drop-claim", "data": {"drop_id": "drop", "drop_instance_id": "from-twitch"},
    })
    assert timer.cancelled() and not drop.completion_reported
    assert drop.claim_held and not drop.can_earn() and not await drop.claim()
    twitch.gql_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_websocket_progress_reports_completion():
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=50)).timed_drops["drop"]
    watching = AwaitableValue()
    twitch._drops, twitch.watching_channel = {"drop": drop}, watching
    message = {"type": "drop-progress", "data": {
        "drop_id": "drop", "current_progress_min": 60, "required_progress_min": 60,
    }}
    await MessageHandlerService(twitch).process_drops(1, message)
    assert drop.real_current_minutes == 60 and drop.completion_reported


@pytest.mark.asyncio
async def test_lower_direct_reading_cancels_completion_even_when_not_earnable():
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=59)).timed_drops["drop"]
    twitch._drops, twitch.watching_channel = {"drop": drop}, AwaitableValue()
    drop.report_twitch_minutes(60)
    timer = twitch.drop_claims.waiting[("camp", "drop")]
    assert not drop.can_earn()
    await MessageHandlerService(twitch).process_drops(1, {"type": "drop-progress", "data": {
        "drop_id": "drop", "current_progress_min": 58, "required_progress_min": 60,
    }})
    assert timer.cancelled() and drop.can_earn() and drop.current_minutes == 58
    assert not drop.completion_reported and drop.claim_id is None


@pytest.mark.asyncio
async def test_unmet_prerequisite_cannot_start_a_completion():
    twitch = _twitch()
    second = {**_drop("second", minutes=50), "preconditionDrops": [{"id": "first"}]}
    drop = _campaign(twitch, _drop("first"), second).timed_drops["second"]
    drop.report_twitch_minutes(60)
    assert not drop.completion_reported and not drop.can_claim


@pytest.mark.asyncio
async def test_sibling_minutes_and_partial_readings_do_not_report_completion():
    twitch = _twitch()
    campaign = _campaign(twitch, _drop("drop", minutes=50), _drop("sibling", minutes=50))
    drop, sibling = campaign.timed_drops["drop"], campaign.timed_drops["sibling"]
    drop.report_twitch_minutes(59)
    assert not drop.completion_reported
    drop.report_twitch_minutes(60)  # the campaign-wide delta also moves the sibling to 60
    assert sibling.real_current_minutes == 60
    assert not sibling.completion_reported and sibling.can_earn()


@pytest.mark.asyncio
async def test_completion_on_an_unlinked_campaign_still_waits_for_linking():
    twitch = _twitch()
    campaign = _campaign(twitch, _drop("drop", minutes=50), linked=False)
    twitch.settings.allow_unlinked_campaigns = True
    drop = campaign.timed_drops["drop"]
    drop.report_twitch_minutes(60)
    assert drop.awaiting_account_link and not drop.can_claim


def test_inventory_reading_at_full_time_does_not_build_a_claim_id():
    # Twitch's own reading lists no claim ID, so it is not claimable yet (or ever).
    drop = _campaign(_twitch(), _drop("drop", minutes=60)).timed_drops["drop"]
    assert not drop.completion_reported and drop.claim_id is None and drop.can_earn()


@pytest.mark.asyncio
async def test_a_reloaded_claimed_drop_is_not_claimed_or_announced_again():
    twitch = _twitch()
    first = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    assert await first.claim()
    # The reload right after the claim still lists it as unclaimed (here with old minutes).
    reloaded = _campaign(twitch, _drop("drop", minutes=20, instance="claim-1")).timed_drops["drop"]
    assert reloaded.is_claimed and not reloaded.can_earn()
    assert await reloaded.claim()
    assert twitch.gql_request.await_count == 1
    assert twitch.print.call_count == 1
    twitch.drop_history.record.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("unnamed", [None, 42])
async def test_unnamed_benefit_keeps_claim_announcement_and_history(tmp_path, unnamed):
    twitch = _twitch()
    twitch.drop_history = DropHistory(tmp_path)
    data = _drop("earned", minutes=60, instance="claim-1")
    data["benefitEdges"].append(_drop("other")["benefitEdges"][0])
    data["benefitEdges"][0]["benefit"]["name"] = unnamed
    drop = _campaign(twitch, data).timed_drops["earned"]

    assert await drop.claim()
    twitch.gui.broadcast_wanted_items_now.assert_awaited_once()
    assert drop.rewards_text() == "Reward other"
    assert DropHistory(tmp_path).get_entries()[0]["benefits"] == ["Reward other"]


def test_missing_reward_label_retains_eligibility_and_uses_drop_title_for_text():
    data = _drop("earned")
    del data["benefitEdges"][0]["benefit"]["name"]
    drop = _campaign(_twitch(), data).timed_drops["earned"]
    assert drop.has_wanted_unclaimed_benefits({"DIRECT_ENTITLEMENT": True})
    assert not drop.has_wanted_unclaimed_benefits({"BADGE": True})
    assert drop.rewards_text() == "earned"


@pytest.mark.asyncio
async def test_unnamed_drop_keeps_its_rewards_and_claim_id_in_history(tmp_path):
    twitch = _twitch()
    twitch.drop_history = DropHistory(tmp_path)
    data = _drop("earned", minutes=60, instance="claim-1")
    data["name"] = None
    drop = _campaign(twitch, data).timed_drops["earned"]

    assert await drop.claim()
    twitch.gui.broadcast_wanted_items_now.assert_awaited_once()
    [entry] = DropHistory(tmp_path).get_entries()
    assert entry["id"] == "earned"
    assert entry["drop_name"] == ""
    assert entry["benefits"] == ["Reward earned"]


@pytest.mark.asyncio
async def test_a_failed_claim_is_not_remembered():
    twitch = _twitch()
    twitch.gql_request = AsyncMock(return_value={"data": {"claimDropRewards": None}})
    drop = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    assert not await drop.claim()
    assert not twitch.drop_claims.confirmed


@pytest.mark.asyncio
async def test_same_drop_id_in_another_campaign_is_not_suppressed():
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    twitch.drop_claims.confirmed.add(("other-campaign", "drop"))
    assert await drop.claim()
    twitch.gql_request.assert_awaited_once()
    twitch.drop_history.record.assert_called_once()


@pytest.mark.asyncio
async def test_claim_concurrent_with_replacement_dispatches_and_announces_only_once():
    twitch = _twitch()
    first = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    second = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    twitch._drops["drop"] = first
    entered, resume = asyncio.Event(), asyncio.Event()

    async def respond(_operation):
        entered.set()
        await resume.wait()
        return CLAIMED

    twitch.gql_request.side_effect = respond
    pending = asyncio.create_task(first.claim())
    await asyncio.wait_for(entered.wait(), 2)
    try:
        twitch._drops["drop"] = second
        assert not await second.claim()
    finally:
        resume.set()
        assert await pending
    assert first.is_claimed and second.is_claimed
    assert all(call.args[0] is second for call in twitch.gui.inv.update_drop.call_args_list)
    assert await second.claim()
    twitch.gql_request.assert_awaited_once()
    twitch.print.assert_called_once()
    twitch.drop_history.record.assert_called_once()
    assert not twitch.drop_claims.in_flight


@pytest.mark.asyncio
async def test_pending_inventory_reconciles_a_claim_before_publication():
    twitch = _twitch()
    first = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    replacement = _campaign(twitch, _drop("drop", minutes=30)).timed_drops["drop"]
    assert await first.claim()
    replacement.reconcile_claim()
    assert replacement.is_claimed and replacement.current_minutes == 60
    assert not replacement.can_earn()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["REQUEST", "RESPONSE", "LOGIN_MISSING"])
async def test_transport_failure_never_confirms_or_replays_or_masks_login_errors(code):
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    twitch.gql_request.side_effect = SessionError(code)
    if code == "LOGIN_MISSING":
        with pytest.raises(SessionError):
            await drop.claim()
    else:
        assert not await drop.claim()
        assert not await drop.claim()
        stale = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
        stale.reconcile_claim(0.0)
        assert not await stale.claim()
    assert not drop.is_claimed and not twitch.drop_claims.in_flight and not twitch.drop_claims.confirmed
    twitch.gql_request.assert_awaited_once()
    twitch.drop_history.record.assert_not_called()


@pytest.mark.asyncio
async def test_new_authoritative_read_reconciles_an_ambiguous_write():
    twitch = _twitch()
    drop = _campaign(twitch, _drop("drop", minutes=60, instance="claim-1")).timed_drops["drop"]
    twitch.gql_request.side_effect = SessionError("REQUEST")
    with patch("src.models.drop.monotonic", return_value=10.0):
        assert not await drop.claim()
    payload = _drop("drop", minutes=60, instance="claim-1")
    payload["self"]["isClaimed"] = True
    replacement = _campaign(twitch, payload).timed_drops["drop"]
    replacement.reconcile_claim(11.0)
    assert not twitch.drop_claims.uncertain_at
    assert await replacement.claim()
    twitch.gql_request.assert_awaited_once()
    twitch.print.assert_not_called()


@pytest.mark.asyncio
async def test_completion_stays_correctable_after_refresh_failure_on_unlinked_drop():
    twitch = _twitch()
    twitch.settings.allow_unlinked_campaigns = True
    drop = _campaign(twitch, _drop("drop", minutes=59), linked=False).timed_drops["drop"]
    twitch._drops, twitch.watching_channel = {"drop": drop}, AwaitableValue()
    with patch("src.models.drop.asyncio.get_running_loop") as loop:
        drop.report_twitch_minutes(60)
    loop.return_value.call_later.call_args.args[1]()
    twitch.request_inventory_refresh.assert_called_once()
    assert drop.awaiting_account_link
    await MessageHandlerService(twitch).process_drops(1, {"type": "drop-progress", "data": {
        "drop_id": "drop", "current_progress_min": 58, "required_progress_min": 60,
    }})
    assert not drop.awaiting_account_link and drop.current_minutes == 58 and drop.can_earn()


@pytest.mark.asyncio
async def test_stale_minutes_with_new_real_claim_id_preserve_manual_completion():
    twitch = _twitch()
    twitch.settings.auto_claim = AutoClaimPolicy.merge({"enabled": False})
    drop = _campaign(twitch, _drop("drop", minutes=59)).timed_drops["drop"]
    drop.report_twitch_minutes(60)
    replacement = _campaign(twitch, _drop("drop", minutes=59, instance="real-id")).timed_drops["drop"]
    replacement.reconcile_claim(0.0)
    assert replacement.current_minutes == 60 and replacement.claim_held
    assert not replacement.can_earn() and not await replacement.claim()
    assert not twitch.drop_claims.waiting
    twitch.gql_request.assert_not_awaited()
