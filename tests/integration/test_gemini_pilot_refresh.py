from __future__ import annotations

import asyncio
import json
from datetime import datetime

import pytest
from aiohttp import web
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core.audit.service import drain_audit_log_tasks
from app.db.models import (
    ApiKeyModelSourceAssignment,
    AuditLog,
    DashboardSettings,
    DashboardUser,
    ModelSourceModel,
    ProviderAccount,
)
from app.db.session import SessionLocal
from app.gemini_pilot import build_pilot_app
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources import gemini_transport
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_catalog_recovery import _row
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import _SECOND, _stored
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _PROJECT, _SUBJECT
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _BASE, _ORIGIN, _session
from tests.integration.test_gemini_pilot_access import _catalog, _grant
from tests.integration.test_gemini_pilot_access import ready as ready
from tests.integration.test_gemini_pilot_source import _PUBLIC
from tests.integration.test_gemini_pilot_source import enrolled as enrolled
from tests.integration.test_gemini_transport import _METADATA, _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_REFRESH = _BASE + "/catalog/refresh"


async def _target(client):
    row = await _row(client, "?provider=gemini")
    return {"accountKey": row["accountKey"], "ref": row["geminiSetup"]["refreshRef"], "confirmed": True}


async def _check(client, *, count=1):
    payload = await _target(client)
    response = await client.post(_REFRESH, json=payload)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert response.json() == {"status": "checked", "permittedModels": count}
    return payload


async def test_manual_check_replaces_only_the_selected_inventory(ready, monkeypatch):
    client, _, key, body = ready
    await _grant(client, body)
    await _catalog(client, key, visible=True)
    calls = []

    async def upstream(request):
        assert request.method == "GET" and request.path == "/v1/models"
        assert request.headers["x-goog-user-project"] == _PROJECT and not await request.read()
        calls.append(request.query.get("pageToken"))
        if len(calls) == 1:
            return web.json_response({"models": [_SECOND], "nextPageToken": "private-page"})
        return web.json_response(
            {"models": [_METADATA] if len(calls) in (2, 5) else [_SECOND] if len(calls) == 3 else []}
        )

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        before = await _stored()
        sent = await _check(client)
        assert (await client.post(_REFRESH, json=sent)).status_code == 409
        await _catalog(client, key, visible=True)
        assert (await _row(client))["geminiSetup"]["models"] == [_PUBLIC]
        assert calls == [None, "private-page"]
        await _check(client, count=0)
        assert (await _row(client))["geminiSetup"]["status"] == "not_synced"
        await _catalog(client, key)
        await _check(client, count=0)
        async with SessionLocal() as db:
            assert await confirmed_provider_models(db, ProviderKey.GEMINI) == set()
        await _check(client)
        assert (await _row(client))["geminiSetup"]["models"] == [_PUBLIC]
        await _catalog(client, key)
        assert len(calls) == 5
    after = await _stored()
    assert before[0] == after[0] and before[3] == after[3]
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        assert await db.scalar(select(ApiKeyModelSourceAssignment)) is None
        assert (await db.scalars(select(ModelSourceModel.model))).all() == [_PUBLIC]
        audits = (await db.scalars(select(AuditLog).where(AuditLog.action == "gemini_catalog_refreshed"))).all()
        assert len(audits) == 4
        for record in audits:
            assert record.details is not None
            assert set(json.loads(record.details)) == {"provider", "permittedModels"}
            assert all(
                value not in record.details
                for value in (sent["ref"], sent["accountKey"], _PROJECT, _SUBJECT, "private-page")
            )


async def test_refresh_requires_explicit_pilot_session_and_selection(ready, async_client):
    client, path, _, _ = ready
    payload = await _target(client)
    before = await _stored()
    assert (await async_client.post(_REFRESH, json=payload)).status_code in (404, 405)
    for value in (None, False, 1, "true"):
        assert (await client.post(_REFRESH, json=payload | {"confirmed": value})).status_code == 422
    for extra in ({"model": _NATIVE}, {"project": _PROJECT}, {"accountKey": "manual"}):
        assert (await client.post(_REFRESH, json=payload | extra)).status_code == 422
    for base in ("http://metis.example.org", "https://different.example.org"):
        assert (await client.post(base + _REFRESH, json=payload)).status_code == 403
    cookie = client.cookies.get(DASHBOARD_SESSION_COOKIE)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    assert (await client.post(_REFRESH, json=payload)).status_code == 409
    client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    other = build_pilot_app(path)
    try:
        async with AsyncClient(transport=ASGITransport(app=other), base_url=_ORIGIN) as reopened:
            reopened.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
            assert (await reopened.post(_REFRESH, json=payload)).status_code == 409
    finally:
        other.state.gemini_pilot.close()
    assert before == await _stored()


@pytest.mark.parametrize(
    "change", ["expired", "unknown", "pause", "reauth", "credential", "subject", "project", "permit", "route"]
)
async def test_changed_selection_is_refused_before_contact(ready, change):
    client, path, _, _ = ready
    payload = await _target(client)
    if change == "permit":
        path.unlink()
    else:
        async with SessionLocal() as db, db.begin():
            await db.execute(
                {
                    "expired": update(ProviderAccount).values(access_expires_at=datetime(2000, 1, 1)),
                    "unknown": update(ProviderAccount).values(access_expires_at=None),
                    "pause": update(ProviderAccount).values(state="paused"),
                    "reauth": update(ProviderAccount).values(state="reauth_required"),
                    "credential": update(ProviderAccount).values(access_token_encrypted=b"different-grant"),
                    "subject": update(ProviderAccount).values(identity_subject=_SUBJECT.lower()),
                    "project": update(ProviderAccount).values(provider_project_id="different-project"),
                    "route": update(DashboardSettings).values(upstream_proxy_routing_enabled=True),
                }[change]
            )
    before = await _stored()
    result = await client.post(_REFRESH, json=payload)
    assert result.status_code == 409
    assert all(value not in result.text for value in (_SUBJECT, _PROJECT, payload["accountKey"], payload["ref"]))
    assert before == await _stored()
    if change in ("unknown", "expired", "pause", "reauth", "project", "subject", "permit"):
        assert "refreshRef" not in (await _row(client)).get("geminiSetup", {})


@pytest.mark.parametrize(
    "code,reason",
    [
        (401, "gemini_grant_rejected"),
        (403, "gemini_project_denied"),
        (429, "gemini_rate_limited"),
        (503, "gemini_catalog_unavailable"),
    ],
)
async def test_check_denial_is_safe_and_current(ready, monkeypatch, code, reason):
    client, _, key, body = ready
    await _grant(client, body)
    calls = []

    async def upstream(request):
        calls.append(request.method)
        if len(calls) == 1:
            return web.json_response({"error": {"code": code, "message": "private-marker"}}, status=code)
        return web.json_response({"models": [_METADATA]})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        result = await client.post(_REFRESH, json=await _target(client))
        assert result.status_code == 409 and result.json()["error"]["code"] == reason
        assert all(v not in result.text for v in ("private-marker", _SUBJECT, _PROJECT))
        row = await _row(client)
        setup = row["geminiSetup"]
        assert setup["status"] == {401: "grant_rejected", 403: "project_denied"}.get(code, "configured")
        await _catalog(client, key, visible=code in (429, 503))
        if code == 401:
            assert "refreshRef" not in setup and calls == ["GET"]
            return
        await _check(client)
        assert (await _row(client))["geminiSetup"]["status"] == "configured" and calls == ["GET", "GET"]
        await _catalog(client, key, visible=code != 403)


@pytest.mark.parametrize("when", ["next_page", "publish", "denial"])
@pytest.mark.parametrize("change", ["permit", "admin", "route", "pause", "expiry"])
async def test_inflight_change_stops_refresh(ready, monkeypatch, when, change):
    client, path, _, _ = ready
    payload = await _target(client)
    before = await _stored()
    calls = []

    async def upstream(request):
        calls.append(request.method)
        if change == "permit":
            path.unlink()
        else:
            async with SessionLocal() as db, db.begin():
                await db.execute(
                    {
                        "admin": update(DashboardUser).values(session_generation=1),
                        "route": update(DashboardSettings).values(upstream_proxy_routing_enabled=True),
                        "pause": update(ProviderAccount).values(state="paused"),
                        "expiry": update(ProviderAccount).values(access_expires_at=None),
                    }[change]
                )
        if when == "denial":
            return web.Response(status=401)
        extra = {"nextPageToken": "private-page"} if when == "next_page" else {}
        return web.json_response({"models": [_SECOND], **extra})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        response = await client.post(_REFRESH, json=payload)
    assert response.status_code in (403, 409) and calls == ["GET"]
    assert response.json()["error"]["code"] != "gemini_grant_rejected"
    after = await _stored()
    assert after[1] == before[1] and after[2][0].last_success_at == before[2][0].last_success_at
    assert after[0][0].state == ("paused" if change == "pause" else "active")


@pytest.mark.parametrize("code", [200, 401, 403])
async def test_permit_revoked_inside_publication_rolls_back(ready, monkeypatch, code):
    from app.modules.account_providers.catalog_repository import ProviderCatalogRepository

    client, path, _, _ = ready
    before = await _stored()
    finish = ProviderCatalogRepository.finish

    async def revoke(repo, attempt, status, models=None):
        applied = await finish(repo, attempt, status, models)
        if applied and status in ("configured", "reauth_required", "project_denied"):
            path.unlink()
        return applied

    async def upstream(request):
        return web.json_response({"models": [_SECOND]}, status=code)

    monkeypatch.setattr(ProviderCatalogRepository, "finish", revoke)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream)}/models")
        response = await client.post(_REFRESH, json=await _target(client))
    assert response.status_code == 409 and not path.exists()
    after = await _stored()
    assert after[0] == before[0] and after[1] == before[1]
    assert after[2][0].status == "superseded"
    assert after[2][0].grant_refreshed_at == before[2][0].grant_refreshed_at
    assert after[2][0].last_success_at == before[2][0].last_success_at


@pytest.mark.parametrize("cancel", [False, True])
async def test_concurrent_check_and_cancel_release_claim(ready, monkeypatch, cancel):
    client, _, _, _ = ready
    payload = await _target(client)
    entered, go = asyncio.Event(), asyncio.Event()
    calls = []

    async def upstream(request):
        calls.append(request.method)
        entered.set()
        await go.wait()
        return web.json_response({"models": [_METADATA]})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(upstream, shutdown_timeout=1)}/models")
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            checking = group.create_task(client.post(_REFRESH, json=payload))
            try:
                await entered.wait()
                other = await client.post(_REFRESH, json=payload)
                assert other.status_code == 409 and len(calls) == 1
                if cancel:
                    checking.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await checking
            finally:
                go.set()
        if not cancel:
            assert checking.result().status_code == 200
        await _check(client)
        assert len(calls) == 2
