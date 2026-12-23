"""A pending Grok selection must not serve an account after credential rejection."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest
from httpx import AsyncClient

from app.core.clients.grok import GrokUpstreamError
from app.db.models import ProviderAccount
from app.modules.account_providers.descriptors import GROK_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.account_providers.states import ProviderAccountState
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _key
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_subscription_responses import (
    GROK_ACCOUNT_KEY,
    _account_state,
    _create_grok_source,
    _FakeRelay,
    _request_body,
    _reservations,
    _seed_grok_account,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration


async def test_pending_grok_selection_refuses_account_after_401(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    first_id, first_headers = await _key(async_client, "first", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    pending_id, pending_headers = await _key(
        async_client, "pending", assignedSourceIds=[source_id], weeklyTokenLimit=100000
    )
    relay_hold, snapshot_hold = _RelayHold(), _RelayHold()
    fake_relay.hold_first_event = relay_hold
    fake_relay.error = GrokUpstreamError("invalid_credentials", "Grok credentials were rejected by the upstream", 401)
    original_list = ProviderAccountRepository.list

    async def hold_first_grok_snapshot(
        repo: ProviderAccountRepository, provider_key: ProviderKey | str | None = None
    ) -> Sequence[ProviderAccount]:
        rows = await original_list(repo, provider_key)
        if provider_key == GROK_PROVIDER.key and not snapshot_hold.entered.is_set():
            assert [(row.account_key, row.state) for row in rows] == [
                (GROK_ACCOUNT_KEY, ProviderAccountState.ACTIVE.value)
            ]
            # End the read transaction; SessionLocal keeps the loaded row on commit.
            await repo._session.commit()
            await snapshot_hold.wait()
        return rows

    route = "/v1/responses"
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        first = group.create_task(async_client.post(route, headers=first_headers, json=_request_body(stream=False)))
        await relay_hold.entered.wait()
        monkeypatch.setattr(ProviderAccountRepository, "list", hold_first_grok_snapshot)
        pending = group.create_task(async_client.post(route, headers=pending_headers, json=_request_body(stream=False)))
        await snapshot_hold.entered.wait()
        assert fake_relay.started == 1 and not first.done()

        fake_relay.hold_first_event = None
        relay_hold.set()
        rejected = await first
        assert rejected.status_code == 502 and rejected.json()["error"]["code"] == "model_source_credentials_error"
        assert await _account_state() == ProviderAccountState.REAUTH_REQUIRED.value
        snapshot_hold.set()

    assert [r.status for r in await _reservations(first_id)] == ["released"]
    assert [r.status for r in await _reservations(pending_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    response = pending.result()
    assert (response.status_code, fake_relay.started, fake_relay.finished) == (503, 1, 1)
    assert response.json()["error"]["code"] == "grok_account_changed"
    assert await _account_state() == ProviderAccountState.REAUTH_REQUIRED.value
