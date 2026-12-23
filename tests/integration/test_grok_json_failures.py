"""Failure settlement for Grok JSON on the public Responses routes."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Literal
from unittest.mock import Mock

import pytest
from httpx import ASGITransport, AsyncClient

from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import ProviderServingPool, ServingFailureKind
from app.modules.model_sources import grok as grok_adapter
from app.modules.model_sources import grok_serving
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_grok_subscription_responses import (
    GROK_ACCOUNT_KEY,
    RESPONSE_ID,
    _account_state,
    _app,
    _create_grok_source,
    _create_key,
    _drain,
    _error_code,
    _event,
    _FakeRelay,
    _request_body,
    _reservations,
    _seed_grok_account,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.parametrize("route", ["/v1/responses", "/backend-api/codex/responses"], ids=["v1", "native"]),
]

_TRUNCATED = "model_source_stream_truncated"
_FAILED = "model_source_response_failed"
_PRIVATE_ERROR = "private relay diagnosis sentinel"


@pytest.fixture
async def limited_grok(async_client: AsyncClient) -> tuple[str, str, str]:
    await _enable_api_key_auth(async_client)
    await _seed_grok_account()
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="grok-json-key", source_ids=[source_id], limited=True)
    return source_id, key_id, key


async def _assert_released(relay: _FakeRelay, source_id: str, key_id: str) -> None:
    assert (relay.started, relay.finished, len(relay.calls)) == (1, 1, 1)
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("truncated", _TRUNCATED),
        ("in_progress", _TRUNCATED),
        ("queued", _TRUNCATED),
        ("response.failed", _FAILED),
        ("error", _FAILED),
        ("malformed", "model_source_response_invalid"),
        ("missing-usage", "usage_unavailable"),
    ],
    ids=["truncated", "in-progress", "queued", "response-failed", "error", "malformed", "missing-usage"],
)
async def test_grok_json_failure(
    async_client: AsyncClient,
    route: str,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    code: str,
) -> None:
    source_id, key_id, key = limited_grok
    *partial, completed = _success_events()
    fake_relay.events = partial
    private_error = {"code": "provider_private_error", "message": _PRIVATE_ERROR}
    if code == _TRUNCATED:
        fake_relay.truncate_at_end = True
        if case != "truncated":
            fake_relay.events = [
                partial[0],
                _event(
                    f"response.{case}",
                    sequence_number=1,
                    response={"id": RESPONSE_ID, "object": "response", "status": case, "output": []},
                ),
            ]
    elif case == "response.failed":
        partial.append(
            _event(
                case,
                sequence_number=3,
                response={"id": RESPONSE_ID, "object": "response", "status": "failed", "error": private_error},
            )
        )
    elif case == "error":
        partial.append(_event(case, sequence_number=3, error=private_error))
    elif case == "malformed":
        partial.append(_event("response.completed", sequence_number=3, response=[]))
    else:
        envelope = completed.payload["response"]
        assert isinstance(envelope, dict)
        del envelope["usage"]
        partial.append(completed)

    report_failure = Mock(wraps=grok_pool.report_failure)
    monkeypatch.setattr(grok_pool, "report_failure", report_failure)
    response = await async_client.post(
        route, headers={"Authorization": f"Bearer {key}"}, json=_request_body(stream=False)
    )

    assert response.status_code == 502
    assert response.headers["content-type"].startswith("application/json")
    assert _error_code(response.json()) == code
    assert _PRIVATE_ERROR not in response.text, "provider error text reached the client"
    await _assert_released(fake_relay, source_id, key_id)
    rows = await _source_rows(source_id)
    assert [(row.status, row.error_code) for row in rows] == [("error", code)]
    assert rows[0].upstream_status_code == 200 and _PRIVATE_ERROR not in (rows[0].error_message or "")
    cooldown = grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds()
    if code == _TRUNCATED:
        assert [call.args[1] for call in report_failure.call_args_list] == [ServingFailureKind.TRANSIENT]
        assert cooldown > 0
    elif code == _FAILED:
        assert report_failure.call_count == 0
        assert cooldown == 0


@pytest.mark.parametrize(
    "case", ["nonfinite", "surrogate", "invalid-output", "oversized-items", "contradictory-status", "bad-item"]
)
async def test_grok_invalid_json_cannot_be_charged(
    async_client: AsyncClient,
    route: str,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    source_id, key_id, key = limited_grok
    *partial, completed = _success_events()
    response = completed.payload["response"]
    assert isinstance(response, dict)
    if case == "oversized-items":
        monkeypatch.setattr(grok_adapter, "GROK_MAX_EVENT_BYTES", 1024)
        partial = [partial[0]] + [
            _event("response.output_item.done", output_index=i, item={"type": "message", "text": "x" * 500})
            for i in range(2)
        ]
    elif case == "invalid-output":
        response["output"] = False
    elif case == "contradictory-status":
        response["status"] = "in_progress"
    elif case == "bad-item":
        response["output"] = [{"type": "invalid"}]
    else:
        response["metadata"] = {"invalid": float("nan") if case == "nonfinite" else "\ud800"}
    fake_relay.events = [*partial, completed]
    async with AsyncClient(
        transport=ASGITransport(app=_app(async_client), raise_app_exceptions=False), base_url="http://testserver"
    ) as client:
        result = await client.post(route, headers={"Authorization": f"Bearer {key}"}, json=_request_body(stream=False))
    reservations = await _reservations(key_id)
    assert (result.status_code, [row.status for row in reservations]) == (502, ["released"])
    assert _error_code(result.json()) == "model_source_response_invalid"
    await _assert_released(fake_relay, source_id, key_id)
    assert [(row.status, row.error_code) for row in await _source_rows(source_id)] == [
        ("error", "model_source_response_invalid")
    ]


async def test_grok_cancel_during_route_resolution_releases_one_lease(
    async_client: AsyncClient,
    route: str,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id, key_id, key = limited_grok
    release = Mock(wraps=grok_pool.release)
    monkeypatch.setattr(grok_pool, "release", release)
    entered = asyncio.Event()
    hold = asyncio.Event()

    async def resolve(*args: object, **kwargs: object) -> None:
        entered.set()
        await hold.wait()

    monkeypatch.setattr(grok_serving, "resolve_upstream_route", resolve)
    stream = _AsgiStream(
        app=_app(async_client),
        path=route,
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body(stream=False)).encode(),
    )
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(stream.run())
        await entered.wait()
        stream.disconnect()
    assert release.call_count == 1 and not fake_relay.calls
    assert [row.status for row in await _reservations(key_id)] == ["released"]
    assert [row.status for row in await _source_rows(source_id)] == ["cancelled"]
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize("stream", [True, False])
async def test_grok_failed_terminal_keeps_observed_usage_private_and_releases(
    async_client: AsyncClient,
    route: str,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    stream: bool,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.events = [
        _success_events()[0],
        _event(
            "response.failed",
            sequence_number=1,
            response={
                "id": RESPONSE_ID,
                "object": "response",
                "status": "failed",
                "error": {"message": _PRIVATE_ERROR},
                "usage": {"input_tokens": 9, "output_tokens": 1, "debug": _PRIVATE_ERROR},
                "metrics": {"time_to_first_token_ms": 15, "generation_time_ms": 40},
            },
        ),
    ]
    response = await async_client.post(
        route, headers={"Authorization": f"Bearer {key}"}, json=_request_body(stream=stream)
    )
    await _drain(async_client)
    assert response.status_code == (200 if stream else 502)
    assert _PRIVATE_ERROR not in response.text and _FAILED in response.text
    assert "input_tokens" not in response.text and "time_to_first_token_ms" not in response.text
    if stream:
        assert "response.failed" in response.text and "response.completed" not in response.text
    await _assert_released(fake_relay, source_id, key_id)
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", _FAILED, 200)
    assert (row.input_tokens, row.output_tokens, row.latency_first_token_ms) == (9, 1, 15)
    assert _PRIVATE_ERROR not in (row.error_message or "")


class _RelayHold(asyncio.Event):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()

    async def wait(self) -> Literal[True]:
        self.entered.set()
        return await super().wait()


async def test_grok_json_disconnect_after_deltas(
    async_client: AsyncClient,
    route: str,
    limited_grok: tuple[str, str, str],
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id, key_id, key = limited_grok
    fake_relay.events = _success_events()[:-1]
    hold = _RelayHold()
    fake_relay.hold_mid_stream = hold
    release = Mock(wraps=grok_pool.release)
    monkeypatch.setattr(grok_pool, "release", release)
    stream = _AsgiStream(
        app=_app(async_client),
        path=route,
        headers={"authorization": f"Bearer {key}"},
        body=json.dumps(_request_body(stream=False)).encode(),
    )
    runner = asyncio.create_task(stream.run())
    try:
        await asyncio.wait_for(hold.entered.wait(), timeout=5)
        assert stream.status is None
        assert get_source_bulkhead().in_flight(source_id) == 1
        stream.disconnect()
        done, _ = await asyncio.wait({runner}, timeout=5)
        assert runner in done, "JSON route did not finish on disconnect while the relay was held"
        await runner
    finally:
        hold.set()
        if not runner.done():
            runner.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(runner, timeout=5)

    await _drain(async_client)
    await _assert_released(fake_relay, source_id, key_id)
    rows = await _source_rows(source_id)
    assert [row.status for row in rows] == ["cancelled"]
    assert not rows[0].input_tokens and not rows[0].output_tokens and not rows[0].cost_usd
    assert release.call_count == 1
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY).total_seconds() == 0
    assert await _account_state() == "active"
