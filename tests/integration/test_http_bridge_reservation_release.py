"""A terminal frame racing detach must not release a sibling's quota."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.db.models import ApiKeyUsageReservation
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyCreateData, ApiKeyRequestUsageBudget, ApiKeysService, LimitRuleInput
from tests.integration.model_source_helpers import _AsgiStream
from tests.integration.test_http_promotion_accounting import _key
from tests.integration.test_http_responses_bridge import (
    _cleanup_http_bridge_sessions as cleanup_http_bridge_sessions,  # noqa: F401
)
from tests.integration.test_http_responses_bridge import (
    _promotion_history,
    _PromotionUpstreamWebSocket,
)
from tests.integration.test_http_responses_bridge import (
    promotion_transport as promotion_transport,
)
from tests.unit.test_http_bridge_cancel_drain import _make_http_bridge_session, _make_request_state

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_terminal_joins_detach_during_reservation_write(app_instance, monkeypatch: pytest.MonkeyPatch) -> None:
    service = get_proxy_service_for_app(app_instance)
    async with SessionLocal() as db:
        keys = ApiKeysService(ApiKeysRepository(db))
        key = await keys.create_key(
            ApiKeyCreateData(
                name="bridge-release",
                allowed_models=None,
                limits=[LimitRuleInput(limit_type="total_tokens", limit_window="weekly", max_value=1000)],
            )
        )
        sibling, current = [
            await keys.enforce_limits_for_request(
                key.id,
                request_model="gpt-5.5",
                request_usage_budget=ApiKeyRequestUsageBudget(input_tokens=n, output_tokens=0),
            )
            for n in (100, 35)
        ]
    assert sibling is not None and current is not None

    async def quota() -> tuple[int, str, str]:
        async with SessionLocal() as db:
            repo = ApiKeysRepository(db)
            (limit,) = await repo.get_limits_by_key(key.id)
            ours = await repo.get_usage_reservation(current.reservation_id)
            other = await repo.get_usage_reservation(sibling.reservation_id)
            assert ours is not None and other is not None
            return limit.current_value, ours.status, other.status

    assert await quota() == (135, "reserved", "reserved")
    state = _make_request_state(
        "detach-race", response_id=None, awaiting_response_created=True, event_queue=asyncio.Queue()
    )
    state.api_key_reservation = current
    session = _make_http_bridge_session(deque([state]), queued_request_count=1)
    session.account.security_work_authorized = False
    writing, resume, joined = asyncio.Event(), asyncio.Event(), asyncio.Event()
    transition = ApiKeysRepository.transition_usage_reservation_status
    cleanup = service._release_websocket_request_state_reservation

    async def hold_write(repo, reservation_id, **kwargs):
        assert reservation_id == current.reservation_id
        writing.set()
        await resume.wait()
        return await transition(repo, reservation_id, **kwargs)

    async def observe_cleanup(request_state):
        if writing.is_set():
            joined.set()
        await cleanup(request_state)

    monkeypatch.setattr(ApiKeysRepository, "transition_usage_reservation_status", hold_write)
    monkeypatch.setattr(service, "_release_websocket_request_state_reservation", observe_cleanup)
    terminal = '{"type":"response.completed","response":{"object":"response","status":"completed"}}'
    with (
        patch.object(
            ApiKeysService,
            "release_usage_reservation",
            autospec=True,
            side_effect=ApiKeysService.release_usage_reservation,
        ) as release,
        patch.object(
            ApiKeysRepository,
            "adjust_reserved_usage",
            autospec=True,
            side_effect=ApiKeysRepository.adjust_reserved_usage,
        ) as adjust,
    ):
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            detached = group.create_task(service._detach_http_bridge_request(session, request_state=state))
            try:
                await writing.wait()
                assert state.draining_until_terminal
                completed = group.create_task(service._process_http_bridge_upstream_text(session, terminal))
                await joined.wait()
                assert not completed.done() and not detached.done()
                assert state.api_key_reservation is current
            finally:
                resume.set()
        assert detached.result() is True
        assert session.closed and not session.pending_requests and session.queued_request_count == 0
        assert state.api_key_reservation is None and state.terminal_settlement_phase is None
        assert await quota() == (100, "released", "reserved")
        adjust.assert_awaited_once()
        release.assert_awaited_once()


@pytest.mark.parametrize("path", ["/v1/responses", "/v1/responses/", "/backend-api/codex/responses"])
async def test_http_disconnect_races_terminal_on_a_limited_key(
    async_client, app_instance, promotion_transport, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    upstreams, raw_calls, _ = promotion_transport
    key = await _key(async_client, "disconnect-race")
    service = get_proxy_service_for_app(app_instance)
    writing, joined = asyncio.Event(), asyncio.Event()
    receive = _PromotionUpstreamWebSocket.receive
    release = ApiKeysService.release_usage_reservation
    cleanup = service._release_websocket_request_state_reservation
    releases: list[str] = []

    async def delay_terminal(upstream):
        frame = await receive(upstream)
        if frame.text and json.loads(frame.text)["type"] == "response.completed":
            await writing.wait()
        return frame

    async def hold_release(keys, reservation_id):
        # Terminal event persistence also needs the SQLite writer. Rendezvous before taking it.
        releases.append(reservation_id)
        writing.set()
        await asyncio.wait_for(joined.wait(), 5)
        return await release(keys, reservation_id)

    async def observe_cleanup(state):
        if writing.is_set() and state.terminal_settlement_phase == "claimed" and state.draining_until_terminal:
            joined.set()
        await cleanup(state)

    monkeypatch.setattr(_PromotionUpstreamWebSocket, "receive", delay_terminal)
    monkeypatch.setattr(ApiKeysService, "release_usage_reservation", hold_release)
    monkeypatch.setattr(service, "_release_websocket_request_state_reservation", observe_cleanup)
    body = {"model": "gpt-5.4", "instructions": "test", "stream": True, "input": _promotion_history()}
    downstream = _AsgiStream(
        app=app_instance,
        path=path,
        headers={"Authorization": f"Bearer {key['key']}", "user-agent": "codex_exec/0.153.4"},
        body=json.dumps(body).encode(),
    )
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(downstream.run())
        try:
            await downstream.wait_for_text("response.output_text.delta")
            assert downstream.status == 200 and b"response.completed" not in downstream.received()
            async with SessionLocal() as db:
                (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
                assert limit.current_value > 0
        finally:
            downstream.disconnect()
    assert joined.is_set()
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    assert len(upstreams) == 1 and upstreams[0].closed and not raw_calls
    async with SessionLocal() as db:
        row = (await db.execute(select(ApiKeyUsageReservation))).scalar_one()
        assert row.api_key_id == key["id"] and row.status == "released"
        assert releases == [row.id]
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == 0
