"""Bounded observations of the effective Gemini request, independent of signed replay."""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from dataclasses import dataclass

from app.core.clock import Clock
from app.core.types import JsonObject, JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.model_sources.forwarding import SourceUsage
from app.modules.model_sources.tool_fingerprints import ToolFingerprints
from app.modules.proxy.thread_anchors import ThreadWindow, build_thread_window, thread_anchor_domain

logger = logging.getLogger(__name__)


def _declarations(body: JsonObject) -> list[JsonValue]:
    groups = body.get("tools")
    if not isinstance(groups, list) or not groups or not is_json_mapping(groups[0]):
        return []
    declarations = groups[0].get("functionDeclarations")
    return declarations if isinstance(declarations, list) else []


@dataclass(frozen=True, slots=True, repr=False)
class _Baseline:
    history: ThreadWindow | None
    complete_history: bool
    tools: ToolFingerprints
    expires: float


@dataclass(slots=True, repr=False)
class GeminiPrefixObservation:
    index: GeminiPrefixIndex
    key: str
    clock: Clock
    previous: _Baseline | None
    current: _Baseline
    completed: bool = False

    def commit(self, usage: SourceUsage | None) -> None:
        if not self.completed or not self.index.publish(self):
            return
        previous = self.previous
        window = self.current.history
        if window is None:
            history = "unknown"
        elif previous is None:
            history = "first"
        elif previous.history is None:
            history = "unknown"
        else:
            full_prefix = (
                previous.complete_history
                and self.current.complete_history
                and window.digests.startswith(previous.history.digests)
            )
            history = "overlap" if full_prefix or window.continues(previous.history) else "reset"
        cached = usage.measured_cached_input_tokens if usage else None
        logger.info(
            "gemini_prefix history=%s schema=%s input_tokens=%s cached_tokens=%s",
            history,
            self.current.tools.change_from(previous.tools if previous else None),
            usage.input_tokens if usage else "unknown",
            cached if cached is not None else "unknown",
        )


class GeminiPrefixIndex:
    def __init__(self, *, capacity: int = 2048, ttl_seconds: int = 1800) -> None:
        if capacity <= 0 or ttl_seconds <= 0:
            raise ValueError("Gemini observations require positive bounds")
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._entries: OrderedDict[str, _Baseline] = OrderedDict()

    def clear(self) -> None:
        self._entries.clear()

    def stage(self, body: JsonObject, *, key: str, clock: Clock) -> GeminiPrefixObservation:
        now = clock.monotonic()
        previous = self._entries.get(key)
        if previous is not None and previous.expires <= now:
            del self._entries[key]
            previous = None
        instructions = json.dumps(body.get("systemInstruction"), ensure_ascii=False, separators=(",", ":"))
        domain = thread_anchor_domain(
            owner_row_id=key, model_class="metis:gemini:history:v1", instructions=instructions
        )
        contents = body.get("contents")
        window = build_thread_window(contents, domain=domain)
        complete_history = window is not None and isinstance(contents, list) and window.item_count == len(contents)
        tools = ToolFingerprints.capture(_declarations(body), previous.tools if previous else None)
        current = _Baseline(window, complete_history, tools, now + self._ttl_seconds)
        return GeminiPrefixObservation(self, key, clock, previous, current)

    def publish(self, observation: GeminiPrefixObservation) -> bool:
        previous = observation.previous
        now = observation.clock.monotonic()
        if (
            self._entries.get(observation.key) is not previous
            or now >= observation.current.expires
            or (previous is not None and now >= previous.expires)
        ):
            return False
        self._entries[observation.key] = observation.current
        self._entries.move_to_end(observation.key)
        if len(self._entries) > self._capacity:
            self._entries.popitem(last=False)
        return True


GEMINI_PREFIXES = GeminiPrefixIndex()
