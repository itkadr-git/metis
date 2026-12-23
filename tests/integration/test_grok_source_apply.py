from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, Response

from app.core.clients import grok
from app.modules.model_sources.grok_catalog_repository import GrokCatalogRepository
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _grok_ids, _key
from tests.integration.test_grok_device_onboarding_api import MANUAL_ONBOARD_PAYLOAD, ONBOARD_URL, SYNC_URL, _audit_rows
from tests.integration.test_grok_source_preview import _ACCOUNT, _ALPHA, _BETA, _preview, _stored
from tests.integration.test_model_source_grok_config import _create_grok_source, _grok_model

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_APPLY = f"{SYNC_URL}/apply"
_EVENT = "grok_provider_catalog_applied"


@pytest.fixture
async def discover(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    catalog = AsyncMock(return_value=[_ALPHA, _BETA])
    monkeypatch.setattr(grok, "list_grok_models", catalog)
    return catalog


async def _apply(client: AsyncClient, plan: dict[str, Any]) -> Response:
    assert plan["status"] == "ready"
    return await client.post(_APPLY, json={**_ACCOUNT, "sourceId": plan["sourceId"], "revision": plan["revision"]})


async def test_apply_creates_once_and_rejects_replay(async_client: AsyncClient, discover: AsyncMock):
    plan = await _preview(async_client)
    result = await _apply(async_client, plan)
    assert result.status_code == 200 and result.json()["status"] == "configured"
    assert result.json()["sourceId"] == GROK_MANAGED_SOURCE_ID
    assert result.json()["models"] == plan["addedModels"]
    assert "no-store" in result.headers["cache-control"]
    before = await _stored(async_client)
    assert len(before[0]) == 1 and len(before[0][0]["models"]) == 2 and not before[2]
    replay = await _apply(async_client, plan)
    assert replay.status_code == 409 and replay.json()["error"]["code"] == "grok_preview_changed"
    assert await _stored(async_client) == before
    events = await _audit_rows(_EVENT)
    assert len(events) == 1
    assert plan["revision"] not in str(events[0].details)
    fresh = await _preview(async_client)
    assert fresh["action"] == "reuse" and fresh["addedModels"] == []
    assert (await _apply(async_client, fresh)).status_code == 200
    assert (await _stored(async_client))[0] == before[0]


async def test_apply_selects_manual_source_and_keeps_alias_price_and_key_scope(
    async_client: AsyncClient, discover: AsyncMock
):
    await _enable_api_key_auth(async_client)
    other = await _create_grok_source(async_client, name="A", models=[_grok_model("grok/local", "wrong")])
    chosen = await _create_grok_source(
        async_client,
        name="B",
        models=[
            {**_grok_model("grok/local", "alpha"), "inputPer1M": 2.5, "displayName": "Keep"},
            {**_grok_model("grok/disabled", "beta"), "isEnabled": False},
        ],
    )
    discover.return_value = [_ALPHA, _BETA, grok.GrokModelInfo("extra", "Extra")]
    _, allowed = await _key(async_client, "allowed", assignedSourceIds=[chosen["id"]])
    _, denied = await _key(async_client, "other", assignedSourceIds=[other["id"]])
    _, unscoped = await _key(async_client, "unscoped")
    plan = await _preview(async_client, sourceId=chosen["id"])
    before = await _stored(async_client)
    response = await _apply(async_client, plan)
    assert response.status_code == 200 and response.json()["status"] == "configured"
    assert response.json()["models"] == ["grok/extra", "grok/local"]
    sources, accounts, keys, _, _ = await _stored(async_client)
    assert keys == before[2] and len(sources) == 2
    assert accounts[0]["sourceSetup"] == response.json()
    by_id = {row["id"]: row for row in sources}
    assert by_id[other["id"]] == other
    models = {entry["model"]: entry for entry in by_id[chosen["id"]]["models"]}
    assert {row["model"]: row for row in chosen["models"]} == {
        name: models[name] for name in ("grok/local", "grok/disabled")
    }
    assert json.loads(models["grok/extra"]["rawMetadataJson"]) == {"upstream_model": "extra"}
    assert (await _preview(async_client))["action"] == "reuse"
    for path in ("/v1/models", "/backend-api/codex/models"):
        data = (await async_client.get(path, headers=allowed)).json()
        assert _grok_ids(data["data"]) == ["grok/extra", "grok/local"]
        for headers in (denied, unscoped):
            assert not _grok_ids((await async_client.get(path, headers=headers)).json()["data"])
    assert _grok_ids((await async_client.get("/api/models")).json()["models"]) == ["grok/extra", "grok/local"]
    discover.return_value = [grok.GrokModelInfo("fresh", "Fresh")]
    sync = (await async_client.post(SYNC_URL, json=_ACCOUNT)).json()
    assert sync["sourceId"] == chosen["id"] and sync["models"] == ["grok/fresh"]
    assert (await async_client.get("/v1/models/grok/fresh", headers=allowed)).status_code == 200
    assert (await async_client.get("/v1/models/grok/local", headers=allowed)).status_code == 404


async def test_apply_rejects_other_selection_and_concurrent_switch(async_client: AsyncClient, discover: AsyncMock):
    one = await _create_grok_source(async_client, name="A", models=[])
    two = await _create_grok_source(async_client, name="B", models=[])
    a = await _preview(async_client, sourceId=one["id"])
    b = await _preview(async_client, sourceId=two["id"])
    wrong = await _apply(async_client, {**a, "sourceId": two["id"]})
    assert wrong.status_code == 409
    assert (await _apply(async_client, a)).status_code == 200
    assert (await _apply(async_client, b)).status_code == 409
    fresh = await _preview(async_client, sourceId=two["id"])
    assert fresh["currentSourceId"] == one["id"] and fresh["action"] == "adopt"
    assert (await _apply(async_client, fresh)).status_code == 200
    assert (await _preview(async_client))["sourceId"] == two["id"]


async def test_apply_rolls_back_after_inventory_and_source_failure(
    async_client: AsyncClient, discover: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    plan = await _preview(async_client)
    before = await _stored(async_client)
    with monkeypatch.context() as patch:
        broken = AsyncMock(side_effect=RuntimeError("fixture-internal-detail"))
        patch.setattr(GrokCatalogRepository, "insert_mappings", broken)
        failed = await _apply(async_client, plan)
        broken.assert_awaited_once()
    assert failed.status_code == 503 and failed.json()["error"]["code"] == "grok_apply_failed"
    assert "fixture-internal-detail" not in failed.text
    assert await _stored(async_client) == before and not await _audit_rows(_EVENT)
    assert (await _preview(async_client)) == plan
    assert (await _apply(async_client, plan)).status_code == 200


@pytest.mark.parametrize("code", [401, 403, 503])
async def test_apply_upstream_failure_never_adopts_another_source(
    async_client: AsyncClient, discover: AsyncMock, code: int
):
    await _enable_api_key_auth(async_client)
    first = await _preview(async_client)
    assert (await _apply(async_client, first)).status_code == 200
    _, headers = await _key(async_client, "before", assignedSourceIds=[first["sourceId"]])
    other = await _create_grok_source(async_client, name="Other", models=[])
    plan = await _preview(async_client, sourceId=other["id"])
    before = await _stored(async_client)
    discover.side_effect = grok.GrokUpstreamError("failed", "private provider message", code)
    failure = await _apply(async_client, plan)
    assert failure.status_code == 502 and "private provider message" not in failure.text
    assert failure.json()["error"]["code"] == ("reauth_required" if code in {401, 403} else "catalog_unavailable")
    sources, accounts, keys, _, _ = await _stored(async_client)
    assert sources == before[0] and keys == before[2]
    assert accounts[0]["sourceSetup"]["sourceId"] == first["sourceId"]
    assert accounts[0]["sourceSetup"]["lastSuccessAt"] == before[1][0]["sourceSetup"]["lastSuccessAt"]
    expected = 404 if code in {401, 403} else 200
    assert (await async_client.get("/v1/models/grok/alpha", headers=headers)).status_code == expected
