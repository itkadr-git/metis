from __future__ import annotations

import asyncio
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.core.auth.dependencies import require_dashboard_admin_access, require_dashboard_write_access
from app.core.clients import grok
from app.db.models import ProviderAccountModelCapability, ProviderAccountModelSync
from app.db.session import SessionLocal
from tests.integration.test_grok_device_onboarding_api import (
    MANUAL_ONBOARD_PAYLOAD,
    ONBOARD_URL,
    SYNC_URL,
    _deny_admin,
    _deny_write,
    _sync,
)
from tests.integration.test_provider_accounts_api import _set_state

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_PREVIEW_URL = f"{SYNC_URL}/preview"
_ACCOUNT_KEY = str(MANUAL_ONBOARD_PAYLOAD["accountKey"])
_ACCOUNT = {"accountKey": _ACCOUNT_KEY}
_PUBLISHED = grok.GrokModelInfo("published", "Published")
_FRESH = grok.GrokModelInfo("fresh", "Fresh")
_STALE = grok.GrokModelInfo("stale", "Stale")
_PROVIDER_TEXT = "synthetic private provider error body"


@pytest.fixture
async def catalog(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    discover = AsyncMock(return_value=[_PUBLISHED])
    monkeypatch.setattr(grok, "list_grok_models", discover)
    response = await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)
    assert response.status_code == 200, response.text
    discover.assert_not_awaited()
    return discover


def _assert_blocked(response: Response, status: str) -> None:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == status
    assert body["revision"] is None
    assert body["addedModels"] == []


async def _published_state(client: AsyncClient) -> tuple[Any, ...]:
    accounts = await client.get("/api/provider-accounts?provider=grok")
    sources = await client.get("/api/model-sources/")
    assert accounts.status_code == sources.status_code == 200
    async with SessionLocal() as session:
        sync = ProviderAccountModelSync
        attempt = await session.execute(
            select(sync.attempt_id, sync.status, sync.last_success_at).where(
                sync.provider_key == "grok", sync.account_key == _ACCOUNT_KEY
            )
        )
        capability = ProviderAccountModelCapability
        inventory = await session.scalars(
            select(capability.upstream_model).where(
                capability.provider_key == "grok", capability.account_key == _ACCOUNT_KEY
            )
        )
        return accounts.json(), sources.json(), attempt.one_or_none(), sorted(inventory)


@pytest.mark.parametrize(
    ("dependency", "deny", "error_code"),
    [
        (require_dashboard_admin_access, _deny_admin, "permission_denied"),
        (require_dashboard_write_access, _deny_write, "read_only_access"),
    ],
    ids=["admin", "write"],
)
async def test_preview_requires_dashboard_permissions(
    async_client: AsyncClient, app_instance: FastAPI, catalog: AsyncMock, dependency, deny, error_code: str
):
    app_instance.dependency_overrides[dependency] = deny()
    try:
        response = await async_client.post(_PREVIEW_URL, json=_ACCOUNT)
    finally:
        app_instance.dependency_overrides.pop(dependency)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == error_code
    catalog.assert_not_awaited()


async def test_preview_rejects_invalid_fields_and_unknown_account(async_client: AsyncClient, catalog: AsyncMock):
    for payload in ({}, {"accountKey": ""}, {"accountKey": "   "}, {**_ACCOUNT, "sourceId": "   "}):
        response = await async_client.post(_PREVIEW_URL, json=payload)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "validation_error"
    response = await async_client.post(_PREVIEW_URL, json={"accountKey": "unknown", "sourceId": None})
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "provider_account_not_found"
    catalog.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (401, "reauth_required"),
        (403, "reauth_required"),
        (503, "catalog_unavailable"),
        ("transport", "catalog_unavailable"),
        ("empty", "catalog_unavailable"),
    ],
)
async def test_preview_catalog_failure_preserves_published_state(
    async_client: AsyncClient, catalog: AsyncMock, failure: int | Literal["transport", "empty"], status: str
):
    assert (await _sync(async_client, _ACCOUNT_KEY))["status"] == "configured"
    before = await _published_state(async_client)
    catalog.reset_mock()
    if isinstance(failure, int):
        catalog.side_effect = grok.GrokUpstreamError(f"http_{failure}", _PROVIDER_TEXT, failure)
    elif failure == "transport":
        catalog.side_effect = grok.GrokUpstreamError("transport_error", _PROVIDER_TEXT)
    else:
        catalog.return_value = []

    response = await async_client.post(_PREVIEW_URL, json=_ACCOUNT)
    _assert_blocked(response, status)
    assert _PROVIDER_TEXT not in response.text
    catalog.assert_awaited_once()
    assert await _published_state(async_client) == before


async def test_preview_skips_provider_when_account_is_paused(async_client: AsyncClient, catalog: AsyncMock):
    paused = await _set_state(async_client, "grok", _ACCOUNT_KEY, "paused")
    assert paused.status_code == 200 and paused.json()["account"]["state"] == "paused"
    _assert_blocked(await async_client.post(_PREVIEW_URL, json=_ACCOUNT), "account_inactive")
    catalog.assert_not_awaited()


@pytest.mark.parametrize("change", ["replace_grant", "pause", "newer_sync"])
async def test_preview_discards_catalog_when_account_facts_change(
    async_client: AsyncClient, catalog: AsyncMock, change: str
):
    assert (await _sync(async_client, _ACCOUNT_KEY))["status"] == "configured"
    catalog.reset_mock()
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_catalog(**_kwargs: object) -> list[grok.GrokModelInfo]:
        if started.is_set():
            return [_FRESH]
        started.set()
        await release.wait()
        return [_STALE]

    catalog.side_effect = delayed_catalog
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        late = group.create_task(async_client.post(_PREVIEW_URL, json=_ACCOUNT))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            if change == "replace_grant":
                replacement = {**MANUAL_ONBOARD_PAYLOAD, "accessToken": "replaced-preview-fixture"}
                response = await async_client.post(ONBOARD_URL, json=replacement)
                assert response.status_code == 200, response.text
            elif change == "pause":
                response = await _set_state(async_client, "grok", _ACCOUNT_KEY, "paused")
                assert response.status_code == 200 and response.json()["changed"] is True
            else:
                fresh = await _sync(async_client, _ACCOUNT_KEY)
                assert fresh["status"] == "configured" and fresh["models"] == ["grok/fresh"]
            before_release = await _published_state(async_client)
        finally:
            release.set()

    _assert_blocked(late.result(), "superseded")
    assert catalog.await_count == (2 if change == "newer_sync" else 1)
    assert await _published_state(async_client) == before_release
