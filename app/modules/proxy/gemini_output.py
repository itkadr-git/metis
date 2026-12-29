"""Image delivery and independent checks for an explicitly selected Gemini API project."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from fastapi import Request

from app.core.clock import REAL_CLOCK, Clock
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.images import V1ImageResponse
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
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
    GeminiExchange,
    gemini_error,
    require_gemini_ready,
)
from app.modules.proxy.gemini_input import _dispatch_turn, prepare_gemini_request
from app.modules.proxy.gemini_raster import make_image_probe, matches_image_probe
from app.modules.proxy.images_service import images_response_from_responses, translate_responses_stream_to_images_stream

_INVALID = SourceTerminalFailure(502, "gemini_image_invalid", "Gemini returned no usable image.")


def _unsupported(param: str) -> ClientPayloadError:
    return ClientPayloadError("Unsupported Gemini image request.", param=param, code="gemini_image_unsupported")


@dataclass(frozen=True, slots=True, repr=False)
class GeminiImageRequest:
    model: str
    operation: GeminiImageOperation
    prompt: str
    image: str | None = None
    stream: bool = False
    n: int = 1
    partial_images: int = 0
    mask: str | None = None

    def __post_init__(self) -> None:
        if self.operation not in ("generation", "edit"):
            raise _unsupported("operation")
        if type(self.stream) is not bool:
            raise _unsupported("stream")
        if type(self.n) is not int or self.n != 1:
            raise _unsupported("n")
        if type(self.partial_images) is not int or self.partial_images != 0:
            raise _unsupported("partial_images")
        if self.mask is not None:
            raise _unsupported("mask")
        if not isinstance(self.prompt, str) or not self.prompt.strip() or len(self.prompt) > 32768:
            raise _unsupported("prompt")
        if self.operation == "edit":
            if not isinstance(self.image, str) or not self.image.startswith("data:image/"):
                raise _unsupported("image")
        elif self.image is not None:
            raise _unsupported("image")

    async def prepare(
        self, history: GeminiToolHistory, scope: GeminiToolScope, source: ModelSource
    ) -> tuple[ResponsesRequest, GeminiToolTurn]:
        content: list[JsonValue] = [{"type": "input_text", "text": self.prompt}]
        if self.image is not None:
            content.append({"type": "input_image", "image_url": self.image})
        request = ResponsesRequest.model_validate(
            {
                "model": self.model,
                "instructions": "",
                "stream": self.stream,
                "input": [{"role": "user", "content": content}],
            }
        )
        turn = await prepare_gemini_request(history, scope, request, source=source, image_operation=self.operation)
        return request, turn


async def _collect(exchange: GeminiExchange) -> dict[str, JsonValue]:
    async for _ in exchange.frames:
        pass
    return exchange.projector.completion().payload


async def _lines(exchange: GeminiExchange) -> AsyncGenerator[str, None]:
    async for frame in exchange.frames:
        yield frame.decode("utf-8")


@asynccontextmanager
async def open_gemini_image(
    project: GeminiProjectSource,
    image: GeminiImageRequest,
    *,
    downstream: Request,
    api_key_id: str,
    session_id: str,
    pool: ProviderServingPool,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool = False,
    clock: Clock = REAL_CLOCK,
) -> AsyncGenerator[V1ImageResponse | AsyncIterator[str], None]:
    scope, access = await project.select(api_key_id, image.model, session_id)
    key = project.vision_key(scope, access, image.operation)
    check = project.vision.verified(key)
    if check is None:
        raise ClientPayloadError(
            "Verify this image operation first.", param="model", code="gemini_image_check_required"
        )
    history = GeminiToolHistory(clock=clock)
    request, turn = await image.prepare(history, scope, access.source)
    async with _dispatch_turn(
        project, history, request, downstream, access, turn, check, pool, route, allow_direct_egress, clock
    ) as exchange:
        if image.stream:
            async with aclosing(_lines(exchange)) as lines:
                async with aclosing(
                    translate_responses_stream_to_images_stream(lines, is_edit=image.operation == "edit")
                ) as events:
                    yield events
        else:
            result = await images_response_from_responses(await _collect(exchange))
            if not isinstance(result, V1ImageResponse):
                raise gemini_error(_INVALID)
            yield result


async def check_gemini_image(
    project: GeminiProjectSource,
    model: str,
    operation: GeminiImageOperation,
    *,
    downstream: Request,
    api_key_id: str,
    pool: ProviderServingPool,
    route: ResolvedUpstreamRoute | None,
    stream: bool = False,
    allow_direct_egress: bool = False,
    clock: Clock = REAL_CLOCK,
) -> Literal["verified", "mismatch"]:
    if operation not in ("generation", "edit"):
        raise _unsupported("operation")
    scope, access = await project.select(api_key_id, model, uuid4().hex)
    key = project.vision_key(scope, access, operation)
    require_gemini_ready(pool, scope)
    attempt = project.vision.begin(key)
    if attempt is None:
        raise gemini_error(SourceTerminalFailure(409, "gemini_image_check_busy", "An image check is running."))
    try:
        edit = operation == "edit"
        prompt, original = await make_image_probe(edit)
        image = GeminiImageRequest(model, operation, prompt, original, stream)
        history = GeminiToolHistory(clock=clock)
        request, turn = await image.prepare(history, scope, access.source)
        async with _dispatch_turn(
            project, history, request, downstream, access, turn, attempt, pool, route, allow_direct_egress, clock
        ) as exchange:
            payload = await _collect(exchange)
        items = payload.get("output")
        if not isinstance(items, list) or len(items) != 1 or not is_json_mapping(item := items[0]):
            raise gemini_error(_INVALID)
        data = item.get("result")
        if not isinstance(data, str) or not await matches_image_probe(data, edit=edit):
            return "mismatch"
        if await project.resolve(scope, vision_check=attempt) is None or not project.vision.confirm(attempt):
            raise gemini_error(GEMINI_ACCESS_CHANGED)
        return "verified"
    finally:
        project.vision.discard(attempt)
