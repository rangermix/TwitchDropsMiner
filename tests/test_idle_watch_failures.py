"""Regression tests for faults in the idle watching code."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import src.services.idle_watch as idle_mod
from tests.test_idle_watch import fake, loop_service, service, user
from tests.test_points_events import BET_OK, event, sent, settle, setup


@pytest.mark.asyncio
async def test_a_bonus_claim_without_an_answer_does_not_stop_the_visits(monkeypatch):
    monkeypatch.setattr(idle_mod, "IDLE_TICK_SECONDS", 0.01)
    monkeypatch.setattr(idle_mod, "IDLE_VISIT_SECONDS", 0.05)
    monkeypatch.setattr(idle_mod, "CLAIM_TIMEOUT", 0.05, raising=False)
    a, b = fake(1, 10, login="c1"), fake(2, 20, login="c2")
    svc, tw = loop_service([a, b], idle=("c1", "c2"))
    tw.settings.claim_channel_points = True

    async def gql(op):
        ops = op if isinstance(op, list) else [op]
        if ops[0]["operationName"] == "ClaimCommunityPoints":
            await asyncio.Event().wait()  # retried without end: 5xx or "service timeout" on this mutation only
        answer = {"data": {"community": {"channel": {"self": {"communityPoints": {
            "balance": 100, "availableClaim": {"id": "bonus"}, "activeMultipliers": []}}}}}}
        return [answer for _ in ops] if isinstance(op, list) else answer

    tw.gql_request = AsyncMock(side_effect=gql)
    svc.enter()
    await asyncio.sleep(0.6)
    svc.stop()
    assert b in [c.args[0] for c in tw.watch.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", [{"broadcastSettings": None}, {"stream": {"id": None}}])
async def test_one_malformed_stream_answer_does_not_stop_the_other_channels(broken):
    def live(uid, login):
        return {"data": {"user": user(uid, login)["data"]["user"] | {
            "broadcastSettings": {"game": None, "title": "t"}}}}

    bad = live(1, "bad")
    bad["data"]["user"] |= broken

    async def gql(op):
        if isinstance(op, list):
            return [bad, live(2, "good")]
        return {"data": {"channel": {"viewerDropCampaigns": []}}}

    svc, twitch = service(idle=["bad", "good"], gql=AsyncMock(side_effect=gql))
    tracked = await svc.track()
    assert "good" in [c.login for c in tracked]
    assert next(c for c in tracked if c.login == "good").online


@pytest.mark.asyncio
async def test_the_next_stake_counts_the_points_of_the_last_bet():
    svc, tw, *_ = setup(reply=BET_OK, prediction_percent=50, prediction_max_points=250000,
                        prediction_max_pool_percent=0)
    for event_id in ("e1", "e2"):
        await svc.events.predictions.process_event(1, event(event_id))
        await settle()
    assert [op["variables"]["input"]["points"] for op in sent(tw)] == [500, 250]


@pytest.mark.asyncio
async def test_a_refused_bet_leaves_the_balance():
    svc, tw, *_ = setup(reply={"data": {"makePrediction": {"error": {"code": "NOT_ENOUGH_POINTS"}}}})
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert len(sent(tw)) == 1 and svc.balances[1] == 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [
    lambda svc, a, b, now: svc.refresh_points(a),
    lambda svc, a, b, now: svc._reader.read_due([a, b], now),
], ids=["single", "batch"])
async def test_a_balance_read_sent_before_a_bet_does_not_return_its_points(read):
    svc, tw, a, b = setup(prediction_percent=50, prediction_max_points=250000, prediction_max_pool_percent=0)
    tw.gui.status = MagicMock()
    started, release = asyncio.Event(), asyncio.Event()

    async def gql(op):
        ops = op if isinstance(op, list) else [op]
        if ops[0]["operationName"] == "MakePrediction":
            return BET_OK
        started.set()
        await release.wait()
        answer = {"data": {"community": {"channel": {"self": {"communityPoints": {
            "balance": 1000, "availableClaim": None}}}}}}  # as it was before the bet
        return [answer for _ in ops] if isinstance(op, list) else answer

    tw.gql_request.side_effect = gql
    svc.watched = b  # the batch skips the watched channel
    reading = asyncio.create_task(read(svc, a, b, 0.0))
    await started.wait()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert svc.balances[a.id] == 500
    release.set()
    await reading
    assert svc.balances[a.id] == 500
    await read(svc, a, b, 1e9)
    assert svc.balances[a.id] == 1000  # a read sent after the bet counts again
