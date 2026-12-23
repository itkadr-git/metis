from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import require_dashboard_admin_access, require_dashboard_write_access
from app.core.clients import grok
from app.db.models import AuditLog, Base, ModelSourceModel, ProviderAccountModelCapability, ProviderAccountModelSync
from app.db.session import SessionLocal
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from tests.integration.test_grok_device_onboarding_api import (
    MANUAL_ONBOARD_PAYLOAD,
    ONBOARD_URL,
    SYNC_URL,
    _deny_admin,
    _deny_write,
    _sync,
)
from tests.integration.test_grok_source_preview import _ALPHA, _BETA, _preview
from tests.integration.test_grok_source_preview import catalog as preview_catalog
from tests.integration.test_model_source_grok_config import _create_grok_source, _grok_model
from tests.integration.test_provider_accounts_api import _set_state

catalog = preview_catalog
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_APPLY_URL = f"{SYNC_URL}/apply"
_ACCOUNT_KEY = str(MANUAL_ONBOARD_PAYLOAD["accountKey"])
_REPLACEMENT = "replacement-apply-fixture-secret"
_PRIVATE_DISPLAY = "synthetic private catalog display"
_FRESH = grok.GrokModelInfo("fresh", "Fresh")
_LATE = grok.GrokModelInfo("late", _PRIVATE_DISPLAY)


async def _confirmation(client: AsyncClient, **options: str) -> dict[str, str]:
    plan = await _preview(client, **options)
    assert plan["status"] == "ready" and plan["sourceId"] and plan["revision"]
    if plan["action"] == "create":
        assert plan["sourceId"] == GROK_MANAGED_SOURCE_ID
    return {"accountKey": _ACCOUNT_KEY, "sourceId": plan["sourceId"], "revision": plan["revision"]}


async def _stored() -> dict[str, list[Any]]:
    # Compare complete rows, including the grant, mapping settings and the durable owner.
    async with SessionLocal() as session:
        snapshot = {}
        for name in (
            "provider_accounts",
            "provider_account_model_sync",
            "provider_account_model_capabilities",
            "model_sources",
            "model_source_models",
            "provider_model_source_bindings",
            "api_key_model_sources",
        ):
            table = Base.metadata.tables[name]
            snapshot[name] = list(await session.execute(select(table).order_by(*table.primary_key.columns)))
        return snapshot


def _assert_error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


async def _assert_private(response: Response, payload: dict[str, str], caplog: pytest.LogCaptureFixture) -> None:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        details = await session.scalars(select(AuditLog.details))
        evidence = str([response.text, caplog.text, *details])
    for private in (
        MANUAL_ONBOARD_PAYLOAD["accessToken"],
        MANUAL_ONBOARD_PAYLOAD["refreshToken"],
        _REPLACEMENT,
        _PRIVATE_DISPLAY,
        payload["revision"],
    ):
        assert private not in evidence


@pytest.mark.parametrize(
    ("dependency", "deny", "error_code"),
    [
        (require_dashboard_admin_access, _deny_admin, "permission_denied"),
        (require_dashboard_write_access, _deny_write, "read_only_access"),
    ],
    ids=["admin", "write"],
)
async def test_apply_requires_dashboard_permissions(
    async_client: AsyncClient, app_instance: FastAPI, catalog: AsyncMock, dependency, deny, error_code: str
):
    payload = await _confirmation(async_client)
    before = await _stored()
    catalog.reset_mock()
    app_instance.dependency_overrides[dependency] = deny()
    try:
        response = await async_client.post(_APPLY_URL, json=payload)
    finally:
        app_instance.dependency_overrides.pop(dependency)
    _assert_error(response, 403, error_code)
    catalog.assert_not_awaited()
    assert await _stored() == before


async def test_apply_rejects_invalid_fields_and_unknown_account(async_client: AsyncClient, catalog: AsyncMock):
    payload = await _confirmation(async_client)
    before = await _stored()
    catalog.reset_mock()
    for field in payload:
        invalid = {name: value for name, value in payload.items() if name != field}
        _assert_error(await async_client.post(_APPLY_URL, json=invalid), 422, "validation_error")
        for value in (None, "", "   ", 123):
            _assert_error(await async_client.post(_APPLY_URL, json={**payload, field: value}), 422, "validation_error")
    _assert_error(await async_client.post(_APPLY_URL, json={**payload, "models": []}), 422, "validation_error")
    _assert_error(
        await async_client.post(_APPLY_URL, json={**payload, "accountKey": "unknown"}),
        404,
        "provider_account_not_found",
    )
    catalog.assert_not_awaited()
    assert await _stored() == before


@pytest.mark.parametrize("change", ["source", "catalog", "catalog_metadata", "last_attempt"])
async def test_apply_rejects_stale_preview(
    async_client: AsyncClient, catalog: AsyncMock, change: str, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    assert (await _sync(async_client, _ACCOUNT_KEY))["status"] == "configured"
    payload = await _confirmation(async_client)
    if change == "source":
        updated = await async_client.patch(f"/api/model-sources/{payload['sourceId']}", json={"name": "Changed"})
        assert updated.status_code == 200, updated.text
    elif change == "catalog":
        catalog.return_value = [_ALPHA, _BETA, _FRESH]
    elif change == "catalog_metadata":
        catalog.return_value = [grok.GrokModelInfo("alpha", _PRIVATE_DISPLAY, 16384, 1024), _BETA]
    else:
        assert (await _sync(async_client, _ACCOUNT_KEY))["status"] == "configured"
    assert (await _confirmation(async_client))["revision"] != payload["revision"]
    before = await _stored()
    response = await async_client.post(_APPLY_URL, json=payload)
    _assert_error(response, 409, "grok_preview_changed")
    assert await _stored() == before
    await _assert_private(response, payload, caplog)


async def test_apply_revision_is_bound_to_the_reviewed_source(async_client: AsyncClient, catalog: AsyncMock):
    first = await _create_grok_source(async_client, name="Manual A", models=[_grok_model("grok/a", "alpha")])
    second = await _create_grok_source(async_client, name="Manual B", models=[_grok_model("grok/b", "beta")])
    key = await async_client.post("/api/api-keys/", json={"name": "existing", "assignedSourceIds": [first["id"]]})
    assert key.status_code == 200, key.text
    payload = await _confirmation(async_client, sourceId=first["id"])
    other = await _confirmation(async_client, sourceId=second["id"])
    assert other["revision"] != payload["revision"]
    before = await _stored()
    response = await async_client.post(_APPLY_URL, json={**payload, "sourceId": other["sourceId"]})
    _assert_error(response, 409, "grok_preview_changed")
    assert await _stored() == before


@pytest.mark.parametrize("change", ["replace_grant", "pause", "newer_sync"])
async def test_apply_discards_catalog_when_account_facts_change(
    async_client: AsyncClient, catalog: AsyncMock, change: str, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    assert (await _sync(async_client, _ACCOUNT_KEY))["status"] == "configured"
    catalog.return_value = [_ALPHA, _BETA, _LATE]
    payload = await _confirmation(async_client)
    before = await _stored()
    catalog.reset_mock()
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_catalog(**_kwargs: object) -> list[grok.GrokModelInfo]:
        if started.is_set():
            return [_FRESH]
        started.set()
        await release.wait()
        return [_ALPHA, _BETA, _LATE]

    catalog.side_effect = delayed_catalog
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        late = group.create_task(async_client.post(_APPLY_URL, json=payload))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert await _stored() == before
            if change == "replace_grant":
                replacement = {**MANUAL_ONBOARD_PAYLOAD, "accessToken": _REPLACEMENT}
                response = await async_client.post(ONBOARD_URL, json=replacement)
                assert response.status_code == 200, response.text
            elif change == "pause":
                response = await _set_state(async_client, "grok", _ACCOUNT_KEY, "paused")
                assert response.status_code == 200 and response.json()["changed"] is True
            else:
                fresh = await _sync(async_client, _ACCOUNT_KEY)
                assert fresh["status"] == "configured" and fresh["models"] == ["grok/fresh"]
            before_release = await _stored()
            assert before_release != before
        finally:
            release.set()

    response = late.result()
    _assert_error(response, 409, "grok_preview_changed")
    assert catalog.await_count == (2 if change == "newer_sync" else 1)
    assert await _stored() == before_release
    await _assert_private(response, payload, caplog)


async def test_concurrent_apply_same_revision_commits_once(
    async_client: AsyncClient, catalog: AsyncMock, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    payload = await _confirmation(async_client)
    assert payload["sourceId"] == GROK_MANAGED_SOURCE_ID
    before = await _stored()
    catalog.reset_mock()
    both_started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def delayed_catalog(**_kwargs: object) -> list[grok.GrokModelInfo]:
        nonlocal calls
        calls += 1
        if calls == 2:
            both_started.set()
        await release.wait()
        return [_ALPHA, _BETA]

    catalog.side_effect = delayed_catalog
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        tasks = [group.create_task(async_client.post(_APPLY_URL, json=payload)) for _ in range(2)]
        try:
            await asyncio.wait_for(both_started.wait(), timeout=5)
            assert await _stored() == before
        finally:
            release.set()

    success, conflict = sorted((task.result() for task in tasks), key=lambda response: response.status_code)
    assert success.status_code == 200, success.text
    _assert_error(conflict, 409, "grok_preview_changed")
    setup = success.json()
    assert setup == {
        "status": "configured",
        "sourceId": payload["sourceId"],
        "models": ["grok/alpha", "grok/beta"],
        "lastSuccessAt": setup["lastSuccessAt"],
    }
    assert setup["lastSuccessAt"]
    assert catalog.await_count == 2
    after = await _stored()
    assert after["provider_accounts"] == before["provider_accounts"]
    assert after["api_key_model_sources"] == before["api_key_model_sources"]
    assert len(after["model_sources"]) == len(after["provider_model_source_bindings"]) == 1
    assert len(after["provider_account_model_sync"]) == 1
    async with SessionLocal() as session:
        binding = Base.metadata.tables["provider_model_source_bindings"]
        owners = await session.execute(select(binding.c.provider_key, binding.c.source_id))
        assert owners.all() == [("grok", payload["sourceId"])]
        sync = await session.get(ProviderAccountModelSync, ("grok", _ACCOUNT_KEY))
        assert sync is not None and sync.status == "configured"
        inventory = await session.scalars(select(ProviderAccountModelCapability.upstream_model))
        assert sorted(inventory) == ["alpha", "beta"]
        mappings = await session.execute(select(ModelSourceModel.source_id, ModelSourceModel.model))
        assert sorted(mappings.all()) == [(payload["sourceId"], name) for name in setup["models"]]
    await _assert_private(success, payload, caplog)
    await _assert_private(conflict, payload, caplog)
