from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from httpx import AsyncClient
from sqlalchemy import select

import app.modules.proxy.service as proxy_module
from app.db.models import ApiKeyLimit, ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.proxy import api as proxy_api
from app.modules.proxy.service import ProxyService
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _policy
from tests.integration.test_api_keys_api import _import_account
from tests.integration.test_cursor_subscription_responses import (
    _confirm_cursor_mapping,
    _create_cursor_source,
    _install_synthetic_cursor,
)
from tests.integration.test_grok_subscription_responses import _drain
from tests.integration.test_http_responses_bridge import (
    _install_proxy_settings,
    _make_app_settings,
    _make_dashboard_settings,
)
from tests.integration.test_websocket_marker_only_ownership import _receive_frame

pytestmark = pytest.mark.integration
_PATHS = ("/v1/responses", "/backend-api/codex/responses")
_MODEL = "cursor/code"


async def _hidden(client: AsyncClient, headers: dict[str, str]) -> None:
    for path in ("/v1/models", "/v1/models/", "/v1/models?client_version=1", "/backend-api/codex/models"):
        result = await client.get(path, headers=headers)
        assert result.status_code == 200
        assert _MODEL not in result.text
    detail = await client.get(f"/v1/models/{_MODEL}", headers=headers)
    assert detail.status_code == 404 and detail.json()["error"]["code"] == "model_not_found"


async def test_cursor_new_source_is_opt_in_even_for_a_warm_unrestricted_key(async_client):
    await _enable_api_key_auth(async_client)
    key = await _key(async_client, [])
    headers = {"Authorization": f"Bearer {key['key']}"}
    await _hidden(async_client, headers)
    await _create_model_source(async_client, name="compatible", model="local-coder", base_url="https://example.invalid")
    await _create_cursor_source(async_client)
    picker = await async_client.get("/api/models")
    assert any(item["id"] == _MODEL and item["sourceOnly"] for item in picker.json()["models"])
    assert (await async_client.get("/v1/models/local-coder", headers=headers)).status_code == 200
    await _hidden(async_client, headers)


@pytest.mark.parametrize("transport", ["http", "auto"], ids=["forced-http", "bridge"])
@pytest.mark.parametrize("path", _PATHS)
async def test_cursor_source_scope_grant_restriction_and_revocation(async_client, monkeypatch, path, transport):
    await _enable_api_key_auth(async_client)
    settings = _make_dashboard_settings()
    settings.api_key_auth_enabled = True
    settings.upstream_stream_transport = transport
    settings.http_downstream_transport_policy = "always_http" if transport == "http" else "always_websocket"
    _install_proxy_settings(monkeypatch, app_settings=_make_app_settings(enabled=True), dashboard_settings=settings)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    key = await _key(async_client, [], allowedModels=[_MODEL], weeklyTokenLimit=10000)
    headers = {"Authorization": f"Bearer {key['key']}"}
    key_path = f"/api/api-keys/{key['id']}"
    calls = _install_synthetic_cursor(monkeypatch)
    forbidden = Mock(side_effect=AssertionError("unexpected Codex dispatch"))
    for method in ("stream_http_responses", "stream_responses", "compact_responses"):
        monkeypatch.setattr(ProxyService, method, forbidden)
    payload = {"model": _MODEL, "input": "hello", "stream": False}
    denied = await async_client.post(path, headers=headers, json=payload)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "model_source_not_assigned"
    assert calls == []
    async with SessionLocal() as session:
        assert (
            await session.scalar(select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.api_key_id == key["id"]))
            is None
        )

    grant = await async_client.patch(
        key_path, json={"assignedSourceIds": [source_id], "expectedSourcePolicy": _policy(key)}
    )
    assert grant.status_code == 200 and grant.json()["allowedModels"] == [_MODEL]
    detail = await async_client.get(f"/v1/models/{_MODEL}", headers=headers)
    assert detail.status_code == 200 and detail.json()["id"] == _MODEL
    assert detail.json()["api_types"] == ["responses"] and detail.json()["protocol"] == "response"
    listed = await async_client.get("/v1/models", headers=headers)
    assert [entry for entry in listed.json()["data"] if entry["id"] == _MODEL] == [detail.json()]
    assert source_id not in detail.text and "cursor-agent-v1" not in detail.text
    first = await async_client.post(path, headers=headers, json=payload)
    assert first.status_code == 200 and first.json()["output"][0]["content"][0]["text"] == "from cursor"
    second = await async_client.post(path, headers=headers, json={**payload, "stream": True})
    assert second.status_code == 200 and "response.completed" in second.text
    assert [call["source_id"] for call in calls] == [source_id, source_id]

    restricted = await async_client.patch(key_path, json={"allowedModels": ["other"]})
    assert restricted.status_code == 200
    await _hidden(async_client, headers)
    excluded = await async_client.post(path, headers=headers, json=payload)
    assert excluded.status_code == 403 and excluded.json()["error"]["code"] == "model_not_allowed"
    revoked = await async_client.patch(
        key_path,
        json={"assignedSourceIds": [], "allowedModels": [_MODEL], "expectedSourcePolicy": _policy(restricted.json())},
    )
    assert revoked.status_code == 200 and revoked.json()["sourceAssignmentScopeEnabled"] is False
    await _hidden(async_client, headers)
    denied = await async_client.post(path, headers=headers, json={**payload, "stream": True})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "model_source_not_assigned"
    assert len(calls) == 2
    forbidden.assert_not_called()
    async with SessionLocal() as session:
        logs = list(await session.scalars(select(RequestLog).where(RequestLog.model_source_id == source_id)))
        assert len(logs) == 2 and all(row.api_key_id == key["id"] and row.model == _MODEL for row in logs)


@pytest.mark.parametrize("change", ["disable", "revoke"])
async def test_cursor_access_loss_preserves_codex_for_same_key(async_client, monkeypatch, change):
    await _enable_api_key_auth(async_client)
    settings = _make_dashboard_settings()
    settings.api_key_auth_enabled = True
    settings.upstream_stream_transport = "http"
    settings.http_downstream_transport_policy = "always_http"
    _install_proxy_settings(monkeypatch, app_settings=_make_app_settings(enabled=False), dashboard_settings=settings)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    await _import_account(async_client, "acc_cursor_scope", "cursor-scope@example.com")
    codex = "gpt-5.3-codex"
    key = await _key(async_client, [source_id], allowedModels=[_MODEL, codex], weeklyTokenLimit=10000)
    headers = {"Authorization": f"Bearer {key['key']}"}
    cursor_calls = _install_synthetic_cursor(monkeypatch)
    codex_calls = []

    async def fake_stream(payload, *_args, **_kwargs):
        codex_calls.append(payload.model)
        response = {
            "id": f"resp_codex_{len(codex_calls)}",
            "status": "completed",
            "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "from codex"}]}
            ],
            "usage": {"input_tokens": 3, "output_tokens": 2},
        }
        yield f"data: {json.dumps({'type': 'response.completed', 'response': response})}\n\n"

    monkeypatch.setattr(proxy_module, "core_stream_responses", fake_stream)

    async def request(model):
        return await async_client.post(
            "/v1/responses", headers=headers, json={"model": model, "input": "hello", "stream": False}
        )

    async def check_models(expected):
        listed = await async_client.get("/v1/models", headers=headers)
        assert listed.status_code == 200
        assert {item["id"] for item in listed.json()["data"]} == expected

    async def accounting():
        await _drain(async_client)
        async with SessionLocal() as session:
            logs = await session.execute(
                select(RequestLog.model, RequestLog.model_source_id).where(RequestLog.api_key_id == key["id"])
            )
            reservations = await session.scalars(
                select(ApiKeyUsageReservation.id).where(ApiKeyUsageReservation.api_key_id == key["id"])
            )
            used = await session.scalar(select(ApiKeyLimit.current_value).where(ApiKeyLimit.api_key_id == key["id"]))
            return sorted(logs.all()), set(reservations), used

    await check_models({_MODEL, codex})
    for model, text in ((_MODEL, "from cursor"), (codex, "from codex")):
        result = await request(model)
        assert result.status_code == 200 and result.json()["output"][0]["content"][0]["text"] == text

    if change == "disable":
        updated = await async_client.patch(f"/api/model-sources/{source_id}", json={"isEnabled": False})
        expected_error = (503, "model_source_disabled")
    else:
        updated = await async_client.patch(
            f"/api/api-keys/{key['id']}", json={"assignedSourceIds": [], "expectedSourcePolicy": _policy(key)}
        )
        expected_error = (403, "model_source_not_assigned")
    assert updated.status_code == 200
    await check_models({codex})
    await _hidden(async_client, headers)
    before = await accounting()
    assert before[0] == [(_MODEL, source_id), (codex, None)]
    assert before[2] == 16
    denied = await request(_MODEL)
    assert (denied.status_code, denied.json()["error"]["code"]) == expected_error
    assert await accounting() == before
    assert [call["source_id"] for call in cursor_calls] == [source_id]
    assert codex_calls == [codex]

    result = await request(codex)
    assert result.status_code == 200 and result.json()["output"][0]["content"][0]["text"] == "from codex"
    assert codex_calls == [codex, codex]
    logs, _, used = await accounting()
    assert logs == [(_MODEL, source_id), (codex, None), (codex, None)]
    assert used == 21


async def test_anonymous_cursor_request_has_no_implicit_access(async_client, monkeypatch):
    await _create_cursor_source(async_client)
    calls = _install_synthetic_cursor(monkeypatch)
    reservation = AsyncMock(return_value=None)
    monkeypatch.setattr(proxy_api, "_enforce_request_limits", reservation)
    for path in _PATHS:
        response = await async_client.post(path, json={"model": _MODEL, "input": "hello", "stream": True})
        assert response.status_code == 403 and response.json()["error"]["code"] == "model_source_not_assigned"
    reservation.assert_not_awaited()
    assert not calls
    await _hidden(async_client, {})


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize(
    "content", ["hello", [{"role": "user", "content": [{"type": "input_file", "file_id": "file-test"}]}]]
)
def test_cursor_websocket_requires_http_before_codex_selection(app_instance, monkeypatch, path, content):
    selected = AsyncMock(return_value=None)
    monkeypatch.setattr(ProxyService, "_select_websocket_connect_account", selected)
    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        with client.websocket_connect(f"ws://localhost{path}") as socket:
            socket.send_json({"type": "response.create", "model": _MODEL, "input": content})
            event = _receive_frame(socket)
            assert event["type"] == "error" and event["status"] == 503
            assert event["error"]["code"] == "model_source_requires_http_transport"
    selected.assert_not_awaited()
