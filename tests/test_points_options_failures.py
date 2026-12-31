"""Regression tests for faults in the points options code (feat/points-followup)."""

from unittest.mock import AsyncMock

import pytest

from tests.test_idle_watch import service, user
from tests.test_points_events import BET_OK, event, sent, settle, setup, subscribed


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [None, {"name": "no id"}])
async def test_one_malformed_campaign_entry_does_not_stop_the_other_channels(entry):
    def live(uid, login):
        return {"data": {"user": user(uid, login)["data"]["user"] | {
            "broadcastSettings": {"game": None, "title": "t"}}}}

    async def gql(op):
        if isinstance(op, list) and "channel" in op[0]["variables"]:
            return [live(1, "bad"), live(2, "good")]
        if isinstance(op, list):  # a version that reads the campaigns in one batch
            return [await gql(one) for one in op]
        bad = op["variables"]["channelID"] == "1"
        return {"data": {"channel": {"viewerDropCampaigns": [entry] if bad else []}}}

    svc, _ = service(idle=["bad", "good"], gql=AsyncMock(side_effect=gql))
    assert [c.login for c in await svc.track()] == ["bad", "good"]


@pytest.mark.asyncio
async def test_the_result_of_an_open_bet_still_arrives_after_drop_mining_takes_over():
    svc, tw, *_ = setup(reply=BET_OK)
    svc.events.sync()
    await svc.events.predictions.process_event(1, event())
    await settle()
    assert len(sent(tw)) == 1
    svc.stop()  # change_state(CHANNEL_SWITCH): a drop channel came online
    assert subscribed(tw) == {"predictions-user-v1.42"}
    result = {"type": "WIN", "points_won": 90}
    await svc.events.predictions.process_result(42, {"type": "prediction-result", "data": {"prediction": {
        "event_id": "e1", "result": result}}})
    svc.events.clear()
    assert not subscribed(tw)
