"""Check Codex continuity and accounting during concurrent requests on one client key."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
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
from app.modules.proxy.service import ProxyService
from app.modules.proxy.source_admission import get_source_bulkhead
from app.modules.proxy.source_dispatch import SourceStreamingResponse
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
from tests.integration.test_image_stream_files import _PATHS as _IMAGE_PATHS
from tests.integration.test_image_stream_files import _check_file
from tests.integration.test_image_stream_files import _events as _image_events
from tests.integration.test_image_stream_files import _Provider as _ImageProvider
from tests.integration.test_image_stream_files import _request as _image_request
from tests.unit.test_account_provider_serving import _FakeClock

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_NATIVE = "/backend-api/codex/responses"
_V1 = "/v1/responses"
_CODEX = "gpt-5.1"
_CACHE = "shared-client-cache-input"


@dataclass
class _Providers:
    outcome: str = "success"
    images: _ImageProvider = field(default_factory=_ImageProvider)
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


@asynccontextmanager
async def _live_codex_dialog(
    gateway: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    service: ProxyService,
    providers: _Providers,
    *,
    path: str,
    key: str,
    headers: dict[str, str],
    owner: str,
) -> AsyncGenerator[None]:
    settings = await gateway.put("/api/settings", json={"httpDownstreamTransportPolicy": "always_websocket"})
    assert settings.status_code == 200 and settings.json()["httpDownstreamTransportPolicy"] == "always_websocket"
    upstreams = web.Application()
    upstreams.router.add_get(_NATIVE, providers.codex)
    upstreams.router.add_post(_NATIVE, providers.images.serve)
    upstreams.router.add_post(_V1, providers.grok)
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
                assert active.model == _CODEX
                yield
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
            assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
        finally:
            providers.finish_codex.set()
            providers.finish_grok.set()
            providers.images.preview_seen.set()
            await service.close_all_http_bridge_sessions()

    assert providers.connections == ["acc_isolation"]
    initial, continued = providers.codex_calls
    assert initial["model"] == continued["model"] == _CODEX
    if path == _NATIVE:
        assert continued["previous_response_id"] == "resp_codex_1"
        assert initial["prompt_cache_key"] == continued["prompt_cache_key"]
    async with SessionLocal() as db:
        rows = (await db.scalars(select(RequestLog).where(RequestLog.account_id == owner))).all()
        assert len(rows) == 2 + len(providers.images.calls)
        rows = [row for row in rows if row.model == _CODEX]
        assert sorted(row.request_id for row in rows) == ["resp_codex_1", "resp_codex_2"]
        for row in rows:
            assert (row.api_key_id, row.model, row.status, row.model_source_id) == (key, _CODEX, "success", None)
            assert row.upstream_transport == "websocket" and row.provider_account_ref is None
            assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == (24, 2, 20)
    reservations = await _reservations(key)
    text = [r for r in reservations if r.model == _CODEX]
    assert len(text) == 2 and active.id in {r.id for r in text}
    for r in text:
        assert (r.status, r.input_tokens, r.output_tokens, r.cached_input_tokens) == ("finalized", 24, 2, 20)
    assert all(row.status == "released" for row in reservations if not row.model)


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
    owner = await _import_account(gateway, "acc_isolation", "isolation@example.com")
    key, headers = await _key(
        gateway, "mixed", assignedSourceIds=[source], assignedAccountIds=[owner], weeklyTokenLimit=1000000
    )
    listing = await gateway.get("/v1/models", headers=headers)
    assert _grok_ids(listing.json()["data"]) == [_PUBLIC, _OTHER]
    providers = _Providers(outcome)
    service = get_proxy_service_for_app(app_instance)
    async with _live_codex_dialog(
        gateway, monkeypatch, service, providers, path=path, key=key, headers=headers, owner=owner
    ):
        await _disable_during_grok(gateway, headers, source, providers, _V1 if path == _NATIVE else _NATIVE)

    (sent,) = providers.grok_calls
    initial = providers.codex_calls[0]
    assert sent["model"] == _PRIVATE and sent["prompt_cache_key"] not in (_CACHE, initial["prompt_cache_key"])
    assert get_source_bulkhead().in_flight(source) == 0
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
    reservations = await _reservations(key)
    assert sorted((row.model, row.status) for row in reservations if row.model) == [
        (_CODEX, "finalized"),
        (_CODEX, "finalized"),
        (_PUBLIC, "finalized" if outcome == "success" else "released"),
    ]
    saved = await _read_key(gateway, key)
    assert saved["assignedSourceIds"] == [source] and saved["assignedAccountIds"] == [owner]
    assert saved["limits"][0]["currentValue"] == 52 + (49 if outcome == "success" else 0)


_IMAGE_MODEL = "gpt-image-2"


async def _parallel_image(
    gateway: AsyncClient,
    service: ProxyService,
    provider: _ImageProvider,
    *,
    owner: str,
    key: str,
    headers: dict[str, str],
    path: str,
    outcome: str,
    exited: asyncio.Event,
) -> None:
    prefix = "image_edit" if path.endswith("/edits") else "image_generation"
    pressure = service._load_balancer.account_pressure_snapshot
    before = await pressure(owner)
    assert before[1] == 1
    async with gateway.stream("POST", path, headers=headers, **_image_request(path)) as response:
        assert response.status_code == 200 and "text/event-stream" in response.headers["content-type"]
        assert {"private", "no-store"} <= {p.strip() for p in response.headers["cache-control"].lower().split(",")}
        assert "authorization" in {p.strip() for p in response.headers["vary"].lower().split(",")}
        events = _image_events(response)
        preview = await anext(events)
        assert preview["type"] == f"{prefix}.partial_image" and "usage" not in preview
        _check_file(preview, preview=True)
        assert (await pressure(owner))[1] == 2
        pending = await _reservations(key)
        assert sorted((r.model, r.status) for r in pending) == [(_CODEX, "reserved"), (_IMAGE_MODEL, "reserved")]
        (image,) = [r for r in pending if r.model == _IMAGE_MODEL]
        if outcome != "disconnect":
            provider.preview_seen.set()
            result, done = [event async for event in events]
            assert done["type"] == "[DONE]"
            if outcome == "success":
                assert result["type"] == f"{prefix}.completed" and result["usage"]["total_tokens"] == 35
                _check_file(result, preview=False)
            else:
                assert result["type"] == "error" and "b64_json" not in result
    async with asyncio.timeout(8):
        await exited.wait()
        if outcome == "disconnect":
            await provider.disconnected.wait()
    assert await pressure(owner) == before
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    (settled,) = [r for r in await _reservations(key) if r.model == _IMAGE_MODEL]
    assert settled.id == image.id and settled.status == ("finalized" if outcome == "success" else "released")
    usage = (9, 26, 3) if outcome == "success" else (None, None, None)
    assert (settled.input_tokens, settled.output_tokens, settled.cached_input_tokens) == usage


@pytest.mark.parametrize("path", _IMAGE_PATHS)
@pytest.mark.parametrize("outcome", ["success", "after_item", "disconnect"])
async def test_image_stream_preserves_live_codex_dialog(
    app_instance: FastAPI, gateway: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str, outcome: str
) -> None:
    settings = await gateway.put("/api/settings", json={"apiKeyAuthEnabled": True, "upstreamStreamTransport": "auto"})
    assert settings.status_code == 200 and settings.json()["apiKeyAuthEnabled"] is True
    owner = await _import_account(gateway, "acc_isolation", "isolation@example.com")
    limits = [
        {"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000_000, "modelFilter": model}
        for model in (None, _CODEX, _IMAGE_MODEL)
    ]
    key, headers = await _key(gateway, "text and image", assignedAccountIds=[owner], limits=limits)
    providers = _Providers(images=_ImageProvider(mode=outcome))
    service = get_proxy_service_for_app(app_instance)
    chat_path = _V1 if path.startswith("/v1/") else _NATIVE
    exited = asyncio.Event()
    respond = SourceStreamingResponse.__call__

    async def observe_exit(self, scope, receive, send):
        await respond(self, scope, receive, send)
        if scope["path"] == path:
            exited.set()

    monkeypatch.setattr(SourceStreamingResponse, "__call__", observe_exit)
    async with _live_codex_dialog(
        gateway, monkeypatch, service, providers, path=chat_path, key=key, headers=headers, owner=owner
    ):
        await _parallel_image(
            gateway,
            service,
            providers.images,
            owner=owner,
            key=key,
            headers=headers,
            path=path,
            outcome=outcome,
            exited=exited,
        )

    (sent,) = providers.images.calls
    (tool,) = sent["tools"]
    assert tool["model"] == _IMAGE_MODEL and (tool.get("action") == "edit") == path.endswith("/edits")
    assert "previous_response_id" not in sent and all(not call.get("tools") for call in providers.codex_calls)
    logs = await gateway.get("/api/request-logs", params={"apiKeyId": key})
    assert logs.status_code == 200 and logs.json()["total"] == 3
    rows = logs.json()["requests"]
    assert all(row["accountId"] == owner and row["apiKeyId"] == key for row in rows)
    assert all("imageOutcomeUnknown" not in row for row in rows if row["model"] == _CODEX)
    (entry,) = [row for row in rows if row["model"] == _IMAGE_MODEL]
    assert entry["upstreamTransport"] == "http"
    if outcome == "success":
        assert entry["status"] == "ok" and "imageOutcomeUnknown" not in entry
        assert (entry["inputTokens"], entry["outputTokens"], entry["cachedInputTokens"]) == (9, 26, 3)
    else:
        assert entry["imageOutcomeUnknown"] is True
        assert (entry["status"], entry["errorCode"], entry["failureDetail"]) == {
            "after_item": ("error", "stream_incomplete", "upstream_eof_before_terminal_event"),
            "disconnect": ("cancelled", "client_disconnected", "client_disconnected_before_terminal_event"),
        }[outcome]
    saved = await _read_key(gateway, key)
    image_charge = 35 if outcome == "success" else 0
    assert {rule["modelFilter"]: rule["currentValue"] for rule in saved["limits"]} == {
        None: 52 + image_charge,
        _CODEX: 52,
        _IMAGE_MODEL: image_charge,
    }
