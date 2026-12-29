from __future__ import annotations

import json
import time

import pytest
from aiohttp import web
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.auth.dashboard_users_cache import get_dashboard_users_cache
from app.db.models import (
    AccountProxyBinding,
    DashboardSettings,
    DashboardUser,
    ProviderAccount,
    ProviderAccountModelSync,
)
from app.db.session import SessionLocal
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from tests.fixtures.fake_idp import CLIENT_SECRET
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _CALLBACK, _CODE, _ID, _PROJECT, _SUBJECT, _tokens
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _BASE, _ORIGIN, _ROOT, _choices, _session, _start
from tests.integration.test_gemini_transport import _METADATA, _NATIVE
from tests.unit.test_oauth_proxy_route import _account, _encryptor, _pool_with_endpoints

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def configured(db_setup, tmp_path):
    from app.gemini_pilot import build_pilot_app

    path = tmp_path / "approval.json"
    data = {
        "clientId": _ID,
        "clientSecret": CLIENT_SECRET,
        "redirectUri": _CALLBACK,
        "operatorId": "pilot-admin",
        "subject": _SUBJECT,
        "project": _PROJECT,
        "label": "Проверка каталога",
        "billing": "free_tier",
        "models": [_NATIVE],
        "expiresAt": int(time.time()) + 3600,
        "egress": "direct",
    }
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    async with SessionLocal() as db, db.begin():
        for uid in ("pilot-admin", "other-admin"):
            db.add(DashboardUser(id=uid, username=uid, role_id=PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]))
        db.add(DashboardSettings(id=1, upstream_proxy_routing_enabled=False))
    await get_dashboard_users_cache().invalidate()
    app = build_pilot_app(path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as client:
        client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
        yield client, path, data
    app.state.gemini_pilot.close()
    assert await drain_audit_log_tasks(5.0)
    await get_dashboard_users_cache().invalidate()


async def test_only_named_administrator_has_offer(configured):
    client, _, _ = configured
    await _choices(client)
    cookie = get_dashboard_session_store().create_user_session(
        "other-admin", 0, password_verified=True, totp_verified=True, ttl_seconds=900
    )
    client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    listing = await client.get(_ROOT)
    assert listing.status_code == 200 and "geminiOnboarding" not in listing.json()
    choices = await client.get(_BASE + "/projects")
    assert choices.status_code == 200 and choices.json() == {"projects": []}


@pytest.mark.parametrize("change", ["remove", "replace", "chmod", "modify", "expiry"])
async def test_changed_approval_is_terminal(configured, google, monkeypatch, change):
    client, path, data = configured
    claim, params = await _start(client)
    assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200
    if change == "remove":
        path.unlink()
    elif change == "replace":
        temporary = path.with_suffix(".next")
        temporary.write_bytes(path.read_bytes())
        temporary.chmod(0o600)
        temporary.replace(path)
    elif change == "chmod":
        path.chmod(0o644)
    elif change == "modify":
        path.write_text(json.dumps(data | {"billing": "paid_api"}))
    else:
        monkeypatch.setattr("app.gemini_pilot.time", lambda: data["expiresAt"])
    response = await client.post(_BASE + "/poll", json=claim)
    assert response.status_code == 409 and response.json()["error"]["code"] == "gemini_project_changed"
    assert not google[0]
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    assert "geminiOnboarding" not in (await client.get(_ROOT)).json()
    assert (await client.get(_BASE + "/projects")).json() == {"projects": []}


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "wrong_owner",
        "revoke_first_page",
        "proxy_required",
        "drop_route",
        "drop_route_before_write",
        "session_at_token",
        "revoke_at_commit",
        "revoke_at_token",
    ],
)
async def test_configured_pilot_authorizes_only_current_owner_and_path(
    configured, google, idp, catalog, case, monkeypatch
):
    client, path, _ = configured
    calls, replies = google
    pages, handlers = catalog
    claim, params = await _start(client)
    subject = _SUBJECT.lower() if case == "wrong_owner" else _SUBJECT
    replies["token"] = web.json_response(_tokens(idp, params, sub=subject))
    assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200

    async def require_proxy():
        async with SessionLocal() as db, db.begin():
            settings = await db.get(DashboardSettings, 1)
            assert settings is not None
            settings.upstream_proxy_routing_enabled = True

    if case in ("revoke_at_token", "session_at_token"):

        async def token_reply():
            if case == "session_at_token":
                async with SessionLocal() as db, db.begin():
                    user = await db.get(DashboardUser, "pilot-admin")
                    assert user is not None
                    user.session_generation += 1
            else:
                path.unlink()
            return web.json_response(_tokens(idp, params))

        replies["token"] = token_reply
    if case == "revoke_at_commit":
        from app.modules.account_providers import gemini_enrollment

        original = gemini_enrollment.record_imported_inventory

        async def record_then_revoke(*args, **kwargs):
            inventory = await original(*args, **kwargs)
            path.unlink()
            return inventory

        monkeypatch.setattr(gemini_enrollment, "record_imported_inventory", record_then_revoke)
    if case == "proxy_required":
        await require_proxy()
    if case in ("revoke_first_page", "drop_route", "drop_route_before_write"):

        async def change_policy(request):
            if case == "revoke_first_page":
                path.unlink()
            else:
                await require_proxy()
            if case == "drop_route_before_write":
                return web.json_response({"models": [_METADATA]})
            return web.json_response({"models": [_METADATA], "nextPageToken": "second"})

        handlers[0] = change_policy
    response = await client.post(_BASE + "/poll", json=claim)
    assert _SUBJECT not in response.text and _PROJECT not in response.text and CLIENT_SECRET not in response.text
    if case == "success":
        assert response.status_code == 200 and response.json() == {"status": "success", "model": _NATIVE}
    else:
        assert response.status_code == 409
        reason = {
            "wrong_owner": "gemini_owner_mismatch",
            "revoke_first_page": "gemini_api_not_approved",
            "proxy_required": "gemini_owner_route_required",
            "drop_route": "gemini_owner_route_required",
            "drop_route_before_write": "gemini_owner_route_required",
            "session_at_token": "gemini_session_changed",
            "revoke_at_commit": "gemini_api_not_approved",
            "revoke_at_token": "gemini_project_changed",
        }[case]
        assert response.json()["error"]["code"] == reason
    assert len(calls) == {"proxy_required": 0, "revoke_at_token": 1, "session_at_token": 1}.get(case, 2)
    before_catalog = {"proxy_required", "wrong_owner", "revoke_at_token", "session_at_token"}
    assert len(pages) == int(case not in before_catalog)
    async with SessionLocal() as db:
        rows = (await db.scalars(select(ProviderAccount))).all()
        inventory = (await db.scalars(select(ProviderAccountModelSync))).all()
        assert len(rows) == len(inventory) == int(case == "success")


@pytest.mark.parametrize(
    "status,reason",
    [
        (401, "gemini_grant_rejected"),
        (403, "gemini_project_denied"),
        (200, "gemini_model_unavailable"),
        (429, "gemini_rate_limited"),
        (429, "gemini_quota_exhausted"),
        (503, "gemini_catalog_unavailable"),
    ],
)
async def test_catalog_refusal_reports_only_a_known_reason(configured, google, idp, catalog, status, reason):
    client, _, _ = configured
    calls, replies = google
    pages, handlers = catalog
    claim, params = await _start(client)
    replies["token"] = web.json_response(_tokens(idp, params))
    assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200

    async def refuse(request):
        if status == 200:
            return web.json_response({"models": []})
        details = []
        if reason == "gemini_quota_exhausted":
            details.append({"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "QUOTA_EXCEEDED"})
        error = {"code": status, "message": "private-marker", "details": details}
        return web.json_response({"error": error}, status=status)

    handlers[0] = refuse
    response = await client.post(_BASE + "/poll", json=claim)
    assert response.status_code == 409 and response.json()["error"]["code"] == reason
    assert all(value not in response.text for value in ("private-marker", _PROJECT, _SUBJECT, CLIENT_SECRET))
    assert (await client.post(_BASE + "/poll", json=claim)).status_code == 404
    assert len(calls) == 2 and len(pages) == 1
    async with SessionLocal() as db:
        assert not await db.scalar(select(ProviderAccount))
        assert not await db.scalar(select(ProviderAccountModelSync))


async def test_session_revoked_while_resolving_route_is_not_a_project_change(configured, google, monkeypatch):
    from app.modules.account_providers.gemini_pilot import GeminiPilot

    client, _, _ = configured
    body = await _choices(client)
    original = GeminiPilot._current_route

    async def resolve_then_revoke(pilot, session):
        route = await original(pilot, session)
        user = await session.get(DashboardUser, "pilot-admin")
        assert user is not None
        user.session_generation += 1
        await session.flush()
        return route

    monkeypatch.setattr(GeminiPilot, "_current_route", resolve_then_revoke)
    response = await client.post(_BASE + "/start", json=body)
    assert response.status_code == 409 and response.json()["error"]["code"] == "gemini_session_changed"
    assert "authorizationUrl" not in response.text and not google[0]


async def test_direct_is_refused_when_bootstrap_needs_default_pool(configured, google):
    client, _, _ = configured
    body = await _choices(client)
    async with SessionLocal() as db, db.begin():
        enc = _encryptor()
        await _pool_with_endpoints(db, enc, "bound")
        db.add(AccountProxyBinding(id="binding", account=_account(enc), pool_id="bound"))
    denied = await client.post(_BASE + "/start", json=body)
    assert denied.status_code == 409 and not google[0]
    assert "authorizationUrl" not in denied.text


async def test_explicit_proxy_is_pinned_before_exchange(configured, google, monkeypatch):
    from app.gemini_pilot import build_pilot_app
    from app.modules.account_providers.gemini_auth import GeminiOwnerError

    _, path, data = configured
    path.write_text(json.dumps(data | {"egress": "default_pool"}))
    app = build_pilot_app(path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as client:
        client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
        body = await _choices(client)
        assert (await client.post(_BASE + "/start", json=body)).status_code == 409
        async with SessionLocal() as db, db.begin():
            await _pool_with_endpoints(db, _encryptor(), "default")
            settings = await db.get(DashboardSettings, 1)
            assert settings is not None
            settings.upstream_proxy_default_pool_id = "default"
        claim, params = await _start(client)
        observed = []

        def observe(route, direct):
            observed.append((route.mode, route.pool_id, direct))
            raise GeminiOwnerError("gemini_owner_route_required")

        monkeypatch.setattr("app.modules.account_providers.gemini_auth._session", observe)
        assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200
        assert (await client.post(_BASE + "/poll", json=claim)).status_code == 409
        assert observed == [("default_pool", "default", False)] and not google[0]
    app.state.gemini_pilot.close()
