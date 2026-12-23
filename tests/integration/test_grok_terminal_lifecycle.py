"""Public Grok failure settlement retains ownership through terminal disconnects."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient

from app.core.clients import grok
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingFailureKind,
    ServingLease,
    ServingSelection,
)
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _onboard
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_json_failures import limited_grok as limited_grok
from tests.integration.test_grok_subscription_responses import (
    GROK_ACCOUNT_KEY,
    RESPONSE_ID,
    UPSTREAM_MODEL,
    _account_state,
    _app,
    _create_key,
    _drain,
    _event,
    _FakeRelay,
    _request_body,
    _reservations,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_ROUTE = "/v1/responses"


def _failed_events(code: str) -> list[grok.GrokStreamEvent]:
    return [
        *_success_events()[:-1],
        _event(
            "response.failed",
            sequence_number=3,
            response={
                "id": RESPONSE_ID,
                "object": "response",
                "status": "failed",
                "error": {"code": code, "message": "private failure fixture"},
            },
        ),
    ]


@pytest.mark.parametrize("terminal", [False, True], ids=["pre-open", "sse-terminal"])
@pytest.mark.parametrize(
    ("status", "code", "public_code"),
    [(429, "rate_limited", "grok_rate_limited"), (401, "invalid_credentials", "model_source_credentials_error")],
)
async def test_failure_settles_key_before_account_health(
    async_client: AsyncClient,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
    status: int,
    code: str,
    public_code: str,
) -> None:
    source_id, key_id, key = limited_grok
    if terminal:
        fake_relay.events = _failed_events(code)
    else:
        fake_relay.error = grok.GrokUpstreamError(code, "private failure fixture", status)

    observations: list[tuple[list[str], timedelta | bool]] = []
    committed: list[str] = []
    original_release = ApiKeysService.release_usage_reservation
    original_failure = grok_pool.report_failure
    original_auth = grok_pool.report_auth_rejected

    async def release(service: ApiKeysService, reservation_id: str) -> None:
        await original_release(service, reservation_id)
        committed.extend(r.status for r in await _reservations(key_id))

    monkeypatch.setattr(ApiKeysService, "release_usage_reservation", release)

    def report_failure(lease: ServingLease, kind: ServingFailureKind) -> timedelta:
        reservation = committed.copy()
        delay = original_failure(lease, kind)
        observations.append((reservation, delay))
        return delay

    async def report_auth(lease: ServingLease) -> bool:
        reservation = committed.copy()
        applied = await original_auth(lease)
        observations.append((reservation, applied))
        return applied

    failure = Mock(side_effect=report_failure)
    auth = AsyncMock(side_effect=report_auth)
    monkeypatch.setattr(grok_pool, "report_failure", failure)
    monkeypatch.setattr(grok_pool, "report_auth_rejected", auth)
    response = await async_client.post(_ROUTE, headers={"Authorization": f"Bearer {key}"}, json=_request_body())
    await _drain(async_client)

    assert len(observations) == 1
    reservation, outcome = observations[0]
    # A real, positive cooldown or successful conditional transition proves
    # the pool still owned the selected claim when reporting began.
    if status == 429:
        assert failure.call_count == 1 and failure.call_args.args[1] == ServingFailureKind.RATE_LIMITED
        auth.assert_not_called()
        assert isinstance(outcome, timedelta) and outcome > timedelta(0)
        assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) > timedelta(0)
    else:
        auth.assert_awaited_once()
        failure.assert_not_called()
        assert outcome is True
        assert await _account_state() == "reauth_required"
    assert reservation == ["released"]
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == 1
    assert response.status_code == (200 if terminal else 429 if status == 429 else 502)
    assert public_code in response.text
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", public_code, 200 if terminal else status)


@pytest.mark.parametrize("failures", [1, 2, 3], ids=["fallback-commits", "tracked-cleanup", "retry-cleanup"])
async def test_key_release_failure_gates_health(
    async_client: AsyncClient,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.error = grok.GrokUpstreamError("http_503", "private failure fixture", 503)
    original_release = ApiKeysService.release_usage_reservation
    original_failure = grok_pool.report_failure
    events: list[str] = []
    retry = _RelayHold()

    async def release(service: ApiKeysService, reservation_id: str) -> None:
        if events.count("failed") < failures:
            events.append("failed")
            raise RuntimeError("release store unavailable")
        if failures > 1:
            await retry.wait()
        await original_release(service, reservation_id)
        events.extend(r.status for r in await _reservations(key_id))

    def report_failure(lease: ServingLease, kind: ServingFailureKind) -> timedelta:
        events.append(kind.name)
        return original_failure(lease, kind)

    monkeypatch.setattr(ApiKeysService, "release_usage_reservation", release)
    monkeypatch.setattr(grok_pool, "report_failure", report_failure)
    try:
        async with asyncio.timeout(10):
            response = await async_client.post(
                _ROUTE, headers={"Authorization": f"Bearer {key}"}, json=_request_body(stream=False)
            )
            if failures > 1:
                await retry.entered.wait()
                service = _app(async_client).state.proxy_service
                assert not await service.drain_persistence_tasks(timeout_seconds=0)
                assert [r.status for r in await _reservations(key_id)] == ["reserved"]
                assert get_source_bulkhead().in_flight(source_id) == 0
                fresh = await grok_pool.acquire(GROK_PROVIDER, selection=ServingSelection(exclusive=True))
                assert fresh is not None
                grok_pool.release(fresh)
    finally:
        retry.set()
        await _drain(async_client)

    assert response.status_code == 502 and response.json()["error"]["code"] == "grok_upstream_error"
    assert "private failure fixture" not in response.text
    assert events == ["failed"] * failures + ["released"] + (["TRANSIENT"] if failures == 1 else [])
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == 1
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", "grok_upstream_error", 503)
    assert (grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) > timedelta(0)) == (failures == 1)


async def test_failure_writer_exception_returns_account_claim(
    async_client: AsyncClient,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.events = _failed_events("invalid_credentials")
    writer = AsyncMock(side_effect=RuntimeError("failure writer unavailable"))
    monkeypatch.setattr(grok_pool, "report_auth_rejected", writer)
    response = await async_client.post(_ROUTE, headers={"Authorization": f"Bearer {key}"}, json=_request_body())
    await _drain(async_client)
    writer.assert_awaited_once()
    assert response.status_code == 200 and "model_source_credentials_error" in response.text
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == 1
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code) == ("error", "model_source_credentials_error")
    fresh = await grok_pool.acquire(GROK_PROVIDER, selection=ServingSelection(exclusive=True))
    assert fresh is not None
    grok_pool.release(fresh)


async def test_disconnect_before_body_does_not_apply_prefetched_error(
    async_client: AsyncClient,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.events = _failed_events("invalid_credentials")[-1:]
    auth = AsyncMock(wraps=grok_pool.report_auth_rejected)
    monkeypatch.setattr(grok_pool, "report_auth_rejected", auth)
    stream = _AsgiStream(
        app=_app(async_client),
        path=_ROUTE,
        headers={"Authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
        stall_response_start=True,
    )
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(stream.run())
        await stream.wait_for_response_start()
        stream.disconnect()
    await _drain(async_client)
    assert stream.status == 200 and stream.received() == b""
    auth.assert_not_awaited()
    assert await _account_state() == "active"
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == 1
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code) == ("cancelled", "client_disconnected_before_body")
    fresh = await grok_pool.acquire(GROK_PROVIDER, selection=ServingSelection(exclusive=True))
    assert fresh is not None
    grok_pool.release(fresh)


class _DisconnectAtTerminal(_AsgiStream):
    async def _send(self, message: dict[str, Any]) -> None:
        await super()._send(message)
        if message["type"] == "http.response.body" and b"response.failed" in message.get("body", b""):
            self.disconnect()
            await asyncio.Event().wait()


async def test_disconnect_at_rate_limit_terminal_releases_instead_of_estimating(
    async_client: AsyncClient,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.events = _failed_events("rate_limited")
    report = Mock(wraps=grok_pool.report_failure)
    monkeypatch.setattr(grok_pool, "report_failure", report)
    stream = _DisconnectAtTerminal(
        app=_app(async_client),
        path=_ROUTE,
        headers={"Authorization": f"Bearer {key}"},
        body=json.dumps(_request_body()).encode(),
    )
    async with asyncio.timeout(10):
        await stream.run()
    await _drain(async_client)

    assert stream.status == 200 and b"response.output_text.delta" in stream.received()
    assert stream.received().count(b"event: response.failed") == 1
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert report.call_count == 1 and report.call_args.args[1] == ServingFailureKind.RATE_LIMITED
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) > timedelta(0)
    assert b"grok_rate_limited" in stream.received()
    assert fake_relay.started == fake_relay.finished == 1
    assert get_source_bulkhead().in_flight(source_id) == 0
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", "grok_rate_limited", 200)
    assert not row.cost_usd


@pytest.mark.parametrize("change", ["replace", "paused"])
async def test_stale_credential_terminal_preserves_operator_change(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    await _enable_api_key_auth(async_client)
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo(UPSTREAM_MODEL, "Test")]))
    source_id = await _onboard(async_client, GROK_ACCOUNT_KEY)
    key, key_id = await _create_key(async_client, name="stale-terminal", source_ids=[source_id], limited=True)
    headers = {"Authorization": f"Bearer {key}"}
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    fake_relay.events = _failed_events("invalid_credentials")
    auth = AsyncMock(wraps=grok_pool.report_auth_rejected)
    monkeypatch.setattr(grok_pool, "report_auth_rejected", auth)
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        request = group.create_task(async_client.post(_ROUTE, headers=headers, json=_request_body()))
        await hold.entered.wait()
        try:
            assert [r.status for r in await _reservations(key_id)] == ["reserved"]
            if change == "paused":
                result = await async_client.post(
                    f"/api/provider-accounts/grok/{GROK_ACCOUNT_KEY}/state", json={"state": "paused"}
                )
                assert result.status_code == 200 and result.json()["account"]["state"] == "paused"
            else:
                assert await _onboard(async_client, GROK_ACCOUNT_KEY) == source_id
        finally:
            hold.set()
    result = request.result()
    assert result.status_code == 200
    assert "model_source_credentials_error" in result.text
    auth.assert_awaited_once()
    assert await _account_state() == ("paused" if change == "paused" else "active")
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) == timedelta(0)
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == 1
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", "model_source_credentials_error", 200)
    if change == "replace":
        fake_relay.events = _success_events()
        fresh = await async_client.post(_ROUTE, headers=headers, json=_request_body(stream=False))
        assert fresh.status_code == 200 and fresh.json()["id"] == RESPONSE_ID
        assert fake_relay.started == fake_relay.finished == 2
