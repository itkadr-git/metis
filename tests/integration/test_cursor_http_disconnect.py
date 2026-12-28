from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from functools import partial

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.crypto import TokenEncryptor
from app.db.models import ApiKeyLimit, ApiKeyUsageReservation, ProviderAccount, RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipIndex
from app.modules.proxy import api as proxy_api
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key
from tests.integration.test_cursor_http_turns import _REQUEST, _Peer
from tests.integration.test_cursor_subscription_responses import _confirm_cursor_mapping, _create_cursor_source
from tests.unit.test_cursor_serving import _end, _Stream, _text, _turn_end

pytestmark = pytest.mark.integration

_ACCOUNT_KEY = "cursor-user-42"
_DELTA = "synthetic cursor disconnect delta"
_LATE = "synthetic cursor late delta"
_FOLLOWUP = "synthetic cursor follow-up"
_TIMEOUT = 5.0


class _ObservedStream(_Stream):
    def __init__(self) -> None:
        super().__init__()
        self.reader_closed = asyncio.Event()
        self.close_calls = 0
        self.chunks_read = 0

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in super().iter_bytes():
                self.chunks_read += 1
                yield chunk
        finally:
            self.reader_closed.set()

    async def aclose(self) -> None:
        self.close_calls += 1
        await super().aclose()


async def _snapshot(source_id: str, key_id: str):
    async with SessionLocal() as session:
        reservations = list(
            await session.scalars(select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.api_key_id == key_id))
        )
        logs = list(await session.scalars(select(RequestLog).where(RequestLog.model_source_id == source_id)))
        charged = await session.scalar(select(ApiKeyLimit.current_value).where(ApiKeyLimit.api_key_id == key_id))
    return (
        {r.id: (r.status, r.input_tokens, r.output_tokens) for r in reservations},
        {r.id: (r.status, r.error_code, r.usage_origin, r.provider_account_ref) for r in logs},
        charged,
    )


@pytest.mark.parametrize("path", ["/v1/responses", "/backend-api/codex/responses"])
@pytest.mark.parametrize("during_open", [False, True], ids=["after-delta", "during-open"])
async def test_cursor_http_disconnect(
    async_client: AsyncClient,
    app_instance: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    during_open: bool,
) -> None:
    async with asyncio.timeout(_TIMEOUT):
        await _enable_api_key_auth(async_client)
        source_id = await _create_cursor_source(async_client)
        await _confirm_cursor_mapping(async_client, monkeypatch)
        key = await _key(async_client, [source_id], weeklyTokenLimit=100_000)
        async with SessionLocal() as session:
            account = (
                await session.scalars(select(ProviderAccount).where(ProviderAccount.account_key == _ACCOUNT_KEY))
            ).one()
        assert account.state == "active"

    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    ownership = CursorOwnershipIndex()
    native = _ObservedStream()
    native.emit(_text(_DELTA))
    opening = asyncio.Event()
    open_cancelled = asyncio.Event()
    retry = _Peer()
    open_count = 0

    async def open_agent(token: str, *, body: bytes, **kwargs: object) -> _Stream:
        nonlocal open_count
        assert token == "test-grant"
        open_count += 1
        assert len(ownership._claims) == 1
        if open_count == 1:
            await native.send_bytes(body)
            opening.set()
            if during_open:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    open_cancelled.set()
                    raise
            return native
        await retry.send_bytes(body)
        return retry

    monkeypatch.setattr(
        proxy_api,
        "open_cursor_source_stream",
        partial(cursor_serving.open_cursor_source_stream, agent_opener=open_agent, pool=pool, ownership=ownership),
    )
    headers = {"authorization": f"Bearer {key['key']}"}
    payload = {
        **_REQUEST,
        "input": [
            {"role": "user", "content": "Look it up."},
            {"type": "function_call", "name": "lookup", "call_id": "call-1", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "call-1", "output": _FOLLOWUP},
        ],
        "stream": True,
    }
    downstream = _AsgiStream(app=app_instance, path=path, headers=headers, body=json.dumps(payload).encode())
    bulkhead = get_source_bulkhead()

    async with asyncio.timeout(_TIMEOUT):
        async with asyncio.TaskGroup() as tasks:
            request = tasks.create_task(downstream.run())
            try:
                if during_open:
                    await opening.wait()
                    assert downstream.status is None
                else:
                    await downstream.wait_for_text(_DELTA, timeout=_TIMEOUT)
                    assert downstream.status == 200
                    assert b"response.output_text.delta" in downstream.received()
                    assert b"response.completed" not in downstream.received()
                    assert native.sent and not native.closed
                assert bulkhead.in_flight(source_id) == 1
                assert len(ownership._active) == 1
            finally:
                downstream.disconnect()
            await request
        await app_instance.state.proxy_service.drain_persistence_tasks(timeout_seconds=_TIMEOUT)

    assert bulkhead.in_flight(source_id) == 0
    assert len(native.sent) == 1
    assert not ownership._active and not ownership._claims
    assert pool.cooldown_remaining(ProviderKey.CURSOR, _ACCOUNT_KEY) == timedelta(0)
    if during_open:
        assert open_cancelled.is_set()
        assert not downstream.received()
    else:
        assert native.reader_closed.is_set()
        assert native.closed and native.close_calls == 1
        assert native.chunks_read == 1

    async with asyncio.timeout(_TIMEOUT):
        cancelled_reservations, cancelled_logs, charged = await _snapshot(source_id, key["id"])
        [(state, input_tokens, output_tokens)] = cancelled_reservations.values()
        if during_open:
            assert (state, input_tokens, output_tokens, charged) == ("released", None, None, 0)
            error, origin = "client_disconnected_during_open", "unavailable"
        else:
            assert state == "finalized" and input_tokens is not None and input_tokens > 0
            assert output_tokens == 2_048
            assert charged == input_tokens + output_tokens
            error, origin = "client_disconnected", "estimated"
        assert list(cancelled_logs.values()) == [("cancelled", error, origin, account.request_log_ref)]

        if not during_open:
            native.emit(_text(_LATE), _turn_end(), _end())
        response = await async_client.post(path, headers=headers, json=payload)
        assert response.status_code == 200
        assert _FOLLOWUP in response.text and "response.completed" in response.text
        assert b"response.completed" not in downstream.received()
        assert _LATE.encode() not in downstream.received() and _LATE not in response.text
        assert open_count == 2 and retry.closed
        assert [m["role"] for m in retry.history] == ["user", "assistant", "tool"]
        assert retry.action == "Continue, using the tool results above."
        assert "response.function_call_arguments" not in response.text
        assert bulkhead.in_flight(source_id) == 0
        if not during_open:
            assert native.chunks_read == 1 and native.close_calls == 1

        reservations, logs, total = await _snapshot(source_id, key["id"])
        assert len(reservations) == len(logs) == 2
        assert {k: reservations.pop(k) for k in cancelled_reservations} == cancelled_reservations
        assert {k: logs.pop(k) for k in cancelled_logs} == cancelled_logs
        assert list(reservations.values()) == [("finalized", 10, 4)]
        assert list(logs.values()) == [("success", None, "provider", account.request_log_ref)]
        assert total == charged + 14
