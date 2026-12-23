from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from app.core.clients import grok
from app.modules.model_sources.grok_onboarding import reconcile_stored_grok_accounts
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _grok_ids, _key
from tests.integration.test_grok_device_onboarding_api import MANUAL_ONBOARD_PAYLOAD, ONBOARD_URL
from tests.integration.test_grok_source_preview import _ALPHA, _BETA, _stored
from tests.integration.test_model_source_grok_config import _create_grok_source, _grok_model

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def stored_account(async_client: AsyncClient) -> None:
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200


async def test_stored_account_is_discovered_once_and_published(
    async_client: AsyncClient,
    stored_account: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover = AsyncMock(return_value=[_ALPHA, _BETA])
    monkeypatch.setattr(grok, "list_grok_models", discover)

    assert await reconcile_stored_grok_accounts() == {"configured": 1}

    sources, accounts, assignments, attempts, models = await _stored(async_client)
    assert len(sources) == 1 and sources[0]["id"] == GROK_MANAGED_SOURCE_ID
    assert accounts[0]["sourceSetup"]["status"] == "configured"
    assert accounts[0]["sourceSetup"]["models"] == ["grok/alpha", "grok/beta"]
    assert assignments == []
    assert attempts == [(attempts[0][0], "configured")]
    assert models == ["alpha", "beta"]

    assert await reconcile_stored_grok_accounts() == {}
    assert discover.await_count == 1

    await _enable_api_key_auth(async_client)
    _, allowed = await _key(async_client, "startup", assignedSourceIds=[GROK_MANAGED_SOURCE_ID])
    for path in ("/v1/models", "/backend-api/codex/models"):
        data = (await async_client.get(path, headers=allowed)).json()
        assert _grok_ids(data["data"]) == ["grok/alpha", "grok/beta"]


async def test_startup_discovery_preserves_manual_source_policy(
    async_client: AsyncClient,
    stored_account: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manual = await _create_grok_source(async_client, name="Manual", models=[_grok_model("grok/local", "alpha")])
    before_sources, _, before_assignments, _, _ = await _stored(async_client)
    discover = AsyncMock(return_value=[_ALPHA, _BETA])
    monkeypatch.setattr(grok, "list_grok_models", discover)

    assert await reconcile_stored_grok_accounts() == {"review_required": 1}

    sources, accounts, assignments, _, _ = await _stored(async_client)
    assert sources == before_sources
    assert assignments == before_assignments
    assert accounts[0]["sourceSetup"]["sourceId"] == manual["id"]
    assert accounts[0]["sourceSetup"]["status"] == "review_required"


async def test_startup_discovery_failure_does_not_fabricate_catalog(
    async_client: AsyncClient,
    stored_account: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover = AsyncMock(side_effect=grok.GrokUpstreamError("failed", "private provider detail", 503))
    monkeypatch.setattr(grok, "list_grok_models", discover)

    assert await reconcile_stored_grok_accounts() == {"catalog_unavailable": 1}

    sources, accounts, assignments, attempts, models = await _stored(async_client)
    assert sources == []
    assert assignments == []
    assert accounts[0]["sourceSetup"]["status"] == "catalog_unavailable"
    assert attempts == [(attempts[0][0], "catalog_unavailable")]
    assert models == []
    assert await reconcile_stored_grok_accounts() == {}
    assert discover.await_count == 1
