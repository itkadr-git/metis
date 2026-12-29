from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import uuid4

from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.model_sources.gemini_tools import GEMINI_MAX_PARTS, GeminiProjectionError

type InspectGeminiRaster = Callable[[str], Awaitable[tuple[str, int, int] | None]]


class GeminiImageResult:
    def __init__(self, inspect: InspectGeminiRaster | None) -> None:
        self._inspect = inspect
        self._encoded: str | None = None
        self._count = 0
        self._invalid = False

    def feed(self, parts: JsonValue) -> None:
        if not isinstance(parts, list):
            raise GeminiProjectionError()
        self._count += len(parts)
        if self._count > GEMINI_MAX_PARTS:
            raise GeminiProjectionError()
        for part in parts:
            if not is_json_mapping(part) or not isinstance(part.get("thought", False), bool):
                raise GeminiProjectionError()
            fields = set(part) - {"thought", "thoughtSignature"}
            if fields == {"text"} and isinstance(part["text"], str):
                continue
            if fields != {"inlineData"} or not is_json_mapping(blob := part["inlineData"]):
                raise GeminiProjectionError()
            if part.get("thought") is True:
                continue
            data = blob.get("data")
            if (
                self._encoded is not None
                or set(blob) - {"mimeType", "data", "displayName"}
                or not isinstance(data, str)
                or not data
                or len(data) > 16 * 1024 * 1024
            ):
                self._invalid = True
            elif not self._invalid:
                self._encoded = data

    async def item(self) -> dict[str, JsonValue] | None:
        if self._invalid or self._inspect is None or self._encoded is None:
            return None
        raster = await self._inspect(self._encoded)
        if raster is None:
            return None
        fmt, width, height = raster
        return {
            "id": f"ig_{uuid4().hex}",
            "type": "image_generation_call",
            "status": "completed",
            "result": self._encoded,
            "size": f"{width}x{height}",
            "output_format": fmt,
        }
