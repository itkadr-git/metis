from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx2
import openai
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import validate_required_proxy_api_key_authorization
from app.db.models import (
    ApiKey,
    ApiKeyLimit,
    ApiKeyModelSourceAssignment,
    ApiKeyUsageReservation,
    AuditLog,
    DashboardUser,
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountModelCapability,
)
from app.db.session import SessionLocal
from app.gemini_pilot import build_pilot_app
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from app.modules.model_sources.gemini_mapping import gemini_source_id
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _policy, _read_key, _source
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _PROJECT, _SUBJECT
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _BASE, _ORIGIN, _ROOT, _session
from tests.integration.test_gemini_pilot_source import _CONFIRM, _PUBLIC
from tests.integration.test_gemini_pilot_source import enrolled as enrolled
from tests.integration.test_gemini_transport import _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_ACCESS = _BASE + "/access"
_MODELS = "/api/gemini-pilot/v1/models"
_EMPTY = {"object": "list", "data": []}


def _headers(key):
    return {"Authorization": f"Bearer {key['key']}"}


@pytest.fixture
async def ready(enrolled):
    client, path, _, confirm = enrolled
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    (account,) = (await client.get(_ROOT)).json()["accounts"]
    key = await _key(client, [])
    body = {"apiKeyId": key["id"], "accountKey": account["accountKey"], "model": _PUBLIC}
    return client, path, key, body


async def _preview(client, body):
    result = await client.post(_ACCESS + "/preview", json=body)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    info = result.json()
    ref = info.pop("ref")
    assert len(ref) == 43
    assert info == {"label": "Проверка каталога", "billing": "free_tier", "model": _PUBLIC, "expiresInSeconds": 300}
    return {"ref": ref, "confirmed": True}


async def _grant(client, body):
    confirm = await _preview(client, body)
    result = await client.post(_ACCESS + "/confirm", json=confirm)
    assert result.status_code == 200
    assert result.json() == {"status": "granted", "model": _PUBLIC, "expiresInSeconds": 900}
    return confirm


async def _revoke(client, key):
    result = await client.post(_ACCESS + "/revoke", json={"apiKeyId": key["id"], "confirmed": True})
    assert result.status_code == 200 and result.json() == {"status": "revoked"}


async def _catalog(client, key, *, visible=False, suffix=""):
    response = await client.get(_MODELS + suffix, headers=_headers(key))
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"] and "authorization" in response.headers["vary"].lower()
    if not visible:
        assert response.json() == _EMPTY
        return
    (item,) = response.json()["data"]
    assert response.json()["object"] == "list" and set(item) == {"object", "id", "created", "owned_by"}
    assert item["id"] == _PUBLIC and item["object"] == "model" and item["owned_by"] == "metis" and item["created"] > 0
    for private in (_SUBJECT, _PROJECT, gemini_source_id(_PROJECT), key["key"], key["id"], "second"):
        assert private not in response.text


async def test_temporary_discovery_is_scoped_revocable_and_preserves_ordinary_keys(ready):
    client, _, key, body = ready
    other = await _key(client, [])
    original = _policy(await _read_key(client, key["id"]))
    blocked = await client.patch(f"/api/api-keys/{key['id']}", json={"assignedSourceIds": [gemini_source_id(_PROJECT)]})
    assert blocked.status_code == 400 and blocked.json()["error"]["code"] == "invalid_api_key_payload"
    await _catalog(client, key)
    confirm = await _grant(client, body)
    await _catalog(client, key, visible=True)
    await _catalog(client, key, visible=True, suffix="/")
    await _catalog(client, other)
    assert (await client.post(_ACCESS + "/preview", json=body)).status_code == 409
    assert (await client.post(_ACCESS + "/confirm", json=confirm)).status_code == 409
    from time import time

    cookie = get_dashboard_session_store().create_user_session(
        "pilot-admin", 0, password_verified=True, totp_verified=True, ttl_seconds=900, step_up_verified_at=int(time())
    )
    client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    await _enable_api_key_auth(client)
    assert (await client.get("/v1/models/" + _PUBLIC, headers=_headers(key))).status_code == 404
    await _revoke(client, key)
    await _catalog(client, key)
    assert _policy(await _read_key(client, key["id"])) == original
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        assert await db.scalar(select(ApiKeyModelSourceAssignment)) is None
        for action in ("gemini_catalog_access_granted", "gemini_catalog_access_revoked"):
            (record,) = (await db.scalars(select(AuditLog).where(AuditLog.action == action))).all()
            for private in (_SUBJECT, _PROJECT, key["key"], confirm["ref"], body["accountKey"]):
                assert private not in str(record.details)


async def test_sdk_catalog_grant_never_authorizes_generation(ready):
    client, _, key, body = ready
    await _grant(client, body)
    transport = httpx2.ASGITransport(app=client._transport.app)
    async with httpx2.AsyncClient(transport=transport, trust_env=False) as http:
        sdk = openai.AsyncOpenAI(
            base_url=_ORIGIN + "/api/gemini-pilot/v1", api_key=key["key"], http_client=http, max_retries=0
        )
        assert [model.id for model in (await sdk.models.list()).data] == [_PUBLIC]
        for stream in (False, True):
            with pytest.raises(openai.APIStatusError) as refused:
                await sdk.responses.create(model=_PUBLIC, input="test", stream=stream)
            assert refused.value.status_code in (404, 405)
        rotated = await client.post(f"/api/api-keys/{key['id']}/regenerate")
        assert rotated.status_code == 200
        with pytest.raises(openai.AuthenticationError):
            await sdk.models.list()
        assert (await sdk.with_options(api_key=rotated.json()["key"]).models.list()).data == []
    async with SessionLocal() as db:
        assert await db.scalar(select(ApiKeyUsageReservation)) is None
        assert await db.scalar(select(ApiKeyModelSourceAssignment)) is None


async def test_ordinary_app_excludes_pilot_catalog(async_client):
    assert (await async_client.get(_MODELS)).status_code == 404
    for action in ("preview", "confirm", "revoke"):
        assert (await async_client.post(_ACCESS + "/" + action, json={})).status_code in (404, 405)


async def test_dashboard_cookie_cannot_read_the_client_catalog(ready):
    client, _, key, body = ready
    await _grant(client, body)
    assert (await client.get(_MODELS)).status_code == 401
    assert (await client.get(_MODELS, headers={"Authorization": "Bearer invalid"})).status_code == 401
    for url in ("http://metis.example.org", "https://elsewhere.example.org"):
        response = await client.get(url + _MODELS, headers=_headers(key))
        assert response.status_code == 403 and _PUBLIC not in response.text
    client.cookies.clear()
    await _catalog(client, key, visible=True)
    assert (await client.post(_ACCESS + "/preview", json=body)).status_code in (401, 403)


async def test_confirmation_is_single_use_and_bound_to_the_original_session(ready):
    client, _, key, body = ready
    old = await _preview(client, body)
    confirm = await _preview(client, body)
    assert (await client.post(_ACCESS + "/confirm", json=old)).status_code == 409
    original = client.cookies.get(DASHBOARD_SESSION_COOKIE)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    assert (await client.post(_ACCESS + "/confirm", json=confirm)).status_code == 409
    client.cookies.set(DASHBOARD_SESSION_COOKIE, original)
    for extra in ({"confirmed": 1}, {"confirmed": False}, {"model": "gemini/second"}, {"apiKeyId": key["id"]}):
        assert (await client.post(_ACCESS + "/confirm", json=confirm | extra)).status_code == 422
    await _catalog(client, key)
    replies = await asyncio.gather(*(client.post(_ACCESS + "/confirm", json=confirm) for _ in range(2)))
    assert sorted(response.status_code for response in replies) == [200, 409]
    await _catalog(client, key, visible=True)
    other = get_dashboard_session_store().create_user_session(
        "other-admin", 0, password_verified=True, totp_verified=True, ttl_seconds=900
    )
    client.cookies.set(DASHBOARD_SESSION_COOKIE, other)
    rejected = await client.post(_ACCESS + "/revoke", json={"apiKeyId": key["id"], "confirmed": True})
    assert rejected.status_code == 409
    await _catalog(client, key, visible=True)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, original)
    await _revoke(client, key)
    pending = await _preview(client, body)
    await _revoke(client, key)
    assert (await client.post(_ACCESS + "/confirm", json=pending)).status_code == 409
    await _catalog(client, key)


@pytest.mark.parametrize("stage", ["preview", "confirm", "read"])
async def test_revocation_wins_against_inflight_operation(ready, monkeypatch, stage):
    from app.modules.account_providers import gemini_pilot_access as access

    client, _, key, body = ready
    if stage == "read":
        await _grant(client, body)
    elif stage == "confirm":
        body = await _preview(client, body)
    started, resume = asyncio.Event(), asyncio.Event()
    original = access.model_observations

    async def hold(*args, **kwargs):
        result = await original(*args, **kwargs)
        started.set()
        await resume.wait()
        return result

    monkeypatch.setattr(access, "model_observations", hold)
    async with asyncio.TaskGroup() as group:
        op = (
            client.get(_MODELS, headers=_headers(key))
            if stage == "read"
            else client.post(_ACCESS + "/" + stage, json=body)
        )
        task = group.create_task(op)
        try:
            await asyncio.wait_for(started.wait(), 5)
            await _revoke(client, key)
        finally:
            resume.set()
    if stage == "read":
        assert task.result().json() == _EMPTY
    else:
        assert task.result().status_code == 409
    await _catalog(client, key)


@pytest.mark.parametrize("stage", ["preview", "granted", "worker"])
async def test_temporary_access_stops_at_deadline_or_restart(ready, stage, monkeypatch):
    client, path, key, body = ready
    if stage == "preview":
        confirm = await _preview(client, body)
    else:
        await _grant(client, body)
    if stage == "worker":
        app = build_pilot_app(path)
        async with AsyncClient(transport=ASGITransport(app=app), base_url=_ORIGIN) as reopened:
            await _catalog(reopened, key)
        app.state.gemini_pilot.close()
        return
    loop = asyncio.get_running_loop()
    now = loop.time
    monkeypatch.setattr(loop, "time", lambda: now() + (301 if stage == "preview" else 901))
    if stage == "preview":
        assert (await client.post(_ACCESS + "/confirm", json=confirm)).status_code == 409
    await _catalog(client, key)


@pytest.mark.parametrize(
    "change",
    [
        "key",
        "project",
        "subject",
        "grant",
        "inventory",
        "mapping",
        "disabled",
        "admin",
        "allowed",
        "enforced",
        "source_scope",
        "account_scope",
        "permit",
        "expired",
    ],
)
async def test_warm_client_cannot_reuse_stale_authority(ready, change):
    client, path, key, body = ready
    await _grant(client, body)
    await _catalog(client, key, visible=True)
    await validate_required_proxy_api_key_authorization(_headers(key)["Authorization"])
    if change == "permit":
        path.unlink()
    else:
        async with SessionLocal() as db, db.begin():
            statements = {
                "key": update(ApiKey).values(is_active=False),
                "expired": update(ApiKey).values(expires_at=datetime(2000, 1, 1)),
                "allowed": update(ApiKey).values(allowed_models=json.dumps([_NATIVE])),
                "enforced": update(ApiKey).values(enforced_model="gemini/second"),
                "source_scope": update(ApiKey).values(source_assignment_scope_enabled=True),
                "account_scope": update(ApiKey).values(account_assignment_scope_enabled=True),
                "admin": update(DashboardUser).values(session_generation=1),
                "subject": update(ProviderAccount).values(identity_subject=_SUBJECT.lower()),
                "grant": update(ProviderAccount).values(access_token_encrypted=b"new"),
                "project": update(ProviderAccount).values(provider_project_id="foreign-project"),
                "inventory": delete(ProviderAccountModelCapability),
                "mapping": update(ModelSourceModel).values(raw_metadata_json=json.dumps({"upstream_model": "second"})),
                "disabled": update(ModelSource).values(is_enabled=False),
            }
            await db.execute(statements[change])
    if change in ("key", "expired"):
        response = await client.get(_MODELS, headers=_headers(key))
        assert response.status_code == 401 and _PUBLIC not in response.text
    else:
        await _catalog(client, key)


async def test_key_scope_and_existing_source_survive_failed_grant(ready):
    client, _, key, body = ready
    source = await _source(client, "ordinary")
    scoped = await _key(client, [source], allowedModels=["ordinary", _PUBLIC])
    for change in ({"apiKeyId": scoped["id"]}, {"model": "gemini/second"}, {"model": _NATIVE}):
        result = await client.post(_ACCESS + "/preview", json=body | change)
        assert result.status_code == 409
    assert _policy(await _read_key(client, scoped["id"])) == _policy(scoped)
    await _catalog(client, scoped)
    await _catalog(client, key)


@pytest.mark.parametrize("stage", ["preview", "granted"])
async def test_key_rotation_requires_a_fresh_preview(ready, stage):
    client, _, key, body = ready
    if stage == "preview":
        confirm = await _preview(client, body)
    else:
        await _grant(client, body)
        await _catalog(client, key, visible=True)
    result = await client.post(f"/api/api-keys/{key['id']}/regenerate")
    assert result.status_code == 200
    rotated = result.json()
    if stage == "preview":
        assert (await client.post(_ACCESS + "/confirm", json=confirm)).status_code == 409
    assert (await client.get(_MODELS, headers=_headers(key))).status_code == 401
    await _catalog(client, rotated)
    await _grant(client, body)
    await _catalog(client, rotated, visible=True)


async def test_money_limited_key_needs_reviewed_prices(ready):
    client, _, _, body = ready
    key = await _key(
        client,
        [],
        limits=[{"limitType": "cost_usd", "limitWindow": "weekly", "maxValue": 200000, "modelFilter": _PUBLIC}],
    )
    body = body | {"apiKeyId": key["id"]}
    assert (await client.post(_ACCESS + "/preview", json=body)).status_code == 409
    async with SessionLocal() as db, db.begin():
        await db.execute(update(ModelSourceModel).values(input_per_1m=1, output_per_1m=2))
    await _grant(client, body)
    await _catalog(client, key, visible=True)
    async with SessionLocal() as db, db.begin():
        await db.execute(update(ModelSourceModel).values(output_per_1m=None))
    await _catalog(client, key)


async def test_revoked_catalog_still_requires_a_current_key_with_warm_cache(ready):
    client, _, key, body = ready
    await _grant(client, body)
    await validate_required_proxy_api_key_authorization(_headers(key)["Authorization"])
    await _revoke(client, key)
    async with SessionLocal() as db, db.begin():
        await db.execute(update(ApiKey).where(ApiKey.id == key["id"]).values(is_active=False))

    response = await client.get(_MODELS, headers=_headers(key))

    assert response.status_code == 401 and _PUBLIC not in response.text


async def test_catalog_read_does_not_reset_expired_limits(ready):
    client, _, _, body = ready
    key = await _key(
        client,
        [],
        limits=[{"limitType": "cost_usd", "limitWindow": "weekly", "maxValue": 200000, "modelFilter": _PUBLIC}],
    )
    body = body | {"apiKeyId": key["id"]}
    async with SessionLocal() as db, db.begin():
        await db.execute(
            update(ApiKeyLimit)
            .where(ApiKeyLimit.api_key_id == key["id"])
            .values(current_value=17, reset_at=datetime(2000, 1, 1))
        )

    await _catalog(client, key)

    async with SessionLocal() as db:
        limit = await db.scalar(select(ApiKeyLimit).where(ApiKeyLimit.api_key_id == key["id"]))
        assert limit is not None
        assert limit.current_value == 17
        assert limit.reset_at == datetime(2000, 1, 1)


@pytest.mark.parametrize("stage", ["preview", "confirm", "read"])
@pytest.mark.parametrize("change", ["disabled", "mapping", "inventory"])
async def test_saved_model_changes_win_against_inflight_operation(ready, monkeypatch, stage, change):
    from app.modules.account_providers import gemini_pilot_access as access

    client, _, key, body = ready
    if stage == "read":
        await _grant(client, body)
    elif stage == "confirm":
        body = await _preview(client, body)
    started, resume = asyncio.Event(), asyncio.Event()
    original = access.model_observations
    observations = 0

    async def hold(*args, **kwargs):
        nonlocal observations
        result = await original(*args, **kwargs)
        observations += 1
        if observations == 1:
            started.set()
            await resume.wait()
        return result

    monkeypatch.setattr(access, "model_observations", hold)
    async with asyncio.TaskGroup() as group:
        op = (
            client.get(_MODELS, headers=_headers(key))
            if stage == "read"
            else client.post(_ACCESS + "/" + stage, json=body)
        )
        task = group.create_task(op)
        try:
            await asyncio.wait_for(started.wait(), 5)
            async with SessionLocal() as db, db.begin():
                if change == "disabled":
                    await db.execute(update(ModelSource).values(is_enabled=False))
                elif change == "mapping":
                    await db.execute(
                        update(ModelSourceModel).values(raw_metadata_json=json.dumps({"upstream_model": "second"}))
                    )
                else:
                    await db.execute(delete(ProviderAccountModelCapability))
        finally:
            resume.set()
    if stage == "read":
        assert task.result().json() == _EMPTY
    else:
        assert task.result().status_code == 409
    await _catalog(client, key)
