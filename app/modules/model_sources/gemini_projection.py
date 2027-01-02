"""Responses encoding shared by Gemini API and web text exchanges."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from app.core.clock import REAL_CLOCK, Clock
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import validate_passthrough_depth
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import format_sse_event
from app.modules.account_providers.serving import ServingFailureKind
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_FAILED,
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceStreamUsageParser,
    SourceTerminalFailure,
    SourceUsage,
    SourceUsageHolder,
    _usage_from_responses_payload,
)
from app.modules.model_sources.gemini_images import GeminiImageResult, InspectGeminiRaster
from app.modules.model_sources.gemini_tools import (
    GEMINI_MAX_PARTS,
    GeminiProjectionError,
    GeminiToolHistory,
    GeminiToolStep,
    GeminiToolTurn,
    gemini_message,
)
from app.modules.model_sources.gemini_usage import gemini_responses_usage

_MAX_BYTES = 4 * 1024 * 1024
_MAX_EVENT_BYTES = 16 * 1024 * 1024
_INVALID = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_INVALID, "Gemini returned an invalid response.")
_TRUNCATED = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_STREAM_TRUNCATED, "Gemini closed before completion.")
_FAILED = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_FAILED, "Gemini could not complete the request.")


@dataclass(frozen=True, slots=True)
class GeminiPressure(SourceTerminalFailure):
    kind: ServingFailureKind


_LIMITED = GeminiPressure(429, "gemini_rate_limited", "Gemini reported a rate limit.", ServingFailureKind.RATE_LIMITED)
_QUOTA = GeminiPressure(
    429, "gemini_quota_exhausted", "Gemini reported a quota limit.", ServingFailureKind.QUOTA_EXHAUSTED
)
_SERVER = GeminiPressure(_FAILED.status_code, _FAILED.code, _FAILED.message, ServingFailureKind.TRANSIENT)
_REJECTIONS = {
    401: SourceTerminalFailure(502, "gemini_grant_rejected", "Gemini rejected the account authorization."),
    403: SourceTerminalFailure(403, "gemini_project_denied", "Gemini denied access for the selected project."),
    404: SourceTerminalFailure(404, "gemini_model_unavailable", "The selected Gemini model is unavailable."),
    429: _LIMITED,
}


def _quota_exhausted(error: JsonValue) -> bool:
    if not is_json_mapping(error) or type(error.get("code")) is not int or error.get("code") != 429:
        return False
    details = error.get("details")
    if not isinstance(details, list):
        return False
    for detail in details:
        if not is_json_mapping(detail):
            continue
        kind = detail.get("@type")
        if kind == "type.googleapis.com/google.rpc.ErrorInfo" and detail.get("reason") == "QUOTA_EXCEEDED":
            return True
        if kind == "type.googleapis.com/google.rpc.QuotaFailure":
            violations = detail.get("violations")
            if isinstance(violations, list) and any(is_json_mapping(v) and v for v in violations):
                return True
    return False


def gemini_rejection(status: int, error: JsonValue = None) -> SourceTerminalFailure:
    if status == 429 and _quota_exhausted(error):
        return _QUOTA
    if 500 <= status < 600:
        return _SERVER
    return _REJECTIONS.get(status, _FAILED)


type _Event = dict[str, JsonValue]
type SettleGeminiUsage = Callable[[SourceUsage | None, Decimal | None], Awaitable[SourceTerminalFailure | None]]


@dataclass(frozen=True, slots=True, repr=False)
class _FinalBatch:
    terminal: _Event
    step: GeminiToolStep | None
    events: list[_Event]
    frames: list[bytes]


def _error(failure: SourceTerminalFailure) -> _Event:
    return {"code": failure.code, "message": failure.message, "type": "upstream_error"}


def _open_text(item_id: str, index: int) -> list[_Event]:
    item = {**gemini_message("", item_id), "status": "in_progress", "content": []}
    return [
        {"type": "response.output_item.added", "output_index": index, "item": item},
        {
            "type": "response.content_part.added",
            "item_id": item_id,
            "output_index": index,
            "content_index": 0,
            "part": {"type": "output_text", "text": "", "annotations": []},
        },
    ]


def _item_events(item: _Event, index: int, *, text_open: bool) -> list[_Event]:
    item_id = item["id"]
    assert isinstance(item_id, str)
    position = {"item_id": item_id, "output_index": index}
    events: list[_Event] = []
    if item["type"] == "function_call":
        opened = {**item, "arguments": "", "status": "in_progress"}
        events.extend(
            [
                {"type": "response.output_item.added", "output_index": index, "item": opened},
                {"type": "response.function_call_arguments.delta", **position, "delta": item["arguments"]},
                {"type": "response.function_call_arguments.done", **position, "arguments": item["arguments"]},
            ]
        )
    else:
        content = item["content"]
        if not isinstance(content, list) or len(content) != 1 or not is_json_mapping(part := content[0]):
            raise GeminiProjectionError()
        if not text_open:
            events.extend(_open_text(item_id, index))
            events.append({"type": "response.output_text.delta", **position, "content_index": 0, "delta": part["text"]})
        events.extend(
            [
                {"type": "response.output_text.done", **position, "content_index": 0, "text": part["text"]},
                {"type": "response.content_part.done", **position, "content_index": 0, "part": part},
            ]
        )
    events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    return events


def _candidate(data: Mapping[str, JsonValue]) -> Mapping[str, JsonValue] | None:
    candidates = data.get("candidates", [])
    if not isinstance(candidates, list) or len(candidates) > 1:
        raise GeminiProjectionError()
    if not candidates:
        if "usageMetadata" not in data and "promptFeedback" not in data:
            raise GeminiProjectionError()
        return None
    candidate = candidates[0]
    if not is_json_mapping(candidate) or "error" in candidate:
        raise GeminiProjectionError()
    index = candidate.get("index", 0)
    if type(index) is not int or index != 0:
        raise GeminiProjectionError()
    return candidate


def _blocked(data: Mapping[str, JsonValue]) -> bool:
    ratings = data.get("safetyRatings", [])
    if not isinstance(ratings, list) or not all(is_json_mapping(rating) for rating in ratings):
        raise GeminiProjectionError()
    return bool(data.get("blockReason")) or any(is_json_mapping(r) and r.get("blocked") for r in ratings)


class _GeminiResponseWriter:
    def __init__(
        self,
        public_model: str,
        usage_holder: SourceUsageHolder,
        *,
        clock: Clock = REAL_CLOCK,
        parallel: bool = False,
        tool_choice: JsonValue = "none",
    ) -> None:
        self._public_model = public_model
        self._parallel = parallel
        self._tool_choice = tool_choice
        self._holder = usage_holder
        self._parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
        self._response_id = f"resp_{uuid4().hex}"
        self._created_at = int(clock.time())
        self._message_id = f"msg_{uuid4().hex}"
        self._sequence = 0
        self._text: list[str] = []
        self._usage: _Event | None = None
        self._terminal: _Event | None = None

    def _response(self, status: str, output: list[_Event], failure: SourceTerminalFailure | None = None) -> _Event:
        return {
            "id": self._response_id,
            "object": "response",
            "created_at": self._created_at,
            "model": self._public_model,
            "status": status,
            "output": [*output],
            "parallel_tool_calls": self._parallel,
            "tools": [],
            "tool_choice": self._tool_choice,
            "usage": None if status == "in_progress" else self._usage,
            "error": _error(failure) if failure else None,
            "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        }

    def _encode(self, events: list[_Event]) -> list[bytes]:
        if not self._sequence:
            events.insert(0, {"type": "response.created", "response": self._response("in_progress", [])})
        frames = []
        for number, event in enumerate(events, self._sequence):
            event["sequence_number"] = number
            frame = format_sse_event(event).encode()
            if len(frame) > _MAX_EVENT_BYTES:
                raise GeminiProjectionError()
            frames.append(frame)
        return frames

    def _observe(self, events: list[_Event]) -> None:
        for event in events:
            self._parser.feed_responses_event(event)
        self._sequence += len(events)

    def _emit(self, events: list[_Event]) -> list[bytes]:
        frames = self._encode(events)
        self._observe(events)
        return frames

    def fail(self, failure: SourceTerminalFailure) -> list[bytes]:
        if self._terminal is not None:
            return []
        self._terminal = self._response("failed", [], failure)
        self._holder.terminal_failure = failure
        self._text.clear()
        return self._emit([{"type": "response.failed", "response": self._terminal}])

    def _append_text(self, text: str, events: list[_Event]) -> None:
        if not self._text:
            events.extend(_open_text(self._message_id, 0))
        self._text.append(text)
        events.append(
            {
                "type": "response.output_text.delta",
                "item_id": self._message_id,
                "output_index": 0,
                "content_index": 0,
                "delta": text,
            }
        )

    def completion(self) -> SourceResponsesCompletion:
        failure = self._holder.terminal_failure
        if failure is not None or self._terminal is None:
            failure = failure or _TRUNCATED
            raise ModelSourceForwardingError(
                status_code=failure.status_code, payload={"error": _error(failure)}, upstream_status_code=200
            )
        return SourceResponsesCompletion(
            payload=deepcopy(self._terminal),
            usage=self._holder.usage,
            timings=self._holder.timings,
            upstream_status_code=200,
        )


class GeminiTextProjector(_GeminiResponseWriter):
    """Keep the success terminal separate until the last delivery guard has passed."""

    async def _deliver(self, events: list[_Event], write: Callable[[bytes], Awaitable[None]]) -> None:
        frames = self._encode(events)
        for frame, event in zip(frames, events, strict=True):
            await write(frame)
            self._observe([event])

    async def append(self, delta: str, write: Callable[[bytes], Awaitable[None]]) -> None:
        events: list[_Event] = []
        self._append_text(delta, events)
        await self._deliver(events, write)

    async def complete(self, write: Callable[[bytes], Awaitable[None]]) -> SourceResponsesCompletion:
        item = gemini_message("".join(self._text), self._message_id)
        terminal = self._response("completed", [item])
        events = _item_events(item, 0, text_open=True)
        events.append({"type": "response.completed", "response": terminal})
        await self._deliver(events, write)
        self._terminal = terminal
        self._text.clear()
        return self.completion()


class GeminiResponsesProjector(_GeminiResponseWriter):
    def __init__(
        self,
        history: GeminiToolHistory,
        turn: GeminiToolTurn,
        usage_holder: SourceUsageHolder,
        *,
        clock: Clock = REAL_CLOCK,
        inspect_raster: InspectGeminiRaster | None = None,
    ) -> None:
        super().__init__(
            turn.scope.public_model,
            usage_holder,
            clock=clock,
            parallel=turn.parallel,
            tool_choice=turn.functions.choice,
        )
        self._image = GeminiImageResult(inspect_raster) if turn.image_operation else None
        self._history = history
        self._turn = turn
        self._native_id: str | None = None
        self._parts: list[JsonValue] = []
        self._bytes = 0
        self._has_calls = False
        self._reason: str | None = None
        self._image_cost: Decimal | None = None
        self.tool_step: GeminiToolStep | None = None

    def fail(self, failure: SourceTerminalFailure) -> list[bytes]:
        self._image = None
        self._parts.clear()
        return super().fail(failure)

    def feed(self, data: Mapping[str, JsonValue]) -> list[bytes]:
        if self._terminal is not None:
            return []
        try:
            if not is_json_mapping(data):
                raise GeminiProjectionError()
            if "error" in data:
                error = data["error"]
                code = error.get("code") if is_json_mapping(error) else None
                return self.fail(gemini_rejection(code, error) if type(code) is int else _FAILED)
            if "responseId" in data:
                identity = data["responseId"]
                if (
                    not isinstance(identity, str)
                    or not 0 < len(identity) <= 1024
                    or self._native_id not in (None, identity)
                ):
                    raise GeminiProjectionError()
                self._native_id = identity
            feedback = data.get("promptFeedback", {})
            if not is_json_mapping(feedback):
                raise GeminiProjectionError()
            if _blocked(feedback):
                return self.fail(_FAILED)
            candidate = _candidate(data)
            if self._reason is not None and (candidate is not None or "usageMetadata" not in data):
                raise GeminiProjectionError()
            if "usageMetadata" in data:
                metadata = data["usageMetadata"]
                self._usage = None
                if not is_json_mapping(metadata):
                    raise GeminiProjectionError()
                self._usage = gemini_responses_usage(metadata)
                final_snapshot = self._reason is not None or (candidate is not None and "finishReason" in candidate)
                if final_snapshot and self._usage is None:
                    raise GeminiProjectionError()
                if self._image is not None and final_snapshot and self._turn.image_rates is not None:
                    self._image_cost = self._turn.image_rates.cost_microdollars(metadata)
            if candidate is None:
                return self._emit([])
            if _blocked(candidate):
                return self.fail(_FAILED)
            if "finishReason" in candidate:
                reason = candidate["finishReason"]
                if not isinstance(reason, str) or reason not in ("STOP", "MAX_TOKENS"):
                    return self.fail(_FAILED)
                self._reason = reason
            if "content" not in candidate:
                if self._reason is None:
                    raise GeminiProjectionError()
                return self._emit([])
            content = candidate["content"]
            if not is_json_mapping(content) or content.get("role") != "model" or set(content) - {"role", "parts"}:
                raise GeminiProjectionError()
            return self._content(content.get("parts", []))
        except (ValueError, TypeError, RecursionError):
            return self.fail(_INVALID)

    def _content(self, parts: JsonValue) -> list[bytes]:
        if self._image is not None:
            self._image.feed(parts)
            return self._emit([])
        if not isinstance(parts, list) or len(self._parts) + len(parts) > GEMINI_MAX_PARTS:
            raise GeminiProjectionError()
        validate_passthrough_depth(parts)
        raw = json.dumps(parts, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        self._bytes += len(raw)
        if self._bytes > _MAX_BYTES:
            raise GeminiProjectionError()
        events: list[_Event] = []
        for part in json.loads(raw):
            if not is_json_mapping(part):
                raise GeminiProjectionError()
            if "thoughtSignature" in part:
                sig = part["thoughtSignature"]
                if not isinstance(sig, str) or not sig.strip():
                    raise GeminiProjectionError()
            fields = set(part) - {"thoughtSignature"}
            if fields == {"functionCall"} and is_json_mapping(part["functionCall"]):
                self._has_calls = True
            elif fields in ({"text"}, {"text", "thought"}) and isinstance(text := part["text"], str):
                thought = part.get("thought", False)
                if not isinstance(thought, bool):
                    raise GeminiProjectionError()
                if text and not thought and not self._has_calls:
                    self._append_text(text, events)
            else:
                raise GeminiProjectionError()
            self._parts.append(part)
        return self._emit(events)

    def _prepare_final(self) -> _FinalBatch | list[bytes]:
        """Validate and encode before settlement, without publishing any successful events."""
        if self._terminal is not None:
            return []
        if self._reason is None:
            return self.fail(_TRUNCATED)
        step = None
        try:
            if self._has_calls:
                if self._reason != "STOP":
                    return self.fail(_FAILED)
                content: _Event = {"role": "model", "parts": self._parts}
                candidate: _Event = {"finishReason": "STOP", "content": content}
                step = self._history.stage(self._turn, {"candidates": [candidate]}, first_message_id=self._message_id)
                output = step.output
            elif self._turn.functions.mode == "required" and self._reason == "STOP":
                return self.fail(_INVALID)
            elif self._text:
                output = [gemini_message("".join(self._text), self._message_id)]
            else:
                return self.fail(_INVALID)
            status = "completed" if self._reason == "STOP" else "incomplete"
            terminal = self._response(status, output)
            events: list[_Event] = []
            for i, item in enumerate(output):
                events.extend(_item_events(item, i, text_open=i == 0 and bool(self._text)))
            events.append({"type": f"response.{status}", "response": terminal})
            return _FinalBatch(terminal, step, events, self._encode(events))
        except (ValueError, TypeError, RecursionError):
            return self.fail(_INVALID)

    def _publish(self, batch: _FinalBatch) -> list[bytes]:
        self._terminal = batch.terminal
        self.tool_step = batch.step
        self._parts.clear()
        self._text.clear()
        self._observe(batch.events)
        return batch.frames

    def finish(self) -> list[bytes]:
        """Project a protocol-only exchange, leaving replay evidence uncommitted."""
        batch = self._prepare_final()
        return self._publish(batch) if isinstance(batch, _FinalBatch) else batch

    async def _finish_image(
        self,
        image: GeminiImageResult,
        settle: SettleGeminiUsage,
        revalidate: Callable[[], Awaitable[SourceTerminalFailure | None]],
    ) -> list[bytes]:
        if self._reason != "STOP":
            return self.fail(_TRUNCATED if self._reason is None else _FAILED)
        terminal = self._response("completed", [])
        self._holder.usage = _usage_from_responses_payload(terminal)
        if failure := await settle(self._holder.usage, self._image_cost):
            return self.fail(failure)
        item = await image.item()
        if item is None:
            return self.fail(_INVALID)
        terminal["output"] = [item]
        if self._usage is not None:
            terminal["tool_usage"] = {"image_gen": self._usage}
        events: list[_Event] = [{"type": "response.completed", "response": terminal}]
        try:
            frames = self._encode(events)
        except GeminiProjectionError:
            return self.fail(_INVALID)
        if failure := await revalidate():
            return self.fail(failure)
        self._image = None
        return self._publish(_FinalBatch(terminal, None, events, frames))

    async def finish_settled(
        self,
        settle: SettleGeminiUsage,
        revalidate: Callable[[], Awaitable[SourceTerminalFailure | None]],
    ) -> list[bytes]:
        if self._image is not None:
            return await self._finish_image(self._image, settle, revalidate)
        batch = self._prepare_final()
        if not isinstance(batch, _FinalBatch):
            return batch
        self._holder.usage = _usage_from_responses_payload(batch.terminal)
        failure = await settle(self._holder.usage, None) or await revalidate()
        if failure is not None:
            return self.fail(failure)
        if batch.step is not None:
            try:
                self._history.commit(self._turn.scope, batch.step)
            except ClientPayloadError:
                return self.fail(_INVALID)
        return self._publish(batch)
