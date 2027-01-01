from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Protocol

from starlette.datastructures import State
from starlette.responses import JSONResponse

from app.core import shutdown
from app.db.session import get_background_session
from app.modules.api_keys.repository import ApiKeysRepository

_BRIDGE_COUNTS = (
    "http_bridge_pending_or_queued_requests",
    "http_bridge_pending_unknown_sessions",
    "http_bridge_inflight_session_creates",
    "http_bridge_background_cleanup_tasks",
)
_HEADERS = {"Cache-Control": "no-store"}


class _Observer(Protocol):
    def http_bridge_work_snapshot_nowait(self) -> dict[str, int | bool]: ...

    def request_persistence_pending_nowait(self) -> int: ...


@dataclass(slots=True, repr=False)
class OperatorDrain:
    deadline: float
    service: _Observer | None
    bridge_marked: bool = False


def _blocked(reason: str, **counts: int) -> JSONResponse:
    return JSONResponse({"status": "blocked", "reason": reason, **counts}, status_code=409, headers=_HEADERS)


def _unknown(reason: str) -> JSONResponse:
    return JSONResponse({"status": "unknown", "reason": reason}, status_code=503, headers=_HEADERS)


def _valid_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _drain_blocker(state: State, drain: OperatorDrain | None) -> JSONResponse | None:
    if shutdown.is_shutdown_committed():
        return _blocked("shutdown_committed")
    if not shutdown.is_draining() or not shutdown.is_bridge_drain_active():
        return _blocked("not_draining")
    if drain is None or not drain.bridge_marked or drain.service is None:
        return _unknown("activity_unavailable")
    if getattr(state, "operator_drain", None) is not drain or shutdown.drain_deadline_monotonic() != drain.deadline:
        return _blocked("drain_changed")
    service = getattr(state, "proxy_service", None)
    if service is None:
        return _unknown("activity_unavailable")
    if service is not drain.service:
        return _blocked("drain_changed")
    remaining = shutdown.remaining_drain_timeout_seconds()
    if remaining is None or not math.isfinite(remaining) or remaining <= 0:
        return _blocked("drain_expired")
    return None


def _process_blocker(state: State, drain: OperatorDrain | None) -> JSONResponse | None:
    if blocker := _drain_blocker(state, drain):
        return blocker
    assert drain is not None and drain.service is not None
    in_flight = shutdown.get_in_flight()
    if not _valid_count(in_flight):
        return _unknown("activity_unavailable")
    if in_flight:
        return _blocked("requests")
    try:
        activity = drain.service.http_bridge_work_snapshot_nowait()
        blocking = activity["http_bridge_restart_blocking"]
        counts = [activity[field] for field in _BRIDGE_COUNTS]
        if type(blocking) is not bool or not all(_valid_count(value) for value in counts):
            return _unknown("activity_unavailable")
        if blocking or any(counts):
            return _blocked("bridge")
        pending = drain.service.request_persistence_pending_nowait()
    except Exception:
        return _unknown("activity_unavailable")
    if not _valid_count(pending):
        return _unknown("activity_unavailable")
    if pending:
        return _blocked("persistence")
    # A synchronous signal can commit shutdown while the observers run.
    return _drain_blocker(state, drain)


async def check_snapshot_drain(state: State) -> JSONResponse:
    drain = getattr(state, "operator_drain", None)
    if blocker := _process_blocker(state, drain):
        return blocker
    remaining = shutdown.remaining_drain_timeout_seconds()
    if remaining is None or remaining <= 0:
        return _blocked("drain_expired")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + min(1.0, remaining)
    try:
        async with asyncio.timeout_at(deadline), get_background_session() as session:
            reserved, settling = await ApiKeysRepository(session).open_reservation_counts()
    except Exception:
        return _unknown("ledger_unavailable")
    if not _valid_count(reserved) or not _valid_count(settling) or loop.time() >= deadline:
        return _unknown("ledger_unavailable")
    if blocker := _process_blocker(state, drain):
        return blocker
    if reserved or settling:
        return _blocked("reservations", reserved=reserved, settling=settling)
    return JSONResponse({"status": "clear", "reserved": 0, "settling": 0}, headers=_HEADERS)
