from __future__ import annotations

import base64
import json
import threading
from io import BytesIO
from typing import Any
from unittest.mock import Mock

import pytest
from PIL import Image

from app.core.openai.exceptions import ClientPayloadError
from app.core.utils.image_privacy import image_safe_error, image_safe_error_event, image_safe_trace
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources import gemini_tools
from app.modules.model_sources.gemini_mapping import GEMINI_API_BASE, gemini_source_id
from app.modules.model_sources.gemini_tools import GeminiToolHistory
from app.modules.proxy import gemini_input
from tests.fixtures.image_frames import raster_frame
from tests.unit.test_gemini_tools import _SCOPE, _event, _part, _request, _result

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _source() -> ModelSource:
    return ModelSource(
        id=_SCOPE.source_id,
        kind="gemini_api",
        base_url=GEMINI_API_BASE,
        supports_chat_completions=False,
        is_enabled=True,
        supports_responses=True,
        models=[
            ModelSourceModel(
                model=_SCOPE.public_model,
                is_enabled=True,
                supports_vision=True,
                supports_tools=True,
                supports_streaming=True,
                raw_metadata_json=json.dumps({"upstream_model": _SCOPE.upstream_model}),
            )
        ],
    )


def _image(index: int, fmt: str = "png") -> dict[str, Any]:
    return {"type": "input_image", "image_url": f"data:image/{fmt};base64,{raster_frame(index, fmt)}"}


def _user(*parts: Any) -> dict[str, Any]:
    return {"role": "user", "content": list(parts)}


async def _prepare(*items: Any, source: ModelSource | None = None, history: GeminiToolHistory | None = None):
    return await gemini_input.prepare_gemini_request(
        history or GeminiToolHistory(), _SCOPE, _request(input=list(items), stream=True), source=source or _source()
    )


@pytest.mark.parametrize("fmt", ["png", "jpeg", "webp"])
async def test_exact_bytes_and_no_image_content_in_traces(fmt: str) -> None:
    image = _image(13, fmt)
    user = _user(image, {"type": "input_text", "text": "private-label"}, image)
    before = json.dumps(user)
    turn = await _prepare(user)
    expected = {"inlineData": {"mimeType": f"image/{fmt}", "data": raster_frame(13, fmt)}}
    assert turn.contents == [{"role": "user", "parts": [expected, {"text": "private-label"}, expected]}]
    assert json.dumps(user) == before
    for value in (
        repr(turn),
        image_safe_trace(before),
        image_safe_trace(json.dumps(turn.body)),
        image_safe_error(json.dumps(turn.body)),
    ):
        assert raster_frame(13, fmt) not in value and "private-label" not in value


@pytest.mark.parametrize("field", ["inlineData", "inline_data"])
async def test_native_image_redacted_in_nested_stream_error(field: str) -> None:
    message = json.dumps({field: {"data": "private-marker", "mimeType": "image/png"}})
    block = format_sse_event(
        {"type": "response.failed", "response": {"error": {"message": message, "code": "invalid_image"}}}
    )
    cleaned = image_safe_error_event(block)
    assert "private-marker" not in cleaned and "private-marker" not in image_safe_trace(message)
    assert parse_sse_data_json(cleaned) == {
        "type": "response.failed",
        "response": {"error": {"message": image_safe_error(message), "code": "invalid_image"}},
    }


async def test_only_user_inline_images_and_no_raw_wire_injection() -> None:
    history = GeminiToolHistory()
    photo = _image(1)
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, _request(input=[_user(photo)]))
    for items in (
        [_user({"inlineData": {"data": "private-marker", "mimeType": "image/png"}})],
        [{"role": "developer", "content": [photo]}, _user(photo)],
        [_user(photo), {"role": "assistant", "content": [photo]}, _user(photo)],
        [_user({**photo, "file_id": "file-x"})],
        [_user({**photo, "detail": "original"})],
        [_user({**photo, "image_url": "https://example.invalid/private-marker"})],
        [_user({**photo, "image_url": "sediment://private-marker"})],
    ):
        with pytest.raises(ClientPayloadError) as caught:
            await _prepare(*items, history=history)
        assert "private-marker" not in str(caught.value) and "base64" not in repr(caught.value.args)
    await _prepare(_user(photo), history=history)


@pytest.mark.parametrize("bad", ["empty", "bad-base64", "truncated", "mime", "svg", "invalid-gif", "animated-png"])
async def test_invalid_images_are_rejected_safely(bad: str) -> None:
    encoded = raster_frame(1)
    if bad == "animated-png":
        with Image.new("RGB", (2, 2), "red") as first, Image.new("RGB", (2, 2), "blue") as last, BytesIO() as data:
            first.save(data, "PNG", save_all=True, append_images=[last], duration=100)
            encoded = base64.b64encode(data.getvalue()).decode()
    url = {
        "empty": "data:image/png;base64,",
        "bad-base64": "data:image/png;base64,private-marker!",
        "truncated": f"data:image/png;base64,{encoded[:-8]}",
        "mime": f"data:image/jpeg;base64,{encoded}",
        "svg": f"data:image/svg+xml;base64,{encoded}",
        "invalid-gif": "data:image/gif;base64,R0lGODlhAAAAAA==",
        "animated-png": f"data:image/png;base64,{encoded}",
    }[bad]
    with pytest.raises(ClientPayloadError) as caught:
        await _prepare(_user({"type": "input_image", "image_url": url}))
    assert caught.value.code == "invalid_image" and caught.value.param
    assert "private-marker" not in str(caught.value) and "Gif" not in str(caught.value)


async def test_signed_step_binds_exact_media_and_allows_later_images() -> None:
    history = GeminiToolHistory()
    first, changed = _user(_image(1)), _user(_image(2))
    turn = await _prepare(first, history=history)
    stage = history.stage(turn, _event(_part()))
    history.commit(_SCOPE, stage)
    (call,) = json.loads(json.dumps(stage.output))
    result = _result(call)
    with pytest.raises(ClientPayloadError) as caught:
        await _prepare(changed, call, result, history=history)
    assert caught.value.code == "invalid_tool_call_history"
    replay = await _prepare(first, call, result, changed, history=history)
    assert replay.contents[0] == turn.contents[0]
    assert replay.contents[-1] == (await _prepare(changed)).contents[0]
    assert raster_frame(1) not in repr(history) and raster_frame(1) not in repr(stage)


async def test_same_mapping_cannot_serve_a_second_project() -> None:
    from dataclasses import replace

    source = _source()
    second = replace(_SCOPE.owner, provider_project_id="second-project")
    assert source.id != gemini_source_id("second-project")
    _SCOPE.require_mapping(source, stream=True, vision=True, tools=False)
    with pytest.raises(ClientPayloadError):
        replace(_SCOPE, owner=second).require_mapping(source, stream=True, vision=True, tools=False)


@pytest.mark.parametrize(
    "field", ["source", "kind", "disabled", "responses", "model", "enabled", "vision", "upstream", "stream", "tools"]
)
async def test_unavailable_mapping_stops_before_decode(field: str, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source()
    row = source.models[0]
    target, name, value = {
        "source": (source, "id", "other"),
        "kind": (source, "kind", "openai_compatible"),
        "disabled": (source, "is_enabled", False),
        "responses": (source, "supports_responses", False),
        "model": (row, "model", "other"),
        "enabled": (row, "is_enabled", False),
        "vision": (row, "supports_vision", False),
        "upstream": (row, "raw_metadata_json", "{}"),
        "stream": (row, "supports_streaming", False),
        "tools": (row, "supports_tools", False),
    }[field]
    setattr(target, name, value)
    monkeypatch.setattr(Image, "open", Mock(side_effect=AssertionError("unexpected decode")))
    with pytest.raises(ClientPayloadError) as caught:
        await _prepare(_user(_image(2)), source=source)
    assert caught.value.code == "gemini_vision_unsupported"


async def test_recheck_revocation_and_decode_once_off_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source()
    threads: list[int] = []
    original = gemini_input.verified_raster

    def verify(*args, **kwargs):
        threads.append(threading.get_ident())
        return original(*args, **kwargs)

    run = gemini_input.to_thread.run_sync

    async def revoke(*args, **kwargs):
        result = await run(*args, **kwargs)
        source.models[0].supports_vision = False
        return result

    monkeypatch.setattr(gemini_input, "verified_raster", verify)
    monkeypatch.setattr(gemini_input.to_thread, "run_sync", revoke)
    with pytest.raises(ClientPayloadError) as caught:
        await _prepare(_user(_image(4), _image(4)), source=source)
    assert caught.value.code == "gemini_vision_unsupported"
    assert len(threads) == 1 and threads[0] != threading.get_ident()


async def test_image_replaced_during_decode_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    request = _request(input=[_user(_image(1))])
    run = gemini_input.to_thread.run_sync

    async def replace(*args, **kwargs):
        result = await run(*args, **kwargs)
        request.input = [_user(_image(2))]
        return result

    monkeypatch.setattr(gemini_input.to_thread, "run_sync", replace)
    with pytest.raises(ClientPayloadError) as caught:
        await gemini_input.prepare_gemini_request(GeminiToolHistory(), _SCOPE, request, source=_source())
    assert caught.value.code == "invalid_image"


async def test_text_without_vision_skips_image_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source()
    source.models[0].supports_vision = False
    monkeypatch.setattr(gemini_input, "image_worker_limiter", Mock(side_effect=AssertionError("unexpected worker")))
    turn = await _prepare(_user({"type": "input_text", "text": "hello"}), source=source)
    assert turn.contents == [{"role": "user", "parts": [{"text": "hello"}]}]


async def test_serialized_budget_includes_image_and_request_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    user = _user(_image(1))
    turn = await _prepare(user)
    limit = len(json.dumps(turn.body, separators=(",", ":")).encode())
    monkeypatch.setattr(gemini_tools, "_MAX_HISTORY_BYTES", limit)
    assert (await _prepare(user)).body == turn.body
    monkeypatch.setattr(gemini_tools, "_MAX_HISTORY_BYTES", limit - 1)
    with pytest.raises(ClientPayloadError):
        await _prepare(user)


@pytest.mark.parametrize("bound", ["encoded", "decoded", "pixels", "total_pixels", "input", "output", "count"])
async def test_image_limits_include_replayed_occurrences(monkeypatch: pytest.MonkeyPatch, bound: str) -> None:
    size = len(base64.b64decode(raster_frame(2)))
    name, limit = {
        "encoded": ("INLINE_IMAGE_MAX_ENCODED", 8),
        "decoded": ("INLINE_IMAGE_MAX_BYTES", size - 1),
        "pixels": ("_MAX_FRAME_PIXELS", 63),
        "total_pixels": ("_MAX_REQUEST_PIXELS", 100),
        "input": ("_MAX_INPUT_BYTES", 2 * size - 1),
        "output": ("_MAX_OUTPUT_BYTES", 2 * size - 1),
        "count": ("_MAX_IMAGES", 1),
    }[bound]
    monkeypatch.setattr(gemini_input, name, limit)
    if bound in ("encoded", "decoded", "count"):
        monkeypatch.setattr(Image, "open", Mock(side_effect=AssertionError("decoded before preflight")))
    with pytest.raises(ClientPayloadError) as caught:
        await _prepare(_user(_image(2), _image(3 if bound == "total_pixels" else 2)))
    assert caught.value.code == "payload_too_large"
