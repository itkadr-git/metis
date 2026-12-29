"""Order-sensitive and order-insensitive fingerprints for tool diagnostics only."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from app.core.openai.requests import canonicalized_tools
from app.core.types import JsonValue


def _digest(tools: list[JsonValue]) -> bytes:
    encoded = json.dumps(tools, ensure_ascii=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).digest()


@dataclass(frozen=True, slots=True, repr=False)
class ToolFingerprints:
    wire: bytes
    canonical: bytes

    @classmethod
    def capture(cls, tools: list[JsonValue], previous: ToolFingerprints | None) -> ToolFingerprints:
        wire = _digest(tools)
        if previous is not None and wire == previous.wire:
            return previous
        return cls(wire, _digest(canonicalized_tools(tools)))

    def change_from(self, previous: ToolFingerprints | None) -> Literal["first", "unchanged", "reordered", "changed"]:
        if previous is None:
            return "first"
        if previous.wire == self.wire:
            return "unchanged"
        return "reordered" if self.canonical == previous.canonical else "changed"
