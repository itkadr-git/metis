"""One worker's exclusive ownership of authorized, prepared Gemini Web clients."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.images import V1ImageResponse
from app.core.openai.requests import ResponsesRequest
from app.core.utils.shared_future import _await_task_deferring_cancellation
from app.db.models import GeminiWebProfile
from app.modules.model_sources.forwarding import (
    SOURCE_CONNECT_DEADLINE_SECONDS,
    SourceResponsesCompletion,
    SourceTerminalFailure,
)
from app.modules.model_sources.gemini_mapping import GeminiImageOperation
from app.modules.model_sources.gemini_transport import gemini_error
from app.modules.model_sources.gemini_web_driver import GeminiWebClient, gemini_web_conversation
from app.modules.model_sources.gemini_web_text import GeminiWebConversation, GeminiWebScope
from app.modules.proxy.gemini_output import GeminiImageRequest
from app.modules.proxy.gemini_web_images import WebImageClient, deliver_gemini_web_image

_MAX_HISTORIES = 32
_MAX_UNIX_EXPIRY = 253402300799  # Last second representable by datetime in UTC.
_DENIED = SourceTerminalFailure(403, "gemini_access_changed", "Gemini Web session access is unavailable.")
_BUSY = SourceTerminalFailure(429, "gemini_web_busy", "This Gemini Web profile is busy.")
_UNAVAILABLE = SourceTerminalFailure(503, "gemini_web_unavailable", "Gemini Web session is unavailable.")
_CLOSE_FAILED = SourceTerminalFailure(503, "gemini_web_close_failed", "Gemini Web session cleanup failed.")


class ManagedWebClient(WebImageClient, Protocol):
    async def close(self) -> None: ...


type _Operation = Literal["text"] | GeminiImageOperation
type _Authorize = Callable[[GeminiWebScope, GeminiWebClient, _Operation], Awaitable[bool]]


@dataclass(slots=True, repr=False, eq=False)
class _Binding:
    number: int
    company: str
    email: str
    client: ManagedWebClient
    transport: object
    expires_at: float
    deadline: float
    generation: bytes = field(default_factory=lambda: uuid4().bytes)
    conversations: OrderedDict[GeminiWebScope, GeminiWebConversation] = field(default_factory=OrderedDict)
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Task[bool] | None = None

    def expired(self, clock: Clock) -> bool:
        return clock.monotonic() >= self.deadline or clock.time() >= self.expires_at


class GeminiWebSessions:
    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        authorize: _Authorize,
        confirm_unmetered: Callable[[GeminiWebScope, GeminiImageOperation], Awaitable[bool]],
        clock: Clock = REAL_CLOCK,
        scheduler: Scheduler = REAL_SCHEDULER,
    ) -> None:
        self._session_factory = session_factory
        self._authorize = authorize
        self._confirm = confirm_unmetered
        self._clock = clock
        self._scheduler = scheduler
        self._profiles: dict[int, _Binding] = {}
        self._closed = False
        self._close_slots = asyncio.Semaphore(8)

    async def _verify_inventory(self, binding: _Binding) -> None:
        try:
            async with self._scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with self._session_factory() as db:
                    profile = await db.get(GeminiWebProfile, binding.number)
                    matches = profile is not None and (profile.company_id, profile.email) == (
                        binding.company,
                        binding.email,
                    )
        except Exception:
            raise gemini_error(_UNAVAILABLE) from None
        if not matches:
            raise gemini_error(_DENIED)

    def _active(self, binding: _Binding) -> bool:
        if self._closed or binding.closing is not None or binding.expired(self._clock):
            return False
        try:
            return binding.client.client is binding.transport and binding.client.account_status.name == "AVAILABLE"
        except Exception:
            return False

    async def attach(
        self,
        client: ManagedWebClient,
        *,
        profile_number: int,
        company_id: str,
        verified_email: str,
        expires_at: float,
    ) -> bytes:
        """Take ownership only on success. The session issuer supplies the verified identity and Unix expiry."""
        try:
            transport = client.client
            can_close = callable(client.close)
        except Exception:
            raise gemini_error(_UNAVAILABLE) from None
        if (
            self._closed
            or transport is None
            or not can_close
            or type(profile_number) is not int
            or not 1 <= profile_number <= 2147483647
            or type(company_id) is not str
            or type(verified_email) is not str
            or type(expires_at) not in (int, float)
            or not self._clock.time() < expires_at <= _MAX_UNIX_EXPIRY
        ):
            raise gemini_error(_DENIED)
        deadline = self._clock.monotonic() + (expires_at - self._clock.time())
        binding = _Binding(profile_number, company_id, verified_email, client, transport, expires_at, deadline)
        await self._verify_inventory(binding)
        if not self._active(binding):
            raise gemini_error(_DENIED)
        if profile_number in self._profiles or any(
            row.client is client or row.transport is transport or row.email == verified_email
            for row in self._profiles.values()
        ):
            raise gemini_error(_BUSY)
        binding.idle.set()
        self._profiles[profile_number] = binding
        return binding.generation

    @asynccontextmanager
    async def _claim(self, scope: GeminiWebScope) -> AsyncGenerator[_Binding, None]:
        binding = self._profiles.get(scope.profile_number)
        if binding is None or binding.generation != scope.generation or not self._active(binding):
            raise gemini_error(_DENIED)
        if not binding.idle.is_set():
            raise gemini_error(_BUSY)
        binding.idle.clear()
        try:
            await self._verify_inventory(binding)
            if not self._active(binding):
                raise gemini_error(_DENIED)
            yield binding
        finally:
            binding.idle.set()

    async def _allowed(
        self, binding: _Binding, scope: GeminiWebScope, client: GeminiWebClient, operation: _Operation
    ) -> bool:
        return (
            client is binding.client
            and self._active(binding)
            and await self._authorize(scope, client, operation) is True
            and self._active(binding)
        )

    async def respond(
        self,
        scope: GeminiWebScope,
        request: ResponsesRequest,
        *,
        send: Callable[[bytes], Awaitable[None]] | None = None,
    ) -> SourceResponsesCompletion:
        async with self._claim(scope) as binding:
            conversation = binding.conversations.get(scope)
            if conversation is None:
                conversation = gemini_web_conversation(
                    scope,
                    binding.client,
                    lambda requested, client: self._allowed(binding, requested, client, "text"),
                    clock=self._clock,
                    scheduler=self._scheduler,
                )
            reply = await conversation.respond(scope, request, send=send)
            binding.conversations[scope] = conversation
            binding.conversations.move_to_end(scope)
            if len(binding.conversations) > _MAX_HISTORIES:
                binding.conversations.popitem(last=False)
            return reply

    async def image(
        self,
        scope: GeminiWebScope,
        request: GeminiImageRequest,
        *,
        send: Callable[[str], Awaitable[None]] | None = None,
    ) -> V1ImageResponse | None:
        async with self._claim(scope) as binding:
            return await deliver_gemini_web_image(
                scope,
                binding.client,
                request,
                authorize=lambda requested, client, operation: self._allowed(binding, requested, client, operation),
                confirm_unmetered=self._confirm,
                send=send,
                clock=self._clock,
                scheduler=self._scheduler,
            )

    async def _close(self, binding: _Binding) -> bool:
        await binding.idle.wait()
        binding.conversations.clear()
        async with self._close_slots:
            try:
                async with self._scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                    await binding.client.close()
            except (Exception, asyncio.CancelledError):
                # Waiter cancellation is shielded separately; a cancelled driver close leaves ownership uncertain.
                return False
        del self._profiles[binding.number]
        return True

    async def _drain(self, bindings: Iterable[_Binding]) -> None:
        jobs = []
        for binding in bindings:
            if binding.closing is None:
                binding.closing = self._scheduler.create_task(self._close(binding), name="gemini-web-close")
            jobs.append(binding.closing)
        cancellation = None
        success = True
        for job in jobs:
            closed, cancelled = await _await_task_deferring_cancellation(job)
            cancellation = cancellation or cancelled
            success = success and closed
        if cancellation is not None:
            raise cancellation
        if not success:
            raise gemini_error(_CLOSE_FAILED)

    async def retire(self, profile_number: int, generation: bytes) -> None:
        binding = self._profiles.get(profile_number)
        if binding is not None and binding.generation == generation:
            await self._drain([binding])

    async def sweep_expired(self) -> None:
        await self._drain([row for row in self._profiles.values() if row.expired(self._clock)])

    async def aclose(self) -> None:
        self._closed = True
        await self._drain(list(self._profiles.values()))
