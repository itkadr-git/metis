"""Cache observations through compatible HTTP sources, settlement and reports."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aiohttp import web
from httpx import AsyncClient
from sqlalchemy import delete, update

from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import RequestLog
from app.db.session import SessionLocal
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth, stub_source_upstreams
from tests.integration.test_api_key_source_policy import _key, _read_key
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_model_source_dispatch import _request_body, _reservations
from tests.integration.test_report_rollup import BASE, _fold
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = pytest.mark.integration

_MODEL = "compatible-cache-coverage"
_CHAT = "/v1/chat/completions"
_SAMPLES = ((1000, None), (2000, 0), (3000, 1000), (4000, 4000), (5000, 5001))
_OUTPUT = 1000


def _usage(size: int, cached: int | None, *, chat: bool) -> dict[str, Any]:
    input_field, output_field = ("prompt_tokens", "completion_tokens") if chat else ("input_tokens", "output_tokens")
    usage: dict[str, Any] = {input_field: size, output_field: _OUTPUT, "total_tokens": size + _OUTPUT}
    if cached is not None:
        usage[f"{input_field}_details"] = {"cached_tokens": cached}
    return usage


def _upstream_response(index: int, usage: dict[str, Any], *, chat: bool, stream: bool) -> web.Response:
    if chat:
        envelope = {"id": f"chatcmpl-cache-{index}", "model": _MODEL, "created": 1}
        message = {"role": "assistant", "content": "ok"}
        if not stream:
            return web.json_response(
                {
                    **envelope,
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": usage,
                }
            )
        chunk = {**envelope, "object": "chat.completion.chunk"}
        frames = format_sse_event({**chunk, "choices": [{"index": 0, "delta": message, "finish_reason": "stop"}]})
        frames += format_sse_event({**chunk, "choices": [], "usage": usage}) + "data: [DONE]\n\n"
    else:
        envelope = {"id": f"resp_cache_{index}", "model": _MODEL, "object": "response", "output": []}
        completed = {**envelope, "status": "completed", "usage": usage}
        if not stream:
            return web.json_response(completed)
        frames = format_sse_event(
            {
                "type": "response.created",
                "sequence_number": 0,
                "response": {**envelope, "status": "in_progress"},
            }
        )
        frames += format_sse_event({"type": "response.completed", "sequence_number": 1, "response": completed})
    return web.Response(text=frames, content_type="text/event-stream")


@pytest.mark.parametrize(
    ("path", "bridge"),
    [(_CHAT, False), *((p, b) for p in ("/v1/responses", "/backend-api/codex/responses/") for b in (True, False))],
    ids=["chat", "v1-bridge", "v1-http", "native-bridge", "native-http"],
)
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_compatible_source_cache_observations_survive_report_pruning(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str, bridge: bool, stream: bool
) -> None:
    chat = path == _CHAT
    upstream_path = _CHAT if chat else "/v1/responses"
    samples = iter(enumerate(_SAMPLES))

    async def upstream(request: web.Request) -> web.Response:
        assert (request.method, request.path) == ("POST", upstream_path)
        body = await request.json()
        assert body["model"] == _MODEL and body.get("stream", False) is stream
        index, (size, cached) = next(samples)
        return _upstream_response(index, _usage(size, cached, chat=chat), chat=chat, stream=stream)

    await _enable_api_key_auth(async_client)
    async with stub_source_upstreams() as start:
        source_id = await _create_model_source(
            async_client,
            name=_MODEL,
            model=_MODEL,
            base_url=await start(upstream),
            supports_responses=True,
            input_per_1m=4.0,
            cached_input_per_1m=1.0,
            output_per_1m=2.0,
        )
        key = await _key(
            async_client,
            [source_id],
            limits=[
                {"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000_000},
                {"limitType": "cost_usd", "limitWindow": "weekly", "maxValue": 100_000_000},
            ],
        )
        headers = {"Authorization": f"Bearer {key['key']}"}
        body: dict[str, Any] = {"model": _MODEL, "stream": stream}
        if chat:
            body["messages"] = [{"role": "user", "content": "hi"}]
            if stream:
                body["stream_options"] = {"include_usage": True}
        else:
            _transport(monkeypatch, sticky=True, bridge=bridge)
            body = _request_body(_MODEL, stream=stream, instructions="Answer briefly.")
        for size, cached in _SAMPLES:
            response = await async_client.post(path, headers=headers, json=body)
            assert response.status_code == 200, response.text
            expected_usage = _usage(size, cached, chat=chat)
            if stream:
                assert response.headers["content-type"].startswith("text/event-stream")
                events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
                if chat:
                    assert "data: [DONE]" in response.text
                    assert [event["usage"] for event in events if event.get("usage") is not None] == [expected_usage]
                else:
                    (completed,) = [event["response"] for event in events if event.get("type") == "response.completed"]
                    assert isinstance(completed, dict) and completed["usage"] == expected_usage
            else:
                assert response.json()["usage"] == expected_usage
    assert next(samples, None) is None

    key_id = key["id"]
    reservations = sorted(await _reservations(key_id), key=lambda row: row.input_tokens or 0)
    settled_cached = (0, 0, 1000, 4000, 5000)
    assert [(r.status, r.input_tokens, r.output_tokens, r.cached_input_tokens) for r in reservations] == [
        ("finalized", size, _OUTPUT, cached) for (size, _), cached in zip(_SAMPLES, settled_cached, strict=True)
    ]
    costs = [r.cost_microdollars for r in reservations]
    assert costs == pytest.approx([6000, 10000, 11000, 6000, 7000], abs=1)
    key_limits = (await _read_key(async_client, key_id))["limits"]
    assert {limit["limitType"]: limit["currentValue"] for limit in key_limits} == {
        "total_tokens": 20000,
        "cost_usd": sum(cost for cost in costs if cost is not None),
    }

    log_params = {"apiKeyId": key_id, "model": _MODEL}
    logs = await async_client.get("/api/request-logs", params=log_params)
    assert logs.status_code == 200
    rows = sorted(logs.json()["requests"], key=lambda row: row["inputTokens"])
    assert [(row["status"], row["modelSourceId"], row["inputTokens"]) for row in rows] == [
        ("ok", source_id, size) for size, _ in _SAMPLES
    ]
    assert [(row["cacheReported"], row["cachedInputTokens"]) for row in rows] == [
        (False, None),
        (True, 0),
        (True, 1000),
        (True, 4000),
        (False, None),
    ]

    scope = (RequestLog.api_key_id == key_id, RequestLog.model == _MODEL)
    async with SessionLocal() as session:
        await session.execute(update(RequestLog).where(*scope).values(requested_at=BASE))
        await session.commit()
    day = BASE.date().isoformat()
    params = {"start_date": day, "end_date": day, "timezone": "UTC", "model": _MODEL, "api_key_id": key_id}
    cutoff = BASE + timedelta(hours=1)
    for folded in (False, True):
        if folded:
            await _fold(cutoff)
            async with SessionLocal() as session:
                await session.execute(delete(RequestLog).where(*scope, RequestLog.requested_at < cutoff))
                await session.commit()
        await prepare_read_snapshot("/api/reports", params=params)
        report = await async_client.get("/api/reports", params=params)
        assert report.status_code == 200
        assert report.json()["snapshot"]["generation"] == (2 if folded else 1)
        summary = report.json()["summary"]
        assert (summary["totalRequests"], summary["totalInputTokens"], summary["totalOutputTokens"]) == (5, 15000, 5000)
        assert summary["totalCachedTokens"] == 5000
        assert (summary["cacheUsageKnownRequests"], summary["cacheEligibleRequests"]) == (3, 5)
        assert (summary["cacheSampleCachedTokens"], summary["cacheSampleInputTokens"]) == (5000, 9000)
        assert summary["cacheHitRatio"] == pytest.approx(5 / 9)
        assert summary["totalCostUsd"] == pytest.approx(0.04)
