from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

import app.main as main
from app.core.auth.dashboard_access import Permission
from app.db.models import GeminiWebProfile
from app.db.session import SessionLocal
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.proxy.gemini_web_lifespan import GeminiWebPolicy
from tests.integration.test_dashboard_permission_gates import (
    _assert_permission_required,
    _principal_without,
    _use_principal,
)
from tests.integration.test_gemini_web_import import _COMPANY, _URL, _args, _document, _invoke, _session, _snapshot
from tests.integration.test_gemini_web_import import ready as _ready
from tests.integration.test_gemini_web_sessions import _SCOPE, Client, Owner, _request

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ready = _ready
_SNAPSHOT = f"{_URL}?includeSessions=true"


@pytest.fixture
async def imported(ready, tmp_path, capsys):
    source = tmp_path / "fixture.json"
    source.write_bytes(_document(52))
    args = _args(source)
    preview = _invoke(capsys, *args)
    _invoke(capsys, *args, "--apply", preview["digest"])
    source.unlink()


@pytest.fixture
async def inventory(imported, monkeypatch):
    monkeypatch.setattr(main, "init_db", AsyncMock(return_value=None))
    monkeypatch.setattr(main, "ensure_auto_bootstrap_token", AsyncMock(return_value=None))
    owner = Owner()
    app = main.create_app(
        gemini_web=GeminiWebPolicy(
            resolve_grant=owner.grants.get,
            authorize=owner.authorize,
            confirm_unmetered=owner.confirm,
            clock=owner.clock,
            scheduler=owner.scheduler,
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http,
    ):
        http.cookies.set(DASHBOARD_SESSION_COOKIE, _session("admin"))
        owner.sessions = app.state.gemini_web_sessions
        yield owner, http
    await owner.scheduler.drain()
    assert not owner.scheduler.owned_tasks and not owner.scheduler.pending_timers


async def _bind(owner, n=17):
    c = Client()
    owner.issue(c, n, company=_COMPANY, email=f"member.{n}+web@example.org")
    generation = await owner.sessions.attach(c, profile_number=n, company_id=_COMPANY)
    return c, replace(_SCOPE, profile_number=n, generation=generation)


async def _states(http):
    response = await http.get(_SNAPSHOT)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    data = response.json()
    assert set(data) == {"profiles", "sessionsEnabled"} and data["sessionsEnabled"] is True
    assert _COMPANY not in response.text and "private-" not in response.text
    rows = data["profiles"]
    assert [r["number"] for r in rows] == list(range(1, 53))
    assert all(set(r) == {"number", "email", "status", "importedAt"} for r in rows)
    return {r["number"]: r["status"] for r in rows}


async def test_snapshot_is_opt_in_authorized_and_distinguishes_disabled(imported):
    async with AsyncClient(transport=ASGITransport(app=main.create_app()), base_url="https://testserver") as http:
        assert (await http.get(_SNAPSHOT)).status_code in (401, 403)
        http.cookies.set(DASHBOARD_SESSION_COOKIE, _session("operator"))
        assert (await http.get(_SNAPSHOT)).status_code == 403
        http.cookies.set(DASHBOARD_SESSION_COOKIE, _session("admin"))
        old = (await http.get(_URL)).json()
        assert set(old) == {"profiles"} and {r["status"] for r in old["profiles"]} == {"unverified"}
        assert (await http.get(_SNAPSHOT)).json() == {**old, "sessionsEnabled": False}


@pytest.mark.parametrize("permission", [Permission.ACCOUNTS_READ, Permission.CONVERSATIONS_READ])
async def test_admin_snapshot_requires_both_read_permissions(imported, monkeypatch, permission):
    app = main.create_app()
    principal = replace(_principal_without(permission, Permission.ACCOUNTS_EXPORT), user_id="admin", role_slug="admin")
    _use_principal(app, monkeypatch, principal)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http:
        for path in (_URL, _SNAPSHOT):
            response = await http.get(path)
            _assert_permission_required(response, permission)
            assert "@example.org" not in response.text and "profiles" not in response.json()


async def test_admin_sees_attached_busy_and_withdrawn_profiles_without_side_effects(inventory):
    owner, http = inventory
    before = await _snapshot()
    c, scope = await _bind(owner)
    assert {r["status"] for r in (await http.get(_URL)).json()["profiles"]} == {"unverified"}
    expected = {n: "missing" for n in range(1, 53)}
    expected[17] = "idle"
    assert await _states(http) == expected
    assert not owner.calls and not c.chats and not c.shutdowns
    c.wait_read = asyncio.Event()
    turn = asyncio.create_task(owner.sessions.respond(scope, _request("one", stream=False)))
    try:
        async with asyncio.timeout(3):
            await c.wait_read.wait()
        expected[17] = "busy"
        assert await _states(http) == expected
        grant = owner.grants.pop(c)
        expected[17] = "unconfirmed"
        assert await _states(http) == expected
        owner.grants[c] = grant
        expected[17] = "busy"
        assert await _states(http) == expected
        assert not turn.done() and not c.shutdowns
    finally:
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
    assert turn.cancelled()
    c.wait_read = None
    assert (await owner.sessions.respond(scope, _request("new", stream=False))).payload["status"] == "completed"
    owner.clock.epoch_value += 300
    assert (await _states(http))[17] == "expired"
    await owner.sessions.sweep_expired()
    assert (await _states(http))[17] == "missing" and c.shutdowns == 1
    assert await _snapshot() == before


@pytest.mark.parametrize("reason", ["email", "organization", "transport", "driver", "issuer", "replaced"])
async def test_snapshot_never_claims_an_unconfirmed_owner(inventory, reason, monkeypatch, caplog):
    owner, http = inventory
    c, _ = await _bind(owner)
    await _bind(owner, 18)
    if reason in ("email", "organization"):
        fields = {"email": "other@example.org"} if reason == "email" else {"company_id": "other"}
        async with SessionLocal() as db, db.begin():
            await db.execute(update(GeminiWebProfile).where(GeminiWebProfile.number == 17).values(**fields))
    elif reason == "transport":
        c.client = object()
    elif reason == "driver":
        c.account_status.name = "UNAUTHENTICATED"
    elif reason == "replaced":
        owner.grants[c] = replace(owner.grants[c])
    else:

        def fail(client):
            if client is c:
                raise RuntimeError("private-issuer")
            return owner.grants.get(client)

        monkeypatch.setattr(owner.sessions, "_resolve_grant", fail)
    states = await _states(http)
    assert states[17] == "unconfirmed" and states[18] == "idle"
    assert "private-issuer" not in caplog.text and not owner.calls and not c.shutdowns


async def test_snapshot_reports_closing_and_failed_cleanup(inventory):
    owner, http = inventory
    c, scope = await _bind(owner)
    c.close_fails = True
    c.resume_close.clear()
    task = asyncio.create_task(owner.sessions.retire(17, scope.generation))
    try:
        async with asyncio.timeout(3):
            await c.shutdown_started.wait()
        assert (await _states(http))[17] == "closing"
    finally:
        c.resume_close.set()
        await asyncio.gather(task, return_exceptions=True)
    assert isinstance(task.exception(), ModelSourceForwardingError)
    assert (await _states(http))[17] == "cleanup_failed" and c.shutdowns == 1
