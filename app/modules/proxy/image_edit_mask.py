from __future__ import annotations

import struct
from io import BytesIO
from typing import Final

from anyio import to_thread
from PIL import Image

from app.core.multipart import IMAGE_EDITS_MULTIPART_POLICY
from app.core.openai.exceptions import ClientPayloadError
from app.modules.proxy.image_results import verified_raster_size, verify_png_chunks
from app.modules.proxy.images_service import decode_data_url, image_data_url
from app.modules.proxy.inline_images import image_worker_limiter

_MAX_MASK_PIXELS: Final = 16_777_216
_MASK_PREFIX: Final = "data:image/png;base64,"
_INVALID_IMAGE = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    IndexError,
    OverflowError,
    struct.error,
    Image.DecompressionBombError,
)


def _invalid(message: str, param: str = "mask") -> ClientPayloadError:
    return ClientPayloadError(message, param=param, code="invalid_request_error")


def _validate_mask(data: bytes, source: bytes) -> None:
    try:
        _, size = verified_raster_size(source, max_pixels=_MAX_MASK_PIXELS)
    except _INVALID_IMAGE:
        raise _invalid("The first source image must be a readable PNG, JPEG or WebP.", "image") from None
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as mask:
            if mask.width * mask.height > _MAX_MASK_PIXELS:
                raise _invalid("Mask exceeds the pixel limit.")
            if mask.size != size:
                raise _invalid("Mask dimensions must match the first source image.")
            if getattr(mask, "is_animated", False) or not mask.has_transparency_data:
                raise _invalid("Mask must be a still PNG with an alpha channel.")
            verify_png_chunks(mask, data)
        with Image.open(BytesIO(data), formats=["PNG"]) as mask:
            with mask.convert("RGBA") as rgba, rgba.getchannel("A") as alpha:
                if alpha.getextrema()[0] != 0:
                    raise _invalid("Mask must contain fully transparent pixels in the area to edit.")
    except ClientPayloadError:
        raise
    except _INVALID_IMAGE:
        raise _invalid("Mask must be a readable PNG with transparency.") from None


def _prepare_mask(mask: str | tuple[bytes, str | None], source: str | bytes) -> str:
    if isinstance(mask, str):
        mask = mask.strip()
        max_encoded = -(-IMAGE_EDITS_MULTIPART_POLICY.max_file_bytes // 3) * 4
        if not mask.startswith(_MASK_PREFIX) or len(mask) > len(_MASK_PREFIX) + max_encoded:
            raise _invalid("Expected an inline PNG mask data URL.")
        try:
            data, _ = decode_data_url(mask)
        except ValueError:
            raise _invalid("Expected an inline PNG mask data URL.") from None
    else:
        data, _ = mask
    if len(data) > IMAGE_EDITS_MULTIPART_POLICY.max_file_bytes:
        raise _invalid("Mask exceeds the file size limit.")
    if isinstance(source, str):
        source, _ = decode_data_url(source)
    _validate_mask(data, source)
    return mask if isinstance(mask, str) else image_data_url(data, "image/png")


async def prepare_edit_mask(mask: str | tuple[bytes, str | None], source: str | bytes) -> str:
    return await to_thread.run_sync(_prepare_mask, mask, source, limiter=image_worker_limiter())
