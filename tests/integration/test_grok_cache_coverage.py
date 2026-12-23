"""Measured cache counts across HTTP Responses, persisted logs and filtered snapshots."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from aiohttp import web
from httpx import AsyncClient
from sqlalchemy import delete, update

from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.serving import ProviderServingPool
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_responses import _drain, _request_body, _reservations
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool
from tests.integration.test_grok_tool_policy import _events
from tests.integration.test_report_rollup import BASE, _fold
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = pytest.mark.integration
_DAY = BASE.date().isoformat()
_PATHS = ("/v1/responses", "/backend-api/codex/responses/")


async def _summary(client: AsyncClient, key: str) -> dict[str, Any]:
    params = {"start_date": _DAY, "end_date": _DAY, "timezone": "UTC", "model": _PUBLIC, "api_key_id": key}
    await prepare_read_snapshot("/api/reports", params=params)
    response = await client.get("/api/reports", params=params)
    assert response.status_code == 200
    return response.json()["summary"]


@pytest.mark.parametrize("bridge", [True, False], ids=["bridge", "forced-http"])
@pytest.mark.parametrize("stream", [True, False], ids=["sse", "json"])
async def test_grok_cache_sample_survives_http_log_and_filtered_snapshot(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    bridge: bool,
    stream: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=True, bridge=bridge)
    key, headers = await _key(async_client, "cache", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    samples = [(1000, 800), (4000, 0), (5000, None)]
    sent: list[dict[str, Any]] = []

    async def upstream(request: web.Request) -> web.Response:
        assert (await request.json())["stream"] is True
        index = len(sent)
        size, cached = samples[index]
        events = _events(index, cached)
        usage = events[-1]["response"]["usage"]
        usage["input_tokens"] = size
        sent.append(usage)
        return web.Response(text="".join(format_sse_event(event) for event in events), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(30):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for index in range(len(samples)):
            path = _PATHS[(index + int(bridge)) % 2]
            response = await async_client.post(path, headers=headers, json=_request_body(_PUBLIC, stream=stream))
            result, _ = _read_turn(response, stream=stream)
            assert result["usage"] == sent[index]
    await _drain(async_client)
    assert len(sent) == 3
    assert sorted((r.status, r.input_tokens) for r in await _reservations(key)) == [
        ("finalized", size) for size, _ in samples
    ]
    logs = await async_client.get("/api/request-logs", params={"apiKeyId": key, "model": _PUBLIC})
    assert logs.status_code == 200
    rows = sorted(logs.json()["requests"], key=lambda log: log["requestId"])
    assert [(row["inputTokens"], row["cachedInputTokens"]) for row in rows] == samples
    assert [row["cacheReported"] for row in rows] == [True, True, False]

    async with SessionLocal() as session:
        for index in range(len(samples)):
            await session.execute(
                update(RequestLog)
                .where(RequestLog.request_id == f"resp_tools_{index}")
                .values(requested_at=BASE + timedelta(hours=index))
            )
        await session.commit()
    await _fold(BASE + timedelta(hours=1))
    async with SessionLocal() as session:
        await session.execute(delete(RequestLog).where(RequestLog.requested_at < BASE + timedelta(hours=1)))
        await session.commit()
    summary = await _summary(async_client, key)
    assert (summary["totalRequests"], summary["totalInputTokens"], summary["totalCachedTokens"]) == (3, 10000, 800)
    assert (summary["cacheUsageKnownRequests"], summary["cacheEligibleRequests"]) == (2, 3)
    assert (summary["cacheSampleCachedTokens"], summary["cacheSampleInputTokens"]) == (800, 5000)
    assert summary["cacheHitRatio"] == 0.16


@pytest.mark.parametrize("stream", [True, False])
async def test_grok_invalid_cache_is_not_a_measurement(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grok_pool: ProviderServingPool, stream: bool
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key, headers = await _key(async_client, "invalid-cache", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    samples = [-1, 1001, True, "0", 1.5, 2**40]
    values = iter(enumerate(samples))

    async def upstream(request: web.Request) -> web.Response:
        index, cached = next(values)
        events = _events(index, 0)
        events[-1]["response"]["usage"]["input_tokens_details"]["cached_tokens"] = cached
        return web.Response(text="".join(format_sse_event(event) for event in events), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(30):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for index in range(len(samples)):
            response = await async_client.post(
                _PATHS[index % 2], headers=headers, json=_request_body(_PUBLIC, stream=stream)
            )
            _read_turn(response, stream=stream)
    await _drain(async_client)
    logs = await async_client.get("/api/request-logs", params={"apiKeyId": key, "model": _PUBLIC})
    assert logs.status_code == 200
    rows = logs.json()["requests"]
    assert [row["cachedInputTokens"] for row in rows] == [None] * len(samples)
    assert all(row["cacheReported"] is False and row["inputTokens"] == 1000 for row in rows)
    assert [(r.status, r.input_tokens) for r in await _reservations(key)] == [("finalized", 1000)] * len(samples)
