from __future__ import annotations

import json

import pytest
from aiohttp import web
from sqlalchemy import select

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.utils.sse import format_sse_event
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.modules.model_sources import gemini_transport as transport
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_source import _ALIAS, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _METADATA, _NAME, _USAGE
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event, _part, _result

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("stream", [False, True])
async def test_signed_replay_uses_ordered_native_declarations(case, project, session_factory, monkeypatch, stream):
    await _key(session_factory, await project.configure((_ALIAS,)))
    observed = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        observed.append(await request.json())
        event = _event(_part() if len(observed) == 1 else {"text": "ok"})
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(_USAGE), content_type="text/event-stream"
            )
        return web.json_response(event | _USAGE)

    def lookup(city):
        return {"type": "function", "name": "lookup", "parameters": {"type": "object", "properties": {"city": city}}}

    first = lookup({"type": "string", "description": "place"})
    other = {"type": "function", "name": "extra"}
    equivalent = {
        "strict": False,
        "description": "lookup",
        "parameters": first["parameters"],
        "name": "lookup",
        "type": "function",
    }
    request = _request(stream).model_copy(update={"tools": [first, other], "instructions": "answer"})
    user = {"role": "user", "content": "hello"}
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, request) as exchange:
            assert [frame async for frame in exchange.frames]
            (call,) = exchange.projector.completion().payload["output"]
        followup = request.model_copy(
            update={"input": [user, call, _result(call)], "tools": [equivalent, other], "tool_choice": "none"}
        )
        async with _open(case, project, followup) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["output"][0]["content"][0]["text"] == "ok"
        initial, replay = observed
        assert json.dumps(initial["tools"]) == json.dumps(replay["tools"])
        assert replay["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"
        assert replay["contents"][:2] == [*initial["contents"], {"role": "model", "parts": [_part()]}]
        assert replay["contents"][2]["parts"][0]["functionResponse"]["id"] == "native-id"

        def forbidden(*args, **kwargs):
            pytest.fail("invalid replay reached HTTP")

        monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
        for change in (
            {"tools": [lookup({"type": "number", "description": "place"}), other]},
            {"tools": [lookup({"description": "place", "type": "string"}), other]},
            {"tools": [other, equivalent]},
            {"tools": [equivalent, other | {"description": "changed"}]},
            {"instructions": "changed"},
            {"input": [user | {"content": "changed"}, call, _result(call)]},
        ):
            with pytest.raises(ClientPayloadError) as caught:
                async with _open(case, project, followup.model_copy(update=change)):
                    pytest.fail("invalid replay accepted")
            assert caught.value.code == "invalid_tool_call_history"
        assert len(observed) == 2
    await case.assert_free()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("v1", [False, True])
async def test_client_text_result_parts_preserve_parallel_calls(
    case, project, session_factory, monkeypatch, stream, v1
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _limit(session_factory)
    observed = []
    signed = [{"text": "Поиск. "}, _part("first"), _part("second")]
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        observed.append(await request.json())
        event = _event(*signed) if len(observed) == 1 else _event({"text": "Ответ: 5"})
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(_USAGE), content_type="text/event-stream"
            )
        return web.json_response(event | _USAGE)

    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Сравни"}]}

    def normalize(*items):
        payload = {
            "model": _NAME,
            "instructions": "Compare",
            "input": [user, *items],
            "stream": stream,
            "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}, "strict": False}],
            "store": False,
        }
        if v1:
            return V1ResponsesRequest.model_validate(payload).to_responses_request()
        return ResponsesRequest.model_validate(payload)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, normalize()) as exchange:
            frames = b"".join([frame async for frame in exchange.frames])
            assert b"thoughtSignature" not in frames
            output = exchange.projector.completion().payload["output"]
        prompt, first, second = [{k: v for k, v in item.items() if k not in ("id", "status")} for item in output]
        result_a = _result(first) | {"output": [{"type": "input_text", "text": "А: 2"}]}
        result_b = _result(second) | {"output": [{"type": "input_text", "text": s} for s in ("Б: ", "3")]}
        for malformed in (
            {"type": "function_call_output", "call_id": first["call_id"]},
            _result(first) | {"output": [*result_a["output"], {"type": "input_image", "image_url": "private"}]},
            _result(first) | {"output": [{"type": "input_text", "text": "ok", "thoughtSignature": "forged"}]},
        ):
            with pytest.raises(ClientPayloadError) as err:
                async with _open(case, project, normalize(prompt, first, second, result_b, malformed)):
                    pytest.fail("unsupported result reached dispatch")
            assert err.value.code == "invalid_tool_call_history"
        assert calls == ["GET", "POST"]
        async with session_factory() as session:
            assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"]
        async with _open(case, project, normalize(prompt, first, second, result_b, result_a)) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["output"][0]["content"][0]["text"] == "Ответ: 5"
    assert calls == ["GET", "POST"] * 2
    assert observed[1]["contents"][1] == {"role": "model", "parts": signed}
    assert observed[1]["contents"][2] == {
        "role": "user",
        "parts": [
            {"functionResponse": {"name": "lookup", "id": "first", "response": {"result": "А: 2"}}},
            {"functionResponse": {"name": "lookup", "id": "second", "response": {"result": "Б: 3"}}},
        ],
    }
    async with session_factory() as session:
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"] * 2
        assert list(await session.scalars(select(RequestLog.status))) == ["success"] * 2
    await case.assert_free()
