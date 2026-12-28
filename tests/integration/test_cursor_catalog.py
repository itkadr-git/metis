from __future__ import annotations

import json
from datetime import timedelta
from functools import partial
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.clients import cursor
from app.core.clients.cursor_agent_v1 import config
from app.core.crypto import TokenEncryptor
from app.db.models import (
    ModelSource,
    ProviderAccount,
    ProviderAccountModelCapability,
    ProviderAccountModelSync,
    RequestLog,
)
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner, ServingSelection
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipIndex
from app.modules.proxy import api as proxy_api
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _policy, _read_key
from tests.integration.test_cursor_subscription_responses import _create_cursor_source
from tests.unit.test_cursor_serving import _end, _Stream, _text, _turn_end

pytestmark = pytest.mark.integration
_BASE = "/api/provider-accounts"
_ENROLL = f"{_BASE}/cursor/onboard"
_SOURCE = "src_cursor_subscription"


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    async def verify(*, api_key: str, allow_direct_egress: bool) -> cursor.CursorUser:
        return cursor.CursorUser(int(api_key.split("-")[1]))

    async def exchange(*, api_key: str, allow_direct_egress: bool) -> cursor.CursorExchangeResult:
        return cursor.CursorExchangeResult(f"grant-{api_key.split('-')[1]}-{api_key.split('-')[2]}")

    models = AsyncMock(return_value=("alpha",))
    monkeypatch.setattr(cursor, "fetch_user", verify)
    monkeypatch.setattr(cursor, "exchange_user_api_key", exchange)
    monkeypatch.setattr(
        cursor,
        "fetch_current_period_usage",
        AsyncMock(return_value=cursor.CursorUsageSnapshot(plan_usage=cursor.CursorPlanUsage())),
    )
    monkeypatch.setattr(cursor, "list_cursor_models", models)
    return models


async def _connect(client: AsyncClient, who: int, generation: int = 1) -> dict:
    response = await client.post(_ENROLL, json={"apiKey": f"personal-{who}-{generation}"})
    assert response.status_code == 200
    return response.json()["account"]


async def _accounts(client: AsyncClient) -> dict[str, dict]:
    response = await client.get(f"{_BASE}?provider=cursor")
    assert response.status_code == 200
    return {account["accountKey"]: account for account in response.json()["accounts"]}


async def _listed(client: AsyncClient, headers: dict[str, str]) -> set[str]:
    result = await client.get("/v1/models", headers=headers)
    assert result.status_code == 200
    return {row["id"] for row in result.json()["data"] if row["id"].startswith("cursor/")}


async def test_verified_cursor_catalog_is_grant_scoped(async_client: AsyncClient, catalog: AsyncMock) -> None:
    await _enable_api_key_auth(async_client)
    old_key = await _key(async_client, [])
    account = await _connect(async_client, 11)
    catalog.assert_awaited_once_with(api_key="personal-11-1", allow_direct_egress=True)
    setup = account["sourceSetup"]
    assert setup["status"] == "configured" and setup["sourceId"] == _SOURCE
    assert setup["models"] == ["cursor/alpha"] and setup["lastSuccessAt"]
    assert _policy(await _read_key(async_client, old_key["id"])) == _policy(old_key)
    assert not await _listed(async_client, {"Authorization": f"Bearer {old_key['key']}"})
    key = await _key(async_client, [_SOURCE])
    headers = {"Authorization": f"Bearer {key['key']}"}
    assert await _listed(async_client, headers) == {"cursor/alpha"}
    before = (await _accounts(async_client))["cursor-user-11"]
    assert before["sourceSetup"] == setup and len(before["providerAccountRef"]) == 32
    catalog.return_value = ("beta",)
    await _connect(async_client, 22)
    assert await _listed(async_client, headers) == {"cursor/alpha", "cursor/beta"}
    catalog.return_value = ("gamma",)
    await _connect(async_client, 11, 2)
    accounts = await _accounts(async_client)
    assert accounts["cursor-user-11"]["providerAccountRef"] == before["providerAccountRef"]
    assert accounts["cursor-user-11"]["sourceSetup"]["models"] == ["cursor/gamma"]
    assert accounts["cursor-user-22"]["sourceSetup"]["models"] == ["cursor/beta"]
    assert await _listed(async_client, headers) == {"cursor/gamma", "cursor/beta"}
    assert (await async_client.get("/v1/models/cursor/alpha", headers=headers)).status_code == 404
    path = f"{_BASE}/cursor/cursor-user-11"
    assert (await async_client.post(f"{path}/state", json={"state": "paused"})).status_code == 200
    paused = await _connect(async_client, 11, 3)
    assert paused["state"] == "paused" and paused["sourceSetup"]["status"] == "account_inactive"
    assert not paused["sourceSetup"]["models"]
    assert await _listed(async_client, headers) == {"cursor/beta"}
    assert (await async_client.delete(f"{_BASE}/cursor/cursor-user-22")).status_code == 200
    assert not await _listed(async_client, headers)
    assert (await async_client.post(f"{path}/state", json={"state": "active"})).status_code == 200
    assert await _listed(async_client, headers) == {"cursor/gamma"}
    async with SessionLocal() as session:
        (sync,) = (await session.scalars(select(ProviderAccountModelSync))).all()
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert sync.grant_refreshed_at == row.last_refresh and sync.last_success_at
        assert (
            row.refresh_token_encrypted is None and TokenEncryptor().decrypt(row.access_token_encrypted) == "grant-11-3"
        )
        assert list(await session.scalars(select(ProviderAccountModelCapability.upstream_model))) == ["gamma"]
        (source,) = (await session.scalars(select(ModelSource))).all()
        assert source.kind == "cursor_subscription" and source.base_url == "https://api2.cursor.sh"
        assert source.supports_responses and not source.supports_chat_completions and source.api_key_encrypted is None
        assert {item.model: json.loads(item.raw_metadata_json or "null") for item in source.models} == {
            f"cursor/{name}": {"upstream_model": name} for name in ("alpha", "beta", "gamma")
        }


async def test_project_restore_retires_confirmed_models_until_reconnect(
    async_client: AsyncClient, catalog: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _enable_api_key_auth(async_client)
    await _connect(async_client, 11)
    key = await _key(async_client, [_SOURCE])
    headers = {"Authorization": f"Bearer {key['key']}"}
    assert await _listed(async_client, headers) == {"cursor/alpha"}
    exported = await async_client.get("/api/backup/export")
    assert exported.status_code == 200
    document = exported.json()
    (account,) = document["provider_accounts"]
    account["provider_project_id"] = "restored-project-fixture"
    restored = await async_client.post("/api/backup/restore", json=document)
    assert restored.status_code == 200 and restored.json()["providerAccountsUpdated"] == 1
    assert not await _listed(async_client, headers)
    accounts = await _accounts(async_client)
    assert accounts["cursor-user-11"]["sourceSetup"]["status"] == "not_synced"
    assert "restored-project-fixture" not in str(accounts)
    opener = AsyncMock(side_effect=AssertionError("unexpected dispatch after restore"))
    monkeypatch.setattr(
        proxy_api, "open_cursor_source_stream", partial(cursor_serving.open_cursor_source_stream, agent_opener=opener)
    )
    for path in ("/v1/responses", "/backend-api/codex/responses"):
        refused = await async_client.post(path, headers=headers, json={"model": "cursor/alpha", "input": "hello"})
        assert refused.status_code == 503 and refused.json()["error"]["code"] == "cursor_no_active_account"
    opener.assert_not_awaited()
    await _connect(async_client, 11, 2)
    assert await _listed(async_client, headers) == {"cursor/alpha"}


async def test_manual_mapping_alone_cannot_enable_discovery(async_client: AsyncClient, catalog: AsyncMock) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    key = await _key(async_client, [source_id])
    headers = {"Authorization": f"Bearer {key['key']}"}
    assert not await _listed(async_client, headers)
    mismatch = await _connect(async_client, 11)
    assert mismatch["sourceSetup"]["status"] == "review_required"
    assert not await _listed(async_client, headers)
    catalog.return_value = ("cursor-agent-v1", "extra")
    matched = await _connect(async_client, 11, 2)
    assert matched["sourceSetup"]["models"] == ["cursor/code"]
    assert await _listed(async_client, headers) == {"cursor/code"}
    async with SessionLocal() as session:
        (source,) = (await session.scalars(select(ModelSource))).all()
        assert source.id == source_id and [item.model for item in source.models] == ["cursor/code"]


async def test_managed_cursor_subscription_preserves_overrides_disable_and_deletion(
    async_client: AsyncClient,
    catalog: AsyncMock,
) -> None:
    await _connect(async_client, 11)
    source_url = f"/api/model-sources/{_SOURCE}"
    alias = {"model": "cursor/custom", "inputPer1M": 7.0, "rawMetadataJson": '{"upstream_model":"alpha"}'}
    disabled = {"model": "cursor/hidden", "isEnabled": False, "rawMetadataJson": '{"upstream_model":"beta"}'}
    conflict = {"model": "cursor/gamma", "rawMetadataJson": '{"upstream_model":"other"}'}
    update = await async_client.patch(source_url, json={"models": [alias, disabled, conflict]})
    assert update.status_code == 200
    catalog.return_value = ("alpha", "beta", "gamma", "delta")
    result = await _connect(async_client, 11, 2)
    assert result["sourceSetup"]["models"] == ["cursor/custom", "cursor/delta"]
    async with SessionLocal() as session:
        source = await session.get(ModelSource, _SOURCE)
        assert source is not None
        rows = {item.model: item for item in source.models}
        assert set(rows) == {"cursor/custom", "cursor/hidden", "cursor/gamma", "cursor/delta"}
        assert rows["cursor/custom"].input_per_1m == 7.0 and not rows["cursor/hidden"].is_enabled
        assert json.loads(rows["cursor/gamma"].raw_metadata_json or "null") == {"upstream_model": "other"}
    assert (await async_client.patch(source_url, json={"isEnabled": False})).status_code == 200
    catalog.return_value = ("epsilon",)
    result = await _connect(async_client, 11, 3)
    assert result["sourceSetup"]["status"] == "source_disabled" and not result["sourceSetup"]["models"]
    async with SessionLocal() as session:
        source = await session.get(ModelSource, _SOURCE)
        assert source is not None and not source.is_enabled and len(source.models) == 4
    assert (await async_client.delete(source_url)).is_success
    result = await _connect(async_client, 11, 4)
    assert result["sourceSetup"]["status"] == "review_required"
    async with SessionLocal() as session:
        assert await session.get(ModelSource, _SOURCE) is None


async def test_cursor_inventory_respects_account_scope_and_owner_pin(
    async_client: AsyncClient, catalog: AsyncMock
) -> None:
    await _connect(async_client, 11)
    catalog.return_value = ("beta", "alpha")
    await _connect(async_client, 22)
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    allowed = frozenset({"cursor-user-22"})
    selection = ServingSelection(upstream_model="alpha", exclusive=True, allowed_account_keys=allowed)
    lease = await pool.acquire(ProviderKey.CURSOR, selection=selection)
    assert lease is not None and lease.account_key == "cursor-user-22"
    owner = ServingOwner.from_lease(lease)
    pool.release(lease)
    async with SessionLocal() as session:
        assert await confirmed_provider_models(
            session, ProviderKey.CURSOR, allowed_account_keys={"cursor-user-11"}
        ) == {"alpha"}
        assert not await confirmed_provider_models(session, ProviderKey.CURSOR, allowed_account_keys=set())
    await _connect(async_client, 22, 2)
    pinned = ServingSelection(upstream_model="alpha", exclusive=True, required_owner=owner)
    assert await pool.acquire(ProviderKey.CURSOR, selection=pinned) is None


@pytest.mark.parametrize("change", ["reconnect", "expiry", "stale", "remove_model"])
async def test_cursor_model_changed_while_resolving_route_never_opens_agent(
    async_client: AsyncClient, catalog: AsyncMock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _connect(async_client, 11)
    key = await _key(async_client, [_SOURCE])
    headers = {"Authorization": f"Bearer {key['key']}"}
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    opener = AsyncMock(side_effect=AssertionError("unexpected upstream dispatch"))

    async def resolve(*args, **kwargs) -> None:
        if change == "reconnect":
            catalog.return_value = ("beta",)
            await _connect(async_client, 11, 2)
            return
        async with SessionLocal() as session:
            (account,) = (await session.scalars(select(ProviderAccount))).all()
            if change == "expiry":
                account.access_expires_at = account.last_refresh - timedelta(minutes=1)
            elif change == "stale":
                account.last_refresh += timedelta(seconds=1)
            else:
                (model,) = (await session.scalars(select(ProviderAccountModelCapability))).all()
                await session.delete(model)
            await session.commit()

    monkeypatch.setattr(
        proxy_api,
        "open_cursor_source_stream",
        partial(
            cursor_serving.open_cursor_source_stream,
            agent_opener=opener,
            route_resolver=resolve,
            pool=pool,
        ),
    )
    response = await async_client.post(
        "/v1/responses", headers=headers, json={"input": "hello", "model": "cursor/alpha", "stream": False}
    )
    assert response.status_code == 503 and response.json()["error"]["code"] == "cursor_account_changed"
    opener.assert_not_awaited()
    assert "cursor/alpha" not in await _listed(async_client, headers)
    setup = (await _accounts(async_client))["cursor-user-11"]["sourceSetup"]
    assert (
        setup["status"]
        == {
            "expiry": "reauth_required",
            "reconnect": "configured",
            "stale": "not_synced",
            "remove_model": "review_required",
        }[change]
    )
    assert "cursor/alpha" not in setup["models"]
    if change == "reconnect":
        lease = await pool.acquire(
            ProviderKey.CURSOR, selection=ServingSelection(upstream_model="beta", exclusive=True)
        )
        assert lease is not None
        pool.release(lease)


@pytest.mark.parametrize("change", ["pause", "invalidate_turn"])
async def test_cursor_loss_during_agent_discovery_stops_run(
    async_client: AsyncClient, catalog: AsyncMock, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _connect(async_client, 11)
    key = await _key(async_client, [_SOURCE])
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    ownership = CursorOwnershipIndex()
    native = AsyncMock()
    native.http2_bidi.side_effect = AssertionError("unexpected Run after access changed")

    async def discover(*args, **kwargs):
        if change == "pause":
            paused = await async_client.post(f"{_BASE}/cursor/cursor-user-11/state", json={"state": "paused"})
            assert paused.status_code == 200
        else:
            ownership.clear()
        return "https://agent.cursor.sh"

    monkeypatch.setattr(cursor_serving, "_pool", pool)
    monkeypatch.setattr(cursor_serving, "_ownership", ownership)
    monkeypatch.setattr(config, "resolve_agent_base_url", discover)
    monkeypatch.setattr(config, "discover_native_egress_client", lambda: native)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {key['key']}"},
        json={"input": "hello", "model": "cursor/alpha"},
    )
    assert native.http2_bidi.await_count == 0
    expected = "cursor_account_changed" if change == "pause" else "cursor_conversation_changed"
    assert response.status_code == 503 and response.json()["error"]["code"] == expected
    assert not ownership._active and not ownership._claims and not pool._claims
    assert pool.cooldown_remaining(ProviderKey.CURSOR, "cursor-user-11") == timedelta(0)


@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
async def test_cursor_runner_chooses_only_the_verified_owner(
    async_client: AsyncClient, catalog: AsyncMock, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _connect(async_client, 11)
    catalog.return_value = ("beta",)
    await _connect(async_client, 22)
    key = await _key(async_client, [_SOURCE])
    headers = {"Authorization": f"Bearer {key['key']}"}
    opened: list[str] = []

    async def open_agent(token: str, **kwargs: object) -> _Stream:
        opened.append(token)
        stream = _Stream()
        stream.emit(_text("verified"), _turn_end(), _end())
        return stream

    monkeypatch.setattr(
        proxy_api,
        "open_cursor_source_stream",
        partial(
            cursor_serving.open_cursor_source_stream,
            agent_opener=open_agent,
            route_resolver=AsyncMock(return_value=None),
            pool=ProviderServingPool(SessionLocal, TokenEncryptor()),
        ),
    )
    payload = {"input": "hello", "model": "cursor/beta"}
    for streaming in (False, True):
        response = await async_client.post(path, headers=headers, json={**payload, "stream": streaming})
        assert response.status_code == 200 and "verified" in response.text
        assert "grant-" not in response.text and "cursor-user-" not in response.text
    assert opened == ["grant-22-1", "grant-22-1"]
    ref = (await _accounts(async_client))["cursor-user-22"]["providerAccountRef"]
    async with SessionLocal() as session:
        logs = list(await session.scalars(select(RequestLog).where(RequestLog.model_source_id == _SOURCE)))
        assert len(logs) == 2 and all(r.provider_account_ref == ref and r.model == "cursor/beta" for r in logs)
        assert all(r.usage_origin == "provider" and r.output_tokens == 4 for r in logs)
    history = await async_client.get("/api/request-logs", params={"model": "cursor/beta", "search": ref})
    assert history.status_code == 200 and history.json()["total"] == 2
    assert all(r["providerAccountRef"] == ref and r["routeReason"] == "rotation" for r in history.json()["requests"])
    assert "grant-" not in history.text and "cursor-user-" not in history.text
    await async_client.delete(f"{_BASE}/cursor/cursor-user-22")
    refusal = await async_client.post(path, headers=headers, json={**payload, "stream": False})
    assert refusal.status_code == 503 and refusal.json()["error"]["code"] == "cursor_no_active_account"
    assert len(opened) == 2
