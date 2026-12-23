from __future__ import annotations

import json
import logging
import re
import socket
from collections import Counter
from collections.abc import AsyncIterator
from datetime import timedelta
from random import Random
from typing import Any, Never

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, update

import app.modules.proxy.service as proxy_module
from app.core.config.settings import get_settings
from app.core.openai.requests import ResponsesRequest
from app.core.utils.sse import parse_sse_data_json
from app.core.utils.time import naive_utc_to_epoch, utcnow
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.usage.repository import UsageRepository
from tests.integration.test_proxy_sticky_sessions import _import_account, _set_routing_settings
from tests.integration.test_report_rollup import BASE, _fold
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = pytest.mark.integration
_TURNS = 12


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("Codex session tests must stay offline")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


@pytest.mark.parametrize("order", ["round-robin", "shuffled"])
@pytest.mark.parametrize("dialogs", [1, 2, 3, 4])
async def test_codex_session_continuity(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, order: str, dialogs: int
) -> None:
    await _set_routing_settings(async_client, sticky_threads_enabled=False, routing_strategy="round_robin")
    accounts = [await _import_account(async_client, f"k01-account-{i}", f"k01-{i}@example.invalid") for i in range(3)]
    async with SessionLocal() as db:
        usage = UsageRepository(db)
        reset_at = int(naive_utc_to_epoch(utcnow())) + 3600
        for account in accounts:
            await usage.add_entry(
                account_id=account, used_percent=10.0, window="primary", reset_at=reset_at, window_minutes=300
            )

    upstream_owners: list[str] = []

    async def upstream(*_args: object, codex_lb_account_id: str, **_kwargs: object) -> AsyncIterator[str]:
        upstream_owners.append(codex_lb_account_id)
        event = {
            "type": "response.completed",
            "response": {
                "id": f"resp_k01_{len(upstream_owners)}",
                "usage": {"input_tokens": 8, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 0}},
            },
        }
        yield f"data: {json.dumps(event)}\n\n"

    monkeypatch.setattr(proxy_module, "core_stream_responses", upstream)

    schedule = list(range(dialogs)) * _TURNS
    if order == "shuffled":
        Random(12701).shuffle(schedule)

    owners: dict[str, list[str]] = {}
    turns: Counter[str] = Counter()
    for request_no, dialog in enumerate(schedule, start=1):
        sid = f"k01-{order}-{dialogs}-{dialog}"
        turns[sid] += 1
        turn = turns[sid]
        response = await async_client.post(
            "/backend-api/codex/responses",
            headers={"session-id": sid},
            json={
                "model": "gpt-5.1",
                "instructions": "Synthetic K01 conversation",
                "input": [{"role": "user", "content": f"Dialog {dialog}, turn {turn}"}],
                "stream": True,
            },
        )
        assert response.status_code == 200, (sid, turn, response.text)
        assert len(upstream_owners) == request_no, (sid, turn, len(upstream_owners))
        assert f"resp_k01_{request_no}" in response.text and "response.completed" in response.text, (sid, turn)
        assert upstream_owners[-1] in accounts
        owners.setdefault(sid, []).append(upstream_owners[-1])

    switches = sum(before != after for chain in owners.values() for before, after in zip(chain, chain[1:]))
    mismatches = [
        (sid, turn, chain[0], owner)
        for sid, chain in owners.items()
        for turn, owner in enumerate(chain[1:], start=2)
        if owner != chain[0]
    ]
    assert len(owners) == dialogs and all(len(chain) == _TURNS for chain in owners.values())
    assert len(upstream_owners) == dialogs * _TURNS
    async with SessionLocal() as db:
        cached_tokens = (await db.scalars(select(RequestLog.cached_input_tokens))).all()
    assert len(cached_tokens) == dialogs * _TURNS and all(count == 0 for count in cached_tokens), cached_tokens
    assert not mismatches, {
        "requests": len(upstream_owners),
        "continuations": dialogs * (_TURNS - 1),
        "owner_switches": switches,
        "cache_hits": sum(count is not None and count > 0 for count in cached_tokens),
        "owner_mismatches": mismatches,
    }
    assert len({chain[0] for chain in owners.values()}) == min(dialogs, len(accounts)), owners


@pytest.mark.parametrize("path", ["/backend-api/codex/responses", "/v1/responses"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_codex_cache_coverage_from_response_through_retention(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str, stream: bool
) -> None:
    settings = await async_client.put("/api/settings", json={"apiKeyAuthEnabled": True})
    assert settings.status_code == 200
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "cache-coverage",
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000_000}],
        },
    )
    assert created.status_code == 200
    key_id = created.json()["id"]
    headers = {"Authorization": f"Bearer {created.json()['key']}"}
    account = await _import_account(async_client, "cache-account", "cache@example.invalid")
    samples = [(1000, 800), (4000, 0), (5000, None)]
    sent: list[dict[str, Any]] = []

    async def upstream(*_args: object, codex_lb_account_id: str, **_kwargs: object) -> AsyncIterator[str]:
        assert codex_lb_account_id == account
        index = len(sent)
        size, cached = samples[index]
        usage: dict[str, Any] = {"input_tokens": size, "output_tokens": 1, "total_tokens": size + 1}
        if cached is not None:
            usage["input_tokens_details"] = {"cached_tokens": cached}
        result = {
            "id": f"resp_cache_{index}",
            "object": "response",
            "status": "completed",
            "output": [],
            "usage": usage,
        }
        sent.append(result)
        yield "data: " + json.dumps({"type": "response.completed", "response": result}) + "\n\n"

    monkeypatch.setattr(proxy_module, "core_stream_responses", upstream)
    for index in range(len(samples)):
        response = await async_client.post(
            path,
            headers=headers,
            json={
                "model": "gpt-5.1",
                "instructions": "test",
                "input": [{"role": "user", "content": "ok"}],
                "stream": stream,
            },
        )
        assert response.status_code == 200 and len(sent) == index + 1
        if stream:
            assert response.headers["content-type"].startswith("text/event-stream")
            events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
            (body,) = [event["response"] for event in events if event["type"] == "response.completed"]
        else:
            assert response.headers["content-type"].startswith("application/json")
            body = response.json()
        assert isinstance(body, dict) and body["id"] == sent[index]["id"]
        assert body["usage"] == sent[index]["usage"]

    logs = await async_client.get("/api/request-logs", params={"apiKeyId": key_id})
    assert logs.status_code == 200
    rows = sorted(logs.json()["requests"], key=lambda row: row["requestId"])
    assert [(row["inputTokens"], row["cachedInputTokens"]) for row in rows] == samples
    async with SessionLocal() as db:
        reservations = await db.scalars(
            select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.api_key_id == key_id)
        )
        assert sorted((r.status, r.input_tokens) for r in reservations) == [("finalized", size) for size, _ in samples]
        for index, result in enumerate(sent):
            await db.execute(
                update(RequestLog)
                .where(RequestLog.request_id == result["id"])
                .values(requested_at=BASE + timedelta(hours=index))
            )
        await db.commit()
    day = BASE.date().isoformat()
    params = {"start_date": day, "end_date": day, "timezone": "UTC", "model": "gpt-5.1", "api_key_id": key_id}
    generation = 0
    for hours in (0, 1, 3):
        if hours:
            cutoff = BASE + timedelta(hours=hours)
            await _fold(cutoff)
            async with SessionLocal() as db:
                await db.execute(delete(RequestLog).where(RequestLog.requested_at < cutoff))
                await db.commit()
                remaining = await db.scalars(select(RequestLog.request_id).where(RequestLog.api_key_id == key_id))
                assert set(remaining) == {item["id"] for item in sent[hours:]}
        await prepare_read_snapshot("/api/reports", params=params)
        report = await async_client.get("/api/reports", params=params)
        assert report.status_code == 200
        payload = report.json()
        assert payload["snapshot"]["generation"] > generation
        generation = payload["snapshot"]["generation"]
        summary = payload["summary"]
        assert (summary["totalRequests"], summary["totalInputTokens"], summary["totalCachedTokens"]) == (3, 10000, 800)
        assert (summary["cacheUsageKnownRequests"], summary["cacheEligibleRequests"]) == (2, 3)
        assert (summary["cacheSampleCachedTokens"], summary["cacheSampleInputTokens"]) == (800, 5000)
        assert summary["cacheHitRatio"] == 0.16


async def test_codex_schema_changes_preserve_wire_order_and_private_shape_diagnostics(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await _import_account(async_client, "tool-account", "tool@example.invalid")
    monkeypatch.setattr(get_settings(), "trace_channels", frozenset({"shape"}))
    caplog.set_level(logging.WARNING, logger="app.modules.proxy.service")
    original = {"type": "string", "description": "private-parameter-example"}
    variants = [original, original, dict(reversed(original.items())), {**original, "type": "integer"}]
    counts = [None, 800, 700, 0]
    observed: list[str] = []

    async def upstream(payload: ResponsesRequest, *_args: object, **_kwargs: object) -> AsyncIterator[str]:
        index = len(observed)
        observed.append(json.dumps(payload.to_payload()["tools"]))
        usage: dict[str, Any] = {"input_tokens": 1000, "output_tokens": 1}
        if counts[index] is not None:
            usage["input_tokens_details"] = {"cached_tokens": counts[index]}
        event = {"type": "response.completed", "response": {"id": f"resp_schema_{index}", "usage": usage}}
        yield f"data: {json.dumps(event)}\n\n"

    monkeypatch.setattr(proxy_module, "core_stream_responses", upstream)
    for index, schema in enumerate(variants):
        tools = [
            {
                "type": "function",
                "name": "private_example_tool",
                "parameters": {"type": "object", "properties": {"x": schema}},
            }
        ]
        response = await async_client.post(
            "/backend-api/codex/responses",
            headers={"session-id": "private-example-session"},
            json={
                "model": "gpt-5.1",
                "instructions": "private-example-instructions",
                "input": [{"role": "user", "content": "private-example-message"}],
                "prompt_cache_key": "private-example-cache",
                "tools": tools,
                "stream": True,
            },
        )
        assert response.status_code == 200 and f"resp_schema_{index}" in response.text
        assert observed[index] == json.dumps(tools)
    shapes = [
        record.getMessage() for record in caplog.records if record.getMessage().startswith("proxy_request_shape ")
    ]
    fingerprints = [re.search(r"tools_hash=(sha256:[0-9a-f]+)", line) for line in shapes]
    assert len(fingerprints) == 4 and all(fingerprints)
    control, repeat, reordered, changed = [match[1] for match in fingerprints if match]
    assert control == repeat == reordered and changed != control
    logs = await async_client.get("/api/request-logs", params={"model": "gpt-5.1"})
    assert logs.status_code == 200
    rows = sorted(logs.json()["requests"], key=lambda row: row["requestId"])
    assert [row["cachedInputTokens"] for row in rows] == counts
    assert all(row["inputTokens"] == 1000 for row in rows)
    for marker in (
        "private-parameter-example",
        "private_example_tool",
        "private-example-instructions",
        "private-example-message",
    ):
        assert marker not in caplog.text and marker not in logs.text
    assert "private-example-cache" not in caplog.text and "private-example-session" not in caplog.text
