from __future__ import annotations

import asyncio
from collections import deque
from contextlib import nullcontext
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from app.core.balancer.types import UpstreamError
from app.modules.api_keys.service import ApiKeyUsageReservationData
from app.modules.proxy import service as proxy_service
from tests.unit.test_http_bridge_cancel_drain import _make_http_bridge_session, _make_request_state

pytestmark = pytest.mark.unit

_COMPLETED = '{"type":"response.completed","response":{"id":"resp-primary","status":"completed"}}'
_HEALTH_CODE = "usage_limit_reached"


def _reserved_request(
    name: str,
) -> tuple[proxy_service._WebSocketRequestState, ApiKeyUsageReservationData]:
    reservation = ApiKeyUsageReservationData(reservation_id=f"res-{name}", key_id="key-bridge", model="gpt-5.5")
    state = _make_request_state(
        f"req-{name}", response_id=f"resp-{name}", awaiting_response_created=False, event_queue=asyncio.Queue()
    )
    state.api_key_reservation = reservation
    return state, reservation


@pytest.mark.asyncio
async def test_cancelled_terminal_joins_detach_release_without_blocking_another_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = proxy_service.ProxyService(cast(Any, nullcontext()))
    primary, reservation = _reserved_request("primary")
    sibling, sibling_reservation = _reserved_request("sibling")
    session = _make_http_bridge_session(deque([primary, sibling]), queued_request_count=2)
    error: UpstreamError = {"message": "The usage limit has been reached"}
    release_entered = asyncio.Event()
    allow_release = asyncio.Event()
    terminal_joined = asyncio.Event()
    events: list[str] = []

    async def write_release(value: ApiKeyUsageReservationData | None) -> None:
        if value is None:
            return
        events.append(f"start:{value.reservation_id}")
        if value is reservation:
            release_entered.set()
            await allow_release.wait()
        events.append(f"released:{value.reservation_id}")

    release = service._release_websocket_request_state_reservation

    async def observe_release(state: proxy_service._WebSocketRequestState) -> None:
        if state is primary and release_entered.is_set():
            terminal_joined.set()
        await release(state)

    health = AsyncMock(side_effect=lambda *_: events.append("health"))
    monkeypatch.setattr(service, "_release_websocket_reservation", write_release)
    monkeypatch.setattr(service, "_release_websocket_request_state_reservation", observe_release)
    monkeypatch.setattr(service, "_handle_stream_error", health)
    monkeypatch.setattr(service, "_register_http_bridge_previous_response_id", AsyncMock(return_value=True))
    monkeypatch.setattr(service, "_close_http_bridge_session_bounded", AsyncMock())
    await service._handle_or_defer_precreated_stream_health(primary, session.account, error, _HEALTH_CODE)

    detach_task = asyncio.create_task(service._detach_http_bridge_request(session, request_state=primary))
    tasks: list[asyncio.Task[Any]] = [detach_task]
    try:
        await asyncio.wait_for(release_entered.wait(), timeout=1.0)
        terminal_task = asyncio.create_task(service._process_http_bridge_upstream_text(session, _COMPLETED))
        tasks.append(terminal_task)
        await asyncio.wait_for(terminal_joined.wait(), timeout=1.0)
        assert terminal_task.cancel()
        sibling_task = asyncio.create_task(service._detach_http_bridge_request(session, request_state=sibling))
        tasks.append(sibling_task)
        assert await asyncio.wait_for(asyncio.shield(sibling_task), timeout=1.0)
        assert sibling.api_key_reservation is None
        assert primary.api_key_reservation is reservation
        assert not terminal_task.done()
        assert not detach_task.done()
        health.assert_not_awaited()
        assert events == [
            f"start:{reservation.reservation_id}",
            f"start:{sibling_reservation.reservation_id}",
            f"released:{sibling_reservation.reservation_id}",
        ]

        allow_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(terminal_task), timeout=1.0)
        assert await asyncio.wait_for(asyncio.shield(detach_task), timeout=1.0)
    finally:
        allow_release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    assert terminal_task.cancelled()
    health.assert_awaited_once_with(session.account, error, _HEALTH_CODE)
    assert events == [
        f"start:{reservation.reservation_id}",
        f"start:{sibling_reservation.reservation_id}",
        f"released:{sibling_reservation.reservation_id}",
        f"released:{reservation.reservation_id}",
        "health",
    ]
    assert primary.api_key_reservation is None
    assert primary.deferred_keyed_stream_health == []


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["account", "reservation"])
@pytest.mark.parametrize("has_sibling", [False, True])
async def test_cancelling_detach_finishes_cleanup_before_retirement(
    monkeypatch: pytest.MonkeyPatch, phase: str, has_sibling: bool
) -> None:
    service = proxy_service.ProxyService(cast(Any, nullcontext()))
    state, reservation = _reserved_request("cancel-detach")
    sibling, other = _reserved_request("sibling")
    pending = deque([state, sibling] if has_sibling else [state])
    session = _make_http_bridge_session(pending, queued_request_count=len(pending))
    started, resume = asyncio.Event(), asyncio.Event()
    released: list[str] = []

    async def release(part: str) -> None:
        if phase == part:
            started.set()
            await resume.wait()
        released.append(part)

    async def release_account(lease: object) -> None:
        await release("account")

    async def write_release(value: ApiKeyUsageReservationData | None) -> None:
        assert value is reservation
        await release("reservation")

    state.account_response_create_lease = proxy_service.AccountLease(
        "lease", session.account.id, "response_create", 0.0
    )
    state.account_response_create_release = release_account
    monkeypatch.setattr(service, "_release_websocket_reservation", write_release)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        detach = group.create_task(service._detach_http_bridge_request(session, request_state=state))
        try:
            await started.wait()
            assert detach.cancel()
        finally:
            resume.set()
    assert detach.cancelled()
    assert released == ["account", "reservation"]
    assert state.api_key_reservation is None and state.account_response_create_lease is None
    assert session.queued_request_count == int(has_sibling)
    close = cast(AsyncMock, session.upstream.close)
    if has_sibling:
        assert not session.closed and sibling in session.pending_requests and sibling.api_key_reservation is other
        close.assert_not_awaited()
    else:
        assert session.closed and not session.pending_requests
        close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("replay", [False, True], ids=["abandoned", "replay"])
async def test_cancelled_detach_finishes_release_outside_pending_ownership(
    monkeypatch: pytest.MonkeyPatch, replay: bool
) -> None:
    service = proxy_service.ProxyService(cast(Any, nullcontext()))
    state, reservation = _reserved_request("reclaim")
    if replay:
        state.operation_replay = True
    else:
        state.terminal_settlement_phase = "abandoned"
    session = _make_http_bridge_session(deque(), queued_request_count=0)
    started, resume = asyncio.Event(), asyncio.Event()
    released: list[ApiKeyUsageReservationData | None] = []

    async def write_release(value: ApiKeyUsageReservationData | None) -> None:
        started.set()
        await resume.wait()
        released.append(value)

    monkeypatch.setattr(service, "_release_websocket_reservation", write_release)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        detach = group.create_task(service._detach_http_bridge_request(session, request_state=state))
        try:
            await started.wait()
            assert detach.cancel()
        finally:
            resume.set()
    assert detach.cancelled()
    assert released == [reservation]
    assert state.api_key_reservation is None
    assert state.terminal_settlement_phase is None
    assert not state.operation_replay
    assert not await service._detach_http_bridge_request(session, request_state=state)
    assert released == [reservation]


@pytest.mark.asyncio
async def test_failed_abort_release_is_reclaimed_by_detach(monkeypatch: pytest.MonkeyPatch) -> None:
    service = proxy_service.ProxyService(cast(Any, nullcontext()))
    state, reservation = _reserved_request("primary")
    session = _make_http_bridge_session(deque([state]), queued_request_count=1)
    error: UpstreamError = {"message": "The usage limit has been reached"}
    events: list[str] = []

    async def write_release(value: ApiKeyUsageReservationData | None) -> None:
        assert value is reservation
        if not events:
            events.append("release failed")
            raise RuntimeError("reservation storage unavailable")
        events.append("released")

    release = AsyncMock(side_effect=write_release)
    health = AsyncMock(side_effect=lambda *_: events.append("health"))
    monkeypatch.setattr(service, "_release_websocket_reservation", release)
    monkeypatch.setattr(service, "_handle_stream_error", health)
    monkeypatch.setattr(
        service,
        "_register_http_bridge_previous_response_id",
        AsyncMock(side_effect=RuntimeError("continuity bookkeeping failed")),
    )
    await service._handle_or_defer_precreated_stream_health(state, session.account, error, _HEALTH_CODE)
    deferred_health = state.deferred_keyed_stream_health.copy()
    assert len(deferred_health) == 1

    with pytest.raises(RuntimeError, match="continuity bookkeeping failed"):
        await service._process_http_bridge_upstream_text(session, _COMPLETED)

    assert state not in session.pending_requests
    assert state.terminal_settlement_phase == "abandoned"
    assert state.api_key_reservation is reservation
    assert state.deferred_keyed_stream_health == deferred_health
    release.assert_awaited_once_with(reservation)
    health.assert_not_awaited()
    assert events == ["release failed"]

    assert not await service._detach_http_bridge_request(session, request_state=state)
    assert state.terminal_settlement_phase is None
    assert state.api_key_reservation is None
    assert state.deferred_keyed_stream_health == []
    assert not await service._detach_http_bridge_request(session, request_state=state)
    assert release.await_count == 2
    health.assert_awaited_once_with(session.account, error, _HEALTH_CODE)
    assert events == ["release failed", "released", "health"]
