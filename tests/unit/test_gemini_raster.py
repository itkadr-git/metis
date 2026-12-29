from __future__ import annotations

import base64
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from app.modules.proxy.gemini_raster import inspect_gemini_raster, make_image_probe, matches_image_probe

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _raster(fmt: str, size: tuple[int, int] = (96, 80)) -> bytes:
    with Image.new("RGB", size, "white") as image, BytesIO() as data:
        image.save(data, format=fmt, progressive=fmt == "JPEG")
        return data.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_inspection_reports_detected_format_and_dimensions(fmt: str) -> None:
    raw = _raster(fmt)
    assert await inspect_gemini_raster(_encode(raw)) == (fmt.lower(), 96, 80)
    assert await inspect_gemini_raster(_encode(raw[:-2])) is None
    assert await inspect_gemini_raster(_encode(raw + raw)) is None


@pytest.mark.parametrize("encoded", ["", "https://example.invalid/a.png", "data:image/png;base64,AAAA", "é", "AB=="])
async def test_inspection_rejects_non_rasters(encoded: str) -> None:
    assert await inspect_gemini_raster(encoded) is None
    assert not await matches_image_probe(encoded, edit=False)


async def test_inspection_rejects_unsupported_and_non_strict_base64() -> None:
    assert await inspect_gemini_raster(_encode(_raster("GIF"))) is None
    encoded = _encode(_raster("PNG"))
    assert await inspect_gemini_raster(encoded + "=") is None
    assert await inspect_gemini_raster(encoded[:8] + "\n" + encoded[8:]) is None


async def test_inspection_enforces_wire_and_pixel_limits() -> None:
    assert await inspect_gemini_raster("A" * (16 * 1024 * 1024 + 1)) is None
    assert await inspect_gemini_raster(_encode(_raster("PNG", (4096, 4097)))) is None


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
async def test_inspection_rejects_animation(fmt: str) -> None:
    with (
        Image.new("RGB", (40, 40), "red") as first,
        Image.new("RGB", (40, 40), "blue") as second,
        BytesIO() as data,
    ):
        first.save(data, format=fmt, save_all=True, append_images=[second], duration=100)
        assert await inspect_gemini_raster(_encode(data.getvalue())) is None


async def test_probe_source_and_prompts_are_fixed() -> None:
    generate, no_source = await make_image_probe(False)
    edit, source = await make_image_probe(True)
    assert no_source is None and "red square" in generate and "half" in generate
    assert "solid blue" in edit and "unchanged" in edit
    assert (edit, source) == await make_image_probe(True)
    assert source is not None and source.startswith("data:image/png;base64,")
    encoded = source.partition(",")[2]
    assert await inspect_gemini_raster(encoded) == ("png", 128, 128)
    with Image.open(BytesIO(base64.b64decode(encoded))) as image:
        assert image.getpixel((0, 0)) == (255, 255, 255)
        assert image.getpixel((32, 32)) == (255, 0, 0)
        assert image.getpixel((95, 95)) == (255, 0, 0)
        assert image.getpixel((96, 96)) == (255, 255, 255)
    assert await matches_image_probe(encoded, edit=False)
    assert not await matches_image_probe(encoded, edit=True)


def _pattern(
    shape: str = "rectangle",
    *,
    box: tuple[int, int, int, int] = (37, 34, 96, 94),
    foreground: str = "#1818d4",
    background: str = "#f8f8f8",
    fmt: str = "PNG",
) -> str:
    with Image.new("RGBA" if fmt == "PNG" else "RGB", (128, 128), background) as image, BytesIO() as data:
        draw = ImageDraw.Draw(image)
        if shape == "ellipse":
            draw.ellipse(box, fill=foreground)
        else:
            draw.rectangle(box, fill=foreground)
        image.save(data, format=fmt, quality=75)
        return _encode(data.getvalue())


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_probe_tolerates_small_geometric_and_color_variations(fmt: str) -> None:
    red = _pattern(foreground="#d82424", fmt=fmt)
    blue = _pattern(fmt=fmt)
    assert await matches_image_probe(red, edit=False)
    assert not await matches_image_probe(red, edit=True)
    assert await matches_image_probe(blue, edit=True)
    assert not await matches_image_probe(blue, edit=False)


async def test_edit_probe_rejects_wrong_shape_position_background_and_alpha() -> None:
    for encoded in (
        _pattern(box=(0, 0, 127, 127)),
        _pattern(box=(15, 15, 78, 78)),
        _pattern(box=(32, 48, 95, 79)),
        _pattern("ellipse"),
        _pattern(background="#cccccc"),
        _pattern(foreground="#1818d400"),
        _pattern(background="#ffffff00"),
    ):
        assert not await matches_image_probe(encoded, edit=True)
