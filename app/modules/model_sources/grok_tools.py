"""Tool restrictions and bounded schema comparisons for Grok Responses."""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

from app.core.clock import Clock
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import canonicalized_tools, normalize_tool_type
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping

if TYPE_CHECKING:
    from app.modules.model_sources.forwarding import SourceUsage

logger = logging.getLogger(__name__)
_MAX_BASELINES = 4096


def _declarations(payload: Mapping[str, JsonValue]) -> list[JsonValue]:
    tools = payload.get("tools")
    declarations = list(tools) if isinstance(tools, list) else []
    items = payload.get("input")
    if isinstance(items, list):
        for item in items:
            if is_json_mapping(item) and item.get("type") == "additional_tools":
                extra = item.get("tools")
                if isinstance(extra, list):
                    declarations.extend(extra)
    return declarations


def _tool_id(value: JsonValue) -> tuple[str, str] | None:
    if not is_json_mapping(value) or not isinstance(kind := value.get("type"), str) or not kind:
        return None
    if kind in ("function", "custom", "namespace"):
        name = value.get("name")
        return (kind, name) if isinstance(name, str) and name.strip() else None
    return normalize_tool_type(kind), ""


def reconcile_grok_tool_choice(payload: dict[str, JsonValue], requested: JsonValue) -> None:
    """Keep the client's restriction even if the common capability filter removed it."""
    if requested is None or requested == "auto":
        return
    if requested == "none":
        payload["tool_choice"] = "none"
        return
    available = {identity for tool in _declarations(payload) if (identity := _tool_id(tool)) is not None}
    if requested == "required" and available:
        payload["tool_choice"] = "required"
        return
    if is_json_mapping(requested):
        if requested.get("type") == "allowed_tools":
            allowed = requested.get("tools")
            if isinstance(allowed, list) and requested.get("mode") in ("auto", "required"):
                kept: list[JsonValue] = []
                for entry in allowed:
                    identity = _tool_id(entry)
                    if identity is not None and identity in available and is_json_mapping(entry):
                        kept.append({**entry, "type": identity[0]})
                if kept:
                    payload["tool_choice"] = {**requested, "tools": kept}
                    return
        elif (identity := _tool_id(requested)) is not None and identity in available:
            payload["tool_choice"] = {**requested, "type": identity[0]}
            return
    raise ClientPayloadError(
        "The requested tool choice is unavailable for this Grok model. Select a declared supported tool.",
        code="grok_tool_choice_unavailable",
        param="tool_choice",
    )


def _is_invocation(item: JsonValue) -> bool:
    if not is_json_mapping(item) or not isinstance(kind := item.get("type"), str):
        return False
    return kind.endswith("_call") or kind in ("mcp_approval_request", "mcp_list_tools")


def grok_event_invokes_tool(event: Mapping[str, JsonValue]) -> bool:
    kind = event.get("type")
    if isinstance(kind, str) and kind.startswith("response."):
        family = kind.split(".", 2)[1]
        if family.endswith(("_call", "_call_arguments", "_call_input")) or family.startswith("mcp_"):
            return True
    if _is_invocation(event.get("item")):
        return True
    response = event.get("response")
    output = response.get("output") if is_json_mapping(response) else None
    return isinstance(output, list) and any(_is_invocation(item) for item in output)


@dataclass(frozen=True, slots=True, repr=False)
class _Schema:
    wire: bytes
    canonical: bytes
    expires: float


_BASELINES: OrderedDict[bytes, _Schema] = OrderedDict()


def clear_grok_tool_baselines() -> None:
    _BASELINES.clear()


def _digest(tools: list[JsonValue]) -> bytes:
    encoded = json.dumps(tools, ensure_ascii=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).digest()


@dataclass(frozen=True, slots=True, repr=False)
class GrokToolObservation:
    key: bytes
    previous: _Schema | None
    wire: bytes
    canonical: bytes
    clock: Clock
    ttl: int

    @classmethod
    def prepare(
        cls, payload: Mapping[str, JsonValue], *, key: bytes, clock: Clock, ttl: int
    ) -> GrokToolObservation | None:
        previous = _BASELINES.get(key)
        if previous is not None and previous.expires <= clock.monotonic():
            del _BASELINES[key]
            previous = None
        tools = _declarations(payload)
        if not tools and previous is None:
            return None
        wire = _digest(tools)
        canonical = (
            previous.canonical
            if previous is not None and previous.wire == wire
            else _digest(canonicalized_tools(tools))
        )
        return cls(key, previous, wire, canonical, clock, ttl)

    def commit(self, usage: SourceUsage | None) -> None:
        if self.previous is None:
            change = "first"
        elif self.previous.wire == self.wire:
            change = "unchanged"
        elif self.previous.canonical == self.canonical:
            change = "reordered"
        else:
            change = "changed"
        if _BASELINES.get(self.key) is self.previous:
            _BASELINES[self.key] = _Schema(self.wire, self.canonical, self.clock.monotonic() + self.ttl)
            _BASELINES.move_to_end(self.key)
            if len(_BASELINES) > _MAX_BASELINES:
                _BASELINES.popitem(last=False)
        logger.info(
            "grok_tools schema=%s input_tokens=%s cached_tokens=%s",
            change,
            usage.input_tokens if usage is not None else "unknown",
            usage.cached_input_tokens if usage is not None and usage.cache_reported else "unknown",
        )
