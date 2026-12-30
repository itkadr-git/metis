from __future__ import annotations

import socket
from typing import Never

import pytest
from httpx import AsyncClient

from app import __version__
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_API
from app.db.models import ApiKeyModelSourceAssignment, ModelSource
from app.db.session import SessionLocal
from app.modules.model_sources.repository import ModelSourcesRepository
from tests.integration.test_v1_models import _create_model_source

pytestmark = pytest.mark.integration

_ACCOUNTS = "/api/provider-accounts"
_SOURCES = "/api/model-sources/"
_FUTURE_PROVIDERS = ("gemini", "antigravity", "github_copilot")


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("Subscription release-scope checks must stay offline")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


async def test_health_reports_server_version(async_client: AsyncClient) -> None:
    response = await async_client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["X-App-Version"] == __version__


async def test_only_released_provider_specific_routes_are_exposed(async_client: AsyncClient) -> None:
    response = await async_client.get("/openapi.json")
    assert response.status_code == 200, response.text
    paths = response.json()["paths"]
    assert "post" in paths[f"{_ACCOUNTS}/grok/auth/start"]
    assert "post" in paths[f"{_ACCOUNTS}/cursor/onboard"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/auth/start"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/auth/poll"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/auth/cancel"]
    assert "get" in paths[f"{_ACCOUNTS}/copilot/auth/status"]
    assert "get" in paths[f"{_ACCOUNTS}/copilot/auth/config"]
    assert "put" in paths[f"{_ACCOUNTS}/copilot/auth/config"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/sessions"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/sessions/{{session_id}}/turns"]
    assert "post" in paths[f"{_ACCOUNTS}/copilot/sessions/{{session_id}}/cancel"]
    assert "get" in paths[f"{_ACCOUNTS}/copilot/models"]
    assert "get" in paths[f"{_ACCOUNTS}/copilot/usage"]
    prefixes = tuple(f"{_ACCOUNTS}/{provider}" for provider in ("gemini", "antigravity"))
    excluded = {path for path in paths if any(path == prefix or path.startswith(f"{prefix}/") for prefix in prefixes)}
    assert not excluded

    for method, suffix in (
        ("POST", "gemini/auth/start"),
        ("POST", "antigravity/activation/scope-check"),
        ("POST", "antigravity/promo/scope-check/start"),
        ("POST", "antigravity/promo/scope-check/complete"),
    ):
        path = f"{_ACCOUNTS}/{suffix}"
        unavailable = await async_client.request(method, path)
        assert unavailable.status_code in (404, 405), (method, path, unavailable.status_code)


@pytest.mark.parametrize(
    "kind", [*(f"{provider}_subscription" for provider in _FUTURE_PROVIDERS), "copilot_subscription", "gemini_api"]
)
async def test_source_creation_rejects_future_subscription_kinds(async_client: AsyncClient, kind: str) -> None:
    response = await async_client.post(
        _SOURCES,
        json={"kind": kind, "name": "Scope check", "baseUrl": "https://scope.invalid/v1"},
    )

    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_model_source_payload"
    assert error["message"] == f"Unsupported model source kind: {kind}"
    listed = await async_client.get(_SOURCES)
    assert listed.status_code == 200, listed.text
    assert listed.json()["sources"] == []


async def test_internal_gemini_source_is_hidden_from_management(async_client: AsyncClient) -> None:
    model = "gemini/synthetic"
    hidden = await _create_model_source(async_client, name="internal", model=model, supports_responses=True)
    async with SessionLocal() as session:
        source = await session.get(ModelSource, hidden)
        assert source is not None
        source.kind = MODEL_SOURCE_KIND_GEMINI_API
        await session.commit()

    listed = await async_client.get(_SOURCES)
    assert listed.status_code == 200
    assert listed.json()["sources"] == []
    path = f"{_SOURCES}{hidden}"
    assert (await async_client.patch(path, json={"name": "renamed"})).status_code == 404
    assert (await async_client.delete(path)).status_code == 404
    keys = "/api/api-keys/"
    key = await async_client.post(keys, json={"name": "existing"})
    assert key.status_code == 200
    payload = {"assignedSourceIds": [hidden]}
    for response in (
        await async_client.post(keys, json={"name": "new", **payload}),
        await async_client.patch(f"{keys}{key.json()['id']}", json=payload),
    ):
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_api_key_payload"
        assert hidden in response.json()["error"]["message"]

    async with SessionLocal() as session:
        repository = ModelSourcesRepository(session)
        assert not await repository.list_sources()
        assert not await repository.list_enabled_sources()
        assert await repository.get_by_id(hidden) is None
        assert not await repository.delete(hidden)
        assert await repository.find_responses_source_for_model(model) is None
        assert await repository.find_chat_source_for_model(model) is None
        source = await session.get(ModelSource, hidden)
        assert source is not None and source.name == "internal"


async def test_future_sources_stay_out_of_catalogs_even_for_assigned_keys(async_client: AsyncClient) -> None:
    visible = "visible-compatible-model"
    compatible = await _create_model_source(async_client, name="compatible", model=visible, supports_responses=True)
    archived = {}
    for provider in _FUTURE_PROVIDERS:
        model = f"archived-{provider}"
        source_id = await _create_model_source(
            async_client,
            name=f"archived-{provider}",
            model=model,
            supports_responses=True,
        )
        archived[source_id] = model
        async with SessionLocal() as session:
            source = await session.get(ModelSource, source_id)
            assert source is not None
            source.kind = f"{provider}_subscription"
            await session.commit()
    async with SessionLocal() as session:
        repository = ModelSourcesRepository(session)
        for model in archived.values():
            assert await repository.find_responses_source_for_model(model) is None
            assert await repository.find_chat_source_for_model(model) is None
    gemini = "gemini/internal"
    hidden = await _create_model_source(async_client, name="gemini-internal", model=gemini, supports_responses=True)
    async with SessionLocal() as session:
        source = await session.get(ModelSource, hidden)
        assert source is not None
        source.kind = MODEL_SOURCE_KIND_GEMINI_API
        await session.commit()
    settings = await async_client.put(
        "/api/settings",
        json={
            "stickyThreadsEnabled": False,
            "preferEarlierResetAccounts": False,
            "totpRequiredOnLogin": False,
            "apiKeyAuthEnabled": True,
        },
    )
    assert settings.status_code == 200
    assigned = [compatible, *archived]
    key = await async_client.post("/api/api-keys/", json={"name": "mixed", "assignedSourceIds": assigned})
    assert key.status_code == 200
    async with SessionLocal() as session:
        session.add(ApiKeyModelSourceAssignment(api_key_id=key.json()["id"], source_id=hidden))
        await session.commit()
    headers = {"Authorization": f"Bearer {key.json()['key']}"}
    paths = ("/api/models", "/v1/models", "/v1/models/", "/v1/models?client_version=1", "/backend-api/codex/models")
    for path in paths:
        response = await async_client.get(path, headers={} if path == "/api/models" else headers)
        assert response.status_code == 200, path
        body = response.json()
        rows = body["data"] if "data" in body else body["models"]
        ids = {row.get("id") or row.get("slug") for row in rows}
        assert visible in ids, path
        assert ids.isdisjoint(archived.values()), path
        assert gemini not in ids, path
        assert all(row.get("slug") != gemini for row in body.get("models", [])), path
    for model in (*archived.values(), gemini):
        detail = await async_client.get(f"/v1/models/{model}", headers=headers)
        assert detail.status_code == 404
        assert detail.json()["error"]["code"] == "model_not_found"
    listed = await async_client.get("/api/api-keys/")
    assert listed.status_code == 200
    assert set(listed.json()[0]["assignedSourceIds"]) == {*assigned, hidden}


@pytest.mark.parametrize("provider", _FUTURE_PROVIDERS)
async def test_generic_onboard_preserves_storage_without_activation(async_client: AsyncClient, provider: str) -> None:
    account_key = "scope-check"
    response = await async_client.post(
        f"{_ACCOUNTS}/onboard",
        json={
            "provider": provider,
            "accountKey": account_key,
            "accessToken": "synthetic-access",
            "refreshToken": "synthetic-refresh",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["created"] is True
    listed = await async_client.get(_ACCOUNTS, params={"provider": provider})
    assert listed.status_code == 200, listed.text
    (account,) = listed.json()["accounts"]
    assert (account["provider"], account["accountKey"]) == (provider, account_key)

    activations = await async_client.get(f"{_ACCOUNTS}/activations", params={"provider": provider})
    assert activations.status_code == 200, activations.text
    assert activations.json()["activations"] == []
