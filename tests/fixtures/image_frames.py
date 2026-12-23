from __future__ import annotations

import base64
from functools import lru_cache
from io import BytesIO

from PIL import Image


@lru_cache(maxsize=32)
def raster_frame(index: int, output_format: str = "png", background: str = "opaque") -> str:
    with Image.new("RGBA", (8, 8), (index, 89, 190, 255)) as image, BytesIO() as data:
        if background == "transparent":
            image.putpixel((0, 0), (0, 0, 0, 0))
        if output_format == "jpeg":
            with image.convert("RGB") as rgb:
                rgb.save(data, "JPEG")
        else:
            image.save(data, output_format.upper(), lossless=True)
        return base64.b64encode(data.getvalue()).decode("ascii")
