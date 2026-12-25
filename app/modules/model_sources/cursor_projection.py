"""Bounded Responses projection for Cursor Agent v1 runner events."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Literal
from uuid import uuid4

from app.core.clock import REAL_CLOCK, Clock
from app.core.types import JsonValue
from app.core.utils.sse import format_sse_event
from app.modules.model_sources.cursor_runner import CursorRunnerEvent, CursorUsage
from app.modules.model_sources.forwarding import SourceStreamUsageParser, SourceUsageHolder

_MAX_OUTPUT_BYTES = 16 * 1024 * 1024 - 64 * 1024
_MAX_ITEM_BYTES = 16 * 1024 * 1024 - 64 * 1024
_MAX_OUTPUT_ITEMS = 1024
_MAX_DELTA_PARTS = 4096
_MAX_PUBLIC_MODEL_BYTES = 1024
_MAX_EVENT_BYTES = 16 * 1024 * 1024


class CursorProjectionError(ValueError):
    pass


@dataclass(slots=True)
class _OpenItem:
    kind: Literal["message", "reasoning"]
    item_id: str
    output_index: int
    base_bytes: int
    parts: list[str] = field(default_factory=list)
    escaped_bytes: int = 0


class CursorResponsesProjector:
    def __init__(self, public_model: str, usage_holder: SourceUsageHolder, *, clock: Clock = REAL_CLOCK) -> None:
        if not public_model.strip():
            raise ValueError("Cursor public model is required")
        if len(public_model.encode("utf-8")) > _MAX_PUBLIC_MODEL_BYTES:
            raise CursorProjectionError("Cursor public model identifier exceeds its bound")
        self._model = public_model
        self._holder = usage_holder
        self._usage_parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
        self._response_id = f"resp_{uuid4().hex}"
        self._created_at = int(clock.time())
        self._sequence = 0
        self._started = False
        self._done = False
        self._active: _OpenItem | None = None
        self._output: list[JsonValue] = []
        self._retained_bytes = 0
        self._latest_usage: CursorUsage | None = None
        self._token_delta = 0
        self._terminal: dict[str, JsonValue] | None = None

    @property
    def terminal(self) -> dict[str, JsonValue] | None:
        return self._terminal

    def observe(self, event: CursorRunnerEvent) -> list[bytes]:
        if self._done:
            raise CursorProjectionError("Cursor Responses projection received an event after completion")
        self._validate_event(event)
        frames = self._start() if not self._started else []
        kind = event.kind
        if kind == "text":
            frames.extend(self._text(event.text or ""))
        elif kind == "thinking":
            frames.extend(self._thinking(event.text or ""))
        elif kind == "thinking_completed":
            frames.extend(self._close_active(expected="reasoning"))
        elif kind == "function_call":
            if event.call is None:
                raise CursorProjectionError("Cursor function-call event is missing its call")
            frames.extend(self._function_call(event.call.call_id, event.call.name, event.call.arguments_json))
        elif kind == "turn_ended":
            self._latest_usage = event.usage
            frames.extend(self._close_active())
        elif kind == "usage":
            if event.usage is not None and event.usage.token_delta is not None:
                self._token_delta += event.usage.token_delta
        elif kind == "done":
            frames.extend(self._complete())
        elif kind not in ("checkpoint", "tool_result_accepted"):
            raise CursorProjectionError("Cursor runner event is unsupported")
        return frames

    def _validate_event(self, event: CursorRunnerEvent) -> None:
        kind = event.kind
        if kind in ("text", "thinking"):
            if not event.text:
                return
            target = "message" if kind == "text" else "reasoning"
            if self._active is None or self._active.kind != target:
                self._validate_transition(target, event.text or "")
            return
        if kind == "function_call":
            if event.call is None or not event.call.call_id or not event.call.name:
                raise CursorProjectionError("Cursor function-call identity is incomplete")
            completed: dict[str, JsonValue] = {
                "id": "fc_" + "0" * 32,
                "type": "function_call",
                "status": "completed",
                "call_id": event.call.call_id,
                "name": event.call.name,
                "arguments": event.call.arguments_json,
            }
            self._validate_transition_item(self._json_size(completed))
            return
        allowed = {
            "thinking_completed",
            "turn_ended",
            "usage",
            "done",
            "checkpoint",
            "tool_result_accepted",
        }
        if kind not in allowed:
            raise CursorProjectionError("Cursor runner event is unsupported")

    def _start(self) -> list[bytes]:
        self._started = True
        response = self._response_envelope(status="in_progress", output=[], usage=None)
        return [self._event({"type": "response.created", "response": response})]

    def _response_envelope(
        self, *, status: str, output: list[JsonValue], usage: dict[str, JsonValue] | None
    ) -> dict[str, JsonValue]:
        return {
            "id": self._response_id,
            "object": "response",
            "created_at": self._created_at,
            "status": status,
            "model": self._model,
            "output": output,
            "parallel_tool_calls": True,
            "tools": [],
            "tool_choice": "auto",
            "usage": usage,
            "error": None,
        }

    def _text(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        if self._active is None or self._active.kind != "message":
            self._validate_transition("message", delta)
        active, frames = self._open_item("message")
        self._append_text(active, delta)
        frames.append(
            self._event(
                {
                    "type": "response.output_text.delta",
                    "item_id": active.item_id,
                    "output_index": active.output_index,
                    "content_index": 0,
                    "delta": delta,
                }
            )
        )
        return frames

    def _thinking(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        if self._active is None or self._active.kind != "reasoning":
            self._validate_transition("reasoning", delta)
        active, frames = self._open_item("reasoning")
        self._append_text(active, delta)
        frames.append(
            self._event(
                {
                    "type": "response.reasoning_text.delta",
                    "item_id": active.item_id,
                    "output_index": active.output_index,
                    "content_index": 0,
                    "delta": delta,
                }
            )
        )
        return frames

    def _open_item(self, kind: Literal["message", "reasoning"]) -> tuple[_OpenItem, list[bytes]]:
        if self._active is not None and self._active.kind == kind:
            return self._active, []
        frames = self._close_active()
        if len(self._output) >= _MAX_OUTPUT_ITEMS:
            raise CursorProjectionError("Cursor Responses output item limit is exhausted")
        item_id = f"{'msg' if kind == 'message' else 'rs'}_{uuid4().hex}"
        base_bytes = self._json_size(self._completed_item(kind, item_id, ""))
        self._validate_item_size(base_bytes)
        self._active = _OpenItem(kind, item_id, len(self._output), base_bytes)
        frames.extend(self._open_frames(self._active))
        return self._active, frames

    def _open_frames(self, active: _OpenItem) -> list[bytes]:
        if active.kind == "message":
            item: dict[str, JsonValue] = {
                "id": active.item_id,
                "type": "message",
                "status": "in_progress",
                "role": "assistant",
                "content": [],
            }
            part: dict[str, JsonValue] = {"type": "output_text", "text": "", "annotations": []}
        else:
            item = {
                "id": active.item_id,
                "type": "reasoning",
                "status": "in_progress",
                "summary": [],
                "content": [],
            }
            part = {"type": "reasoning_text", "text": ""}
        return [
            self._event(
                {
                    "type": "response.output_item.added",
                    "output_index": active.output_index,
                    "item": item,
                }
            ),
            self._event(
                {
                    "type": "response.content_part.added",
                    "item_id": active.item_id,
                    "output_index": active.output_index,
                    "content_index": 0,
                    "part": part,
                }
            ),
        ]

    def _function_call(self, call_id: str, name: str, arguments: str) -> list[bytes]:
        if not call_id or not name:
            raise CursorProjectionError("Cursor function-call identity is incomplete")
        item_id = f"fc_{uuid4().hex}"
        opened: dict[str, JsonValue] = {
            "id": item_id,
            "type": "function_call",
            "status": "in_progress",
            "call_id": call_id,
            "name": name,
            "arguments": "",
        }
        completed = {**opened, "status": "completed", "arguments": arguments}
        item_bytes = self._json_size(completed)
        self._validate_transition_item(item_bytes)
        frames = self._close_active()
        if len(self._output) >= _MAX_OUTPUT_ITEMS:
            raise CursorProjectionError("Cursor Responses output item limit is exhausted")
        output_index = len(self._output)
        self._validate_item_size(item_bytes)
        self._retained_bytes += item_bytes
        frames.append(self._event({"type": "response.output_item.added", "output_index": output_index, "item": opened}))
        frames.append(
            self._event(
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": item_id,
                    "output_index": output_index,
                    "delta": arguments,
                }
            )
        )
        frames.append(
            self._event(
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": item_id,
                    "output_index": output_index,
                    "arguments": arguments,
                }
            )
        )
        self._output.append(completed)
        frames.append(
            self._event({"type": "response.output_item.done", "output_index": output_index, "item": completed})
        )
        return frames

    def _append_text(self, active: _OpenItem, delta: str) -> None:
        if len(active.parts) >= _MAX_DELTA_PARTS:
            raise CursorProjectionError("Cursor Responses delta fragment limit is exhausted")
        escaped = self._escaped_size(delta)
        self._validate_item_size(active.base_bytes + active.escaped_bytes + escaped)
        active.parts.append(delta)
        active.escaped_bytes += escaped

    def _close_active(self, *, expected: Literal["message", "reasoning"] | None = None) -> list[bytes]:
        active = self._active
        if active is None or (expected is not None and active.kind != expected):
            return []
        text = "".join(active.parts)
        item = self._completed_item(active.kind, active.item_id, text)
        item_bytes = active.base_bytes + active.escaped_bytes
        self._validate_item_size(item_bytes)
        if active.kind == "message":
            frames = [
                self._event(
                    {
                        "type": "response.output_text.done",
                        "item_id": active.item_id,
                        "output_index": active.output_index,
                        "content_index": 0,
                        "text": text,
                    }
                )
            ]
            part: dict[str, JsonValue] = {"type": "output_text", "text": text, "annotations": []}
        else:
            frames = [
                self._event(
                    {
                        "type": "response.reasoning_text.done",
                        "item_id": active.item_id,
                        "output_index": active.output_index,
                        "content_index": 0,
                        "text": text,
                    }
                )
            ]
            part = {"type": "reasoning_text", "text": text}
        frames.extend(
            [
                self._event(
                    {
                        "type": "response.content_part.done",
                        "item_id": active.item_id,
                        "output_index": active.output_index,
                        "content_index": 0,
                        "part": part,
                    }
                ),
                self._event(
                    {"type": "response.output_item.done", "output_index": active.output_index, "item": item}
                ),
            ]
        )
        self._retained_bytes += item_bytes
        self._output.append(item)
        self._active = None
        return frames

    def _completed_item(
        self, kind: Literal["message", "reasoning"], item_id: str, text: str
    ) -> dict[str, JsonValue]:
        if kind == "message":
            return {
                "id": item_id,
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        return {
            "id": item_id,
            "type": "reasoning",
            "status": "completed",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": text}],
        }

    def _complete(self) -> list[bytes]:
        frames = self._close_active()
        response = self._response_envelope(status="completed", output=self._output, usage=self._response_usage())
        frames.append(self._event({"type": "response.completed", "response": response}))
        if self._holder.usage is not None:
            cache_reported = self._latest_usage is not None and self._latest_usage.cached_input_tokens is not None
            self._holder.usage = replace(
                self._holder.usage,
                cache_reported=cache_reported and self._holder.usage.cache_reported,
            )
        self._terminal = response
        self._done = True
        return frames

    def _response_usage(self) -> dict[str, JsonValue] | None:
        latest = self._latest_usage
        if latest is None and self._token_delta == 0:
            return None
        input_tokens = latest.input_tokens if latest is not None and latest.input_tokens is not None else 0
        output_tokens = (
            latest.output_tokens
            if latest is not None and latest.output_tokens is not None
            else self._token_delta
        )
        cached = latest.cached_input_tokens if latest is not None and latest.cached_input_tokens is not None else 0
        cache_write = latest.cache_write_tokens if latest is not None and latest.cache_write_tokens is not None else 0
        reasoning = latest.reasoning_tokens if latest is not None and latest.reasoning_tokens is not None else 0
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": cache_write},
            "output_tokens_details": {"reasoning_tokens": reasoning},
        }

    def _validate_transition(self, kind: Literal["message", "reasoning"], delta: str) -> None:
        item_id = ("msg_" if kind == "message" else "rs_") + "0" * 32
        item_bytes = self._json_size(self._completed_item(kind, item_id, "")) + self._escaped_size(delta)
        self._validate_transition_item(item_bytes)

    def _validate_transition_item(self, item_bytes: int) -> None:
        active_bytes = 0
        output_count = len(self._output) + 1
        if self._active is not None:
            active_bytes = self._active.base_bytes + self._active.escaped_bytes
            output_count += 1
        if output_count > _MAX_OUTPUT_ITEMS:
            raise CursorProjectionError("Cursor Responses output item limit is exhausted")
        output_bytes = self._retained_bytes + active_bytes + item_bytes + 2 + max(0, output_count - 1)
        if item_bytes > _MAX_ITEM_BYTES or output_bytes > _MAX_OUTPUT_BYTES:
            raise CursorProjectionError("Cursor Responses retained output exceeds its bound")

    def _validate_item_size(self, item_bytes: int) -> None:
        output_count = len(self._output) + 1
        output_bytes = self._retained_bytes + item_bytes + 2 + max(0, output_count - 1)
        if item_bytes > _MAX_ITEM_BYTES or output_bytes > _MAX_OUTPUT_BYTES:
            raise CursorProjectionError("Cursor Responses retained output exceeds its bound")

    @staticmethod
    def _json_size(value: JsonValue) -> int:
        try:
            return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise CursorProjectionError("Cursor Responses output cannot be encoded") from None

    @staticmethod
    def _escaped_size(text: str) -> int:
        return CursorResponsesProjector._json_size(text) - 2

    def _event(self, payload: dict[str, JsonValue]) -> bytes:
        numbered = {**payload, "sequence_number": self._sequence}
        self._sequence += 1
        try:
            frame = format_sse_event(numbered).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise CursorProjectionError("Cursor Responses event cannot be encoded") from None
        if len(frame) > _MAX_EVENT_BYTES:
            raise CursorProjectionError("Cursor Responses event exceeds its bound")
        self._usage_parser.feed(frame)
        return frame
