from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

import pytest
from aiohttp import web
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.core.audit.service import drain_audit_log_tasks
from app.db.models import ApiKeyModelSourceAssignment, AuditLog, ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.gemini_pilot import build_pilot_app
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources.gemini_mapping import gemini_source_id
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import _enroll, _stored
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _CALLBACK, _CODE, _PROJECT, _SUBJECT, _tokens
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _BASE, _ORIGIN, _ROOT, _choices, _session, _start
from tests.integration.test_gemini_transport import _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_RENEW = _BASE + "/reconnect"
_EXPIRED = datetime(2000, 1, 1)


async def _change(**kw):
    async with SessionLocal() as db, db.begin():
        await db.execute(update(ProviderAccount).values(**kw))


@pytest.fixture
async def expired(configured, catalog):
    _, path, data = configured
    await _enroll()
    await _change(access_expires_at=_EXPIRED)
    path.write_text(json.dumps(data | {"allowReconnect": True}))
    app = build_pilot_app(path)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as client:
            client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
            (row,) = (await client.get(_ROOT)).json()["accounts"]
            yield client, {k: row[k] for k in ("accountKey", "lastRefresh")}, path
    finally:
        app.state.gemini_pilot.close()
        assert await drain_audit_log_tasks(5.0)


async def _choice(client, target):
    response = await client.post(_RENEW + "/projects", json=target)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    (project,) = response.json()["projects"]
    assert project["models"] == [_NATIVE] and project["billing"] == "free_tier"
    assert set(project) == {"label", "billing", "models", "ref"}
    for private in (_SUBJECT, _PROJECT, target["accountKey"], gemini_source_id(_PROJECT)):
        assert private not in response.text
    return {"projectRef": project["ref"], "model": _NATIVE, "confirmed": True}


async def _begin(client, target):
    choice = await _choice(client, target)
    start = await client.post(_RENEW + "/start", json=choice)
    assert start.status_code == 200 and "no-store" in start.headers["cache-control"]
    assert (await client.post(_RENEW + "/start", json=choice)).status_code == 409
    params = dict(parse_qsl(urlsplit(start.json()["authorizationUrl"]).query))
    return {"flowId": start.json()["flowId"]}, params


async def _callback(client, claim, params, google, idp, **claims):
    google[1]["token"] = web.json_response(_tokens(idp, params, **claims))
    assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200
    return await client.post(_BASE + "/poll", json=claim)


@pytest.mark.parametrize("state", ["expired", "missing", "reauth_required"])
async def test_reconnect_expired_row_in_place(expired, google, idp, catalog, state):
    client, target, _ = expired
    if state == "missing":
        await _change(access_expires_at=None)
    if state == "reauth_required":
        await _change(state=state, access_expires_at=datetime(2099, 1, 1))
    before = await _stored()
    (old,) = before[0]
    (row,) = (await client.get(_ROOT)).json()["accounts"]
    assert row["geminiSetup"]["canReconnect"] is True
    claim, params = await _begin(client, target)
    assert not google[0] and len(catalog[0]) == 1 and before == await _stored()
    result = await _callback(client, claim, params, google, idp, email="updated@example.org")
    assert result.status_code == 200 and result.json() == {"status": "reconnected", "model": _NATIVE}
    assert (await client.post(_BASE + "/poll", json=claim)).status_code == 404
    assert (await client.post(_BASE + "/source/preview", json=claim)).status_code == 404
    assert len(google[0]) == 2 and len(catalog[0]) == 2
    (latest,) = (await client.get(_ROOT)).json()["accounts"]
    assert latest["geminiSetup"]["status"] == "not_configured" and "canReconnect" not in latest["geminiSetup"]
    assert latest["identitySubject"] is None and latest["state"] == "active"
    (saved,), inventory, (sync,), sources = await _stored()
    assert saved.account_key == old.account_key and saved.request_log_ref == old.request_log_ref
    assert saved.created_at == old.created_at and saved.last_refresh > old.last_refresh
    assert saved.email == "updated@example.org" and saved.identity_subject == _SUBJECT
    assert saved.access_token_encrypted != old.access_token_encrypted and saved.provider_project_id == _PROJECT
    assert sync.grant_refreshed_at == saved.last_refresh and len(inventory) == 1 and not sources
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        assert await db.scalar(select(ApiKeyModelSourceAssignment)) is None
        (audit,) = (
            await db.scalars(select(AuditLog).where(AuditLog.action == "gemini_provider_account_onboarded"))
        ).all()
        assert audit.details is not None
        assert json.loads(audit.details) == {"provider": "gemini", "created": False}


async def test_add_and_reconnect_are_distinct_even_for_same_owner(expired, google, idp, catalog):
    client, target, _ = expired
    before = await _stored()
    choice = await _choice(client, target)
    assert (await client.post(_BASE + "/start", json=choice)).status_code == 409
    for bad in (False, 1, "true"):
        response = await client.post(_RENEW + "/start", json=choice | {"confirmed": bad})
        assert response.status_code in (400, 422)
    new = await _choices(client)
    assert (await client.post(_RENEW + "/start", json=new)).status_code == 409
    claim, params = await _start(client)
    result = await _callback(client, claim, params, google, idp)
    assert result.status_code == 409 and result.json()["error"]["code"] == "gemini_identity_conflict"
    assert before == await _stored() and len(catalog[0]) == 1


async def test_default_permit_requires_separate_approval(configured, google, catalog, async_client):
    client, _, _ = configured
    await _enroll()
    await _change(access_expires_at=_EXPIRED)
    (row,) = (await client.get(_ROOT)).json()["accounts"]
    assert "canReconnect" not in row["geminiSetup"]
    target = {k: row[k] for k in ("accountKey", "lastRefresh")}
    assert (await client.post(_RENEW + "/projects", json=target)).status_code == 409
    for suffix in ("/projects", "/start"):
        assert (await async_client.post(_RENEW + suffix, json={})).status_code in (404, 405)
    assert not google[0]


@pytest.mark.parametrize("when", ["choices", "start", "exchange", "catalog"])
@pytest.mark.parametrize("change", ["refresh", "grant", "pause", "healthy", "owner", "project", "delete"])
async def test_stale_reconnect_never_overwrites_current_grant(expired, google, idp, catalog, when, change):
    client, target, _ = expired
    if when == "start":
        choice = await _choice(client, target)
    if when in ("exchange", "catalog"):
        claim, params = await _begin(client, target)
    changes = {
        "refresh": {"last_refresh": _EXPIRED},
        "grant": {"access_token_encrypted": b"rotated"},
        "pause": {"state": "paused"},
        "healthy": {"access_expires_at": datetime(2099, 1, 1)},
        "owner": {"identity_subject": _SUBJECT.lower()},
        "project": {"provider_project_id": "different-project"},
    }
    if when == "choices" and change == "grant":
        target = {**target, "accountKey": "gemini-api-" + "a" * 32}
    before = []

    async def alter():
        if change == "delete":
            async with SessionLocal() as db, db.begin():
                await db.execute(delete(ProviderAccount))
        else:
            await _change(**changes[change])
        before.append(await _stored())

    if when == "catalog":
        original = catalog[1][0]

        async def change_during_page(request):
            await alter()
            return await original(request)

        catalog[1][0] = change_during_page
    else:
        await alter()
    if when == "choices":
        result = await client.post(_RENEW + "/projects", json=target)
    elif when == "start":
        result = await client.post(_RENEW + "/start", json=choice)
    else:
        result = await _callback(client, claim, params, google, idp)
    assert result.status_code == 409
    assert result.json()["error"]["code"] in ("gemini_reconnect_unavailable", "gemini_identity_conflict")
    assert before == [await _stored()]
    assert len(google[0]) == (2 if when == "catalog" else 0)
    assert len(catalog[0]) == (2 if when == "catalog" else 1)
    assert all(v not in result.text for v in (_SUBJECT, _PROJECT, target["accountKey"]))


async def test_reconnect_requires_original_session_and_signed_owner(expired, google, idp, catalog):
    client, target, _ = expired
    before = await _stored()
    choice = await _choice(client, target)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    assert (await client.post(_RENEW + "/start", json=choice)).status_code == 409
    claim, params = await _begin(client, target)
    result = await _callback(client, claim, params, google, idp, sub="different-owner")
    assert result.status_code == 409 and result.json()["error"]["code"] == "gemini_owner_mismatch"
    assert len(catalog[0]) == 1 and before == await _stored()
    async with SessionLocal() as db:
        assert await db.scalar(select(ModelSource)) is None
