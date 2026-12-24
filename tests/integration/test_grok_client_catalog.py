from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from app.core.clients import grok
from app.core.openai.model_registry import get_model_registry
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.model_sources.repository import ModelSourcesRepository
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth

pytestmark = pytest.mark.integration

_PUBLIC = "grok/public-test"
_PRIVATE = "observed-internal-id"
_OTHER = "grok/secondary"
_SYNC = "/api/provider-accounts/grok/auth/sync"
_NATIVE = ("/backend-api/codex/models", "/v1/models?client_version=0.156.1")
_OPENAI = ("/v1/models", "/v1/models/", "/v1/models?client_version=")


async def _onboard(client: AsyncClient, account_key: str) -> str:
    response = await client.post(
        "/api/provider-accounts/onboard",
        json={
            "provider": "grok",
            "accountKey": account_key,
            "identitySubject": account_key,
            "accessToken": "fixture-" + account_key,
            "refreshToken": "fixture-refresh",
        },
    )
    assert response.status_code == 200
    result = await client.post(_SYNC, json={"accountKey": account_key})
    assert result.status_code == 200 and result.json()["status"] == "configured"
    return result.json()["sourceId"]


def _mapping(**overrides: Any) -> dict[str, Any]:
    return {
        "model": _PUBLIC,
        "displayName": "Public name",
        "contextWindow": 32768,
        "maxOutputTokens": 4096,
        "rawMetadataJson": json.dumps(
            {
                "upstream_model": _PRIVATE,
                "source_request_overrides": {"options": {"private": "private-override"}},
                "source_id": "private-id",
                "source_kind": "private-kind",
                "operator_notes": "private-note",
                "base_instructions": "private-instructions",
                "tool_mode": "private-mode",
            }
        ),
        **overrides,
    }


async def _configure(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> str:
    await _enable_api_key_auth(client)
    catalog = AsyncMock(
        return_value=[grok.GrokModelInfo(_PRIVATE, "Original"), grok.GrokModelInfo("secondary", "Secondary")]
    )
    monkeypatch.setattr(grok, "list_grok_models", catalog)
    source_id = await _onboard(client, "first")
    assert await _onboard(client, "second") == source_id
    updated = await client.patch(
        f"/api/model-sources/{source_id}",
        json={
            "models": [
                _mapping(),
                {"model": _OTHER, "rawMetadataJson": json.dumps({"upstream_model": "secondary"})},
                {"model": "grok/unsupported", "rawMetadataJson": json.dumps({"upstream_model": "never-observed"})},
            ]
        },
    )
    assert updated.status_code == 200
    assert catalog.await_count == 2
    return source_id


async def _key(client: AsyncClient, name: str, **policy: Any) -> tuple[str, dict[str, str]]:
    created = await client.post("/api/api-keys/", json={"name": name, **policy})
    assert created.status_code == 200
    return created.json()["id"], {"Authorization": f"Bearer {created.json()['key']}"}


def _grok_ids(rows: list[dict[str, Any]], field: str = "id") -> list[str]:
    return sorted(item[field] for item in rows if item[field].startswith("grok/"))


async def _expect_hidden(client: AsyncClient, headers: dict[str, str]) -> None:
    for path in (*_NATIVE, "/v1/models"):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200
        assert not _grok_ids(response.json()["data"])
        assert not _grok_ids(response.json().get("models", []), "slug")
    detail = await client.get(f"/v1/models/{_PUBLIC}", headers=headers)
    assert detail.status_code == 404
    assert detail.json()["error"]["code"] == "model_not_found"
    assert _PRIVATE not in detail.text


def test_grok_catalog_export_is_available_from_serving_module():
    from app.modules.model_sources import grok as serving

    assert serving.list_grok_models is grok.list_grok_models
    assert serving.GrokModelInfo is grok.GrokModelInfo


@pytest.mark.asyncio
async def test_picker_does_not_depend_on_codex_registry(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    await _configure(async_client, monkeypatch)
    await _create_model_source(async_client, name="generic", model="local-model", base_url="http://127.0.0.1:9/v1")
    monkeypatch.setattr(get_model_registry(), "get_models_with_fallback", lambda: {})
    response = await async_client.get("/api/models")
    assert response.status_code == 200
    rows = response.json()["models"]
    assert sorted(row["id"] for row in rows) == [_PUBLIC, _OTHER, "local-model"]
    assert all(row["sourceOnly"] is True for row in rows)
    assert _PRIVATE not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", (*_OPENAI, *_NATIVE, f"/v1/models/{_PUBLIC}"))
async def test_client_catalog_public_model_only(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str):
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(
        async_client, "assigned", assignedSourceIds=[source_id], allowedModels=[_PUBLIC], applyToCodexModel=True
    )
    registry = get_model_registry()
    monkeypatch.setattr(registry, "get_models_with_fallback", lambda: {})
    monkeypatch.setattr(registry, "get_models_for_metadata", lambda: {})
    response = await async_client.get(path, headers=headers)
    assert response.status_code == 200
    body = response.json()
    if body["object"] == "model":
        assert path == f"/v1/models/{_PUBLIC}"
        item = body
    else:
        assert _grok_ids(body["data"]) == [_PUBLIC]
        item = body["data"][0]
    if path in _NATIVE:
        assert _grok_ids(body["models"], "slug") == [_PUBLIC]
        native = body["models"][0]
        assert native["visibility"] == "list" and native["model_provider"] == "codex-lb"
        assert native["context_window"] == 32768 and native["prefer_websockets"] is False
    assert item["id"] == _PUBLIC and item["api_types"] == ["responses"]
    assert item["protocol"] == "response" and item["limit"]["context"] == 32768
    assert item["supports_tool_use"] is False
    assert item["metadata"]["display_name"] == "Public name"
    assert item["context_length"] == 32768 and item["max_output_tokens"] == 4096
    assert item["capabilities"]["supports_streaming"] is True
    assert response.headers["cache-control"] == "private, no-cache"
    assert "authorization" in response.headers["vary"].lower()
    for forbidden in (
        source_id,
        _PRIVATE,
        "private-",
        "upstream_model",
        "source_request_overrides",
        "source_kind",
        "source_id",
    ):
        assert forbidden not in response.text
    retrieved = await async_client.get(f"/v1/models/{_PUBLIC}?client_version=1", headers=headers)
    assert retrieved.status_code == 200
    if path in _NATIVE:
        for field in ("additional_speed_tiers", "service_tiers", "default_service_tier"):
            if item["metadata"].get(field) is None:
                item["metadata"].pop(field, None)
    assert retrieved.json() == item


@pytest.mark.asyncio
async def test_grok_visibility_tracks_key_scope_and_revocation(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    source_id = await _configure(async_client, monkeypatch)
    foreign = await _create_model_source(async_client, name="other", model="abc", base_url="http://127.0.0.1:9/v1")
    key_id, permitted = await _key(async_client, "permitted", assignedSourceIds=[source_id])
    _, other = await _key(async_client, "foreign", assignedSourceIds=[foreign])
    _, unscoped = await _key(async_client, "unscoped")
    _, excluded = await _key(
        async_client, "excluded", assignedSourceIds=[source_id], allowedModels=["gpt-5.4"], applyToCodexModel=True
    )
    _, forced = await _key(async_client, "forced", assignedSourceIds=[source_id], enforcedModel="gpt-5.4")
    visible = await async_client.get("/v1/models", headers=permitted)
    assert _grok_ids(visible.json()["data"]) == [_PUBLIC, _OTHER]
    for path in ("/v1/models", *_NATIVE):
        mixed = (await async_client.get(path, headers=permitted)).json()["data"]
        assert any(not item["id"].startswith("grok/") for item in mixed)
        for item in mixed:
            assert item["limit"]["context"] == item["context_length"] == item["metadata"]["input_context_window"] > 0
    for headers in (other, unscoped, excluded, forced):
        await _expect_hidden(async_client, headers)
    revoked = await async_client.patch(f"/api/api-keys/{key_id}", json={"assignedSourceIds": [foreign]})
    assert revoked.status_code == 200 and revoked.json()["assignedSourceIds"] == [foreign]
    await _expect_hidden(async_client, permitted)


@pytest.mark.asyncio
async def test_catalog_tracks_last_eligible_account_and_live_policy(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "live", assignedSourceIds=[source_id])
    for key, state, expected in (
        ("first", "paused", [_PUBLIC, _OTHER]),
        ("second", "paused", []),
        ("first", "active", [_PUBLIC, _OTHER]),
    ):
        transition = await async_client.post(f"/api/provider-accounts/grok/{key}/state", json={"state": state})
        assert transition.status_code == 200
        assert _grok_ids((await async_client.get("/api/models")).json()["models"]) == expected
        assert _grok_ids((await async_client.get("/v1/models", headers=headers)).json()["data"]) == expected
    for change in (
        {"isEnabled": False},
        {"isEnabled": True, "models": [_mapping(isEnabled=False)]},
        {"models": [_mapping(supportsStreaming=False)]},
    ):
        updated = await async_client.patch(f"/api/model-sources/{source_id}", json=change)
        assert updated.status_code == 200
        await _expect_hidden(async_client, headers)
    assert (
        await async_client.patch(f"/api/model-sources/{source_id}", json={"models": [_mapping()]})
    ).status_code == 200
    assert (await async_client.get(f"/v1/models/{_PUBLIC}", headers=headers)).status_code == 200
    async with SessionLocal() as session:
        account = await session.get(ProviderAccount, ("grok", "first"))
        assert account is not None
        account.access_expires_at = datetime(2000, 1, 1)
        await session.commit()
    await _expect_hidden(async_client, headers)
    assert isinstance(grok.list_grok_models, AsyncMock)
    assert grok.list_grok_models.await_count == 2
    replacement = await async_client.post(
        "/api/provider-accounts/onboard",
        json={
            "provider": "grok",
            "accountKey": "first",
            "identitySubject": "first",
            "accessToken": "replaced-fixture",
            "refreshToken": "fixture-refresh",
        },
    )
    assert replacement.status_code == 200
    await _expect_hidden(async_client, headers)
    assert (await async_client.post(_SYNC, json={"accountKey": "first"})).json()["status"] == "configured"
    assert (await async_client.get(f"/v1/models/{_PUBLIC}", headers=headers)).status_code == 200
    assert (await async_client.delete("/api/provider-accounts/grok/first")).status_code == 200
    await _expect_hidden(async_client, headers)


@pytest.mark.asyncio
async def test_foreign_catalog_and_registry_cannot_claim_grok(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    source_id = await _configure(async_client, monkeypatch)
    foreign = await _create_model_source(
        async_client, name="A foreign", model=_PUBLIC, base_url="http://127.0.0.1:9/v1", supports_responses=True
    )
    registry = get_model_registry()
    shadow = replace(next(iter(registry.get_models_with_fallback().values())), slug=_PUBLIC, display_name="Foreign")
    monkeypatch.setattr(registry, "get_models_with_fallback", lambda: {_PUBLIC: shadow})
    monkeypatch.setattr(registry, "get_models_for_metadata", lambda: {_PUBLIC: shadow})
    _, excluded = await _key(async_client, "foreign", assignedSourceIds=[foreign])
    await _expect_hidden(async_client, excluded)
    for path in ("/v1/responses", "/backend-api/codex/responses"):
        refused = await async_client.post(
            path, headers=excluded, json={"model": _PUBLIC, "stream": True, "input": "hi"}
        )
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "model_source_not_assigned"
    _, permitted = await _key(async_client, "permitted", assignedSourceIds=[foreign, source_id])
    visible = (await async_client.get("/backend-api/codex/models", headers=permitted)).json()["models"]
    assert [row["display_name"] for row in visible if row["slug"] == _PUBLIC] == ["Public name"]
    rows = (await async_client.get("/api/models")).json()["models"]
    assert [row["name"] for row in rows if row["id"] == _PUBLIC and row["sourceOnly"]] == ["Public name"]
    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        assert await repo.find_responses_source_for_model(_PUBLIC, allowed_source_ids={foreign}) is None
        owner = await repo.find_responses_source_for_model(_PUBLIC, allowed_source_ids={foreign, source_id})
        assert owner is not None and owner.id == source_id
