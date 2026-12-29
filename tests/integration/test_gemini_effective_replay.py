from __future__ import annotations

import json

import pytest
from aiohttp import web

from app.core.openai.exceptions import ClientPayloadError
from app.core.utils.sse import format_sse_event
from app.modules.model_sources import gemini_transport as transport
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_source import _ALIAS, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_transport import _METADATA, _USAGE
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
