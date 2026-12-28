import json

import pytest
from openai.types.responses import Response

from app.modules.model_sources.cursor_projection import CursorProjectionError, CursorResponsesProjector
from app.modules.model_sources.cursor_runner import CursorFunctionCall, CursorRunnerEvent, CursorUsage
from app.modules.model_sources.forwarding import SourceUsageHolder


def _decode(frames: list[bytes]) -> list[dict]:
    events = []
    for frame in frames:
        text = frame.decode("utf-8")
        data = "\n".join(line[6:] for line in text.splitlines() if line.startswith("data: "))
        events.append(json.loads(data))
    return events


def _project(events: list[CursorRunnerEvent]):
    holder = SourceUsageHolder()
    projector = CursorResponsesProjector("cursor/public-model", holder)
    frames = [frame for event in events for frame in projector.observe(event)]
    return _decode(frames), projector, holder


def test_text_lifecycle_terminal_and_usage_observations() -> None:
    events, projector, holder = _project(
        [
            CursorRunnerEvent("text", text="Hello"),
            CursorRunnerEvent("text", text=" world"),
            CursorRunnerEvent(
                "turn_ended",
                usage=CursorUsage(
                    input_tokens=11,
                    output_tokens=7,
                    cached_input_tokens=5,
                    cache_write_tokens=2,
                    reasoning_tokens=3,
                ),
            ),
            CursorRunnerEvent("done"),
        ]
    )
    kinds = [event["type"] for event in events]
    assert kinds == [
        "response.created",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert [event["sequence_number"] for event in events] == list(range(len(events)))
    terminal = events[-1]["response"]
    assert terminal["model"] == "cursor/public-model"
    assert terminal["output"][0]["content"][0]["text"] == "Hello world"
    assert terminal["usage"] == {
        "input_tokens": 11,
        "output_tokens": 7,
        "total_tokens": 18,
        "input_tokens_details": {"cached_tokens": 5, "cache_write_tokens": 2},
        "output_tokens_details": {"reasoning_tokens": 3},
    }
    Response.model_validate(terminal)
    assert projector.terminal == terminal
    assert holder.response_id == terminal["id"]
    assert holder.created_envelope is not None
    assert holder.terminal_kind == "completed"
    assert holder.usage is not None
    assert holder.usage.input_tokens == 11
    assert holder.usage.cached_input_tokens == 5
    assert holder.usage.reasoning_tokens == 3


def test_function_call_preserves_identity_and_tool_ack_is_not_an_invocation() -> None:
    call = CursorFunctionCall("call-public", "lookup", '{"key":"value"}')
    result_event = CursorRunnerEvent("tool_result_accepted")
    events, _, _ = _project(
        [
            CursorRunnerEvent("function_call", call=call),
            result_event,
            CursorRunnerEvent("text", text="finished"),
            CursorRunnerEvent("done"),
        ]
    )
    function_added = [
        event
        for event in events
        if event["type"] == "response.output_item.added" and event["item"]["type"] == "function_call"
    ]
    assert len(function_added) == 1
    assert function_added[0]["item"]["call_id"] == "call-public"
    argument_delta = next(event for event in events if event["type"] == "response.function_call_arguments.delta")
    assert argument_delta["delta"] == '{"key":"value"}'
    function_done = next(
        event
        for event in events
        if event["type"] == "response.output_item.done" and event["item"]["type"] == "function_call"
    )
    assert function_done["item"]["arguments"] == '{"key":"value"}'
    arguments_done = next(event for event in events if event["type"] == "response.function_call_arguments.done")
    assert arguments_done["arguments"] == '{"key":"value"}'
    assert arguments_done["sequence_number"] < function_done["sequence_number"]
    output = events[-1]["response"]["output"]
    assert [item["type"] for item in output] == ["function_call", "message"]
    assert all(event["type"] != "tool_result_accepted" for event in events)


def test_reasoning_closes_before_text_and_has_typed_done() -> None:
    events, _, _ = _project(
        [
            CursorRunnerEvent("thinking", text="analysis"),
            CursorRunnerEvent("thinking_completed"),
            CursorRunnerEvent("text", text="answer"),
            CursorRunnerEvent("done"),
        ]
    )
    reasoning_done = next(event for event in events if event["type"] == "response.reasoning_text.done")
    message_added = next(
        event
        for event in events
        if event["type"] == "response.output_item.added" and event["item"]["type"] == "message"
    )
    assert reasoning_done["text"] == "analysis"
    reasoning_part_done = next(
        event
        for event in events
        if event["type"] == "response.content_part.done" and event["part"]["type"] == "reasoning_text"
    )
    assert reasoning_part_done["part"]["text"] == "analysis"
    assert reasoning_done["sequence_number"] < message_added["sequence_number"]
    assert [item["type"] for item in events[-1]["response"]["output"]] == ["reasoning", "message"]


def test_token_delta_without_input_count_does_not_invent_zero_input() -> None:
    events, _, holder = _project(
        [CursorRunnerEvent("usage", usage=CursorUsage(token_delta=7)), CursorRunnerEvent("done")]
    )
    assert events[-1]["response"]["usage"] is None
    assert holder.usage is None


@pytest.mark.parametrize(
    ("output", "deltas", "expected", "reported"),
    [(None, [], 0, False), (None, [0], 0, True), (None, [3, 5], 8, True), (0, [3], 0, True), (2, [3], 2, True)],
)
def test_projection_distinguishes_output_fallback_from_provider_counts(
    output: int | None, deltas: list[int], expected: int, reported: bool
) -> None:
    events, _, holder = _project(
        [
            *(CursorRunnerEvent("usage", usage=CursorUsage(token_delta=delta)) for delta in deltas),
            CursorRunnerEvent("turn_ended", usage=CursorUsage(input_tokens=12, output_tokens=output)),
            CursorRunnerEvent("done"),
        ]
    )
    assert events[-1]["response"]["usage"]["output_tokens"] == expected
    assert holder.usage is not None and holder.usage.output_tokens == expected
    assert holder.usage.output_reported is reported
    assert holder.usage.reasoning_tokens is None


def test_checkpoint_does_not_emit_custom_protocol_data() -> None:
    events, _, _ = _project([CursorRunnerEvent("checkpoint", checkpoint=b"private", blobs={"key": b"value"})])
    assert len(events) == 1
    assert events[0]["type"] == "response.created"
    assert b"private" not in json.dumps(events).encode()


def test_output_bound_and_post_completion_event_fail_closed() -> None:
    holder = SourceUsageHolder()
    projector = CursorResponsesProjector("cursor/model", holder)
    with pytest.raises(CursorProjectionError, match="retained output"):
        projector.observe(CursorRunnerEvent("text", text="x" * (16 * 1024 * 1024 + 1)))
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    projector.observe(CursorRunnerEvent("done"))
    with pytest.raises(CursorProjectionError, match="after completion"):
        projector.observe(CursorRunnerEvent("text", text="late"))


def test_function_identity_counts_toward_retained_output_bound() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    for index in range(3):
        call = CursorFunctionCall("x" * (6 * 1024 * 1024) + str(index), "lookup", "{}")
        if index < 2:
            projector.observe(CursorRunnerEvent("function_call", call=call))
        else:
            with pytest.raises(CursorProjectionError, match="retained output"):
                projector.observe(CursorRunnerEvent("function_call", call=call))


def test_escaped_text_is_bounded_before_delta_publication() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    delta = "é" * (1024 * 1024)
    projector.observe(CursorRunnerEvent("text", text=delta))
    projector.observe(CursorRunnerEvent("text", text=delta))
    with pytest.raises(CursorProjectionError, match="retained output"):
        projector.observe(CursorRunnerEvent("text", text=delta))
    terminal_events = _decode(projector.observe(CursorRunnerEvent("done")))
    assert terminal_events[-1]["type"] == "response.completed"
    text = terminal_events[-1]["response"]["output"][0]["content"][0]["text"]
    assert text == delta + delta
    Response.model_validate(terminal_events[-1]["response"])


def test_holder_usage_comes_from_bounded_parser() -> None:
    _, _, holder = _project(
        [
            CursorRunnerEvent(
                "turn_ended",
                usage=CursorUsage(input_tokens=1, output_tokens=1, cached_input_tokens=5),
            ),
            CursorRunnerEvent("done"),
        ]
    )
    assert holder.usage is not None
    assert holder.usage.cached_input_tokens == 1
    assert not holder.usage.cache_reported

    _, _, holder = _project(
        [
            CursorRunnerEvent("turn_ended", usage=CursorUsage(input_tokens=2**63 - 1, output_tokens=1)),
            CursorRunnerEvent("done"),
        ]
    )
    assert holder.usage is None


def test_rejected_function_does_not_drop_previous_message_lifecycle() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    projector.observe(CursorRunnerEvent("text", text="hello"))
    call = CursorFunctionCall("call", "lookup", "x" * (16 * 1024 * 1024))
    with pytest.raises(CursorProjectionError, match="retained output"):
        projector.observe(CursorRunnerEvent("function_call", call=call))
    events = _decode(projector.observe(CursorRunnerEvent("done")))
    kinds = [event["type"] for event in events]
    assert "response.output_text.done" in kinds
    assert "response.content_part.done" in kinds
    assert "response.output_item.done" in kinds
    terminal = events[-1]["response"]
    assert terminal["output"][0]["content"][0]["text"] == "hello"
    Response.model_validate(terminal)


def test_rejected_transition_does_not_open_or_close_items_partially() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    projector.observe(CursorRunnerEvent("thinking", text="analysis"))
    with pytest.raises(CursorProjectionError, match="retained output"):
        projector.observe(CursorRunnerEvent("text", text="x" * (16 * 1024 * 1024)))
    events = _decode(projector.observe(CursorRunnerEvent("done")))
    terminal = events[-1]["response"]
    assert [item["type"] for item in terminal["output"]] == ["reasoning"]
    assert any(event["type"] == "response.content_part.done" for event in events)
    assert not any(
        event["type"] == "response.output_item.added" and event["item"]["type"] == "message" for event in events
    )
    Response.model_validate(terminal)


def test_delta_fragment_limit_keeps_accepted_item_finishable() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    for _ in range(4096):
        projector.observe(CursorRunnerEvent("text", text="x"))
    with pytest.raises(CursorProjectionError, match="fragment limit"):
        projector.observe(CursorRunnerEvent("text", text="x"))
    events = _decode(projector.observe(CursorRunnerEvent("done")))
    assert events[-1]["response"]["output"][0]["content"][0]["text"] == "x" * 4096


def test_public_model_identifier_is_bounded_before_created() -> None:
    with pytest.raises(CursorProjectionError, match="model identifier"):
        CursorResponsesProjector("x" * 1025, SourceUsageHolder())


def test_missing_and_explicit_zero_cache_reporting_are_distinct() -> None:
    _, _, holder = _project(
        [
            CursorRunnerEvent("turn_ended", usage=CursorUsage(input_tokens=12, output_tokens=4)),
            CursorRunnerEvent("done"),
        ]
    )
    assert holder.usage is not None and not holder.usage.cache_reported

    events, _, holder = _project(
        [
            CursorRunnerEvent("turn_ended", usage=CursorUsage(input_tokens=12, output_tokens=4, cached_input_tokens=0)),
            CursorRunnerEvent("done"),
        ]
    )
    assert holder.usage is not None and holder.usage.cache_reported
    Response.model_validate(events[-1]["response"])


def test_item_limit_rejection_preserves_previous_message_close() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    for index in range(1023):
        projector.observe(CursorRunnerEvent("function_call", call=CursorFunctionCall(f"call-{index}", "lookup", "{}")))
    projector.observe(CursorRunnerEvent("text", text="last"))
    with pytest.raises(CursorProjectionError, match="item limit"):
        projector.observe(CursorRunnerEvent("function_call", call=CursorFunctionCall("overflow", "lookup", "{}")))
    events = _decode(projector.observe(CursorRunnerEvent("done")))
    assert any(event["type"] == "response.output_text.done" for event in events)
    assert len(events[-1]["response"]["output"]) == 1024


def test_rejected_first_event_does_not_consume_response_created() -> None:
    projector = CursorResponsesProjector("cursor/model", SourceUsageHolder())
    call = CursorFunctionCall("call", "lookup", "x" * (16 * 1024 * 1024))
    with pytest.raises(CursorProjectionError, match="retained output"):
        projector.observe(CursorRunnerEvent("function_call", call=call))
    events = _decode(projector.observe(CursorRunnerEvent("done")))
    assert [event["type"] for event in events] == ["response.created", "response.completed"]
    Response.model_validate(events[-1]["response"])
