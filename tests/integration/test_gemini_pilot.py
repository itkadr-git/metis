from __future__ import annotations

import asyncio
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

import pytest
from aiohttp import web
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.auth.dashboard_users_cache import get_dashboard_users_cache
from app.db.models import AuditLog, DashboardUser, ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.main import create_app
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _ACCESS, _CALLBACK, _CODE, _PROJECT, _REFRESH, _SUBJECT, _flow, _tokens
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_transport import _METADATA, _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_ROOT = "/api/provider-accounts"
_BASE = _ROOT + "/gemini/auth"
_ORIGIN = "https://metis.example.org"


def _session():
    return get_dashboard_session_store().create_user_session(
        "pilot-admin", 0, password_verified=True, totp_verified=True, ttl_seconds=900
    )


@pytest.fixture
async def pilot(db_setup):
    from app.modules.account_providers.gemini_pilot import GeminiPilot, GeminiProject

    async with SessionLocal() as db, db.begin():
        db.add(DashboardUser(id="pilot-admin", username="pilot", role_id=PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]))
    await get_dashboard_users_cache().invalidate()
    choices = [GeminiProject(_PROJECT, "Проверка каталога", "free_tier", (_NATIVE,))]
    config = GeminiPilot(
        flow=_flow(),
        projects_for=lambda user: tuple(choices) if user == "pilot-admin" else (),
        approved=lambda user, scope: user == "pilot-admin" and scope.subject == _SUBJECT,
        route=None,
        allow_direct_egress=True,
    )
    app = create_app(gemini_pilot=config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as client:
        client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
        yield client, choices
    await drain_audit_log_tasks(5.0)
    await get_dashboard_users_cache().invalidate()


async def _choices(client):
    listing = await client.get(_ROOT)
    assert listing.status_code == 200 and listing.json()["geminiOnboarding"] is True
    response = await client.get(_BASE + "/projects")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert _PROJECT not in response.text and _SUBJECT not in response.text
    (project,) = response.json()["projects"]
    assert set(project) == {"ref", "label", "billing", "models"}
    assert project["models"] == [_NATIVE] and project["billing"] == "free_tier"
    return {"projectRef": project["ref"], "model": _NATIVE, "confirmed": True}


async def _start(client):
    payload = await _choices(client)
    start = await client.post(_BASE + "/start", json=payload)
    assert start.status_code == 200 and "no-store" in start.headers["cache-control"]
    flow = start.json()
    assert set(flow) == {"authorizationUrl", "flowId", "expiresInSeconds"}
    link = urlsplit(flow["authorizationUrl"])
    assert link.netloc == "accounts.google.com" and link.scheme == "https"
    params = dict(parse_qsl(link.query))
    assert params["redirect_uri"] == _CALLBACK
    assert _PROJECT not in start.text and _SUBJECT not in start.text and params["state"] != flow["flowId"]
    return {"flowId": flow["flowId"]}, params


async def test_default_app_excludes_pilot(async_client):
    assert "geminiOnboarding" not in (await async_client.get(_ROOT)).json()
    assert (await async_client.get(_BASE + "/projects")).status_code == 404
    assert (await async_client.post(_BASE + "/start", json={})).status_code in (404, 405)


async def test_pilot_offer_requires_a_current_administrator(pilot):
    client, _ = pilot
    await _choices(client)
    async with SessionLocal() as db, db.begin():
        user = await db.get(DashboardUser, "pilot-admin")
        assert user is not None
        user.must_change_password = True
    listing = await client.get(_ROOT)
    assert listing.status_code in (200, 401, 403) and "geminiOnboarding" not in listing.json()
    assert (await client.get(_BASE + "/projects")).status_code in (401, 403)
    client.cookies.clear()
    assert (await client.get(_BASE + "/projects")).status_code in (401, 403)


async def test_pilot_one_google_exchange_one_save_and_audit(pilot, google, idp, catalog):
    client, _ = pilot
    calls, replies = google
    models, _ = catalog
    claim, params = await _start(client)
    assert (await client.post(_BASE + "/poll", json=claim)).json() == {"status": "pending"}
    replies["token"] = web.json_response(_tokens(idp, params))
    query = {"state": params["state"], "code": _CODE}
    callback = await client.get(_CALLBACK, params=query)
    assert callback.status_code == 200 and callback.headers["referrer-policy"] == "no-referrer"
    assert "no-store" in callback.headers["cache-control"] and not calls
    assert (await client.get(_CALLBACK, params=query)).status_code in (400, 404, 409)
    results = await asyncio.gather(*(client.post(_BASE + "/poll", json=claim) for _ in range(2)))
    assert [r.json() for r in results if r.status_code == 200] == [{"status": "success", "model": _NATIVE}]
    assert (await client.post(_BASE + "/poll", json=claim)).status_code == 404
    assert [c[0] for c in calls] == ["token", "keys"] and len(models) == 1
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        assert await confirmed_provider_models(db, ProviderKey.GEMINI) == {_NATIVE}
        assert not await db.scalar(select(ModelSource))
        (audit,) = (
            await db.scalars(select(AuditLog).where(AuditLog.action == "gemini_provider_account_onboarded"))
        ).all()
        shown = callback.text + str(audit.details) + str([r.json() for r in results])
    for value in (claim["flowId"], params["state"], _CODE, _ACCESS, _REFRESH, _PROJECT, _SUBJECT):
        assert value not in shown


async def test_wrong_session_and_invalid_choices_are_inert(pilot, google):
    client, choices = pilot
    body = await _choices(client)
    for change in ({"confirmed": False}, {"confirmed": 1}, {"projectId": _PROJECT}, {"model": "other"}):
        assert (await client.post(_BASE + "/start", json=body | change)).status_code in (409, 422)
    cookie = client.cookies.get(DASHBOARD_SESSION_COOKIE)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    assert (await client.post(_BASE + "/start", json=body)).status_code in (404, 409)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    choices[0] = replace(choices[0], billing="paid_api")
    assert (await client.post(_BASE + "/start", json=body)).status_code in (404, 409)
    claim, params = await _start_with_new_policy(client, choices)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    for action in ("poll", "cancel"):
        assert (await client.post(_BASE + "/" + action, json=claim)).status_code == 404
    query = {"state": params["state"], "code": _CODE}
    assert (await client.get(_CALLBACK, params=query)).status_code == 404
    client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    assert (await client.get(_CALLBACK, params=[*query.items(), ("code", "other")])).status_code == 400
    assert (await client.post(_BASE + "/cancel", json=claim)).json() == {"status": "cancelled"}
    assert (await client.get(_CALLBACK, params=query)).status_code == 404
    assert not google[0]


async def _start_with_new_policy(client, choices):
    choices[0] = replace(choices[0], billing="free_tier")
    return await _start(client)


@pytest.mark.parametrize(
    "problem", ["subject", "denied", "policy", "session", "changed_during_discovery", "cancel_during_discovery"]
)
async def test_failed_or_revoked_pilot_cannot_enroll(pilot, google, idp, catalog, problem):
    client, choices = pilot
    calls, replies = google
    models, handlers = catalog
    claim, params = await _start(client)
    replies["token"] = web.json_response(_tokens(idp, params, sub="other" if problem == "subject" else _SUBJECT))
    query = {"error": "access_denied"} if problem == "denied" else {"code": _CODE}
    callback = await client.get(_CALLBACK, params={"state": params["state"], **query})
    assert callback.status_code == 200

    async def revoke():
        async with SessionLocal() as db, db.begin():
            user = await db.get(DashboardUser, "pilot-admin")
            assert user is not None
            user.session_generation += 1

    if problem == "policy":
        choices.clear()
    if problem == "session":
        await revoke()
    if problem in ("changed_during_discovery", "cancel_during_discovery"):

        async def change(request):
            if problem == "cancel_during_discovery":
                assert (await client.post(_BASE + "/cancel", json=claim)).json() == {"status": "cancelled"}
            else:
                await revoke()
            return web.json_response({"models": [_METADATA]})

        handlers[0] = change
    result = await client.post(_BASE + "/poll", json=claim)
    assert result.status_code in (401, 403, 404, 409, 502)
    assert _SUBJECT not in result.text and _PROJECT not in result.text
    if problem in ("policy", "denied", "session"):
        assert not calls
    assert len(models) == (1 if problem.endswith("_during_discovery") else 0)
    async with SessionLocal() as db:
        assert not await db.scalar(select(ProviderAccount))
