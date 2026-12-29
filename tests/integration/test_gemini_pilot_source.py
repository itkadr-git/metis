from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from sqlalchemy import delete, event, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import drain_audit_log_tasks
from app.db.models import (
    ApiKey,
    ApiKeyModelSourceAssignment,
    AuditLog,
    DashboardUser,
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountModelCapability,
)
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.account_providers.serving import ServingOwner
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GEMINI_API_BASE, gemini_source_id
from app.modules.model_sources.gemini_source import GeminiProjectSource
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import _SECOND
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _ACCESS, _CALLBACK, _CODE, _PROJECT, _REFRESH, _SUBJECT, _tokens
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _BASE, _session, _start
from tests.integration.test_gemini_project_source import _KEY, _key
from tests.integration.test_gemini_transport import _METADATA, _NATIVE, _code

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PREVIEW = _BASE + "/source/preview"
_CONFIRM = _BASE + "/source/confirm"
_PUBLIC = "gemini/" + _NATIVE
_AUDIT = "gemini_project_source_prepared"


@pytest.fixture
async def enrolled(configured, google, idp, catalog):
    client, path, _ = configured
    calls, replies = google
    pages, handlers = catalog

    async def inventory(request):
        return web.json_response({"models": [_METADATA, _SECOND]})

    handlers[0] = inventory
    claim, params = await _start(client)
    assert (await client.post(_PREVIEW, json=claim)).status_code == 404
    replies["token"] = web.json_response(_tokens(idp, params))
    assert (await client.get(_CALLBACK, params={"state": params["state"], "code": _CODE})).status_code == 200
    result = await client.post(_BASE + "/poll", json=claim)
    assert result.status_code == 200 and result.json() == {"status": "success", "model": _NATIVE}
    assert await drain_audit_log_tasks(5.0)
    response = await client.post(_PREVIEW, json=claim)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    info = response.json()
    ref = info.pop("ref")
    assert len(ref) == 43 and ref != claim["flowId"]
    assert info == {"label": "Проверка каталога", "billing": "free_tier", "model": _PUBLIC}
    async with SessionLocal() as db:
        assert await confirmed_provider_models(db, ProviderKey.GEMINI) == {_NATIVE, "second"}
        assert await db.scalar(select(ModelSource)) is None
    yield client, path, claim, {"ref": ref, "confirmed": True}
    assert [item[0] for item in calls] == ["token", "keys"] and len(pages) == 1


async def test_default_server_excludes_pilot_source(async_client):
    for path in (_PREVIEW, _CONFIRM):
        assert (await async_client.post(path, json={})).status_code in (404, 405)


async def test_one_selected_mapping_one_confirmation_and_no_key_access(enrolled):
    client, _, claim, confirm = enrolled
    await _key(SessionLocal)
    results = await asyncio.gather(*(client.post(_CONFIRM, json=confirm) for _ in range(2)))
    assert sorted(result.status_code for result in results) == [200, 404]
    success = next(result for result in results if result.status_code == 200)
    assert success.json() == {"status": "prepared", "model": _PUBLIC}
    assert "no-store" in success.headers["cache-control"]
    assert (await client.post(_PREVIEW, json=claim)).status_code == 404
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 404
    assert (await client.get("/api/model-sources/")).json() == {"sources": []}
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        (source,) = (await db.scalars(select(ModelSource))).all()
        assert source.id == gemini_source_id(_PROJECT) and source.api_key_encrypted is None
        (row,) = source.models
        assert row.model == _PUBLIC and row.is_enabled and row.supports_streaming
        assert not row.supports_tools and not row.supports_vision
        assert row.raw_metadata_json is not None
        assert json.loads(row.raw_metadata_json) == {"upstream_model": _NATIVE}
        assert not await db.scalar(select(ApiKeyModelSourceAssignment))
        (audit,) = (await db.scalars(select(AuditLog).where(AuditLog.action == _AUDIT))).all()
        shown = str(audit.details) + str([r.json() for r in results])
        for private in (_PROJECT, _SUBJECT, _ACCESS, _REFRESH, _CODE, claim["flowId"], confirm["ref"], source.id):
            assert private not in shown


async def test_only_latest_preview_in_same_session_accepts_explicit_confirmation(enrolled):
    client, _, claim, confirm = enrolled
    first = client.cookies.get(DASHBOARD_SESSION_COOKIE)
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
    assert (await client.post(_PREVIEW, json=claim)).status_code == 404
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 404
    client.cookies.set(DASHBOARD_SESSION_COOKIE, first)
    for extra in ({"model": "second"}, {"project": "other"}, {"confirmed": 1}, {"confirmed": False}):
        assert (await client.post(_CONFIRM, json=confirm | extra)).status_code == 422
    assert (await client.post(_CONFIRM, json={"ref": confirm["ref"]})).status_code == 422
    fresh = await client.post(_PREVIEW, json=claim)
    assert fresh.status_code == 200 and fresh.json()["ref"] != confirm["ref"]
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 404
    await _start(client)
    assert (await client.post(_CONFIRM, json=confirm | {"ref": fresh.json()["ref"]})).status_code == 404
    async with SessionLocal() as db:
        assert not await db.scalar(select(ModelSource))


@pytest.mark.parametrize(
    "change",
    ["policy", "grant", "subject", "project", "inventory", "admin", "flush", "expiry", "missing_expiry", "paused"],
)
async def test_authority_loss_preserves_account_and_rejects_setup(enrolled, change, monkeypatch):
    client, path, _, confirm = enrolled
    if change == "policy":
        path.unlink()
    elif change == "expiry":
        loop = asyncio.get_running_loop()
        original = loop.time
        monkeypatch.setattr(loop, "time", lambda: original() + 301)
    elif change != "flush":
        async with SessionLocal() as db, db.begin():
            if change == "inventory":
                await db.execute(
                    delete(ProviderAccountModelCapability).where(
                        ProviderAccountModelCapability.upstream_model == _NATIVE
                    )
                )
            elif change == "admin":
                await db.execute(update(DashboardUser).values(session_generation=1))
            else:
                field = {
                    "grant": {"access_token_encrypted": b"replaced"},
                    "subject": {"identity_subject": _SUBJECT.lower()},
                    "project": {"provider_project_id": "project-two"},
                    "missing_expiry": {"access_expires_at": None},
                    "paused": {"state": "paused"},
                }
                await db.execute(update(ProviderAccount).values(**field[change]))

    def withdraw(db, context):
        if change == "flush" and any(isinstance(row, ModelSourceModel) for row in db.new):
            path.unlink()

    event.listen(Session, "after_flush", withdraw)
    try:
        result = await client.post(_CONFIRM, json=confirm)
    finally:
        event.remove(Session, "after_flush", withdraw)
    if change == "admin":
        assert result.status_code in (401, 403)
    elif change == "expiry":
        assert result.status_code == 404
    else:
        assert result.status_code == 409
        reason = "gemini_api_not_approved" if change in ("policy", "flush") else "gemini_model_unavailable"
        assert result.json()["error"]["code"] == reason
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        assert await db.scalar(select(ProviderAccount)) is not None
        assert not await db.scalar(select(ModelSource))
        assert not await db.scalar(select(ModelSourceModel))
        assert not await db.scalar(select(AuditLog).where(AuditLog.action == _AUDIT))


@pytest.mark.parametrize("mode", ["assigned", "restricted", "other_project", "identical", "disabled", "alias"])
async def test_guarded_setup_respects_existing_operator_choices(enrolled, mode):
    client, _, claim, confirm = enrolled
    target = "other-project" if mode == "other_project" else _PROJECT
    source_id = gemini_source_id(target)
    same = mode in ("identical", "disabled", "alias")
    old_name = _PUBLIC if mode in ("identical", "disabled") else "gemini/earlier"
    native = _NATIVE if same else "second"
    async with SessionLocal() as db, db.begin():
        row = await db.scalar(select(ProviderAccount))
        assert row is not None
        owner = ServingOwner.from_grant(
            row.provider_key,
            row.account_key,
            row.last_refresh,
            row.access_token_encrypted,
            _PROJECT,
            identity_subject=row.identity_subject,
        )
        db.add(
            ModelSource(
                id=source_id,
                kind="gemini_api",
                name="Custom",
                base_url=GEMINI_API_BASE,
                supports_responses=True,
                supports_chat_completions=False,
                models=[
                    ModelSourceModel(
                        model=old_name,
                        raw_metadata_json=json.dumps({"upstream_model": native}),
                        input_per_1m=7,
                        is_enabled=mode != "disabled",
                    )
                ],
            )
        )
    await _key(SessionLocal, source_id)
    if mode == "restricted":
        async with SessionLocal() as db, db.begin():
            await db.execute(update(ApiKey).values(allowed_models=json.dumps([_PUBLIC])))

    async def approved(current):
        assert current == owner
        return _PROJECT

    project = GeminiProjectSource(owner, SessionLocal, approved)
    before = await project.discover(_KEY)
    if mode == "assigned":
        assert [entry.name for entry in before] == [old_name]
    result = await client.post(_CONFIRM, json=confirm)
    if mode in ("other_project", "identical"):
        assert result.status_code == 200 and result.json() == {"status": "prepared", "model": _PUBLIC}
    else:
        reason = {"disabled": "gemini_source_disabled", "alias": "gemini_source_conflict"}.get(
            mode, "gemini_source_assigned"
        )
        assert result.status_code == 409 and result.json()["error"]["code"] == reason
        assert (await client.post(_CONFIRM, json=confirm)).status_code == 404
        assert (await client.post(_PREVIEW, json=claim)).json()["ref"] != confirm["ref"]
    assert await project.discover(_KEY) == before
    if mode != "identical":
        with pytest.raises(ModelSourceForwardingError) as denied:
            await project.select(_KEY, _PUBLIC, "conversation")
        assert _code(denied.value) == "gemini_model_unavailable"
    async with SessionLocal() as db:
        saved = await db.get(ModelSource, source_id)
        assert saved is not None
        (old,) = saved.models
        assert saved.name == "Custom" and old.model == old_name and old.input_per_1m == 7
        assert old.is_enabled == (mode != "disabled")
        assert list(await db.scalars(select(ApiKeyModelSourceAssignment.source_id))) == [source_id]
        if mode == "other_project":
            added = await db.get(ModelSource, gemini_source_id(_PROJECT))
            assert added is not None
            assert [entry.model for entry in added.models] == [_PUBLIC]
