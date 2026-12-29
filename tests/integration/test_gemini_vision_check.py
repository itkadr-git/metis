from __future__ import annotations

import asyncio
import json
import logging
from base64 import b64decode
from dataclasses import replace
from datetime import datetime
from io import BytesIO

import pytest
from aiohttp import web
from fastapi import Request
from PIL import Image
from sqlalchemy import select, update

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.utils.sse import format_sse_event
from app.db.models import (
    ApiKey,
    ApiKeyLimit,
    ApiKeyUsageReservation,
    ModelSourceModel,
    ProviderAccountModelSync,
    RequestLog,
)
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GeminiMapping, GeminiModel
from app.modules.model_sources.gemini_vision import GeminiVisionIndex
from app.modules.proxy import gemini_label
from app.modules.proxy.gemini_input import check_gemini_vision
from app.modules.proxy.source_admission import get_source_bulkhead
from app.modules.reports.filters import _normal_traffic_clause
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_inline_images import _data_url, _encode, _label
from tests.integration.test_gemini_project_cache import projects as projects
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _METADATA, _NAME, _NATIVE, _PROJECT, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.simulation.virtual_time import VirtualClock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_declared_vision_is_not_evidence(project, session_factory):
    await _key(session_factory, await project.configure((_ALIAS,)))
    (model,) = await project.discover(_KEY)
    assert model.vision is False
    async with session_factory() as session:
        assert await session.scalar(select(RequestLog.id)) is None
        assert await session.scalar(select(ApiKeyUsageReservation.status)) is None


@pytest.fixture
def label(monkeypatch):
    monkeypatch.setattr(gemini_label, "_new_label", lambda: "R7P4")
    return "R7P4"


def _downstream():
    async def receive():
        return {"type": "http.request", "body": b""}

    return Request({"type": "http", "headers": []}, receive)


async def _check(case, selected, *, stream=False, key=_KEY):
    return await check_gemini_vision(
        selected,
        _NAME,
        downstream=_downstream(),
        api_key_id=key,
        pool=case.pool,
        stream=stream,
        route=None,
        allow_direct_egress=True,
    )


def _image(*, stream=False, v1=False):
    with _label("P4") as image:
        url = _data_url("png", _encode(image, "PNG"))
    content = [{"type": "input_text", "text": "Read"}, {"type": "input_image", "image_url": url}]
    body = {"model": _NAME, "input": [{"role": "user", "content": content}], "instructions": "", "stream": stream}
    if v1:
        return V1ResponsesRequest.model_validate(body).to_responses_request()
    return ResponsesRequest.model_validate(body)


async def _send(case, selected, request):
    async with _open(case, selected, request) as exchange:
        assert [f async for f in exchange.frames]
        return exchange.projector.completion().payload["output"][0]["content"][0]["text"]


def _answer(text, stream, *, reason="STOP"):
    event = _event({"text": text}, reason=reason)
    if stream:
        return web.Response(text=format_sse_event(event) + format_sse_event(_USAGE), content_type="text/event-stream")
    return web.json_response(event | _USAGE)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("v1", [False, True])
async def test_exact_check_enables_image_only_and_isolates_warmup(
    case, projects, session_factory, monkeypatch, caplog, label, stream, v1
):
    (first, second), (sid, _) = projects
    timer = VirtualClock()
    first = replace(first, vision=GeminiVisionIndex(clock=timer, ttl_seconds=60))
    second = replace(second, vision=first.vision)
    await _limit(session_factory)
    calls = []
    caplog.set_level(logging.INFO, logger="app.modules.proxy.gemini_prefix")
    expected = b64decode(gemini_label._render_label(label).split(",", 1)[1])

    async def provider(request):
        calls.append(request.method)
        assert request.headers["x-goog-user-project"] == _PROJECT
        if request.method == "GET":
            return web.json_response(_METADATA)
        body = await request.json()
        assert request.path.endswith(":streamGenerateContent" if stream else ":generateContent")
        if len(calls) == 6:
            assert body["contents"][0]["parts"] == [{"text": "hello"}]
            return _answer("text", stream)
        assert not body.get("tools") and len(body["contents"]) == 1
        prompt, image = body["contents"][0]["parts"]
        assert image["inlineData"]["mimeType"] == "image/png"
        data = b64decode(image["inlineData"]["data"], validate=True)
        if len(calls) == 2:
            assert prompt["text"] and label not in prompt["text"] and "systemInstruction" not in body
            assert data == expected and body["generationConfig"] == {"maxOutputTokens": 128}
            return _answer(label, stream)
        with Image.open(BytesIO(data)) as decoded, _label("P4") as original:
            assert decoded.tobytes() == original.tobytes()
        return _answer("P4", stream)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        request = _image(stream=stream, v1=v1)
        with pytest.raises(ClientPayloadError) as waiting:
            await _send(case, first, request)
        assert waiting.value.code == "gemini_vision_check_required" and not calls
        assert await _check(case, first, stream=stream) == "verified"
        assert "gemini_prefix history=" not in caplog.text
        (entry,) = await first.discover(_KEY)
        assert entry.vision and entry.image_input == "verified" and entry.streaming
        assert entry.image_generation == entry.image_edit == entry.partial_images == "unsupported"
        assert _PROJECT not in repr(entry) and _NATIVE not in repr(entry)
        assert not (await second.discover(_KEY))[0].vision
        with pytest.raises(ClientPayloadError):
            await _send(case, second, request)
        assert await _send(case, first, request) == "P4"
        assert "gemini_prefix history=first" in caplog.text
        timer.advance(60)
        assert (await first.discover(_KEY))[0].image_input == "check_required"
        with pytest.raises(ClientPayloadError):
            await _send(case, first, request)
        assert await _send(case, first, _request(stream, v1)) == "text"
    assert calls == ["GET", "POST"] * 3 and get_source_bulkhead().in_flight(sid) == 0
    assert label not in caplog.text and "data:image" not in caplog.text
    async with session_factory() as session:
        logs = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert [row.request_kind for row in logs] == ["warmup", "normal", "normal"]
        assert [row.input_tokens for row in logs] == [21, 21, 21]
        assert len(list(await session.scalars(select(RequestLog).where(_normal_traffic_clause())))) == 2
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 75
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"] * 3
    await case.assert_free()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("v1", [False, True])
async def test_short_image_history_appends_and_replacement(
    case, project, session_factory, monkeypatch, caplog, label, stream, v1
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _limit(session_factory)
    log_name = "app.modules.proxy.gemini_prefix"
    caplog.set_level(logging.INFO, logger=log_name)
    with _label("R7") as first, _label("P4") as second:
        originals = {"R7": _encode(first, "PNG"), "P4": _encode(second, "PNG")}
    series = [
        (["R7"], "first", None),
        (["R7"], "overlap", 800),
        (["R7", "P4"], "overlap", 0),
        (["P4"], "reset", 100),
    ]
    observed = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        contents = (await request.json())["contents"]
        images = [
            b64decode(p["inlineData"]["data"], validate=True)
            for msg in contents
            for p in msg["parts"]
            if "inlineData" in p
        ]
        if not observed:
            assert images == [b64decode(gemini_label._render_label(label).split(",", 1)[1])]
            observed.append("warmup")
            return _answer(label, stream)
        names, _, cached = series[len(observed) - 1]
        assert images == [originals[name] for name in names]
        observed.append(names[-1])
        event = _event({"text": names[-1]})
        usage = {"promptTokenCount": 1000, "candidatesTokenCount": 4}
        if cached is not None:
            usage["cachedContentTokenCount"] = cached
        trailer = {"usageMetadata": usage}
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(trailer), content_type="text/event-stream"
            )
        return web.json_response(event | trailer)

    def image(name):
        part = {"type": "input_image", "image_url": _data_url("png", originals[name]), "detail": "auto"}
        return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Read"}, part]}

    async def submit(*items):
        body = {"model": _NAME, "input": list(items), "instructions": "", "stream": stream}
        request = (
            V1ResponsesRequest.model_validate(body).to_responses_request()
            if v1
            else ResponsesRequest.model_validate(body)
        )
        answer = await _send(case, project, request)
        return {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": answer, "annotations": []}],
        }

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project, stream=stream) == "verified"
        original, replacement = image("R7"), image("P4")
        question = {"role": "user", "content": "Which label?"}
        reply = await submit(original)
        follow = await submit(original, reply, question)
        assert reply == follow and reply["content"][0]["text"] == "R7"
        appended = await submit(original, reply, question, follow, replacement)
        replaced = await submit(replacement, reply, question)
        assert appended == replaced and replaced["content"][0]["text"] == "P4"
    assert observed == ["warmup", "R7", "R7", "P4", "P4"]
    traces = [record.getMessage() for record in caplog.records if record.name == log_name]
    assert [line.split()[1] for line in traces] == [f"history={state}" for _, state, _ in series]
    assert [line.split()[-1] for line in traces] == [
        "cached_tokens=unknown",
        "cached_tokens=800",
        "cached_tokens=0",
        "cached_tokens=100",
    ]
    assert all(value not in caplog.text for value in ("data:image", "Which label?", "R7", "P4"))
    async with session_factory() as session:
        rows = list(await session.scalars(select(RequestLog).where(_normal_traffic_clause()).order_by(RequestLog.id)))
        assert len({row.conversation_id for row in rows}) == 1 and rows[0].conversation_id
        assert [row.cached_input_tokens for row in rows] == [None, 800, 0, 100]
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"] * 5


@pytest.mark.parametrize("outcome", ["mismatch", "incomplete", "late", "settlement", "denied", "refresh"])
async def test_bad_check_cannot_advertise_support(case, project, session_factory, monkeypatch, caplog, label, outcome):
    sid = await project.configure((_ALIAS,))
    await _key(session_factory, sid)
    await _limit(session_factory)
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            if outcome == "denied":
                async with session_factory() as session:
                    await session.execute(update(ModelSourceModel).values(supports_vision=False))
                    await session.commit()
            return web.json_response(_METADATA)
        if outcome == "late":
            frames = format_sse_event(_event({"text": label})) + format_sse_event(
                {"error": {"code": 429, "message": "private-provider"}}
            )
            return web.Response(text=frames, content_type="text/event-stream")
        if outcome == "refresh":
            async with session_factory() as session:
                await session.execute(update(ProviderAccountModelSync).values(last_success_at=datetime(2030, 1, 1)))
                await session.commit()
        return _answer(
            "private-provider" if outcome == "mismatch" else label,
            True,
            reason="MAX_TOKENS" if outcome == "incomplete" else "STOP",
        )

    async def fail(self, *args, **kwargs):
        raise RuntimeError("private-provider")

    if outcome == "settlement":
        monkeypatch.setattr(ApiKeysService, "finalize_usage_reservation", fail)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        if outcome in ("incomplete", "mismatch"):
            assert await _check(case, project, stream=True) == outcome
        else:
            with pytest.raises(ModelSourceForwardingError) as err:
                await _check(case, project, stream=True)
            assert (
                _code(err.value)
                == {
                    "late": "gemini_rate_limited",
                    "settlement": "usage_settlement_failed",
                    "denied": "gemini_access_changed",
                    "refresh": "gemini_access_changed",
                }[outcome]
            )
            assert "private-provider" not in str(err.value)
        assert not (await project.discover(_KEY))[0].vision
        with pytest.raises(ClientPayloadError):
            await _send(case, project, _image())
    assert calls == (["GET"] if outcome == "denied" else ["GET", "POST"])
    assert get_source_bulkhead().in_flight(sid) == 0 and "private-provider" not in caplog.text
    charged = outcome in ("incomplete", "mismatch")
    async with session_factory() as session:
        (log,) = await session.scalars(select(RequestLog))
        assert log.request_kind == "warmup" and log.status == ("success" if charged else "error")
        assert await session.scalar(select(ApiKeyLimit.current_value)) == (25 if charged else 0)
        assert await session.scalar(select(ApiKeyUsageReservation.status)) == ("finalized" if charged else "released")
    assert (
        case.pool.project_cooldown_remaining(_PROJECT, _NATIVE).total_seconds() > 0
        if outcome == "late"
        else not case.pool.project_cooldown_remaining(_PROJECT, _NATIVE)
    )
    await case.assert_free()


@pytest.mark.parametrize("reason", ["disabled", "client_limit", "no_approval"])
async def test_check_denied_before_http(case, project, session_factory, monkeypatch, reason):
    mapping = GeminiMapping(GeminiModel(_NAME), _NATIVE) if reason == "disabled" else _ALIAS
    await _key(session_factory, await project.configure((mapping,)))
    await _limit(session_factory, exhausted=reason == "client_limit")
    if reason == "no_approval":
        case.access = replace(case.access, approved_api_project=None)

    def forbidden(*args, **kwargs):
        pytest.fail("ineligible check opened a connection")

    monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
    if reason == "disabled":
        assert (await project.discover(_KEY))[0].image_input == "disabled"
        with pytest.raises(ClientPayloadError) as err:
            await _check(case, project)
        assert err.value.code == "gemini_vision_unsupported"
    else:
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _check(case, project)
        assert _code(caught.value) == ("rate_limit_exceeded" if reason == "client_limit" else "gemini_api_not_approved")
    async with session_factory() as session:
        assert await session.scalar(select(RequestLog.id)) is None
        assert await session.scalar(select(ApiKeyUsageReservation.status)) is None


async def test_duplicate_check_does_not_replace_pending_or_leak_to_another_key(
    case, project, session_factory, monkeypatch, label
):
    sid = await project.configure((_ALIAS,))
    await _key(session_factory, sid)
    async with session_factory() as session:
        session.add(
            ApiKey(
                id="second", name="other", key_hash="fixture", key_prefix="local", source_assignment_scope_enabled=True
            )
        )
        await session.flush()
        await ApiKeysRepository(session).replace_source_assignments("second", [sid])
    started, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        started.set()
        await resume.wait()
        return _answer(label, False)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with asyncio.TaskGroup() as group:
            first = group.create_task(_check(case, project))
            try:
                await asyncio.wait_for(started.wait(), 5)
                (entry,) = await project.discover(_KEY)
                assert not entry.vision and entry.image_input == "checking"
                assert "идёт" in entry.unavailable_reason("image_input")
                with pytest.raises(ModelSourceForwardingError) as duplicate:
                    await _check(case, project)
                assert _code(duplicate.value) == "gemini_vision_check_busy"
            finally:
                resume.set()
        assert first.result() == "verified" and calls == ["GET", "POST"]
        assert (await project.discover(_KEY))[0].vision
        assert not (await project.discover("second"))[0].vision
        async with session_factory() as session:
            await session.execute(update(ApiKey).values(allowed_models=json.dumps([_NAME])))
            await session.commit()
        assert not (await project.discover(_KEY))[0].vision
        with pytest.raises(ClientPayloadError):
            await _send(case, project, _image())
    await case.assert_free()
