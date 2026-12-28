import json
from collections.abc import AsyncIterator
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.sse import parse_sse_data_json
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceUsageHolder
from app.modules.model_sources.gemini_projection import GeminiResponsesProjector
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope
from app.modules.proxy import api as proxy_api

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_TERMINALS = {"response.completed", "response.incomplete", "response.failed", "error"}
_CALL_MARKERS = ('"function_call"', '"call_id"', "response.function_call_arguments.")
_PRIVATE = ("thoughtSignature", "opaque-stream-signature", "native-stream-call", "synthetic marker")


def _assert_absent(serialized: str, markers: tuple[str, ...]) -> None:
    for marker in markers:
        assert marker not in serialized


@pytest.mark.parametrize("sdk", [True, False], ids=["v1-sdk", "native"])
@pytest.mark.parametrize("late_error", [False, True], ids=["usage-trailer", "error-after-stop"])
async def test_gemini_projection_through_source_stream(
    monkeypatch: pytest.MonkeyPatch, sdk: bool, late_error: bool
) -> None:
    monkeypatch.setattr(proxy_api, "get_settings", lambda: SimpleNamespace(sse_keepalive_interval_seconds=0))
    scope = GeminiToolScope(
        owner=ServingOwner.from_grant("gemini", "acc", datetime(2026, 1, 1), b"fixture", "project"),
        api_key_id="key",
        access_scope=b"access",
        source_id="source",
        public_model="gemini/example",
        upstream_model="example",
        session_id="session",
    )

    def normalize(items: list[JsonValue]) -> ResponsesRequest:
        body = {
            "model": scope.public_model,
            "instructions": "Use lookup.",
            "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}],
            "input": items,
        }
        if sdk:
            return V1ResponsesRequest.model_validate(body).to_responses_request()
        return ResponsesRequest.model_validate(body)

    user: dict[str, JsonValue] = {"role": "user", "content": "Look this up"}
    text: dict[str, JsonValue] = {"text": "abc"}
    call: dict[str, JsonValue] = {
        "functionCall": {"name": "lookup", "id": "native-stream-call", "args": {}},
        "thoughtSignature": "opaque-stream-signature",
    }
    trailer: dict[str, JsonValue] = (
        {"error": {"code": 429, "message": "synthetic marker"}}
        if late_error
        else {"usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 2, "cachedContentTokenCount": 0}}
    )
    history, holder = GeminiToolHistory(), SourceUsageHolder()
    turn = history.prepare(scope, normalize([user]))
    projector = GeminiResponsesProjector(history, turn, holder)
    events: list[dict[str, Any]] = []
    serialized: list[str] = []

    chunks: list[dict[str, JsonValue]] = [
        {"candidates": [{"content": {"role": "model", "parts": [text]}}]},
        {"candidates": [{"content": {"role": "model", "parts": [call]}, "finishReason": "STOP"}]},
        trailer,
    ]

    async def source() -> AsyncIterator[bytes]:
        for chunk in chunks:
            for frame in projector.feed(chunk):
                serialized.append(frame.decode())
                yield frame
            assert [event["delta"] for event in events if event["type"] == "response.output_text.delta"] == ["abc"]
            assert not any(event["type"] in {"response.completed", "response.incomplete"} for event in events)
            _assert_absent("".join(serialized), _CALL_MARKERS)
            assert projector.tool_step is None
        for frame in projector.finish():
            serialized.append(frame.decode())
            yield frame

    blocks: list[str] = []
    async for block in proxy_api._wrap_source_responses_public_stream(source(), enforce_openai_sdk_contract=sdk):
        blocks.append(block)
        serialized.append(block)
        if (event := parse_sse_data_json(block)) is not None and event.get("type") != "codex.keepalive":
            events.append(event)

    stream_dump = "".join(serialized)
    _assert_absent(stream_dump, _PRIVATE)
    (terminal,) = [event for event in events if event["type"] in _TERMINALS]
    assert terminal["type"] == ("response.failed" if late_error else "response.completed")
    response = terminal["response"]
    if late_error:
        _assert_absent(stream_dump, _CALL_MARKERS)
        assert projector.tool_step is None
        failure = holder.terminal_failure
        assert failure is not None
        with pytest.raises(ModelSourceForwardingError) as caught:
            projector.completion()
        assert caught.value.status_code == failure.status_code
        error = caught.value.payload["error"]
        assert isinstance(error, dict)
        for detail in (response["error"], error):
            assert (detail["code"], detail["message"]) == (failure.code, failure.message)
        _assert_absent(str(caught.value), _PRIVATE)
        return

    completion = projector.completion()
    assert response == completion.payload
    if sdk:

        async def replay(request: httpx2.Request) -> httpx2.Response:
            assert request.url.path == "/v1/responses"
            if json.loads(request.content)["stream"]:
                return httpx2.Response(200, headers={"Content-Type": "text/event-stream"}, content="".join(blocks))
            return httpx2.Response(200, json=completion.payload)

        async with httpx2.AsyncClient(transport=httpx2.MockTransport(replay), trust_env=False) as http:
            client = openai.AsyncOpenAI(api_key="test", base_url="http://testserver/v1", http_client=http)
            async with client.responses.stream(model=scope.public_model, input="lookup") as stream:
                streamed = await stream.get_final_response()
            buffered = await client.responses.create(model=scope.public_model, input="lookup", stream=False)
        assert streamed.output_text == buffered.output_text == "abc"
        assert streamed.id == buffered.id == response["id"]
        for parsed in (streamed, buffered):
            assert [item.model_dump(mode="json", exclude_none=True) for item in parsed.output] == response["output"]
        assert (
            streamed.output[1].type == "function_call"
            and streamed.output[1].call_id == response["output"][1]["call_id"]
        )
    assert response["model"] == scope.public_model
    assert completion.usage == holder.usage and holder.usage is not None
    assert (holder.usage.input_tokens, holder.usage.output_tokens) == (9, 2)
    assert holder.usage.measured_cached_input_tokens == 0
    usage = response["usage"]
    assert (usage["input_tokens"], usage["output_tokens"], usage["total_tokens"]) == (9, 2, 11)
    assert usage["input_tokens_details"]["cached_tokens"] == 0
    message, function = response["output"]
    assert message["type"] == "message" and message["content"][0]["text"] == "abc"
    assert function["type"] == "function_call" and function["name"] == "lookup"
    assert json.loads(function["arguments"]) == {}
    assert [event["item"] for event in events if event["type"] == "response.output_item.done"] == [message, function]
    step = projector.tool_step
    assert step is not None and step.output == response["output"]
    result = {"type": "function_call_output", "call_id": function["call_id"], "output": "found"}
    continuation = normalize([user, *response["output"], result])
    with pytest.raises(ClientPayloadError):
        history.prepare(scope, continuation)
    history.commit(scope, step)
    native_result = {"name": "lookup", "id": "native-stream-call", "response": {"result": "found"}}
    assert history.prepare(scope, continuation).contents == [
        *turn.contents,
        {"role": "model", "parts": [text, call]},
        {"role": "user", "parts": [{"functionResponse": native_result}]},
    ]
