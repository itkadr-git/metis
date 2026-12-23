from __future__ import annotations

import base64
import struct
import threading
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.modules.proxy import inline_images as images

pytestmark = pytest.mark.asyncio


def _url(data: bytes, mime: str = "image/gif") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _static_gif(color: str = "red") -> bytes:
    with Image.new("RGB", (5, 3), color) as image, BytesIO() as data:
        image.save(data, "GIF")
        return data.getvalue()


def _request(*urls: str) -> ResponsesRequest:
    parts = [{"type": "input_image", "image_url": url, "detail": "low"} for url in urls]
    return ResponsesRequest.model_validate({"model": "gpt-5.4", "instructions": "", "input": parts})


async def test_plain_images_urls_and_text_are_noop(monkeypatch):
    monkeypatch.setattr(images.to_thread, "run_sync", Mock(side_effect=AssertionError("unexpected worker")))
    request = _request("data:image/webp;base64,UklaRg==", "https://example.com/image.gif", "sediment://opaque")
    request.instructions = _url(_static_gif())
    assert await images.normalize_inline_gifs(request) is request


async def test_one_worker_decode_for_repeats_keeps_history_and_replay_evidence(monkeypatch):
    url = _url(_static_gif())
    call = {"role": "tool", "tool_call_id": "call_1", "id": 42, "content": "done"}
    image = {"type": "input_image", "image_url": url, "detail": "high"}
    output = {"type": "function_call_output", "call_id": "call_2", "output": [image]}
    request = ResponsesRequest.model_validate(
        {"model": "gpt-5.4", "instructions": url, "input": [call, image, output], "prompt_cache_key": "thread"}
    )
    before = request.model_dump_json()
    original_open = images.Image.open
    threads = []

    def record(*args, **kwargs):
        threads.append(threading.get_ident())
        return original_open(*args, **kwargs)

    monkeypatch.setattr(images.Image, "open", record)
    converted = await images.normalize_inline_gifs(request)
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert request.model_dump_json() == before and converted is not request
    assert converted.instructions == url and converted.prompt_cache_key == "thread"
    assert converted.input is converted._codex_lb_raw_tool_output_input_ref
    replay = converted.to_replay_safety_payload()["input"]
    assert isinstance(replay, list) and isinstance(replay[0], dict) and replay[0]["id"] == 42
    assert isinstance(converted.input, list) and isinstance(request.input, list)
    assert converted.input[0] is request.input[0]
    _, part, result = converted.model_dump()["input"]
    assert part == result["output"][0]
    assert part["detail"] == "high"
    assert part["image_url"].startswith("data:image/png;base64,")
    assert await images.normalize_inline_gifs(converted) is converted


async def test_wrong_mime_and_broken_tail_keep_readable_frame_zero():
    data = _static_gif()
    assert data.startswith(b"GIF87a")
    urls = [
        _url(data, "image/png"),
        _url(data[:-1] + b"\xff;"),
        _url(data).replace("image/gif;base64", "IMAGE/GIF;BASE64"),
    ]
    request = await images.normalize_inline_gifs(_request(*urls))
    first, second, third = request.model_dump()["input"]
    assert first == second == third
    with Image.open(BytesIO(base64.b64decode(first["image_url"].split(",")[1], validate=True))) as png:
        assert (png.format, png.size, png.getpixel((1, 1))) == ("PNG", (5, 3), (255, 0, 0, 255))


@pytest.mark.parametrize(
    "url", ["data:image/gif;base64,", "data:image/gif,not-encoded", _url(b"\x89PNG"), _url(_static_gif()[:-9])]
)
async def test_bad_gif_is_a_safe_client_error(url):
    with pytest.raises(ClientPayloadError) as caught:
        await images.normalize_inline_gifs(_request(url))
    assert caught.value.param == "input" and caught.value.code == "invalid_image"
    assert str(caught.value) == "Invalid inline GIF. Send a valid PNG, JPEG or WebP image."


async def test_bounds_checked_before_decoder_and_encoded_limit_before_base64(monkeypatch):
    monkeypatch.setattr(images.Image, "open", Mock(side_effect=AssertionError("unexpected GIF decoder")))
    screen = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
    large_frame = screen + b"," + struct.pack("<4HB", 4000, 4000, 1, 1, 0)
    for url in (_url(large_frame), _url(b"X" * (images.INLINE_IMAGE_MAX_BYTES + 1))):
        with pytest.raises(ClientPayloadError) as caught:
            await images.normalize_inline_gifs(_request(url))
        assert caught.value.code == "payload_too_large"
    monkeypatch.setattr(images.base64, "b64decode", Mock(side_effect=AssertionError("unexpected base64 decoder")))
    with pytest.raises(ClientPayloadError) as caught:
        await images.normalize_inline_gifs(
            _request("data:image/gif;base64," + "X" * (images.INLINE_IMAGE_MAX_ENCODED + 1))
        )
    assert caught.value.code == "payload_too_large"


@pytest.mark.parametrize("budget", ["frame", "pixels", "png_bytes", "total_output", "total_input", "parts"])
async def test_gif_request_budgets_include_expansion_and_replays(monkeypatch, budget):
    data = _static_gif()
    url = _url(data)
    once = await images.normalize_inline_gifs(_request(url))
    size = len(base64.b64decode(once.model_dump()["input"][0]["image_url"].split(",")[1]))
    assert size > len(data)
    urls = [url, url]
    if budget == "frame":
        monkeypatch.setattr(images, "_MAX_FRAME_PIXELS", 14)
    elif budget == "pixels":
        monkeypatch.setattr(images, "_MAX_REQUEST_PIXELS", 15)
        await images.normalize_inline_gifs(_request(*urls))
        urls.append(_url(_static_gif("blue")))
    elif budget == "png_bytes":
        monkeypatch.setattr(images, "INLINE_IMAGE_MAX_BYTES", size - 1)
    elif budget == "total_output":
        monkeypatch.setattr(images, "_MAX_REQUEST_BYTES", 2 * size - 1)
    elif budget == "total_input":
        urls = [_url(data + bytes(2 * size))]
        monkeypatch.setattr(images, "_MAX_REQUEST_BYTES", 2 * size)
    else:
        monkeypatch.setattr(images, "_MAX_GIF_PARTS", 1)
    with pytest.raises(ClientPayloadError) as caught:
        await images.normalize_inline_gifs(_request(*urls))
    assert caught.value.code == "payload_too_large"
