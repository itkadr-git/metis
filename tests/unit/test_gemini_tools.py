from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.modules.account_providers.serving import ServingOwner
from app.modules.api_keys.service import ApiKeyData
from app.modules.model_sources import gemini_tools
from app.modules.model_sources.gemini_mapping import gemini_source_id
from app.modules.model_sources.gemini_tools import GeminiProjectionError, GeminiToolHistory, GeminiToolScope
from tests.simulation.virtual_time import VirtualClock

pytestmark = pytest.mark.unit

_OWNER = ServingOwner.from_grant("gemini", "alpha", datetime(2026, 1, 1), b"generation-1", "project")
_SCOPE = GeminiToolScope(_OWNER, "key", b"access", gemini_source_id("project"), "gemini/test", "upstream", "thread")
_USER = {"role": "user", "content": "weather"}
_SIGNATURE = "opaque-fixture-A=="


def _request(*items: Any, **kwargs: Any) -> ResponsesRequest:
    body = {
        "model": _SCOPE.public_model,
        "instructions": "answer",
        "input": [_USER, *items],
        "tools": [{"type": "function", "name": "lookup"}],
    }
    return ResponsesRequest.model_validate(body | kwargs)


def _part(native: str = "native-id") -> dict[str, Any]:
    return {
        "functionCall": {"name": "lookup", "id": native, "args": {"city": "Иркутск"}},
        "thoughtSignature": _SIGNATURE,
    }


def _event(*parts: Any, reason: str = "STOP") -> dict[str, Any]:
    return {"candidates": [{"finishReason": reason, "content": {"role": "model", "parts": list(parts)}}]}


def _issue(history: GeminiToolHistory, *parts: Any):
    turn = history.prepare(_SCOPE, _request())
    staged = history.stage(turn, _event(*(parts or [_part()])))
    history.commit(_SCOPE, staged)
    return json.loads(json.dumps(staged.output))


def _result(call: dict[str, Any], text: str = "result") -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": call["call_id"], "output": text}


@pytest.mark.parametrize(
    "scope",
    [
        replace(_SCOPE, api_key_id="other"),
        replace(_SCOPE, access_scope=b"changed"),
        replace(_SCOPE, source_id="other"),
        replace(_SCOPE, session_id="other"),
        replace(_SCOPE, upstream_model="other"),
        replace(_SCOPE, public_model="gemini/other"),
        replace(_SCOPE, owner=replace(_OWNER, account_key="other")),
        replace(_SCOPE, owner=replace(_OWNER, provider_project_id="other")),
        replace(_SCOPE, owner=replace(_OWNER, generation=b"other")),
        replace(_SCOPE, owner=replace(_OWNER, last_refresh=datetime(2026, 1, 2))),
    ],
)
def test_wrong_scope_cannot_replay_or_overwrite_a_binding(scope: GeminiToolScope) -> None:
    history = GeminiToolHistory()
    (call,) = _issue(history)
    with pytest.raises(ClientPayloadError) as caught:
        history.prepare(scope, _request(call, _result(call), model=scope.public_model))
    assert caught.value.code == "invalid_tool_call_history"
    assert call["call_id"] not in str(caught.value) and _SIGNATURE not in str(caught.value)
    history.prepare(_SCOPE, _request(call, _result(call)))


def test_conversation_ref_separates_scope_without_assuming_route_or_cache() -> None:
    ref = _SCOPE.conversation_ref()
    assert _SCOPE.session_id not in ref and _SCOPE.source_id not in ref
    assert (
        replace(_SCOPE, owner=replace(_OWNER, account_key="replacement", generation=b"new")).conversation_ref() == ref
    )
    variants = [
        replace(_SCOPE, api_key_id="other"),
        replace(_SCOPE, access_scope=b"narrow"),
        replace(_SCOPE, source_id=gemini_source_id("other-project")),
        replace(_SCOPE, public_model="gemini/other"),
        replace(_SCOPE, upstream_model="other"),
        replace(_SCOPE, session_id="second-thread"),
    ]
    assert len({ref, *(scope.conversation_ref() for scope in variants)}) == len(variants) + 1


def test_opaque_parts_remain_detached_and_metadata_can_be_omitted() -> None:
    history = GeminiToolHistory()
    parts: list[dict[str, Any]] = [
        {"text": "intro", "thoughtSignature": "text-only"},
        _part(),
        {"text": "", "thoughtSignature": "tail"},
    ]
    turn = history.prepare(_SCOPE, _request())
    stage = history.stage(turn, _event(*parts))
    assert _SIGNATURE not in repr(stage) and _SIGNATURE not in repr(history)
    history.commit(_SCOPE, stage)
    expected = json.loads(json.dumps(parts))
    parts[1]["functionCall"]["name"] = "mutated"
    items = json.loads(json.dumps(stage.output))
    assert "text-only" not in str(items) and "tail" not in str(items)
    for item in items:
        item.pop("id", None)
        item.pop("status", None)
    call = next(item for item in items if item["type"] == "function_call")
    result = _result(call, '{"native":true}')
    for _ in range(2):
        replay = history.prepare(_SCOPE, _request(*items, result))
        assert _SIGNATURE not in repr(replay)
        assert replay.contents[1] == {"role": "model", "parts": expected}
        assert replay.contents[2] == {
            "role": "user",
            "parts": [
                {"functionResponse": {"name": "lookup", "id": "native-id", "response": {"result": result["output"]}}}
            ],
        }
        replay.contents[1].clear()


@pytest.mark.parametrize(
    "event",
    [
        {},
        _event(),
        _event(_part(), reason="MAX_TOKENS"),
        _event(_part(), reason="SAFETY"),
        _event(_part()) | {"error": {"message": _SIGNATURE}},
        {"candidates": _event(_part())["candidates"] * 2},
        _event({"text": "final"}),
        _event({"functionCall": {"name": "lookup"}}),
        _event(_part() | {"thoughtSignature": " "}),
        _event(_part() | {"thoughtSignature": False}),
        _event(_part(), _part()),
        _event(_part(" ")),
        _event(_part() | {"text": "extra"}),
        _event(_part() | {"functionCall": {"name": "not_declared"}}),
        _event(_part() | {"functionCall": {"name": "lookup", "args": "[]"}}),
        _event(_part() | {"functionCall": {"name": "lookup", "args": {"value": float("nan")}}}),
        _event(_part() | {"functionCall": {"name": "lookup", "args": {"value": "\ud800"}}}),
        _event({"text": "hidden", "thought": True}, _part()),
        _event(_part(), {"inlineData": {}}),
    ],
)
def test_bad_native_candidate_never_yields_a_callable_item(event: dict[str, Any]) -> None:
    history = GeminiToolHistory()
    with pytest.raises(GeminiProjectionError) as caught:
        history.stage(history.prepare(_SCOPE, _request()), event)
    assert _SIGNATURE not in str(caught.value)


def test_only_whole_unmodified_batches_may_be_replayed() -> None:
    history = GeminiToolHistory()
    a, b = _issue(history, _part("a"), _part("b"))
    (foreign,) = _issue(history)
    ra, rb = _result(a), _result(b)
    for items in (
        [ra],
        [a, ra],
        [a, b, ra],
        [a, b, ra, ra],
        [a, ra, b, rb],
        [b, a, ra, rb],
        [a, a, ra, ra],
        [a, foreign, ra, _result(foreign)],
        [a, b, _USER, ra, rb],
        [a, b, ra, rb, a, b, ra, rb],
        [a, b, ra, rb | {"output": [1]}],
        [a, b, ra | {"thoughtSignature": "forged"}, rb],
        [a, b, ra | {"output": "\ud800"}, rb],
        *[
            [a | {k: v}, b, ra, rb]
            for k, v in (
                ("name", "other"),
                ("arguments", "[]"),
                ("id", "other"),
                ("arguments", "{}"),
                ("status", "in_progress"),
                ("thoughtSignature", "forged"),
            )
        ],
    ):
        with pytest.raises(ClientPayloadError):
            history.prepare(_SCOPE, _request(*items))
    for override in ({"instructions": "changed"}, {"tools": []}, {"previous_response_id": "resp_wrong"}):
        with pytest.raises(ClientPayloadError):
            history.prepare(_SCOPE, _request(a, b, ra, rb, **override))
    history.prepare(_SCOPE, _request(a, b, rb, ra))


@pytest.mark.parametrize(
    "output",
    [
        None,
        {},
        0,
        ["text"],
        [{"type": "input_text"}],
        [{"type": "input_text", "text": False}],
        [{"type": "input_text", "text": "a", "extra": "private"}],
        [{"type": "output_text", "text": "a"}],
        [{"type": "input_text", "text": "a"}, {"type": "input_file", "file_id": "private"}],
        [{"type": "input_text", "text": "\ud800"}],
        pytest.param([{"type": "input_text", "text": ""}] * (gemini_tools.GEMINI_MAX_PARTS + 1), id="part-limit"),
    ],
)
def test_unsupported_tool_result_does_not_consume_history(output: Any) -> None:
    history = GeminiToolHistory()
    (call,) = _issue(history)
    with pytest.raises(ClientPayloadError) as caught:
        history.prepare(_SCOPE, _request(call, _result(call) | {"output": output}))
    assert caught.value.code == "invalid_tool_call_history"
    assert "private" not in str(caught.value)
    history.prepare(_SCOPE, _request(call, _result(call)))


def test_tool_result_parts_share_the_effective_history_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    history = GeminiToolHistory()
    (a,) = _issue(history)
    result = _result(a, " 2\nБ ")
    equivalent = result | {"output": [{"type": "input_text", "text": text} for text in (" 2", "", "\nБ ")]}
    first = history.prepare(_SCOPE, _request(a, equivalent))
    assert first.json_bytes == history.prepare(_SCOPE, _request(a, result)).json_bytes
    step = history.stage(first, _event(_part()))
    history.commit(_SCOPE, step)
    (b,) = json.loads(json.dumps(step.output))
    empty = _result(b, "")
    follow = history.prepare(_SCOPE, _request(a, result, b, empty))
    for parts in ([], [{"type": "input_text", "text": ""}] * gemini_tools.GEMINI_MAX_PARTS):
        replay = history.prepare(_SCOPE, _request(a, equivalent, b, empty | {"output": parts}))
        assert replay.json_bytes == follow.json_bytes
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(a, _result(a, "2\nБ"), b, empty))
    monkeypatch.setattr(gemini_tools, "_MAX_HISTORY_BYTES", len(first.json_bytes) - 1)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(a, equivalent))


def test_scope_tracks_current_source_and_key_policy() -> None:
    key = ApiKeyData(
        id="k",
        name="local",
        key_prefix="test",
        allowed_models=["gemini/test"],
        enforced_model=None,
        enforced_reasoning_effort=None,
        enforced_service_tier=None,
        expires_at=None,
        is_active=True,
        created_at=datetime(2026, 1, 1),
        last_used_at=None,
        source_assignment_scope_enabled=True,
        assigned_source_ids=["src", "other"],
    )

    def scope(current: ApiKeyData, generation: bytes = b"original") -> GeminiToolScope:
        return GeminiToolScope.for_key(
            current,
            owner=_OWNER,
            key_generation=generation,
            source_id="src",
            public_model="gemini/test",
            upstream_model="test",
            session_id="thread",
        )

    assert scope(key) == scope(replace(key, name="renamed"))
    assert scope(key) != scope(key, b"rotated")
    with pytest.raises(ClientPayloadError):
        scope(key, b"")
    assert scope(key) == scope(replace(key, assigned_source_ids=["other", "src"]))
    assert scope(key) != scope(replace(key, assigned_source_ids=["src"]))
    for change in (
        replace(key, source_assignment_scope_enabled=False),
        replace(key, is_active=False),
        replace(key, expires_at=datetime(2000, 1, 1)),
        replace(key, assigned_source_ids=[]),
        replace(key, account_assignment_scope_enabled=True, assigned_account_ids=[]),
        replace(key, account_assignment_scope_enabled=True, assigned_account_ids=["other"]),
        replace(key, allowed_models=["other"]),
        replace(key, enforced_model="other"),
    ):
        with pytest.raises(ClientPayloadError):
            scope(change)


def test_worker_loss_and_late_continuations_cannot_republish_old_state() -> None:
    clock = VirtualClock()
    history = GeminiToolHistory(clock=clock, ttl_seconds=4)
    old = history.prepare(_SCOPE, _request())
    with pytest.raises(ClientPayloadError):
        GeminiToolHistory().stage(old, _event(_part()))
    history.clear()
    with pytest.raises(ClientPayloadError):
        history.stage(old, _event(_part()))
    (a,) = _issue(history)
    clock.advance(2)
    continuation = history.prepare(_SCOPE, _request(a, _result(a)))
    second = history.stage(continuation, _event(_part()))
    clock.advance(2)
    with pytest.raises(ClientPayloadError):
        history.commit(_SCOPE, second)


def test_issuing_a_step_cannot_evict_its_own_prefix() -> None:
    history = GeminiToolHistory(capacity=1)
    (a,) = _issue(history)
    continuation = history.prepare(_SCOPE, _request(a, _result(a)))
    with pytest.raises(GeminiProjectionError):
        history.stage(continuation, _event(_part()))
    history.prepare(_SCOPE, _request(a, _result(a)))


def test_evict_an_unrelated_step_when_committing_a_continuation() -> None:
    history = GeminiToolHistory(capacity=2)
    (a,) = _issue(history)
    prefix = [a, _result(a)]
    next_turn = history.prepare(_SCOPE, _request(*prefix))
    stage = history.stage(next_turn, _event(_part()))
    (b,) = json.loads(json.dumps(stage.output))
    (other,) = _issue(history)
    history.commit(_SCOPE, stage)
    with pytest.raises(ClientPayloadError):
        history.commit(_SCOPE, stage)
    history.prepare(_SCOPE, _request(*prefix, b, _result(b)))
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(other, _result(other)))


def test_identical_native_batches_have_distinct_public_lineage() -> None:
    history = GeminiToolHistory()
    (a,) = _issue(history)
    (other,) = _issue(history)
    turn = history.prepare(_SCOPE, _request(a, _result(a)))
    step = history.stage(turn, _event(_part()))
    history.commit(_SCOPE, step)
    (b,) = json.loads(json.dumps(step.output))
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(other, _result(other), b, _result(b)))


def test_request_tool_controls_apply_to_the_new_step() -> None:
    history = GeminiToolHistory()
    for options in ({"parallel_tool_calls": False}, {"tool_choice": "none"}):
        with pytest.raises(GeminiProjectionError):
            history.stage(history.prepare(_SCOPE, _request(**options)), _event(_part("a"), _part("b")))
    for scope in (
        replace(_SCOPE, session_id=""),
        replace(_SCOPE, owner=replace(_OWNER, provider_project_id=None)),
        replace(_SCOPE, owner=replace(_OWNER, provider_key="cursor")),
    ):
        with pytest.raises(ClientPayloadError):
            history.prepare(scope, _request())


def test_out_of_order_settlement_does_not_extend_expiry() -> None:
    clock = VirtualClock()
    history = GeminiToolHistory(clock=clock, ttl_seconds=4)
    early = history.stage(history.prepare(_SCOPE, _request()), _event(_part()))
    clock.advance(2)
    (recent,) = _issue(history)
    history.commit(_SCOPE, early)
    (expired,) = json.loads(json.dumps(early.output))
    clock.advance(2)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(expired, _result(expired)))
    history.prepare(_SCOPE, _request(recent, _result(recent)))


def test_replay_requires_live_evidence_and_commit_is_single_use() -> None:
    clock = VirtualClock()
    history = GeminiToolHistory(clock=clock, capacity=1, ttl_seconds=4)
    stage = history.stage(history.prepare(_SCOPE, _request()), _event(_part()))
    (call,) = json.loads(json.dumps(stage.output))
    with pytest.raises(ClientPayloadError):
        history.commit(replace(_SCOPE, api_key_id="other"), stage)
    with pytest.raises(ClientPayloadError):
        history.commit(_SCOPE, stage)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(call, _result(call)))
    (a,) = _issue(history)
    (b,) = _issue(history)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(a, _result(a)))
    history.prepare(_SCOPE, _request(b, _result(b)))
    clock.advance(4)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(b, _result(b)))
    with pytest.raises(GeminiProjectionError):
        _issue(GeminiToolHistory(max_bytes=32))
