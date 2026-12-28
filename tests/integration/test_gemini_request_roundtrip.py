import json
from dataclasses import replace
from datetime import datetime
from typing import Any

import httpx
import pytest
from aiohttp import web

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.types import JsonValue
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.forwarding import SourceUsageHolder
from app.modules.model_sources.gemini_projection import GeminiResponsesProjector
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope
from tests.integration.model_source_helpers import stub_source_upstreams

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("route", ["native", "v1"])
async def test_gemini_request_roundtrip(route: str) -> None:
    scope = GeminiToolScope(
        owner=ServingOwner.from_grant("gemini", "acc", datetime(2026, 1, 1), b"fixture", "project"),
        api_key_id="key",
        access_scope=b"access",
        source_id="source",
        public_model="gemini/example",
        upstream_model="example",
        session_id="local-session-marker",
    )
    messages: list[JsonValue] = [
        {"role": "developer", "content": "Keep answers brief."},
        {"role": "user", "content": "What can you do?"},
        {"role": "assistant", "content": "I can look things up."},
        {"role": "user", "content": "Look up A."},
    ]
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "required": ["q"],
    }
    body: dict[str, JsonValue] = {
        "model": scope.public_model,
        "instructions": "Use lookup.",
        "input": messages,
        "metadata": {"tag": "local-metadata-marker"},
        "prompt_cache_key": "local-cache-marker",
        "tools": [{"type": "function", "name": "lookup", "description": "Find entry", "parameters": schema}],
        "tool_choice": {"type": "function", "name": "lookup"},
    }

    def normalize(payload: dict[str, JsonValue]) -> ResponsesRequest:
        if route == "v1":
            return V1ResponsesRequest.model_validate(payload).to_responses_request()
        return ResponsesRequest.model_validate(payload)

    signed_model = {
        "role": "model",
        "parts": [
            {"text": "Checking A."},
            {
                "functionCall": {"name": "lookup", "args": {"q": "A"}, "id": "native-call-id"},
                "thoughtSignature": "opaque-signature",
            },
        ],
    }
    received: list[dict[str, Any]] = []

    async def provider(request: web.Request) -> web.Response:
        assert request.method == "POST"
        assert request.path == "/v1/models/example:generateContent"
        native = await request.json()
        received.append(native)
        content = signed_model
        if len(received) == 2:
            result = native["contents"][-1]["parts"][0]["functionResponse"]["response"]["result"]
            content = {"role": "model", "parts": [{"text": f"Found: {result}"}]}
        return web.json_response({"candidates": [{"content": content, "finishReason": "STOP"}]})

    history = GeminiToolHistory()
    async with stub_source_upstreams() as start, httpx.AsyncClient(trust_env=False) as http:
        url = f"{await start(provider)}/models/{scope.upstream_model}:generateContent"

        async def project(payload: dict[str, JsonValue], active_scope: GeminiToolScope) -> GeminiResponsesProjector:
            turn = history.prepare(active_scope, normalize(payload))
            native = turn.body
            assert isinstance(native, dict) and native is not turn.body
            response = await http.post(url, json=native)
            response.raise_for_status()
            projector = GeminiResponsesProjector(history, turn, SourceUsageHolder())
            projector.feed(response.json())
            projector.finish()
            return projector

        projector = await project(body, scope)
        first = received[0]
        assert first["contents"] == [
            {"role": "user", "parts": [{"text": "What can you do?"}]},
            {"role": "model", "parts": [{"text": "I can look things up."}]},
            {"role": "user", "parts": [{"text": "Look up A."}]},
        ]
        instructions = "\n".join(part["text"] for part in first["systemInstruction"]["parts"])
        assert instructions == "Use lookup.\nKeep answers brief."
        assert first["tools"] == [
            {"functionDeclarations": [{"name": "lookup", "description": "Find entry", "parametersJsonSchema": schema}]}
        ]
        assert first["toolConfig"]["functionCallingConfig"] == {"mode": "ANY", "allowedFunctionNames": ["lookup"]}

        output = projector.completion().payload["output"]
        assert isinstance(output, list)
        message, call = output
        assert isinstance(message, dict) and message["type"] == "message"
        assert isinstance(call, dict) and call["type"] == "function_call" and call["name"] == "lookup"
        assert projector.tool_step is not None
        history.commit(scope, projector.tool_step)

        result = {"type": "function_call_output", "call_id": call["call_id"], "output": "result-marker"}
        continuation = {**body, "input": [*messages, *output, result], "tool_choice": "none"}
        final = (await project(continuation, scope)).completion().payload
        assert final["status"] == "completed"
        final_output = final["output"]
        assert isinstance(final_output, list)
        (message,) = final_output
        assert isinstance(message, dict) and message["type"] == "message"
        content = message["content"]
        assert isinstance(content, list)
        (part,) = content
        assert isinstance(part, dict) and part["text"] == "Found: result-marker"
        expected_result = {"name": "lookup", "id": "native-call-id", "response": {"result": "result-marker"}}
        result_turn = {"role": "user", "parts": [{"functionResponse": expected_result}]}
        assert received[1] == {
            **first,
            "contents": [*first["contents"], signed_model, result_turn],
            "toolConfig": {"functionCallingConfig": {"mode": "NONE"}},
        }
        with pytest.raises(ClientPayloadError):
            await project(continuation, replace(scope, session_id="other-session"))
        assert len(received) == 2
        for native in received:
            assert {"metadata", "prompt_cache_key", "session", "session_id", "model"}.isdisjoint(native)
            serialized = json.dumps(native)
            assert all(m not in serialized for m in (scope.session_id, "local-metadata-marker", "local-cache-marker"))
