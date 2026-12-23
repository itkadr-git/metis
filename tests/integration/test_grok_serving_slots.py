"""Concurrent Grok dispatches share account slots across keys, models and response formats."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient

from app.core.clients import grok
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok as grok_adapter
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _OTHER, _PUBLIC, _configure, _key, _onboard
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_route_failures import _install_transport
from tests.integration.test_grok_subscription_responses import (
    GROK_ACCOUNT_KEY,
    PUBLIC_MODEL,
    _app,
    _create_grok_source,
    _FakeRelay,
    _request_body,
    _reservations,
    _seed_grok_account,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses"


@pytest.mark.parametrize(
    ("route", "other", "stream", "transport"), [(_V1, _NATIVE, True, "http"), (_NATIVE, _V1, False, "auto")]
)
async def test_busy_grok_account_never_serves_two_routes_at_once(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    route: str,
    other: str,
    stream: bool,
    transport: str,
) -> None:
    await _enable_api_key_auth(async_client)
    _install_transport(monkeypatch, transport)
    inventory = AsyncMock(return_value=[grok.GrokModelInfo("alpha", "Alpha"), grok.GrokModelInfo("beta", "Beta")])
    monkeypatch.setattr(grok, "list_grok_models", inventory)
    source_id = await _onboard(async_client, "first")
    inventory.return_value = [grok.GrokModelInfo("gamma", "Gamma")]
    assert await _onboard(async_client, "second") == source_id
    key_id, headers = await _key(async_client, "held", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    other_id, other_headers = await _key(
        async_client, "competing", assignedSourceIds=[source_id], weeklyTokenLimit=100000
    )
    fake_relay.events = _success_events()
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    busy_body = _request_body("grok/beta", stream=not stream)
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        held = group.create_task(
            async_client.post(route, headers=headers, json=_request_body("grok/alpha", stream=stream))
        )
        await hold.entered.wait()
        fake_relay.hold_first_event = None
        try:
            decrypt = Mock(side_effect=AssertionError("busy or unconfirmed account must not be decrypted"))
            with monkeypatch.context() as checks:
                checks.setattr(ProviderAccountRepository, "decrypt_credentials", decrypt)
                busy = await async_client.post(other + "/", headers=other_headers, json=busy_body)
            assert busy.status_code == 503 and busy.json()["error"]["code"] == "model_source_busy"
            assert busy.headers["retry-after"] == "1" and "first" not in busy.text and source_id not in busy.text
            decrypt.assert_not_called()
            assert fake_relay.started == 1 and not held.done()
            assert get_source_bulkhead().in_flight(source_id) == 1
            assert [r.status for r in await _reservations(other_id)] == ["released"]
            (refusal,) = await _source_rows(source_id)
            assert (refusal.status, refusal.error_code, refusal.upstream_status_code) == (
                "error",
                "model_source_busy",
                None,
            )
            assert grok_pool.cooldown_remaining(GROK_PROVIDER, "first") == timedelta(0)
        finally:
            hold.set()
    assert held.result().status_code == 200 and "hi from grok" in held.result().text
    assert [r.status for r in await _reservations(key_id)] == ["finalized"]
    recovered = await async_client.post(other, headers=other_headers, json=busy_body)
    assert recovered.status_code == 200 and "hi from grok" in recovered.text
    assert fake_relay.started == fake_relay.finished == 2
    assert [call.payload["model"] for call in fake_relay.calls] == ["alpha", "beta"]
    assert sorted(r.status for r in await _reservations(other_id)) == ["finalized", "released"]
    assert get_source_bulkhead().in_flight(source_id) == 0


async def test_two_live_http_relays_block_a_third_until_one_finishes(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grok_pool: ProviderServingPool
) -> None:
    from aiohttp import web

    from tests.integration.model_source_helpers import stub_source_upstreams
    from tests.integration.test_model_source_dispatch import _USAGE, _completed, _created

    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "held-http", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    other_id, other = await _key(async_client, "next-http", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    opened = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]
    accounts: list[str] = []

    async def upstream(request: web.Request) -> web.StreamResponse:
        fixture = {f"Bearer fixture-{name}": name for name in ("first", "second")}
        ordinal = len(accounts)
        accounts.append(fixture.get(request.headers.get("Authorization", ""), "unknown"))
        assert request.path == "/v1/responses" and (await request.json())["stream"] is True
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        response_id = f"resp_slot_{ordinal}"
        await response.write(_created(response_id))
        if ordinal < 2:
            opened[ordinal].set()
            await release[ordinal].wait()
        await response.write(_completed(_USAGE, response_id))
        await response.write_eof()
        return response

    async with stub_source_upstreams() as start:
        endpoint = await start(upstream, handler_cancellation=True, shutdown_timeout=1.0)
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", endpoint)
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            try:
                first = group.create_task(async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC)))
                await opened[0].wait()
                second = group.create_task(
                    async_client.post(_NATIVE, headers=other, json=_request_body(_OTHER, stream=False))
                )
                await opened[1].wait()
                assert set(accounts) == {"first", "second"}
                busy = await async_client.post(_V1, headers=other, json=_request_body(_PUBLIC, stream=False))
                assert busy.status_code == 503 and busy.json()["error"]["code"] == "model_source_busy"
                assert busy.headers["retry-after"] == "1" and len(accounts) == 2
                assert get_source_bulkhead().in_flight(source_id) == 2
                release[0].set()
                first_answer = await first
                assert first_answer.status_code == 200 and "response.completed" in first_answer.text
                assert not second.done()
                retry = await async_client.post(_V1, headers=other, json=_request_body(_PUBLIC, stream=False))
                assert retry.status_code == 200 and retry.json()["id"] == "resp_slot_2"
                assert accounts == [accounts[0], accounts[1], accounts[0]] and not second.done()
            finally:
                for gate in release:
                    gate.set()
        assert second.result().status_code == 200 and second.result().json()["id"] == "resp_slot_1"
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert [r.status for r in await _reservations(key_id)] == ["finalized"]
    assert sorted(r.status for r in await _reservations(other_id)) == ["finalized", "finalized", "released"]
    rows = await _source_rows(source_id)
    assert sorted(r.status for r in rows) == ["error", "success", "success", "success"]
    assert [r.error_code for r in rows if r.status == "error"] == ["model_source_busy"]


async def test_grok_uses_free_account_while_an_older_request_is_still_open(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "rotating", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        held = group.create_task(async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC)))
        await hold.entered.wait()
        fake_relay.hold_first_event = None
        try:
            for model in (_OTHER, _PUBLIC):
                result = await async_client.post(_NATIVE, headers=headers, json=_request_body(model, stream=False))
                assert result.status_code == 200 and result.json()["model"] == model
            assert not held.done()
            identities = [call.access_token == fake_relay.calls[0].access_token for call in fake_relay.calls]
            assert identities == [True, False, False]
        finally:
            hold.set()
    assert held.result().status_code == 200 and fake_relay.finished == 3
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize("before_body", [True, False])
async def test_grok_disconnect_keeps_slot_until_transport_is_closed(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    before_body: bool,
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    _, headers = await _key(async_client, "disconnect", assignedSourceIds=[source_id])
    closing, finish_close = asyncio.Event(), asyncio.Event()
    calls = 0

    async def relay(*args: Any, **kwargs: Any) -> AsyncIterator[grok.GrokStreamEvent]:
        nonlocal calls
        calls += 1
        held = calls == 1
        try:
            for event in _success_events():
                if held and event.event_type == "response.completed":
                    await asyncio.Event().wait()
                yield event
        finally:
            if held:
                closing.set()
                await finish_close.wait()

    monkeypatch.setattr(grok_adapter, "stream_grok_response", relay)
    stream = _AsgiStream(
        app=_app(async_client),
        path=_V1,
        headers=headers,
        body=json.dumps(_request_body()).encode(),
        stall_response_start=before_body,
    )
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(stream.run())
        if before_body:
            await stream.wait_for_response_start(timeout=5)
        else:
            await stream.wait_for_text("response.output_text.delta", timeout=5)
        stream.disconnect()
        try:
            await closing.wait()
            refused = await async_client.post(_NATIVE, headers=headers, json=_request_body(stream=False))
            assert (refused.status_code, calls) == (503, 1)
            assert refused.json()["error"]["code"] == "model_source_busy"
        finally:
            finish_close.set()
    resumed = await async_client.post(_V1, headers=headers, json=_request_body(stream=False))
    assert resumed.status_code == 200 and resumed.json()["model"] == PUBLIC_MODEL
    assert calls == 2 and get_source_bulkhead().in_flight(source_id) == 0
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) == timedelta(0)


async def test_direct_transport_close_releases_partially_consumed_grok_stream(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    from app.modules.model_sources.grok_serving import open_grok_source_stream

    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    _, headers = await _key(async_client, "partial-close", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    body = _request_body("grok-code-fast-1")
    held = await open_grok_source_stream(body, public_model=PUBLIC_MODEL, pool=grok_pool)
    assert isinstance(held.body, AsyncGenerator)
    try:
        assert b"response.created" in await anext(held.body)
        await asyncio.gather(held.aclose(), held.aclose())
        assert fake_relay.finished == 1
        hold = _RelayHold()
        fake_relay.hold_first_event = hold
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            next_request = group.create_task(async_client.post(_V1, headers=headers, json=_request_body(stream=False)))
            await hold.entered.wait()
            fake_relay.hold_first_event = None
            try:
                await held.aclose()
                await held.body.aclose()
                busy = await async_client.post(_V1, headers=headers, json=_request_body(stream=False))
                assert busy.status_code == 503 and busy.json()["error"]["code"] == "model_source_busy"
            finally:
                hold.set()
        result = next_request.result()
        assert result.status_code == 200 and result.json()["model"] == PUBLIC_MODEL
        assert fake_relay.started == fake_relay.finished == 2
    finally:
        await held.aclose()
        await held.body.aclose()
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) == timedelta(0)


async def test_manual_grok_source_refuses_expired_account_before_relay(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key_id, headers = await _key(async_client, "expired", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    async with SessionLocal() as session:
        row = await ProviderAccountRepository(session, TokenEncryptor()).get(GROK_PROVIDER.key, GROK_ACCOUNT_KEY)
        assert row is not None
        row.access_expires_at = utcnow() - timedelta(seconds=5)
        await session.commit()
    fake_relay.events = _success_events()
    response = await async_client.post(_V1, headers=headers, json=_request_body())
    assert response.status_code == 503 and response.json()["error"]["code"] == "grok_no_active_account"
    assert not fake_relay.calls and [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
