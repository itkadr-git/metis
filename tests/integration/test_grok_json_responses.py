"""One Grok dispatch for either representation on both Responses endpoints."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from httpx import AsyncClient, Response

from app.core.clients import grok
from app.core.clients.grok import GrokStreamEvent
from app.core.utils.sse import parse_sse_data_json
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy import api as proxy_api
from app.modules.proxy.service import ProxyService
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _PRIVATE, _PUBLIC, _configure, _key, _mapping
from tests.integration.test_grok_route_failures import _install_transport
from tests.integration.test_grok_subscription_responses import (
    RESPONSE_ID,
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
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses"
_USAGE = {
    "input_tokens": 42,
    "output_tokens": 7,
    "total_tokens": 49,
    "input_tokens_details": {"cached_tokens": 30},
    "output_tokens_details": {"reasoning_tokens": 3},
}
_CALL = {
    "id": "fc_1",
    "type": "function_call",
    "call_id": "call_1",
    "name": "echo_marker",
    "arguments": '{"marker":"LIME-27"}',
    "status": "completed",
}


@pytest.fixture(autouse=True)
def only_grok(monkeypatch: pytest.MonkeyPatch):
    generic = AsyncMock(side_effect=AssertionError("Grok reached generic JSON forwarding"))
    other = Mock(side_effect=AssertionError("Grok reached another transport"))
    monkeypatch.setattr(proxy_api, "forward_source_responses", generic)
    monkeypatch.setattr(proxy_api, "stream_source_responses", other)
    monkeypatch.setattr(ProxyService, "stream_http_responses", other)
    monkeypatch.setattr(ProxyService, "stream_responses", other)
    yield
    generic.assert_not_awaited()
    other.assert_not_called()


def _events(status: str, *, backfill: bool) -> list[GrokStreamEvent]:
    _, added, delta, completed = _success_events()
    response = completed.payload["response"]
    assert isinstance(response, dict) and isinstance(response["output"], list)
    message = response["output"][0]
    result: dict[str, Any] = {
        **response,
        "model": _PRIVATE,
        "output": [] if backfill else [message, _CALL],
        "status": status,
        "metrics": {"time_to_first_token_ms": 15, "generation_time_ms": 40},
    }
    if status == "incomplete":
        result["incomplete_details"] = {"reason": "max_output_tokens"}
    result["usage"] = _USAGE
    extra = {"usage": result.pop("usage")} if backfill else {}
    return [
        _event(
            "response.created",
            sequence_number=0,
            response={"id": RESPONSE_ID, "model": _PRIVATE, "status": "in_progress", "output": []},
        ),
        added,
        delta,
        _event("response.output_item.done", sequence_number=3, output_index=1, item=_CALL),
        _event("response.output_item.done", sequence_number=4, output_index=0, item=message),
        _event(f"response.{status}", sequence_number=5, response=result, **extra),
    ]


def _terminal(response: Response, status: str) -> dict[str, Any]:
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    assert _PRIVATE not in response.text
    frames = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
    assert all(event.get("type") not in ("response.failed", "error") for event in frames)
    (terminal,) = [event["response"] for event in frames if event.get("type") == f"response.{status}"]
    assert isinstance(terminal, dict)
    return terminal


@pytest.mark.parametrize("transport", ["http", "auto"], ids=["forced-http", "bridge"])
@pytest.mark.parametrize("path", [_V1, _NATIVE])
@pytest.mark.parametrize(("status", "backfill"), [("completed", False), ("incomplete", True)])
async def test_grok_json_matches_stream_terminal_and_charges_once(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    transport: str,
    path: str,
    status: str,
    backfill: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _install_transport(monkeypatch, transport)
    key_id, headers = await _key(
        async_client, "parity", assignedSourceIds=[source_id], allowedModels=[_PUBLIC], weeklyTokenLimit=100000
    )
    credit = Mock(wraps=grok_pool.report_success)
    monkeypatch.setattr(grok_pool, "report_success", credit)
    fake_relay.events = _events(status, backfill=backfill)
    request = {"model": _PUBLIC, "input": "Запомни метку LIME-27"}
    normal = await async_client.post(path, headers=headers, json={**request, "stream": False})
    assert normal.status_code == 200 and normal.headers["content-type"].startswith("application/json")
    assert _PRIVATE not in normal.text
    assert fake_relay.started == fake_relay.finished == 1
    streamed = await async_client.post(path + "/", headers=headers, json={**request, "stream": True})
    result = normal.json()
    assert result == _terminal(streamed, status)
    assert result["model"] == _PUBLIC and result["status"] == status and result["id"] == RESPONSE_ID
    assert result["output"][0]["content"][0]["text"] == "hi from grok"
    assert result["output"][1:] == [_CALL]
    assert result["usage"] == _USAGE
    if status == "incomplete":
        assert result["incomplete_details"] == {"reason": "max_output_tokens"}
    await _drain(async_client)
    assert fake_relay.started == fake_relay.finished == credit.call_count == 2
    for call in fake_relay.calls:
        assert call.payload["model"] == _PRIVATE and call.payload["stream"] is True
        assert "public_model" not in call.payload
    rows = await _source_rows(source_id)
    assert len(rows) == 2
    for row in rows:
        assert (row.model, row.status, row.request_id) == (_PUBLIC, "success", RESPONSE_ID)
        assert (row.upstream_transport, row.upstream_status_code) == ("grok_cli_http", 200)
        assert (row.input_tokens, row.output_tokens, row.cached_input_tokens, row.reasoning_tokens) == (42, 7, 30, 3)
        assert (row.latency_first_token_ms, row.latency_ms) == (15, 55)
    assert [(r.status, r.input_tokens, r.output_tokens) for r in await _reservations(key_id)] == [
        ("finalized", 42, 7)
    ] * 2
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize("path", [_V1, _NATIVE])
async def test_grok_json_and_sse_use_one_real_http_exchange_per_request(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grok_pool: ProviderServingPool, path: str
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "loopback", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    calls: list[tuple[str, str, bool]] = []

    async def upstream(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        calls.append((request.path, body["model"], body["stream"]))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream; charset=utf-8"})
        await response.prepare(request)
        await response.write(b": keepalive\r\n\r\n")
        for event in _events("completed", backfill=False):
            value = dict(event.payload)
            if event.event_type == "response.completed":
                value.pop("type")
            data = json.dumps(value, ensure_ascii=False)
            block = f"event: {event.event_type}\r\ndata: {data}\r\n\r\n".encode()
            await response.write(block[:11])
            await response.write(block[11:])
        await response.write_eof()
        return response

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        normal = await async_client.post(path, headers=headers, json=_request_body(_PUBLIC, stream=False))
        assert normal.status_code == 200 and _PRIVATE not in normal.text
        streamed = await async_client.post(path, headers=headers, json=_request_body(_PUBLIC, stream=True))
        assert normal.json() == _terminal(streamed, "completed")
    assert calls == [("/v1/responses", _PRIVATE, True)] * 2
    assert normal.json()["output"][1] == _CALL and normal.json()["usage"] == _USAGE
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 2
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize("path", [_V1, _V1 + "/", _NATIVE, _NATIVE + "/"])
async def test_grok_route_default_and_explicit_json(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    path: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "defaults", assignedSourceIds=[source_id], enforcedModel=_PUBLIC)
    fake_relay.events = _events("completed", backfill=False)
    body = _request_body("gpt-5.6-sol")
    body.pop("stream")
    default = await async_client.post(path, headers=headers, json=body)
    assert default.status_code == 200
    if path.startswith(_NATIVE):
        expected = _terminal(default, "completed")
    else:
        assert default.headers["content-type"].startswith("application/json")
        expected = default.json()
    explicit = await async_client.post(path, headers=headers, json={**body, "stream": False})
    assert explicit.status_code == 200 and explicit.json() == expected
    assert expected["model"] == _PUBLIC and expected["output"][1] == _CALL
    assert fake_relay.started == fake_relay.finished == 2


@pytest.mark.parametrize("path", [_V1, _NATIVE])
async def test_grok_json_respects_scope_grant_and_streaming_capability(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    path: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, other = await _key(async_client, "other")
    key_id, headers = await _key(async_client, "assigned", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    body = _request_body(_PUBLIC, stream=False)
    denied = await async_client.post(path, headers=other, json=body)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "model_source_not_assigned"
    unsupported = await async_client.post(path, headers=headers, json=_request_body("grok/unsupported", stream=False))
    assert unsupported.status_code == 503 and unsupported.json()["error"]["code"] == "grok_no_active_account"
    patched = await async_client.patch(
        f"/api/model-sources/{source_id}", json={"models": [_mapping(supportsStreaming=False)]}
    )
    assert patched.status_code == 200
    for stream in (False, True):
        disabled = await async_client.post(path, headers=headers, json={**body, "stream": stream})
        assert disabled.status_code == 503 and disabled.json()["error"]["code"] == "model_source_streaming_disabled"
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert not fake_relay.calls
