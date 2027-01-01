"""Transient or partial Twitch GQL failures must not stop the miner."""

import asyncio
import json
from collections import deque
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.api import GQLClient, HTTPClient
from src.auth.browser_session import BrowserSession
from src.auth.imported_session import SessionTransport
from src.auth.session_bundle import SessionError
from src.config import GQL_OPERATIONS, State
from src.config.client_info import ClientType
from src.diagnostics import Diagnostics
from src.exceptions import ExitRequest, GQLException, RequestException
from src.services.inventory_service import INVENTORY_RETRY_DELAY, InventoryService
from tests.test_auto_claim import _campaign_payload
from tests.test_drop_claim_correctness import _campaign, _drop, _twitch
from tests.test_watched_channel_recovery import LIVE, _channel, _reloading_miner, _run


SERVICE_ERROR = {"errors": [{"message": "service error"}]}  # no "extensions" key
OK = {"data": {"ok": True}}
CLAIM = GQL_OPERATIONS["ClaimDrop"]["operationName"]


def _gql(responses):
    browser = SimpleNamespace(gql=AsyncMock(side_effect=responses))
    auth = SimpleNamespace(validate=AsyncMock(return_value=SimpleNamespace(
        browser_active=True, _twitch=SimpleNamespace(_browser=browser),
    )))
    return GQLClient(MagicMock(), auth, ClientType.WEB), browser


@pytest.mark.asyncio
async def test_repeated_service_errors_without_extensions_are_retried():
    client, browser = _gql([SERVICE_ERROR, SERVICE_ERROR, OK])
    with patch("src.api.gql_client.asyncio.sleep", AsyncMock()):
        assert await client.request(GQL_OPERATIONS["Inventory"]) == OK
    assert browser.gql.await_count == 3


@pytest.mark.asyncio
async def test_service_error_retries_are_bounded():
    client, browser = _gql([SERVICE_ERROR] * 10)
    with patch("src.api.gql_client.asyncio.sleep", AsyncMock()), pytest.raises(GQLException):
        await client.request(GQL_OPERATIONS["Inventory"])
    assert browser.gql.await_count == 4


def _inventory_twitch(responses):
    twitch = SimpleNamespace(
        gui=MagicMock(), get_auth=AsyncMock(return_value=SimpleNamespace(user_id="uid")),
        _drops={}, inventory=[], _campaigns={}, _mnt_triggers=deque(), _mnt_task=None,
        _maintenance_service=SimpleNamespace(run_maintenance_task=AsyncMock()),
        gql_request=AsyncMock(side_effect=responses),
        settings=SimpleNamespace(minimum_refresh_interval_minutes=30),
    )
    return twitch


@pytest.mark.asyncio
async def test_null_campaign_details_reject_the_batch():
    twitch = _inventory_twitch([[
        {"data": {"user": {"dropCampaign": None}}},
        {"data": {"user": None}},
    ]])
    service = InventoryService(twitch)
    with pytest.raises(GQLException):
        await service.fetch_campaigns([("a", {"id": "a"}), ("b", {"id": "b"})])


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["Inventory", "Campaigns"])
async def test_null_current_user_fails_the_fetch_and_schedules_a_quick_retry(failing):
    inventory = {"data": {"currentUser": {
        "inventory": {"dropCampaignsInProgress": [], "gameEventDrops": []},
    }}}
    responses = [{"data": {"currentUser": None}}] if failing == "Inventory" else [
        inventory, {"data": {"currentUser": None}},
    ]
    twitch = _inventory_twitch(responses)
    service = InventoryService(twitch)
    with pytest.raises(GQLException):
        await service.fetch_inventory()
    twitch._maintenance_service.run_maintenance_task.assert_called_once_with(INVENTORY_RETRY_DELAY)
    await twitch._mnt_task


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    GQLException("502: Bad Gateway"), SessionError("REQUEST"), SessionError("RESPONSE"),
    {"data": {"user": {"dropCampaign": None}}}, TimeoutError(),
])
async def test_failed_second_batch_preserves_snapshot_until_full_recovery(failure):
    campaigns = [dict(_campaign_payload([]), id=str(n)) for n in range(21)]
    details = [{"data": {"user": {"dropCampaign": c}}} for c in campaigns]
    catalog = {"data": {"currentUser": {"dropCampaigns": campaigns}}}
    twitch = _inventory_twitch([
        INVENTORY_OK, catalog, details[:20], failure,
        INVENTORY_OK, catalog, details[:20], details[20:],
    ])
    twitch._state = State.INVENTORY_FETCH
    twitch.gui.inv.add_campaign = AsyncMock()
    previous = object()
    twitch.inventory.append(previous)
    twitch._campaigns["old"] = previous
    twitch._drops["keep"] = previous
    twitch._mnt_triggers.append("old")
    service = InventoryService(twitch)
    service.fetch_reward_campaigns = AsyncMock(return_value=[])
    with pytest.raises(GQLException):
        await service.fetch_inventory()
    assert twitch.inventory == [previous]
    assert twitch._campaigns == {"old": previous}
    assert twitch._drops == {"keep": previous}
    assert list(twitch._mnt_triggers) == ["old"]
    twitch.gui.inv.clear.assert_not_called()
    twitch.gui.inv.add_campaign.assert_not_awaited()
    twitch._maintenance_service.run_maintenance_task.assert_called_once_with(INVENTORY_RETRY_DELAY)
    await twitch._mnt_task
    await service.fetch_inventory()
    await twitch._mnt_task
    assert set(twitch._campaigns) == {str(n) for n in range(21)}
    assert len(twitch.inventory) == twitch.gui.inv.add_campaign.await_count == 21
    assert twitch._drops == {}
    twitch._maintenance_service.run_maintenance_task.assert_called_with(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("loaded", [False, True])
async def test_failed_inventory_fetch_keeps_the_miner_running(tmp_path, monkeypatch, loaded):
    client, _ = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client._state = State.INVENTORY_FETCH
    client._inventory_loaded = loaded
    client.inventory = []
    client.watching_channel.clear()
    states = []
    original_change = client.change_state

    def record(state):
        # Stop right after the state chosen for the failed fetch.
        states.append(state)
        original_change(State.EXIT)

    client.change_state = record
    client.fetch_inventory = AsyncMock(side_effect=GQLException("Inventory returned no currentUser"))
    await _run(client)
    assert states[0] is (State.CHANNEL_SWITCH if loaded else State.IDLE)


INVENTORY_OK = {"data": {"currentUser": {
    "inventory": {"dropCampaignsInProgress": [], "gameEventDrops": []},
}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("inventory", [None, {"dropCampaignsInProgress": [], "gameEventDrops": None}])
async def test_null_inventory_fields_fail_the_fetch_without_a_type_error(inventory):
    twitch = _inventory_twitch([{"data": {"currentUser": {"inventory": inventory}}}])
    with pytest.raises(GQLException):
        await InventoryService(twitch).fetch_inventory()
    await twitch._mnt_task


@pytest.mark.asyncio
async def test_retry_delay_backs_off_up_to_the_refresh_interval_and_resets():
    from datetime import timedelta

    failure = {"data": {"currentUser": None}}
    twitch = _inventory_twitch([failure] * 6 + [INVENTORY_OK, {"data": {"currentUser": {"dropCampaigns": []}}},
                                                failure])
    service = InventoryService(twitch)
    service.fetch_reward_campaigns = AsyncMock(return_value=[])
    for _ in range(6):
        with pytest.raises(GQLException):
            await service.fetch_inventory()
    await service.fetch_inventory()
    with pytest.raises(GQLException):
        await service.fetch_inventory()
    delays = [call.args[0] for call in twitch._maintenance_service.run_maintenance_task.call_args_list]
    assert delays == [timedelta(minutes=m) for m in (2, 4, 8, 16, 30, 30)] + [None, timedelta(minutes=2)]
    await twitch._mnt_task


@pytest.mark.asyncio
async def test_in_progress_campaign_without_details_is_not_published():
    in_progress = {"id": "c1", "name": "Partial", "game": {"id": "1", "name": "G"}}
    responses = [
        {"data": {"currentUser": {"inventory": {
            "dropCampaignsInProgress": [in_progress], "gameEventDrops": [],
        }}}},
        {"data": {"currentUser": {"dropCampaigns": [{"id": "c1", "status": "ACTIVE"}]}}},
        GQLException("service error"),
    ]
    twitch = _inventory_twitch(responses)
    service = InventoryService(twitch)
    service.fetch_reward_campaigns = AsyncMock(return_value=[])
    with pytest.raises(GQLException):
        await service.fetch_inventory()  # must not build from Inventory data alone
    assert twitch.inventory == []
    await twitch._mnt_task


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{"data": {"currentUser": None}}, GQLException("down"), SessionError("REQUEST")])
async def test_claim_follow_up_survives_a_null_or_failed_current_drop(reply):
    from src.services.message_handlers import MessageHandlerService
    from src.utils.async_helpers import AwaitableValue

    channel = SimpleNamespace(id=7)
    watching = AwaitableValue()
    watching.set(channel)
    campaign = MagicMock()
    campaign.can_earn.return_value = True
    drop = MagicMock(is_claimed=False, claim_requires_account_link=False, campaign=campaign)

    async def claim():
        drop.is_claimed = True
        return True

    drop.claim = claim
    twitch = SimpleNamespace(
        _drops={"d1": drop}, watching_channel=watching, restart_watching=MagicMock(),
        _watch_service=MagicMock(), gui=MagicMock(),
        request_inventory_refresh=MagicMock(), gql_request=AsyncMock(side_effect=[reply]),
    )
    message = {"type": "drop-claim", "data": {"drop_id": "d1", "drop_instance_id": "i1"}}
    with patch("src.services.message_handlers.asyncio.sleep", AsyncMock()):
        await MessageHandlerService(twitch).process_drops(1, message)
    twitch.restart_watching.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("during_fetch", ["none", "queued", "pick", "offline", "exit"])
async def test_failed_refresh_keeps_selection_without_losing_other_events(tmp_path, monkeypatch, during_fetch):
    client, watched = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client._state = State.INVENTORY_FETCH
    other = _channel(client, 2)
    other.viewers = 500
    client.channels.update({2: other, 1: watched})
    client._channel_service.record_watch(watched, picked=True)
    client.should_switch = MagicMock(return_value=True)
    client.gui.has_channel_selection.return_value = during_fetch == "queued"
    if during_fetch == "queued":
        client.gui.channels.get_selection.return_value = other
        client._inventory_refresh_pending = True
        client.change_state(State.CHANNEL_SWITCH)

    async def fail():
        if during_fetch == "exit":
            client.close()
        elif during_fetch == "pick":
            client.gui.channels.get_selection.return_value = other
            client.change_state(State.CHANNEL_SWITCH)
        elif during_fetch == "offline":
            watched._stream = None
            client.change_state(State.CHANNEL_SWITCH)
        raise GQLException("502: Bad Gateway")

    client.fetch_inventory = fail
    original_wait = client._state_change.wait

    async def wait():
        if not client._state_change.is_set():
            client.close()
        await original_wait()

    client._state_change.wait = wait
    await _run(client)
    expected = other if during_fetch in ("offline", "pick", "queued") else watched
    assert client.watching_channel.get_with_default(None) is expected
    client.get_live_streams.assert_not_awaited()
    if during_fetch in ("none", "exit"):
        client.should_switch.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [SessionError("STALE"), SessionError("AUTH"), ExitRequest(), asyncio.CancelledError()])
async def test_shutdown_and_auth_failures_are_not_retried(failure):
    twitch = _inventory_twitch([failure])
    with pytest.raises(type(failure)) as exc:
        await InventoryService(twitch).fetch_inventory()
    assert exc.value is failure
    assert twitch._mnt_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    {"extensions": None, "errors": [{"message": "server error"}]},
    {"errors": [{"message": "502: Bad Gateway"}]},
    {"errors": [None]}, {"errors": None}, None,
])
async def test_bad_inventory_response_returns_control_to_maintenance(reply):
    client, browser = _gql([reply])
    with pytest.raises(GQLException):
        await client.request(GQL_OPERATIONS["Inventory"])
    assert browser.gql.await_count == 1


@asynccontextmanager
async def _http_gql(body, content_type):
    """A GQL client that reads real HTTP responses with this body, and their count."""
    reply_count = Mock()

    async def reply(request):
        reply_count()
        return web.Response(status=403, body=body, headers={"Content-Type": content_type})

    app = web.Application()
    app.router.add_post("/gql", reply)
    auth = SimpleNamespace(validate=AsyncMock(return_value=SimpleNamespace(
        browser_active=False, headers=lambda **kwargs: {},
    )))
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        http = SimpleNamespace(request=lambda *args, **kwargs: session.post(server.make_url("/gql")))
        yield GQLClient(http, auth, ClientType.WEB), reply_count


@pytest.mark.asyncio
@pytest.mark.parametrize("body, content_type", [
    (b"<html>Forbidden</html>", "text/html"), (b"<html>", "application/json"),
    (b'{"data": ', "application/json"), (b'{"data": "\xff"}', "application/json"),
    (b"", "application/json"),
])
async def test_unreadable_reply_is_a_failed_request(body, content_type):
    async with _http_gql(body, content_type) as (client, reply_count):
        with pytest.raises(GQLException):
            await client.request(GQL_OPERATIONS["Inventory"])
    reply_count.assert_called_once()


@pytest.fixture
def claim_reply(request, monkeypatch):
    # The nesting limit differs between Python builds. Exercise the decoder
    # exception directly without relying on a particular stack size.
    if request.param is RecursionError:
        monkeypatch.setattr(aiohttp.ClientResponse, "json", AsyncMock(side_effect=RecursionError))
        return b"[]", "application/json"
    return request.param


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_reply", [
    (b"<html>Forbidden</html>", "text/html"),
    (b'{"data":', "application/json"),
    (b"", "application/json"),
    (b"null", "application/json"),
    (b'{}', "application/json; charset=base64"),
    RecursionError,
    (b'{"errors":[{"message":"unconfirmed"}]}', "application/json"),
], indirect=True)
async def test_unreadable_claim_waits_for_fresh_inventory(claim_reply):
    twitch = _twitch()
    payload = _drop("a", minutes=60, instance="from-twitch")
    drop = _campaign(twitch, payload).timed_drops["a"]
    async with _http_gql(*claim_reply) as (client, reply_count):
        twitch.gql_request = client.request
        with patch("src.models.drop.monotonic", return_value=10.0):
            assert not await drop.claim()
        assert not await drop.claim()
        stale = _campaign(twitch, payload).timed_drops["a"]
        stale.reconcile_claim(9.0)
        assert not await stale.claim()
        payload["self"]["isClaimed"] = True
        fresh = _campaign(twitch, payload).timed_drops["a"]
        fresh.reconcile_claim(11.0)
        assert await fresh.claim()
        assert not twitch.drop_claims.uncertain_at
    reply_count.assert_called_once()
    twitch.drop_history.record.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_reply", [
    (b'{}', "application/json; charset=base64"),
    RecursionError,
], indirect=True)
async def test_web_session_reports_unreadable_json(claim_reply, monkeypatch):
    body, content_type = claim_reply

    async def reply(request):
        return web.Response(body=body, headers={"Content-Type": content_type})

    app = web.Application()
    app.router.add_post("/gql", reply)
    async with TestServer(app) as server:
        monkeypatch.setattr(BrowserSession, "GQL_URL", str(server.make_url("/gql")))
        transport = SessionTransport()
        try:
            with pytest.raises(SessionError) as error:
                await transport.request("POST", BrowserSession.GQL_URL, headers={}, body={})
            assert error.value.code == "REQUEST"
            assert error.value.diagnostic.reason == "invalid_json"
        finally:
            await transport.close()


@pytest.mark.asyncio
async def test_unreadable_claim_reply_does_not_stop_the_miner(tmp_path, monkeypatch):
    client, watched = _reloading_miner(
        tmp_path, monkeypatch, discovered=[1], stream_status=[LIVE],
    )
    campaign = _campaign(client, _drop("a", minutes=60, instance="from-twitch"), _drop("b"))
    client.inventory, client._drops = [campaign], dict(campaign.timed_drops)
    vars(client.settings).update(
        games_to_watch=[campaign.game.name], priority_list_only=True, reward_priority=[],
        mining_benefits={"DIRECT_ENTITLEMENT": True}, drop_name_blacklist=[],
        allow_unlinked_campaigns=False, proxy="",
    )
    client._campaign_alerts = MagicMock()
    client._state = State.GAMES_UPDATE
    async with _http_gql(b"<html>Forbidden</html>", "text/html") as (gql, reply_count):
        async def request(ops):
            return await gql.request(ops) if ops["operationName"] == CLAIM else LIVE

        client.gql_request = request
        await _run(client)
        drop = campaign.timed_drops["a"]
        assert not drop.claim_refused and drop.can_earn()
        await drop.retry_claim()
    reply_count.assert_called_once()
    assert not drop.is_claimed
    assert client.watching_channel.get_with_default(None).id == watched.id


@pytest.mark.asyncio
async def test_no_increase_to_mutation_retry_budget():
    claim = GQL_OPERATIONS["ClaimDrop"].with_variables({"input": {"dropInstanceID": "id"}})
    client, browser = _gql([SERVICE_ERROR] * 4)
    with patch("src.api.gql_client.asyncio.sleep", AsyncMock()), pytest.raises(GQLException):
        await client.request(claim)
    assert browser.gql.await_count == 2
    claim.single_attempt = True
    client, browser = _gql([SERVICE_ERROR, OK])
    with pytest.raises(GQLException):
        await client.request(claim)
    assert browser.gql.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [GQLException("502: Bad Gateway"), SessionError("REQUEST")])
async def test_outage_at_campaign_boundary_keeps_other_channels(tmp_path, monkeypatch, error):
    client, watched = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[LIVE])
    acl = _channel(client, 3)
    acl._stream = None
    acl.acl_based = True
    client.inventory[0].allowed_channels = [acl]
    client.bulk_check_online = AsyncMock(side_effect=error)
    client._state_change.wait = AsyncMock(side_effect=client.close)
    await _run(client)
    client.bulk_check_online.assert_awaited_once_with({acl})
    assert set(client.channels) == {watched.id, acl.id}
    assert client.watching_channel.get_with_default(None) is watched


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["service timeout", "service unavailable", "context deadline exceeded"])
async def test_inventory_timeouts_retry_briefly_then_return_to_maintenance(message):
    error = {"errors": [{"message": message}]}
    client, browser = _gql([error, OK, error, error, error, error])
    with patch("src.api.gql_client.asyncio.sleep", AsyncMock()):
        assert await client.request(GQL_OPERATIONS["Inventory"]) == OK
        with pytest.raises(GQLException):
            await client.request(GQL_OPERATIONS["Inventory"])
    assert browser.gql.await_count == 6


@asynccontextmanager
async def _gql_over_http(tmp_path, body, content_type="application/json"):
    """GQLClient and its recorder on real aiohttp responses from a loopback server."""
    async def reply(_request):
        return web.Response(body=body, headers={"Content-Type": content_type})

    app = web.Application()
    app.router.add_post("/gql", reply)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        http = HTTPClient(SimpleNamespace(proxy=""), MagicMock(), SimpleNamespace(_state=State.IDLE),
                          ClientType.WEB, diagnostics=Diagnostics(tmp_path))
        http.get_session = AsyncMock(return_value=SimpleNamespace(
            timeout=session.timeout,
            request=lambda method, _url, **kwargs: session.request(method, server.make_url("/gql"), **kwargs),
        ))
        auth = SimpleNamespace(browser_active=False, headers=lambda **_kwargs: {})
        client = GQLClient(http, SimpleNamespace(validate=AsyncMock(return_value=auth)), ClientType.WEB)
        client._qgl_limiter = AsyncMock()
        yield client, http._diagnostics


@pytest.fixture
def decoded(monkeypatch):
    """Every text handed to the JSON decoder, whoever calls it."""
    texts = []
    decode = json.JSONDecoder.decode

    def counting(self, text, *args, **kwargs):
        texts.append(text)
        return decode(self, text, *args, **kwargs)

    monkeypatch.setattr(json.JSONDecoder, "decode", counting)
    return texts


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", [b"", b"\r\n"])
async def test_graphql_body_is_decoded_once_for_the_recorder_and_the_caller(tmp_path, decoded, padding):
    payload = {"data": {"currentUser": {"id": "1", "displayName": "Zoë"}}}
    body = json.dumps(payload, ensure_ascii=False).encode() + padding
    async with _gql_over_http(tmp_path, body) as (client, diagnostics):
        assert await client.request(GQL_OPERATIONS["Inventory"]) == payload
        assert len(decoded) == 1
        (sample,) = diagnostics.apis["twitch_gql:Inventory"]["samples"]
        assert sample["response"] == diagnostics.sanitize(payload)
        assert sample["body_bytes"] == len(body)


@pytest.mark.asyncio
async def test_identical_retry_body_is_recorded_without_the_callers_changes(tmp_path):
    """Invariant: the shared decode lasts one attempt, as the caller nullifies failed paths."""
    payload = [{"data": {"user": {"id": "1"}}, "errors": [{"message": "server error", "path": ["user"]}]},
               SERVICE_ERROR]
    operation = GQL_OPERATIONS["GetStreamInfo"].with_variables({"channel": "name"})
    async with _gql_over_http(tmp_path, json.dumps(payload).encode()) as (client, diagnostics):
        with patch("src.api.gql_client.asyncio.sleep", AsyncMock()), pytest.raises(GQLException):
            await client.request([operation, GQL_OPERATIONS["Inventory"]])
        samples = diagnostics.apis["twitch_gql:" + operation["operationName"]]["samples"]
        assert [sample["response"] for sample in samples] == [diagnostics.sanitize(payload[0])] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("body,content_type,expected", [
    (b'{"data": {"id": "1"}}', "text/html", "Unreadable"),
    ('{"data": {"id": "Zoë"}}'.encode(), "application/json; charset=iso-8859-1", {"data": {"id": "Zo\u00c3\u00ab"}}),
    (b'\xef\xbb\xbf{"data": {"id": "1"}}', "application/json", "Unreadable"),
    ('{"data": {"id": "1"}}'.encode("utf-16"), "application/json", "Unreadable"),
    (b'{"data": ', "application/json", "Unreadable"),
    (b'{"data": "\xff"}', "application/json", "Unreadable"),
    (b'{"data": {"id": "1"}}\x0b', "application/json", {"data": {"id": "1"}}),
    (b"", "application/json", "Invalid GraphQL response"),
], ids=["content-type", "charset", "bom", "utf-16", "malformed", "invalid-utf-8", "vertical-tab", "empty"])
async def test_recorder_and_caller_keep_their_own_decoding_rules(tmp_path, body, content_type, expected):
    """Invariant: sharing the decode changes neither the caller's result nor the recorded one."""
    try:
        recorded = json.loads(body)
    except ValueError:
        recorded = None
    async with _gql_over_http(tmp_path, body, content_type) as (client, diagnostics):
        if isinstance(expected, dict):
            assert await client.request(GQL_OPERATIONS["Inventory"]) == expected
        else:
            with pytest.raises(GQLException, match=expected):
                await client.request(GQL_OPERATIONS["Inventory"])
        (sample,) = diagnostics.apis["twitch_gql:Inventory"]["samples"]
        assert sample["response"] == diagnostics.sanitize(recorded)


@pytest.mark.asyncio
async def test_undecodable_single_attempt_reply_stays_unconfirmed_and_recorded(tmp_path):
    """Invariant: a decoding failure inside the shared path keeps the transport's error type."""
    claim = GQL_OPERATIONS["ClaimDrop"].with_variables({"input": {"dropInstanceID": "id"}})
    claim.single_attempt = True
    async with _gql_over_http(tmp_path, b"{invalid") as (client, diagnostics):
        with pytest.raises(RequestException):
            await client.request(claim)
        (entry,) = diagnostics.apis.values()
        assert entry["count"] == 1 and entry["samples"][0]["response"] is None
