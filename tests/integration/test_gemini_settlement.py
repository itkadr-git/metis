from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import pytest
from aiohttp import web
from fastapi import Request
from sqlalchemy import delete, select, update
from starlette.requests import ClientDisconnect

from app.core.openai.exceptions import ClientPayloadError
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import (
    ApiKeyLimit,
    ApiKeyModelSourceAssignment,
    ApiKeyUsageReservation,
    LimitType,
    LimitWindow,
    ModelSource,
    ModelSourceModel,
    RequestLog,
)
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_tools import GeminiToolHistory
from app.modules.proxy.source_admission import get_source_bulkhead, try_claim
from app.modules.request_logs.mappers import to_request_log_entry
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_transport import _METADATA, _NAME, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.simulation.virtual_time import VirtualClock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event, _part, _result

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _limit(session_factory, kind=LimitType.TOTAL_TOKENS, *, exhausted=False):
    async with session_factory() as session:
        session.add(
            ApiKeyLimit(
                api_key_id=_KEY,
                limit_type=kind,
                limit_window=LimitWindow.DAILY,
                max_value=1_000_000,
                current_value=1_000_000 if exhausted else 0,
                reset_at=datetime(2099, 1, 1),
            )
        )
        await session.commit()


async def _outcome(session_factory):
    async with session_factory() as session:
        (log,) = await session.scalars(select(RequestLog))
        (reservation,) = await session.scalars(select(ApiKeyUsageReservation))
        (limit,) = await session.scalars(select(ApiKeyLimit.current_value))
        return log, reservation, limit


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("v1", [False, True])
async def test_project_automatically_publishes_settled_call(case, project, session_factory, monkeypatch, stream, v1):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    await _limit(session_factory)
    observed = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        observed.append((await request.json())["contents"])
        event = _event(_part() if len(observed) == 1 else {"text": "ok"})
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(_USAGE), content_type="text/event-stream"
            )
        return web.json_response(event | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        request = _request(stream, v1)
        async with _open(case, project, request) as exchange:
            frames = b"".join([frame async for frame in exchange.frames])
            assert b"thoughtSignature" not in frames and b"native-id" not in frames
            (call,) = exchange.projector.completion().payload["output"]
        followup = request.model_copy(update={"input": [{"role": "user", "content": "hello"}, call, _result(call)]})
        async with _open(case, project, followup) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["output"][0]["content"][0]["text"] == "ok"
    assert len(observed) == 2
    assert observed[1][1] == {"role": "model", "parts": [_part()]}
    assert observed[1][2]["parts"][0]["functionResponse"]["id"] == "native-id"
    async with session_factory() as session:
        rows = list(await session.scalars(select(RequestLog)))
        assert len(rows) == 2
        for row in rows:
            assert (row.model_source_kind, row.model_source_id, row.api_key_id, row.model) == (
                "gemini_api",
                source_id,
                _KEY,
                _NAME,
            )
            assert (row.input_tokens, row.output_tokens, row.cached_input_tokens, row.cache_reported) == (
                21,
                4,
                9,
                True,
            )
            assert (row.status, row.usage_origin, row.cost_usd) == ("success", "provider", None)
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"] * 2
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 50
    await case.assert_free()
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.fixture
async def limited(project, session_factory):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    await _limit(session_factory)
    yield source_id
    assert get_source_bulkhead().in_flight(source_id) == 0


async def _serve(start, monkeypatch, *events):
    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        if request.headers["Accept"] == "text/event-stream":
            return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")
        return web.json_response(events[0])

    monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")


@pytest.mark.parametrize("stream", [False, True])
async def test_rotation_during_metadata_lookup_withholds_contents(
    case, project, limited, session_factory, monkeypatch, stream
):
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            async with session_factory() as session:
                await ApiKeysService(ApiKeysRepository(session)).regenerate_key(_KEY)
            return web.json_response(_METADATA)
        return web.Response(status=400)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with _open(case, project, _request(stream, v1=True)):
                pytest.fail("stale selection")
    assert calls == ["GET"]
    assert caught.value.status_code == 403 and _code(caught.value) == "gemini_access_changed"
    log, reservation, total = await _outcome(session_factory)
    assert (log.status, log.error_code) == ("error", "gemini_access_changed")
    assert (reservation.status, total) == ("released", 0)
    await case.assert_free()


@pytest.mark.parametrize("stream", [False, True])
async def test_rotation_separates_signed_calls_and_local_cache(
    case, project, limited, session_factory, monkeypatch, stream, caplog
):
    caplog.set_level(logging.INFO, logger="app.modules.proxy.gemini_prefix")
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        event = _event(_part()) | _USAGE
        if stream:
            return web.Response(text=format_sse_event(event), content_type="text/event-stream")
        return web.json_response(event)

    request = _request(stream, v1=True)
    original, _ = await project.select(_KEY, _NAME, "local-session")
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, request) as exchange:
            assert [frame async for frame in exchange.frames]
            (call,) = exchange.projector.completion().payload["output"]
        async with session_factory() as session:
            await ApiKeysService(ApiKeysRepository(session)).regenerate_key(_KEY)
        followup = request.model_copy(update={"input": [{"role": "user", "content": "hello"}, call, _result(call)]})
        with pytest.raises(ClientPayloadError) as stale:
            async with _open(case, project, followup):
                pytest.fail("replayed signed call after rotation")
        assert stale.value.code == "invalid_tool_call_history" and calls == ["GET", "POST"]
        assert await project.resolve(original) is None
        async with _open(case, project, request) as exchange:
            assert [frame async for frame in exchange.frames]
            (fresh,) = exchange.projector.completion().payload["output"]
            assert fresh["call_id"] != call["call_id"]
    assert calls == ["GET", "POST"] * 2
    assert caplog.text.count("gemini_prefix history=first schema=first") == 2
    async with session_factory() as session:
        rows = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert len(rows) == 2 and rows[0].conversation_id == original.conversation_ref()
        assert rows[1].conversation_id and rows[1].conversation_id != rows[0].conversation_id
        assert all(row.cached_input_tokens == 9 and row.cache_reported for row in rows)
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"] * 2
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 50


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "change,expected",
    [
        ("release", "usage_settlement_failed"),
        ("exception", "usage_settlement_failed"),
        ("revoke", "gemini_access_changed"),
        ("rotate", "gemini_access_changed"),
        ("lease", "gemini_access_changed"),
        ("expire", "model_source_response_invalid"),
    ],
)
async def test_settlement_fence(case, project, limited, session_factory, monkeypatch, caplog, change, expected, stream):
    clock = VirtualClock()
    case.history = GeminiToolHistory(clock=clock, ttl_seconds=1)
    original = ApiKeysService.finalize_usage_reservation
    attempts = []

    async def finalize(self, reservation_id, **kwargs):
        attempts.append(reservation_id)
        if change == "release":
            await self.release_usage_reservation(reservation_id)
        if change == "exception":
            raise RuntimeError("private-marker")
        result = await original(self, reservation_id, **kwargs)
        if change == "revoke":
            async with session_factory() as session:
                await session.execute(delete(ApiKeyModelSourceAssignment))
                await session.commit()
        if change == "rotate":
            async with session_factory() as session:
                await ApiKeysService(ApiKeysRepository(session)).regenerate_key(_KEY)
        if change == "expire":
            clock.advance(2)
        if change == "lease":

            async def stale(lease):
                return False

            monkeypatch.setattr(case.pool, "lease_is_current", stale)
        return result

    monkeypatch.setattr(ApiKeysService, "finalize_usage_reservation", finalize)
    async with stub_source_upstreams() as start:
        await _serve(start, monkeypatch, _event({"text": "prefix"}, _part()) | _USAGE)
        async with _open(case, project, _request(stream)) as exchange:
            frames = [frame async for frame in exchange.frames]
            events = []
            for frame in frames:
                event = parse_sse_data_json(frame.decode())
                assert event is not None
                events.append(event)
            assert [event["sequence_number"] for event in events] == list(range(len(events)))
            assert [e["type"] for e in events if e["type"] in ("response.completed", "response.failed")] == [
                "response.failed"
            ]
            assert b"function_call" not in b"".join(frames) and exchange.projector.tool_step is None
            with pytest.raises(ModelSourceForwardingError) as caught:
                exchange.projector.completion()
            assert _code(caught.value) == expected
    assert not case.history._entries and "private-marker" not in caplog.text
    log, reservation, total = await _outcome(session_factory)
    assert attempts == [reservation.id]
    assert (log.status, log.error_code, log.input_tokens, log.cached_input_tokens) == ("error", expected, 21, 9)
    assert (reservation.status, total) == (("released", 0) if change in ("release", "exception") else ("finalized", 25))
    await case.assert_free()


@pytest.mark.parametrize("cached,price", [(None, None), (0, 62), (9, 53), (30, None)])
async def test_cost_limit_and_cache_provenance(case, project, session_factory, monkeypatch, cached, price):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _limit(session_factory, LimitType.COST_USD)
    async with session_factory() as session:
        await session.execute(update(ModelSourceModel).values(input_per_1m=2, cached_input_per_1m=1, output_per_1m=5))
        await session.commit()
    usage = {"promptTokenCount": 21, "candidatesTokenCount": 2, "thoughtsTokenCount": 2}
    if cached is not None:
        usage["cachedContentTokenCount"] = cached
    async with stub_source_upstreams() as start:
        await _serve(start, monkeypatch, _event(_part()), {"usageMetadata": usage})
        async with _open(case, project, _request(True)) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().usage.reasoning_tokens == 2
    log, reservation, total = await _outcome(session_factory)
    assert log.cache_reported == (price is not None)
    assert log.cached_input_tokens == (cached if price is not None else None)
    assert log.reasoning_tokens == 2 and log.usage_origin == "provider"
    assert log.cost_usd == (pytest.approx(price / 1_000_000) if price is not None else None)
    assert (reservation.status, reservation.cost_microdollars, total) == ("finalized", price or 62, price or 62)
    monkeypatch.setattr("app.modules.request_logs.mappers.cost_breakdown_from_log", lambda *a, **kw: pytest.fail())
    entry = to_request_log_entry(log, include_sensitive_metadata=False)
    assert entry.cost_usd == log.cost_usd and entry.cache_reported == log.cache_reported
    if price is not None:
        async with session_factory() as session:
            assert (
                await ApiKeysRepository(session).get_limit_usage_value(
                    _KEY,
                    limit_type=LimitType.COST_USD,
                    since=datetime(2000, 1, 1),
                    until=datetime(2099, 1, 1),
                    model_filter=_NAME,
                )
                == total
            )


@pytest.mark.parametrize("reason", ["missing_json", "missing_stream", "late", "unread", "created", "partial"])
async def test_estimates_and_release(case, project, session_factory, limited, monkeypatch, reason):
    events = [_event({"text": "answer"}, _part())]
    if reason == "late":
        events.extend([_USAGE, {"error": {"code": 429}}])
    async with stub_source_upstreams() as start:
        await _serve(start, monkeypatch, *events)
        async with _open(case, project, _request(reason != "missing_json")) as exchange:
            if reason == "created":
                assert b"response.created" in await anext(exchange.frames)
            elif reason == "partial":
                async for frame in exchange.frames:
                    if b"response.output_text.delta" in frame:
                        break
            elif reason != "unread":
                frames = b"".join([frame async for frame in exchange.frames])
                assert (b"function_call" in frames) == (reason == "missing_stream")
    log, reservation, total = await _outcome(session_factory)
    if reason in ("missing_stream", "partial"):
        assert reservation.status == "finalized" and total > 0 and log.usage_origin == "estimated"
        assert log.input_tokens is None and log.output_tokens is None
    else:
        assert reservation.status == "released" and total == 0
    assert bool(case.history._entries) == (reason == "missing_stream")
    if reason == "missing_json":
        assert (log.status, log.error_code) == ("error", "usage_unavailable")
    elif reason == "late":
        assert (log.status, log.error_code) == ("error", "gemini_rate_limited")
    else:
        assert log.status == ("success" if reason == "missing_stream" else "cancelled")
    await case.assert_free()


@pytest.mark.parametrize("reason", ["saturated", "exhausted", "unpriced", "disconnected"])
async def test_refusal_precedes_http(case, project, session_factory, monkeypatch, reason):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    kind = LimitType.COST_USD if reason == "unpriced" else LimitType.TOTAL_TOKENS
    await _limit(session_factory, kind, exhausted=reason == "exhausted")
    claims = None
    if reason == "saturated":
        async with session_factory() as session:
            source = await session.get(ModelSource, source_id)
            source.max_concurrency = 1
            await session.commit()
            claims = try_claim(source)
            assert claims is not None

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected HTTP")

    async def receive():
        return {"type": "http.disconnect"}

    downstream = Request({"type": "http", "headers": []}, receive) if reason == "disconnected" else None
    monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
    try:
        with pytest.raises(ClientDisconnect if downstream else ModelSourceForwardingError) as caught:
            async with _open(case, project, _request(False), downstream=downstream):
                pytest.fail("unexpected dispatch")
        if downstream is None:
            assert isinstance(caught.value, ModelSourceForwardingError)
            assert (
                _code(caught.value)
                == {
                    "saturated": "model_source_busy",
                    "exhausted": "rate_limit_exceeded",
                    "unpriced": "pricing_unavailable",
                }[reason]
            )
    finally:
        if claims is not None:
            claims.release()
    assert get_source_bulkhead().in_flight(source_id) == 0
    async with session_factory() as session:
        expected = ["released"] if reason in ("unpriced", "disconnected") else []
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == expected
        assert len(list(await session.scalars(select(RequestLog)))) == len(expected)


@pytest.mark.parametrize("when", ["reserve", "settle"])
async def test_cancellation_during_durable_work(case, project, limited, session_factory, monkeypatch, when):
    entered, proceed = asyncio.Event(), asyncio.Event()
    name = "enforce_limits_for_request" if when == "reserve" else "finalize_usage_reservation"
    original = getattr(ApiKeysService, name)

    async def hold(*args, **kwargs):
        result = await original(*args, **kwargs)
        entered.set()
        await proceed.wait()
        return result

    async def run():
        async with _open(case, project, _request(True)) as exchange:
            async for frame in exchange.frames:
                assert b"function_call" not in frame

    monkeypatch.setattr(ApiKeysService, name, hold)
    async with stub_source_upstreams() as start:
        await _serve(start, monkeypatch, _event(_part()) | _USAGE)
        async with asyncio.TaskGroup() as group:
            task = group.create_task(run())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel()
            finally:
                proceed.set()
        assert task.cancelled()
    log, reservation, total = await _outcome(session_factory)
    assert log.status == "cancelled" and not case.history._entries
    assert (reservation.status, total) == (("released", 0) if when == "reserve" else ("finalized", 25))
    await case.assert_free()
