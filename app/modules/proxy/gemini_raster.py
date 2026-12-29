from __future__ import annotations

import base64
import re
import struct
from io import BytesIO
from typing import Final

from anyio import to_thread
from PIL import Image, ImageDraw

from app.modules.proxy.image_results import verified_raster
from app.modules.proxy.inline_images import image_worker_limiter

_MAX_ENCODED: Final = 16 * 1024 * 1024
_MAX_PIXELS: Final = 16_777_216
_PROBE_SIZE: Final = 128
_ANALYSIS_SIZE: Final = 64
_JPEG_SCAN_MARKER: Final = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")
_GENERATE_PROMPT: Final = (
    "Create a square image with a solid white background and one solid red square in the exact center. "
    "The red square should be half the canvas width and half the canvas height. "
    "Keep its edges parallel to the canvas edges. Use no other colors, objects, text, borders, or shadows."
)
_EDIT_PROMPT: Final = (
    "Change only the solid red square to solid blue. Keep its size, shape and position, "
    "and leave the square white background unchanged."
)


def _complete_jpeg(data: bytes) -> bool:
    pos = 2
    in_scan = False
    while pos < len(data):
        if in_scan:
            match = _JPEG_SCAN_MARKER.search(data, pos)
            if match is None:
                return False
            pos = match.end() - 1
        else:
            if data[pos] != 0xFF:
                return False
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos == len(data):
                return False
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            return pos == len(data)
        if marker == 0x00 or 0xD0 <= marker <= 0xD8 or pos + 2 > len(data):
            return False
        length = int.from_bytes(data[pos : pos + 2], "big")
        if length < 2:
            return False
        pos += length
        in_scan = marker == 0xDA
    return False


def _complete_still_container(data: bytes) -> bool:
    if data.startswith(b"\xff\xd8"):
        return _complete_jpeg(data)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        pos = 8
        while pos + 12 <= len(data):
            size = int.from_bytes(data[pos : pos + 4], "big")
            chunk = data[pos + 4 : pos + 8]
            pos += 12 + size
            if chunk in (b"acTL", b"fcTL", b"fdAT"):
                return False
            if chunk == b"IEND":
                return size == 0 and pos == len(data)
        return False
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        if int.from_bytes(data[4:8], "little") + 8 != len(data):
            return False
        pos = 12
        while pos + 8 <= len(data):
            chunk = data[pos : pos + 4]
            size = int.from_bytes(data[pos + 4 : pos + 8], "little")
            if chunk in (b"ANIM", b"ANMF"):
                return False
            if chunk == b"VP8X" and size and pos + 8 < len(data) and data[pos + 8] & 0x02:
                return False
            pos += 8 + size + size % 2
        return pos == len(data)
    return False


def _inspect(encoded: str, edit: bool | None = None) -> tuple[str, int, int] | None:
    if not encoded or len(encoded) > _MAX_ENCODED:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
        remainder = len(data) % 3
        if len(encoded) != (len(data) + 2) // 3 * 4 or (
            remainder and not encoded.endswith(base64.b64encode(data[-remainder:]).decode("ascii"))
        ):
            return None
        if not _complete_still_container(data):
            return None
        fmt, _ = verified_raster(data, max_pixels=_MAX_PIXELS)
        if fmt not in ("png", "jpeg", "webp"):
            return None
        with Image.open(BytesIO(data), formats=[fmt.upper()]) as image:
            if edit is not None and not _matches_square(image, edit):
                return None
            return fmt, image.width, image.height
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


async def inspect_gemini_raster(encoded: str) -> tuple[str, int, int] | None:
    return await to_thread.run_sync(_inspect, encoded, limiter=image_worker_limiter())


def _make_edit_source() -> str:
    with Image.new("RGB", (_PROBE_SIZE, _PROBE_SIZE), "white") as image, BytesIO() as output:
        ImageDraw.Draw(image).rectangle(
            (_PROBE_SIZE // 4, _PROBE_SIZE // 4, 3 * _PROBE_SIZE // 4 - 1, 3 * _PROBE_SIZE // 4 - 1), fill="red"
        )
        image.save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


async def make_image_probe(edit: bool) -> tuple[str, str | None]:
    if not edit:
        return _GENERATE_PROMPT, None
    return _EDIT_PROMPT, await to_thread.run_sync(_make_edit_source, limiter=image_worker_limiter())


def _matches_square(image: Image.Image, edit: bool) -> bool:
    if min(image.size) < 16 or min(image.size) < 0.95 * max(image.size):
        return False
    size = _ANALYSIS_SIZE
    with image.convert("RGBA") as rgba, rgba.resize((size, size), Image.Resampling.BOX) as sample:
        colors = set[tuple[int, int]]()
        whites = set[tuple[int, int]]()
        for index, (red, green, blue, alpha) in enumerate(struct.iter_unpack("4B", sample.tobytes())):
            if alpha < 245:
                return False
            primary, opposite = (blue, red) if edit else (red, blue)
            point = (index % size, index // size)
            if primary >= 155 and primary - max(green, opposite) >= 75:
                colors.add(point)
            elif min(red, green, blue) >= 225:
                whites.add(point)
    if not colors:
        return False
    xs, ys = zip(*colors)
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    width, height = right - left + 1, bottom - top + 1
    if not (26 <= width <= 38 and 26 <= height <= 38 and abs(width - height) <= 4):
        return False
    if abs(left + right - (size - 1)) > 6 or abs(top + bottom - (size - 1)) > 6:
        return False
    area = width * height
    if len(colors) < 0.92 * area:
        return False
    white_background = sum(not (left <= x <= right and top <= y <= bottom) for x, y in whites)
    return white_background >= 0.97 * (size * size - area)


async def matches_image_probe(encoded: str, *, edit: bool) -> bool:
    return await to_thread.run_sync(_inspect, encoded, edit, limiter=image_worker_limiter()) is not None
