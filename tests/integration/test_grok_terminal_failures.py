"""One Grok attempt, safe terminal projection and corresponding account health."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp import web
from httpx import AsyncClient, Response

from app.core.clients import grok
from app.core.crypto import TokenEncryptor
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok_serving
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_api_key_source_policy import _read_key
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_subscription_responses import (
    _account_state,
    _request_body,
    _reservations,
    _source_rows,
)
from tests.integration.test_grok_tool_policy import _events
from tests.unit.test_account_provider_serving import _FakeClock

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses/"
_PRIVATE = "private-diagnostic-sentinel"
_GENERIC = "model_source_response_failed"


def _failure_body(shape: str, detail: dict[str, Any]) -> str:
    usage = {"input_tokens": 9, "output_tokens": 1, "debug": _PRIVATE}
    error = {"message": f"{_PRIVATE} invalid_credentials rate_limited http_503", **detail}
    if shape == "nested":
        event = {"type": "response.failed", "response": {"status": "failed", "error": error, "usage": usage}}
    elif shape == "flat":
        event = {"type": "error", **error, "usage": usage}
    elif shape == "typeless":
        event = {"error": error, "usage": usage}
    else:
        event = {"type": "error", "error": error, "usage": usage}
    prefix = [
        {"type": "response.created", "response": {"id": "resp_failure", "status": "in_progress", "output": []}},
        {"type": "response.output_text.delta", "delta": "partial"},
    ]
    return (
        "".join(format_sse_event(item) for item in prefix)
        + f"data: {json.dumps(event)}\n\n"
        + format_sse_event(
            {"type": "response.completed", "response": {"id": "ignored", "status": "completed", "output": []}}
        )
    )


def _public_error(response: Response, *, streaming: bool, code: str) -> None:
    assert _PRIVATE not in response.text and "fixture-first" not in response.text
    if not streaming:
        assert response.status_code == (429 if code in {"grok_rate_limited", "grok_free_usage_exhausted"} else 502)
        assert response.json()["error"]["code"] == code
        return
    assert response.status_code == 200 and "partial" in response.text and "ignored" not in response.text
    events = [data for block in response.text.split("\n\n") if (data := parse_sse_data_json(block))]
    (terminal,) = [data for data in events if data.get("type") in grok.GROK_TERMINAL_EVENT_TYPES]
    assert terminal["type"] in ("response.failed", "error")
    envelope = terminal.get("response", terminal)
    assert isinstance(envelope, dict)
    detail = envelope.get("error")
    assert isinstance(detail, dict) and detail.get("code") == code
    assert "usage" not in envelope and "input_tokens" not in response.text


@pytest.mark.parametrize("stream", [True, False], ids=["sse", "json"])
@pytest.mark.parametrize("status", [200, 503], ids=["first-event", "open-rejected"])
async def test_failure_before_any_content(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, stream: bool, status: int
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key, headers = await _key(async_client, "first-error", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    pool = ProviderServingPool(SessionLocal, TokenEncryptor(), clock=_FakeClock())
    monkeypatch.setattr(grok_serving, "_pool", pool)
    calls = 0

    async def upstream(request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        if status != 200:
            return web.Response(status=status, text=_PRIVATE)
        event = {"type": "error", "code": "rate_limit_exceeded", "message": _PRIVATE}
        return web.Response(text=format_sse_event(event), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(15):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        result = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=stream))
    code = "grok_rate_limited" if status == 200 else "grok_upstream_error"
    if stream and status == 200:
        assert result.status_code == 200
        events = [data for block in result.text.split("\n\n") if (data := parse_sse_data_json(block))]
        assert [event.get("type") for event in events] == ["response.created", "response.failed"]
        failure = events[-1].get("response")
        assert isinstance(failure, dict)
        error = failure.get("error")
        assert isinstance(error, dict) and error.get("code") == code
    else:
        assert result.status_code == (429 if status == 200 else 502)
        assert result.json()["error"]["code"] == code
    assert calls == 1 and _PRIVATE not in result.text
    (row,) = await _source_rows(source_id)
    assert (row.status, row.error_code, row.upstream_status_code) == ("error", code, status)
    assert _PRIVATE not in (row.error_message or "")
    assert pool.cooldown_remaining(GROK_PROVIDER, "first").total_seconds() == (60 if status == 200 else 30)
    assert [r.status for r in await _reservations(key)] == ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize("stream", [True, False], ids=["sse", "json"])
@pytest.mark.parametrize(
    ("shape", "detail", "code", "delay"),
    [
        ("nested", {"code": "rate_limited"}, "grok_rate_limited", 60),
        ("error", {"status_code": 403}, "model_source_credentials_error", 0),
        ("flat", {"status": 402}, "grok_payment_required", 120),
        ("nested", {"code": "credential_forbidden"}, "model_source_credentials_error", 0),
        ("error", {"code": "rate_limit_exceeded"}, "grok_rate_limited", 60),
        ("typeless", {"status_code": 429}, "grok_rate_limited", 60),
        ("nested", {"code": "free_usage_exhausted"}, "grok_free_usage_exhausted", 120),
        ("flat", {"code": "payment_required"}, "grok_payment_required", 120),
        ("nested", {"code": "invalid_credentials"}, "model_source_credentials_error", 0),
        ("error", {"status": 401}, "model_source_credentials_error", 0),
        ("flat", {"code": "server_error"}, "grok_upstream_error", 30),
        ("nested", {"status_code": 503}, "grok_upstream_error", 30),
        ("error", {"code": "content_policy_violation", "status_code": 401}, _GENERIC, 0),
        ("nested", {"code": {"code": "invalid_credentials"}}, _GENERIC, 0),
        ("flat", {"status": "429"}, _GENERIC, 0),
        ("typeless", {}, _GENERIC, 0),
    ],
)
async def test_real_grok_failure_after_content(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    shape: str,
    detail: dict[str, Any],
    code: str,
    delay: int,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=False, bridge=shape in ("flat", "nested"))
    key, headers = await _key(async_client, "terminal", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    clock = _FakeClock()
    pool = ProviderServingPool(SessionLocal, TokenEncryptor(), clock=clock)
    monkeypatch.setattr(grok_serving, "_pool", pool)
    report = Mock(wraps=pool.report_failure)
    monkeypatch.setattr(pool, "report_failure", report)
    calls: list[str] = []

    async def upstream(request: web.Request) -> web.Response:
        names = {f"Bearer fixture-{name}": name for name in ("first", "second")}
        calls.append(names[request.headers["Authorization"]])
        if len(calls) == 1:
            body = _failure_body(shape, detail)
        else:
            body = "".join(format_sse_event(item) for item in _events(len(calls), 0))
        return web.Response(text=body, content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(25):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        path = _NATIVE if (shape in ("nested", "typeless")) == stream else _V1
        failed = await async_client.post(path, headers=headers, json=_request_body(_PUBLIC, stream=stream))
        assert calls == ["first"]
        assert [r.status for r in await _reservations(key)] == ["released"]
        assert (await _read_key(async_client, key))["limits"][0]["currentValue"] == 0
        assert get_source_bulkhead().in_flight(source_id) == 0
        (row,) = await _source_rows(source_id)
        assert (row.status, row.upstream_status_code, row.input_tokens, row.output_tokens) == ("error", 200, 9, 1)
        assert _PRIVATE not in (row.error_message or "")
        state = await _account_state("first")
        observed = pool.cooldown_remaining(GROK_PROVIDER, "first").total_seconds()
        expected_state = "reauth_required" if code == "model_source_credentials_error" else "active"
        assert (row.error_code, state, observed) == (code, expected_state, delay)
        assert report.call_count == int(delay > 0)
        _public_error(failed, streaming=stream, code=code)
        assert await _account_state("second") == "active"
        assert pool.cooldown_remaining(GROK_PROVIDER, "second").total_seconds() == 0
        for _ in range(2):
            accepted = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
            assert accepted.status_code == 200 and accepted.json()["status"] == "completed"
        assert calls == ["first", "second", "first" if code == _GENERIC else "second"]
        if delay:
            clock.advance(delay)
            resumed = await async_client.post(_NATIVE, headers=headers, json=_request_body(_PUBLIC, stream=False))
            assert resumed.status_code == 200 and calls[-1] == "first"
    assert len(await _source_rows(source_id)) == len(calls)
    assert get_source_bulkhead().in_flight(source_id) == 0
