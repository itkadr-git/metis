from __future__ import annotations

import base64
import json
from io import BytesIO

import pytest
from PIL import Image

from app.modules.proxy import image_results
from tests.fixtures.image_frames import raster_frame

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _body(encoded: str) -> bytes:
    return json.dumps({"created": 1, "output_format": "png", "data": [{"b64_json": encoded}]}).encode()


async def test_native_image_uses_its_own_larger_budget():
    with Image.new("RGBA", (2048, 2048), (1, 80, 145, 0)) as image, BytesIO() as data:
        image.save(data, format="PNG", compress_level=0)
        encoded = base64.b64encode(data.getbuffer()).decode("ascii")
    body = _body(encoded)
    assert image_results.MAX_SSE_EVENT_BYTES < len(encoded) < len(body) < image_results.MAX_NATIVE_IMAGE_BYTES
    assert await image_results.stream_image_format(encoded) is None
    result, usage = await image_results.validate_native_image_body(body)
    assert result is body and usage is None


@pytest.mark.parametrize("declared", ["png", "jpeg"])
async def test_native_inline_delivery_removes_provider_links(declared):
    body = json.loads(_body(raster_frame(50)))
    link = "https://example.invalid/short-lived-image"
    body.update(output_format=declared, signedUrl=link, quality="high", usage={"input_tokens": 9})
    body["data"][0].update(id="image_1", url=link, download_url=link, image_url=link, previewUrl=link)
    result, usage = await image_results.validate_native_image_body(json.dumps(body).encode())
    assert result is not None and link.encode() not in result
    assert usage is not None and usage.input_tokens == 9
    assert json.loads(result) == {
        "created": 1,
        "output_format": "png",
        "quality": "high",
        "usage": {"input_tokens": 9},
        "data": [{"b64_json": raster_frame(50), "id": "image_1"}],
    }


async def test_native_body_ceiling_is_inclusive(monkeypatch):
    body = _body(raster_frame(2))
    monkeypatch.setattr(image_results, "MAX_NATIVE_IMAGE_BYTES", len(body))
    assert await image_results.validate_native_image_body(body) == (body, None)
    assert await image_results.validate_native_image_body(body + b" ") == (None, None)


@pytest.mark.parametrize("fmt", ["png", "webp", "jpeg"])
async def test_decoder_rejects_truncation_and_excess_pixels(monkeypatch, fmt):
    encoded = raster_frame(1, fmt)
    corrupt = base64.b64encode(base64.b64decode(encoded)[:-10]).decode("ascii")
    assert await image_results.validate_native_image_body(_body(corrupt)) == (None, None)
    monkeypatch.setattr(image_results, "_MAX_FRAME_PIXELS", 63)
    assert await image_results.validate_native_image_body(_body(encoded)) == (None, None)
    assert await image_results.stream_image_format(encoded) is None
