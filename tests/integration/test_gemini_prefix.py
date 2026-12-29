from __future__ import annotations

import json
import logging

import pytest
from aiohttp import web
from sqlalchemy import select

from app.core.utils.sse import format_sse_event
from app.db.models import RequestLog
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.proxy.gemini_prefix import GEMINI_PREFIXES
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_cache import projects as projects
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _METADATA, _PROJECT, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import _FakeClock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_LOG = "app.modules.proxy.gemini_prefix"


def _tool(*, reverse=False, kind="string"):
    fields = [("city", {"type": kind}), ("code", {"type": "string"})]
    properties = dict(reversed(fields) if reverse else fields)
    return {
        "name": "private_lookup",
        "type": "function",
        "parameters": {"type": "object", "properties": properties, "required": ["code", "city"]},
    }


def _items(start, stop):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"private-{i}"} for i in range(start, stop)]


def _response(stream, cached, *, reason="STOP"):
    event = _event({"text": "ok"}, reason=reason)
    usage = {"promptTokenCount": 1000, "candidatesTokenCount": 5}
    if cached is not None:
        usage["cachedContentTokenCount"] = cached
    trailer = {"usageMetadata": usage}
    if stream:
        return web.Response(text=format_sse_event(event) + format_sse_event(trailer), content_type="text/event-stream")
    return web.json_response(event | trailer)


def _observations(caplog):
    return [record.getMessage() for record in caplog.records if record.name == _LOG]


@pytest.mark.parametrize("stream", [False, True])
async def test_history_and_schema_changes_follow_the_native_body(
    case, project, session_factory, monkeypatch, caplog, stream
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    caplog.set_level(logging.INFO, logger=_LOG)
    seen = []
    control = _tool()
    reordered = _tool(reverse=True)
    changed = _tool(reverse=True, kind="integer")
    series = [
        (_items(0, 5), control, "first", "first", None),
        (_items(0, 7), control, "overlap", "unchanged", 800),
        (_items(2, 9), reordered, "overlap", "reordered", 0),
        (_items(2, 9), changed, "overlap", "changed", 125),
        ([{"role": "user", "content": "private-summary"}], changed, "reset", "unchanged", 0),
    ]

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        seen.append(await request.json())
        return _response(stream, series[len(seen) - 1][-1])

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        for items, tool, _, _, _ in series:
            request = _request(stream, v1=stream).model_copy(
                update={"input": items, "instructions": "private-instructions", "tools": [tool]}
            )
            async with _open(case, project, request) as exchange:
                assert [frame async for frame in exchange.frames]
                assert exchange.projector.completion().payload["status"] == "completed"
    async with session_factory() as session:
        rows = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert len({row.conversation_id for row in rows}) == 1 and rows[0].conversation_id
        assert [row.cached_input_tokens for row in rows] == [entry[-1] for entry in series]
    messages = _observations(caplog)
    assert len(messages) == len(series)
    for native, line, (items, tool, history, schema, cached) in zip(seen, messages, series, strict=True):
        assert [item["parts"][0]["text"] for item in native["contents"]] == [item["content"] for item in items]
        actual = native["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"]
        assert json.dumps(actual) == json.dumps(tool["parameters"])
        count = cached if cached is not None else "unknown"
        assert line == f"gemini_prefix history={history} schema={schema} input_tokens=1000 cached_tokens={count}"
        assert all(value not in line for value in ("private", _PROJECT, _KEY, "local-session", rows[0].conversation_id))


@pytest.mark.parametrize("outcome", ["rate_limit", "upstream", "late", "partial", "incomplete", "settlement"])
async def test_recovery_compares_against_last_complete_turn(
    case, projects, session_factory, encryptor, monkeypatch, caplog, outcome
):
    (first, second), _ = projects
    clock = _FakeClock()
    case.pool = ProviderServingPool(session_factory, encryptor, clock=clock)
    await _limit(session_factory)
    caplog.set_level(logging.INFO, logger=_LOG)
    attempts = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        attempts.append(request.headers["x-goog-user-project"])
        stream = request.headers["Accept"] == "text/event-stream"
        if len(attempts) == 2:
            if outcome in ("rate_limit", "upstream"):
                return web.Response(status=429 if outcome == "rate_limit" else 503)
            if outcome == "late":
                events = [_event({"text": "ok"}), {"error": {"code": 429}}]
                return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")
            if outcome == "incomplete":
                return _response(stream, 99, reason="MAX_TOKENS")
        return _response(stream, 750)

    async def submit(selected, *, changed=False, stream=False):
        request = _request(stream).model_copy(
            update={
                "input": _items(10, 15) if changed else _items(0, 5),
                "tools": [_tool(kind="integer" if changed else "string")],
            }
        )
        async with _open(case, selected, request) as exchange:
            async for frame in exchange.frames:
                if changed and outcome == "partial" and b"response.output_text.delta" in frame:
                    return "partial"
            return exchange.projector.completion().payload["status"]

    async def rejected(*args, **kwargs):
        return False

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await submit(first) == "completed"
        with monkeypatch.context() as local:
            if outcome == "settlement":
                local.setattr(ApiKeysService, "finalize_usage_reservation", rejected)
            if outcome in ("partial", "incomplete"):
                assert await submit(first, changed=True, stream=True) == outcome
            else:
                with pytest.raises(ModelSourceForwardingError) as caught:
                    await submit(first, changed=True, stream=outcome != "upstream")
                assert (
                    _code(caught.value)
                    == {
                        "rate_limit": "gemini_rate_limited",
                        "upstream": "model_source_response_failed",
                        "late": "gemini_rate_limited",
                        "settlement": "usage_settlement_failed",
                    }[outcome]
                )
        assert await submit(second, stream=True) == "completed"
        if outcome in ("rate_limit", "upstream", "late"):
            with pytest.raises(ModelSourceForwardingError) as paused:
                await submit(first, stream=True)
            delay = 30 if outcome == "upstream" else 60
            assert paused.value.retry_after == str(delay)
            clock.advance(delay)
        assert await submit(first, stream=True) == "completed"
    assert attempts == [_PROJECT, _PROJECT, second.owner.provider_project_id, _PROJECT]
    assert _observations(caplog) == [
        "gemini_prefix history=first schema=first input_tokens=1000 cached_tokens=750",
        "gemini_prefix history=first schema=first input_tokens=1000 cached_tokens=750",
        "gemini_prefix history=overlap schema=unchanged input_tokens=1000 cached_tokens=750",
    ]


@pytest.mark.parametrize("phase", ["stage", "publish"])
async def test_diagnostics_cannot_break_an_answer_or_leak_data(
    case, project, session_factory, monkeypatch, caplog, phase
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _limit(session_factory)

    def broken(*args, **kwargs):
        raise ValueError("private-observation")

    async def provider(request):
        return web.json_response(_METADATA) if request.method == "GET" else _response(False, 0)

    monkeypatch.setattr(GEMINI_PREFIXES, phase, broken)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, _request(False)) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["status"] == "completed"
    async with session_factory() as session:
        (row,) = await session.scalars(select(RequestLog))
        assert (row.status, row.input_tokens, row.cached_input_tokens) == ("success", 1000, 0)
    assert "private-observation" not in caplog.text
