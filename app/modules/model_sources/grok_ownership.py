"""Worker-local ownership of opaque Grok reasoning returned by successful turns."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256

from app.core.clock import REAL_CLOCK, Clock
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.account_providers.serving import ServingOwner

_MAX_BLOCKS_PER_TURN = 1024


class InvalidGrokState(ValueError):
    """The supplied blocks have no single verified owner in this scope."""


@dataclass(frozen=True, slots=True, repr=False)
class _Binding:
    owner: ServingOwner | None
    expires: float


class GrokStateIndex:
    def __init__(self, *, clock: Clock = REAL_CLOCK, capacity: int = 16384, ttl_seconds: float = 1800) -> None:
        if capacity <= 0 or ttl_seconds <= 0:
            raise ValueError("Grok ownership bounds must be positive")
        self._clock = clock
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._bindings: OrderedDict[bytes, _Binding] = OrderedDict()

    def clear(self) -> None:
        self._bindings.clear()

    def _live(self, key: bytes, now: float) -> _Binding | None:
        binding = self._bindings.get(key)
        if binding is not None and binding.expires <= now:
            del self._bindings[key]
            return None
        return binding

    def owner(self, keys: set[bytes]) -> ServingOwner | None:
        now = self._clock.monotonic()
        required = None
        for key in keys:
            binding = self._live(key, now)
            if binding is None or binding.owner is None or (required is not None and binding.owner != required):
                raise InvalidGrokState()
            required = binding.owner
        return required

    def publish(self, keys: set[bytes], issuer: ServingOwner) -> None:
        now = self._clock.monotonic()
        for key in keys:
            current = self._live(key, now)
            # Conflicting issuers make a block unusable, even for the last writer.
            owner = issuer if current is None or current.owner == issuer else None
            self._bindings[key] = _Binding(owner, now + self._ttl_seconds)
            self._bindings.move_to_end(key)
        while len(self._bindings) > self._capacity:
            self._bindings.popitem(last=False)


GROK_STATE_INDEX = GrokStateIndex()


@dataclass(slots=True, repr=False)
class GrokStateTurn:
    _index: GrokStateIndex
    _scope: bytes
    _incoming: set[bytes]
    required_owner: ServingOwner | None
    issuer: ServingOwner | None = None
    _issued: set[bytes] = field(default_factory=set)

    @classmethod
    def prepare(cls, index: GrokStateIndex, scope: bytes, items: JsonValue) -> GrokStateTurn:
        incoming: set[bytes] = set()
        if isinstance(items, list):
            for item in items:
                if not is_json_mapping(item) or item.get("type") != "reasoning":
                    continue
                block = item.get("encrypted_content")
                if block is None:
                    continue
                if not isinstance(block, str) or not block.strip():
                    raise InvalidGrokState()
                try:
                    incoming.add(sha256(scope + block.encode()).digest())
                except UnicodeEncodeError:
                    raise InvalidGrokState() from None
                if len(incoming) > _MAX_BLOCKS_PER_TURN:
                    raise InvalidGrokState()
        return cls(index, scope, incoming, index.owner(incoming))

    def is_current(self) -> bool:
        try:
            return self._index.owner(self._incoming) == self.required_owner
        except InvalidGrokState:
            return False

    def _observe_item(self, item: JsonValue) -> None:
        if not is_json_mapping(item) or item.get("type") != "reasoning" or len(self._issued) >= _MAX_BLOCKS_PER_TURN:
            return
        block = item.get("encrypted_content")
        if isinstance(block, str) and block.strip():
            self._issued.add(sha256(self._scope + block.encode()).digest())

    def observe(self, event: Mapping[str, JsonValue]) -> None:
        kind = event.get("type")
        if kind == "response.output_item.done":
            self._observe_item(event.get("item"))
        elif kind in ("response.completed", "response.incomplete") and is_json_mapping(
            response := event.get("response")
        ):
            output = response.get("output")
            if isinstance(output, list):
                for item in output:
                    self._observe_item(item)

    def commit(self) -> None:
        issuer, self.issuer = self.issuer, None
        if issuer is None or (self.required_owner is not None and issuer != self.required_owner):
            return
        if self.is_current():
            self._index.publish(self._incoming | self._issued, issuer)
