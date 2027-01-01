from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.auth.dashboard_access import Permission, guest_principal
from app.core.clients import grok
from app.db.models import ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.modules.read_snapshots.service import SnapshotReader
from tests.integration.test_dashboard_permission_gates import _principal_without, _use_principal
from tests.integration.test_grok_client_catalog import (
    _OTHER,
    _PRIVATE,
    _PUBLIC,
    _SYNC,
    _configure,
    _grok_ids,
    _key,
    _mapping,
)
from tests.integration.test_grok_source_apply import _apply
from tests.integration.test_grok_source_apply import discover as discover
from tests.integration.test_grok_source_preview import _preview
from tests.integration.test_model_source_grok_config import _create_grok_source, _grok_model
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PATH = "/api/dashboard/overview"
_FIELD = "grokUnsupportedModels"
_NEVER = "grok/unsupported"


async def _check_overview(client: AsyncClient, missing: list[str] | None, *, reauth: int = 0) -> None:
    await prepare_read_snapshot(_PATH)
    for timeframe in ("1d", "7d", "30d"):
        response = await client.get(_PATH, params={"timeframe": timeframe})
        assert response.status_code == 200
        pool = response.json()["summary"]["pool"]
        assert pool["totalAccounts"] == pool["reauthRequiredAccounts"] == 0
        assert pool["grokReauthRequiredAccounts"] == reauth
        if missing is None:
            assert _FIELD not in pool
        else:
            assert pool[_FIELD] == missing
        for private in (
            _PRIVATE,
            "private-",
            "never-observed",
            "upstream_model",
            "src_grok_subscription",
            "fixture-first",
        ):
            assert private not in response.text


async def test_overview_tracks_pool_support_independently_of_key_policy(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    source_id = await _configure(async_client, monkeypatch)
    _, allowed = await _key(async_client, "assigned", assignedSourceIds=[source_id])
    _, restricted = await _key(async_client, "unscoped")
    for key, state, visible, missing in (
        ("first", "paused", [_PUBLIC, _OTHER], [_NEVER]),
        ("second", "paused", [], [_PUBLIC, _OTHER, _NEVER]),
        ("first", "active", [_PUBLIC, _OTHER], [_NEVER]),
    ):
        transition = await async_client.post(f"/api/provider-accounts/grok/{key}/state", json={"state": state})
        assert transition.status_code == 200
        assert _grok_ids((await async_client.get("/v1/models", headers=allowed)).json()["data"]) == visible
        assert _grok_ids((await async_client.get("/v1/models", headers=restricted)).json()["data"]) == []
        assert _grok_ids((await async_client.get("/api/models")).json()["models"]) == visible
        await _check_overview(async_client, missing)
    async with SessionLocal() as session, session.begin():
        account = await session.get(ProviderAccount, ("grok", "first"))
        assert account is not None
        account.access_expires_at = datetime(2000, 1, 1)
    await _check_overview(async_client, [_PUBLIC, _OTHER, _NEVER], reauth=1)
    assert isinstance(grok.list_grok_models, AsyncMock) and grok.list_grok_models.await_count == 2


async def test_coverage_uses_last_success_on_the_current_grant(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    await _configure(async_client, monkeypatch)
    assert (await async_client.delete("/api/provider-accounts/grok/second")).status_code == 200
    inventory = grok.list_grok_models
    assert isinstance(inventory, AsyncMock)
    body = {"accountKey": "first"}
    inventory.side_effect = grok.GrokUpstreamError("http_503", "private-failure", 503)
    assert (await async_client.post(_SYNC, json=body)).json()["status"] == "catalog_unavailable"
    await _check_overview(async_client, [_NEVER])
    inventory.side_effect = None
    inventory.return_value = [grok.GrokModelInfo("secondary", "Secondary")]
    assert (await async_client.post(_SYNC, json=body)).json()["status"] == "configured"
    await _check_overview(async_client, [_PUBLIC, _NEVER])
    inventory.side_effect = grok.GrokUpstreamError("http_403", "private-failure", 403)
    assert (await async_client.post(_SYNC, json=body)).json()["status"] == "reauth_required"
    await _check_overview(async_client, [_PUBLIC, _OTHER, _NEVER], reauth=1)
    assert inventory.await_count == 5


async def test_invalid_mapping_withholds_measurement_without_breaking_overview(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    source_id = await _configure(async_client, monkeypatch)
    disabled = await _create_grok_source(async_client, name="Disabled")
    path = f"/api/model-sources/{disabled['id']}"
    assert (await async_client.patch(path, json={"isEnabled": False})).status_code == 200
    await _check_overview(async_client, [_NEVER])
    async with SessionLocal() as session, session.begin():
        source = await session.get(ModelSource, source_id)
        assert source is not None
        source.models[0].raw_metadata_json = "[" * 5000 + "]" * 5000
    await _check_overview(async_client, None)
    assert not _grok_ids((await async_client.get("/api/models")).json()["models"])


async def test_only_selected_enabled_streaming_mappings_are_measured(async_client: AsyncClient, discover: AsyncMock):
    await _create_grok_source(async_client, name="Manual", models=[_grok_model("grok/unselected", "other")])
    await _check_overview(async_client, None)
    chosen = await _create_grok_source(async_client, name="Selected", models=[_mapping()])
    await _check_overview(async_client, None)
    plan = await _preview(async_client, sourceId=chosen["id"])
    assert (await _apply(async_client, plan)).status_code == 200
    await _check_overview(async_client, [_PUBLIC])
    path = f"/api/model-sources/{chosen['id']}"
    for change, missing in (
        ({"models": [_mapping(isEnabled=False)]}, []),
        ({"models": [_mapping(supportsStreaming=False)]}, []),
        ({"models": [_mapping()], "isEnabled": False}, None),
    ):
        assert (await async_client.patch(path, json=change)).status_code == 200
        await _check_overview(async_client, missing)
    assert (await async_client.delete(path)).status_code == 204
    await _check_overview(async_client, None)
    assert discover.await_count == 2


async def test_shared_snapshot_hides_coverage_per_reader(
    app_instance: FastAPI, async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    await _configure(async_client, monkeypatch)
    await _check_overview(async_client, [_NEVER])
    assert (await async_client.delete("/api/provider-accounts/grok/first")).status_code == 200
    assert (await async_client.delete("/api/provider-accounts/grok/second")).status_code == 200
    for principal in (
        guest_principal(),
        _principal_without(Permission.ACCOUNTS_WRITE),
        _principal_without(Permission.CONVERSATIONS_READ),
        replace(_principal_without(), role_slug="custom"),
    ):
        with monkeypatch.context() as scoped:
            _use_principal(app_instance, scoped, principal)
            response = await async_client.get(_PATH)
            assert response.status_code == 200 and _FIELD not in response.json()["summary"]["pool"]
            assert _NEVER not in response.text
    async with SessionLocal() as session:
        viewer = await SnapshotReader(session).dashboard(timeframe="7d", redact_identity=True)
        assert _FIELD not in str(viewer)
    response = await async_client.get(_PATH)
    assert response.json()["summary"]["pool"][_FIELD] == [_NEVER]
    await _check_overview(async_client, [_PUBLIC, _OTHER, _NEVER])
