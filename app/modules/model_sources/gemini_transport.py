"""One internal Gemini API exchange for an explicitly authorized quota project."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError

from app.core.clients.codex import _socks_proxy_connector
from app.core.clients.http import _shared_ssl_context
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.db.models import ModelSource
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingAccountsBusy,
    ServingLease,
    ServingOwner,
    ServingSelection,
)
from app.modules.api_keys.service import ApiKeyData
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    SOURCE_CONNECT_DEADLINE_SECONDS,
    SOURCE_FIRST_FRAME_DEADLINE_SECONDS,
    SOURCE_HEADER_DEADLINE_SECONDS,
    ModelSourceForwardingError,
    SourceTerminalFailure,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.gemini_projection import GeminiResponsesProjector, gemini_rejection
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope, GeminiToolTurn
from app.modules.model_sources.gemini_wire import GeminiWireError, iter_gemini_sse, read_gemini_json

_MODELS = "https://generativelanguage.googleapis.com/v1beta/models"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}[A-Za-z0-9]|[A-Za-z0-9]")
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_BEARER = re.compile(r"[A-Za-z0-9._~+/-]{1,8192}={0,2}")
_TOTAL_SECONDS = 600.0
_METADATA_BYTES = 256 * 1024
_CHANGED = SourceTerminalFailure(403, "gemini_access_changed", "Gemini access changed during the request.")
_LOOKUP = SourceTerminalFailure(503, "model_source_lookup_unavailable", "Gemini access could not be verified.")
_INVALID = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_INVALID, "Gemini returned an invalid response.")
_TIMEOUT = SourceTerminalFailure(504, "model_source_timeout", "Gemini did not respond within the deadline.")
_UNREACHABLE = SourceTerminalFailure(502, "model_source_unreachable", "Gemini transport is unavailable.")
_PROJECT_REQUIRED = SourceTerminalFailure(400, "gemini_project_required", "Select a valid Gemini API project.")
_APPROVAL = SourceTerminalFailure(403, "gemini_api_not_approved", "Gemini API use requires explicit project approval.")
_MODEL_MISMATCH = SourceTerminalFailure(502, "gemini_model_mismatch", "Gemini returned a different model.")
_METHOD = SourceTerminalFailure(400, "gemini_generation_unsupported", "The model does not support generateContent.")
_DEADLINE_ERRORS = (TimeoutError, ProxyTimeoutError)
_NETWORK_ERRORS = (aiohttp.ClientError, OSError, ProxyConnectionError, ProxyError)


@dataclass(frozen=True, slots=True, repr=False)
class GeminiApiAccess:
    key: ApiKeyData
    source: ModelSource
    approved_api_project: str | None


type ResolveAccess = Callable[[], Awaitable[GeminiApiAccess | None]]


@dataclass(frozen=True, slots=True, repr=False)
class GeminiExchange:
    frames: AsyncIterator[bytes]
    projector: GeminiResponsesProjector
    usage_holder: SourceUsageHolder


def _error(failure: SourceTerminalFailure, status: int | None = None) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=failure.status_code,
        payload={"error": {"type": "upstream_error", "code": failure.code, "message": failure.message}},
        upstream_status_code=status,
    )


def _target(scope: GeminiToolScope) -> tuple[str, str]:
    project = scope.owner.provider_project_id
    if not project or not _PROJECT.fullmatch(project):
        raise _error(_PROJECT_REQUIRED)
    if scope.owner.provider_key != ProviderKey.GEMINI.value or not scope.public_model.startswith("gemini/"):
        raise _error(_CHANGED)
    for slug in (scope.public_model.removeprefix("gemini/"), scope.upstream_model):
        if not _MODEL.fullmatch(slug) or ".." in slug:
            raise _error(_CHANGED)
    return project, f"{_MODELS}/{scope.upstream_model}"


@dataclass(frozen=True, slots=True, repr=False)
class _Guard:
    history: GeminiToolHistory
    turn: GeminiToolTurn
    resolve: ResolveAccess
    pool: ProviderServingPool
    scheduler: Scheduler

    async def check(self, lease: ServingLease | None = None) -> SourceTerminalFailure | None:
        scope = self.turn.scope
        try:
            async with self.scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                access = await self.resolve()
                if access is None:
                    return _CHANGED
                if lease is not None and (
                    ServingOwner.from_lease(lease) != scope.owner or not await self.pool.lease_is_current(lease)
                ):
                    return _CHANGED
                if access.approved_api_project != scope.owner.provider_project_id:
                    return _APPROVAL
                current = GeminiToolScope.for_key(
                    access.key,
                    owner=scope.owner,
                    source_id=scope.source_id,
                    public_model=scope.public_model,
                    upstream_model=scope.upstream_model,
                    session_id=scope.session_id,
                )
                if current != scope:
                    return _CHANGED
                scope.require_mapping(
                    access.source, stream=self.turn.stream, vision=self.turn.vision, tools=self.turn.requires_tools
                )
                self.history.require_current(self.turn)
        except ClientPayloadError:
            return _CHANGED
        except Exception:
            return _LOOKUP
        return None


def _session(route: ResolvedUpstreamRoute | None, allow_direct: bool) -> tuple[aiohttp.ClientSession, dict[str, Any]]:
    if route is None and not allow_direct:
        raise _error(_UNREACHABLE)
    endpoint = route.endpoint if route is not None else None
    if endpoint is not None and endpoint.scheme not in {"http", "https", "socks5", "socks5h"}:
        raise _error(_UNREACHABLE)
    socks = endpoint is not None and endpoint.scheme in {"socks5", "socks5h"}
    kwargs = endpoint.aiohttp_proxy_kwargs() if endpoint is not None and not socks else {}
    connector = (
        _socks_proxy_connector(endpoint)
        if endpoint is not None and socks
        else aiohttp.TCPConnector(ssl=_shared_ssl_context(), limit=1)
    )
    session = aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        trust_env=False,
        auto_decompress=False,
        headers={"Accept-Encoding": "identity"},
        timeout=aiohttp.ClientTimeout(total=_TOTAL_SECONDS, connect=SOURCE_CONNECT_DEADLINE_SECONDS),
    )
    return session, kwargs


def _validate(response: aiohttp.ClientResponse, media: str) -> None:
    if response.status != 200:
        raise _error(gemini_rejection(response.status), response.status)
    if (
        response.content_type != media
        or (response.charset or "utf-8").lower() != "utf-8"
        or response.headers.get("Content-Encoding", "identity").lower() != "identity"
    ):
        raise _error(_INVALID, response.status)


async def _check_model(
    session: aiohttp.ClientSession, url: str, headers: dict[str, str], model: str, proxy: dict[str, Any]
) -> None:
    async with session.get(url, headers=headers, allow_redirects=False, **proxy) as response:
        _validate(response, "application/json")
        metadata = await read_gemini_json(response.content, max_bytes=_METADATA_BYTES)
        if "error" in metadata:
            error = metadata["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise _error(gemini_rejection(code) if type(code) is int else _INVALID, 200)
        if metadata.get("name") != f"models/{model}":
            raise _error(_MODEL_MISMATCH, 200)
        methods = metadata.get("supportedGenerationMethods")
        if not isinstance(methods, list) or not all(isinstance(item, str) for item in methods):
            raise _error(_INVALID, 200)
        if "generateContent" not in methods:
            raise _error(_METHOD, 200)


async def _open(
    guard: _Guard,
    lease: ServingLease,
    stack: AsyncExitStack,
    project: str,
    url: str,
    route: ResolvedUpstreamRoute | None,
    allow_direct: bool,
) -> aiohttp.ClientResponse:
    if failure := await guard.check(lease):
        raise _error(failure)
    token = lease.credentials.access_token
    if not _BEARER.fullmatch(token):
        raise _error(gemini_rejection(401))
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project, "Accept": "application/json"}
    try:
        session, proxy = _session(route, allow_direct)
        stack.push_async_callback(session.close)
        async with guard.scheduler.timeout(SOURCE_HEADER_DEADLINE_SECONDS):
            await _check_model(session, url, headers, guard.turn.scope.upstream_model, proxy)
        if failure := await guard.check(lease):
            raise _error(failure)
        media = "text/event-stream" if guard.turn.stream else "application/json"
        method = "streamGenerateContent?alt=sse" if guard.turn.stream else "generateContent"
        headers.update({"Accept": media, "Content-Type": "application/json"})
        async with guard.scheduler.timeout(SOURCE_HEADER_DEADLINE_SECONDS if guard.turn.stream else _TOTAL_SECONDS):
            response = await session.post(
                f"{url}:{method}", headers=headers, data=guard.turn.json_bytes, allow_redirects=False, **proxy
            )
        stack.callback(response.close)
        _validate(response, media)
        return response
    except _DEADLINE_ERRORS:
        raise _error(_TIMEOUT) from None
    except GeminiWireError:
        raise _error(_INVALID, 200) from None
    except (*_NETWORK_ERRORS, ValueError, TypeError):
        raise _error(_UNREACHABLE) from None


async def _chunks(content: aiohttp.StreamReader, stream: bool) -> AsyncGenerator[dict[str, JsonValue], None]:
    if not stream:
        yield await read_gemini_json(content)
        return
    async with aclosing(iter_gemini_sse(content)) as chunks:
        async for chunk in chunks:
            yield chunk


async def _frames(
    response: aiohttp.ClientResponse,
    guard: _Guard,
    lease: ServingLease,
    projector: GeminiResponsesProjector,
    holder: SourceUsageHolder,
    clock: Clock,
    deadline: float,
) -> AsyncGenerator[bytes, None]:
    idle = source_stream_idle_seconds()
    timeout = SOURCE_FIRST_FRAME_DEADLINE_SECONDS if guard.turn.stream else idle
    async with aclosing(_chunks(response.content, guard.turn.stream)) as chunks:
        while True:
            remaining = deadline - clock.monotonic()
            if remaining <= 0:
                final = projector.fail(_TIMEOUT)
                break
            try:
                async with guard.scheduler.timeout(min(remaining, timeout)):
                    chunk = await anext(chunks, None)
            except _DEADLINE_ERRORS:
                final = projector.fail(_TIMEOUT)
                break
            except GeminiWireError:
                final = projector.fail(_INVALID)
                break
            except _NETWORK_ERRORS:
                final = projector.fail(_UNREACHABLE)
                break
            if chunk is None:
                failure = await guard.check(lease)
                if clock.monotonic() >= deadline:
                    failure = _TIMEOUT
                final = projector.fail(failure) if failure else projector.finish()
                break
            timeout = idle
            for frame in projector.feed(chunk):
                yield frame
            if holder.terminal_failure is not None:
                return
    for frame in final:
        yield frame


@asynccontextmanager
async def open_gemini_exchange(
    history: GeminiToolHistory,
    turn: GeminiToolTurn,
    *,
    pool: ProviderServingPool,
    resolve_access: ResolveAccess,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool = False,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> AsyncGenerator[GeminiExchange, None]:
    project, url = _target(turn.scope)
    guard = _Guard(history, turn, resolve_access, pool, scheduler)
    if failure := await guard.check():
        raise _error(failure)
    selection = ServingSelection(
        exclusive=True,
        provider_project_id=project,
        upstream_model=turn.scope.upstream_model,
        required_owner=turn.scope.owner,
    )
    try:
        async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
            lease = await pool.acquire(ProviderKey.GEMINI, selection=selection)
    except ServingAccountsBusy:
        raise _error(SourceTerminalFailure(503, "model_source_busy", "The selected Gemini account is busy.")) from None
    except Exception:
        raise _error(_LOOKUP) from None
    if lease is None:
        raise _error(SourceTerminalFailure(503, "gemini_owner_unavailable", "Gemini grant or model unavailable."))
    stack = AsyncExitStack()
    try:
        deadline = clock.monotonic() + _TOTAL_SECONDS
        try:
            async with scheduler.timeout(_TOTAL_SECONDS):
                response = await _open(guard, lease, stack, project, url, route, allow_direct_egress)
        except TimeoutError:
            raise _error(_TIMEOUT) from None
        holder = SourceUsageHolder()
        projector = GeminiResponsesProjector(history, turn, holder, clock=clock)
        frames = _frames(response, guard, lease, projector, holder, clock, deadline)
        stack.push_async_callback(frames.aclose)
        yield GeminiExchange(frames, projector, holder)
    finally:
        try:
            cancellation = await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
            if cancellation is not None:
                raise cancellation
        finally:
            pool.release(lease)
