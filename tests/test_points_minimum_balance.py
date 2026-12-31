"""The balance filter of a second bet (feat/points-followup; fixed by the feat/idle-watching stake fix)."""

import pytest

from tests.test_points_events import BET_OK, event, sent, settle, setup


@pytest.mark.asyncio
async def test_the_minimum_balance_counts_the_points_of_the_last_bet():
    svc, tw, *_ = setup(reply=BET_OK, prediction_percent=50, prediction_max_points=250000,
                        prediction_max_pool_percent=0, prediction_min_balance=1000)
    for event_id in ("e1", "e2"):
        await svc.events.predictions.process_event(1, event(event_id))
        await settle()
    assert len(sent(tw)) == 1
