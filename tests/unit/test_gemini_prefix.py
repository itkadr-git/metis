from __future__ import annotations

import logging

import pytest

from app.core.types import JsonObject, JsonValue
from app.modules.model_sources.forwarding import SourceUsage
from app.modules.proxy.gemini_prefix import GeminiPrefixIndex, GeminiPrefixObservation
from tests.simulation.virtual_time import VirtualClock

pytestmark = pytest.mark.unit
_LOG = "app.modules.proxy.gemini_prefix"


def _body(*, text: str = "private", instruction: str = "answer", reverse: bool = False) -> JsonObject:
    declarations: list[JsonValue] = [{"name": "first_tool"}, {"name": "second_tool"}]
    if reverse:
        declarations.reverse()
    return {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "systemInstruction": {"parts": [{"text": instruction}]},
        "tools": [{"functionDeclarations": declarations}],
    }


def _complete(observation: GeminiPrefixObservation) -> None:
    observation.completed = True
    observation.commit(SourceUsage(100, 4, cached_input_tokens=0, cache_reported=True))


def _labels(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [" ".join(record.getMessage().split()[1:3]) for record in caplog.records if record.name == _LOG]


def test_scope_and_expiry_prevent_late_completions_overwriting_evidence(caplog):
    caplog.set_level(logging.INFO, logger=_LOG)
    index = GeminiPrefixIndex(capacity=2, ttl_seconds=5)
    clock = VirtualClock()

    def stage(key="client", **kwargs):
        return index.stage(_body(**kwargs), key=key, clock=clock)

    first = stage(reverse=True)
    _complete(stage())
    _complete(first)
    interrupted = stage(reverse=True)
    interrupted.commit(None)
    late = stage(text="other")
    _complete(stage(reverse=True))
    _complete(late)
    _complete(stage(reverse=True))
    _complete(stage("second"))
    evicted = stage(reverse=True)
    _complete(stage("third"))
    _complete(evicted)
    _complete(stage())
    clock.advance(4)
    expired = stage(reverse=True)
    clock.advance(1)
    _complete(expired)
    _complete(stage())
    assert _labels(caplog) == [
        "history=first schema=first",
        "history=overlap schema=reordered",
        "history=overlap schema=unchanged",
        "history=first schema=first",
        "history=first schema=first",
        "history=first schema=first",
        "history=first schema=first",
    ]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_short_append_requires_the_entire_previous_history(caplog, count):
    caplog.set_level(logging.INFO, logger=_LOG)
    index = GeminiPrefixIndex()
    clock = VirtualClock()
    items: list[JsonValue] = [{"role": "user", "parts": [{"text": str(i)}]} for i in range(count + 1)]
    boundary: JsonValue = {"role": "user", "parts": [{"text": "x" * (1024 * 1024 + 1)}]}
    cases: tuple[tuple[str, list[JsonValue], list[JsonValue], str], ...] = (
        ("complete", items[:-1], items, "overlap"),
        ("trimmed", [items[-1], *items[:-1]], items, "reset"),
        ("previous-tail", [boundary, *items[:-1]], items, "reset"),
        ("current-tail", items[:-1], [boundary, *items], "reset"),
        ("both-tails", [boundary, *items[:-1]], [boundary, *items], "reset"),
    )
    for key, before, after, expected in cases:
        _complete(index.stage({"contents": before}, key=key, clock=clock))
        _complete(index.stage({"contents": after}, key=key, clock=clock))
        assert _labels(caplog)[-2:] == ["history=first schema=first", f"history={expected} schema=unchanged"]
    assert all("cached_tokens=0" in line for line in caplog.messages)


def test_unavailable_window_and_effective_instructions_do_not_invent_overlap(caplog):
    caplog.set_level(logging.INFO, logger=_LOG)
    index = GeminiPrefixIndex()
    clock = VirtualClock()
    for body in (
        _body(instruction="a" * 1024 + "x"),
        _body(instruction="a" * 1024 + "y"),
        _body(text="x" * (1024 * 1024 + 1)),
        _body(),
        _body(),
    ):
        pending = index.stage(body, key="client", clock=clock)
        assert "private" not in repr(pending) and "client" not in repr(pending)
        pending.completed = True
        pending.commit(None)
    assert _labels(caplog) == [
        "history=first schema=first",
        "history=reset schema=unchanged",
        "history=unknown schema=unchanged",
        "history=unknown schema=unchanged",
        "history=overlap schema=unchanged",
    ]
    assert all("input_tokens=unknown cached_tokens=unknown" in line for line in caplog.messages)
