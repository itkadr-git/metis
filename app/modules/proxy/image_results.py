from __future__ import annotations

import base64
import json
import struct
from io import BytesIO
from typing import Final

from anyio import to_thread
from PIL import Image

from app.core.clients.proxy import MAX_NATIVE_IMAGE_BYTES, MAX_SSE_EVENT_BYTES
from app.core.openai.images import V1ImageResponse, V1ImageUsage
from app.modules.proxy.inline_images import image_worker_limiter

_MAX_FRAME_PIXELS: Final = 16_777_216
_FORMATS: Final = ("PNG", "JPEG", "WEBP")
_PNG_END: Final = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def verify_png_chunks(image: Image.Image, data: bytes) -> None:
    if not data.endswith(_PNG_END):
        raise ValueError("Expected a complete PNG")
    image.verify()


def verified_raster_size(data: bytes, *, max_pixels: int) -> tuple[str, tuple[int, int]]:
    with Image.open(BytesIO(data), formats=_FORMATS) as image:
        if image.width * image.height > max_pixels:
            raise Image.DecompressionBombError("Raster exceeds the pixel budget")
        if not image.format or getattr(image, "is_animated", False):
            raise ValueError("Expected a still raster")
        if image.format != "PNG":
            image.load()
            return image.format.lower(), image.size
        verify_png_chunks(image, data)
    # PNG verify() checks chunk CRCs, not the compressed pixel data, and consumes the stream.
    with Image.open(BytesIO(data), formats=["PNG"]) as png:
        png.load()
        return "png", png.size


def verified_raster(data: bytes, *, max_pixels: int) -> tuple[str, int]:
    fmt, (width, height) = verified_raster_size(data, max_pixels=max_pixels)
    return fmt, width * height


def _raster_format(encoded: str, max_encoded_bytes: int = MAX_SSE_EVENT_BYTES) -> str | None:
    if not encoded or len(encoded) > max_encoded_bytes:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
        fmt, _ = verified_raster(data, max_pixels=_MAX_FRAME_PIXELS)
        return fmt
    except (
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        IndexError,
        OverflowError,
        struct.error,
        Image.DecompressionBombError,
    ):
        return None


async def stream_image_format(encoded: str) -> str | None:
    return await to_thread.run_sync(_raster_format, encoded, limiter=image_worker_limiter())


def _native_image_body(body: bytes) -> tuple[bytes | None, V1ImageUsage | None]:
    usage = None
    if len(body) > MAX_NATIVE_IMAGE_BYTES:
        return None, None
    try:
        raw = json.loads(body)
        if not isinstance(raw, dict):
            return None, None
        if raw.get("usage") is not None:
            usage = V1ImageUsage.model_validate(raw["usage"])
        if raw.get("error") is not None or raw.get("status") not in (None, "completed"):
            return None, usage
        items = raw.get("data")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            return None, usage
        item = items[0]
        if item.get("error") is not None or item.get("status") not in (None, "completed"):
            return None, usage
        result = V1ImageResponse.model_validate(raw)
        actual = _raster_format(result.data[0].b64_json, MAX_NATIVE_IMAGE_BYTES)
        if actual is None:
            return None, usage
        removed_link = False
        for fields in (raw, item):
            for name in tuple(fields):
                normalized = name.replace("_", "").replace("-", "").lower()
                if normalized in {"url", "imageurl", "downloadurl", "signedurl", "previewurl", "thumbnailurl"}:
                    del fields[name]
                    removed_link = True
        if not removed_link and raw.get("output_format") == actual and item.get("output_format", actual) == actual:
            return body, usage
        raw["output_format"] = actual
        if "output_format" in item:
            item["output_format"] = actual
        return json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), usage
    except (ValueError, RecursionError, OverflowError):
        return None, usage


async def validate_native_image_body(body: bytes) -> tuple[bytes | None, V1ImageUsage | None]:
    return await to_thread.run_sync(_native_image_body, body, limiter=image_worker_limiter())
