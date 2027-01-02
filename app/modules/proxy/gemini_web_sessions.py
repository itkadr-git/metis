"""One worker's exclusive ownership of authorized, prepared Gemini Web clients."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import uuid4
from weakref import WeakSet

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.images import V1ImageResponse
from app.core.openai.requests import ResponsesRequest
from app.core.utils.shared_future import _await_task_deferring_cancellation
from app.db.models import GeminiWebProfile
from app.modules.account_providers.gemini_web_profiles import WebProfileBatch, WebSessionState
from app.modules.dashboard_users.repository import is_valid_email, normalize_email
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
type GeminiWebAuthorize = Callable[[GeminiWebScope, GeminiWebClient, _Operation], Awaitable[bool]]


@dataclass(frozen=True, slots=True, eq=False, repr=False, weakref_slot=True)
class GeminiWebGrant:
    """One verified sign-in. Its issuer retains this instance until revocation or renewal."""

    client: ManagedWebClient
    transport: object
    company_id: str
    profile_number: int
    subject: str
    email: str | None
    email_verified: bool
    expires_at: float

    def checked_address(self, company: str, number: int) -> str:
        if (
            type(self.company_id) is not str
            or type(self.profile_number) is not int
            or self.profile_number != number
            or type(self.subject) is not str
            or not 0 < len(self.subject) <= 255
            or not self.subject.isascii()
            or not self.subject.isprintable()
            or " " in self.subject
            or self.email_verified is not True
            or type(self.email) is not str
            or not self.email.isascii()
            or not self.email.isprintable()
        ):
            raise gemini_error(_DENIED)
        email = normalize_email(self.email)
        if email is None or not is_valid_email(email):
            raise gemini_error(_DENIED)
        try:
            WebProfileBatch.from_registry(company, self.company_id, {number: email})
        except ValueError:
            raise gemini_error(_DENIED) from None
        return email


@dataclass(slots=True, repr=False, eq=False)
class _Binding:
    grant: GeminiWebGrant
    email: str
    deadline: float
    revoked: bool = False
    generation: bytes = field(default_factory=lambda: uuid4().bytes)
    conversations: OrderedDict[GeminiWebScope, GeminiWebConversation] = field(default_factory=OrderedDict)
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Task[bool] | None = None

    @property
    def client(self) -> ManagedWebClient:
        return self.grant.client

    @property
    def number(self) -> int:
        return self.grant.profile_number


class GeminiWebSessions:
    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        resolve_grant: Callable[[ManagedWebClient], GeminiWebGrant | None],
        authorize: GeminiWebAuthorize,
        confirm_unmetered: Callable[[GeminiWebScope, GeminiImageOperation], Awaitable[bool]],
        admission_open: Callable[[], bool] | None = None,
        clock: Clock = REAL_CLOCK,
        scheduler: Scheduler = REAL_SCHEDULER,
    ) -> None:
        self._session_factory = session_factory
        self._resolve_grant = resolve_grant
        self._authorize = authorize
        self._confirm = confirm_unmetered
        self._admission_open = admission_open
        self._handoffs = 0
        self._handoffs_idle = asyncio.Event()
        self._handoffs_idle.set()
        self._clock = clock
        self._scheduler = scheduler
        self._profiles: dict[int, _Binding] = {}
        self._owners: dict[int, tuple[str, str]] = {}
        self._subjects: dict[str, int] = {}
        self._used: WeakSet[GeminiWebGrant] = WeakSet()
        self._closed = False
        self._close_slots = asyncio.Semaphore(8)

    async def _verify_inventory(self, binding: _Binding) -> None:
        try:
            async with self._scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with self._session_factory() as db:
                    profile = await db.get(GeminiWebProfile, binding.number)
                    matches = profile is not None and (profile.company_id, profile.email) == (
                        binding.grant.company_id,
                        binding.email,
                    )
        except Exception:
            raise gemini_error(_UNAVAILABLE) from None
        if not matches:
            binding.revoked = True
            raise gemini_error(_DENIED)

    def _inspect(self, binding: _Binding) -> WebSessionState:
        if binding.closing is not None:
            return "cleanup_failed" if binding.closing.done() else "closing"
        if self._closed:
            return "closing"
        grant = binding.grant
        try:
            if self._clock.monotonic() >= binding.deadline or self._clock.time() >= grant.expires_at:
                return "expired"
            if (
                binding.revoked
                or self._resolve_grant(binding.client) is not grant
                or binding.client.client is not grant.transport
                or binding.client.account_status.name != "AVAILABLE"
            ):
                return "unconfirmed"
        except Exception:
            return "unconfirmed"
        return "idle" if binding.idle.is_set() else "busy"

    def profile_state(self, profile: GeminiWebProfile) -> WebSessionState:
        """Inventory reads must never latch a revocation or claim a session."""
        binding = self._profiles.get(profile.number)
        if binding is None:
            return "missing"
        if (profile.company_id, profile.email) != (binding.grant.company_id, binding.email):
            return "unconfirmed"
        return self._inspect(binding)

    def _active(self, binding: _Binding) -> bool:
        state = self._inspect(binding)
        if state in ("expired", "unconfirmed"):
            binding.revoked = True
        return state in ("idle", "busy")

    def _accepting(self) -> bool:
        return not self._closed and (self._admission_open is None or self._admission_open() is True)

    async def attach(self, client: ManagedWebClient, *, profile_number: int, company_id: str) -> bytes:
        """Take ownership only after the issuer and local profile agree on this sign-in."""
        if not self._accepting() or type(profile_number) is not int or not 1 <= profile_number <= 2147483647:
            raise gemini_error(_DENIED)
        try:
            grant = self._resolve_grant(client)
            transport = client.client
            can_close = callable(client.close)
        except Exception:
            raise gemini_error(_UNAVAILABLE) from None
        now = self._clock.time()
        if (
            type(grant) is not GeminiWebGrant
            or grant.client is not client
            or transport is None
            or grant.transport is not transport
            or not can_close
            or type(company_id) is not str
            or type(grant.expires_at) not in (int, float)
            or not now < grant.expires_at <= _MAX_UNIX_EXPIRY
        ):
            raise gemini_error(_DENIED)
        email = grant.checked_address(company_id, profile_number)
        binding = _Binding(grant, email, self._clock.monotonic() + (grant.expires_at - now))
        self._handoffs += 1
        self._handoffs_idle.clear()
        try:
            await self._verify_inventory(binding)
        finally:
            self._handoffs -= 1
            if not self._handoffs:
                self._handoffs_idle.set()
        owner = (company_id, grant.subject)
        if (
            not self._accepting()
            or not self._active(binding)
            or self._owners.get(profile_number, owner) != owner
            or self._subjects.get(grant.subject, profile_number) != profile_number
        ):
            raise gemini_error(_DENIED)
        if profile_number in self._profiles or any(
            row.client is client or row.grant.transport is transport or row.email == email
            for row in self._profiles.values()
        ):
            raise gemini_error(_BUSY)
        if grant in self._used:
            raise gemini_error(_DENIED)
        self._used.add(grant)
        self._owners[profile_number] = owner
        self._subjects[grant.subject] = profile_number
        binding.idle.set()
        self._profiles[profile_number] = binding
        return binding.generation

    @asynccontextmanager
    async def _claim(self, scope: GeminiWebScope) -> AsyncGenerator[_Binding, None]:
        binding = self._profiles.get(scope.profile_number)
        if (
            not self._accepting()
            or binding is None
            or binding.generation != scope.generation
            or not self._active(binding)
        ):
            raise gemini_error(_DENIED)
        if not binding.idle.is_set():
            raise gemini_error(_BUSY)
        binding.idle.clear()
        try:
            await self._verify_inventory(binding)
            if not self._accepting() or not self._active(binding):
                raise gemini_error(_DENIED)
            yield binding
        finally:
            try:
                self._active(binding)
            finally:
                binding.idle.set()

    async def _allowed(
        self, binding: _Binding, scope: GeminiWebScope, client: GeminiWebClient, operation: _Operation
    ) -> bool:
        if client is not binding.client or not self._active(binding):
            return False
        try:
            allowed = await self._authorize(scope, client, operation)
        finally:
            active = self._active(binding)
        return active and allowed is True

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
        await self._drain([row for row in self._profiles.values() if not self._active(row)])

    async def aclose(self) -> None:
        self._closed = True
        try:
            await self._drain(list(self._profiles.values()))
        finally:
            await self._handoffs_idle.wait()
