"""Operator pre-snapshot observation during reversible drain."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core import shutdown
from app.db.models import ApiKeyUsageReservation
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyCreateData, ApiKeyRequestUsageBudget, ApiKeysService, LimitRuleInput
from app.modules.proxy.service import _HTTPBridgeSessionKey

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_CHECK = "/internal/drain/snapshot-check"
_START = "/internal/drain/start"
_STOP = "/internal/drain/stop"
_STATUS = "/internal/drain/status"


@pytest.fixture
async def operator(app_instance, db_setup):
    service = get_proxy_service_for_app(app_instance)
    shutdown.reset()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app_instance, client=("127.0.0.1", 50123)), base_url="http://127.0.0.1"
        ) as client:
            yield client, service
    finally:
        shutdown.reset()


async def _check(client, code, **expected):
    response = await client.get(_CHECK)
    assert response.status_code == code
    assert "no-store" in response.headers["cache-control"]
    assert response.json() == expected


async def test_quiet_process_must_still_check_durable_reservations(operator):
    client, _ = operator
    async with SessionLocal() as db:
        keys = ApiKeysService(ApiKeysRepository(db))
        key = await keys.create_key(
            ApiKeyCreateData(
                name="snapshot fixture",
                allowed_models=None,
                limits=[LimitRuleInput(limit_type="total_tokens", limit_window="5h", max_value=1000)],
            )
        )
        reservation = await keys.enforce_limits_for_request(
            key.id,
            request_model="gpt-5.1",
            request_usage_budget=ApiKeyRequestUsageBudget(input_tokens=50, output_tokens=10),
        )
        assert reservation is not None
    assert (await client.post(_START)).status_code == 200
    before = (await client.get(_STATUS)).json()["checks"]
    assert before["in_flight"] == "0" and before["request_persistence_state"] == "drained"
    assert before["http_bridge_restart_blocking"] == "false"
    for _ in range(2):
        await _check(client, 409, status="blocked", reason="reservations", reserved=1, settling=0)
    async with SessionLocal() as db:
        keys = ApiKeysService(ApiKeysRepository(db))
        assert (await keys.get_key_by_id(key.id)).limits[0].current_value == 60
        assert (await db.scalars(select(ApiKeyUsageReservation.status))).all() == ["reserved"]
        assert await keys.release_usage_reservation(reservation.reservation_id)
    await _check(client, 200, status="clear", reserved=0, settling=0)
    assert (await client.get(_STATUS)).json()["checks"] == before
    assert (await client.post(_STOP)).status_code == 200
    await _check(client, 409, status="blocked", reason="not_draining")


async def test_counts_only_open_states_and_never_issues_a_write(operator):
    client, _ = operator
    async with SessionLocal() as db:
        key = await ApiKeysService(ApiKeysRepository(db)).create_key(
            ApiKeyCreateData(name="fixture", allowed_models=None)
        )
        for i, status in enumerate(("reserved", "settling", "reserved", "released", "failed", "finalized")):
            db.add(ApiKeyUsageReservation(id=f"private-{i}", model="private-model", api_key_id=key.id, status=status))
        await db.commit()
    assert (await client.post(_START)).status_code == 200
    await _check(client, 409, status="blocked", reason="reservations", reserved=2, settling=1)
    async with SessionLocal() as db:
        assert (await db.scalars(select(ApiKeyUsageReservation.status).order_by(ApiKeyUsageReservation.id))).all() == [
            "reserved",
            "settling",
            "reserved",
            "released",
            "failed",
            "finalized",
        ]


@pytest.mark.parametrize(
    "condition,reason",
    [
        ("open", "not_draining"),
        ("commit", "shutdown_committed"),
        ("expired", "drain_expired"),
        ("in_flight", "requests"),
        ("bridge_off", "not_draining"),
        ("persistence", "persistence"),
        ("pending_or_queued_requests", "bridge"),
        ("pending_unknown_sessions", "bridge"),
        ("inflight_session_creates", "bridge"),
        ("background_cleanup_tasks", "bridge"),
        ("restart_blocking", "bridge"),
    ],
)
async def test_blockers_prevent_the_database_read(operator, monkeypatch, condition, reason):
    client, service = operator
    read = AsyncMock(side_effect=AssertionError("no read"))
    monkeypatch.setattr(ApiKeysRepository, "open_reservation_counts", read, raising=False)
    if condition != "open":
        assert (await client.post(_START)).status_code == 200
    if condition == "commit":
        shutdown.commit_shutdown(timeout_seconds=30)
    elif condition == "expired":
        monkeypatch.setattr(shutdown, "remaining_drain_timeout_seconds", lambda: 0.0)
    elif condition == "in_flight":
        shutdown.increment_in_flight()
    elif condition == "bridge_off":
        shutdown.set_bridge_drain_active(False)
    elif condition == "persistence":
        monkeypatch.setattr(service, "request_persistence_pending_nowait", lambda: 1)
    elif reason == "bridge":
        counters = service.http_bridge_work_snapshot_nowait()
        counters["http_bridge_" + condition] = True if condition == "restart_blocking" else 1
        monkeypatch.setattr(service, "http_bridge_work_snapshot_nowait", lambda: counters)
    await _check(client, 409, status="blocked", reason=reason)
    read.assert_not_awaited()
    assert shutdown.is_draining() == (condition != "open")
    assert shutdown.is_shutdown_committed() == (condition == "commit")


@pytest.mark.parametrize("condition", ["missing", "malformed", "negative", "bad_flag", "invalid_owner", "exception"])
async def test_incomplete_activity_cannot_report_clear(operator, app_instance, monkeypatch, condition):
    client, service = operator
    assert (await client.post(_START)).status_code == 200
    counters = service.http_bridge_work_snapshot_nowait()
    if condition == "missing":
        app_instance.state.proxy_service = None
    elif condition == "exception":
        monkeypatch.setattr(service, "http_bridge_work_snapshot_nowait", Mock(side_effect=ValueError("private")))
    elif condition == "invalid_owner":
        monkeypatch.setattr(service, "request_persistence_pending_nowait", lambda: False)
    else:
        if condition == "negative":
            counters["http_bridge_pending_or_queued_requests"] = -1
        elif condition == "bad_flag":
            counters["http_bridge_restart_blocking"] = 0
        else:
            counters.pop("http_bridge_inflight_session_creates")
        monkeypatch.setattr(service, "http_bridge_work_snapshot_nowait", lambda: counters)
    await _check(client, 503, status="unknown", reason="activity_unavailable")


@pytest.mark.parametrize("condition", ["error", "timeout", "cancel", "reopen", "replace", "busy", "commit", "restart"])
async def test_read_failures_and_state_changes_fail_closed(operator, app_instance, monkeypatch, condition):
    client, service = operator
    assert (await client.post(_START)).status_code == 200
    entered = asyncio.Event()
    proceed = asyncio.Event()
    finished = asyncio.Event()

    async def hold(self):
        entered.set()
        try:
            await proceed.wait()
            if condition == "error":
                raise RuntimeError("private database details")
            return 0, 0
        finally:
            finished.set()

    monkeypatch.setattr(ApiKeysRepository, "open_reservation_counts", hold, raising=False)
    request = asyncio.create_task(client.get(_CHECK))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await client.get(_STATUS)).json()["checks"]["in_flight"] == "0"
        if condition == "cancel":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert finished.is_set()
            return
        if condition in ("reopen", "restart"):
            assert (await client.post(_STOP)).status_code == 200
            if condition == "restart":
                assert (await client.post(_START)).status_code == 200
        if condition == "replace":
            app_instance.state.proxy_service = SimpleNamespace()
        if condition == "busy":
            monkeypatch.setattr(service, "request_persistence_pending_nowait", lambda: 1)
        if condition == "commit":
            shutdown.commit_shutdown(timeout_seconds=20)
        if condition != "timeout":
            proceed.set()
        response = await asyncio.wait_for(request, 3)
        assert finished.is_set()
        assert "no-store" in response.headers["cache-control"]
        if condition in ("error", "timeout"):
            assert response.status_code == 503
            assert response.json() == {"status": "unknown", "reason": "ledger_unavailable"}
        else:
            assert response.status_code == 409
            assert response.json()["status"] == "blocked"
            assert response.json()["reason"] in {"not_draining", "shutdown_committed", "drain_changed", "persistence"}
    finally:
        proceed.set()
        await asyncio.gather(request, return_exceptions=True)


async def test_snapshot_check_leaves_completed_bridge_marker_for_normal_cleanup(operator):
    client, service = operator
    assert (await client.post(_START)).status_code == 200
    key = _HTTPBridgeSessionKey("session_header", "completed-creation", None)
    marker = asyncio.get_running_loop().create_future()
    marker.cancel()
    service._http_bridge_inflight_sessions[key] = marker
    await _check(client, 409, status="blocked", reason="bridge")
    assert service._http_bridge_inflight_sessions[key] is marker
    checks = (await client.get(_STATUS)).json()["checks"]
    assert checks["http_bridge_cleaned_inflight_session_creates"] == "1"
    assert key not in service._http_bridge_inflight_sessions
    await _check(client, 200, status="clear", reserved=0, settling=0)


@pytest.mark.parametrize("reason", ["shutdown_committed", "drain_expired"])
async def test_drain_can_end_during_last_local_observation(operator, monkeypatch, reason):
    client, service = operator
    assert (await client.post(_START)).status_code == 200
    observed = 0

    def observe():
        nonlocal observed
        observed += 1
        if observed == 2:
            if reason == "shutdown_committed":
                shutdown.commit_shutdown(timeout_seconds=30)
            else:
                monkeypatch.setattr(shutdown, "remaining_drain_timeout_seconds", lambda: 0.0)
        return 0

    monkeypatch.setattr(service, "request_persistence_pending_nowait", observe)
    await _check(client, 409, status="blocked", reason=reason)
    assert observed == 2


@pytest.mark.parametrize("outcome", [True, False])
async def test_failed_or_unfinished_bridge_mark_cannot_clear(operator, monkeypatch, outcome):
    client, service = operator
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def mark():
        entered.set()
        await proceed.wait()
        return outcome

    monkeypatch.setattr(service, "mark_http_bridge_draining", mark)
    starting = asyncio.create_task(client.post(_START))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await _check(client, 503, status="unknown", reason="activity_unavailable")
    finally:
        proceed.set()
        assert (await starting).status_code == 200
    if outcome:
        await _check(client, 200, status="clear", reserved=0, settling=0)
    else:
        await _check(client, 503, status="unknown", reason="activity_unavailable")


async def test_hidden_and_loopback_only(app_instance, operator, monkeypatch):
    client, service = operator
    assert _CHECK not in (await client.get("/openapi.json")).json()["paths"]
    assert (await client.post(_START)).status_code == 200
    read = AsyncMock()
    observe = Mock()
    monkeypatch.setattr(ApiKeysRepository, "open_reservation_counts", read, raising=False)
    monkeypatch.setattr(service, "http_bridge_work_snapshot_nowait", observe)
    async with AsyncClient(
        transport=ASGITransport(app=app_instance, client=("203.0.113.8", 50000)), base_url="http://example.invalid"
    ) as remote:
        assert (await remote.get(_CHECK, headers={"X-Forwarded-For": "127.0.0.1"})).status_code == 403
    assert (await client.get(_CHECK, headers={"X-Forwarded-For": "203.0.113.9"})).status_code == 403
    observe.assert_not_called()
    read.assert_not_awaited()
