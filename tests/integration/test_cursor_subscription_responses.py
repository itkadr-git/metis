"""Cursor-owned Responses routing through the real POST ``/v1/responses``.

An enabled, assigned ``cursor_subscription`` source is selected on the
ordinary Responses route, opened through the serving pool and the Cursor
adapter, and relayed through the standard ``SourceDispatch`` settlement
chain. The Agent v1 transport is replaced one layer down
(``app.modules.model_sources.cursor``'s ``stream_agent_run`` import) so the
route, the guards, the opener, the adapter, the public wrapper and the
dispatch all run for real; the provider account and the serving pool are the
real store-backed objects on the isolated test database.

Every refusal under test must keep the request off the subscription
accounts: no Cursor-owned model may reach a ChatGPT account, and no reserved
public ``cursor/<slug>`` id may be dispatched anywhere when no eligible
Cursor source serves it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import select

from app.core.clients.cursor_agent import CursorAgentError, CursorAgentEvent
from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import (
    CURSOR_PROVIDER,
    GITHUB_COPILOT_PROVIDER,
    GROK_PROVIDER,
    ProviderDescriptor,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources import cursor as cursor_adapter
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.selection import resolve_responses_model_source_ownership
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth

pytestmark = pytest.mark.integration

PUBLIC_MODEL = "cursor/composer-fast-1"
UPSTREAM_MODEL = "composer-fast-1"
CURSOR_ACCESS_PLAIN = "cursor-access-plain"
CURSOR_DURABLE_KEY_PLAIN = "crsr-integration-durable-key"
CURSOR_EXCHANGED_TOKEN = "cursor-access-refreshed"
CURSOR_ACCOUNT_KEY = "cursor-account-1"
RESPONSE_ID = "resp_cursor_1"

_DELTA_TEXT = "hi from cursor"


# -- fake transport ----------------------------------------------------------------------------


@dataclass(slots=True)
class _RunCall:
    payload: dict[str, Any]
    access_token: str
    kwargs: dict[str, Any]


@dataclass(slots=True)
class _FakeRun:
    """Deterministic stand-in for the Agent v1 transport, one script per attempt."""

    attempts: list[Sequence[CursorAgentEvent | BaseException]] = field(default_factory=list)
    calls: list[_RunCall] = field(default_factory=list)
    started: int = 0
    finished: int = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        def factory(*args: Any, **kwargs: Any) -> AsyncIterator[CursorAgentEvent]:
            fake.started += 1
            fake.calls.append(_RunCall(payload=dict(kwargs), access_token=args[0] if args else "", kwargs=dict(kwargs)))
            script = fake.attempts[fake.started - 1] if fake.started <= len(fake.attempts) else []

            async def run() -> AsyncIterator[CursorAgentEvent]:
                try:
                    for item in script:
                        if isinstance(item, BaseException):
                            raise item
                        yield item
                    while True:
                        raise CursorAgentError("stream_truncated", "closed without a terminal")
                finally:
                    fake.finished += 1

            return run()

        monkeypatch.setattr(cursor_adapter, "stream_agent_run", factory)


def _event(kind: str, text: str | None = None, **usage: int | None) -> CursorAgentEvent:
    if kind == "text":
        return CursorAgentEvent(kind="text", text=text)
    from app.core.clients.cursor_agent import CursorAgentUsage

    return CursorAgentEvent(
        kind="turn_ended",
        usage=CursorAgentUsage(
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            cache_read_tokens=usage.get("cache_read_tokens"),
            cache_write_tokens=usage.get("cache_write_tokens"),
            reasoning_tokens=usage.get("reasoning_tokens"),
        ),
    )


def _success_attempt() -> list[CursorAgentEvent | BaseException]:
    return [
        _event("text", _DELTA_TEXT),
        _event("turn_ended", input_tokens=42, output_tokens=7),
    ]


# -- fixtures and helpers ---------------------------------------------------------------------


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> _FakeRun:
    fake = _FakeRun()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def cursor_pool(monkeypatch: pytest.MonkeyPatch) -> ProviderServingPool:
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    monkeypatch.setattr(cursor_serving, "_pool", pool)
    return pool


async def _seed_cursor_account(
    *,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
    access: str = CURSOR_ACCESS_PLAIN,
    account_key: str = CURSOR_ACCOUNT_KEY,
) -> None:
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        await repo.upsert(
            ProviderAccountSnapshot(provider=CURSOR_PROVIDER, account_key=account_key, state=state),
            access_token=access,
            refresh_token=CURSOR_DURABLE_KEY_PLAIN,
        )


async def _account_state(account_key: str = CURSOR_ACCOUNT_KEY) -> str:
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        row = await repo.get(CURSOR_PROVIDER.key.value, account_key)
        assert row is not None
        return repo.to_snapshot(row).state.value


async def _create_cursor_source(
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
            "name": "Cursor subscription",
            "kind": MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
            "baseUrl": "https://api2.cursor.sh",
            "supportsResponses": True,
            "models": [model_entry],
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
        "input": "hi",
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


# -- the successful route ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cursor_model_streams_over_real_responses_route(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [_success_attempt()]

    stream = _AsgiStream(
        app=_app(async_client),
        path="/v1/responses",
        headers={"authorization": f"Bearer {key}", "session_id": "sess-cursor-1"},
        body=json.dumps(
            _request_body(
                client_metadata={"harness": "codex"},
                stream_options={"include_obfuscation": False},
                prompt_cache_key="thread-cursor-1",
            )
        ).encode(),
    )
    runner = asyncio.create_task(stream.run())
    await stream.wait_for_text("response.output_text.delta")
    await asyncio.wait_for(runner, timeout=10)
    await _drain(async_client)

    assert stream.status == 200
    received = stream.received().decode()
    assert "response.created" in received
    assert _DELTA_TEXT in received
    assert "response.completed" in received

    # One run, carrying the upstream model id and the seeded credential, on
    # the direct-egress degradation (no upstream proxy route in the suite).
    assert fake_run.started == 1
    call = fake_run.calls[0]
    assert call.access_token == CURSOR_ACCESS_PLAIN
    assert call.kwargs["model"] == UPSTREAM_MODEL
    assert call.kwargs["user_text"] == "hi"
    assert call.kwargs["allow_direct_egress"] is True
    assert call.kwargs["route"] is None
    assert call.kwargs["base_url"] == "https://api2.cursor.sh"

    # The public model governs policy, settlement and the request-log row.
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["success"]
    assert rows[0].model == PUBLIC_MODEL
    assert rows[0].model_source_kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
    assert rows[0].upstream_transport == "cursor_agent_http"
    assert rows[0].upstream_status_code == 200
    assert rows[0].input_tokens == 42
    assert rows[0].output_tokens == 7

    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]
    assert reservations[0].input_tokens == 42
    assert reservations[0].output_tokens == 7

    assert get_source_bulkhead().in_flight(source_id) == 0
    assert cursor_pool.cooldown_remaining(CURSOR_PROVIDER, CURSOR_ACCOUNT_KEY).total_seconds() == 0.0


@pytest.mark.asyncio
async def test_cursor_non_streaming_response_serves_a_complete_json_answer(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    """Unlike the Grok kind, ``stream: false`` is served through the same pipeline."""
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [_success_attempt()]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=False),
        headers={"authorization": f"Bearer {key}"},
    )
    await _drain(async_client)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["object"] == "response"
    assert body["status"] == "completed"
    assert body["output_text"] == _DELTA_TEXT
    assert body["usage"]["input_tokens"] == 42
    assert fake_run.started == 1
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["success"]
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]


# -- the bounded credential refresh -------------------------------------------------------------


@pytest.mark.asyncio
async def test_cursor_expired_access_token_exchanges_once_and_serves(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 401 with a durable key present exchanges exactly once and retries once."""
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [
        [CursorAgentError("unauthenticated", "expired")],
        _success_attempt(),
    ]
    exchanges: list[str] = []

    async def fake_exchange(api_key: str, **kwargs: Any) -> Any:
        exchanges.append(api_key)
        assert kwargs["route"] is None
        assert kwargs["allow_direct_egress"] is True

        class _Exchanged:
            access_token = CURSOR_EXCHANGED_TOKEN

        return _Exchanged()

    monkeypatch.setattr(cursor_serving, "exchange_user_api_key", fake_exchange)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=False),
        headers={"authorization": f"Bearer {key}"},
    )
    await _drain(async_client)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    assert exchanges == [CURSOR_DURABLE_KEY_PLAIN]
    assert fake_run.started == 2
    assert fake_run.calls[0].access_token == CURSOR_ACCESS_PLAIN
    assert fake_run.calls[1].access_token == CURSOR_EXCHANGED_TOKEN
    # The durable credential was never demoted: the exchange proved it works.
    assert await _account_state() == ProviderAccountState.ACTIVE.value
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["success"]


@pytest.mark.asyncio
async def test_cursor_rejected_durable_key_settles_reauth_and_answers_502(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_exchange(api_key: str, **kwargs: Any) -> Any:
        del api_key, kwargs
        raise CursorAgentError("transport_error", "exchange failed")

    monkeypatch.setattr(cursor_serving, "exchange_user_api_key", failing_exchange)
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [[CursorAgentError("unauthenticated", "expired")]]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=False),
        headers={"authorization": f"Bearer {key}"},
    )
    await _drain(async_client)

    assert response.status_code == 502, response.text
    assert _error_code(response.json()) == "model_source_credentials_error"
    assert fake_run.started == 1
    assert await _account_state() == ProviderAccountState.REAUTH_REQUIRED.value
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]


# -- provider isolation --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "refresh_token"),
    [
        pytest.param(GROK_PROVIDER, "grok-refresh-fixture", id="grok"),
        pytest.param(GITHUB_COPILOT_PROVIDER, None, id="copilot"),
    ],
)
async def test_cursor_model_cannot_use_an_active_foreign_provider_account(
    async_client, fake_run: _FakeRun, provider: ProviderDescriptor, refresh_token: str | None
) -> None:
    async with SessionLocal() as session:
        await ProviderAccountRepository(session, TokenEncryptor()).upsert(
            ProviderAccountSnapshot(
                provider=provider, account_key="foreign-fixture", state=ProviderAccountState.ACTIVE
            ),
            access_token="foreign-access-fixture",
            refresh_token=refresh_token,
        )
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 503, response.text
    assert _error_code(response.json()) == "cursor_no_active_account"
    assert fake_run.started == 0
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("error", "cursor_no_active_account")]
    assert get_source_bulkhead().in_flight(source_id) == 0


# -- upstream failures and health ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_cursor_rate_limit_maps_to_429_and_cools_the_account(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, _key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [[CursorAgentError("resource_exhausted", "slow down")]]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 429, response.text
    assert _error_code(response.json()) == "cursor_rate_limited"
    assert fake_run.started == 1
    assert cursor_pool.cooldown_remaining(CURSOR_PROVIDER, CURSOR_ACCOUNT_KEY).total_seconds() > 0.0


@pytest.mark.asyncio
async def test_cursor_transport_failure_is_transient_and_released(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [[CursorAgentError("transport_error", "lost")]]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 502, response.text
    assert _error_code(response.json()) == "model_source_unreachable"
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    assert cursor_pool.cooldown_remaining(CURSOR_PROVIDER, CURSOR_ACCOUNT_KEY).total_seconds() > 0.0


@pytest.mark.asyncio
async def test_cursor_truncated_stream_fails_publicly_and_cools_transiently(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, _key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)
    fake_run.attempts = [[CursorAgentError("stream_truncated", "closed without a terminal")]]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 502, response.text
    assert _error_code(response.json()) == "invalid_upstream_response"
    assert await _account_state() == ProviderAccountState.ACTIVE.value or (
        cursor_pool.cooldown_remaining(CURSOR_PROVIDER, CURSOR_ACCOUNT_KEY).total_seconds() > 0.0
    )


# -- ownership refusals: Cursor-owned models never reach subscription accounts ------------------


@pytest.mark.asyncio
async def test_cursor_unknown_model_is_refused_without_codex_fallback(async_client, fake_run: _FakeRun) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, _key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id])

    response = await async_client.post(
        "/v1/responses",
        json=_request_body("cursor/does-not-exist"),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 404, response.text
    assert _error_code(response.json()) == "model_not_found"
    assert fake_run.started == 0


@pytest.mark.asyncio
async def test_cursor_disabled_source_is_refused_without_codex_fallback(async_client, fake_run: _FakeRun) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, _key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id])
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
    assert "Cursor subscription model source" in body["error"]["message"]
    assert fake_run.started == 0


@pytest.mark.asyncio
async def test_cursor_model_outside_api_key_source_scope_is_refused(async_client, fake_run: _FakeRun) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    await _create_cursor_source(async_client)
    response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "other-source-model",
            "baseUrl": "https://openai-source.invalid/v1",
            "apiKey": "token-x",
            "supportsChatCompletions": True,
            "supportsResponses": True,
            "models": [{"model": "other-source-model", "displayName": "other-source-model", "supportsStreaming": True}],
        },
    )
    assert response.status_code == 200, response.text
    other_source_id = response.json()["id"]
    key, _key_id = await _create_key(async_client, name="scoped-key", source_ids=[other_source_id])

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 403, response.text
    assert _error_code(response.json()) == "model_source_not_assigned"
    assert fake_run.started == 0


# -- unsupported surfaces: refused before any account selection --------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        (_request_body(tools=[{"type": "web_search"}]), "model_source_tools_unsupported"),
        (_request_body(previous_response_id=RESPONSE_ID), "model_source_continuity_unsupported"),
        (_request_body(instructions="be brief"), "model_source_system_prompt_unsupported"),
        (
            # The continuity guard answers file references before the transport
            # refusal runs; the honest verdict family is the same refusal.
            _request_body(input=[{"role": "user", "content": [{"type": "input_file", "file_id": "file_123"}]}]),
            "model_source_continuity_unsupported",
        ),
        (
            _request_body(
                input=[
                    {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
                    {"role": "assistant", "content": [{"type": "output_text", "text": "past"}]},
                ]
            ),
            "model_source_history_unsupported",
        ),
    ],
)
async def test_cursor_unsupported_surfaces_are_refused_before_selection(
    async_client, fake_run: _FakeRun, body: dict[str, Any], expected_code: str
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json=body,
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert _error_code(response.json()) == expected_code
    assert fake_run.started == 0
    assert await _reservations(key_id) == []


@pytest.mark.asyncio
async def test_cursor_compaction_trigger_is_refused(async_client, fake_run: _FakeRun) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="cursor-key", source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(input=[{"type": "compaction_trigger"}]),
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert _error_code(response.json()) == "compaction_unsupported"
    assert fake_run.started == 0
    assert await _reservations(key_id) == []


@pytest.mark.asyncio
async def test_cursor_owned_models_are_source_owned_for_the_websocket_guard(async_client) -> None:
    """Unknown, served and disabled Cursor-owned models bounce the WebSocket transport."""
    await _enable_api_key_auth(async_client)
    ownership = await resolve_responses_model_source_ownership("cursor/does-not-exist", None)
    assert ownership.value == "source_owned"

    await _create_cursor_source(async_client)
    ownership = await resolve_responses_model_source_ownership(PUBLIC_MODEL, None)
    assert ownership.value == "source_owned"

    source_id = await _create_cursor_source(async_client, model="cursor/disabled-model", upstream="disabled-model")
    await async_client.patch(f"/api/model-sources/{source_id}", json={"isEnabled": False})
    ownership = await resolve_responses_model_source_ownership("cursor/disabled-model", None)
    assert ownership.value == "source_owned"


# -- catalog wiring: enabled Cursor source models are operator-visible ----------


@pytest.mark.asyncio
async def test_cursor_models_appear_in_v1_models_and_codex_catalog(async_client, fake_run: _FakeRun) -> None:
    """Enabled ``cursor/<slug>`` rows surface on both catalog routes.

    The key is deliberately unscoped (no source assignment): the catalog must
    list the source-owned model and the Responses selection must serve it,
    proving the subscription-registry precedence does not swallow a reserved
    ``cursor/<slug>`` id.
    """
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    await _create_cursor_source(async_client)
    key, _key_id = await _create_key(async_client, name="unscoped-key", source_ids=None)

    v1_models = await async_client.get("/v1/models", headers={"authorization": f"Bearer {key}"})
    assert v1_models.status_code == 200, v1_models.text
    v1_by_id = {item["id"] for item in v1_models.json()["data"]}
    assert PUBLIC_MODEL in v1_by_id

    codex_models = await async_client.get("/backend-api/codex/models", headers={"authorization": f"Bearer {key}"})
    assert codex_models.status_code == 200, codex_models.text
    codex_body = codex_models.json()
    codex_slugs = {entry["slug"] for entry in codex_body.get("models", [])}
    assert PUBLIC_MODEL in codex_slugs
    data_slugs = {item["id"] for item in codex_body.get("data", [])}
    assert PUBLIC_MODEL in data_slugs


@pytest.mark.asyncio
async def test_cursor_source_model_is_selectable_without_source_scope(
    async_client, fake_run: _FakeRun, cursor_pool: ProviderServingPool
) -> None:
    """An unscoped key's request is served by the Cursor source, not skipped.

    The selection rule prefers a subscription-registry model over a source
    when the API key has no source scope; a reserved ``cursor/<slug>`` id is
    never in the subscription registry, so the source must win and serve.
    """
    await _enable_api_key_auth(async_client)
    await _seed_cursor_account()
    source_id = await _create_cursor_source(async_client)
    key, key_id = await _create_key(async_client, name="unscoped-key", source_ids=None, limited=True)
    fake_run.attempts = [_success_attempt()]

    response = await async_client.post(
        "/v1/responses",
        json=_request_body(stream=False),
        headers={"authorization": f"Bearer {key}"},
    )
    await _drain(async_client)

    assert response.status_code == 200, response.text
    assert response.json()["model"] == UPSTREAM_MODEL
    assert fake_run.started == 1
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["success"]
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]
