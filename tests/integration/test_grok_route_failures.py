from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.proxy import api as proxy_api
from app.modules.proxy.service import ProxyService
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _key
from tests.integration.test_grok_subscription_responses import (
    PUBLIC_MODEL,
    _create_grok_source,
    _request_body,
    _reservations,
)
from tests.integration.test_http_responses_bridge import (
    _install_proxy_settings,
    _make_app_settings,
    _make_dashboard_settings,
)
from tests.integration.test_websocket_marker_only_ownership import _receive_frame

pytestmark = pytest.mark.integration
_PATHS = ("/v1/responses", "/backend-api/codex/responses")
_PRIVATE = "private-database-detail"


@pytest.fixture
def no_dispatch(monkeypatch: pytest.MonkeyPatch):
    admission = AsyncMock(return_value=None)
    reservation = AsyncMock(return_value=None)
    source = Mock(side_effect=AssertionError("unexpected source admission"))
    subscription = Mock(side_effect=AssertionError("unexpected Codex dispatch"))
    monkeypatch.setattr(proxy_api, "_opportunistic_admission_denial", admission)
    monkeypatch.setattr(proxy_api, "_enforce_request_limits", reservation)
    monkeypatch.setattr(proxy_api, "try_claim_source_admission", source)
    for name in ("stream_http_responses", "stream_responses", "compact_responses"):
        monkeypatch.setattr(ProxyService, name, subscription)
    yield
    admission.assert_not_awaited()
    reservation.assert_not_awaited()
    source.assert_not_called()
    subscription.assert_not_called()


def _install_transport(monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    settings = _make_dashboard_settings()
    settings.api_key_auth_enabled = True
    settings.upstream_stream_transport = transport
    settings.http_downstream_transport_policy = "always_http" if transport == "http" else "always_websocket"
    _install_proxy_settings(monkeypatch, app_settings=_make_app_settings(enabled=True), dashboard_settings=settings)


@pytest.mark.parametrize("transport", ["http", "auto"], ids=["forced-http", "bridge"])
@pytest.mark.parametrize("probe", ["enabled", "disabled", "claim"])
async def test_lookup_error_is_a_private_service_failure(
    async_client: AsyncClient,
    app_instance: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    no_dispatch,
    transport: str,
    probe: str,
):
    await _enable_api_key_auth(async_client)
    _install_transport(monkeypatch, transport)
    source_id = await _create_grok_source(async_client)
    key_id, headers = await _key(
        async_client, "forced", assignedSourceIds=[source_id], enforcedModel=PUBLIC_MODEL, weeklyTokenLimit=10000
    )
    failure = OperationalError("test query", {}, RuntimeError(_PRIVATE))
    select = AsyncMock(
        side_effect=failure if probe == "enabled" else [None, failure] if probe == "disabled" else None,
        return_value=None,
    )
    claim = AsyncMock(side_effect=failure)
    monkeypatch.setattr(ModelSourcesRepository, "find_responses_source_for_model", select)
    monkeypatch.setattr(ModelSourcesRepository, "find_grok_subscription_claim_for_model", claim)
    async with AsyncClient(
        transport=ASGITransport(app=app_instance, raise_app_exceptions=False), base_url="http://testserver"
    ) as client:
        for path in _PATHS:
            if probe == "disabled":
                select.side_effect = [None, failure]
            response = await client.post(path, headers=headers, json=_request_body("gpt-5.6-sol"))
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "model_source_lookup_unavailable"
            assert response.json()["error"]["type"] == "server_error"
            assert _PRIVATE not in response.text and source_id not in response.text
    assert _PRIVATE not in caplog.text
    assert select.await_count == (2 if probe == "enabled" else 4)
    assert claim.await_count == (2 if probe == "claim" else 0)
    assert await _reservations(key_id) == []


@pytest.mark.parametrize("probe", ["disabled", "claim"])
async def test_compact_lookup_errors_never_reach_a_subscription(
    async_client: AsyncClient, app_instance: FastAPI, monkeypatch: pytest.MonkeyPatch, no_dispatch, probe: str
):
    await _enable_api_key_auth(async_client)
    source_id = await _create_grok_source(async_client)
    _, headers = await _key(async_client, "compact", assignedSourceIds=[source_id])
    select = AsyncMock(return_value=None, side_effect=RuntimeError(_PRIVATE) if probe == "disabled" else None)
    claim = AsyncMock(side_effect=RuntimeError(_PRIVATE))
    monkeypatch.setattr(ModelSourcesRepository, "find_responses_source_for_model", select)
    monkeypatch.setattr(ModelSourcesRepository, "find_grok_subscription_claim_for_model", claim)
    async with AsyncClient(
        transport=ASGITransport(app=app_instance, raise_app_exceptions=False), base_url="http://testserver"
    ) as client:
        for path in _PATHS:
            response = await client.post(
                f"{path}/compact", headers=headers, json={"model": PUBLIC_MODEL, "instructions": "Compact", "input": []}
            )
            assert response.status_code == 503 and response.json()["error"]["code"] == "model_source_lookup_unavailable"
            assert _PRIVATE not in response.text and source_id not in response.text
    assert select.await_count == 2 and claim.await_count == (2 if probe == "claim" else 0)


async def test_compact_distinguishes_live_unknown_foreign_and_disabled_sources(async_client: AsyncClient, no_dispatch):
    await _enable_api_key_auth(async_client)
    source = await _create_grok_source(async_client)
    other = await _create_model_source(async_client, name="other", model="local", base_url="http://127.0.0.1:9/v1")
    _, assigned = await _key(async_client, "assigned", assignedSourceIds=[source])
    _, forced = await _key(async_client, "forced", assignedSourceIds=[source], enforcedModel=PUBLIC_MODEL)
    _, foreign = await _key(async_client, "other", assignedSourceIds=[other])
    for headers, model, expected, code in (
        (assigned, PUBLIC_MODEL, 400, "compaction_unsupported"),
        (forced, "gpt-5.6-sol", 400, "compaction_unsupported"),
        (assigned, "grok/unknown", 404, "model_not_found"),
        (foreign, PUBLIC_MODEL, 403, "model_source_not_assigned"),
        (assigned, PUBLIC_MODEL, 503, "model_source_disabled"),
    ):
        if expected == 503:
            assert (
                await async_client.patch(f"/api/model-sources/{source}", json={"isEnabled": False})
            ).status_code == 200
        for path in _PATHS:
            response = await async_client.post(
                f"{path}/compact", headers=headers, json={"model": model, "input": [], "instructions": "Compact"}
            )
            assert response.status_code == expected and response.json()["error"]["code"] == code
            assert source not in response.text


@pytest.mark.parametrize("enforced", [False, True])
async def test_chat_rejects_grok_before_generic_or_subscription_routing(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, no_dispatch, enforced: bool
):
    await _enable_api_key_auth(async_client)
    other = await _create_model_source(
        async_client, name="collision", model=PUBLIC_MODEL, base_url="http://127.0.0.1:9/v1"
    )
    key_id, headers = await _key(
        async_client,
        "grok-chat",
        assignedSourceIds=[other],
        enforcedModel=PUBLIC_MODEL if enforced else None,
        weeklyTokenLimit=10000,
    )
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(ModelSourcesRepository, "find_chat_source_for_model", lookup)
    for shape in ({"messages": [{"role": "user", "content": "Hi"}]}, {"input": "Hi"}):
        for stream in (False, True):
            payload = {"model": "gpt-5.6-sol" if enforced else PUBLIC_MODEL, "stream": stream, **shape}
            response = await async_client.post("/v1/chat/completions", headers=headers, json=payload)
            assert response.status_code == 400
            error = response.json()["error"]
            assert error["code"] == "model_source_chat_unsupported" and "/v1/responses" in error["message"]
            assert error["type"] == "invalid_request_error"
    lookup.assert_not_awaited()
    assert await _reservations(key_id) == []


async def test_trailing_slash_routes_keep_grok_isolated(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, no_dispatch
):
    await _enable_api_key_auth(async_client)
    source_id = await _create_grok_source(async_client)
    _, headers = await _key(async_client, "aliases", assignedSourceIds=[source_id])
    lookup = AsyncMock(side_effect=RuntimeError(_PRIVATE))
    monkeypatch.setattr(ModelSourcesRepository, "find_responses_source_for_model", lookup)
    for path in _PATHS:
        result = await async_client.post(f"{path}/", headers=headers, json=_request_body())
        assert result.status_code == 503 and result.json()["error"]["code"] == "model_source_lookup_unavailable"
        compact = await async_client.post(
            f"{path}/compact/", headers=headers, json={"model": PUBLIC_MODEL, "instructions": "Compact", "input": []}
        )
        assert compact.status_code == 405 and compact.json()["error"]["code"] == "invalid_request_error"
    assert lookup.await_count == 2
    chat = await async_client.post(
        "/v1/chat/completions/", headers=headers, json={"model": PUBLIC_MODEL, "input": "Hi"}
    )
    assert chat.status_code == 400 and chat.json()["error"]["code"] == "model_source_chat_unsupported"


async def test_model_permission_denial_precedes_grok_source_lookup(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, no_dispatch
):
    await _enable_api_key_auth(async_client)
    source_id = await _create_grok_source(async_client)
    key_id, headers = await _key(
        async_client, "restricted", assignedSourceIds=[source_id], allowedModels=["gpt-5.6-sol"], weeklyTokenLimit=10000
    )
    lookup = AsyncMock(side_effect=AssertionError("unexpected catalog lookup"))
    for method in (
        "find_responses_source_for_model",
        "find_chat_source_for_model",
        "find_grok_subscription_claim_for_model",
    ):
        monkeypatch.setattr(ModelSourcesRepository, method, lookup)
    for path in (*_PATHS, *(f"{route}/compact" for route in _PATHS), "/v1/chat/completions"):
        body = {"model": PUBLIC_MODEL, "instructions": "Hi", "input": [{"role": "user", "content": "Hi"}]}
        if not path.endswith("/compact"):
            body["stream"] = True
        result = await async_client.post(path, headers=headers, json=body)
        assert result.status_code == 403 and result.json()["error"]["code"] == "model_not_allowed"
    lookup.assert_not_awaited()
    assert await _reservations(key_id) == []


@pytest.mark.parametrize("path", _PATHS)
def test_grok_socket_bounces_before_failing_catalog_or_codex(
    app_instance: FastAPI, monkeypatch: pytest.MonkeyPatch, path: str
):
    lookup = AsyncMock(side_effect=RuntimeError(_PRIVATE))
    selected = AsyncMock(return_value=None)
    monkeypatch.setattr(ModelSourcesRepository, "find_responses_source_for_model", lookup)
    monkeypatch.setattr(ProxyService, "_select_websocket_connect_account", selected)
    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        with client.websocket_connect(f"ws://localhost{path}") as socket:
            socket.send_json({"type": "response.create", "model": PUBLIC_MODEL, "input": "hi"})
            event = _receive_frame(socket)
            assert event["type"] == "error" and event["status"] == 503
            assert event["error"]["code"] == "model_source_requires_http_transport"
    lookup.assert_not_awaited()
    selected.assert_not_awaited()
