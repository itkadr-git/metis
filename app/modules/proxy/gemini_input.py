"""Validate media for a selected Gemini source before assembling its request."""

from __future__ import annotations

import base64
import struct
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing, asynccontextmanager
from dataclasses import replace
from typing import Literal
from uuid import uuid4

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
from app.modules.model_sources.forwarding import SourceTerminalFailure
from app.modules.model_sources.gemini_mapping import GeminiImageOperation
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope, GeminiToolTurn
from app.modules.model_sources.gemini_transport import (
    GEMINI_ACCESS_CHANGED,
    GeminiApiAccess,
    GeminiExchange,
    gemini_error,
    open_gemini_exchange,
    require_gemini_ready,
)
from app.modules.model_sources.gemini_vision import GeminiVisionCheck
from app.modules.proxy.gemini_dispatch import gemini_dispatch, observe_gemini_frames, settle_gemini_usage
from app.modules.proxy.gemini_label import make_label_request, matches_label
from app.modules.proxy.gemini_raster import inspect_gemini_raster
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


def _check_mapping(
    source: ModelSource,
    scope: GeminiToolScope,
    request: ResponsesRequest,
    *,
    vision: bool,
    image_operation: GeminiImageOperation | None,
) -> None:
    if request.model != scope.public_model:
        raise ClientPayloadError("The selected Gemini model changed.", param="model", code="gemini_model_unavailable")
    scope.require_mapping(
        source,
        stream=request.stream is True,
        vision=vision and image_operation is None,
        tools=bool(request.tools),
        image_operation=image_operation,
    )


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


def verified_gemini_images(urls: tuple[str, ...]) -> Mapping[str, tuple[str, str]]:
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
    history: GeminiToolHistory,
    scope: GeminiToolScope,
    request: ResponsesRequest,
    *,
    source: ModelSource,
    image_operation: GeminiImageOperation | None = None,
) -> GeminiToolTurn:
    urls = _image_urls(request)
    if image_operation is not None and len(urls) != int(image_operation == "edit"):
        raise _invalid()
    _check_mapping(source, scope, request, vision=bool(urls), image_operation=image_operation)
    if not urls:
        return history.prepare(scope, request, image_operation=image_operation)
    images = await to_thread.run_sync(verified_gemini_images, urls, limiter=image_worker_limiter())
    _check_mapping(source, scope, request, vision=True, image_operation=image_operation)
    if urls != _image_urls(request):
        raise _invalid()
    return history.prepare(scope, request, verified_images=images, image_operation=image_operation)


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
    check = None
    if turn.vision:
        check = project.vision.verified(project.vision_key(scope, access))
        if check is None:
            raise ClientPayloadError(
                "Verify image reading for this Gemini model first.", param="model", code="gemini_vision_check_required"
            )
    async with _dispatch_turn(
        project, history, request, downstream, access, turn, check, pool, route, allow_direct_egress, clock
    ) as exchange:
        yield exchange


@asynccontextmanager
async def _dispatch_turn(
    project: GeminiProjectSource,
    history: GeminiToolHistory,
    request: ResponsesRequest,
    downstream: Request,
    access: GeminiApiAccess,
    turn: GeminiToolTurn,
    check: GeminiVisionCheck | None,
    pool: ProviderServingPool,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool,
    clock: Clock,
) -> AsyncGenerator[GeminiExchange, None]:
    if turn.image_operation is not None:
        if check is None or check.key.operation != turn.image_operation:
            raise gemini_error(GEMINI_ACCESS_CHANGED)
        turn = replace(turn, image_rates=check.key.image_rates)
    require_gemini_ready(pool, turn.scope)
    warmup = check is not None and not check.verified
    async with gemini_dispatch(project, downstream, access, request, turn, clock, warmup=warmup) as owner:
        async with open_gemini_exchange(
            history,
            turn,
            pool=pool,
            resolve_access=lambda: project.resolve(turn.scope, vision_check=check),
            route=route,
            allow_direct_egress=allow_direct_egress,
            scheduler=project.scheduler,
            clock=clock,
            settle_usage=lambda usage, image_cost: settle_gemini_usage(
                owner, usage, stream=turn.stream and turn.image_operation is None, image_cost=image_cost
            ),
            inspect_raster=inspect_gemini_raster if turn.image_operation else None,
            on_route=owner.record_provider_route,
            defer_failure_health=owner.defer_failure_health,
        ) as exchange:
            async with aclosing(observe_gemini_frames(owner, exchange, stream=turn.stream)) as frames:
                yield GeminiExchange(frames, exchange.projector, exchange.usage_holder)


async def check_gemini_vision(
    project: GeminiProjectSource,
    model: str,
    *,
    downstream: Request,
    api_key_id: str,
    pool: ProviderServingPool,
    route: ResolvedUpstreamRoute | None,
    stream: bool = False,
    allow_direct_egress: bool = False,
    clock: Clock = REAL_CLOCK,
) -> Literal["verified", "mismatch", "incomplete"]:
    scope, access = await project.select(api_key_id, model, uuid4().hex)
    key = project.vision_key(scope, access)
    require_gemini_ready(pool, scope)
    history = GeminiToolHistory(clock=clock)
    request, expected = await make_label_request(model, stream=stream)
    turn = await prepare_gemini_request(history, scope, request, source=access.source)
    if not turn.vision:
        raise gemini_error(GEMINI_ACCESS_CHANGED)
    attempt = project.vision.begin(key)
    if attempt is None:
        raise gemini_error(SourceTerminalFailure(409, "gemini_vision_check_busy", "An image check is running."))
    try:
        async with _dispatch_turn(
            project, history, request, downstream, access, turn, attempt, pool, route, allow_direct_egress, clock
        ) as exchange:
            async for _ in exchange.frames:
                pass
            payload = exchange.projector.completion().payload
        if payload["status"] != "completed":
            return "incomplete"
        if not matches_label(payload, expected):
            return "mismatch"
        if await project.resolve(scope, vision_check=attempt) is None or not project.vision.confirm(attempt):
            raise gemini_error(GEMINI_ACCESS_CHANGED)
        return "verified"
    finally:
        project.vision.discard(attempt)
