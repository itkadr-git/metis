import json
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope

pytestmark = pytest.mark.integration


def _owner(project: str) -> ServingOwner:
    return ServingOwner.from_grant("gemini", "acc", datetime(2026, 1, 1), b"fixture", project)


def _stop(content: dict[str, Any]) -> dict[str, Any]:
    return {"candidates": [{"finishReason": "STOP", "content": content}]}


def _result(call_id: str, marker: str) -> dict[str, str]:
    return {"type": "function_call_output", "call_id": call_id, "output": marker}


def _public(output: list, *queries: str) -> list[dict[str, str]]:
    raw = json.dumps(output)
    for private in ("thoughtSignature", "signature-one", "signature-two", "native-first", "native-third"):
        assert private not in raw
    items = json.loads(raw)
    assert len(items) == len(queries)
    for item, query in zip(items, queries, strict=True):
        assert item["type"] == "function_call"
        assert item["name"] == "lookup"
        assert json.loads(item["arguments"]) == {"q": query}
        assert isinstance(item["call_id"], str) and item["call_id"]
    return items


@pytest.mark.parametrize("route", ["native", "v1"])
def test_gemini_parallel_then_sequential_tool_history(route: str) -> None:
    scope = GeminiToolScope(
        owner=_owner("p1"),
        api_key_id="key",
        access_scope=b"access",
        source_id="source",
        public_model="gemini/example",
        upstream_model="example",
        session_id="session",
    )
    history = GeminiToolHistory()

    def normalize(items: list) -> ResponsesRequest:
        body = {
            "model": scope.public_model,
            "instructions": "Use lookup.",
            "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}],
            "input": items,
        }
        if route == "v1":
            return V1ResponsesRequest.model_validate(body).to_responses_request()
        return ResponsesRequest.model_validate(body)

    user = {"role": "user", "content": "Compare A and B"}
    prompt = {"role": "user", "parts": [{"text": user["content"]}]}
    turn = history.prepare(scope, normalize([user]))
    assert turn.contents == [prompt]
    parallel = {
        "role": "model",
        "parts": [
            {
                "functionCall": {"name": "lookup", "args": {"q": "A"}, "id": "native-first"},
                "thoughtSignature": "signature-one",
            },
            {"functionCall": {"name": "lookup", "args": {"q": "B"}}},
        ],
    }
    step = history.stage(turn, _stop(parallel))
    a, b = _public(step.output, "A", "B")
    assert a["call_id"] != b["call_id"]
    result_b = _result(b["call_id"], "result-B")
    result_a = _result(a["call_id"], "result-A")
    prefix = [user, a, b, result_b, result_a]
    with pytest.raises(ClientPayloadError):
        history.prepare(scope, normalize(prefix))
    history.commit(scope, step)

    ordered = {
        "role": "user",
        "parts": [
            {"functionResponse": {"name": "lookup", "id": "native-first", "response": {"result": "result-A"}}},
            {"functionResponse": {"name": "lookup", "response": {"result": "result-B"}}},
        ],
    }
    next_turn = history.prepare(scope, normalize(prefix))
    assert next_turn.contents == [prompt, parallel, ordered]
    single = {
        "role": "model",
        "parts": [
            {
                "functionCall": {"name": "lookup", "args": {"q": "C"}, "id": "native-third"},
                "thoughtSignature": "signature-two",
            }
        ],
    }
    next_step = history.stage(next_turn, _stop(single))
    (c,) = _public(next_step.output, "C")
    assert c["call_id"] not in {a["call_id"], b["call_id"]}
    full = [*prefix, c, _result(c["call_id"], "result-C")]
    with pytest.raises(ClientPayloadError):
        history.prepare(scope, normalize(full))
    history.commit(scope, next_step)

    last = {
        "role": "user",
        "parts": [{"functionResponse": {"name": "lookup", "id": "native-third", "response": {"result": "result-C"}}}],
    }
    assert history.prepare(scope, normalize(full)).contents == [prompt, parallel, ordered, single, last]
    with pytest.raises(ClientPayloadError):
        history.prepare(scope, normalize([*full[:4], {**result_a, "output": "changed"}, *full[5:]]))
    with pytest.raises(ClientPayloadError):
        history.prepare(scope, normalize([{**user, "content": "Different question"}, *full[1:]]))
    with pytest.raises(ClientPayloadError):
        history.prepare(replace(scope, owner=_owner("p2")), normalize(full))
