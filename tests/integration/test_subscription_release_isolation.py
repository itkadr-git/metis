"""Exercise a single provider shutdown while Codex is streaming on the same client key."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.core.clients import grok
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.utils.sse import format_sse_event
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok_serving
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.test_api_key_source_policy import _read_key
from tests.integration.test_grok_client_catalog import (
    _OTHER,
    _PRIVATE,
    _PUBLIC,
    _configure,
    _expect_hidden,
    _grok_ids,
    _key,
)
from tests.integration.test_grok_subscription_path import gateway as gateway
from tests.integration.test_grok_subscription_responses import (
    _request_body,
    _reservations,
    _source_rows,
    _success_events,
)
from tests.integration.test_http_responses_bridge import _collect_sse_events, _import_account
from tests.unit.test_account_provider_serving import _FakeClock

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_NATIVE = "/backend-api/codex/responses"
_V1 = "/v1/responses"
_CODEX = "gpt-5.1"
_CACHE = "shared-client-cache-input"


@dataclass
class _Providers:
    outcome: str
    finish_codex: asyncio.Event = field(default_factory=asyncio.Event)
    finish_grok: asyncio.Event = field(default_factory=asyncio.Event)
    connections: list[str] = field(default_factory=list)
    codex_calls: list[dict[str, Any]] = field(default_factory=list)
    grok_calls: list[dict[str, Any]] = field(default_factory=list)

    async def codex(self, request: web.Request) -> web.WebSocketResponse:
        self.connections.append(request.headers.get("chatgpt-account-id", ""))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            self.codex_calls.append(message.json())
            info = {"id": f"resp_codex_{len(self.codex_calls)}", "object": "response", "model": _CODEX}
            await ws.send_json({"type": "response.created", "response": {**info, "status": "in_progress"}})
            await ws.send_json(
                {"type": "response.output_text.delta", "delta": "OK", "output_index": 0, "content_index": 0}
            )
            await self.finish_codex.wait()
            output = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "OK"}]}
            usage = {
                "input_tokens": 24,
                "output_tokens": 2,
                "total_tokens": 26,
                "input_tokens_details": {"cached_tokens": 20},
            }
            await ws.send_json(
                {
                    "type": "response.completed",
                    "response": {**info, "status": "completed", "output": [output], "usage": usage},
                }
            )
        return ws

    async def grok(self, request: web.Request) -> web.StreamResponse:
        self.grok_calls.append(await request.json())
        if self.outcome == "rate-limit":
            return web.Response(status=429, text="private diagnostic")
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for event in _success_events():
            if event.event_type == "response.completed":
                await self.finish_grok.wait()
                if self.outcome == "truncated":
                    break
                terminal = event.payload["response"]
                assert isinstance(terminal, dict)
                terminal["model"] = _PRIVATE
            await response.write(format_sse_event(event.payload).encode())
        await response.write_eof()
        return response


async def _events(response: Response) -> AsyncIterator[dict[str, Any]]:
    async for line in response.aiter_lines():
        if line.startswith("data: ") and line != "data: [DONE]":
            yield json.loads(line[6:])


async def _until_delta(events: AsyncIterator[dict[str, Any]], expected: str) -> None:
    async for event in events:
        assert event["type"] not in grok.GROK_TERMINAL_EVENT_TYPES
        if event["type"] == "response.output_text.delta":
            assert event["delta"] == expected
            return
    pytest.fail("stream ended before the first delta")


async def _disable_during_grok(
    client: AsyncClient, headers: dict[str, str], source: str, providers: _Providers, path: str
) -> None:
    body = _request_body(_PUBLIC, prompt_cache_key=_CACHE)
    async with client.stream("POST", path, headers=headers, json=body) as opened:
        events = _events(opened)
        if providers.outcome == "rate-limit":
            assert opened.status_code == 429
            await opened.aread()
            assert opened.json()["error"]["code"] == "grok_rate_limited" and "private diagnostic" not in opened.text
        else:
            assert opened.status_code == 200
            await _until_delta(events, "hi from grok")
            assert get_source_bulkhead().in_flight(source) == 1

        disabled = await client.patch(f"/api/model-sources/{source}", json={"isEnabled": False})
        assert disabled.status_code == 200 and disabled.json()["isEnabled"] is False
        await _expect_hidden(client, headers)
        for route, model in ((_NATIVE, _PUBLIC), (_V1, _OTHER)):
            denied = await client.post(route, headers=headers, json=_request_body(model, stream=route == _NATIVE))
            assert denied.status_code == 503 and denied.json()["error"]["code"] == "model_source_disabled"
        assert len(providers.codex_calls) == len(providers.grok_calls) == 1
        providers.finish_grok.set()
        if providers.outcome != "rate-limit":
            (terminal,) = [e async for e in events if e["type"] in grok.GROK_TERMINAL_EVENT_TYPES]
            if providers.outcome == "truncated":
                assert terminal["type"] == "response.failed"
            else:
                assert terminal["type"] == "response.completed" and terminal["response"]["model"] == _PUBLIC


@pytest.mark.parametrize("outcome", ["success", "rate-limit", "truncated"])
@pytest.mark.parametrize("path", [_NATIVE, _V1], ids=["previous-response", "turn-state"])
async def test_grok_shutdown_preserves_live_codex_dialog(
    app_instance: FastAPI,
    gateway: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    outcome: str,
) -> None:
    grok_pool = ProviderServingPool(SessionLocal, TokenEncryptor(), clock=_FakeClock())
    monkeypatch.setattr(grok_serving, "_pool", grok_pool)
    source = await _configure(gateway, monkeypatch)
    settings = await gateway.put("/api/settings", json={"httpDownstreamTransportPolicy": "always_websocket"})
    assert settings.status_code == 200 and settings.json()["httpDownstreamTransportPolicy"] == "always_websocket"
    owner = await _import_account(gateway, "acc_isolation", "isolation@example.com")
    key, headers = await _key(
        gateway, "mixed", assignedSourceIds=[source], assignedAccountIds=[owner], weeklyTokenLimit=1000000
    )
    listing = await gateway.get("/v1/models", headers=headers)
    assert _grok_ids(listing.json()["data"]) == [_PUBLIC, _OTHER]
    providers = _Providers(outcome)
    upstreams = web.Application()
    upstreams.router.add_get("/backend-api/codex/responses", providers.codex)
    upstreams.router.add_post("/v1/responses", providers.grok)
    service = get_proxy_service_for_app(app_instance)
    body = {"model": _CODEX, "input": "first", "prompt_cache_key": _CACHE, "stream": True}
    async with TestServer(upstreams) as server, asyncio.timeout(40):
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(server.make_url("/backend-api")))
        monkeypatch.setattr(get_settings(), "http_responses_session_bridge_enabled", True)
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", str(server.make_url("/v1")))
        try:
            async with gateway.stream("POST", path, headers=headers, json=body) as first:
                assert first.status_code == 200
                turn = first.headers["x-codex-turn-state"]
                events = _events(first)
                await _until_delta(events, "OK")
                (active,) = [row for row in await _reservations(key) if row.status == "reserved"]
                assert active.status == "reserved" and active.model == _CODEX
                await _disable_during_grok(gateway, headers, source, providers, _V1 if path == _NATIVE else _NATIVE)
                assert [(row.id, row.status) for row in await _reservations(key) if row.model == _CODEX] == [
                    (active.id, "reserved")
                ]
                providers.finish_codex.set()
                (terminal,) = [e async for e in events if e["type"] in grok.GROK_TERMINAL_EVENT_TYPES]
                assert terminal["type"] == "response.completed" and terminal["response"]["id"] == "resp_codex_1"
            followup = {**body, "input": "second"}
            if path == _NATIVE:
                followup["previous_response_id"] = terminal["response"]["id"]
            else:
                headers = {**headers, "x-codex-turn-state": turn}
                followup["prompt_cache_key"] = "different-client-input"
            second = await _collect_sse_events(gateway, path, headers=headers, json_body=followup)
            (final,) = [e for e in second if e["type"] in grok.GROK_TERMINAL_EVENT_TYPES]
            assert final["type"] == "response.completed" and final["response"]["id"] == "resp_codex_2"
            assert [e["delta"] for e in second if e["type"] == "response.output_text.delta"] == ["OK"]
            assert await service.drain_persistence_tasks(timeout_seconds=5)
        finally:
            providers.finish_codex.set()
            providers.finish_grok.set()
            await service.close_all_http_bridge_sessions()

    assert providers.connections == ["acc_isolation"]
    initial, continued = providers.codex_calls
    assert initial["model"] == continued["model"] == _CODEX
    if path == _NATIVE:
        assert continued["previous_response_id"] == "resp_codex_1"
        assert initial["prompt_cache_key"] == continued["prompt_cache_key"]
    (sent,) = providers.grok_calls
    assert sent["model"] == _PRIVATE and sent["prompt_cache_key"] not in (_CACHE, initial["prompt_cache_key"])
    assert get_source_bulkhead().in_flight(source) == 0
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
    (attempt,) = await _source_rows(source)
    assert attempt.api_key_id == key and attempt.account_id is None and attempt.model == _PUBLIC
    assert attempt.provider_account_ref and attempt.upstream_transport == "grok_cli_http"
    cooldown = grok_pool.cooldown_remaining(GROK_PROVIDER, "first").total_seconds()
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, "second").total_seconds() == 0
    assert (attempt.status, attempt.error_code, attempt.upstream_status_code, cooldown) == {
        "success": ("success", None, 200, 0),
        "rate-limit": ("error", "grok_rate_limited", 429, 60),
        "truncated": ("error", "model_source_stream_truncated", 200, 30),
    }[outcome]
    async with SessionLocal() as db:
        rows = (await db.scalars(select(RequestLog).where(RequestLog.account_id == owner))).all()
        assert sorted(row.request_id for row in rows) == ["resp_codex_1", "resp_codex_2"]
        for row in rows:
            assert (row.api_key_id, row.model, row.status, row.model_source_id) == (key, _CODEX, "success", None)
            assert row.upstream_transport == "websocket" and row.provider_account_ref is None
            assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == (24, 2, 20)
    reservations = await _reservations(key)
    assert any(row.id == active.id and row.status == "finalized" for row in reservations)
    assert all(row.status == "released" for row in reservations if not row.model)
    assert sorted((row.model, row.status) for row in reservations if row.model) == [
        (_CODEX, "finalized"),
        (_CODEX, "finalized"),
        (_PUBLIC, "finalized" if outcome == "success" else "released"),
    ]
    saved = await _read_key(gateway, key)
    assert saved["assignedSourceIds"] == [source] and saved["assignedAccountIds"] == [owner]
    assert saved["limits"][0]["currentValue"] == 52 + (49 if outcome == "success" else 0)
