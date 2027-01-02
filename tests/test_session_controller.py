"""Verified installation, renewal, migration and logout without live credentials."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.auth.imported_session import ImportedSession, SessionTransport
from src.auth.server_renewal import SDKIssuer
from src.auth.server_seed import SDKCookie, ServerSeed
from src.auth.session_bundle import SessionBundle, SessionError
from src.auth.session_controller import SessionController
from src.config import ClientType
from tests.test_imported_session import bundle_data, catalog


def seed(now=1000, token="oauth-42", integrity="initial-integrity"):
    return ServerSeed(SessionBundle.from_dict(bundle_data(now, integrity, token), now=now),
                      SDKCookie("private-sdk-cookie", now + 86400))


@pytest.fixture
def controller(tmp_path):
    clock = [1000.0]
    transport = SessionTransport()

    async def request(method, url, *, headers, body=None):
        if method == "GET":
            return {"client_id": ClientType.WEB.CLIENT_ID, "user_id": headers["Authorization"].split("-")[-1]}
        return catalog()

    transport.request = AsyncMock(side_effect=request)
    session = ImportedSession(tmp_path / "imported-session.json", transport=transport, clock=lambda: clock[0])

    async def issue(previous, *, initial=False):
        clock[0] += 1
        data = previous.bundle.to_dict()
        data.update(captured_at=clock[0], expires_at=previous.bundle.expires_at + 60)
        data["headers"]["client-integrity"] = "new-integrity-" + str(clock[0])
        return ServerSeed(SessionBundle.from_dict(data, now=clock[0]), SDKCookie("rotated-sdk-cookie", previous.cookie.expires_at + 60))

    issuer = SimpleNamespace(issue=AsyncMock(side_effect=issue))
    return SessionController(session, issuer=issuer, clock=lambda: clock[0]), session, clock, issuer


@pytest.mark.asyncio
async def test_validates_original_and_issued_context_then_persists_redacted_status(controller):
    control, session, clock, issuer = controller
    result = await control.accept(seed(), authorized=lambda: True)
    assert result["state"] == "ready" and result["user_id"] == 42
    assert session._transport.request.await_count == 4
    issuer.issue.assert_awaited_once_with(seed(), initial=True)
    assert session.seed().cookie.value == "rotated-sdk-cookie"
    stored = json.loads(session.path.read_text())
    assert stored["version"] == 3 and stored["logged_out"] is False
    assert "helper_allowed" not in stored and "helper_receipt" not in stored
    for secret in ("oauth-42", "private-sdk-cookie", "rotated-sdk-cookie", "new-integrity"):
        assert secret not in json.dumps(control.status())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["identity", "catalog", "issuer", "storage"])
async def test_failure_preserves_previous_session(controller, monkeypatch, failure):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    before = session.path.read_bytes()
    if failure == "identity":
        session._transport.request.side_effect = [{"client_id": "wrong", "user_id": "42"}]
    elif failure == "catalog":
        session._transport.request.side_effect = [{"client_id": ClientType.WEB.CLIENT_ID, "user_id": "42"}, {}]
    elif failure == "issuer":
        issuer.issue.side_effect = SessionError("SDK_ISSUANCE")
    else:
        monkeypatch.setattr(session._file, "write", lambda state: (_ for _ in ()).throw(SessionError("FILE")))
    with pytest.raises(SessionError):
        await control.accept(seed(1100), authorized=lambda: True)
    assert session.path.read_bytes() == before
    assert session.status()["generation"] == 1


@pytest.mark.asyncio
async def test_independent_issued_account_must_match_capture(controller):
    control, session, clock, issuer = controller
    issuer.issue.return_value = seed(1001, token="oauth-17")
    issuer.issue.side_effect = None
    with pytest.raises(SessionError, match="ACCOUNT_MISMATCH"):
        await control.accept(seed(), authorized=lambda: True)
    assert not session.path.exists()


def test_default_issuer_uses_current_session_transport_proxy(controller):
    _, session, _, _ = controller
    proxy = ["http://session-proxy.test:8080"]
    session._transport.proxy = lambda: proxy[0]
    created = SessionController(session)
    assert created.issuer.proxy() == "http://session-proxy.test:8080"
    proxy[0] = "https://new-proxy.test:8443"
    assert created.issuer.proxy() == "https://new-proxy.test:8443"
    session._transport.proxy = None
    assert created.issuer.proxy() is None


@pytest.mark.asyncio
async def test_logout_clears_credentials_and_survives_legacy_cookie_deletion_failure(controller):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    with pytest.raises(OSError):
        await control.logout(AsyncMock(side_effect=OSError("private path")))
    restored = ImportedSession(session.path, transport=session._transport, clock=lambda: clock[0])
    assert restored.logged_out and restored.seed() is None
    assert restored.status()["user_id"] is None and restored.status()["generation"] == 0
    assert "oauth-42" not in session.path.read_text()
    await control.accept(seed(1100), authorized=lambda: True)
    assert session.logged_out is False


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["capture", "token"])
async def test_logout_invalidates_and_drains_cancellation_resistant_login(controller, method):
    control, session, clock, issuer = controller
    entered, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    actual = issuer.issue.side_effect

    async def issue(previous, *, initial=False):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleanup.set()
            await release.wait()
            return await actual(previous)

    issuer.issue.side_effect = issue
    if method == "token":
        issuer.bootstrap = AsyncMock(side_effect=lambda token: issue(seed()))
        # AsyncMock side effects must await the cancellation-resistant issuer.
        async def bootstrap(token):
            return await issue(seed())
        issuer.bootstrap.side_effect = bootstrap
    accepting = asyncio.create_task(control.accept_token("oauth-42", authorized=lambda: True)
                                     if method == "token" else control.accept(seed(), authorized=lambda: True))
    await entered.wait()
    logout = asyncio.create_task(control.logout(AsyncMock()))
    await cleanup.wait()
    assert not logout.done()
    release.set()
    await logout
    with pytest.raises(SessionError, match="STALE"):
        await accepting
    assert session.logged_out and session.seed() is None


@pytest.mark.asyncio
async def test_stop_drains_inflight_renewal(controller):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def issue(previous):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    issuer.issue.side_effect = issue
    task = asyncio.create_task(control.renew_once())
    await entered.wait()
    await control.stop()
    assert task.cancelled() and cleaned.is_set()
    assert session.status()["generation"] == 1


@pytest.mark.asyncio
async def test_renewal_rotates_same_account_context(controller):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    initial = session.seed()
    await control.renew_once()
    assert session.status()["generation"] == 2
    assert session.seed().bundle.captured_at > initial.bundle.captured_at
    assert session.seed().bundle.expires_at > initial.bundle.expires_at


@pytest.mark.asyncio
async def test_legacy_v2_migration_preserves_login_and_ignores_retired_gate(controller):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    saved = json.loads(session.path.read_text())
    saved.update(version=2, helper_allowed=False, helper_epoch=4, helper_receipt={})
    saved.pop("logged_out")
    session._file.write(saved)
    restored = ImportedSession(session.path, transport=session._transport, clock=lambda: clock[0])
    identity = await restored.authenticate(SimpleNamespace(import_pending=AsyncMock()))
    assert identity.user_id == 42 and restored.seed().cookie == session.seed().cookie
    await restored.logout()
    assert json.loads(session.path.read_text())["version"] == 3


@pytest.mark.asyncio
async def test_expired_sdk_seed_bootstraps_only_after_matching_oauth_identity(controller):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    clock[0] = session.seed().cookie.expires_at + 1
    issuer.bootstrap = AsyncMock(return_value=seed(clock[0], integrity="fresh-proof"))
    await control.renew_once()
    issuer.bootstrap.assert_awaited_once_with("oauth-42")
    assert issuer.issue.await_count == 1
    assert session.status()["state"] == "ready"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["identity", "catalog", "account", "revoked", "storage"])
async def test_token_bootstrap_never_installs_without_full_validation(controller, monkeypatch, failure):
    control, session, clock, issuer = controller
    issuer.bootstrap = AsyncMock(return_value=seed(integrity="fresh-proof"))
    allowed = [True]
    if failure == "identity":
        session._transport.request.side_effect = [{"client_id": "wrong"}]
    elif failure == "catalog":
        session._transport.request.side_effect = [
            {"client_id": ClientType.WEB.CLIENT_ID, "user_id": "42"},
            {"client_id": ClientType.WEB.CLIENT_ID, "user_id": "42"}, {},
        ]
    elif failure == "account":
        issuer.bootstrap.return_value = seed(token="oauth-17")
    elif failure == "revoked":
        async def bootstrap(token):
            allowed[0] = False
            return seed()
        issuer.bootstrap.side_effect = bootstrap
    else:
        monkeypatch.setattr(session._file, "write", lambda state: (_ for _ in ()).throw(SessionError("SAVE")))
    with pytest.raises(SessionError):
        await control.accept_token("oauth-42", authorized=lambda: allowed[0])
    assert not session.path.exists()
    assert session.seed() is None


@pytest.mark.asyncio
async def test_token_bootstrap_installs_verified_same_account(controller):
    control, session, clock, issuer = controller
    issuer.bootstrap = AsyncMock(return_value=seed(integrity="fresh-proof"))
    await control.accept_token("oauth-42", authorized=lambda: True)
    assert session.status()["state"] == "ready"
    assert session._transport.request.await_count == 3
    assert "oauth-42" not in json.dumps(control.status())


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['identity', 'issuer', 'account', 'catalog', 'storage'])
async def test_expired_seed_recovery_failure_preserves_previous_session(controller, monkeypatch, failure):
    control, session, clock, issuer = controller
    await control.accept(seed(), authorized=lambda: True)
    before = session.path.read_bytes()
    clock[0] = session.seed().cookie.expires_at + 1
    issuer.bootstrap = AsyncMock(return_value=seed(clock[0], integrity='fresh-proof'))
    if failure == 'identity':
        session._transport.request.side_effect = [{'client_id': 'wrong'}]
    elif failure == 'issuer':
        issuer.bootstrap.side_effect = SessionError('SDK_ISSUANCE')
    elif failure == 'account':
        issuer.bootstrap.return_value = seed(clock[0], token='oauth-17')
    elif failure == 'catalog':
        session._transport.request.side_effect = [
            {'client_id': ClientType.WEB.CLIENT_ID, 'user_id': '42'},
            {'client_id': ClientType.WEB.CLIENT_ID, 'user_id': '42'}, {},
        ]
    else:
        monkeypatch.setattr(session._file, 'write', lambda state: (_ for _ in ()).throw(SessionError('SAVE')))
    with pytest.raises(SessionError):
        await control.renew_once()
    assert session.path.read_bytes() == before and session.status()['generation'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("headless", [True, False])
@pytest.mark.parametrize("stage", ["captured_validation", "issued_validation", "renewal_validation"])
async def test_headless_fallback_labels_only_issued_integrity_rejection(controller, stage, headless):
    control, session, clock, issuer = controller
    if stage == "renewal_validation":
        await control.accept(seed(), authorized=lambda: True)
    issuer.headless_fallback = headless
    rejected = catalog()
    rejected[1] = {"errors": [{"message": "failed integrity check"}], "data": None}
    posts = []

    async def request(method, url, *, headers, body=None):
        if method == "GET":
            return {"client_id": ClientType.WEB.CLIENT_ID, "user_id": "42"}
        posts.append(url)
        # Accept login's captured catalog unless it is the target; renewal has only issued POSTs.
        captured = stage != "renewal_validation" and len(posts) == 1
        return rejected if captured == (stage == "captured_validation") else catalog()

    session._transport.request.side_effect = request
    with pytest.raises(SessionError) as failure:
        await (control.renew_once() if stage == "renewal_validation"
               else control.accept(seed(), authorized=lambda: True))
    diagnostic = failure.value.diagnostic
    assert (diagnostic.code, diagnostic.stage, diagnostic.operation) == ("CATALOG", stage, "Campaigns")
    expected = "headless_fallback" if headless and stage != "captured_validation" else "integrity"
    assert diagnostic.reason == expected


def logged_diagnostics(caplog):
    return [json.loads(record.getMessage().split("SESSION_DIAGNOSTIC ", 1)[1])
            for record in caplog.records if record.getMessage().startswith("SESSION_DIAGNOSTIC ")]


def socks_issuer(clock):
    # An unsupported proxy setting must fail before any browser launch, on every issuance path.
    return SDKIssuer(MagicMock(), clock=lambda: clock[0], proxy=lambda: "socks4://proxy.test:1080")


@pytest.mark.asyncio
async def test_rejected_proxy_reports_reason_at_renewal(controller, caplog):
    control, session, clock, _ = controller
    await control.accept(seed(), authorized=lambda: True)
    issuer = socks_issuer(clock)
    renewal = SessionController(session, issuer=issuer, clock=lambda: clock[0])

    with pytest.raises(SessionError) as failure:
        await renewal.renew_once()

    assert failure.value.code == "CONFIG"
    logged = logged_diagnostics(caplog)[-1]
    assert (logged["code"], logged["stage"], logged["reason"]) == ("CONFIG", "renewal_issuance", "proxy")
    issuer.browser.start.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("sign_in", ["token", "capture"])
async def test_rejected_proxy_reports_reason_at_sign_in(controller, caplog, sign_in):
    _, session, clock, _ = controller
    issuer = socks_issuer(clock)
    control = SessionController(session, issuer=issuer, clock=lambda: clock[0])

    with pytest.raises(SessionError) as failure:
        await (control.accept_token("oauth-42", authorized=lambda: True) if sign_in == "token"
               else control.accept(seed(), authorized=lambda: True))

    assert failure.value.code == "CONFIG"
    logged = logged_diagnostics(caplog)[-1]
    assert (logged["code"], logged["stage"], logged["reason"]) == ("CONFIG", "server_issuance", "proxy")
    issuer.browser.start.assert_not_called()
