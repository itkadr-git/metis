"""Worker-local Cursor conversation and pending-tool ownership."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import uuid4

from app.core.clock import REAL_CLOCK, Clock
from app.modules.account_providers.serving import ServingOwner


class CursorOwnershipError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class CursorConversationScope:
    access_hash: bytes = field(repr=False)
    source_id: str
    public_model: str
    upstream_model: str
    owner: ServingOwner


def cursor_access_scope(
    *,
    api_key_id: str,
    assigned_source_ids: set[str] | None,
    assigned_account_ids: set[str] | None,
    allowed_models: set[str] | None,
    enforced_model: str | None,
    source_id: str,
    public_model: str,
    upstream_model: str,
    client_session: str | None = None,
) -> bytes:
    encoded = json.dumps(
        [
            api_key_id,
            sorted(assigned_source_ids) if assigned_source_ids is not None else None,
            sorted(assigned_account_ids) if assigned_account_ids is not None else None,
            sorted(allowed_models) if allowed_models is not None else None,
            enforced_model,
            source_id,
            public_model,
            upstream_model,
            client_session,
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    return sha256(b"metis:cursor:owner:v1\0" + encoded).digest()


@dataclass(frozen=True, slots=True)
class PendingCursorCall:
    public_id: str
    upstream_id: str
    name: str
    arguments_hash: bytes = field(repr=False)


@dataclass(slots=True)
class CursorConversation:
    handle: str
    scope: CursorConversationScope
    upstream_uuid: str
    generation: int
    expires_at: float
    pending_calls: dict[str, PendingCursorCall] = field(default_factory=dict)
    completed_call_ids: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class CursorTurn:
    handle: str
    access_hash: bytes = field(repr=False)
    generation: int


class CursorOwnershipIndex:
    def __init__(self, *, clock: Clock = REAL_CLOCK, capacity: int = 4096, ttl_seconds: float = 1800.0) -> None:
        if capacity <= 0 or ttl_seconds <= 0:
            raise ValueError("Cursor ownership bounds must be positive")
        self._clock = clock
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._items: OrderedDict[str, CursorConversation] = OrderedDict()
        self._active: set[str] = set()
        self._claims: dict[str, str] = {}

    def clear(self) -> None:
        self._items.clear()
        self._active.clear()
        self._claims.clear()

    def start(self, scope: CursorConversationScope) -> CursorTurn:
        self._purge()
        self._trim()
        handle = uuid4().hex
        conversation = CursorConversation(
            handle=handle,
            scope=scope,
            upstream_uuid=str(uuid4()),
            generation=1,
            expires_at=self._clock.monotonic() + self._ttl_seconds,
        )
        self._items[handle] = conversation
        self._active.add(handle)
        return CursorTurn(handle, scope.access_hash, conversation.generation)

    def continue_turn(self, turn: CursorTurn) -> CursorTurn:
        conversation = self._require(turn)
        if conversation.handle in self._active:
            raise CursorOwnershipError("Cursor conversation is already active")
        conversation.generation += 1
        conversation.pending_calls.clear()
        self._claims.pop(conversation.handle, None)
        conversation.expires_at = self._clock.monotonic() + self._ttl_seconds
        self._active.add(conversation.handle)
        self._items.move_to_end(conversation.handle)
        return CursorTurn(conversation.handle, conversation.scope.access_hash, conversation.generation)

    def conversation_id(self, turn: CursorTurn) -> str:
        return self._require(turn).upstream_uuid

    def validate_run(self, turn: CursorTurn, *, upstream_model: str, conversation_id: str, claim: str) -> None:
        conversation = self._require(turn)
        if conversation.scope.upstream_model != upstream_model or conversation.upstream_uuid != conversation_id:
            raise CursorOwnershipError("Cursor run is foreign to its conversation owner")
        if conversation.handle not in self._active:
            raise CursorOwnershipError("Cursor conversation is not active")
        current = self._claims.get(conversation.handle)
        if current is not None and current != claim:
            raise CursorOwnershipError("Cursor conversation is already active")
        self._claims[conversation.handle] = claim

    def claim_is_current(self, turn: CursorTurn, claim: str) -> bool:
        try:
            conversation = self._require(turn)
            self._require_claim(conversation, claim)
        except CursorOwnershipError:
            return False
        return True

    def finish(self, turn: CursorTurn, *, claim: str | None = None) -> None:
        conversation = self._require(turn)
        self._require_mutation_claim(conversation, claim)
        self._active.discard(conversation.handle)
        self._claims.pop(conversation.handle, None)
        conversation.expires_at = self._clock.monotonic() + self._ttl_seconds

    def abort(self, turn: CursorTurn, *, claim: str | None = None) -> None:
        conversation = self._require(turn)
        self._require_mutation_claim(conversation, claim)
        self._active.discard(conversation.handle)
        self._claims.pop(conversation.handle, None)

    def abort_unclaimed(self, turn: CursorTurn) -> None:
        conversation = self._require(turn)
        if conversation.handle in self._claims:
            raise CursorOwnershipError("Cursor conversation is already active")
        self.abort(turn)

    def is_current(self, turn: CursorTurn) -> bool:
        try:
            self._require(turn)
        except CursorOwnershipError:
            return False
        return True

    def register_calls(
        self, turn: CursorTurn, calls: Mapping[str, PendingCursorCall], *, claim: str | None = None
    ) -> None:
        conversation = self._require(turn)
        self._require_mutation_claim(conversation, claim)
        duplicated = (conversation.completed_call_ids | conversation.pending_calls.keys()).intersection(calls)
        if duplicated:
            raise CursorOwnershipError("Cursor tool call is already pending or completed")
        conversation.pending_calls.update(calls)

    def consume_result(self, turn: CursorTurn, call_id: str, *, claim: str | None = None) -> PendingCursorCall:
        conversation = self._require(turn)
        self._require_mutation_claim(conversation, claim)
        if call_id not in conversation.pending_calls:
            raise CursorOwnershipError("Cursor tool result is foreign, duplicated or late")
        call = conversation.pending_calls.pop(call_id)
        conversation.completed_call_ids.add(call_id)
        return call

    def _require(self, turn: CursorTurn) -> CursorConversation:
        self._purge()
        conversation = self._items.get(turn.handle)
        if (
            conversation is None
            or conversation.scope.access_hash != turn.access_hash
            or conversation.generation != turn.generation
        ):
            raise CursorOwnershipError("Cursor conversation is unavailable, foreign or stale")
        return conversation

    def _require_mutation_claim(self, conversation: CursorConversation, claim: str | None) -> None:
        if claim is not None:
            self._require_claim(conversation, claim)
        elif conversation.handle in self._claims:
            raise CursorOwnershipError("Cursor mutation requires the active run claim")

    def _require_claim(self, conversation: CursorConversation, claim: str) -> None:
        if conversation.handle not in self._active or self._claims.get(conversation.handle) != claim:
            raise CursorOwnershipError("Cursor run is inactive, foreign or stale")

    def _purge(self) -> None:
        now = self._clock.monotonic()
        for handle, conversation in tuple(self._items.items()):
            if conversation.expires_at <= now:
                self._items.pop(handle, None)
                self._active.discard(handle)
                self._claims.pop(handle, None)

    def _trim(self) -> None:
        while len(self._items) >= self._capacity:
            for handle in self._items:
                if handle not in self._active:
                    self._items.pop(handle)
                    break
            else:
                raise CursorOwnershipError("Cursor conversation capacity is exhausted")
