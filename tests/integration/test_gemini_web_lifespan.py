from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

import app.main as main
from app.core import shutdown
from app.db.models import GeminiWebProfile
from app.db.session import SessionLocal
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from tests.integration.test_gemini_web_sessions import _COMPANY, _SCOPE, Client, Owner, _address, _request, image

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _workers():
    return {t for t in asyncio.all_tasks() if t.get_name().startswith("gemini-web-") and not t.done()}


@pytest.fixture
async def configured(app_instance, monkeypatch):
    from app.modules.proxy.gemini_web_lifespan import GeminiWebPolicy

    monkeypatch.setattr(main, "ensure_auto_bootstrap_token", AsyncMock(return_value=None))
    async with SessionLocal() as db, db.begin():
        for n in (17, 18):
            db.add(GeminiWebProfile(company_id=_COMPANY, number=n, email=_address(n)))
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
    assert app.state.gemini_web_sessions is None
    assert set(app.openapi()["paths"]) == set(app_instance.openapi()["paths"])
    yield app, owner
    await owner.scheduler.drain()
    assert app.state.gemini_web_sessions is None
    assert not owner.scheduler.owned_tasks and not owner.scheduler.pending_timers and not _workers()


async def _attach(sessions, owner, client, n=17):
    owner.issue(client, n)
    generation = await sessions.attach(client, profile_number=n, company_id=_COMPANY)
    return replace(_SCOPE, profile_number=n, generation=generation)


async def test_default_worker_has_no_sessions_or_sweep(app_instance, monkeypatch):
    monkeypatch.setattr(main, "ensure_auto_bootstrap_token", AsyncMock(return_value=None))
    async with app_instance.router.lifespan_context(app_instance):
        assert app_instance.state.gemini_web_sessions is None and not _workers()


async def test_enabled_lifespan_serves_only_authorized_turns_and_starts_fresh(configured):
    app, owner = configured
    c = Client()
    async with app.router.lifespan_context(app):
        sessions = app.state.gemini_web_sessions
        assert len(_workers()) == 1 and not owner.calls
        with pytest.raises(ModelSourceForwardingError):
            await sessions.attach(c, profile_number=17, company_id=_COMPANY)
        scope = await _attach(sessions, owner, c)
        reply = await sessions.respond(scope, _request("one", stream=False))
        assert reply.payload["output"][0]["content"][0]["text"] == "first"
        result = await sessions.image(scope, image(False, False))
        assert result.output_format == "png" and owner.confirmed == [(scope, "generation")]
        owner.allow = False
        with pytest.raises(ModelSourceForwardingError) as denied:
            await sessions.image(scope, image(False, False))
        assert denied.value.status_code == 403 and len(c.chats) == 2
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http:
            assert (await http.get("/health")).json()["status"] == "ok"
            assert (await http.post("/api/provider-accounts/gemini/auth/start")).status_code in (404, 405)
    assert c.shutdowns == 1 and not _workers()
    owner.allow = True
    async with app.router.lifespan_context(app):
        current = app.state.gemini_web_sessions
        assert current is not sessions and len(_workers()) == 1
        replacement = Client()
        fresh = await _attach(current, owner, replacement)
        assert fresh.generation != scope.generation
        for registry in (current, sessions):
            with pytest.raises(ModelSourceForwardingError):
                await registry.respond(scope, _request("old", stream=False))
        assert not replacement.chats
    assert replacement.shutdowns == 1


async def test_withdrawal_is_swept_while_idle_without_touching_a_healthy_client(configured):
    app, owner = configured
    stale, healthy = Client(), Client()
    async with app.router.lifespan_context(app):
        sessions = app.state.gemini_web_sessions
        await _attach(sessions, owner, stale)
        scope = await _attach(sessions, owner, healthy, 18)
        owner.grants.pop(stale)
        await owner.scheduler.advance(61)
        assert stale.shutdowns == 1 and healthy.shutdowns == 0 and not owner.calls
        reply = await sessions.respond(scope, _request("one", stream=False))
        assert reply.payload["status"] == "completed"
    assert stale.shutdowns == healthy.shutdowns == 1


async def test_drain_refuses_admission_then_recovers_without_retiring_grants(configured, monkeypatch):
    app, owner = configured
    async with app.router.lifespan_context(app):
        sessions = app.state.gemini_web_sessions
        c, other = Client(), Client()
        scope = await _attach(sessions, owner, c)
        owner.issue(other, 18)
        verify = sessions._verify_inventory

        async def drain(binding):
            await verify(binding)
            shutdown.set_draining()

        with monkeypatch.context() as patch:
            patch.setattr(sessions, "_verify_inventory", drain)
            with pytest.raises(ModelSourceForwardingError):
                await sessions.attach(other, profile_number=18, company_id=_COMPANY)
            assert shutdown.is_draining() and not other.shutdowns
        with pytest.raises(ModelSourceForwardingError):
            await sessions.image(scope, image(False, False))
        await owner.scheduler.advance(61)
        assert not c.chats and not c.shutdowns
        assert shutdown.stop_drain()
        await sessions.attach(other, profile_number=18, company_id=_COMPANY)
        await sessions.respond(scope, _request("one", stream=False))
    assert c.shutdowns == other.shutdowns == 1


async def test_drain_finishes_admitted_stream_before_closing_its_client(configured):
    app, owner = configured
    client = Client()
    started, release = asyncio.Event(), asyncio.Event()

    async def write(frame: bytes) -> None:
        await client.write(frame)
        if client.events[-1]["type"] == "response.output_text.delta":
            started.set()
            await release.wait()

    @app.post("/test-admitted-turn")
    async def turn():
        reply = await sessions.respond(scope, _request("one"), send=write)
        return reply.payload

    cm = app.router.lifespan_context(app)
    await cm.__aenter__()
    sessions = app.state.gemini_web_sessions
    stop = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http:
        request = None
        try:
            scope = await _attach(sessions, owner, client)
            request = asyncio.create_task(http.post("/test-admitted-turn"))
            async with asyncio.timeout(3):
                await started.wait()
            assert shutdown.get_in_flight() == 1
            stop = asyncio.create_task(cm.__aexit__(None, None, None))
            async with asyncio.timeout(3):
                while not shutdown.is_shutdown_committed():
                    await asyncio.sleep(0)
            assert app.state.gemini_web_sessions is None and not client.shutdowns
            assert (await http.post("/test-admitted-turn")).status_code == 503
            with pytest.raises(ModelSourceForwardingError):
                await sessions.image(scope, image(False, False))
            assert len(client.chats) == 1 and not stop.done()
        finally:
            release.set()
            if request is not None:
                await asyncio.gather(request, return_exceptions=True)
            if stop is None:
                await cm.__aexit__(None, None, None)
            else:
                await stop
    assert request is not None
    response = request.result()
    assert response.status_code == 200 and response.json() == client.events[-1]["response"]
    assert response.json()["output"][0]["content"][0]["text"] == "first"
    assert client.events[-1]["type"] == "response.completed" and client.closed == client.shutdowns == 1


async def test_exit_waits_for_a_pending_inventory_handoff_without_owning_the_client(configured, monkeypatch):
    app, owner = configured
    ready, release = asyncio.Event(), asyncio.Event()
    c = Client()

    async def hold(binding):
        ready.set()
        await release.wait()

    cm = app.router.lifespan_context(app)
    await cm.__aenter__()
    sessions = app.state.gemini_web_sessions
    monkeypatch.setattr(sessions, "_verify_inventory", hold)
    task = asyncio.create_task(_attach(sessions, owner, c))
    stop = None
    try:
        async with asyncio.timeout(3):
            await ready.wait()
        stop = asyncio.create_task(cm.__aexit__(None, None, None))
        async with asyncio.timeout(3):
            while app.state.gemini_web_sessions is not None:
                await asyncio.sleep(0)
        await owner.scheduler.drain()
        assert not stop.done()
        with pytest.raises(ModelSourceForwardingError):
            await sessions.attach(c, profile_number=17, company_id=_COMPANY)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        if stop is None:
            await cm.__aexit__(None, None, None)
        else:
            await stop
    assert isinstance(task.exception(), ModelSourceForwardingError) and not c.shutdowns


async def test_exit_during_a_sweep_joins_one_close_and_preserves_cancellation(configured):
    app, owner = configured
    c = Client()
    c.resume_close.clear()
    cm = app.router.lifespan_context(app)
    await cm.__aenter__()
    sessions = app.state.gemini_web_sessions
    await _attach(sessions, owner, c)
    owner.grants.pop(c)
    await owner.scheduler.advance(61)
    assert c.shutdown_started.is_set() and c.shutdowns == 1
    stop = asyncio.create_task(cm.__aexit__(None, None, None))
    try:
        async with asyncio.timeout(3):
            while app.state.gemini_web_sessions is not None:
                await asyncio.sleep(0)
        stop.cancel()
        await owner.scheduler.drain()
        assert not stop.done() and c.shutdowns == 1
    finally:
        c.resume_close.set()
        await asyncio.gather(stop, return_exceptions=True)
    assert stop.cancelled() and c.shutdowns == 1


@pytest.mark.parametrize("stall", [False, True])
async def test_failed_or_late_close_allows_db_disposal_but_not_clean_marker(configured, monkeypatch, caplog, stall):
    app, owner = configured
    c = Client()
    c.close_fails = True
    if stall:
        c.resume_close.clear()
    events = []
    close_db = main.close_db

    async def observe_db_close():
        events.append("dispose")
        return await close_db()

    monkeypatch.setattr(main, "close_db", observe_db_close)
    monkeypatch.setattr(main, "mark_sqlite_shutdown_clean", lambda: events.append("clean"))
    try:
        with pytest.raises(ValueError, match="test exit"):
            async with app.router.lifespan_context(app):
                await _attach(app.state.gemini_web_sessions, owner, c)
                if stall:
                    monkeypatch.setattr(shutdown, "remaining_drain_timeout_seconds", lambda: 0.0)
                raise ValueError("test exit")
        assert events == ["dispose"] and c.shutdowns == 1
        pending = {t for t in shutdown.pending_http_client_closes() if t.get_name() == "gemini-web-shutdown"}
        assert len(pending) == int(stall)
    finally:
        c.resume_close.set()
        await owner.scheduler.drain()
    assert not shutdown.pending_http_client_closes() and "private-close" not in caplog.text
    assert "Gemini Web" in caplog.text and c.shutdowns == 1
