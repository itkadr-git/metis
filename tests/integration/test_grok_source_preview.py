from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.clients import grok
from app.db.models import ModelSource, ProviderAccountModelCapability, ProviderAccountModelSync
from app.db.session import SessionLocal
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from tests.integration.test_grok_device_onboarding_api import MANUAL_ONBOARD_PAYLOAD, ONBOARD_URL, SYNC_URL
from tests.integration.test_model_source_grok_config import _create_grok_source, _grok_model

pytestmark = pytest.mark.integration
_PREVIEW = f"{SYNC_URL}/preview"
_ACCOUNT = {"accountKey": "manual-key"}
_ALPHA = grok.GrokModelInfo("alpha", "Alpha", 8192, 1024)
_BETA = grok.GrokModelInfo("beta", "Beta")


@pytest.fixture
async def catalog(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    discover = AsyncMock(return_value=[_ALPHA, _BETA])
    monkeypatch.setattr(grok, "list_grok_models", discover)
    return discover


async def _preview(client: AsyncClient, **options: str) -> dict:
    response = await client.post(_PREVIEW, json={**_ACCOUNT, **options})
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    for private in (
        "manual-access-secret",
        "manual-refresh-secret",
        "upstream_model",
        "rawMetadataJson",
        "private-note",
        "cli-chat-proxy",
    ):
        assert private not in response.text
    return response.json()


async def _stored(client: AsyncClient) -> tuple:
    sources = (await client.get("/api/model-sources/")).json()["sources"]
    accounts = (await client.get("/api/provider-accounts?provider=grok")).json()["accounts"]
    assignments = (await client.get("/api/api-keys/")).json()
    async with SessionLocal() as session:
        attempts = await session.execute(select(ProviderAccountModelSync.attempt_id, ProviderAccountModelSync.status))
        models = await session.scalars(select(ProviderAccountModelCapability.upstream_model))
        return sources, accounts, assignments, attempts.all(), sorted(models)


@pytest.mark.asyncio
async def test_preview_repeat_and_sync_agree_without_writing_a_source(async_client: AsyncClient, catalog: AsyncMock):
    before = await _stored(async_client)
    first = await _preview(async_client)
    assert first["status"] == "ready" and first["revision"]
    assert first["action"] == "create" and first["sourceId"] == GROK_MANAGED_SOURCE_ID
    assert first["addedModels"] == ["grok/alpha", "grok/beta"]
    assert first["retainedModels"] == first["conflicts"] == first["candidates"] == []
    catalog.return_value = [_BETA, _ALPHA]
    assert await _preview(async_client) == first
    assert await _stored(async_client) == before
    result = await async_client.post(SYNC_URL, json=_ACCOUNT)
    assert result.status_code == 200 and result.json()["models"] == first["addedModels"]
    configured = await _stored(async_client)
    again = await _preview(async_client)
    assert again["status"] == "ready" and again["revision"] != first["revision"]
    assert again["action"] == "reuse" and again["addedModels"] == []
    assert again["retainedModels"] == first["addedModels"]
    assert await _stored(async_client) == configured


@pytest.mark.asyncio
async def test_preview_keeps_manual_alias_prices_assignments_and_disabled_rows(
    async_client: AsyncClient, catalog: AsyncMock
):
    alias = {
        **_grok_model("grok/local", "alpha"),
        "displayName": "Keep me",
        "rawMetadataJson": json.dumps({"upstream_model": "alpha", "note": "private-note"}),
        "inputPer1M": 12.5,
        "cachedInputPer1M": 1.25,
    }
    rows = [alias, {**_grok_model("grok/blocked", "beta"), "isEnabled": False}, _grok_model("grok/other", "other")]
    source = await _create_grok_source(async_client, name="Manual", models=rows)
    priced = next(row for row in source["models"] if row["model"] == "grok/local")
    assert (priced["displayName"], priced["inputPer1M"], priced["cachedInputPer1M"]) == ("Keep me", 12.5, 1.25)
    created = await async_client.post("/api/api-keys/", json={"name": "existing", "assignedSourceIds": [source["id"]]})
    assert created.status_code == 200
    catalog.return_value = [_BETA, _ALPHA, grok.GrokModelInfo("new", "New")]
    before = await _stored(async_client)
    plan = await _preview(async_client)
    assert plan["status"] == "ready" and plan["action"] == "adopt"
    assert plan["sourceId"] == source["id"]
    assert plan["retainedModels"] == ["grok/local"]
    assert plan["disabledModels"] == ["grok/blocked"]
    assert plan["unconfirmedModels"] == ["grok/other"]
    assert plan["addedModels"] == ["grok/new"]
    assert await _stored(async_client) == before
    updated = await async_client.patch(
        f"/api/model-sources/{source['id']}", json={"models": [{**alias, "inputPer1M": 4}, *rows[1:]]}
    )
    assert updated.status_code == 200
    assert (await _preview(async_client))["revision"] != plan["revision"]


@pytest.mark.asyncio
async def test_preview_requires_selection_without_touching_either_source(async_client: AsyncClient, catalog: AsyncMock):
    first = await _create_grok_source(async_client, name="Manual A", models=[_grok_model("grok/a", "alpha")])
    second = await _create_grok_source(async_client, name="Manual B", models=[_grok_model("grok/b", "beta")])
    before = await _stored(async_client)
    plan = await _preview(async_client)
    assert plan["status"] == "choose_source" and plan["revision"] is None and plan["sourceId"] is None
    assert [candidate["id"] for candidate in plan["candidates"]] == sorted([first["id"], second["id"]])
    assert {candidate["name"] for candidate in plan["candidates"]} == {"Manual A", "Manual B"}
    assert (await _preview(async_client, sourceId="gone"))["status"] == "source_missing"
    catalog.assert_not_awaited()
    a = await _preview(async_client, sourceId=first["id"])
    b = await _preview(async_client, sourceId=second["id"])
    assert a["retainedModels"] == ["grok/a"] and a["addedModels"] == ["grok/beta"]
    assert b["retainedModels"] == ["grok/b"] and b["addedModels"] == ["grok/alpha"]
    assert a["revision"] and b["revision"] and a["revision"] != b["revision"]
    assert await _stored(async_client) == before


@pytest.mark.asyncio
async def test_disabled_source_and_stale_selection_never_propose_creation(
    async_client: AsyncClient, catalog: AsyncMock
):
    missing = await _preview(async_client, sourceId="gone")
    assert missing["status"] == "source_missing" and missing["revision"] is None
    source = await _create_grok_source(async_client)
    disabled = await async_client.patch(f"/api/model-sources/{source['id']}", json={"isEnabled": False})
    assert disabled.status_code == 200
    before = await _stored(async_client)
    plan = await _preview(async_client)
    assert plan["status"] == "source_disabled" and plan["revision"] is None
    assert plan["candidates"][0]["isEnabled"] is False
    assert await _stored(async_client) == before
    catalog.assert_not_awaited()


@pytest.mark.asyncio
async def test_incompatible_source_is_not_used_for_discovery(async_client: AsyncClient, catalog: AsyncMock):
    source = await _create_grok_source(async_client)
    async with SessionLocal() as session:
        row = await session.get(ModelSource, source["id"])
        assert row is not None
        row.base_url = "https://example.invalid/private-note"
        await session.commit()
    plan = await _preview(async_client)
    assert plan["status"] == "source_invalid" and plan["revision"] is None
    assert plan["candidates"][0]["compatible"] is False
    catalog.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_conflict_does_not_redirect_or_overwrite_a_mapping(async_client: AsyncClient, catalog: AsyncMock):
    await _create_grok_source(async_client, models=[_grok_model("grok/alpha", "beta")])
    before = await _stored(async_client)
    plan = await _preview(async_client)
    assert plan["status"] == "model_conflict" and plan["revision"] is None
    assert plan["conflicts"] == ["grok/alpha"] and plan["addedModels"] == []
    assert await _stored(async_client) == before


@pytest.mark.asyncio
async def test_preview_discards_the_catalog_if_source_changes_during_discovery(
    async_client: AsyncClient, catalog: AsyncMock
):
    source = await _create_grok_source(async_client)

    async def change_source(**_kwargs: object) -> list[grok.GrokModelInfo]:
        response = await async_client.patch(f"/api/model-sources/{source['id']}", json={"name": "Changed"})
        assert response.status_code == 200
        return [_ALPHA]

    catalog.side_effect = change_source
    plan = await _preview(async_client)
    assert plan["status"] == "superseded" and plan["revision"] is None and plan["addedModels"] == []
    sources, _, _, attempts, inventory = await _stored(async_client)
    assert sources[0]["name"] == "Changed" and attempts == inventory == []
