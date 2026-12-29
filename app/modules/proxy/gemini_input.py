"""Validate media for a selected Gemini source before assembling its request."""

from __future__ import annotations

import base64
import struct
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing, asynccontextmanager

from anyio import to_thread
from fastapi import Request
from PIL import Image

from app.core.clock import REAL_CLOCK, Clock
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.json_guards import is_json_mapping
from app.db.models import ModelSource
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope, GeminiToolTurn
from app.modules.model_sources.gemini_transport import GeminiExchange, open_gemini_exchange, require_gemini_ready
from app.modules.proxy.gemini_dispatch import gemini_dispatch, observe_gemini_frames, settle_gemini_usage
from app.modules.proxy.image_results import verified_raster
from app.modules.proxy.inline_images import (
    INLINE_IMAGE_MAX_BYTES,
    INLINE_IMAGE_MAX_ENCODED,
    gif_first_frame,
    image_worker_limiter,
)

_MAX_IMAGES = 32
_MAX_FRAME_PIXELS = 8_294_400
_MAX_REQUEST_PIXELS = 2 * _MAX_FRAME_PIXELS
_MAX_INPUT_BYTES = 4 * INLINE_IMAGE_MAX_BYTES
_MAX_OUTPUT_BYTES = 4 * INLINE_IMAGE_MAX_BYTES
_HEADERS = {f"data:image/{fmt};base64": fmt for fmt in ("png", "jpeg", "webp", "gif")}


def _invalid() -> ClientPayloadError:
    return ClientPayloadError("Supply a readable inline PNG, JPEG, WebP or GIF.", param="input", code="invalid_image")


def _too_large() -> ClientPayloadError:
    return ClientPayloadError("Gemini image input exceeds local limits.", param="input", code="payload_too_large")


def _check_mapping(source: ModelSource, scope: GeminiToolScope, request: ResponsesRequest, *, vision: bool) -> None:
    if request.model != scope.public_model:
        raise ClientPayloadError("The selected Gemini model changed.", param="model", code="gemini_model_unavailable")
    scope.require_mapping(source, stream=request.stream is True, vision=vision, tools=bool(request.tools))


def _image_urls(request: ResponsesRequest) -> tuple[str, ...]:
    urls: list[str] = []
    if isinstance(request.input, list):
        for item in request.input:
            if not is_json_mapping(item) or not isinstance(content := item.get("content"), list):
                continue
            for part in content:
                if not is_json_mapping(part) or part.get("type") != "input_image":
                    continue
                if (
                    item.get("role") != "user"
                    or item.get("type", "message") != "message"
                    or set(part) - {"type", "image_url", "detail"}
                    or part.get("detail") not in (None, "auto")
                    or not isinstance(url := part.get("image_url"), str)
                ):
                    raise _invalid()
                if len(urls) >= _MAX_IMAGES:
                    raise _too_large()
                urls.append(url)
    return tuple(urls)


def _decode(url: str, fmt: str, start: int, pixels_left: int) -> tuple[str, str, int, int]:
    try:
        remaining = min(pixels_left, _MAX_FRAME_PIXELS)
        if fmt == "gif":
            png, size, pixels = gif_first_frame(url, start, remaining)
            return "image/png", png.partition(",")[2], size, pixels
        encoded = url[start:]
        data = base64.b64decode(encoded, validate=True)
        if len(data) > INLINE_IMAGE_MAX_BYTES:
            raise _too_large()
        actual, pixels = verified_raster(data, max_pixels=remaining)
        if fmt != actual:
            raise _invalid()
        return f"image/{actual}", encoded, len(data), pixels
    except ClientPayloadError:
        raise
    except Image.DecompressionBombError:
        raise _too_large() from None
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, OverflowError, struct.error):
        raise _invalid() from None


def _verified_images(urls: tuple[str, ...]) -> Mapping[str, tuple[str, str]]:
    input_left = _MAX_INPUT_BYTES
    output_left = _MAX_OUTPUT_BYTES
    pixels_left = _MAX_REQUEST_PIXELS
    verified: dict[str, tuple[str, str]] = {}
    sizes: dict[str, int] = {}
    for url in urls:
        comma = url.find(",", 0, 40)
        fmt = _HEADERS.get(url[:comma].lower()) if comma >= 0 else None
        start = comma + 1
        length = len(url) - start
        if not fmt or not length:
            raise _invalid()
        if length > INLINE_IMAGE_MAX_ENCODED:
            raise _too_large()
        padding = 2 if url.endswith("==") else int(url.endswith("="))
        size = length // 4 * 3 - padding
        if size > INLINE_IMAGE_MAX_BYTES or size > input_left:
            raise _too_large()
        if size <= 0 or length % 4:
            raise _invalid()
        input_left -= size
        if url not in verified:
            mime, data, sizes[url], pixels = _decode(url, fmt, start, pixels_left)
            verified[url] = mime, data
            pixels_left -= pixels
        output_left -= sizes[url]
        if output_left < 0:
            raise _too_large()
    return verified


async def prepare_gemini_request(
    history: GeminiToolHistory, scope: GeminiToolScope, request: ResponsesRequest, *, source: ModelSource
) -> GeminiToolTurn:
    urls = _image_urls(request)
    _check_mapping(source, scope, request, vision=bool(urls))
    if not urls:
        return history.prepare(scope, request)
    images = await to_thread.run_sync(_verified_images, urls, limiter=image_worker_limiter())
    _check_mapping(source, scope, request, vision=True)
    if urls != _image_urls(request):
        raise _invalid()
    return history.prepare(scope, request, verified_images=images)


@asynccontextmanager
async def open_gemini_source(
    project: GeminiProjectSource,
    history: GeminiToolHistory,
    request: ResponsesRequest,
    *,
    downstream: Request,
    api_key_id: str,
    session_id: str,
    pool: ProviderServingPool,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool = False,
    clock: Clock = REAL_CLOCK,
) -> AsyncGenerator[GeminiExchange, None]:
    scope, access = await project.select(api_key_id, request.model, session_id)
    turn = await prepare_gemini_request(history, scope, request, source=access.source)
    require_gemini_ready(pool, scope)
    async with gemini_dispatch(project, downstream, access, request, turn, clock) as owner:
        async with open_gemini_exchange(
            history,
            turn,
            pool=pool,
            resolve_access=lambda: project.resolve(scope),
            route=route,
            allow_direct_egress=allow_direct_egress,
            scheduler=project.scheduler,
            clock=clock,
            settle_usage=lambda usage: settle_gemini_usage(owner, usage, stream=turn.stream),
            on_route=owner.record_provider_route,
            defer_failure_health=owner.defer_failure_health,
        ) as exchange:
            async with aclosing(observe_gemini_frames(owner, exchange, stream=turn.stream)) as frames:
                yield GeminiExchange(frames, exchange.projector, exchange.usage_holder)
