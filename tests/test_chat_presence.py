"""Offline chat protocol, lifecycle, setting persistence and dashboard behavior."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio

from src.api.gql_client import _private_discovery
from src.config.settings import Settings
from src.services.chat_presence import CHAT_HOST, LOGIN_QUERY
from src.services.idle_watch import IdleChannel
from src.web import app as web_app
from src.web.app import SettingsUpdate
from src.web.managers.settings import SettingsManager
from tests.javascript_helpers import APP_JS, NODE
from tests.test_idle_watch import ban_reply, user
from tests.test_priority_fallback_frontend import PRIORITY_SETUP
from tests.test_session_lifecycle import miner
from tests.test_telegram_frontend import run_javascript


class Chat:
    """Script responses without creating a network client."""

    def __init__(self):
        self.connections = []
        self.sent = []
        self.incoming = asyncio.Queue()
        self.joined = asyncio.Event()
        self.closed = asyncio.Event()
        self.host = CHAT_HOST
        self.account = {"id": "42", "login": "sample_user"}
        self.watching = True
        self.reads = 0

    @asynccontextmanager
    async def ws_connect(self, url, *, proxy, max_msg_size, timeout):
        assert url == f"wss://{CHAT_HOST}"
        assert max_msg_size <= 65536 and timeout.ws_close <= 1
        assert not self.connections or self.closed.is_set(), "overlapping chat connections"
        self.connections.append(proxy)
        self.closed.clear()
        try:
            yield self
        finally:
            await asyncio.sleep(0)
            self.closed.set()

    def get_extra_info(self, name):
        assert name == "ssl_object"
        return SimpleNamespace(server_hostname=self.host)

    async def send_str(self, line):
        self.sent.append(line)
        if line.startswith("JOIN "):
            self.joined.set()

    async def receive(self, *, timeout):
        assert 0 < timeout <= 600
        line = await self.incoming.get()
        if isinstance(line, Exception):
            raise line
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=line)

    async def gql(self, ops):
        if isinstance(ops, list):
            if "query" in ops[0]:
                return [ban_reply(None, op["variables"]["channelID"]) for op in ops]
            return [user({"one": 1, "two": 2}[op["variables"]["channel"]]) for op in ops]
        assert _private_discovery.get()
        assert ops["query"] == LOGIN_QUERY
        self.reads += 1
        return {"data": {"currentUser": self.account}}


@pytest_asyncio.fixture
async def chat(tmp_path, monkeypatch):
    client = miner(tmp_path, monkeypatch)
    client.settings.join_chat = True
    client.settings.idle_channels = ["one", "two"]
    client._inventory_loaded = True
    client._auth_state.user_id = 42
    client._auth_state.access_token = "sample-secret"
    client._auth_state._logged_in.set()
    server = Chat()
    client.get_session = AsyncMock(return_value=server)
    client.gql_request = server.gql
    idle = client._watch_service.idle
    idle.TICK = 0

    async def send_watch(channel):
        await asyncio.sleep(0)
        return server.watching

    monkeypatch.setattr(IdleChannel, "send_watch", send_watch)

    def start():
        client._watching_task = asyncio.create_task(idle.until_drops())

    server.start = start
    try:
        yield client, server, idle
    finally:
        await client._stop_watch_loop()


@pytest.mark.asyncio
@pytest.mark.parametrize(("proxy", "per_request"), [
    ("", None), ("http://proxy.invalid:8080", "http://proxy.invalid:8080"),
    ("socks5h://proxy.invalid:1080", None),
])
async def test_chat_uses_only_irc_controls_and_follows_idle_channel(chat, caplog, proxy, per_request):
    client, server, idle = chat
    client.settings.proxy = proxy
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    assert server.connections == [per_request]
    assert not client.channels and not client.websocket.websockets
    assert idle.channel.login == "one"
    server.incoming.put_nowait(
        ":stranger!user PRIVMSG #one :discard-me\r\nPING :send-this-instead\nPRIVMSG #one :no\r\n"
        "PING :tmi.twitch.tv\r\n"
    )
    async with asyncio.timeout(3):
        while len(server.sent) < 4:
            await asyncio.sleep(0)
    assert server.sent == ["PASS oauth:sample-secret", "NICK sample_user", "JOIN #one", "PONG :tmi.twitch.tv"]
    assert "discard-me" not in caplog.text and "sample-secret" not in caplog.text
    server.joined.clear()
    client.settings.idle_channels = ["two"]
    idle.wake()
    await asyncio.wait_for(server.joined.wait(), 3)
    assert server.sent[-1] == "JOIN #two" and len(server.connections) == 2
    target = object()
    client.watching_channel.set(target)
    assert await asyncio.wait_for(client._watching_task, 3) is target
    assert server.closed.is_set() and idle.channel is None


@pytest.mark.asyncio
async def test_offline_channel_leaves_before_another_channels_ban_check(chat):
    client, server, idle = chat
    idle.CHECK_INTERVAL = 0
    checking, release = asyncio.Event(), asyncio.Event()
    offline = False

    async def refresh(ops):
        if offline and isinstance(ops, list):
            if "query" in ops[0]:
                assert [op["variables"]["channelID"] for op in ops] == ["2"]
                checking.set()
                await release.wait()
            else:
                return [user(1, live=False), user(2)]
        return await server.gql(ops)

    client.gql_request = refresh
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    old = idle.channel
    assert old.login == "one"
    server.joined.clear()
    offline = True
    await asyncio.wait_for(checking.wait(), 3)
    assert idle.channel is None and not idle.may_act(old, "join_chat")
    assert server.closed.is_set() and len(server.connections) == 1
    release.set()
    await asyncio.wait_for(server.joined.wait(), 3)
    assert server.sent[-1] == "JOIN #two"


@pytest.mark.asyncio
async def test_pause_resume_in_one_turn_requires_a_new_successful_idle_watch(chat, monkeypatch):
    client, server, idle = chat
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    old = idle.channel
    assert idle.may_act(old, "join_chat")
    server.joined.clear()
    started, finish = asyncio.Event(), asyncio.Event()

    async def resumed(channel):
        started.set()
        await finish.wait()
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr(IdleChannel, "send_watch", resumed)
    client.set_paused(True)
    client.set_paused(False)
    assert idle.channel is None and not idle.may_act(old, "join_chat")
    await asyncio.wait_for(started.wait(), 3)
    assert idle.channel is None and not idle.may_act(old, "join_chat")
    assert server.closed.is_set() and len(server.connections) == 1
    finish.set()
    await asyncio.wait_for(server.joined.wait(), 3)
    assert server.sent[-1] == "JOIN #one" and len(server.connections) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["disabled", "failed", "empty", "paused", "signed_out", "changing"])
async def test_no_chat_before_a_confirmed_and_eligible_watch(chat, reason):
    client, server, idle = chat
    if reason == "disabled":
        client.settings.join_chat = False
    elif reason == "failed":
        server.watching = False
    elif reason == "empty":
        client.settings.idle_channels = []
    elif reason == "paused":
        client._paused = True
    elif reason == "signed_out":
        client._auth_state._logged_in.clear()
    else:
        client._changing_auth = True
    server.start()
    for _ in range(50):
        await asyncio.sleep(0)
    assert not server.reads and not server.connections


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["failed", "disabled", "empty", "ban", "pause", "hours", "logout", "shutdown"])
async def test_active_chat_is_drained_when_watching_stops(chat, reason):
    client, server, idle = chat
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    if reason == "failed":
        server.watching = False
    elif reason == "ban":
        client.settings.idle_channels = ["one"]
        idle.channel.update_ban_status(ban_reply({"isPermanent": True}))
    elif reason in ("disabled", "empty"):
        if reason == "disabled":
            client.settings.join_chat = False
        else:
            client.settings.idle_channels = []
        idle.wake()
    elif reason in ("pause", "hours"):
        if reason == "pause":
            client._paused = True
        else:
            client.is_mining_time = lambda: False
        client._schedule_task = asyncio.create_task(client._mining_schedule_loop())
        try:
            await asyncio.wait_for(server.closed.wait(), 3)
        finally:
            await client._stop_mining_schedule()
    elif reason == "logout":
        async with client.authentication_change():
            assert server.closed.is_set()
    else:
        async def close_http():
            assert server.closed.is_set()
        client._http_client = MagicMock(close=close_http)
        await client.shutdown()
    await asyncio.wait_for(server.closed.wait(), 3)
    assert len(server.connections) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["login", "token", "user_id", "tls"])
async def test_rejects_irc_injection_account_mismatch_and_wrong_server(chat, problem):
    client, server, idle = chat
    if problem == "login":
        server.account["login"] = "nick\r\nPRIVMSG #one :no"
    if problem == "token":
        client._auth_state.access_token = "bad\r\nJOIN #two"
    if problem == "user_id":
        server.account["id"] = "45"
    if problem == "tls":
        server.host = "example.invalid"
    server.start()
    for _ in range(50):
        await asyncio.sleep(0)
    assert not server.sent
    assert server.reads == (problem != "token")


@pytest.mark.asyncio
async def test_lost_consent_between_login_and_join_stops_dispatch(chat):
    client, server, idle = chat
    send = server.send_str

    async def disable(line):
        await send(line)
        client.settings.join_chat = False

    server.send_str = disable
    server.start()
    await asyncio.wait_for(server.closed.wait(), 3)
    assert server.sent == ["PASS oauth:sample-secret"]


@pytest.mark.asyncio
async def test_late_lookup_cannot_authenticate_after_setting_is_revoked(chat):
    client, server, idle = chat
    entered = asyncio.Event()
    returned = asyncio.Event()

    async def slow_session():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            returned.set()
            return server

    client.get_session = slow_session
    server.start()
    await asyncio.wait_for(entered.wait(), 3)
    client.settings.join_chat = False
    idle.wake()
    await asyncio.wait_for(returned.wait(), 3)
    assert not server.connections and not server.sent


@pytest.mark.asyncio
async def test_refusal_stops_retries_until_credentials_change(chat, caplog):
    client, server, idle = chat
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    server.joined.clear()
    server.incoming.put_nowait(":tmi.twitch.tv NOTICE * :sample-secret")
    await asyncio.wait_for(server.closed.wait(), 3)
    idle.wake()
    for _ in range(50):
        await asyncio.sleep(0)
    assert server.reads == 1 and "sample-secret" not in caplog.text
    client._auth_state.access_token = "replacement"
    await asyncio.wait_for(server.joined.wait(), 3)
    assert server.sent[-3] == "PASS oauth:replacement"


@pytest.mark.asyncio
async def test_disconnect_retries_with_backoff_without_logging_payloads(chat, caplog, monkeypatch):
    _client, server, idle = chat
    waits = []

    def backoff(**kwargs):
        waits.append(kwargs)
        return iter([0, 300])

    monkeypatch.setattr("src.services.chat_presence.ExponentialBackoff", backoff)
    server.start()
    await asyncio.wait_for(server.joined.wait(), 3)
    server.joined.clear()
    server.incoming.put_nowait(OSError("sample-secret"))
    await asyncio.wait_for(server.joined.wait(), 3)
    assert waits == [{"shift": 3, "maximum": 300}]
    assert len(server.connections) == 2 and "sample-secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("pair", [
    {"join_chat": True}, {"join_chat_revision": 7}, {"join_chat": 1, "join_chat_revision": 7},
    *({"join_chat": True, "join_chat_revision": revision}
      for revision in (-1, 2**52, 2**53 - 1, 2**53, False, "1", 1.5, None)),
])
async def test_invalid_saved_chat_pair_is_off_visible_and_can_be_enabled(tmp_path, monkeypatch, pair):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    path.write_text(json.dumps({**pair, "idle_channels": ["one"]}), encoding="utf-8")
    settings = Settings()
    manager = SettingsManager(AsyncMock(), settings, MagicMock())
    snapshot = manager.get_settings()
    assert snapshot["join_chat"] is settings.join_chat is False
    assert snapshot["join_chat_revision"] == 0 and type(settings.join_chat_revision) is int
    assert settings.idle_channels == ["one"]
    manager.update_settings({"join_chat": True})
    saved = Settings()
    assert saved.join_chat is True and saved.join_chat_revision == 1


@pytest.mark.asyncio
async def test_chat_setting_is_strict_independent_and_only_applied_after_saving(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    for value in [None, "true", 1, 0, []]:
        path.write_text(json.dumps({"join_chat": value}), encoding="utf-8")
        assert Settings().join_chat is False
    settings, wake, changed = Settings(), MagicMock(), MagicMock()
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), on_change=changed, on_idle_change=wake)
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    with pytest.raises(ValueError):
        SettingsUpdate(join_chat="true")
    with pytest.raises(ValueError):
        manager.update_settings({"join_chat": 1, "idle_channels": ["two"]})
    assert not settings.join_chat and not settings.idle_channels
    response = await web_app.update_settings(SettingsUpdate(join_chat=True))
    assert response["settings"]["join_chat"] is True and Settings().join_chat
    assert settings.join_chat_revision == 1
    changed.assert_not_called()
    wake.assert_called_once_with()
    with monkeypatch.context() as patch:
        patch.setattr(Settings, "save", MagicMock(side_effect=OSError))
        with pytest.raises(OSError):
            manager.update_settings({"join_chat": False})
    assert settings.join_chat and settings.join_chat_revision == 1
    wake.assert_called_once_with()
    manager.update_settings({"join_chat": False})
    assert not Settings().join_chat and settings.join_chat_revision == 2
    assert wake.call_count == 2


@pytest.mark.asyncio
async def test_idle_setting_writes_from_the_previous_process_are_rejected(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr("src.config.settings.SETTINGS_PATH", path)
    settings = Settings()
    manager = SettingsManager(AsyncMock(), settings, MagicMock(), instance_id="b" * 32)
    monkeypatch.setattr(web_app, "gui_manager", SimpleNamespace(settings=manager))
    assert manager.get_settings()["idle_instance_id"] == "b" * 32
    with pytest.raises(web_app.HTTPException) as stale:
        await web_app.update_settings(SettingsUpdate(join_chat=True, idle_instance_id="a" * 32))
    assert stale.value.status_code == 422 and not settings.join_chat
    reply = await web_app.update_settings(SettingsUpdate(join_chat=True, idle_instance_id="b" * 32))
    assert reply["settings"]["join_chat"] and "idle_instance_id" not in json.loads(path.read_text())


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_list_settings_restore_on_new_instance_without_replaying_pending_edits():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        PRIORITY_SETUP + r"""
const keys = ['idle_channels', 'excluded_games', 'preferred_channels', 'preferred_stream_tags'];
const box = key => document.getElementById(key.replaceAll('_', '-'));
const a = 'a'.repeat(32), b = 'b'.repeat(32);
const snapshot = (id, name, revision) => ({games_to_watch:[], idle_instance_id:id,
    ...Object.fromEntries(keys.flatMap(key => [[key,[name]], [`${key}_revision`,revision]]))});
const writes = [];
global.fetch = (url, options) => new Promise(resolve => writes.push({
    request:JSON.parse(options.body),
    finish:settings => resolve({ok:true,json:async()=>({success:true,settings})})
}));
(async () => {
    state.pauseInstance = a;
    updateSettingsUI(snapshot(a,'running',51),true);
    for (const key of keys) box(key).value = 'typing';
    updateSettingsUI(snapshot(a,'newer',52),true);
    for (const key of keys) {
        assert.equal(box(key).value,'typing');
        assert.deepEqual(state.settings[key],['newer']);
    }
    const old = saveListSetting('idle_channels');
    await Promise.resolve();
    box('idle_channels').value = 'queued';
    const queued = saveListSetting('idle_channels');
    state.pauseInstance = b;
    updateSettingsUI(snapshot(b,'restored',0),true);
    updateSettingsUI(snapshot(a,'stale',99),true);
    for (const key of keys) {
        assert.equal(box(key).value,'restored');
        assert.deepEqual(state.settings[key],['restored']);
        assert.equal(state.settings[`${key}_revision`],0);
    }
    box('idle_channels').value = 'current';
    const current = saveListSetting('idle_channels');
    await Promise.resolve();
    assert.equal(writes.length,2);
    assert.equal(writes[0].request.idle_instance_id,a);
    assert.deepEqual(writes[1].request,{idle_channels:['current'],idle_instance_id:b});
    writes[0].finish(snapshot(a,'late',53));
    await old;
    assert.equal(writes.length,2);
    await queued;
    assert.equal(box('idle_channels').value,'current');
    assert.equal(state.settings.idle_channels_revision,0);
    writes[1].finish(snapshot(b,'saved',1));
    await current;
    assert.equal(box('idle_channels').value,'saved');
    assert.equal(state.settings.idle_channels_revision,1);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_reconnect_to_restored_settings_replaces_old_revision_and_in_flight_save():
    source = APP_JS.read_text(encoding="utf-8")
    start = source.index("socket.on('initial_state'")
    initial = source[start:source.index("\n});", start) + 4]
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveBooleanSetting", "saveAdvancedSetting",
         "updatePauseUI", "setPauseMenuOpen", "isPauseInstance", "isPauseRevision"],
        PRIORITY_SETUP + r"""
const handlers = {}, socket = {on(name, handler) {handlers[name] = handler;}};
function clearDropProgress() {}
Object.assign(document.getElementById('pause-btn'), {classList:{toggle(){}}, setAttribute(){}});
const box = document.getElementById('join-chat');
const a = 'a'.repeat(32), b = 'b'.repeat(32);
const snapshot = (id, value, revision) => ({games_to_watch:[], idle_instance_id:id,
    join_chat:value, join_chat_revision:revision});
const reconnect = (id, value, revision) => handlers.initial_state({
    settings:snapshot(id, value, revision), pause:{instance_id:id, paused:false, revision:0}});
const writes = [];
global.fetch = (url, options) => new Promise(resolve => writes.push({
    request:JSON.parse(options.body),
    finish:settings => resolve({ok:true,json:async()=>({success:true,settings})})
}));
""" + initial + r"""
(async () => {
    reconnect(a, false, 51);
    reconnect(a, true, 49);
    assert.equal(box.checked, false);
    box.checked = true;
    const old = saveAdvancedSetting('join_chat');
    reconnect(b, true, 1);
    assert.equal(state.settings.join_chat_revision, 1);
    assert.equal(box.checked, true);
    assert.equal(box.disabled, false);
    assert.equal(writes[0].request.idle_instance_id, a);
    updateSettingsUI(snapshot(a,false,99),true);
    assert.equal(box.checked, true);
    box.checked = false;
    const current = saveAdvancedSetting('join_chat');
    writes[0].finish(snapshot(a,true,52));
    await old;
    assert.ok(box.disabled && !box.checked);
    assert.equal(state.settings.join_chat_revision, 1);
    writes[1].finish(snapshot(b,false,2));
    await current;
    assert.ok(!box.disabled && !box.checked);
    assert.equal(state.settings.join_chat_revision, 2);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_chat_opt_in_preserves_newer_settings_and_reports_failed_saves():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveBooleanSetting", "saveAdvancedSetting"],
        PRIORITY_SETUP + r"""
const box = document.getElementById('join-chat');
const error = document.getElementById('join-chat-error');
const settings = (value, revision) => ({games_to_watch: [], join_chat: value, join_chat_revision: revision});
updateSettingsUI({games_to_watch: []}, true);
assert.equal(box.disabled, true);
updateSettingsUI(settings(false, 0), true);
assert.equal(box.disabled, false);
assert.equal(box.checked, false);
state.translations.gui.settings.advanced_save_error = 'Retry <b>';
const writes = [];
let finish;
global.fetch = (url, options) => new Promise(resolve => {
    writes.push(JSON.parse(options.body));
    finish = (status, data) => resolve({ok: status === 200, json: async () => data});
});
(async () => {
    box.checked = true;
    const first = saveAdvancedSetting('join_chat');
    assert.equal(box.disabled, true);
    await saveAdvancedSetting('join_chat');
    finish(200, {success:true, settings:settings(true, 1)});
    await first;
    assert.deepEqual(writes, [{join_chat: true}]);
    assert.equal(box.checked, true);
    updateSettingsUI(settings(false, 0), true);
    updateSettingsUI(settings(false, 7));
    assert.equal(box.checked, true);
    box.checked = false;
    const second = saveAdvancedSetting('join_chat');
    updateSettingsUI(settings(true, 3), true);
    finish(200, {success:true, settings:settings(false, 2)});
    await second;
    assert.equal(box.checked, true);
    assert.equal(state.settings.join_chat_revision, 3);
    error.closest = selector => selector === 'details' ? {open:false} : null;
    for (const [status, data] of [[500, {}], [200, {success:false}], [200, {success:true,settings:{join_chat:false}}]]) {
        box.checked = false;
        const failed = saveAdvancedSetting('join_chat');
        finish(status, data);
        await failed;
        assert.equal(box.checked, true);
        assert.equal(error.hidden, false);
        assert.equal(error.textContent, 'Retry <b>');
        assert.deepEqual(toasts.at(-1), ['Retry <b>', 'error']);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )
