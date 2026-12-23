"""Per-attempt Grok valuation is separate from the key's accounting fallback."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import web
from httpx import AsyncClient
from sqlalchemy import select

from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.request_logs.cost_backfill import backfill_missing_costs
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_api_key_source_policy import _read_key
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key, _mapping
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_request_attribution import _logs
from tests.integration.test_grok_subscription_responses import _request_body, _reservations
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool
from tests.integration.test_grok_tool_policy import _events

pytestmark = pytest.mark.integration
_PATHS = ("/v1/responses", "/backend-api/codex/responses/")


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
@pytest.mark.parametrize("bridge", [False, True], ids=["http", "bridge"])
async def test_grok_log_uses_observed_usage_and_dispatch_rates(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    stream: bool,
    bridge: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=True, bridge=bridge)
    key, headers = await _key(async_client, "catalog-prices", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    # Each call returns 1000 input and 5 output. Only the cache split and rates change.
    rates = {"inputPer1M": 2.0, "outputPer1M": 4.0}
    discounted = {**rates, "cachedInputPer1M": 0.5}
    samples: list[tuple[dict[str, float], int | None, float | None]] = [
        ({}, 800, None),
        ({"inputPer1M": 0, "outputPer1M": 0}, None, 0),
        (discounted, 800, 0.00082),
        (discounted, None, None),
        (discounted, 0, 0.00202),
        ({"inputPer1M": 2}, 0, None),
        ({"outputPer1M": 4}, 0, None),
        (rates, None, 0.00202),
        ({"cachedInputPer1M": 1, "outputPer1M": 0}, 1000, 0.001),
        ({"inputPer1M": 0.0001, "outputPer1M": 0}, 0, 0.0000001),
    ]
    sent: list[dict[str, Any]] = []

    async def upstream(request: web.Request) -> web.Response:
        index = len(sent)
        events = _events(index, samples[index][1])
        sent.append(events[-1]["response"]["usage"])
        return web.Response(text="".join(format_sse_event(e) for e in events), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(45):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for index, (pricing, _, _) in enumerate(samples):
            edited = await async_client.patch(f"/api/model-sources/{source_id}", json={"models": [_mapping(**pricing)]})
            assert edited.status_code == 200
            response = await async_client.post(
                _PATHS[(index + int(bridge)) % 2], headers=headers, json=_request_body(_PUBLIC, stream=stream)
            )
            result, _ = _read_turn(response, stream=stream)
            assert result["usage"] == sent[index]
    assert len(sent) == len(samples)
    reservations = await _reservations(key)
    assert [(r.status, r.input_tokens, r.output_tokens) for r in reservations] == [("finalized", 1000, 5)] * len(
        samples
    )
    assert (await _read_key(async_client, key))["limits"][0]["currentValue"] == 1005 * len(samples)
    rows = await _logs(async_client, apiKeyId=key)
    expected = [amount for _, _, amount in samples]
    assert [row["costUsd"] for row in rows] == pytest.approx(expected)
    assert [row["costBreakdown"]["totalUsd"] for row in rows] == pytest.approx(expected)
    async with SessionLocal() as session:
        assert (await backfill_missing_costs(session)).updated == 0
        values = await session.scalars(
            select(RequestLog.cost_usd).where(RequestLog.api_key_id == key).order_by(RequestLog.request_id)
        )
        assert list(values) == pytest.approx(expected)


async def test_grok_history_does_not_infer_old_zero_or_use_openai_catalog(async_client: AsyncClient) -> None:
    async with SessionLocal() as session:
        for index, (amount, origin) in enumerate([(0, None), (0.25, None), (None, "provider"), (0, "provider")]):
            session.add(
                RequestLog(
                    request_id=f"legacy-{index}",
                    model="gpt-5.1",
                    model_source_id="removed-source",
                    model_source_kind="grok_subscription",
                    input_tokens=1000,
                    output_tokens=5,
                    cached_input_tokens=0,
                    status="success",
                    cost_usd=amount,
                    usage_origin=origin,
                )
            )
        await session.commit()
        assert (await backfill_missing_costs(session)).updated == 0
    response = await async_client.get("/api/request-logs", params={"model": "gpt-5.1"})
    assert response.status_code == 200
    rows = sorted(response.json()["requests"], key=lambda row: row["requestId"])
    assert [row["costUsd"] for row in rows] == [None, 0.25, None, 0]
    assert [row["costBreakdown"]["totalUsd"] for row in rows] == [None, 0.25, None, 0]
    for row in rows:
        assert all(row["costBreakdown"][field] is None for field in ("inputUsd", "cachedInputUsd", "outputUsd"))
