from __future__ import annotations

import base64
import struct
from collections.abc import Buffer, Iterator
from io import BytesIO
from typing import Final

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from PIL import Image

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesCompactRequest, ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping

INLINE_IMAGE_MAX_BYTES: Final = 5_000_000
INLINE_IMAGE_MAX_ENCODED: Final = -(-INLINE_IMAGE_MAX_BYTES // 3) * 4
_MAX_FRAME_PIXELS: Final = 8_294_400
_MAX_REQUEST_PIXELS: Final = 2 * _MAX_FRAME_PIXELS
_MAX_REQUEST_BYTES: Final = 4 * INLINE_IMAGE_MAX_BYTES
_MAX_GIF_PARTS: Final = 32
_IMAGE_WORKERS = RunVar[CapacityLimiter]("codex_image_workers")


def image_worker_limiter() -> CapacityLimiter:
    limiter = _IMAGE_WORKERS.get(None)
    if limiter is None:
        limiter = CapacityLimiter(2)
        _IMAGE_WORKERS.set(limiter)
    return limiter


def _invalid_image() -> ClientPayloadError:
    return ClientPayloadError(
        "Invalid inline GIF. Send a valid PNG, JPEG or WebP image.", param="input", code="invalid_image"
    )


def _too_large() -> ClientPayloadError:
    return ClientPayloadError(
        "Inline GIF exceeds image limits. Reduce the image size or send fewer images.",
        param="input",
        code="payload_too_large",
    )


def _gif_start(url: str) -> int | None:
    if url[:5].lower() != "data:":
        return None
    comma = url.find(",", 5, 256)
    header = url[5 : comma if comma >= 0 else 256].lower()
    if comma >= 0 and header.endswith(";base64"):
        if header.partition(";")[0] == "image/gif" or url.startswith(("R0lGODdh", "R0lGODlh"), comma + 1):
            return comma + 1
    elif header.partition(";")[0] == "image/gif":
        raise _invalid_image()
    return None


def _gif_urls(value: JsonValue) -> Iterator[tuple[str, int]]:
    if isinstance(value, list):
        children = value
    elif is_json_mapping(value):
        if value.get("type") == "input_image" and isinstance(url := value.get("image_url"), str):
            start = _gif_start(url)
            if start is not None:
                yield url, start
        children = value.values()
    else:
        return
    for child in children:
        yield from _gif_urls(child)


def _frame_pixels(data: bytes, remaining: int) -> int:
    # Pillow may allocate a disposal buffer while opening frame zero, before load().
    if len(data) < 13 or not data.startswith((b"GIF87a", b"GIF89a")):
        raise _invalid_image()
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    if not width or not height:
        raise _invalid_image()
    if width * height > remaining:
        raise _too_large()
    pos = 13 + ((6 << (flags & 7)) if flags & 128 else 0)
    while pos < len(data) and data[pos] == 0x21:
        pos += 2
        while pos < len(data) and data[pos]:
            pos += 1 + data[pos]
        pos += 1
    if pos + 10 > len(data) or data[pos] != 0x2C:
        raise _invalid_image()
    left, top, frame_width, frame_height = struct.unpack_from("<4H", data, pos + 1)
    if not frame_width or not frame_height:
        raise _invalid_image()
    pixels = max(width, left + frame_width) * max(height, top + frame_height)
    if pixels > remaining:
        raise _too_large()
    return pixels


class _PngBuffer(BytesIO):
    def write(self, data: Buffer, /) -> int:
        if self.tell() + memoryview(data).nbytes > INLINE_IMAGE_MAX_BYTES:
            raise _too_large()
        return super().write(data)


def gif_first_frame(url: str, start: int, remaining: int) -> tuple[str, int, int]:
    try:
        data = base64.b64decode(url[start:], validate=True)
        if len(data) > INLINE_IMAGE_MAX_BYTES:
            raise _too_large()
        pixels = _frame_pixels(data, min(_MAX_FRAME_PIXELS, remaining))
        with Image.open(BytesIO(data), formats=["GIF"]) as image:
            if image.width * image.height != pixels:
                raise _invalid_image()
            with image.convert("RGBA") as frame, _PngBuffer() as output:
                frame.info.clear()
                frame.save(output, format="PNG")
                png = output.getvalue()
    except ClientPayloadError:
        raise
    except Image.DecompressionBombError:
        raise _too_large() from None
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, OverflowError, struct.error):
        raise _invalid_image() from None
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii"), len(png), pixels


def _replace_urls(value: JsonValue, replacements: dict[str, tuple[str, int]]) -> JsonValue:
    if isinstance(value, list):
        items = None
        for index, child in enumerate(value):
            updated = _replace_urls(child, replacements)
            if updated is not child:
                if items is None:
                    items = list(value)
                items[index] = updated
        return value if items is None else items
    if not is_json_mapping(value):
        return value
    fields = None
    for key, child in value.items():
        if (
            key == "image_url"
            and value.get("type") == "input_image"
            and isinstance(child, str)
            and child in replacements
        ):
            updated = replacements[child][0]
        else:
            updated = _replace_urls(child, replacements)
        if updated is not child:
            if fields is None:
                fields = dict(value)
            fields[key] = updated
    return value if fields is None else fields


def _normalize_input(value: JsonValue) -> JsonValue:
    replacements: dict[str, tuple[str, int]] = {}
    pixels_left = _MAX_REQUEST_PIXELS
    input_left = output_left = _MAX_REQUEST_BYTES
    for count, (url, start) in enumerate(_gif_urls(value), 1):
        length = len(url) - start
        if count > _MAX_GIF_PARTS or length > INLINE_IMAGE_MAX_ENCODED:
            raise _too_large()
        padding = 2 if url.endswith("==") else int(url.endswith("="))
        input_left -= max(0, length // 4 * 3 - padding)
        if input_left < 0:
            raise _too_large()
        if url not in replacements:
            png, size, pixels = gif_first_frame(url, start, pixels_left)
            replacements[url] = png, size
            pixels_left -= pixels
        output_left -= replacements[url][1]
        if output_left < 0:
            raise _too_large()
    return _replace_urls(value, replacements)


async def normalize_inline_gifs[T: (ResponsesRequest, ResponsesCompactRequest)](payload: T) -> T:
    if next(_gif_urls(payload.input), None) is None:
        return payload
    updated = await to_thread.run_sync(_normalize_input, payload.input, limiter=image_worker_limiter())
    result = payload.model_copy(update={"input": updated})
    # The replay guard ties raw tool ids to the original input list by identity.
    if isinstance(result, ResponsesRequest) and payload.input is result._codex_lb_raw_tool_output_input_ref:
        if isinstance(updated, list):
            result._codex_lb_raw_tool_output_input_ref = updated
    return result
