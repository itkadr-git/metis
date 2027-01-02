"""Gemini API discovery and generation for an explicitly authorized quota project."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from math import ceil
from typing import TYPE_CHECKING, Any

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
    ServingRoute,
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
from app.modules.model_sources.gemini_images import InspectGeminiRaster
from app.modules.model_sources.gemini_mapping import (
    GEMINI_API_BASE,
    valid_gemini_name,
    valid_gemini_project,
    valid_gemini_slug,
)
from app.modules.model_sources.gemini_projection import (
    GeminiPressure,
    GeminiResponsesProjector,
    SettleGeminiUsage,
    gemini_rejection,
)
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope, GeminiToolTurn
from app.modules.model_sources.gemini_wire import GeminiWireError, iter_gemini_sse, read_gemini_json

if TYPE_CHECKING:
    from app.modules.model_sources.grok_serving import DeferFailureHealth

_MODELS = f"{GEMINI_API_BASE}/models"
_BEARER = re.compile(r"[A-Za-z0-9._~+/-]{1,8192}={0,2}")
_TOTAL_SECONDS = 600.0
_METADATA_BYTES = 256 * 1024
_PAGE_BYTES = 2 * 1024 * 1024
_PAGE_SIZE = 100
_MAX_PAGES = 16
GEMINI_ACCESS_CHANGED = SourceTerminalFailure(403, "gemini_access_changed", "Gemini access changed during the request.")
GEMINI_LOOKUP_UNAVAILABLE = SourceTerminalFailure(
    503, "model_source_lookup_unavailable", "Gemini access could not be verified."
)
_INVALID = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_INVALID, "Gemini returned an invalid response.")
_TIMEOUT = SourceTerminalFailure(504, "model_source_timeout", "Gemini did not respond within the deadline.")
_UNREACHABLE = SourceTerminalFailure(502, "model_source_unreachable", "Gemini transport is unavailable.")
_PROJECT_REQUIRED = SourceTerminalFailure(400, "gemini_project_required", "Select a valid Gemini API project.")
GEMINI_API_NOT_APPROVED = SourceTerminalFailure(
    403, "gemini_api_not_approved", "Gemini API use requires explicit project approval."
)
_MODEL_MISMATCH = SourceTerminalFailure(502, "gemini_model_mismatch", "Gemini returned a different model.")
_METHOD = SourceTerminalFailure(400, "gemini_generation_unsupported", "The model does not support generateContent.")
_DEADLINE_ERRORS = (TimeoutError, ProxyTimeoutError)
_NETWORK_ERRORS = (aiohttp.ClientError, OSError, ProxyConnectionError, ProxyError)


@dataclass(frozen=True, slots=True, repr=False)
class GeminiApiAccess:
    key: ApiKeyData
    source: ModelSource
    approved_api_project: str | None
    key_generation: bytes
    catalog_at: datetime | None = None


type ResolveAccess = Callable[[], Awaitable[GeminiApiAccess | None]]


@dataclass(frozen=True, slots=True, repr=False)
class GeminiExchange:
    frames: AsyncIterator[bytes]
    projector: GeminiResponsesProjector
    usage_holder: SourceUsageHolder


class _GeminiError(ModelSourceForwardingError):
    def __init__(self, failure: SourceTerminalFailure, status: int | None, retry_after: int | None) -> None:
        super().__init__(
            status_code=failure.status_code,
            payload={"error": {"type": "upstream_error", "code": failure.code, "message": failure.message}},
            upstream_status_code=status,
            retry_after=str(retry_after) if retry_after is not None else None,
        )
        self.failure = failure
        self.retry_after_seconds = retry_after


def gemini_error(
    failure: SourceTerminalFailure, status: int | None = None, *, retry_after: int | None = None
) -> ModelSourceForwardingError:
    return _GeminiError(failure, status, retry_after)


def require_gemini_ready(pool: ProviderServingPool, scope: GeminiToolScope) -> None:
    project = pool.project_cooldown_remaining(gemini_project(scope.owner), scope.upstream_model)
    account = pool.cooldown_remaining(ProviderKey.GEMINI, scope.owner.account_key)
    wait = ceil(max(project, account).total_seconds())
    if wait > 0:
        failure = (
            SourceTerminalFailure(429, "gemini_project_cooldown", "Gemini project model is temporarily limited.")
            if project >= account
            else SourceTerminalFailure(503, "gemini_owner_cooldown", "Gemini account is temporarily unavailable.")
        )
        raise gemini_error(failure, retry_after=wait)


def gemini_project(owner: ServingOwner) -> str:
    project = owner.provider_project_id
    if not project or not valid_gemini_project(project):
        raise gemini_error(_PROJECT_REQUIRED)
    if owner.provider_key != ProviderKey.GEMINI.value or not owner.account_key or not owner.generation:
        raise gemini_error(GEMINI_ACCESS_CHANGED)
    return project


def _target(scope: GeminiToolScope) -> tuple[str, str]:
    project = gemini_project(scope.owner)
    if not valid_gemini_name(scope.public_model) or not valid_gemini_slug(scope.upstream_model):
        raise gemini_error(GEMINI_ACCESS_CHANGED)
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
                    return GEMINI_ACCESS_CHANGED
                if lease is not None and (
                    ServingOwner.from_lease(lease) != scope.owner or not await self.pool.lease_is_current(lease)
                ):
                    return GEMINI_ACCESS_CHANGED
                if access.approved_api_project != scope.owner.provider_project_id:
                    return GEMINI_API_NOT_APPROVED
                current = GeminiToolScope.for_key(
                    access.key,
                    owner=scope.owner,
                    key_generation=access.key_generation,
                    source_id=scope.source_id,
                    public_model=scope.public_model,
                    upstream_model=scope.upstream_model,
                    session_id=scope.session_id,
                )
                if current != scope:
                    return GEMINI_ACCESS_CHANGED
                scope.require_mapping(
                    access.source,
                    stream=self.turn.stream,
                    vision=self.turn.vision,
                    tools=self.turn.requires_tools,
                    image_operation=self.turn.image_operation,
                )
                self.history.require_current(self.turn)
        except ClientPayloadError:
            return GEMINI_ACCESS_CHANGED
        except ModelSourceForwardingError as exc:
            detail = exc.payload.get("error")
            if isinstance(detail, dict) and detail.get("code") == GEMINI_API_NOT_APPROVED.code:
                return GEMINI_API_NOT_APPROVED
            return GEMINI_LOOKUP_UNAVAILABLE
        except Exception:
            return GEMINI_LOOKUP_UNAVAILABLE
        return None


def _session(route: ResolvedUpstreamRoute | None, allow_direct: bool) -> tuple[aiohttp.ClientSession, dict[str, Any]]:
    if route is None and not allow_direct:
        raise gemini_error(_UNREACHABLE)
    endpoint = route.endpoint if route is not None else None
    if endpoint is not None and endpoint.scheme not in {"http", "https", "socks5", "socks5h"}:
        raise gemini_error(_UNREACHABLE)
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


async def _validate(response: aiohttp.ClientResponse, media: str, scheduler: Scheduler) -> None:
    if response.status != 200:
        error: JsonValue = None
        if (
            response.status == 429
            and response.content_type == "application/json"
            and response.headers.get("Content-Encoding", "identity").lower() == "identity"
        ):
            try:
                async with scheduler.timeout(1.0):
                    error = (await read_gemini_json(response.content, max_bytes=16 * 1024)).get("error")
            except (GeminiWireError, *_NETWORK_ERRORS, *_DEADLINE_ERRORS):
                pass  # The HTTP refusal remains authoritative even with an unreadable error body.
        failure = gemini_rejection(response.status, error)
        retry_after = None
        if isinstance(failure, GeminiPressure):
            values = response.headers.getall("Retry-After", [])
            if len(values) == 1 and re.fullmatch(r"[0-9]{1,9}", values[0].strip()):
                retry_after = int(values[0]) or None
        raise gemini_error(failure, response.status, retry_after=retry_after)
    if (
        response.content_type != media
        or (response.charset or "utf-8").lower() != "utf-8"
        or response.headers.get("Content-Encoding", "identity").lower() != "identity"
    ):
        raise gemini_error(_INVALID, response.status)


def _project_headers(token: str, project: str) -> dict[str, str]:
    if not valid_gemini_project(project):
        raise gemini_error(_PROJECT_REQUIRED)
    if not _BEARER.fullmatch(token):
        raise gemini_error(gemini_rejection(401))
    return {"Authorization": f"Bearer {token}", "x-goog-user-project": project, "Accept": "application/json"}


async def _metadata(response: aiohttp.ClientResponse, *, max_bytes: int, scheduler: Scheduler) -> dict[str, JsonValue]:
    await _validate(response, "application/json", scheduler)
    metadata = await read_gemini_json(response.content, max_bytes=max_bytes)
    if "error" in metadata:
        error = metadata["error"]
        code = error.get("code") if isinstance(error, dict) else None
        raise gemini_error(gemini_rejection(code, error) if type(code) is int else _INVALID, 200)
    return metadata


def _supports_generation(metadata: dict[str, JsonValue]) -> bool:
    methods = metadata.get("supportedGenerationMethods")
    if not isinstance(methods, list) or not all(isinstance(item, str) and item.strip() for item in methods):
        raise gemini_error(_INVALID, 200)
    return "generateContent" in methods


def _add_models(page: dict[str, JsonValue], inventory: dict[str, bool], token: str, project: str) -> None:
    models = page.get("models")
    if not isinstance(models, list) or len(models) > _PAGE_SIZE or "errors" in page:
        raise gemini_error(_INVALID, 200)
    for item in models:
        if not isinstance(item, dict) or "error" in item:
            raise gemini_error(_INVALID, 200)
        name = item.get("name")
        if not isinstance(name, str) or not name.startswith("models/"):
            raise gemini_error(_INVALID, 200)
        slug = name.removeprefix("models/")
        if not valid_gemini_slug(slug) or token in slug or project == slug:
            raise gemini_error(_INVALID, 200)
        supported = _supports_generation(item)
        if inventory.setdefault(slug, supported) != supported:
            raise gemini_error(_INVALID, 200)


async def fetch_gemini_models(
    *,
    project: str,
    access_token: str,
    verify: Callable[[], Awaitable[None]],
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool,
    scheduler: Scheduler,
) -> tuple[str, ...]:
    headers = _project_headers(access_token, project)
    inventory: dict[str, bool] = {}
    tokens: set[str] = set()
    params = {"pageSize": str(_PAGE_SIZE)}
    try:
        session, proxy = _session(route, allow_direct_egress)
        try:
            async with scheduler.timeout(SOURCE_HEADER_DEADLINE_SECONDS):
                for _ in range(_MAX_PAGES):
                    await verify()
                    async with session.get(
                        _MODELS, params=params, headers=headers, allow_redirects=False, **proxy
                    ) as response:
                        page = await _metadata(response, max_bytes=_PAGE_BYTES, scheduler=scheduler)
                    _add_models(page, inventory, access_token, project)
                    cursor = page.get("nextPageToken", "")
                    if cursor == "":
                        if not tokens.isdisjoint(inventory):
                            raise gemini_error(_INVALID, 200)
                        return tuple(sorted(slug for slug, supported in inventory.items() if supported))
                    if (
                        not isinstance(cursor, str)
                        or len(cursor) > 2048
                        or not cursor.isascii()
                        or not cursor.isprintable()
                        or cursor.strip() != cursor
                        or cursor in tokens
                        or access_token in cursor
                    ):
                        raise gemini_error(_INVALID, 200)
                    tokens.add(cursor)
                    params["pageToken"] = cursor
                raise gemini_error(_INVALID, 200)
        finally:
            cancellation = await _await_cleanup_deferring_cancellation(session.close(), scheduler=scheduler)
            if cancellation is not None:
                raise cancellation
    except _DEADLINE_ERRORS:
        raise gemini_error(_TIMEOUT) from None
    except GeminiWireError:
        raise gemini_error(_INVALID, 200) from None
    except (*_NETWORK_ERRORS, ValueError, TypeError):
        raise gemini_error(_UNREACHABLE) from None


async def _check_model(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str],
    model: str,
    proxy: dict[str, Any],
    scheduler: Scheduler,
) -> None:
    async with session.get(url, headers=headers, allow_redirects=False, **proxy) as response:
        metadata = await _metadata(response, max_bytes=_METADATA_BYTES, scheduler=scheduler)
        if metadata.get("name") != f"models/{model}":
            raise gemini_error(_MODEL_MISMATCH, 200)
        if not _supports_generation(metadata):
            raise gemini_error(_METHOD, 200)


async def _open(
    guard: _Guard,
    lease: ServingLease,
    stack: AsyncExitStack,
    project: str,
    url: str,
    route: ResolvedUpstreamRoute | None,
    allow_direct: bool,
    on_route: Callable[[ServingRoute], None] | None,
) -> aiohttp.ClientResponse:
    if failure := await guard.check(lease):
        raise gemini_error(failure)
    require_gemini_ready(guard.pool, guard.turn.scope)
    if on_route is not None and lease.route is not None:
        on_route(lease.route)
    headers = _project_headers(lease.credentials.access_token, project)
    try:
        session, proxy = _session(route, allow_direct)
        stack.push_async_callback(session.close)
        async with guard.scheduler.timeout(SOURCE_HEADER_DEADLINE_SECONDS):
            await _check_model(session, url, headers, guard.turn.scope.upstream_model, proxy, guard.scheduler)
        if failure := await guard.check(lease):
            raise gemini_error(failure)
        require_gemini_ready(guard.pool, guard.turn.scope)
        media = "text/event-stream" if guard.turn.stream else "application/json"
        method = "streamGenerateContent?alt=sse" if guard.turn.stream else "generateContent"
        headers.update({"Accept": media, "Content-Type": "application/json"})
        async with guard.scheduler.timeout(SOURCE_HEADER_DEADLINE_SECONDS if guard.turn.stream else _TOTAL_SECONDS):
            response = await session.post(
                f"{url}:{method}", headers=headers, data=guard.turn.json_bytes, allow_redirects=False, **proxy
            )
        stack.callback(response.close)
        await _validate(response, media, guard.scheduler)
        return response
    except _DEADLINE_ERRORS:
        raise gemini_error(_TIMEOUT) from None
    except GeminiWireError:
        raise gemini_error(_INVALID, 200) from None
    except (*_NETWORK_ERRORS, ValueError, TypeError):
        raise gemini_error(_UNREACHABLE) from None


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
    settle_usage: SettleGeminiUsage | None,
) -> AsyncGenerator[bytes, None]:
    async def revalidate() -> SourceTerminalFailure | None:
        failure = await guard.check(lease)
        return _TIMEOUT if clock.monotonic() >= deadline else failure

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
                if failure := await revalidate():
                    final = projector.fail(failure)
                elif settle_usage is not None:
                    final = await projector.finish_settled(settle_usage, revalidate)
                else:
                    final = projector.finish()
                break
            timeout = idle
            for frame in projector.feed(chunk):
                yield frame
            if holder.terminal_failure is not None:
                return
    for frame in final:
        yield frame


async def acquire_gemini_lease(
    pool: ProviderServingPool, owner: ServingOwner, *, model: str | None, scheduler: Scheduler
) -> ServingLease:
    selection = ServingSelection(
        exclusive=True, provider_project_id=gemini_project(owner), upstream_model=model, required_owner=owner
    )
    try:
        async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
            lease = await pool.acquire(ProviderKey.GEMINI, selection=selection)
    except ServingAccountsBusy:
        raise gemini_error(
            SourceTerminalFailure(503, "model_source_busy", "The selected Gemini account is busy.")
        ) from None
    except Exception:
        raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None
    if lease is None:
        raise gemini_error(SourceTerminalFailure(503, "gemini_owner_unavailable", "Gemini grant or model unavailable."))
    return lease


def _finish_lease(
    guard: _Guard,
    lease: ServingLease,
    holder: SourceUsageHolder,
    retry_after: int | None,
    defer: DeferFailureHealth | None,
) -> None:
    failure = holder.terminal_failure
    if defer is None:
        guard.pool.release(lease)
    elif isinstance(failure, GeminiPressure):
        kind = failure.kind

        async def apply(confirmed: bool) -> None:
            applied = False
            try:
                if confirmed and await guard.check(lease) is None:
                    guard.pool.report_failure(lease, kind, retry_after_seconds=retry_after)
                    applied = True
            except Exception:
                logging.getLogger(__name__).warning("gemini_health_update_failed")
            finally:
                if not applied:
                    guard.pool.release(lease)

        defer(apply)
    elif failure is None and holder.terminal_kind in ("completed", "incomplete"):
        guard.pool.report_success(lease)
    else:
        guard.pool.release(lease)


@asynccontextmanager
async def open_gemini_exchange(
    history: GeminiToolHistory,
    turn: GeminiToolTurn,
    *,
    pool: ProviderServingPool,
    resolve_access: ResolveAccess,
    route: ResolvedUpstreamRoute | None,
    on_route: Callable[[ServingRoute], None] | None = None,
    defer_failure_health: DeferFailureHealth | None = None,
    settle_usage: SettleGeminiUsage | None = None,
    inspect_raster: InspectGeminiRaster | None = None,
    allow_direct_egress: bool = False,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> AsyncGenerator[GeminiExchange, None]:
    project, url = _target(turn.scope)
    if turn.image_operation is not None and (inspect_raster is None or settle_usage is None):
        raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE)
    guard = _Guard(history, turn, resolve_access, pool, scheduler)
    if failure := await guard.check():
        raise gemini_error(failure)
    try:
        lease = await acquire_gemini_lease(pool, turn.scope.owner, model=turn.scope.upstream_model, scheduler=scheduler)
    except ModelSourceForwardingError:
        require_gemini_ready(pool, turn.scope)
        raise
    stack = AsyncExitStack()
    holder = SourceUsageHolder()
    retry_after = None
    try:
        deadline = clock.monotonic() + _TOTAL_SECONDS
        try:
            async with scheduler.timeout(_TOTAL_SECONDS):
                response = await _open(guard, lease, stack, project, url, route, allow_direct_egress, on_route)
        except _GeminiError as exc:
            holder.terminal_failure = exc.failure
            retry_after = exc.retry_after_seconds
            raise
        except TimeoutError:
            raise gemini_error(_TIMEOUT) from None
        projector = GeminiResponsesProjector(history, turn, holder, clock=clock, inspect_raster=inspect_raster)
        frames = _frames(response, guard, lease, projector, holder, clock, deadline, settle_usage)
        stack.push_async_callback(frames.aclose)
        yield GeminiExchange(frames, projector, holder)
    finally:
        try:
            cancellation = await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
            if cancellation is not None:
                raise cancellation
        finally:
            _finish_lease(guard, lease, holder, retry_after, defer_failure_health)
