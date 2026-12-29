"""OpenAI Images API translation layer.

This module turns ``POST /v1/images/generations`` and ``POST /v1/images/edits``
requests into internal ``/v1/responses`` requests with the built-in
``image_generation`` tool, then folds the upstream Responses output (or SSE
event stream) back into the OpenAI Images response shape.

Native non-streaming GPT Image 2 calls share validation but skip Responses translation.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import time
from collections.abc import AsyncGenerator, AsyncIterator, Collection, Mapping
from dataclasses import dataclass
from typing import Final, cast

from app.core.errors import OpenAIErrorEnvelope, openai_error
from app.core.openai.images import (
    V1ImageData,
    V1ImageResponse,
    V1ImagesEditsForm,
    V1ImagesGenerationsRequest,
    V1ImageUsage,
    is_supported_image_model,
    validate_image_request_parameters,
)
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.proxy.image_results import stream_image_format

logger = logging.getLogger(__name__)

#: Compact instruction used to deterministically force exactly one
#: ``image_generation`` tool call from the host Responses model. The string
#: is intentionally short and self-contained to keep history-cost minimal.
_IMAGE_GENERATION_INSTRUCTIONS: Final[str] = (
    "You are an image generator. When asked, you MUST call the image_generation "
    "tool exactly once and return only that tool call. Do not produce any "
    "additional text output. Mirror the user's request verbatim into the tool's "
    "prompt argument."
)

#: SSE event types we *consume* from the upstream Responses stream.
_UPSTREAM_PARTIAL_IMAGE_EVENT: Final[str] = "response.image_generation_call.partial_image"
_UPSTREAM_OUTPUT_ITEM_DONE_EVENT: Final[str] = "response.output_item.done"
_UPSTREAM_RESPONSE_COMPLETED_EVENT: Final[str] = "response.completed"
_UPSTREAM_RESPONSE_FAILED_EVENT: Final[str] = "response.failed"
_UPSTREAM_RESPONSE_INCOMPLETE_EVENT: Final[str] = "response.incomplete"
_UPSTREAM_ERROR_EVENT: Final[str] = "error"

#: OpenAI Images SSE event names we *emit* to the client.
# Downstream OpenAI Images SSE event names. ``/v1/images/generations``
# emits ``image_generation.*`` and ``/v1/images/edits`` emits
# ``image_edit.*`` to match the canonical OpenAI Images streaming
# vocabulary; the route handler picks the prefix when invoking the
# translator.
_GENERATION_PARTIAL_EVENT: Final[str] = "image_generation.partial_image"
_GENERATION_COMPLETED_EVENT: Final[str] = "image_generation.completed"
_EDIT_PARTIAL_EVENT: Final[str] = "image_edit.partial_image"
_EDIT_COMPLETED_EVENT: Final[str] = "image_edit.completed"
_DOWNSTREAM_ERROR_EVENT: Final[str] = "error"

_DATA_URL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^data:(?P<mime>[^;]+);base64,(?P<b64>.+)$",
    re.DOTALL,
)


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------


def _build_user_message_input(
    prompt: str, *, attached_images: list[dict[str, JsonValue]] | None = None
) -> list[JsonValue]:
    content: list[JsonValue] = [{"type": "input_text", "text": prompt}]
    if attached_images:
        content.extend(attached_images)
    return [
        {
            "type": "message",
            "role": "user",
            "content": content,
        }
    ]


def image_data_url(image_bytes: bytes, mime_type: str | None) -> str:
    mime = (mime_type or "").strip() or "image/png"
    return f"data:{mime};base64,{base64.b64encode(image_bytes).decode('ascii')}"


def images_generation_to_responses_request(payload: V1ImagesGenerationsRequest, *, host_model: str) -> ResponsesRequest:
    return _image_tool_request(payload, host_model)


def images_edit_to_responses_request(
    payload: V1ImagesEditsForm,
    *,
    host_model: str,
    images: list[str],
    mask: str | None,
) -> ResponsesRequest:
    if not images:
        raise ValueError("/v1/images/edits requires at least one image part")
    attached: list[dict[str, JsonValue]] = [{"type": "input_image", "image_url": url} for url in images]
    return _image_tool_request(payload, host_model, attached=attached, mask=mask)


def _image_tool_request(
    payload: V1ImagesGenerationsRequest | V1ImagesEditsForm,
    host_model: str,
    *,
    attached: list[dict[str, JsonValue]] | None = None,
    mask: str | None = None,
) -> ResponsesRequest:
    """Only the compatibility adapter needs a forced, streaming Responses tool call."""
    assert payload.model is not None, "payload.model must be resolved before translation"
    assert payload.n == 1, "image_generation tool does not accept n; fan-out is not implemented"
    tool: dict[str, JsonValue] = {
        "type": "image_generation",
        "model": payload.model,
        "size": payload.size,
        "quality": payload.quality,
        "background": payload.background,
        "output_format": payload.output_format,
        "output_compression": payload.output_compression,
        "moderation": payload.moderation,
    }
    if attached:
        tool["action"] = "edit"
        if mask is not None:
            tool["input_image_mask"] = {"image_url": mask}
        if payload.input_fidelity is not None:
            tool["input_fidelity"] = payload.input_fidelity
    if payload.stream and payload.partial_images is not None and payload.partial_images > 0:
        tool["partial_images"] = payload.partial_images
    request = ResponsesRequest.model_validate(
        {
            "model": host_model,
            "instructions": _IMAGE_GENERATION_INSTRUCTIONS,
            "input": _build_user_message_input(payload.prompt, attached_images=attached),
            "tools": [tool],
            "tool_choice": {"type": "image_generation"},
            "stream": True,
            "store": False,
        }
    )
    request._codex_lb_image_log_model = payload.model
    return request


def validate_image_payload(payload: V1ImagesGenerationsRequest | V1ImagesEditsForm) -> None:
    """Validate the model enforced by the API key, including edit-only fields."""
    assert payload.model is not None
    validate_image_request_parameters(
        model=payload.model,
        quality=payload.quality,
        size=payload.size,
        background=payload.background,
        output_format=payload.output_format,
        moderation=payload.moderation,
        input_fidelity=payload.input_fidelity,
        is_edit=isinstance(payload, V1ImagesEditsForm),
        n=payload.n,
        partial_images=payload.partial_images,
        output_compression=payload.output_compression,
    )


# ---------------------------------------------------------------------------
# Non-streaming response translation
# ---------------------------------------------------------------------------


_MAX_PENDING_IMAGES: Final = 16
_MAX_PENDING_RESULT_BYTES: Final = 64 * 1024 * 1024


def _image_budget_error(items: Collection[Mapping[str, JsonValue]]) -> str | None:
    if len(items) > _MAX_PENDING_IMAGES:
        return "Too many upstream images"
    total = sum(len(data) for item in items if isinstance(data := item.get("result"), str))
    if total > _MAX_PENDING_RESULT_BYTES:
        return "Upstream image results exceed the size limit"
    return None


def _select_image_items(output: list[JsonValue]) -> list[Mapping[str, JsonValue]]:
    items: list[Mapping[str, JsonValue]] = []
    for entry in output:
        if not is_json_mapping(entry):
            continue
        if entry.get("type") == "image_generation_call":
            items.append(entry)
    return items


def _coerce_int(value: JsonValue | None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


_USAGE_TOKEN_FIELDS: Final[frozenset[str]] = frozenset({"input_tokens", "output_tokens", "total_tokens"})


def _extract_image_usage(response: Mapping[str, JsonValue]) -> V1ImageUsage | None:
    tool_usage = response.get("tool_usage")
    if not is_json_mapping(tool_usage):
        return None
    image_usage = tool_usage.get("image_gen")
    if not is_json_mapping(image_usage):
        return None
    input_tokens = _coerce_int(image_usage.get("input_tokens"))
    output_tokens = _coerce_int(image_usage.get("output_tokens"))
    total_tokens = _coerce_int(image_usage.get("total_tokens"))
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    input_details_raw = image_usage.get("input_tokens_details")
    output_details_raw = image_usage.get("output_tokens_details")
    input_details = dict(input_details_raw) if is_json_mapping(input_details_raw) else None
    output_details = dict(output_details_raw) if is_json_mapping(output_details_raw) else None
    # Forward any other usage detail keys upstream may add (e.g. cached
    # token counters) so the public response keeps the OpenAI Images
    # usage shape rather than silently dropping new fields.
    extra_usage: dict[str, JsonValue] = {}
    for key, value in image_usage.items():
        if key in _USAGE_TOKEN_FIELDS:
            continue
        if key in ("input_tokens_details", "output_tokens_details"):
            continue
        extra_usage[key] = value
    if (
        input_tokens is None
        and output_tokens is None
        and total_tokens is None
        and input_details is None
        and output_details is None
        and not extra_usage
    ):
        return None
    return V1ImageUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        input_tokens_details=input_details,
        output_tokens_details=output_details,
        **extra_usage,
    )


async def images_response_from_responses(response: Mapping[str, JsonValue]) -> V1ImageResponse | OpenAIErrorEnvelope:
    """Build the public Images response from a completed Responses payload.

    Returns an :class:`OpenAIErrorEnvelope` (TypedDict) when the upstream
    response indicates the image generation failed; otherwise returns a
    :class:`V1ImageResponse`.
    """
    if response.get("status") not in (None, "completed") or response.get("error") is not None:
        return openai_error("invalid_response", "Upstream image response was incomplete", error_type="server_error")
    output_value = response.get("output")
    if not isinstance(output_value, list):
        return openai_error(
            "image_generation_failed",
            "Upstream response did not include an output array",
            error_type="server_error",
        )
    items = _select_image_items(cast(list[JsonValue], output_value))
    if not items:
        return openai_error(
            "image_generation_failed",
            "Upstream response did not include any image_generation_call items",
            error_type="server_error",
        )

    # Surface the first failed image_generation_call as an error envelope.
    for item in items:
        status = item.get("status")
        if isinstance(status, str) and status == "failed":
            error = item.get("error")
            if is_json_mapping(error):
                message = error.get("message")
                code = error.get("code")
                error_type = error.get("type")
                return openai_error(
                    code if isinstance(code, str) and code else "image_generation_failed",
                    message if isinstance(message, str) and message else "Image generation failed",
                    error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
                )
            return openai_error(
                "image_generation_failed",
                "Upstream image_generation_call reported status=failed",
                error_type="server_error",
            )

    if budget_error := _image_budget_error(items):
        return openai_error("invalid_response", budget_error, error_type="server_error")
    data_entries: list[V1ImageData] = []
    output_format = None
    for item in items:
        if item.get("status") not in (None, "completed") or item.get("error") is not None:
            return openai_error("invalid_response", "Upstream image item was incomplete", error_type="server_error")
        result = item.get("result")
        if not isinstance(result, str) or not result:
            return openai_error("image_generation_failed", "Upstream returned no image data", error_type="server_error")
        actual = await stream_image_format(result)
        if actual is None or (output_format is not None and output_format != actual):
            return openai_error("invalid_response", "Invalid upstream image results", error_type="server_error")
        output_format = actual
        revised_prompt = item.get("revised_prompt")
        data_entries.append(
            V1ImageData(
                b64_json=result,
                revised_prompt=revised_prompt if isinstance(revised_prompt, str) and revised_prompt else None,
            )
        )

    return V1ImageResponse(
        created=int(time.time()),
        data=data_entries,
        output_format=output_format,
        usage=_extract_image_usage(response),
    )


# ---------------------------------------------------------------------------
# Streaming translation
# ---------------------------------------------------------------------------


def _stash_image_usage_tokens(captured: dict[str, object], usage: V1ImageUsage) -> None:
    """Persist the ``tool_usage.image_gen`` token counts on ``captured``
    so the route handler can post-hoc record them against the API key.

    Stored under explicit ``image_input_tokens`` / ``image_output_tokens``
    / ``image_cached_input_tokens`` keys (alongside the existing
    ``response_id``) so the route handler does not have to re-parse the
    SSE stream or know the V1ImageUsage shape. Cached tokens are pulled
    from ``input_tokens_details.cached_tokens`` when upstream reports
    them so cached requests are not billed as fully uncached input.
    """
    if usage.input_tokens is not None:
        captured["image_input_tokens"] = int(usage.input_tokens)
    if usage.output_tokens is not None:
        captured["image_output_tokens"] = int(usage.output_tokens)
    cached = usage.cached_tokens
    if cached is not None:
        captured["image_cached_input_tokens"] = cached


def _terminal_image_usage(payload: Mapping[str, JsonValue] | None) -> V1ImageUsage | None:
    if payload is None or payload.get("type") not in (
        _UPSTREAM_RESPONSE_COMPLETED_EVENT,
        _UPSTREAM_RESPONSE_INCOMPLETE_EVENT,
        _UPSTREAM_RESPONSE_FAILED_EVENT,
        _UPSTREAM_ERROR_EVENT,
    ):
        return None
    response = payload.get("response")
    return _extract_image_usage(response) if is_json_mapping(response) else None


@dataclass(slots=True)
class ImageLogUsage:
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None

    def capture_terminal(self, payload: Mapping[str, JsonValue] | None) -> None:
        usage = _terminal_image_usage(payload)
        if usage is not None:
            self.input_tokens = usage.input_tokens
            self.output_tokens = usage.output_tokens
            self.cached_input_tokens = usage.cached_tokens


def capture_image_metadata(captured: dict[str, object], payload: Mapping[str, JsonValue]) -> V1ImageUsage | None:
    response = payload.get("response")
    if not is_json_mapping(response):
        return None
    response_id = response.get("id")
    if isinstance(response_id, str) and response_id:
        captured.setdefault("response_id", response_id)
    usage = _terminal_image_usage(payload)
    if usage is not None:
        _stash_image_usage_tokens(captured, usage)
    return usage


def _build_partial_image_event(payload: Mapping[str, JsonValue], *, event_type: str) -> dict[str, JsonValue] | None:
    partial_b64 = payload.get("partial_image_b64")
    if not isinstance(partial_b64, str) or not partial_b64:
        return None
    event: dict[str, JsonValue] = {
        "type": event_type,
        "b64_json": partial_b64,
        # OpenAI Images stream event schemas expose ``created_at`` on
        # both partial and completed events. Forward the upstream value
        # if present, otherwise stamp a synthesized one so consumers
        # that deserialize against the official model do not reject the
        # event for a missing field.
        "created_at": _coerce_created_at(payload.get("created_at")),
    }
    for key in ("partial_image_index", "size", "quality", "background", "output_format", "output_index"):
        value = payload.get(key)
        if value is not None:
            event[key] = value
    return event


def _build_completed_event(item: Mapping[str, JsonValue], *, event_type: str) -> dict[str, JsonValue] | None:
    if item.get("type") != "image_generation_call":
        return None
    result = item.get("result")
    if not isinstance(result, str) or not result:
        return None
    event: dict[str, JsonValue] = {
        "type": event_type,
        "b64_json": result,
        # See ``_build_partial_image_event`` for the rationale: keep the
        # upstream ``created_at`` if it is present, otherwise synthesize
        # so the OpenAI Images stream-event schema validates.
        "created_at": _coerce_created_at(item.get("created_at")),
    }
    for key in ("revised_prompt", "size", "quality", "background", "output_format"):
        value = item.get(key)
        if value is not None:
            event[key] = value
    return event


def _coerce_created_at(value: JsonValue | None) -> int:
    """Return ``value`` as an int when upstream supplied it, otherwise
    a synthesized current Unix timestamp."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    return int(time.time())


def _build_error_event(
    code: str,
    message: str,
    *,
    error_type: str = "server_error",
    param: str | None = None,
) -> dict[str, JsonValue]:
    envelope = openai_error(code, message, error_type=error_type)
    if param:
        envelope["error"]["param"] = param
    event: dict[str, JsonValue] = {"type": _DOWNSTREAM_ERROR_EVENT}
    for key, value in envelope.items():
        event[key] = cast(JsonValue, value)
    return event


def _failed_image_item_error_event(item: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    error_value = item.get("error")
    if is_json_mapping(error_value):
        code = error_value.get("code")
        message = error_value.get("message")
        error_type = error_value.get("type")
        return _build_error_event(
            code if isinstance(code, str) and code else "image_generation_failed",
            message if isinstance(message, str) and message else "Image generation failed",
            error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
        )
    return _build_error_event(
        "image_generation_failed",
        "Upstream image_generation_call reported status=failed",
    )


def _response_failed_to_error_event(payload: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    response = payload.get("response")
    if is_json_mapping(response):
        error_value = response.get("error")
        if is_json_mapping(error_value):
            code = error_value.get("code")
            message = error_value.get("message")
            error_type = error_value.get("type")
            return _build_error_event(
                code if isinstance(code, str) and code else "upstream_error",
                message if isinstance(message, str) and message else "Upstream image generation failed",
                error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
            )
    return _build_error_event("upstream_error", "Upstream image generation failed")


def _error_event_to_error_event(payload: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    error_value = payload.get("error")
    if is_json_mapping(error_value):
        code = error_value.get("code")
        message = error_value.get("message")
        error_type = error_value.get("type")
        return _build_error_event(
            code if isinstance(code, str) and code else "upstream_error",
            message if isinstance(message, str) and message else "Upstream image generation failed",
            error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
        )
    return _build_error_event("upstream_error", "Upstream image generation failed")


async def _validate_frame(event: dict[str, JsonValue]) -> bool:
    data = event.get("b64_json")
    if not isinstance(data, str):
        return False
    actual_format = await stream_image_format(data)
    if actual_format is None:
        return False
    event["output_format"] = actual_format
    return True


def _stage_image(
    pending: dict[str | int, Mapping[str, JsonValue]],
    item: Mapping[str, JsonValue],
    output_index: JsonValue,
) -> dict[str, JsonValue] | None:
    if item.get("status") == "failed" or is_json_mapping(item.get("error")):
        return _failed_image_item_error_event(item)
    if item.get("status") not in (None, "completed"):
        return _build_error_event("image_generation_failed", "Upstream image item was incomplete")
    item_id = item.get("id")
    index = output_index if type(output_index) is int else len(pending)
    key = item_id if isinstance(item_id, str) and item_id else index
    previous = pending.get(key)
    pending[key] = {**previous, **item} if previous is not None else item
    if budget_error := _image_budget_error(pending.values()):
        return _build_error_event("image_generation_failed", budget_error)
    return None


async def _confirmed_images(
    pending: dict[str | int, Mapping[str, JsonValue]],
    response: Mapping[str, JsonValue],
    event_type: str,
) -> tuple[list[dict[str, JsonValue]], dict[str, JsonValue] | None]:
    if response.get("status") not in (None, "completed") or is_json_mapping(response.get("error")):
        return [], _response_failed_to_error_event({"response": response})
    output = response.get("output")
    if isinstance(output, list):
        for index, item in enumerate(output):
            if is_json_mapping(item) and item.get("type") == "image_generation_call":
                error = _stage_image(pending, item, index)
                if error is not None:
                    return [], error
    if not pending:
        return [], _build_error_event("image_generation_failed", "Upstream stream completed without an image result")
    events: list[dict[str, JsonValue]] = []
    for item in pending.values():
        event = _build_completed_event(item, event_type=event_type)
        if event is None or not await _validate_frame(event):
            return [], _build_error_event("invalid_response", "Upstream returned an unreadable image")
        events.append(event)
    return events, None


async def translate_responses_stream_to_images_stream(
    upstream: AsyncIterator[str],
    *,
    captured: dict[str, object] | None = None,
    is_edit: bool = False,
) -> AsyncGenerator[str, None]:
    """Convert a Responses SSE event stream into an OpenAI Images SSE stream.

    Deliver decodable previews immediately. A terminal response confirms the
    final images and their usage. Emit either those results or one error,
    followed by a single ``data: [DONE]``.

    The ``is_edit`` flag selects the canonical OpenAI event prefix:
    ``/v1/images/generations`` callers leave it ``False`` and receive
    ``image_generation.partial_image`` / ``image_generation.completed``;
    ``/v1/images/edits`` callers pass ``True`` and receive
    ``image_edit.partial_image`` / ``image_edit.completed`` so SDKs that
    listen for the edit-specific event names see the stream.

    When ``captured`` is provided, the translator stores the first upstream
    response ID, terminal image usage and stream outcome for the caller.
    """
    partial_event_type = _EDIT_PARTIAL_EVENT if is_edit else _GENERATION_PARTIAL_EVENT
    completed_event_type = _EDIT_COMPLETED_EVENT if is_edit else _GENERATION_COMPLETED_EVENT
    pending: dict[str | int, Mapping[str, JsonValue]] = {}
    error: dict[str, JsonValue] | None = None
    outcome = "truncated"
    async for line in upstream:
        if line.strip() == "data: [DONE]":
            break
        payload = parse_sse_data_json(line)
        if payload is None:
            continue
        event_type = payload.get("type")
        response = payload.get("response")
        usage = capture_image_metadata(captured if captured is not None else {}, payload)

        if event_type == _UPSTREAM_PARTIAL_IMAGE_EVENT:
            preview = _build_partial_image_event(payload, event_type=partial_event_type)
            if preview is not None and await _validate_frame(preview):
                yield format_sse_event(preview)
            continue
        if event_type == _UPSTREAM_OUTPUT_ITEM_DONE_EVENT:
            item = payload.get("item")
            if error is None and is_json_mapping(item) and item.get("type") == "image_generation_call":
                error = _stage_image(pending, item, payload.get("output_index"))
                if error is not None:
                    pending.clear()
            continue
        if event_type not in (
            _UPSTREAM_RESPONSE_COMPLETED_EVENT,
            _UPSTREAM_RESPONSE_INCOMPLETE_EVENT,
            _UPSTREAM_RESPONSE_FAILED_EVENT,
            _UPSTREAM_ERROR_EVENT,
        ):
            continue

        outcome = "image_error"
        if event_type == _UPSTREAM_ERROR_EVENT:
            error = _error_event_to_error_event(payload)
        elif event_type == _UPSTREAM_RESPONSE_FAILED_EVENT:
            error = _response_failed_to_error_event(payload)
        elif event_type == _UPSTREAM_RESPONSE_INCOMPLETE_EVENT or not is_json_mapping(response):
            error = _build_error_event("image_generation_failed", "Upstream image response was incomplete")
        elif error is None:
            events, error = await _confirmed_images(pending, response, completed_event_type)
            if error is None:
                if usage is not None:
                    events[-1]["usage"] = usage.model_dump(mode="json", exclude_none=True)
                for event in events:
                    yield format_sse_event(event)
                outcome = "success"
        break

    if captured is not None:
        captured["image_stream_outcome"] = outcome
    if outcome != "success":
        yield format_sse_event(
            error or _build_error_event("image_generation_failed", "Image stream ended before confirmation")
        )
    yield "data: [DONE]\n\n"


async def collect_responses_stream_for_images(
    upstream: AsyncIterator[str],
    *,
    captured: dict[str, object] | None = None,
) -> tuple[dict[str, JsonValue] | None, OpenAIErrorEnvelope | None]:
    """Drain a Responses SSE stream and return the final ``response`` payload.

    Returns ``(response_mapping, None)`` when the upstream stream emits a
    ``response.completed`` event; ``(None, error_envelope)`` when it emits
    ``response.failed`` / ``error`` / closes early.

    When ``captured`` is provided, stores the first upstream response ID
    and terminal image usage for the caller.
    """
    output_items: dict[int, dict[str, JsonValue]] = {}
    fallback_items: list[dict[str, JsonValue]] = []
    budget_error: str | None = None
    final_response: dict[str, JsonValue] | None = None
    terminal_error: OpenAIErrorEnvelope | None = None

    async for line in upstream:
        if not line:
            continue
        if line.strip() == "data: [DONE]":
            continue
        payload = parse_sse_data_json(line)
        if payload is None:
            continue
        event_type = payload.get("type")
        if not isinstance(event_type, str):
            continue

        if final_response is not None:
            continue
        if captured is not None:
            capture_image_metadata(captured, payload)

        if event_type == _UPSTREAM_OUTPUT_ITEM_DONE_EVENT:
            output_index = payload.get("output_index")
            item = payload.get("item")
            if budget_error or not is_json_mapping(item) or item.get("type") != "image_generation_call":
                continue
            if type(output_index) is int:
                output_items[output_index] = dict(item)
            else:
                fallback_items.append(dict(item))
            budget_error = _image_budget_error((*output_items.values(), *fallback_items))
            if budget_error:
                output_items.clear()
                fallback_items.clear()
            continue

        if event_type == _UPSTREAM_RESPONSE_COMPLETED_EVENT:
            if budget_error:
                return None, openai_error("invalid_response", budget_error, error_type="server_error")
            response_value = payload.get("response")
            base: dict[str, JsonValue]
            if is_json_mapping(response_value):
                base = dict(response_value)
            else:
                base = {}
            existing_output = base.get("output")
            if not (isinstance(existing_output, list) and existing_output):
                merged_output: list[JsonValue] = [item for _, item in sorted(output_items.items())]
                merged_output.extend(fallback_items)
                base["output"] = merged_output
            final_response = base
            # Don't break — keep draining so the upstream stream_responses
            # generator finalizes (which writes the request log) before we
            # return control to the caller. Once we have ``final_response``
            # we still skip processing of any subsequent events.
            continue

        if event_type == _UPSTREAM_RESPONSE_INCOMPLETE_EVENT and terminal_error is None:
            # Match the streaming translator: an incomplete upstream
            # response is surfaced as an error envelope rather than a
            # 200 response carrying a half-finished image.
            terminal_error = openai_error(
                "image_generation_failed",
                "Upstream response was incomplete before the image was generated",
                error_type="server_error",
            )
            break

        if event_type == _UPSTREAM_RESPONSE_FAILED_EVENT:
            response_value = payload.get("response")
            error_value: JsonValue | None = None
            if is_json_mapping(response_value):
                error_value = response_value.get("error")
            if is_json_mapping(error_value):
                code = error_value.get("code")
                message = error_value.get("message")
                error_type = error_value.get("type")
                envelope = openai_error(
                    code if isinstance(code, str) and code else "upstream_error",
                    message if isinstance(message, str) and message else "Upstream image generation failed",
                    error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
                )
            else:
                envelope = openai_error(
                    "upstream_error",
                    "Upstream image generation failed",
                    error_type="server_error",
                )
            terminal_error = envelope
            break

        if event_type == _UPSTREAM_ERROR_EVENT:
            error_value = payload.get("error")
            if is_json_mapping(error_value):
                code = error_value.get("code")
                message = error_value.get("message")
                error_type = error_value.get("type")
                envelope = openai_error(
                    code if isinstance(code, str) and code else "upstream_error",
                    message if isinstance(message, str) and message else "Upstream image generation failed",
                    error_type=error_type if isinstance(error_type, str) and error_type else "server_error",
                )
            else:
                envelope = openai_error(
                    "upstream_error",
                    "Upstream image generation failed",
                    error_type="server_error",
                )
            terminal_error = envelope
            break

    if terminal_error is not None:
        return None, terminal_error
    if final_response is None:
        return None, openai_error(
            "image_generation_failed",
            "Upstream stream truncated before a terminal event",
            error_type="server_error",
        )
    return final_response, None


# ---------------------------------------------------------------------------
# Misc utilities used by the API handlers
# ---------------------------------------------------------------------------


def decode_data_url(data_url: str) -> tuple[bytes, str | None]:
    """Decode a ``data:<mime>;base64,<...>`` URL into raw bytes plus mime.

    Raises ``ValueError`` if the URL does not match the expected shape or
    the base64 payload is malformed.
    """
    match = _DATA_URL_PATTERN.match(data_url.strip())
    if match is None:
        raise ValueError("Expected a data:<mime>;base64,<payload> URL")
    mime_type = match.group("mime") or None
    try:
        return base64.b64decode(match.group("b64"), validate=True), mime_type
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 image payload") from exc


def make_invalid_request_error(
    message: str,
    *,
    param: str | None = None,
    code: str = "invalid_request_error",
) -> OpenAIErrorEnvelope:
    envelope = openai_error(code, message, error_type="invalid_request_error")
    if param:
        envelope["error"]["param"] = param
    return envelope


def make_not_found_error(message: str) -> OpenAIErrorEnvelope:
    return openai_error("not_found_error", message, error_type="invalid_request_error")


__all__ = [
    "ImageLogUsage",
    "capture_image_metadata",
    "collect_responses_stream_for_images",
    "decode_data_url",
    "image_data_url",
    "images_edit_to_responses_request",
    "images_generation_to_responses_request",
    "images_response_from_responses",
    "is_supported_image_model",
    "make_invalid_request_error",
    "make_not_found_error",
    "translate_responses_stream_to_images_stream",
    "validate_image_payload",
]
