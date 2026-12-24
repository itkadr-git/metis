"""Grok-owned Responses routing through the real POST ``/v1/responses``.

An enabled, assigned ``grok_subscription`` source is selected on the ordinary
Responses route, opened through the serving pool and the Grok adapter, and
relayed through the standard ``SourceDispatch`` settlement chain. The relay is
replaced one layer down (``app.modules.model_sources.grok``'s
``stream_grok_response`` import) so the route, the guards, the opener, the
adapter, the public wrapper and the dispatch all run for real; the provider
account and the serving pool are the real store-backed objects on the
isolated test database.

Every refusal under test must keep the request off the subscription
accounts: no Grok-owned model may reach a ChatGPT account, and no reserved
public ``grok/<slug>`` id may be dispatched anywhere when no eligible Grok
source serves it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.clients import grok
from app.core.clients.grok import (
    GROK_TRANSPORT_ERROR_CODE,
    GROK_TRANSPORT_ERROR_MESSAGE,
    STREAM_TRUNCATED_CODE,
    GrokClientError,
    GrokStreamError,
    GrokStreamEvent,
    GrokUpstreamError,
)
from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import (
    ANTIGRAVITY_PROVIDER,
    CURSOR_PROVIDER,
    GITHUB_COPILOT_PROVIDER,
    GROK_PROVIDER,
    ProviderDescriptor,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources import grok as grok_adapter
from app.modules.model_sources import grok_serving
from app.modules.model_sources.selection import resolve_responses_model_source_ownership
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth

pytestmark = pytest.mark.integration

PUBLIC_MODEL = "grok/grok-code-fast-1"
UPSTREAM_MODEL = "grok-code-fast-1"
GROK_ACCESS_PLAIN = "grok-access-plain"
GROK_REFRESH_PLAIN = "grok-refresh-plain"
GROK_ACCOUNT_KEY = "grok-account-1"
RESPONSE_ID = "resp_grok_1"

_DELTA_TEXT = "hi from grok"


# -- fake relay -------------------------------------------------------------------------------


@dataclass(slots=True)
class _RelayCall:
    payload: dict[str, Any]
    access_token: str
    kwargs: dict[str, Any]


@dataclass(slots=True)
class _FakeRelay:
    """Deterministic stand-in for the Grok CLI chat-proxy relay."""

    events: list[GrokStreamEvent] = field(default_factory=list)
    error: GrokClientError | None = None
    hold_first_event: asyncio.Event | None = None
    hold_mid_stream: asyncio.Event | None = None
    truncate_at_end: bool = False
    calls: list[_RelayCall] = field(default_factory=list)
    started: int = 0
    finished: int = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        relay = self

        async def fake_stream(payload: Any, **kwargs: Any) -> AsyncIterator[GrokStreamEvent]:
            relay.started += 1
            relay.calls.append(
                _RelayCall(payload=dict(payload), access_token=kwargs["access_token"], kwargs=dict(kwargs))
            )
            try:
                if relay.hold_first_event is not None:
                    await relay.hold_first_event.wait()
                if relay.error is not None:
                    raise relay.error
                for event in relay.events:
                    yield event
                if relay.hold_mid_stream is not None:
                    await relay.hold_mid_stream.wait()
                if relay.truncate_at_end:
                    # The real relay fails exactly this way when the upstream
                    # closes without a terminal event.
                    raise GrokStreamError(
                        STREAM_TRUNCATED_CODE, "Grok upstream closed the stream before a terminal event"
                    )
            finally:
                relay.finished += 1

        monkeypatch.setattr(grok_adapter, "stream_grok_response", fake_stream)


def _event(event_type: str, **payload: Any) -> GrokStreamEvent:
    return GrokStreamEvent(event_type=event_type, payload={"type": event_type, **payload})


def _success_events() -> list[GrokStreamEvent]:
    return [
        _event(
            "response.created",
            sequence_number=0,
            response={"id": RESPONSE_ID, "object": "response", "status": "in_progress", "output": []},
        ),
        _event(
            "response.output_item.added",
            sequence_number=1,
            output_index=0,
            item={"id": "msg_1", "type": "message", "role": "assistant", "status": "in_progress", "content": []},
        ),
        _event(
            "response.output_text.delta",
            sequence_number=2,
            item_id="msg_1",
            output_index=0,
            content_index=0,
            delta=_DELTA_TEXT,
        ),
        _event(
            "response.completed",
            sequence_number=3,
            response={
                "id": RESPONSE_ID,
                "object": "response",
                "status": "completed",
                "model": UPSTREAM_MODEL,
                "output": [
                    {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": _DELTA_TEXT, "annotations": []}],
                    }
                ],
                "usage": {"input_tokens": 42, "output_tokens": 7, "total_tokens": 49},
            },
        ),
    ]


# -- fixtures and helpers ---------------------------------------------------------------------


@pytest.fixture
def fake_relay(monkeypatch: pytest.MonkeyPatch) -> _FakeRelay:
    relay = _FakeRelay()
    relay.install(monkeypatch)
    return relay


@pytest.fixture
def grok_pool(monkeypatch: pytest.MonkeyPatch) -> ProviderServingPool:
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    monkeypatch.setattr(grok_serving, "_pool", pool)
    return pool


async def _seed_grok_account(
    *,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
    access: str = GROK_ACCESS_PLAIN,
    account_key: str = GROK_ACCOUNT_KEY,
) -> None:
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        await repo.upsert(
            ProviderAccountSnapshot(provider=GROK_PROVIDER, account_key=account_key, state=state),
            access_token=access,
            refresh_token=GROK_REFRESH_PLAIN,
        )


async def _account_state(account_key: str = GROK_ACCOUNT_KEY) -> str:
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        row = await repo.get(GROK_PROVIDER.key.value, account_key)
        assert row is not None
        return repo.to_snapshot(row).state.value


async def _create_grok_source(
    async_client: Any,
    *,
    model: str = PUBLIC_MODEL,
    upstream: str | None = UPSTREAM_MODEL,
) -> str:
    model_entry: dict[str, Any] = {"model": model, "displayName": model, "supportsStreaming": True}
    if upstream is not None:
        model_entry["rawMetadataJson"] = json.dumps({"upstream_model": upstream})
    response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Grok subscription",
            "kind": MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
            "baseUrl": "https://cli-chat-proxy.grok.com/v1",
            "supportsResponses": True,
            "models": [model_entry],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _create_openai_source(async_client: Any, *, model: str) -> str:
    response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": model,
            "baseUrl": "https://openai-source.invalid/v1",
            "apiKey": "token-x",
            "supportsChatCompletions": True,
            "supportsResponses": True,
            "models": [{"model": model, "displayName": model, "supportsStreaming": True}],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _create_key(
    async_client: Any,
    *,
    name: str,
    source_ids: list[str] | None,
    allowed_models: list[str] | None = None,
    limited: bool = False,
) -> tuple[str, str]:
    payload: dict[str, Any] = {"name": name}
    if source_ids is not None:
        payload["assignedSourceIds"] = source_ids
    if allowed_models is not None:
        payload["allowedModels"] = allowed_models
    if limited:
        payload["limits"] = [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 100_000}]
    created = await async_client.post("/api/api-keys/", json=payload)
    assert created.status_code == 200, created.text
    body = created.json()
    return body["key"], body["id"]


def _request_body(model: str = PUBLIC_MODEL, **extra: Any) -> dict[str, Any]:
    return {
        "model": model,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
        "stream": True,
        **extra,
    }


def _app(async_client: Any) -> Any:
    return async_client._transport.app


async def _drain(async_client: Any) -> None:
    service = getattr(_app(async_client).state, "proxy_service", None)
    if service is not None and hasattr(service, "drain_persistence_tasks"):
        await service.drain_persistence_tasks(timeout_seconds=5)


async def _source_rows(source_id: str) -> list[RequestLog]:
    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model_source_id == source_id))
        return list(result.scalars().all())


async def _reservations(api_key_id: str) -> list[ApiKeyUsageReservation]:
    async with SessionLocal() as session:
        result = await session.execute(
            select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.api_key_id == api_key_id)
        )
        return list(result.scalars().all())


def _error_code(response_json: dict[str, Any]) -> str | None:
    error = response_json.get("error")
    return error.get("code") if isinstance(error, dict) else None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
async def test_managed_grok_requires_assignment_and_current_account_support(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    second_key = "grok-account-2"
    await _seed_grok_account(account_key=second_key, access="second-fixture")
    unassigned, _ = await _create_key(async_client, name="before-discovery", source_ids=None)
    second_model = UPSTREAM_MODEL

    async def inventory(*, access_token: str, **kwargs: Any) -> list[grok.GrokModelInfo]:
        model = "other" if access_token == GROK_ACCESS_PLAIN else second_model
        return [grok.GrokModelInfo(model, model)]

    monkeypatch.setattr(grok, "list_grok_models", inventory)
    sync_url = "/api/provider-accounts/grok/auth/sync"
    first, second = await asyncio.gather(
        *(async_client.post(sync_url, json={"accountKey": account}) for account in (GROK_ACCOUNT_KEY, second_key))
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["models"] == ["grok/other"]
    assert second.json()["models"] == [PUBLIC_MODEL]
    source_id = first.json()["sourceId"]
    assert source_id and second.json()["sourceId"] == source_id
    assigned, _ = await _create_key(async_client, name="managed-grok", source_ids=[source_id])
    fake_relay.events = _success_events()
    denied = await async_client.post(path, headers={"Authorization": f"Bearer {unassigned}"}, json=_request_body())
    assert denied.status_code == 403 and _error_code(denied.json()) == "model_source_not_assigned"
    assert not fake_relay.calls
    headers = {"Authorization": f"Bearer {assigned}"}
    accepted = await async_client.post(path, headers=headers, json=_request_body())
    assert accepted.status_code == 200 and _DELTA_TEXT in accepted.text and "response.completed" in accepted.text
    assert [call.access_token for call in fake_relay.calls] == ["second-fixture"]
    second_model = "replacement"
    changed = await async_client.post(sync_url, json={"accountKey": second_key})
    assert changed.json()["models"] == ["grok/replacement"]
    unavailable = await async_client.post(path, headers=headers, json=_request_body())
    assert unavailable.status_code == 503 and _error_code(unavailable.json()) == "grok_no_active_account"
    async with SessionLocal() as session:
        row = await ProviderAccountRepository(session, TokenEncryptor()).get(GROK_PROVIDER.key, second_key)
        assert row is not None
        row.state = ProviderAccountState.PAUSED.value
        await session.commit()
    paused = await async_client.post(path, headers=headers, json=_request_body("grok/replacement"))
    assert paused.status_code == 503 and _error_code(paused.json()) == "grok_no_active_account"
    await _seed_grok_account(account_key=second_key, access="replacement-grant")
    stale = await async_client.post(path, headers=headers, json=_request_body("grok/replacement"))
    assert stale.status_code == 503 and _error_code(stale.json()) == "grok_no_active_account"
    assert len(fake_relay.calls) == 1
    await _drain(async_client)


@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
@pytest.mark.parametrize("transport", ["http", "auto"], ids=["forced-http", "bridge"])
async def test_manually_adopted_grok_uses_reviewed_owner_only(
    async_client,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    transport: str,
) -> None:
    from tests.integration.test_http_responses_bridge import (
        _install_proxy_settings,
        _make_app_settings,
        _make_dashboard_settings,
    )

    await _enable_api_key_auth(async_client)
    dashboard = _make_dashboard_settings()
    dashboard.api_key_auth_enabled = True
    dashboard.upstream_stream_transport = transport
    dashboard.http_downstream_transport_policy = "always_http" if transport == "http" else "always_websocket"
    _install_proxy_settings(monkeypatch, app_settings=_make_app_settings(enabled=True), dashboard_settings=dashboard)
    await _seed_grok_account()
    await _seed_grok_account(account_key="a-unconfirmed", access="unconfirmed")
    competing = await _create_grok_source(async_client, upstream="wrong")
    chosen = await _create_grok_source(async_client)
    assert (await async_client.patch(f"/api/model-sources/{competing}", json={"name": "A"})).status_code == 200
    sync_url = "/api/provider-accounts/grok/auth/sync"
    params = {"accountKey": GROK_ACCOUNT_KEY, "sourceId": chosen}
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo(UPSTREAM_MODEL, "Test")]))
    plan = (await async_client.post(f"{sync_url}/preview", json=params)).json()
    confirmed = await async_client.post(f"{sync_url}/apply", json={**params, "revision": plan["revision"]})
    assert confirmed.status_code == 200 and confirmed.json()["sourceId"] == chosen
    fake_relay.events = _success_events()
    for name, ids in (("competing", [competing]), ("unscoped", None)):
        key, _ = await _create_key(async_client, name=name, source_ids=ids)
        denied = await async_client.post(path, headers={"Authorization": f"Bearer {key}"}, json=_request_body())
        assert denied.status_code == 403 and _error_code(denied.json()) == "model_source_not_assigned"
    assert not fake_relay.calls
    key, _ = await _create_key(async_client, name="selected", source_ids=[competing, chosen])
    headers = {"Authorization": f"Bearer {key}"}
    accepted = await async_client.post(path, headers=headers, json=_request_body())
    assert accepted.status_code == 200 and "response.completed" in accepted.text
    assert [call.payload["model"] for call in fake_relay.calls] == [UPSTREAM_MODEL]
    assert fake_relay.calls[0].access_token == GROK_ACCESS_PLAIN
    disabled = await async_client.patch(f"/api/model-sources/{chosen}", json={"isEnabled": False})
    assert disabled.status_code == 200
    refused = await async_client.post(path, headers=headers, json=_request_body())
    assert refused.status_code == 503 and _error_code(refused.json()) == "model_source_disabled"
    assert (await async_client.delete(f"/api/model-sources/{chosen}")).status_code == 204
    missing = await async_client.post(path, headers=headers, json=_request_body())
    assert missing.status_code == 404 and _error_code(missing.json()) == "model_not_found"
    assert (await async_client.get(f"/v1/models/{PUBLIC_MODEL}", headers=headers)).status_code == 404
    sync = await async_client.post(sync_url, json={"accountKey": GROK_ACCOUNT_KEY})
    assert sync.json()["status"] == "review_required" and sync.json()["models"] == []
    assert len(fake_relay.calls) == 1


# -- the successful route ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
async def test_grok_regex_compatibility_on_public_routes(
    async_client, grok_pool: ProviderServingPool, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from tests.unit.test_grok import _FakeSession, _install_session, _sse_response

    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _ = await _create_key(async_client, name="grok-regex", source_ids=[source_id])
    frames = [f"data: {json.dumps(event.payload)}\n\n".encode() for event in _success_events()]
    session = _FakeSession(response=_sse_response(frames))
    _install_session(monkeypatch, session)

    pattern = r"^[\p{L}\p{N}\p{M}_. -]+$"

    def tool(name: str) -> dict[str, Any]:
        return {
            "type": "function",
            "name": name,
            "description": "Host card",
            "strict": False,
            "parameters": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "pattern": pattern, "minLength": 1},
                    "slug": {"type": "string", "pattern": "^[a-z-]+$"},
                    "negative": {"type": "string", "not": {"pattern": pattern}},
                    "double": {"type": "string", "not": {"not": {"pattern": pattern}}},
                    "compatible": {"not": {"pattern": "^bad$"}},
                },
            },
        }

    body = _request_body(
        tools=[tool("CreateHostCard")],
        input=[
            {"type": "additional_tools", "role": "developer", "tools": [tool("UpdateHostCard")]},
            {
                "type": "tool_search_call",
                "call_id": "search_1",
                "execution": "client",
                "status": "completed",
                "arguments": {"query": "hosts"},
            },
            {
                "type": "tool_search_output",
                "call_id": "search_1",
                "execution": "client",
                "status": "completed",
                "tools": [tool("SearchHostCard")],
            },
            {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        ],
    )
    response = await async_client.post(path, headers={"Authorization": f"Bearer {key}"}, json=body)
    assert response.status_code == 200, response.text
    assert "response.completed" in response.text
    assert len(session.calls) == 1
    outbound = session.calls[0]["json"]
    bundles = {item["type"]: item["tools"] for item in outbound["input"] if "tools" in item}
    for actual, expected in zip(
        [outbound["tools"][0], bundles["additional_tools"][0], bundles["tool_search_output"][0]],
        [tool("CreateHostCard"), tool("UpdateHostCard"), tool("SearchHostCard")],
        strict=True,
    ):
        expected["parameters"] = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "slug": {"type": "string"},
                "negative": {"type": "string"},
                "double": {"type": "string"},
                "compatible": {},
            },
        }
        assert actual == expected


@pytest.mark.asyncio
async def test_grok_model_streams_over_real_responses_route(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.events = _success_events()

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}", "session_id": "sess-grok-1"},
        body=json.dumps(
            _request_body(
                client_metadata={"harness": "codex"},
                stream_options={"include_obfuscation": False},
                prompt_cache_key="thread-grok-1",
            )
        ).encode(),
    )
    runner = asyncio.create_task(stream.run())
    # Live: the delta reaches the client while the relay still holds the stream open.
    await stream.wait_for_text("response.output_text.delta")
    await asyncio.wait_for(runner, timeout=10)
    await _drain(async_client)

    assert stream.status == 200
    received = stream.received().decode()
    assert "response.output_item.added" in received
    assert _DELTA_TEXT in received
    assert "response.completed" in received

    # One relay call, carrying the upstream model id and the seeded credential,
    # on the direct-egress degradation (no upstream proxy route in the suite).
    assert fake_relay.started == 1
    call = fake_relay.calls[0]
    assert call.access_token == GROK_ACCESS_PLAIN
    assert call.payload["model"] == UPSTREAM_MODEL
    assert call.payload["stream"] is True
    assert "previous_response_id" not in call.payload
    assert call.kwargs["allow_direct_egress"] is True
    assert call.kwargs["route"] is None

    # The public model governs policy, settlement and the request-log row.
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["success"]
    assert rows[0].model == PUBLIC_MODEL
    assert rows[0].model_source_kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
    assert rows[0].upstream_transport == "grok_cli_http"
    assert rows[0].upstream_status_code == 200
    assert rows[0].input_tokens == 42
    assert rows[0].output_tokens == 7

    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]
    assert reservations[0].input_tokens == 42
    assert reservations[0].output_tokens == 7

    assert get_source_bulkhead().in_flight(source_id) == 0
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "refresh_token"),
    [
        pytest.param(ANTIGRAVITY_PROVIDER, "antigravity-refresh-fixture", id="antigravity"),
        pytest.param(GITHUB_COPILOT_PROVIDER, None, id="copilot"),
        pytest.param(CURSOR_PROVIDER, None, id="cursor-key-exchange"),
        pytest.param(CURSOR_PROVIDER, "cursor-refresh-fixture", id="cursor-ide-sign-in"),
    ],
)
async def test_grok_model_cannot_use_an_active_foreign_provider_account(
    async_client,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    provider: ProviderDescriptor,
    refresh_token: str | None,
) -> None:
    async with SessionLocal() as session:
        await ProviderAccountRepository(session, TokenEncryptor()).upsert(
            ProviderAccountSnapshot(
                provider=provider, account_key="foreign-fixture", state=ProviderAccountState.ACTIVE
            ),
            access_token="foreign-access-fixture",
            refresh_token=refresh_token,
            provider_project_id="antigravity-project-fixture" if provider == ANTIGRAVITY_PROVIDER else None,
        )
    await _enable_api_key_auth(async_client)
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 503, response.text
    assert _error_code(response.json()) == "grok_no_active_account"
    assert fake_relay.started == 0
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("error", "grok_no_active_account")]
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_grok_rate_limit_maps_to_429_and_cools_the_account(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool, stream: bool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.error = GrokUpstreamError("rate_limited", "The Grok upstream rate limit was hit", 429)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=stream),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 429, response.text
    assert _error_code(response.json()) == "grok_rate_limited"
    assert fake_relay.started == 1
    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("error", "grok_rate_limited")]
    assert rows[0].upstream_status_code == 429
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() > 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_grok_credential_rejection_recodes_and_requests_reauth(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool, stream: bool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.error = GrokUpstreamError("invalid_credentials", "Grok credentials were rejected by the upstream", 401)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=stream),
        headers={"authorization": f"Bearer {key}"},
    )

    # Never 401/403: an API-key client would read that as its own key failing.
    assert response.status_code == 502, response.text
    assert _error_code(response.json()) == "model_source_credentials_error"
    assert fake_relay.started == 1
    assert await _account_state() == ProviderAccountState.REAUTH_REQUIRED.value
    rows = await _source_rows(source_id)
    assert rows[0].upstream_status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_grok_transport_failure_is_transient_and_released(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool, stream: bool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.error = GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=stream),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 502, response.text
    assert _error_code(response.json()) == "model_source_unreachable"
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() > 0.0


# -- ownership refusals: Grok-owned models never reach subscription accounts ------------------


@pytest.mark.asyncio
async def test_grok_unknown_model_is_refused_without_codex_fallback(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id])

    response = await async_client.post(
        "/v1/responses",
        json=_request_body("grok/does-not-exist"),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 404, response.text
    assert _error_code(response.json()) == "model_not_found"
    assert fake_relay.started == 0


@pytest.mark.asyncio
async def test_grok_disabled_source_is_refused_without_codex_fallback(async_client, fake_relay: _FakeRelay) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id])
    disabled = await async_client.patch(f"/api/model-sources/{source_id}", json={"isEnabled": False})
    assert disabled.status_code == 200, disabled.text

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 503, response.text
    body = response.json()
    assert _error_code(body) == "model_source_disabled"
    assert "Grok subscription model source" in body["error"]["message"]
    assert fake_relay.started == 0


@pytest.mark.asyncio
async def test_grok_model_outside_api_key_source_scope_is_refused(async_client, fake_relay: _FakeRelay) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    await _create_grok_source(async_client)
    other_source_id = await _create_openai_source(async_client, model="other-source-model")
    key, _key_id = await _create_key(async_client, name="scoped-key", source_ids=[other_source_id])

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 403, response.text
    assert _error_code(response.json()) == "model_source_not_assigned"
    assert fake_relay.started == 0


@pytest.mark.asyncio
async def test_grok_model_allows_only_allowlisted_keys(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(
        async_client,
        name="allowlisted",
        source_ids=[source_id],
        allowed_models=[PUBLIC_MODEL],
        limited=True,
    )
    fake_relay.events = _success_events()

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 200
    assert "response.completed" in response.text
    assert fake_relay.started == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/responses", _request_body(stream=False)),
        ("/backend-api/codex/responses", _request_body(stream=False)),
        ("/v1/responses", {key: value for key, value in _request_body().items() if key != "stream"}),
    ],
)
async def test_grok_json_completion_uses_one_stream_and_settles_once(
    async_client,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    path: str,
    body: dict[str, Any],
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-json", source_ids=[source_id], limited=True)
    fake_relay.events = _success_events()

    response = await async_client.post(path, json=body, headers={"authorization": f"Bearer {key}"})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    result = response.json()
    assert result["id"] == RESPONSE_ID
    assert result["status"] == "completed"
    assert result["model"] == PUBLIC_MODEL
    assert result["output"][0]["content"][0]["text"] == _DELTA_TEXT
    assert result["usage"] == {"input_tokens": 42, "output_tokens": 7, "total_tokens": 49}
    assert fake_relay.started == 1
    assert fake_relay.finished == 1


# -- unsupported surfaces: refused before any account selection --------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        (_request_body(stream=False, previous_response_id=RESPONSE_ID), "model_source_continuity_unsupported"),
        (_request_body(previous_response_id=RESPONSE_ID), "model_source_continuity_unsupported"),
        (
            _request_body(
                input=[{"role": "user", "content": [{"type": "input_file", "file_id": "file_123"}]}],
            ),
            "model_source_continuity_unsupported",
        ),
    ],
)
async def test_grok_unsupported_surfaces_are_refused_before_selection(
    async_client, fake_relay: _FakeRelay, body: dict[str, Any], expected_code: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json=body,
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert _error_code(response.json()) == expected_code
    assert fake_relay.started == 0
    assert await _reservations(_key_id) == []


@pytest.mark.asyncio
async def test_grok_compaction_trigger_is_refused(async_client, fake_relay: _FakeRelay) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, _key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    body = _request_body(
        input=[{"type": "compaction_trigger"}],
    )

    response = await async_client.post(
        "/v1/responses",
        json=body,
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert _error_code(response.json()) == "compaction_unsupported"
    assert fake_relay.started == 0
    assert await _reservations(_key_id) == []


@pytest.mark.asyncio
async def test_grok_owned_models_are_source_owned_for_the_websocket_guard(async_client, fake_relay: _FakeRelay) -> None:
    """Unknown, disabled and unassigned Grok-owned models bounce the WebSocket transport.

    The WebSocket ownership lookup is what turns a ``grok/<slug>`` request
    into the 503 HTTP-transport bounce; it must answer source-owned for a
    reserved id nobody serves (the HTTP refusal owns the specific verdict),
    for a served model, and for a disabled source.
    """
    await _enable_api_key_auth(async_client)
    ownership = await resolve_responses_model_source_ownership("grok/does-not-exist", None)
    assert ownership.value == "source_owned"

    await _create_grok_source(async_client)
    ownership = await resolve_responses_model_source_ownership(PUBLIC_MODEL, None)
    assert ownership.value == "source_owned"

    source_id = await _create_grok_source(async_client, model="grok/disabled-model", upstream="disabled-model")
    await async_client.patch(f"/api/model-sources/{source_id}", json={"isEnabled": False})
    ownership = await resolve_responses_model_source_ownership("grok/disabled-model", None)
    assert ownership.value == "source_owned"


@pytest.mark.parametrize("path", ["/backend-api/codex/responses", "/v1/responses"])
def test_managed_grok_direct_websocket_requires_http_before_codex_selection(
    app_instance, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from app.modules.proxy.service import ProxyService

    async def inventory(**kwargs: Any) -> list[grok.GrokModelInfo]:
        return [grok.GrokModelInfo(UPSTREAM_MODEL, "Observed")]

    monkeypatch.setattr(grok, "list_grok_models", inventory)
    selected = AsyncMock(return_value=None)
    monkeypatch.setattr(ProxyService, "_select_websocket_connect_account", selected)
    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        assert client.portal is not None
        client.portal.call(_seed_grok_account)
        sync = client.post("/api/provider-accounts/grok/auth/sync", json={"accountKey": GROK_ACCOUNT_KEY})
        assert sync.status_code == 200 and sync.json()["models"] == [PUBLIC_MODEL]
        with client.websocket_connect(f"ws://localhost{path}") as websocket:
            websocket.send_json({"type": "response.create", "model": PUBLIC_MODEL, "input": "hi"})
            event = websocket.receive_json()
            assert event["type"] == "error" and event["status"] == 503
            assert event["error"]["code"] == "model_source_requires_http_transport"
    selected.assert_not_awaited()


# -- lifecycle: disconnects, truncation ---------------------------------------------------------


@pytest.mark.asyncio
async def test_grok_disconnect_during_open_releases_without_health_effect(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.hold_first_event = asyncio.Event()

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
    )
    runner = asyncio.create_task(stream.run())
    while fake_relay.started == 0:
        await asyncio.sleep(0.01)
    stream.disconnect()
    await asyncio.wait_for(runner, timeout=10)
    await _drain(async_client)
    fake_relay.hold_first_event.set()

    # The relay was released, the reservation released, the attempt recorded,
    # and the merely-offered account was not cooled down.
    assert fake_relay.finished == 1
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["cancelled"]
    assert rows[0].error_code in {
        "client_disconnected_during_open",
        "source_stall_abandoned",
    }
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() == 0.0


@pytest.mark.asyncio
async def test_grok_disconnect_before_body_settles_release_equivalently(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    """A client that leaves once the 200 is out but before any body write.

    The body never started, so the generator settlement cannot run: the
    transport latch is the path that releases the relay, settles the
    reservation as released and records the abandoned attempt -- without any
    serving-health effect on the account that was serving.
    """
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.events = _success_events()
    fake_relay.hold_first_event = asyncio.Event()

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
        stall_response_start=True,
    )
    runner = asyncio.create_task(stream.run())
    try:
        while fake_relay.started == 0:
            await asyncio.sleep(0.01)
        fake_relay.hold_first_event.set()
        await stream.wait_for_response_start(timeout=5)
        assert stream.status == 200
        stream.disconnect()
        await asyncio.wait_for(runner, timeout=10)
    finally:
        fake_relay.hold_first_event.set()
        if not runner.done():
            runner.cancel()
    await _drain(async_client)

    assert stream.received() == b""
    assert fake_relay.finished >= 1
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["cancelled"]
    assert rows[0].error_code == "client_disconnected_before_body"
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() == 0.0


@pytest.mark.asyncio
async def test_grok_disconnect_after_delivered_delta_settles_the_estimate(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.events = [event for event in _success_events() if event.payload.get("type") != "response.completed"]
    fake_relay.hold_mid_stream = asyncio.Event()

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
    )
    runner = asyncio.create_task(stream.run())
    await stream.wait_for_text("response.output_text.delta")
    stream.disconnect()
    await asyncio.wait_for(runner, timeout=10)
    await _drain(async_client)
    fake_relay.hold_mid_stream.set()

    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]
    assert reservations[0].output_tokens == 2_048
    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("cancelled", "client_disconnected")]
    # A client departure mid-answer is release-equivalent for the account.
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() == 0.0


@pytest.mark.asyncio
async def test_grok_truncated_stream_fails_publicly_and_cools_transiently(
    async_client, fake_relay: _FakeRelay, grok_pool: ProviderServingPool
) -> None:
    """A relay that breaks off without a terminal ends the attempt as an error.

    The adapter ends its body cleanly, the public wrapper synthesizes the
    client-visible ``response.failed``, the dispatch records
    ``model_source_stream_truncated`` and releases the reservation, and the
    serving account cools down as a transient failure.
    """
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-key", source_ids=[source_id], limited=True)
    fake_relay.events = [event for event in _success_events() if event.payload.get("type") != "response.completed"]
    fake_relay.truncate_at_end = True

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
    )
    runner = asyncio.create_task(stream.run())
    await asyncio.wait_for(runner, timeout=10)
    await _drain(async_client)

    assert stream.status == 200
    received = stream.received().decode()
    assert "response.failed" in received
    assert "response.completed" not in received
    assert _DELTA_TEXT in received

    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("error", "model_source_stream_truncated")]
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() > 0.0
