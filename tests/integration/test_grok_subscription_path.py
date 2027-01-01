"""One Grok subscription journey. Only the provider URLs point at test doubles."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pytest
import uvicorn
from aiohttp import web
from fastapi import FastAPI
from httpx import AsyncClient
from websockets.asyncio.client import connect

from app.core.clients import grok, xai_oauth
from app.core.crypto import TokenEncryptor
from app.core.utils.sse import format_sse_event
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.model_sources.grok_renewal import GrokRenewalScheduler
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _enable_api_key_auth, stub_source_upstreams
from tests.integration.test_api_key_source_policy import _policy, _read_key
from tests.integration.test_grok_client_catalog import _grok_ids, _key
from tests.integration.test_grok_device_onboarding_api import (
    POLL_URL,
    START_URL,
    STATUS_URL,
    SUBJECT,
    SYNC_URL,
    USER_CODE,
    VERIFICATION_URL,
    _audit_rows,
    _jwt,
    _stored_grok_rows,
    _stored_grok_sources,
)
from tests.integration.test_grok_device_onboarding_api import _reset_grok_flow_store as _reset_grok_flow_store
from tests.integration.test_grok_function_history import _TOOLS, _calls, _events_for_turn, _message, _read_turn
from tests.integration.test_grok_subscription_responses import _reservations, _source_rows
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_reset_grok_flow_store", "grok_pool")]
_MODEL = "test-responses-27"
_PUBLIC = f"grok/{_MODEL}"
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses"
_SESSION = "same-client-session"


@dataclass
class _Provider:
    grants: int = 0
    renewals: int = 0
    offers: int = 0
    catalogs: int = 0
    catalog: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    replies: list[dict[str, Any]] = field(default_factory=list)

    def _token(self) -> str:
        return _jwt({"sub": SUBJECT, "generation": self.grants + self.renewals})

    async def handle(self, request: web.Request) -> web.Response:
        if request.path == xai_oauth.XAI_DEVICE_CODE_PATH and request.method == "POST":
            self.offers += 1
            return web.json_response(
                {
                    "device_code": f"fixture-offer-{self.offers}",
                    "user_code": USER_CODE,
                    "verification_uri": VERIFICATION_URL,
                    "expires_in": 600,
                    "interval": 1,
                }
            )
        if request.path == xai_oauth.XAI_TOKEN_PATH and request.method == "POST":
            form = await request.post()
            if form.get("grant_type") == "refresh_token":
                if form.get("refresh_token") != f"fixture-renew-{self.grants}" or self.renewals:
                    return web.json_response({"error": "invalid_grant"}, status=400)
                self.renewals += 1
                return web.json_response({"access_token": self._token(), "expires_in": 3600})
            if form.get("device_code") != f"fixture-offer-{self.offers}" or self.grants >= self.offers:
                raise web.HTTPBadRequest()
            self.grants += 1
            return web.json_response(
                {"access_token": self._token(), "refresh_token": f"fixture-renew-{self.grants}", "expires_in": 3600}
            )
        if not self.grants or request.headers.get("Authorization") != f"Bearer {self._token()}":
            raise web.HTTPUnauthorized()
        if request.path == "/v1/models" and request.method == "GET":
            self.catalogs += 1
            return web.json_response({"data": self.catalog})
        if request.path == "/v1/responses" and request.method == "POST":
            self.requests.append(await request.json())
            return web.Response(text="".join(map(format_sse_event, self.replies)), content_type="text/event-stream")
        raise web.HTTPNotFound()


@pytest.fixture
async def provider(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Provider]:
    stub = _Provider(
        catalog=[
            {
                "id": _MODEL,
                "context_window": 32768,
                "max_completion_tokens": 4096,
                "api_backend": "responses",
                "supports_parallel_tool_calls": True,
            }
        ]
    )
    async with stub_source_upstreams() as start:
        url = await start(stub.handle, shutdown_timeout=2)
        monkeypatch.setattr(xai_oauth, "XAI_AUTH_BASE_URL", url.removesuffix("/v1"))
        monkeypatch.setattr(grok, "_GROK_MODELS_URL", f"{url}/models")
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", url)
        yield stub


@pytest.fixture
async def gateway(app_instance: FastAPI) -> AsyncIterator[AsyncClient]:
    server = uvicorn.Server(
        uvicorn.Config(
            app_instance, host="127.0.0.1", port=0, log_config=None, access_log=False, timeout_graceful_shutdown=3
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    pytest.fail("gateway stopped before startup")
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
            yield client
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


async def _sign_in(client: AsyncClient, provider: _Provider, generation: int) -> tuple[str, str]:
    start = await client.post(START_URL)
    assert start.status_code == 200 and start.json()["userCode"] == USER_CODE
    flow = {"flowId": start.json()["flowId"]}
    poll, status = await asyncio.gather(client.post(POLL_URL, json=flow), client.get(STATUS_URL, params=flow))
    repeat = await client.post(POLL_URL, json=flow)
    for result in (poll, status, repeat):
        assert result.status_code == 200 and result.json()["status"] == "success"
        assert result.json()["created"] is (generation == 1)
        assert result.json()["sourceSetup"] == poll.json()["sourceSetup"]
        assert not any(value in result.text for value in ("fixture-offer-", "fixture-renew-", provider._token()))
    assert (provider.offers, provider.grants, provider.catalogs) == (generation,) * 3
    assert len(await _audit_rows()) == generation
    assert len(await _stored_grok_rows()) == len(await _stored_grok_sources()) == 1
    (account,) = (await client.get("/api/provider-accounts")).json()["accounts"]
    setup = account["sourceSetup"]
    assert setup == poll.json()["sourceSetup"] and setup["status"] == "configured"
    assert account["state"] == "active" and account["providerAccountRef"]
    (source,) = (await client.get("/api/model-sources/")).json()["sources"]
    assert source["id"] == setup["sourceId"] and source["kind"] == "grok_subscription"
    assert sorted(row["model"] for row in source["models"]) == setup["models"]
    return source["id"], account["providerAccountRef"]


async def _assign(client: AsyncClient, key: str, assigned: list[str]) -> None:
    before = await _read_key(client, key)
    saved = await client.patch(
        f"/api/api-keys/{key}",
        json={"assignedSourceIds": assigned, "expectedSourcePolicy": _policy(before)},
    )
    assert saved.status_code == 200 and saved.json()["assignedSourceIds"] == assigned
    assert saved.json()["allowedModels"] == before["allowedModels"]
    assert saved.json()["limits"] == before["limits"]


async def _discover(client: AsyncClient, headers: dict[str, str]) -> str:
    public = ""
    for path in ("/v1/models", "/v1/models/", "/v1/models?client_version=1", "/backend-api/codex/models"):
        result = await client.get(path, headers=headers)
        assert result.status_code == 200 and "upstream_model" not in result.text
        body = result.json()
        (public,) = _grok_ids(body["data"])
        assert public == _PUBLIC
        entry = next(item for item in body["data"] if item["id"] == public)
        assert entry["api_types"] == ["responses"] and entry["limit"]["context"] == 32768
        assert entry["supports_tool_use"] and entry["capabilities"]["supports_tool_use"]
        if path not in ("/v1/models", "/v1/models/"):
            (native,) = [row for row in body["models"] if row["slug"] == public]
            assert native["supports_parallel_tool_calls"] and not native["prefer_websockets"]
    detail = await client.get(f"/v1/models/{public}", headers=headers)
    assert detail.status_code == 200 and detail.json()["supports_tool_use"]
    return public


async def test_device_grant_maps_only_confirmed_parallel_tools(async_client: AsyncClient, provider: _Provider) -> None:
    await _enable_api_key_auth(async_client)
    provider.catalog.extend(
        [
            {"id": "missing"},
            {"id": "malformed", "supports_parallel_tool_calls": "true"},
            {"id": "serial", "supports_tool_use": True},
            {"id": "denied", "supports_tool_use": False, "supports_parallel_tool_calls": True},
            {"id": "contradiction", "supports_tools": False, "supports_parallel_tool_calls": True},
            {"id": "duplicate", "supports_parallel_tool_calls": True},
            {"id": "duplicate", "supports_parallel_tool_calls": False},
            {"id": "reversed", "supports_parallel_tool_calls": False},
            {"id": "reversed", "supports_parallel_tool_calls": True},
            {"id": "numeral", "supports_parallel_tool_calls": 1},
        ]
    )
    source_id, _ = await _sign_in(async_client, provider, 1)
    (source,) = (await async_client.get("/api/model-sources/")).json()["sources"]
    assert {row["model"] for row in source["models"] if row["supportsTools"]} == {_PUBLIC}
    key, headers = await _key(async_client, "capable", allowedModels=[_PUBLIC])
    await _assign(async_client, key, [source_id])
    await _discover(async_client, headers)
    models = [
        {"model": row["model"], "rawMetadataJson": row["rawMetadataJson"], "supportsTools": False}
        for row in source["models"]
    ]
    saved = await async_client.patch(f"/api/model-sources/{source_id}", json={"models": models})
    assert saved.status_code == 200
    synced = await async_client.post(SYNC_URL, json={"accountKey": SUBJECT})
    assert synced.status_code == 200 and synced.json()["status"] == "configured"
    assert (await async_client.get(f"/v1/models/{_PUBLIC}", headers=headers)).json()["supports_tool_use"] is False


async def test_tool_support_change_invalidates_pending_catalog_review(
    async_client: AsyncClient, provider: _Provider
) -> None:
    source_id, _ = await _sign_in(async_client, provider, 1)
    candidate = {"id": "new-model", "supports_parallel_tool_calls": True}
    provider.catalog.append(candidate)
    account = {"accountKey": SUBJECT, "sourceId": source_id}
    proposal = await async_client.post(f"{SYNC_URL}/preview", json=account)
    assert proposal.status_code == 200 and proposal.json()["addedModels"] == ["grok/new-model"]
    candidate["supports_parallel_tool_calls"] = False
    stale = await async_client.post(f"{SYNC_URL}/apply", json={**account, "revision": proposal.json()["revision"]})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "grok_preview_changed"
    (original,) = await _stored_grok_sources()
    assert [row.model for row in original.models] == [_PUBLIC]
    current = await async_client.post(f"{SYNC_URL}/preview", json=account)
    assert current.status_code == 200 and current.json()["revision"] != proposal.json()["revision"]
    applied = await async_client.post(f"{SYNC_URL}/apply", json={**account, "revision": current.json()["revision"]})
    assert applied.status_code == 200 and applied.json()["status"] == "configured"
    (saved,) = await _stored_grok_sources()
    assert {row.model: row.supports_tools for row in saved.models} == {_PUBLIC: True, "grok/new-model": False}


async def _bounce(client: AsyncClient, path: str, headers: dict[str, str], model: str) -> None:
    url = str(client.base_url.copy_with(scheme="ws", path=path))
    async with connect(url, additional_headers=headers, proxy=None, open_timeout=5, close_timeout=2) as ws:
        await ws.send(json.dumps({"type": "response.create", "model": model, "input": "hello"}))
        event = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert (event["type"], event["status"]) == ("error", 503)
        assert event["error"]["code"] == "model_source_requires_http_transport"


async def _conversation(
    client: AsyncClient, provider: _Provider, headers: dict[str, str], *, model: str, stream: bool, marker: str
) -> str:
    path = _NATIVE if stream else _V1
    await _bounce(client, path, headers, model)
    history: list[dict[str, Any]] = []
    call = _calls(marker)[0]
    caches: set[str] = set()
    for turn, output in enumerate(([_message("Запомнил")], [call], [_message(marker)])):
        if turn < 2:
            prompt = f"Запомни метку {marker}" if not turn else "Верни метку через echo_marker."
            history.append({"role": "user", "content": [{"type": "input_text", "text": prompt}]})
        else:
            invocation = history[-1]
            assert invocation["name"] == "echo_marker"
            value = json.loads(invocation["arguments"])["marker"]
            assert value == marker
            history.append({"type": "function_call_output", "call_id": invocation["call_id"], "output": value})
        response_id = f"resp_journey_{len(provider.requests)}"
        provider.replies = _events_for_turn(response_id, output, "full")
        for frame in provider.replies:
            if "response" in frame:
                frame["response"]["model"] = _MODEL
        usage = provider.replies[-1]["response"]["usage"]
        usage["input_tokens_details"] = {"cached_tokens": turn * 10}
        payload = {"input": history, "tools": _TOOLS[:1], "model": model, "instructions": "Помни метку."}
        if turn:
            payload["stream"] = stream
        count = len(provider.requests)
        response = await client.post(path, headers={**headers, "session_id": _SESSION}, json=payload)
        result, events = _read_turn(response, stream=stream)
        assert len(provider.requests) == count + 1
        wire = provider.requests[-1]
        assert wire["stream"] is True and wire["model"] == _MODEL
        assert wire["input"] == history and wire["tools"] == _TOOLS[:1]
        caches.add(wire["prompt_cache_key"])
        assert result["id"] == response_id and result["model"] == model and result["status"] == "completed"
        assert result["usage"] == usage and result["output"] == output
        if stream and turn == 1:
            assert [e["item"] for e in events if e["type"] == "response.output_item.done"] == [call]
        history.extend(result["output"])
    (cache,) = caches
    assert cache and cache != _SESSION
    return cache


async def _usage(client: AsyncClient, key: str, headers: dict[str, str], *, source: str, ref: str, first: int) -> None:
    usage = await client.get("/v1/usage", headers=headers)
    assert usage.status_code == 200
    summary = usage.json()
    # The self-service request count includes the WebSocket refusal; only the HTTP turns consumed tokens.
    assert (summary["request_count"], summary["total_tokens"], summary["cached_input_tokens"]) == (4, 105, 30)
    assert summary["limits"][0]["current_value"] == 105
    assert (await _read_key(client, key))["limits"][0]["currentValue"] == 105
    reservations = await _reservations(key)
    assert all(r.status in {"finalized", "released"} for r in reservations)
    assert [(r.input_tokens, r.output_tokens) for r in reservations if r.status == "finalized"] == [(30, 5)] * 3
    logs = await client.get("/api/request-logs", params={"apiKeyId": key, "model": _PUBLIC})
    assert logs.status_code == 200 and logs.json()["total"] == 4
    requests = logs.json()["requests"]
    (bounce,) = [row for row in requests if row["transport"] == "websocket"]
    assert (bounce["status"], bounce["errorCode"]) == ("error", "model_source_requires_http_transport")
    assert bounce["accountId"] is None and bounce["modelSourceId"] is None and not bounce["tokens"]
    rows = sorted((row for row in requests if row["transport"] == "http"), key=lambda row: row["requestId"])
    assert [row["requestId"] for row in rows] == [f"resp_journey_{i}" for i in range(first, first + 3)]
    assert [row["cachedInputTokens"] for row in rows] == [0, 10, 20]
    for row in rows:
        assert (row["apiKeyId"], row["modelSourceId"], row["providerAccountRef"]) == (key, source, ref)
        assert (row["model"], row["modelSourceKind"], row["upstreamTransport"]) == (
            _PUBLIC,
            "grok_subscription",
            "grok_cli_http",
        )
        assert (row["status"], row["usageOrigin"], row["cacheReported"]) == ("ok", "provider", True)
    assert all(value not in logs.text for value in ("LIME-27", "MINT-28", "fixture-renew-", headers["Authorization"]))


async def _denied(client: AsyncClient, headers: dict[str, str], status: int, code: str) -> None:
    for path in ("/v1/models", "/backend-api/codex/models"):
        listing = await client.get(path, headers=headers)
        assert listing.status_code == 200 and _PUBLIC not in listing.text
    detail = await client.get(f"/v1/models/{_PUBLIC}", headers=headers)
    assert detail.status_code == 404 and detail.json()["error"]["code"] == "model_not_found"
    result = await client.post(_V1, headers=headers, json={"model": _PUBLIC, "input": "hello"})
    assert result.status_code == status and result.json()["error"]["code"] == code


@pytest.mark.parametrize("stream", [False, True])
async def test_expired_device_grant_recovers_for_the_same_key(
    gateway: AsyncClient, provider: _Provider, stream: bool
) -> None:
    await _enable_api_key_auth(gateway)
    source, ref = await _sign_in(gateway, provider, 1)
    key, headers = await _key(gateway, "assigned", weeklyTokenLimit=1000000, assignedSourceIds=[source])
    _, blocked = await _key(gateway, "other")
    assert await _discover(gateway, headers) == _PUBLIC
    async with SessionLocal() as session, session.begin():
        row = await session.get(ProviderAccount, ("grok", SUBJECT))
        assert row is not None
        row.access_expires_at = datetime(2000, 1, 1)
    assert not _grok_ids((await gateway.get("/v1/models", headers=headers)).json()["data"])
    assert not provider.renewals
    scheduler = GrokRenewalScheduler()
    await scheduler.run_once()
    await scheduler.run_once()
    assert (provider.offers, provider.grants, provider.renewals, provider.catalogs) == (1, 1, 1, 2)
    assert not provider.requests and len(await _audit_rows()) == 1
    assert await _discover(gateway, headers) == _PUBLIC
    assert not _grok_ids((await gateway.get("/v1/models", headers=blocked)).json()["data"])
    (saved,) = await _stored_grok_rows()
    assert (
        saved.refresh_token_encrypted and TokenEncryptor().decrypt(saved.refresh_token_encrypted) == "fixture-renew-1"
    )
    await _conversation(gateway, provider, headers, model=_PUBLIC, stream=stream, marker="LIME-27")
    await _usage(gateway, key, headers, source=source, ref=ref, first=0)


async def test_device_to_client_responses_and_usage(gateway: AsyncClient, provider: _Provider) -> None:
    async with asyncio.timeout(45):
        await _enable_api_key_auth(gateway)
        assert not await _stored_grok_rows() and not await _stored_grok_sources()
        first, a = await _key(gateway, "first", weeklyTokenLimit=1000000)
        second, b = await _key(gateway, "second", weeklyTokenLimit=1000000, allowedModels=[_PUBLIC])
        source, ref = await _sign_in(gateway, provider, 1)
        picker = await gateway.get("/api/models")
        assert picker.status_code == 200
        (entry,) = [row for row in picker.json()["models"] if row["id"] == _PUBLIC]
        assert entry["sourceOnly"] is True
        await _denied(gateway, a, 403, "model_source_not_assigned")
        await _assign(gateway, first, [source])
        model = await _discover(gateway, a)
        await _denied(gateway, b, 403, "model_source_not_assigned")
        assert not provider.requests
        cache = await _conversation(gateway, provider, a, model=model, stream=False, marker="LIME-27")
        await _usage(gateway, first, a, source=source, ref=ref, first=0)
        assert await _sign_in(gateway, provider, 2) == (source, ref)
        assert await _discover(gateway, a) == model
        await _assign(gateway, second, [source])
        assert await _discover(gateway, b) == model
        assert await _conversation(gateway, provider, b, model=model, stream=True, marker="MINT-28") != cache
        await _usage(gateway, second, b, source=source, ref=ref, first=3)
        await _assign(gateway, first, [])
        await _denied(gateway, a, 403, "model_source_not_assigned")
        assert await _discover(gateway, b) == model
        disabled = await gateway.patch(f"/api/model-sources/{source}", json={"isEnabled": False})
        assert disabled.status_code == 200
        await _denied(gateway, b, 503, "model_source_disabled")
        assert _PUBLIC not in (await gateway.get("/api/models")).text
        assert len(provider.requests) == len(await _source_rows(source)) == 6
        assert provider.catalogs == 2 and get_source_bulkhead().in_flight(source) == 0
        for key in (first, second):
            assert all(r.status != "reserved" for r in await _reservations(key))
