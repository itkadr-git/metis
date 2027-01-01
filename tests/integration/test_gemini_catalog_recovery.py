from __future__ import annotations

import json
from datetime import datetime

import pytest
from aiohttp import web
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.core.crypto import TokenEncryptor
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.gemini_pilot import build_pilot_app
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources import gemini_transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_catalog import sync_gemini_catalog
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _PROJECT, _SUBJECT
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _ORIGIN, _ROOT, _session
from tests.integration.test_gemini_pilot_access import _catalog, _grant
from tests.integration.test_gemini_pilot_access import ready as ready
from tests.integration.test_gemini_pilot_reconnect import _RENEW, _begin, _callback
from tests.integration.test_gemini_pilot_source import _PUBLIC
from tests.integration.test_gemini_pilot_source import enrolled as enrolled
from tests.integration.test_gemini_transport import _METADATA, _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _row(client, suffix=""):
    response = await client.get(_ROOT + suffix)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert all(value not in response.text for value in ("private-marker", _PROJECT, _SUBJECT))
    (row,) = response.json()["accounts"]
    return row


@pytest.fixture
async def owner(ready):
    async with SessionLocal() as db:
        row = await db.get(ProviderAccount, ("gemini", ready[3]["accountKey"]))
        assert row is not None
        return ServingOwner.from_grant(
            row.provider_key,
            row.account_key,
            row.last_refresh,
            row.access_token_encrypted,
            row.provider_project_id,
            identity_subject=row.identity_subject,
        )


async def _sync(owner):
    async def approval(candidate):
        assert candidate == owner
        return _PROJECT

    return await sync_gemini_catalog(
        owner,
        pool=ProviderServingPool(SessionLocal, TokenEncryptor()),
        session_factory=SessionLocal,
        resolve_approved_project=approval,
        route=None,
        allow_direct_egress=True,
    )


@pytest.mark.parametrize("code,embedded", [(403, False), (403, True), (401, False), (401, True), (503, False)])
async def test_catalog_refusal_and_recovery(ready, owner, monkeypatch, code, embedded):
    client, _, key, body = ready
    await _grant(client, body)
    await _catalog(client, key, visible=True)
    calls = []

    async def upstream(request):
        assert request.method == "GET" and request.path == "/v1/models"
        assert request.headers["x-goog-user-project"] == _PROJECT
        calls.append(request.method)
        if len(calls) == 1:
            return web.json_response(
                {"error": {"code": code, "message": "private-marker"}}, status=200 if embedded else code
            )
        return web.json_response({"models": [_METADATA]})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        with pytest.raises(ModelSourceForwardingError):
            await _sync(owner)
        for suffix in ("", "?provider=gemini"):
            row = await _row(client, suffix)
            setup = row["geminiSetup"]
            assert setup["status"] == {403: "project_denied", 401: "grant_rejected", 503: "configured"}[code]
            assert setup["models"] == ([_PUBLIC] if code == 503 else [])
            assert "canReconnect" not in setup and row["accountKey"] == owner.account_key
            assert row["state"] == ("reauth_required" if code == 401 else "active")
        await _catalog(client, key, visible=code == 503)
        assert calls == ["GET"]
        if code == 401:
            with pytest.raises(ModelSourceForwardingError):
                await _sync(owner)
            assert calls == ["GET"]
            return
        assert await _sync(owner) == (_NATIVE,)
        assert (await _row(client))["geminiSetup"]["status"] == "configured"
        await _catalog(client, key, visible=code == 503)
        if code == 403:
            await _grant(client, body)
            await _catalog(client, key, visible=True)
        assert calls == ["GET", "GET"]


@pytest.mark.parametrize("code", [401, 403])
async def test_only_rejected_authorization_allows_permitted_renewal(configured, catalog, google, idp, code):
    from tests.integration.test_gemini_enrollment import _enroll

    _, path, data = configured
    current = await _enroll()
    path.write_text(json.dumps(data | {"allowReconnect": True}))
    app = build_pilot_app(path)
    pages, handlers = catalog
    accepted = handlers[0]

    async def denied(request):
        return web.Response(status=code)

    handlers[0] = denied
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as client:
            client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
            with pytest.raises(ModelSourceForwardingError):
                await _sync(current.owner)
            row = await _row(client)
            target = {k: row[k] for k in ("accountKey", "lastRefresh")}
            assert len(pages) == 2 and not google[0]
            handlers[0] = accepted
            if code == 403:
                assert "canReconnect" not in row["geminiSetup"]
                assert (await client.post(_RENEW + "/projects", json=target)).status_code == 409
                assert not google[0]
                return
            assert row["geminiSetup"]["canReconnect"] is True
            claim, params = await _begin(client, target)
            result = await _callback(client, claim, params, google, idp)
            assert result.status_code == 200 and result.json()["status"] == "reconnected"
            final = await _row(client)
            assert final["accountKey"] == target["accountKey"] and final["state"] == "active"
            assert final["geminiSetup"]["status"] == "not_configured" and len(pages) == 3
    finally:
        app.state.gemini_pilot.close()


@pytest.mark.parametrize("change", ["pause", "newer", "subject", "credential", "project", "approval"])
async def test_superseded_rejection_cannot_disable_a_current_account(ready, owner, monkeypatch, change):
    client, _, key, body = ready
    await _grant(client, body)
    started = False
    approved = True

    async def upstream(request):
        nonlocal started, approved
        if started:
            return web.json_response({"models": [_METADATA]})
        started = True
        if change == "newer":
            assert await _sync(owner) == (_NATIVE,)
        elif change == "approval":
            approved = False
        else:
            values = {
                "pause": {"state": "paused"},
                "subject": {"identity_subject": "another"},
                "credential": {"access_token_encrypted": b"replacement"},
                "project": {"provider_project_id": "new-project"},
            }
            async with SessionLocal() as db, db.begin():
                await db.execute(update(ProviderAccount).values(**values[change]))
        return web.Response(status=401)

    async def approval(candidate):
        return _PROJECT if approved else None

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        with pytest.raises(ModelSourceForwardingError):
            await sync_gemini_catalog(
                owner,
                pool=ProviderServingPool(SessionLocal, TokenEncryptor()),
                session_factory=SessionLocal,
                resolve_approved_project=approval,
                route=None,
                allow_direct_egress=True,
            )
    assert started
    row = await _row(client)
    assert row["state"] == ("paused" if change == "pause" else "active")
    if change == "newer":
        assert row["geminiSetup"]["status"] == "configured"
        await _catalog(client, key, visible=True)
    if change == "pause":
        assert row["geminiSetup"]["status"] == "account_inactive"


async def test_local_validation_failure_cannot_trigger_a_remote_rejection(ready, owner, monkeypatch):
    from app.modules.model_sources.gemini_projection import gemini_rejection

    async def invalid(**kwargs):
        raise gemini_transport.gemini_error(gemini_rejection(401))

    monkeypatch.setattr("app.modules.model_sources.gemini_catalog.fetch_gemini_models", invalid)
    with pytest.raises(ModelSourceForwardingError):
        await _sync(owner)
    row = await _row(ready[0])
    assert row["state"] == "active"
    assert row["geminiSetup"]["status"] == "not_synced" and not row["geminiSetup"]["models"]


@pytest.mark.parametrize("reason", ["reauth_required", "project_denied"])
async def test_old_refusal_does_not_describe_a_newer_grant(ready, reason):
    from app.db.models import ProviderAccountModelSync

    async with SessionLocal() as db, db.begin():
        await db.execute(
            update(ProviderAccountModelSync).values(
                status=reason,
                attempted_at=datetime(2000, 1, 1),
                grant_refreshed_at=None,
            )
        )
    assert (await _row(ready[0]))["geminiSetup"]["status"] == "not_synced"
