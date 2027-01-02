"""One verified image from an authorized Gemini Web turn."""

from __future__ import annotations

from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from anyio import to_thread

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.images import V1ImageResponse
from app.core.types import JsonValue
from app.core.utils.shared_future import _await_result_deferring_cancellation
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.model_sources.forwarding import (
    SOURCE_CONNECT_DEADLINE_SECONDS,
    SourceTerminalFailure,
    source_stream_idle_seconds,
)
from app.modules.model_sources.gemini_images import GeminiImageResult
from app.modules.model_sources.gemini_mapping import GeminiImageOperation
from app.modules.model_sources.gemini_tools import GEMINI_MAX_PARTS
from app.modules.model_sources.gemini_transport import gemini_error
from app.modules.model_sources.gemini_web_driver import (
    GeminiWebClient,
    WebDriverChat,
    WebDriverOutput,
    WebDriverReads,
    web_model_available,
    web_reply_position,
)
from app.modules.model_sources.gemini_web_text import GeminiWebScope, WebPosition
from app.modules.proxy.gemini_input import verified_gemini_images
from app.modules.proxy.gemini_output import GeminiImageRequest
from app.modules.proxy.gemini_raster import inspect_gemini_raster
from app.modules.proxy.images_service import images_response_from_responses, translate_responses_stream_to_images_stream
from app.modules.proxy.inline_images import image_worker_limiter

_MAX_MEDIA_BYTES = 12 * 1024 * 1024
_TOTAL_SECONDS = 600.0
_INVALID = SourceTerminalFailure(502, "gemini_image_invalid", "Gemini Web returned no usable image.")
_DENIED = SourceTerminalFailure(403, "gemini_access_changed", "Gemini Web image access is unavailable.")
_TIMEOUT = SourceTerminalFailure(504, "model_source_timeout", "Gemini Web exceeded the image deadline.")


class WebImageClient(GeminiWebClient, Protocol):
    @property
    def available_media_tools(self) -> Sequence[str]: ...

    def generate_content_stream(
        self, prompt: str, *, model: str, tool: str, files: list[bytes] | None, chat: WebDriverChat
    ) -> AsyncGenerator[WebDriverOutput, None]: ...


@runtime_checkable
class _ImageCandidate(Protocol):
    generated_images: Sequence[object]
    web_images: Sequence[object]
    rcid: str


@runtime_checkable
class _Generated(Protocol):
    cid: str
    rid: str
    rcid: str
    client: object
    client_ref: object
    url: str
    image_id: str


@dataclass(frozen=True, slots=True, repr=False)
class WebImageRef:
    position: WebPosition
    image_id: str
    url: str


type _ReadMedia = Callable[[GeminiWebScope, WebImageRef], AsyncGenerator[bytes, None]]
type _Authorize = Callable[[GeminiWebScope, WebImageClient, GeminiImageOperation], Awaitable[bool]]
type _Confirm = Callable[[GeminiWebScope, GeminiImageOperation], Awaitable[bool]]


class _Denied(Exception):
    pass


def _reference(output: WebDriverOutput, client: WebImageClient, transport: object) -> WebImageRef:
    position = web_reply_position(output)
    candidate = output.candidates[0]
    if (
        output.completion_status != 2
        or not isinstance(candidate, _ImageCandidate)
        or candidate.rcid != position.candidate_id
        or candidate.web_images
        or len(candidate.generated_images) != 1
    ):
        raise ValueError("Missing final generated image")
    image = candidate.generated_images[0]
    if (
        not isinstance(image, _Generated)
        or image.client_ref is not client
        or image.client is not transport
        or WebPosition(image.cid, image.rid, image.rcid) != position
        or type(image.image_id) is not str
        or not 0 < len(image.image_id) <= 2048
        or not image.image_id.strip()
    ):
        raise ValueError("Mismatched generated image")
    url = image.url
    if (
        type(url) is not str
        or len(url) > 8192
        or not url.isascii()
        or not url.isprintable()
        or "\\" in url
        or " " in url
    ):
        raise ValueError("Invalid image location")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "lh3.googleusercontent.com"
        or len(parsed.path) < 2
        or parsed.fragment
    ):
        raise ValueError("Unexpected image location")
    return WebImageRef(position, image.image_id, url)


@asynccontextmanager
async def _owned[T](stream: AsyncGenerator[T, None], scheduler: Scheduler) -> AsyncGenerator[WebDriverReads[T], None]:
    reads = WebDriverReads(stream, scheduler)

    async def close() -> bool:
        try:
            async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                await reads.aclose()
        except Exception:
            return False
        return True

    try:
        yield reads
    finally:
        closed, cancellation = await _await_result_deferring_cancellation(close(), scheduler=scheduler)
        if cancellation is not None:
            raise cancellation
    if not closed:
        raise ValueError("Image stream cleanup failed")


async def _generate(
    client: WebImageClient, transport: object, model: str, prompt: str, original: bytes | None, scheduler: Scheduler
) -> WebImageRef:
    chat = client.start_chat(model=model, cid="", rid="", rcid="")
    if (
        chat.geminiclient is not client
        or chat.model != model
        or chat.last_output is not None
        or any((chat.cid, chat.rid, chat.rcid))
    ):
        raise ValueError("Expected a fresh image chat")
    stream = client.generate_content_stream(
        prompt, model=model, tool="image", files=[original] if original is not None else None, chat=chat
    )
    position = None
    result = None
    idle = source_stream_idle_seconds()
    async with _owned(stream, scheduler) as reads:
        for _ in range(GEMINI_MAX_PARTS + 1):
            async with scheduler.timeout(idle):
                try:
                    output = await anext(reads)
                except StopAsyncIteration:
                    break
            current = web_reply_position(output)
            if result is not None or position not in (None, current):
                raise ValueError("Unexpected image turn")
            position = current
            if output.completion_status == 2:
                result = _reference(output, client, transport)
        else:
            raise ValueError("Image reply limit exceeded")
    if (
        result is None
        or chat.geminiclient is not client
        or chat.model != model
        or chat.last_output is None
        or result.position != WebPosition(chat.cid, chat.rid, chat.rcid)
        or result != _reference(chat.last_output, client, transport)
    ):
        raise ValueError("Unconfirmed image turn")
    return result


async def _download(stream: AsyncGenerator[bytes, None], scheduler: Scheduler) -> bytes:
    data = bytearray()
    idle = source_stream_idle_seconds()
    async with _owned(stream, scheduler) as reads:
        for _ in range(GEMINI_MAX_PARTS + 1):
            async with scheduler.timeout(idle):
                try:
                    chunk = await anext(reads)
                except StopAsyncIteration:
                    break
            if type(chunk) is not bytes or len(chunk) > _MAX_MEDIA_BYTES - len(data):
                raise ValueError("Invalid media chunk")
            data.extend(chunk)
        else:
            raise ValueError("Media chunk limit exceeded")
    return bytes(data)


async def _format(raw: bytes, request: GeminiImageRequest) -> V1ImageResponse | tuple[str, str]:
    result = GeminiImageResult(inspect_gemini_raster)
    encoded = await to_thread.run_sync(b64encode, raw, limiter=image_worker_limiter())
    result.feed([{"inlineData": {"data": encoded.decode("ascii")}}])
    item = await result.item()
    if item is None:
        raise ValueError("Invalid generated raster")
    payload: dict[str, JsonValue] = {"status": "completed", "output": [item]}
    if not request.stream:
        response = await images_response_from_responses(payload)
        if not isinstance(response, V1ImageResponse):
            raise ValueError("Invalid Images response")
        return response

    async def terminal() -> AsyncGenerator[str, None]:
        yield format_sse_event({"type": "response.completed", "response": payload})

    edit = request.operation == "edit"
    async with aclosing(terminal()) as lines:
        async with aclosing(translate_responses_stream_to_images_stream(lines, is_edit=edit)) as frames:
            event, end = [frame async for frame in frames]
    body = parse_sse_data_json(event)
    if not body or body.get("type") != ("image_edit.completed" if edit else "image_generation.completed"):
        raise ValueError("Invalid Images event")
    return event, end


async def deliver_gemini_web_image(
    scope: GeminiWebScope,
    client: WebImageClient,
    request: GeminiImageRequest,
    *,
    authorize: _Authorize,
    read_media: _ReadMedia,
    confirm_unmetered: _Confirm,
    send: Callable[[str], Awaitable[None]] | None = None,
    clock: Clock = REAL_CLOCK,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> V1ImageResponse | None:
    if request.model != scope.public_model or request.stream != (send is not None):
        raise ClientPayloadError("Invalid Gemini Web image request.", code="gemini_image_unsupported")
    deadline = clock.monotonic() + _TOTAL_SECONDS
    transport = client.client

    async def check() -> None:
        if clock.monotonic() >= deadline:
            raise TimeoutError
        if (
            await authorize(scope, client, request.operation) is not True
            or not web_model_available(client, transport, scope.upstream_model)
            or "image" not in client.available_media_tools
        ):
            raise _Denied
        if clock.monotonic() >= deadline:
            raise TimeoutError

    try:
        async with scheduler.timeout(_TOTAL_SECONDS):
            await check()
            original = None
            if request.image is not None:
                images = await to_thread.run_sync(
                    verified_gemini_images, (request.image,), limiter=image_worker_limiter()
                )
                _, encoded = images[request.image]
                if await inspect_gemini_raster(encoded) is None:
                    raise ValueError("Invalid image original")
                original = await to_thread.run_sync(b64decode, encoded, limiter=image_worker_limiter())
                await check()
            ref = await _generate(client, transport, scope.upstream_model, request.prompt, original, scheduler)
            await check()
            raw = await _download(read_media(scope, ref), scheduler)
            if not raw or raw == original:
                raise ValueError("Missing image change")
            response = await _format(raw, request)
            await check()
            if await confirm_unmetered(scope, request.operation) is not True:
                raise _Denied
            await check()
    except TimeoutError:
        raise gemini_error(_TIMEOUT) from None
    except _Denied:
        raise gemini_error(_DENIED) from None
    except Exception:
        raise gemini_error(_INVALID) from None
    if isinstance(response, V1ImageResponse):
        return response
    assert send is not None
    async with scheduler.timeout(deadline - clock.monotonic()):
        for frame in response:
            await send(frame)
    return None
