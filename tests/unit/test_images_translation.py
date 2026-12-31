"""Unit tests for the OpenAI Images <-> Responses translation layer."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, cast

import pytest

from app.core.openai.images import V1ImageResponse, V1ImagesEditsForm, V1ImagesGenerationsRequest
from app.core.types import JsonValue
from app.modules.proxy import images_service
from tests.fixtures.image_frames import raster_frame


def _tool(responses: Any, index: int = 0) -> Mapping[str, JsonValue]:
    """Return ``responses.tools[index]`` as a typed mapping for ``ty``.

    The Responses request models tools as ``list[JsonValue]``; ``ty`` cannot
    narrow to a mapping for chained subscripting in tests, so we cast at the
    one place we use this access pattern.
    """
    return cast(Mapping[str, JsonValue], responses.tools[index])


def _input_msg(responses: Any, index: int = 0) -> Mapping[str, JsonValue]:
    """Return ``responses.input[index]`` as a typed mapping for ``ty``."""
    return cast(Mapping[str, JsonValue], responses.input[index])


def _content_list(message: Mapping[str, JsonValue]) -> list[JsonValue]:
    """Return ``message['content']`` as a typed list for ``ty``."""
    return cast(list[JsonValue], message["content"])


def _content_part(message: Mapping[str, JsonValue], index: int) -> Mapping[str, JsonValue]:
    """Return one content part as a typed mapping for ``ty``."""
    return cast(Mapping[str, JsonValue], _content_list(message)[index])


def _image_response(result: Any) -> V1ImageResponse:
    """Narrow ``images_response_from_responses`` to ``V1ImageResponse`` for tests."""
    assert isinstance(result, V1ImageResponse)
    return result


def _as_mapping(value: Any) -> Mapping[str, JsonValue]:
    return cast(Mapping[str, JsonValue], value)


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------


class TestImagesGenerationToResponsesRequest:
    def test_minimal_generation_payload(self) -> None:
        payload = V1ImagesGenerationsRequest.model_validate({"model": "gpt-image-2", "prompt": "tiny red circle"})
        responses = images_service.images_generation_to_responses_request(payload, host_model="gpt-5.6-luna")
        assert responses.model == "gpt-5.6-luna"
        assert responses._codex_lb_image_log_model == "gpt-image-2"
        assert "_codex_lb_image_log_model" not in responses.to_payload()
        assert responses.model_copy()._codex_lb_image_log_model == "gpt-image-2"
        direct = type(responses).model_validate({**responses.to_payload(), "_codex_lb_image_log_model": "gpt-image-1"})
        assert direct._codex_lb_image_log_model is None
        assert responses.store is False
        # The internal Responses request is always streamed because the
        # upstream backend rejects non-streaming requests that include the
        # image_generation tool. Public non-streaming clients are served by
        # draining the upstream stream into a JSON envelope.
        assert responses.stream is True
        assert "image generator" in responses.instructions
        assert isinstance(responses.input, list)
        assert _input_msg(responses)["role"] == "user"
        assert _content_list(_input_msg(responses)) == [{"type": "input_text", "text": "tiny red circle"}]
        assert len(responses.tools) == 1
        tool = _tool(responses)
        assert tool["type"] == "image_generation"
        assert tool["model"] == "gpt-image-2"
        # ``n`` is intentionally not forwarded into the tool config because
        # the upstream image_generation tool does not accept it.
        assert "n" not in tool
        assert tool["size"] == "auto"
        assert tool["quality"] == "auto"
        assert tool["background"] == "auto"
        assert tool["output_format"] == "png"
        assert tool["output_compression"] == 100
        assert tool["moderation"] == "auto"
        # partial_images is omitted on non-streaming requests.
        assert "partial_images" not in tool
        assert "input_fidelity" not in tool

    def test_stream_with_partial_images_passes_through(self) -> None:
        payload = V1ImagesGenerationsRequest.model_validate(
            {
                "model": "gpt-image-2",
                "prompt": "moon",
                "stream": True,
                "partial_images": 2,
                "size": "1024x1024",
                "quality": "low",
                "n": 1,
            }
        )
        responses = images_service.images_generation_to_responses_request(payload, host_model="gpt-5.6-luna")
        assert responses.stream is True
        tool = _tool(responses)
        assert tool["partial_images"] == 2
        # ``n`` is dropped from the tool config; see the docstring on
        # _image_tool_request. The Images-API layer enforces n bounds.
        assert "n" not in tool
        assert tool["size"] == "1024x1024"
        assert tool["quality"] == "low"

    def test_partial_images_omitted_when_not_streaming(self) -> None:
        payload = V1ImagesGenerationsRequest.model_validate(
            {
                "model": "gpt-image-2",
                "prompt": "moon",
                "stream": False,
                "partial_images": 2,
            }
        )
        responses = images_service.images_generation_to_responses_request(payload, host_model="gpt-5.6-luna")
        assert "partial_images" not in _tool(responses)

    def test_host_model_replaces_public_model(self) -> None:
        payload = V1ImagesGenerationsRequest.model_validate({"model": "gpt-image-2", "prompt": "blue square"})
        responses = images_service.images_generation_to_responses_request(payload, host_model="gpt-5.6-luna")
        # The public model only appears in tools[0].model — never on the
        # outer Responses ``model`` field.
        assert responses.model == "gpt-5.6-luna"
        assert _tool(responses)["model"] == "gpt-image-2"


class TestImagesEditToResponsesRequest:
    def test_single_image_edit_payload(self) -> None:
        form = V1ImagesEditsForm.model_validate(
            {"model": "gpt-image-1", "prompt": "make it green", "size": "1024x1024"}
        )
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        responses = images_service.images_edit_to_responses_request(
            form,
            host_model="gpt-5.6-luna",
            images=[images_service.image_data_url(png_bytes, "image/png")],
            mask=None,
        )
        # Exactly one input message containing the prompt and one input_image
        # data URL.
        assert len(cast(list[JsonValue], responses.input)) == 1
        content = _content_list(_input_msg(responses))
        assert content[0] == {"type": "input_text", "text": "make it green"}
        image_part = _as_mapping(content[1])
        assert image_part["type"] == "input_image"
        image_url = cast(str, image_part["image_url"])
        assert image_url.startswith("data:image/png;base64,")
        decoded = base64.b64decode(image_url.split(",", 1)[1])
        assert decoded == png_bytes

    def test_mask_is_a_dedicated_tool_input_and_prompt_is_verbatim(self) -> None:
        form = V1ImagesEditsForm.model_validate({"model": "gpt-image-1", "prompt": "edit this", "size": "1024x1024"})
        urls = [images_service.image_data_url(data, "image/png") for data in (b"first", b"reference")]
        mask = images_service.image_data_url(b"mask-bytes", "image/png")
        responses = images_service.images_edit_to_responses_request(
            form, host_model="gpt-5.6-luna", images=urls, mask=mask
        )
        assert _content_list(_input_msg(responses)) == [
            {"type": "input_text", "text": "edit this"},
            *({"type": "input_image", "image_url": url} for url in urls),
        ]
        assert _tool(responses)["input_image_mask"] == {"image_url": mask}

    def test_no_images_raises(self) -> None:
        form = V1ImagesEditsForm.model_validate({"model": "gpt-image-1", "prompt": "edit"})
        with pytest.raises(ValueError):
            images_service.images_edit_to_responses_request(
                form,
                host_model="gpt-5.6-luna",
                images=[],
                mask=None,
            )

    def test_input_fidelity_passes_through_to_tool(self) -> None:
        form = V1ImagesEditsForm.model_validate(
            {
                "model": "gpt-image-1",
                "prompt": "edit",
                "size": "1024x1024",
                "input_fidelity": "high",
            }
        )
        responses = images_service.images_edit_to_responses_request(
            form,
            host_model="gpt-5.6-luna",
            images=[images_service.image_data_url(b"data", "image/png")],
            mask=None,
        )
        assert _tool(responses)["input_fidelity"] == "high"


# ---------------------------------------------------------------------------
# Non-streaming response translation
# ---------------------------------------------------------------------------


class TestImagesResponseFromResponses:
    async def test_single_image_extracted(self) -> None:
        upstream = {
            "id": "resp_abc",
            "status": "completed",
            "output": [
                {
                    "type": "image_generation_call",
                    "id": "ig_1",
                    "status": "completed",
                    "result": raster_frame(1),
                    "revised_prompt": "a tiny red circle on white",
                    "size": "1024x1024",
                    "quality": "low",
                    "background": "auto",
                    "output_format": "png",
                }
            ],
            "tool_usage": {"image_gen": {"input_tokens": 12, "output_tokens": 84}},
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        response = _image_response(result)
        assert len(response.data) == 1
        assert response.data[0].b64_json == raster_frame(1)
        assert response.output_format == "png"
        assert response.data[0].revised_prompt == "a tiny red circle on white"
        assert response.usage is not None
        assert response.usage.input_tokens == 12
        assert response.usage.output_tokens == 84
        assert response.usage.total_tokens == 96

    async def test_multiple_images_in_output(self) -> None:
        upstream = {
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": "thinking"},
                {
                    "type": "image_generation_call",
                    "status": "completed",
                    "result": raster_frame(2),
                },
                {
                    "type": "image_generation_call",
                    "status": "completed",
                    "result": raster_frame(3),
                    "revised_prompt": "second image",
                },
                {"type": "message", "role": "assistant", "content": []},
            ],
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        response = _image_response(result)
        assert [d.b64_json for d in response.data] == [raster_frame(2), raster_frame(3)]
        assert response.data[0].revised_prompt is None
        assert response.data[1].revised_prompt == "second image"

    @pytest.mark.parametrize("second", [raster_frame(4, "jpeg"), "not-valid", ""])
    async def test_unusable_or_mixed_second_result_rejects_the_whole_envelope(self, second: str) -> None:
        upstream = {
            "status": "completed",
            "output": [
                {"type": "image_generation_call", "result": raster_frame(1)},
                {"type": "image_generation_call", "result": second},
            ],
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        assert isinstance(result, dict) and "error" in result and "data" not in result

    async def test_failed_image_returns_error_envelope(self) -> None:
        upstream = {
            "status": "completed",
            "output": [
                {
                    "type": "image_generation_call",
                    "status": "failed",
                    "error": {
                        "code": "content_policy_violation",
                        "message": "not allowed",
                        "type": "invalid_request_error",
                    },
                }
            ],
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        assert isinstance(result, dict)
        assert result["error"]["code"] == "content_policy_violation"
        assert result["error"]["message"] == "not allowed"

    async def test_no_image_items_returns_error(self) -> None:
        upstream = {"status": "completed", "output": []}
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        assert isinstance(result, dict)
        assert result["error"]["code"] == "image_generation_failed"

    async def test_empty_result_returns_error(self) -> None:
        upstream = {
            "status": "completed",
            "output": [{"type": "image_generation_call", "status": "completed", "result": ""}],
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        assert isinstance(result, dict)
        assert result["error"]["code"] == "image_generation_failed"

    async def test_missing_output_returns_error(self) -> None:
        upstream = {"status": "completed"}
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        assert isinstance(result, dict)

    async def test_partial_usage_falls_through(self) -> None:
        upstream = {
            "status": "completed",
            "output": [{"type": "image_generation_call", "status": "completed", "result": raster_frame(5)}],
            "tool_usage": {"image_gen": {"input_tokens": 5}},
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        response = _image_response(result)
        assert response.usage is not None
        assert response.usage.input_tokens == 5
        assert response.usage.output_tokens is None
        assert response.usage.total_tokens is None


# ---------------------------------------------------------------------------
# SSE translation
# ---------------------------------------------------------------------------


def _sse(payload: dict[str, object]) -> str:
    return f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n"


async def _stream(events: list[str]) -> AsyncIterator[str]:
    for event in events:
        yield event


def _events_from_translated_stream(blocks: list[str]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in blocks:
        if not block.strip():
            continue
        if block.strip() == "data: [DONE]":
            events.append({"type": "[DONE]"})
            continue
        for line in block.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
                break
    return events


class TestTranslateResponsesStreamToImagesStream:
    @pytest.mark.asyncio
    async def test_partial_then_completed_produces_canonical_events(self) -> None:
        upstream_events = [
            _sse({"type": "response.created", "response": {"id": "resp_x"}}),
            _sse({"type": "response.in_progress"}),
            _sse({"type": "response.output_item.added", "item": {"type": "reasoning"}}),
            _sse({"type": "response.output_item.done", "item": {"type": "reasoning", "summary": "s"}}),
            _sse({"type": "response.image_generation_call.in_progress"}),
            _sse({"type": "response.image_generation_call.generating"}),
            _sse(
                {
                    "type": "response.image_generation_call.partial_image",
                    "partial_image_b64": raster_frame(1),
                    "partial_image_index": 0,
                    "size": "1024x1024",
                    "quality": "low",
                    "background": "auto",
                    "output_format": "png",
                    "output_index": 1,
                    "sequence_number": 7,
                    "item_id": "ig_1",
                }
            ),
            _sse(
                {
                    "type": "response.image_generation_call.partial_image",
                    "partial_image_b64": raster_frame(2),
                    "partial_image_index": 1,
                    "size": "1024x1024",
                    "quality": "low",
                    "background": "auto",
                    "output_format": "png",
                    "output_index": 1,
                }
            ),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 1,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_1",
                        "status": "completed",
                        "result": raster_frame(3),
                        "revised_prompt": "tiny red circle",
                        "size": "1024x1024",
                        "quality": "low",
                        "background": "auto",
                        "output_format": "png",
                    },
                }
            ),
            _sse(
                {
                    "type": "response.completed",
                    "response": {"id": "resp_x", "tool_usage": {"image_gen": {"input_tokens": 1, "output_tokens": 2}}},
                }
            ),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        types = [e["type"] for e in events]
        assert types == [
            "image_generation.partial_image",
            "image_generation.partial_image",
            "image_generation.completed",
            "[DONE]",
        ]
        assert events[0]["b64_json"] == raster_frame(1)
        assert events[0]["partial_image_index"] == 0
        assert events[0]["size"] == "1024x1024"
        # Internal-only fields are dropped.
        assert "sequence_number" not in events[0]
        assert "item_id" not in events[0]
        assert events[1]["b64_json"] == raster_frame(2)
        assert events[1]["partial_image_index"] == 1
        assert events[2]["b64_json"] == raster_frame(3)
        assert events[2]["revised_prompt"] == "tiny red circle"
        # ``usage`` is attached only on the final completed event from the
        # trailing ``response.completed`` payload (the ``output_item.done``
        # event itself does not carry ``tool_usage``).
        assert events[2]["usage"]["input_tokens"] == 1
        assert events[2]["usage"]["output_tokens"] == 2

    @pytest.mark.asyncio
    async def test_response_failed_yields_single_error_event(self) -> None:
        upstream_events = [
            _sse({"type": "response.created", "response": {"id": "resp_y"}}),
            _sse(
                {
                    "type": "response.failed",
                    "response": {
                        "error": {
                            "code": "rate_limit_exceeded",
                            "message": "too many",
                            "type": "rate_limit_error",
                        }
                    },
                }
            ),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        assert [e["type"] for e in events] == ["error", "[DONE]"]
        assert events[0]["error"]["code"] == "rate_limit_exceeded"
        assert events[0]["error"]["message"] == "too many"

    @pytest.mark.asyncio
    async def test_failed_image_generation_call_yields_error(self) -> None:
        upstream_events = [
            _sse(
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "image_generation_call",
                        "status": "failed",
                        "error": {
                            "code": "content_policy_violation",
                            "message": "blocked",
                            "type": "invalid_request_error",
                        },
                    },
                }
            ),
            _sse({"type": "response.completed", "response": {}}),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        assert [e["type"] for e in events] == ["error", "[DONE]"]
        assert events[0]["error"]["code"] == "content_policy_violation"

    @pytest.mark.asyncio
    async def test_truncated_stream_emits_synthetic_error(self) -> None:
        # No terminal event from upstream.
        upstream_events: list[str] = []
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        assert [e["type"] for e in events] == ["error", "[DONE]"]
        assert events[0]["error"]["code"] == "image_generation_failed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_edit", [False, True])
    @pytest.mark.parametrize("sentinel", [False, True])
    async def test_pending_image_needs_confirmation(self, is_edit: bool, sentinel: bool) -> None:
        item = {"type": "image_generation_call", "id": "ig_pending", "status": "completed", "result": raster_frame(6)}
        upstream_events = [_sse({"type": "response.output_item.done", "item": item})]
        if sentinel:
            upstream_events.append("data: [DONE]\n\n")
        captured: dict[str, object] = {}
        blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(
                _stream(upstream_events), is_edit=is_edit, captured=captured
            )
        ]
        events = _events_from_translated_stream(blocks)
        assert [e["type"] for e in events] == ["error", "[DONE]"]
        assert captured["image_stream_outcome"] == "truncated"
        assert not any(raster_frame(6) in block for block in blocks)

    @pytest.mark.asyncio
    async def test_error_event_passes_through(self) -> None:
        upstream_events = [
            _sse(
                {
                    "type": "error",
                    "error": {
                        "code": "server_error",
                        "message": "boom",
                        "type": "server_error",
                    },
                }
            ),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        assert [e["type"] for e in events] == ["error", "[DONE]"]
        assert events[0]["error"]["code"] == "server_error"


# ---------------------------------------------------------------------------
# Stream -> non-streaming collector
# ---------------------------------------------------------------------------


class TestCollectResponsesStreamForImages:
    @pytest.mark.parametrize("limit", ["_MAX_PENDING_IMAGES", "_MAX_PENDING_RESULT_BYTES"])
    async def test_over_budget_drops_pending_images_and_keeps_usage(self, limit, monkeypatch):
        image = raster_frame(6)
        monkeypatch.setattr(images_service, limit, 1 if limit == "_MAX_PENDING_IMAGES" else len(image))
        frames = [
            _sse(
                {
                    "type": "response.output_item.done",
                    "item": {"type": "image_generation_call", "id": key, "result": image},
                }
            )
            for key in ("a", "b")
        ]
        terminal = {"tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}}}
        frames.append(_sse({"type": "response.completed", "response": terminal}))
        captured: dict[str, object] = {}
        response, error = await images_service.collect_responses_stream_for_images(_stream(frames), captured=captured)
        assert response is None and error and error["error"]["code"] == "invalid_response"
        assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

    async def test_pending_budget_counts_only_retained_images(self, monkeypatch):
        monkeypatch.setattr(images_service, "_MAX_PENDING_IMAGES", 2)
        first, second = raster_frame(31), raster_frame(32)
        monkeypatch.setattr(images_service, "_MAX_PENDING_RESULT_BYTES", len(first) + len(second))
        frames = [
            _sse({"type": "response.output_item.done", "item": {"type": "message", "content": []}}),
            _sse({"type": "response.output_item.done", "item": {"type": "image_generation_call", "result": second}}),
        ]
        for image in (first, first):
            item = {"type": "image_generation_call", "result": image}
            frames.append(_sse({"type": "response.output_item.done", "output_index": 0, "item": item}))
        frames.append(_sse({"type": "response.completed", "response": {"status": "completed"}}))
        response, error = await images_service.collect_responses_stream_for_images(_stream(frames))
        assert error is None and response is not None
        result = _image_response(await images_service.images_response_from_responses(response))
        assert [entry.b64_json for entry in result.data] == [first, second]

    @pytest.mark.asyncio
    async def test_completed_returns_response_with_merged_output(self) -> None:
        upstream_events = [
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "status": "completed",
                        "result": "ABC",
                    },
                }
            ),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_z",
                        "tool_usage": {"image_gen": {"input_tokens": 4, "output_tokens": 6}},
                    },
                }
            ),
        ]
        response, error = await images_service.collect_responses_stream_for_images(_stream(upstream_events))
        assert error is None
        assert response is not None
        assert response["id"] == "resp_z"
        output = cast(list[JsonValue], response["output"])
        first_item = cast(Mapping[str, JsonValue], output[0])
        assert first_item["result"] == "ABC"
        tool_usage = cast(Mapping[str, JsonValue], response["tool_usage"])
        image_gen = cast(Mapping[str, JsonValue], tool_usage["image_gen"])
        assert image_gen["output_tokens"] == 6

    @pytest.mark.asyncio
    async def test_response_incomplete_returns_error_envelope(self) -> None:
        """``response.incomplete`` must surface as an error in non-streaming
        collect, matching the streaming translator's behaviour. Returning a
        200 image envelope on a half-finished response would silently
        promote partial output to success.
        """
        upstream_events = [
            _sse(
                {
                    "type": "response.incomplete",
                    "response": {"id": "resp_inc", "status": "incomplete"},
                }
            ),
        ]
        response, error = await images_service.collect_responses_stream_for_images(_stream(upstream_events))
        assert response is None
        assert error is not None
        assert error["error"]["code"] == "image_generation_failed"

    @pytest.mark.asyncio
    async def test_late_failed_after_completed_is_ignored(self) -> None:
        """Once ``response.completed`` is captured, a trailing
        ``response.failed`` (e.g. transport-level error during cleanup)
        must NOT invalidate the already-received image result.
        """
        upstream_events = [
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_late",
                        "status": "completed",
                        "result": "GOODB64",
                    },
                }
            ),
            _sse({"type": "response.completed", "response": {"id": "resp_late"}}),
            _sse(
                {
                    "type": "response.failed",
                    "response": {"error": {"code": "transport_error", "message": "late"}},
                }
            ),
        ]
        response, error = await images_service.collect_responses_stream_for_images(_stream(upstream_events))
        assert error is None
        assert response is not None
        assert response["id"] == "resp_late"

    @pytest.mark.asyncio
    async def test_late_error_event_after_completed_is_ignored(self) -> None:
        upstream_events = [
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_late",
                        "status": "completed",
                        "result": "GOODB64",
                    },
                }
            ),
            _sse({"type": "response.completed", "response": {"id": "resp_late"}}),
            _sse({"type": "error", "error": {"code": "transport_error", "message": "late"}}),
        ]
        response, error = await images_service.collect_responses_stream_for_images(_stream(upstream_events))
        assert error is None
        assert response is not None

    @pytest.mark.asyncio
    async def test_response_failed_returns_error_envelope(self) -> None:
        upstream_events = [
            _sse(
                {
                    "type": "response.failed",
                    "response": {
                        "error": {
                            "code": "rate_limit_exceeded",
                            "message": "slow down",
                            "type": "rate_limit_error",
                        }
                    },
                }
            ),
        ]
        response, error = await images_service.collect_responses_stream_for_images(_stream(upstream_events))
        assert response is None
        assert error is not None
        assert error["error"]["code"] == "rate_limit_exceeded"

    @pytest.mark.asyncio
    async def test_truncated_stream_returns_error(self) -> None:
        response, error = await images_service.collect_responses_stream_for_images(_stream([]))
        assert response is None
        assert error is not None
        assert error["error"]["code"] == "image_generation_failed"

    @pytest.mark.asyncio
    async def test_captured_response_id_populated_during_collect(self) -> None:
        upstream_events = [
            _sse({"type": "response.created", "response": {"id": "resp_collect_id"}}),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_xx",
                        "status": "completed",
                        "result": "AAAA",
                    },
                }
            ),
            _sse(
                {
                    "type": "response.completed",
                    "response": {"id": "resp_collect_id"},
                }
            ),
        ]
        captured: dict[str, object] = {}
        response, error = await images_service.collect_responses_stream_for_images(
            _stream(upstream_events), captured=captured
        )
        assert error is None
        assert response is not None
        assert captured.get("response_id") == "resp_collect_id"


class TestStreamingMultiImage:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("actual", ["jpeg", "webp", "png"])
    async def test_unreadable_preview_does_not_replace_final_and_format_comes_from_bytes(self, actual: str) -> None:
        image = raster_frame(23, actual)
        item = {"type": "image_generation_call", "id": "ig_format", "result": image, "output_format": "webp"}
        upstream = [
            _sse({"type": "response.image_generation_call.partial_image", "partial_image_b64": "not-base64!"}),
            _sse({"type": "response.output_item.done", "item": item, "output_index": 0}),
            _sse({"type": "response.completed", "response": {"output": [item]}}),
        ]
        events = _events_from_translated_stream(
            [block async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream))]
        )
        assert [event["type"] for event in events] == ["image_generation.completed", "[DONE]"]
        assert events[0]["b64_json"] == image and events[0]["output_format"] == actual

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", ["_MAX_PENDING_IMAGES", "_MAX_PENDING_RESULT_BYTES"])
    async def test_pending_budget_failure_discards_whole_set_but_keeps_reported_usage(
        self, limit: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = raster_frame(42)
        monkeypatch.setattr(images_service, limit, 1 if limit == "_MAX_PENDING_IMAGES" else len(first))
        items = [
            {"type": "image_generation_call", "id": "ig_a", "result": first},
            {"type": "image_generation_call", "id": "ig_b", "result": raster_frame(43)},
        ]
        upstream = [_sse({"type": "response.output_item.done", "item": item}) for item in items]
        terminal = {"tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}}}
        upstream.append(_sse({"type": "response.completed", "response": terminal}))
        captured: dict[str, object] = {}
        events = _events_from_translated_stream(
            [
                block
                async for block in images_service.translate_responses_stream_to_images_stream(
                    _stream(upstream), captured=captured
                )
            ]
        )
        assert [event["type"] for event in events] == ["error", "[DONE]"]
        assert "b64_json" not in events[0]
        assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

    @pytest.mark.asyncio
    async def test_multiple_completed_image_items_are_all_emitted(self) -> None:
        """When upstream emits multiple ``image_generation_call`` completions in
        a single response, the translator must forward every one to the client
        in arrival order. Only the last completion carries ``usage`` to match
        the canonical OpenAI Images streaming shape.
        """
        upstream_events = [
            _sse({"type": "response.created", "response": {"id": "resp_multi"}}),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_first",
                        "status": "completed",
                        "result": raster_frame(4),
                        "size": "1024x1024",
                        "quality": "low",
                    },
                }
            ),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 1,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_second",
                        "status": "completed",
                        "result": raster_frame(5),
                        "size": "1024x1024",
                        "quality": "low",
                    },
                }
            ),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_multi",
                        "tool_usage": {"image_gen": {"input_tokens": 3, "output_tokens": 11}},
                    },
                }
            ),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        completed = [e for e in events if e["type"] == "image_generation.completed"]
        assert [e["b64_json"] for e in completed] == [raster_frame(4), raster_frame(5)]
        # Only the final completion carries usage.
        assert "usage" not in completed[0]
        assert completed[1]["usage"]["input_tokens"] == 3
        assert completed[1]["usage"]["output_tokens"] == 11


class TestReconcileImageCompletions:
    async def _assert_success(
        self,
        frames: list[str],
        expected: list[tuple[str, str]],
        *,
        stream_expected: list[tuple[str, str]] | None = None,
        output_format: str = "png",
    ) -> None:
        captured: dict[str, object] = {}
        response, error = await images_service.collect_responses_stream_for_images(_stream(frames), captured=captured)
        assert error is None and response is not None
        result = _image_response(await images_service.images_response_from_responses(response))
        assert [(entry.b64_json, entry.revised_prompt) for entry in result.data] == expected
        assert result.output_format == output_format
        assert result.usage is not None
        assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (9, 26, 35)
        assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

        captured = {}
        events = _events_from_translated_stream(
            [
                block
                async for block in images_service.translate_responses_stream_to_images_stream(
                    _stream(frames), captured=captured
                )
            ]
        )
        assert [event["type"] for event in events] == ["image_generation.completed"] * len(expected) + ["[DONE]"]
        assert [(event["b64_json"], event["revised_prompt"]) for event in events[:-1]] == (
            stream_expected if stream_expected is not None else expected
        )
        assert all(event["output_format"] == output_format for event in events[:-1])
        assert [event["usage"] for event in events if "usage" in event] == [
            {"input_tokens": 9, "output_tokens": 26, "total_tokens": 35}
        ]
        assert "usage" in events[-2]
        assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

    async def _assert_error(self, frames: list[str], *, usage_known: bool = True, code: str | None = None) -> None:
        captured: dict[str, object] = {}
        response, error = await images_service.collect_responses_stream_for_images(_stream(frames), captured=captured)
        if error is None:
            assert response is not None
            result = await images_service.images_response_from_responses(response)
        else:
            assert response is None
            result = error
        assert isinstance(result, dict) and "error" in result and "data" not in result
        assert result["error"]["code"]
        if code is not None:
            assert result["error"]["code"] == code
        if usage_known:
            assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

        captured = {}
        events = _events_from_translated_stream(
            [
                block
                async for block in images_service.translate_responses_stream_to_images_stream(
                    _stream(frames), captured=captured
                )
            ]
        )
        assert [event["type"] for event in events] == ["error", "[DONE]"]
        assert "b64_json" not in events[0]
        assert events[0]["error"]["code"]
        if code is not None:
            assert events[0]["error"]["code"] == code
        if usage_known:
            assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

    @pytest.mark.parametrize("id_on_terminal", [False, True])
    @pytest.mark.parametrize("omit_result", [False, True])
    async def test_reconciles_one_sided_id_at_explicit_index(self, id_on_terminal: bool, omit_result: bool) -> None:
        image = raster_frame(51, "jpeg")
        provisional = {"type": "image_generation_call", "status": "completed", "result": image}
        terminal = {**provisional, "revised_prompt": "terminal prompt"}
        (terminal if id_on_terminal else provisional)["id"] = "ig_one"
        if omit_result:
            del terminal["result"]
        frames = [
            _sse({"type": "response.output_item.done", "output_index": 1, "item": provisional}),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "output": [{"type": "reasoning"}, terminal],
                        "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
                    },
                }
            ),
        ]
        await self._assert_success(frames, [(image, "terminal prompt")], output_format="jpeg")

    async def test_reconciles_stable_id_without_explicit_index(self) -> None:
        first, second = raster_frame(52), raster_frame(53)
        indexed = {"type": "image_generation_call", "result": first, "revised_prompt": "first"}
        unindexed = {"type": "image_generation_call", "id": "ig_second", "result": second}
        frames = [
            _sse({"type": "response.output_item.done", "item": unindexed}),
            _sse({"type": "response.output_item.done", "output_index": 0, "item": indexed}),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "output": [
                            indexed,
                            {"type": "image_generation_call", "id": "ig_second", "revised_prompt": "second"},
                        ],
                        "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
                    },
                }
            ),
        ]
        await self._assert_success(
            frames, [(first, "first"), (second, "second")], stream_expected=[(second, "second"), (first, "first")]
        )

    @pytest.mark.parametrize("budget", ["exact", "count", "bytes"])
    async def test_budget_counts_retained_slots_even_with_identical_bytes(
        self, budget: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        image = raster_frame(54)
        monkeypatch.setattr(images_service, "_MAX_PENDING_IMAGES", 1 if budget == "count" else 2)
        monkeypatch.setattr(images_service, "_MAX_PENDING_RESULT_BYTES", 2 * len(image) - (budget == "bytes"))
        first = {"type": "image_generation_call", "result": image, "revised_prompt": "first"}
        second = {**first, "id": "ig_second", "revised_prompt": "second"}
        frames = [
            _sse({"type": "response.output_item.done", "output_index": 0, "item": first}),
            _sse({"type": "response.output_item.done", "output_index": 0, "item": {**first, "id": "ig_first"}}),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "output": [first, second],
                        "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
                    },
                }
            ),
        ]
        if budget == "exact":
            await self._assert_success(frames, [(image, "first"), (image, "second")])
        else:
            await self._assert_error(frames)

    @pytest.mark.parametrize("conflict", ["id", "bytes", "null", "invalid", "failed", "incomplete", "unknown-position"])
    async def test_conflicting_completion_cannot_publish_image(self, conflict: str) -> None:
        provisional: dict[str, object] = {
            "type": "image_generation_call",
            "id": "ig_one",
            "status": "completed",
            "result": raster_frame(55),
        }
        terminal = dict(provisional)
        code = None
        if conflict == "id":
            terminal["id"] = "ig_other"
        elif conflict == "bytes":
            terminal["result"] = raster_frame(56)
        elif conflict == "null":
            terminal["result"] = None
        elif conflict == "invalid":
            terminal["result"] = "not-base64!"
        elif conflict in ("failed", "incomplete"):
            provisional["status"] = conflict
            if conflict == "failed":
                code = "content_policy_violation"
                provisional["error"] = {"code": code, "message": "blocked", "type": "invalid_request_error"}
        else:
            del terminal["id"]
            del terminal["result"]
        done: dict[str, object] = {"type": "response.output_item.done", "item": provisional}
        if conflict != "unknown-position":
            done["output_index"] = 0
        frames = [
            _sse(done),
            _sse(
                {
                    "type": "response.completed",
                    "response": {
                        "output": [terminal],
                        "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
                    },
                }
            ),
        ]
        await self._assert_error(frames, code=code)

    @pytest.mark.parametrize(
        "output", [None, {}, [None], [{}], [{"type": "message"}]], ids=["null", "object", "empty", "untyped", "changed"]
    )
    async def test_invalid_terminal_output_cannot_confirm_pending_file(self, output: object) -> None:
        item = {"type": "image_generation_call", "id": "ig_output", "result": raster_frame(60)}
        terminal = {"output": output, "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}}}
        await self._assert_error(
            [
                _sse({"type": "response.output_item.done", "output_index": 0, "item": item}),
                _sse({"type": "response.completed", "response": terminal}),
            ],
            code="invalid_response",
        )

    @pytest.mark.parametrize("first_id, last_id", [(None, None), ("early", None), (None, "late"), ("one", "two")])
    async def test_unindexed_item_needs_identity_to_disambiguate_terminal_file(
        self, first_id: str | None, last_id: str | None
    ) -> None:
        image = raster_frame(62)
        item = {"type": "image_generation_call", "result": image}
        early = {**item, "id": first_id, "revised_prompt": "early"}
        late = {**item, "id": last_id, "revised_prompt": "late"}
        terminal = {"output": [late], "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}}}
        frames = [
            _sse({"type": "response.output_item.done", "item": early}),
            _sse({"type": "response.completed", "response": terminal}),
        ]
        if first_id and last_id:
            await self._assert_success(
                frames, [(image, "late"), (image, "early")], stream_expected=[(image, "early"), (image, "late")]
            )
        else:
            await self._assert_error(frames, code="invalid_response")

    async def test_crossed_identity_cannot_merge_two_prior_slots(self) -> None:
        item = {"type": "image_generation_call", "result": raster_frame(61)}
        identified = {**item, "id": "ig_next"}
        terminal = {"output": [identified], "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}}}
        await self._assert_error(
            [
                _sse({"type": "response.output_item.done", "output_index": 0, "item": item}),
                _sse({"type": "response.output_item.done", "item": identified}),
                _sse({"type": "response.completed", "response": terminal}),
            ],
            code="invalid_response",
        )

    async def test_id_cannot_be_moved_to_free_a_position_for_another_image(self) -> None:
        early = {"type": "image_generation_call", "id": "ig_a", "result": raster_frame(70)}
        late = {"type": "image_generation_call", "id": "ig_b", "result": raster_frame(71)}
        terminal = {
            "output": [{"type": "image_generation_call", "id": "ig_a"}, late],
            "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
        }
        await self._assert_error(
            [
                _sse({"type": "response.output_item.done", "output_index": 1, "item": early}),
                _sse({"type": "response.completed", "response": terminal}),
            ],
            code="invalid_response",
        )

    async def test_done_after_item_failure_preserves_cause(self) -> None:
        failed = {
            "type": "image_generation_call",
            "status": "failed",
            "error": {"code": "content_policy_violation", "message": "blocked"},
        }
        await self._assert_error(
            [_sse({"type": "response.output_item.done", "item": failed}), "data: [DONE]\n\n"],
            usage_known=False,
            code="content_policy_violation",
        )

    async def test_terminal_failure_survives_transport_shutdown(self) -> None:
        async def rejected() -> AsyncIterator[str]:
            response = {
                "error": {"code": "rate_limit_exceeded", "message": "slow down"},
                "tool_usage": {"image_gen": {"input_tokens": 9, "output_tokens": 26}},
            }
            yield _sse({"type": "response.failed", "response": response})
            raise ConnectionResetError("closed after failure")

        captured: dict[str, object] = {}
        response, error = await images_service.collect_responses_stream_for_images(rejected(), captured=captured)
        assert response is None and error and error["error"]["code"] == "rate_limit_exceeded"
        assert (captured["image_input_tokens"], captured["image_output_tokens"]) == (9, 26)

    @pytest.mark.parametrize("terminal", [{}, {"response": None}, {"response": []}], ids=["missing", "null", "list"])
    async def test_completion_without_response_object_does_not_confirm_image(self, terminal: dict[str, object]) -> None:
        item = {"type": "image_generation_call", "status": "completed", "result": raster_frame(57)}
        frames = [
            _sse({"type": "response.output_item.done", "output_index": 0, "item": item}),
            _sse({"type": "response.completed", **terminal}),
        ]
        await self._assert_error(frames, usage_known=False)


class TestStreamingCapturesResponseId:
    @pytest.mark.asyncio
    async def test_translate_populates_captured_response_id(self) -> None:
        upstream_events = [
            _sse({"type": "response.created", "response": {"id": "resp_stream_id"}}),
            _sse(
                {
                    "type": "response.image_generation_call.partial_image",
                    "item_id": "ig_zz",
                    "output_index": 0,
                    "partial_image_b64": raster_frame(7),
                    "partial_image_index": 0,
                    "size": "1024x1024",
                    "quality": "low",
                    "background": "opaque",
                    "output_format": "png",
                    "sequence_number": 1,
                }
            ),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_zz",
                        "status": "completed",
                        "result": raster_frame(8),
                    },
                }
            ),
            _sse(
                {
                    "type": "response.completed",
                    "response": {"id": "resp_stream_id", "tool_usage": {"image_gen": {"input_tokens": 1}}},
                }
            ),
        ]
        captured: dict[str, object] = {}
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(
                _stream(upstream_events), captured=captured
            )
        ]
        # translator must reach a terminal event before captured is read by
        # the caller; the response_id is captured on the first event whose
        # ``response.id`` is present (typically ``response.created``).
        assert captured.get("response_id") == "resp_stream_id"
        events = _events_from_translated_stream(translated_blocks)
        assert any(e["type"] == "image_generation.completed" for e in events)


# ---------------------------------------------------------------------------
# Misc utilities
# ---------------------------------------------------------------------------


class TestDecodeDataUrl:
    def test_round_trip(self) -> None:
        raw = b"hello world"
        encoded = base64.b64encode(raw).decode("ascii")
        decoded, mime = images_service.decode_data_url(f"data:image/png;base64,{encoded}")
        assert decoded == raw
        assert mime == "image/png"

    def test_rejects_non_data_url(self) -> None:
        with pytest.raises(ValueError):
            images_service.decode_data_url("https://example.com/x.png")

    def test_rejects_invalid_base64(self) -> None:
        with pytest.raises(ValueError):
            images_service.decode_data_url("data:image/png;base64,!!!")


class TestStreamingEditEventNames:
    @pytest.mark.asyncio
    async def test_translator_emits_image_edit_events_when_is_edit_true(self) -> None:
        """``/v1/images/edits`` callers must receive ``image_edit.*`` events,
        not ``image_generation.*``, to match the canonical OpenAI Images
        streaming vocabulary that SDKs listen for.
        """
        upstream_events = [
            _sse(
                {
                    "type": "response.image_generation_call.partial_image",
                    "item_id": "ig_e",
                    "output_index": 0,
                    "partial_image_b64": raster_frame(9),
                    "partial_image_index": 0,
                    "size": "1024x1024",
                    "quality": "low",
                    "background": "auto",
                    "output_format": "png",
                }
            ),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_e",
                        "status": "completed",
                        "result": raster_frame(10),
                    },
                }
            ),
            _sse({"type": "response.completed", "response": {"id": "resp_e"}}),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(
                _stream(upstream_events), is_edit=True
            )
        ]
        events = _events_from_translated_stream(translated_blocks)
        types = [e["type"] for e in events]
        assert "image_edit.partial_image" in types
        assert "image_edit.completed" in types
        # Must NOT emit the generation event names on the edits path.
        assert not any(t.startswith("image_generation.") for t in types)


class TestStreamingCreatedAtAndUsageDetails:
    @pytest.mark.asyncio
    async def test_partial_and_completed_events_include_created_at(self) -> None:
        """OpenAI Images stream event schemas expose ``created_at`` on
        both partial and completed events. We synthesize a value when
        upstream omits it.
        """
        upstream_events = [
            _sse(
                {
                    "type": "response.image_generation_call.partial_image",
                    "item_id": "ig_t",
                    "output_index": 0,
                    "partial_image_b64": raster_frame(11),
                    "partial_image_index": 0,
                    "size": "1024x1024",
                }
            ),
            _sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": {
                        "type": "image_generation_call",
                        "id": "ig_t",
                        "status": "completed",
                        "result": raster_frame(12),
                    },
                }
            ),
            _sse({"type": "response.completed", "response": {"id": "resp_t"}}),
        ]
        translated_blocks = [
            block
            async for block in images_service.translate_responses_stream_to_images_stream(_stream(upstream_events))
        ]
        events = _events_from_translated_stream(translated_blocks)
        for e in events:
            if e["type"] in ("image_generation.partial_image", "image_generation.completed"):
                assert isinstance(e.get("created_at"), int) and e["created_at"] > 0


class TestUsageDetailPreservation:
    async def test_input_and_output_tokens_details_are_forwarded(self) -> None:
        upstream = {
            "status": "completed",
            "output": [
                {
                    "type": "image_generation_call",
                    "status": "completed",
                    "result": raster_frame(6),
                }
            ],
            "tool_usage": {
                "image_gen": {
                    "input_tokens": 11,
                    "output_tokens": 22,
                    "total_tokens": 33,
                    "input_tokens_details": {"text_tokens": 11, "image_tokens": 0},
                    "output_tokens_details": {"image_tokens": 22},
                }
            },
        }
        result = await images_service.images_response_from_responses(_as_mapping(upstream))
        response = _image_response(result)
        assert response.usage is not None
        assert response.usage.input_tokens_details == {"text_tokens": 11, "image_tokens": 0}
        assert response.usage.output_tokens_details == {"image_tokens": 22}
