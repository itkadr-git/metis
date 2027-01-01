"""Paired Codex tool comparisons. Only aggregate usage leaves a run."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from app.core.types import JsonValue
from app.core.utils.time import utcnow
from app.modules.cache_isolation_probe.prefix import PROBE_INSTRUCTIONS, build_probe_prefix, new_probe_nonce
from app.modules.model_sources.tool_fingerprints import ToolFingerprints

if TYPE_CHECKING:
    from app.modules.cache_isolation_probe.sender import CacheProbeSenderPort, ProbeSendResult


type ToolChange = Literal["unchanged", "reordered", "changed"]
type StopReason = Literal["account_unavailable", "pool_under_pressure", "call_failed", "schema_mismatch"]
_VARIANTS: tuple[ToolChange, ...] = ("unchanged", "reordered", "changed")
_ROUNDS = (_VARIANTS, _VARIANTS[::-1])
COMPARISONS_PER_SERIES = len(_ROUNDS)
TOTAL_CALLS = COMPARISONS_PER_SERIES * (len(_VARIANTS) + 1)


def _declarations(change: ToolChange) -> list[JsonValue]:
    field = {"type": "string", "description": "Inert comparison value"}
    if change == "reordered":
        field = dict(reversed(field.items()))
    elif change == "changed":
        field["type"] = "number"
    return [
        {
            "type": "function",
            "name": "probe_reference",
            "parameters": {"type": "object", "properties": {"value": field}},
        }
    ]


def estimated_comparison_tokens(prefix_tokens: int) -> int:
    # Count one token per ASCII byte for the small variable overhead, on top of the corpus estimate.
    overhead = max(len(json.dumps(_declarations(change))) for change in _VARIANTS)
    return TOTAL_CALLS * (prefix_tokens + overhead + len(PROBE_INSTRUCTIONS))


@dataclass(frozen=True, slots=True, repr=False)
class ToolInput:
    workspace_id: str
    tools: list[JsonValue]
    fingerprints: ToolFingerprints


@dataclass(slots=True)
class ToolSeries:
    change: ToolChange
    attempted: int = 0
    measured: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0

    @property
    def cache_hit_ratio(self) -> float | None:
        return self.cached_tokens / self.input_tokens if self.input_tokens else None

    def observe(self, result: ProbeSendResult) -> None:
        size, cached = result.input_tokens, result.cached_tokens
        if (
            result.ok
            and type(size) is int
            and type(cached) is int
            and 0 <= cached <= size <= 2_147_483_647
            and size > 0
        ):
            self.measured += 1
            self.input_tokens += size
            self.cached_tokens += cached


@dataclass(frozen=True, slots=True)
class ToolComparison:
    run_id: str
    model: str
    started_at: datetime
    completed_at: datetime
    total_calls: int
    stopped_reason: StopReason | None
    series: tuple[ToolSeries, ...]


async def compare_tool_cache(
    sender: CacheProbeSenderPort,
    *,
    account_id: str,
    workspace_id: str,
    model: str,
    check_eligibility: Callable[[], Awaitable[StopReason | None]],
) -> ToolComparison:
    run_id = uuid4().hex
    started_at = utcnow()
    series = {change: ToolSeries(change) for change in _VARIANTS}
    attempts = 0

    def finish(reason: StopReason | None) -> ToolComparison:
        return ToolComparison(run_id, model, started_at, utcnow(), attempts, reason, tuple(series.values()))

    for order in _ROUNDS:
        prefix = build_probe_prefix(new_probe_nonce())
        baseline: ToolFingerprints | None = None
        for change in (None, *order):
            try:
                reason = await check_eligibility()
            except Exception:
                return finish("call_failed")
            if reason is not None:
                return finish(reason)
            tools = _declarations(change or "unchanged")
            fingerprints = ToolFingerprints.capture(tools, baseline)
            if fingerprints.change_from(baseline) != (change or "first"):
                return finish("schema_mismatch")
            attempts += 1
            if change is not None:
                series[change].attempted += 1
            try:
                result = await sender.send(
                    account_id, model=model, prefix=prefix, tool_input=ToolInput(workspace_id, tools, fingerprints)
                )
            except Exception:
                # Transport exceptions may contain a request or a response body.
                return finish("call_failed")
            if not result.ok:
                if result.error_code == "account_not_active":
                    return finish("account_unavailable")
                if result.error_code == "tool_schema_mismatch":
                    return finish("schema_mismatch")
                return finish("call_failed")
            if change is None:
                baseline = fingerprints
            else:
                series[change].observe(result)
    return finish(None)
