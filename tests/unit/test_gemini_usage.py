from __future__ import annotations

import json

import pytest

from app.core.types import JsonValue
from app.modules.model_sources.forwarding import (
    SourceStreamUsageParser,
    SourceUsage,
    SourceUsageHolder,
    _usage_from_responses_payload,
)
from app.modules.model_sources.gemini_usage import gemini_responses_usage

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("fields", "measured"),
    [
        ({}, None),
        ({"cachedContentTokenCount": 0}, 0),
        ({"cachedContentTokenCount": 3}, 3),
        ({"cachedContentTokenCount": 12}, 12),
        *[({"cachedContentTokenCount": v}, None) for v in (None, True, "0", 1.5, -1, 13, 2**40)],
    ],
)
def test_projection_preserves_the_final_cache_observation_in_json_and_stream(
    fields: dict[str, JsonValue], measured: int | None
) -> None:
    metadata: dict[str, JsonValue] = {"promptTokenCount": 12, "candidatesTokenCount": 3, "thoughtsTokenCount": 2}
    usage = gemini_responses_usage(metadata | fields)
    assert usage is not None
    if measured is None:
        assert "input_tokens_details" not in usage
    else:
        assert usage["input_tokens_details"] == {"cached_tokens": measured}
    assert usage["total_tokens"] == 17
    expected = SourceUsage(
        12, 5, cached_input_tokens=measured or 0, reasoning_tokens=2, cache_reported=measured is not None
    )
    assert _usage_from_responses_payload({"usage": usage}) == expected

    holder = SourceUsageHolder()
    parser = SourceStreamUsageParser(holder, response_shape="responses")
    first = gemini_responses_usage({"promptTokenCount": 12, "candidatesTokenCount": 1, "cachedContentTokenCount": 8})
    parser.feed_responses_event({"type": "response.in_progress", "response": {"usage": first}})
    assert holder.usage == SourceUsage(12, 1, cached_input_tokens=8, cache_reported=True)
    event = {"type": "response.completed", "response": {"usage": usage}}
    parser.feed(b"data: " + json.dumps(event).encode() + b"\r")
    parser.feed(b"\n\r\n")
    assert holder.usage == expected


def test_tool_prompt_counts_as_input_but_does_not_inflate_the_cache_boundary() -> None:
    metadata = {"promptTokenCount": 8, "toolUsePromptTokenCount": 2, "candidatesTokenCount": 4, "totalTokenCount": 14}
    usage = gemini_responses_usage(metadata | {"cachedContentTokenCount": 9})
    assert usage == {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}
    assert gemini_responses_usage({"promptTokenCount": 0, "candidatesTokenCount": 0, "thoughtsTokenCount": 0}) == {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "output_tokens_details": {"reasoning_tokens": 0},
    }


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        {},
        {"cachedContentTokenCount": 5},
        {"promptTokenCount": 2},
        {"candidatesTokenCount": 1},
        {"promptTokenCount": 2, "candidatesTokenCount": True},
        {"promptTokenCount": "2", "candidatesTokenCount": 1},
        {"promptTokenCount": 2, "candidatesTokenCount": 1, "thoughtsTokenCount": -1},
        {"promptTokenCount": 2, "candidatesTokenCount": 1, "toolUsePromptTokenCount": None},
        {"promptTokenCount": 2, "candidatesTokenCount": 1, "totalTokenCount": 4},
        {"promptTokenCount": 2, "candidatesTokenCount": 1, "totalTokenCount": 3.0},
        {"promptTokenCount": 2**31 - 1, "candidatesTokenCount": 0, "toolUsePromptTokenCount": 1},
        {"promptTokenCount": 0, "candidatesTokenCount": 2**31 - 1, "thoughtsTokenCount": 1},
    ],
)
def test_partial_or_inconsistent_snapshot_is_not_usage(metadata: dict[str, JsonValue] | None) -> None:
    assert gemini_responses_usage(metadata) is None
