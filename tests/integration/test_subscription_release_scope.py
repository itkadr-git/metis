from __future__ import annotations

import socket
from typing import Never

import pytest
from httpx import AsyncClient

from app import __version__
from app.db.models import ModelSource, ModelSourceModel
from app.db.session import SessionLocal
from app.modules.model_sources.repository import ModelSourcesRepository
from tests.integration.test_v1_models import _create_model_source

pytestmark = pytest.mark.integration

_ACCOUNTS = "/api/provider-accounts"
_SOURCES = "/api/model-sources/"
_FUTURE_PROVIDERS = ("cursor", "gemini", "antigravity", "github_copilot")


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
    prefixes = tuple(f"{_ACCOUNTS}/{provider}" for provider in ("gemini", "antigravity", "github_copilot", "copilot"))
    excluded = {path for path in paths if any(path == prefix or path.startswith(f"{prefix}/") for prefix in prefixes)}
    assert not excluded

    for method, suffix in (
        ("POST", "gemini/auth/start"),
        ("POST", "antigravity/activation/scope-check"),
        ("POST", "antigravity/promo/scope-check/start"),
        ("POST", "antigravity/promo/scope-check/complete"),
        ("POST", "copilot/auth/start"),
        ("POST", "copilot/auth/poll"),
        ("GET", "copilot/auth/status"),
    ):
        path = f"{_ACCOUNTS}/{suffix}"
        unavailable = await async_client.request(method, path)
        assert unavailable.status_code in (404, 405), (method, path, unavailable.status_code)


@pytest.mark.parametrize(
    "kind", [*(f"{provider}_subscription" for provider in _FUTURE_PROVIDERS), "copilot_subscription"]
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


async def test_future_sources_stay_out_of_catalogs_even_for_assigned_keys(async_client: AsyncClient) -> None:
    visible = "visible-compatible-model"
    compatible = await _create_model_source(async_client, name="compatible", model=visible, supports_responses=True)
    archived = {f"src_{key}": f"archived-{key}" for key in _FUTURE_PROVIDERS}
    async with SessionLocal() as session:
        for source_id, model in archived.items():
            session.add(
                ModelSource(
                    id=source_id,
                    name=source_id,
                    kind=f"{source_id.removeprefix('src_')}_subscription",
                    base_url="https://archived.invalid/v1",
                    is_enabled=True,
                    supports_responses=True,
                    supports_chat_completions=True,
                    models=[ModelSourceModel(model=model)],
                )
            )
        await session.commit()
        repository = ModelSourcesRepository(session)
        for model in archived.values():
            assert await repository.find_responses_source_for_model(model) is None
            assert await repository.find_chat_source_for_model(model) is None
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
    for model in archived.values():
        detail = await async_client.get(f"/v1/models/{model}", headers=headers)
        assert detail.status_code == 404
        assert detail.json()["error"]["code"] == "model_not_found"
    listed = await async_client.get("/api/api-keys/")
    assert listed.status_code == 200
    assert set(listed.json()[0]["assignedSourceIds"]) == set(assigned)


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
