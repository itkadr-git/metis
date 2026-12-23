from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy import select

from app.core.auth.refresh import RefreshError
from app.core.config.settings import get_settings
from app.core.openai.model_registry import get_model_registry
from app.db.models import Account, AccountStatus, ApiKeyUsageReservation
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.proxy import service as proxy_module
from tests.integration.test_proxy_sticky_sessions import _import_account
from tests.integration.test_v1_models import _make_upstream_model

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_MODEL = "gpt-6.3-astra"
_MESSAGE = f"The '{_MODEL}' model is not supported when using Codex with a ChatGPT account."


_PATHS = [("/v1/responses", False), ("/backend-api/codex/responses", True)]
_REJECTION = {"type": "invalid_request_error", "message": _MESSAGE, "param": "model"}
_SECOND_ERROR = {**_REJECTION, "code": "invalid_request_error", "param": "model.alias"}


def _events(*frames: dict) -> web.Response:
    text = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return web.Response(text=text, content_type="text/event-stream")


def _reject(mode: str) -> web.Response:
    if mode == "expired":
        return web.json_response({"error": {"code": "invalid_api_key", "message": "Expired"}}, status=401)
    if mode == "detail":
        return web.json_response({"detail": _MESSAGE}, status=400)
    if mode in {"message", "typed"}:
        return web.json_response({"error": {"message": _MESSAGE} if mode == "message" else _REJECTION}, status=400)
    if mode == "second_http":
        return web.json_response({"error": _SECOND_ERROR}, status=400)
    if mode == "second_503":
        return web.json_response({"error": {"code": "server_error", "message": "Replacement busy"}}, status=503)
    if mode == "second_sse":
        return _events({"type": "error", "error": _SECOND_ERROR})
    if mode == "visible":
        return _events(
            {"type": "response.output_text.delta", "delta": "partial"}, {"type": "error", "error": _REJECTION}
        )
    if mode == "created":
        return _events(
            {"type": "response.created", "response": {"id": "resp_accepted", "status": "in_progress"}},
            {"type": "error", "error": _REJECTION},
        )
    if mode in {"sse_failed", "sse_failed_message", "nested_id"}:
        error = {"message": _MESSAGE} if mode == "sse_failed_message" else _REJECTION
        identity = {"id": "resp_accepted"} if mode == "nested_id" else {}
        return _events({"type": "response.failed", "response": {**identity, "status": "failed", "error": error}})
    if mode == "top_id":
        return _events({"type": "error", "error": _REJECTION, "response_id": "resp_accepted"})
    errors = {
        "sse_error": _REJECTION,
        "sse_message": {"message": _MESSAGE},
        "other_model": {**_REJECTION, "message": _MESSAGE.replace(_MODEL, "other-model")},
        "extra_text": {**_REJECTION, "message": _MESSAGE + " Check input."},
        "validation": {**_REJECTION, "message": "Invalid model name"},
        "policy": {**_REJECTION, "code": "misalignment_policy_violation"},
    }
    return _events({"type": "error", "error": errors[mode]})


@dataclass
class _Provider:
    replies: list[str] = field(default_factory=list)
    attempts: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    async def serve(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.attempts.append(request.headers["chatgpt-account-id"])
        self.models.append(body["model"])
        mode = self.replies.pop(0) if self.replies else "success"
        if mode not in {"initial", "success"}:
            return _reject(mode)
        response_id = "resp_astra_first" if mode == "initial" else "resp_astra_success"
        response = {
            "id": response_id,
            "object": "response",
            "model": body["model"],
            "status": "completed",
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": {"input_tokens": 9, "output_tokens": 3},
        }
        return _events({"type": "response.completed", "response": response})


@pytest.fixture
async def astra_route(async_client, monkeypatch, request):
    count, failover = getattr(request, "param", (2, True))
    settings = await async_client.put(
        "/api/settings",
        json={
            "routingStrategy": "round_robin",
            "apiKeyAuthEnabled": True,
            "stickyThreadsEnabled": False,
            "upstreamStreamTransport": "http",
            "deterministicFailoverEnabled": failover,
        },
    )
    assert settings.status_code == 200
    accounts = {}
    for suffix in ("a", "b", "outside"):
        name = f"acc_astra_{suffix}"
        accounts[name] = await _import_account(async_client, name, f"{name}@example.invalid")
    eligible = set(list(accounts.values())[:count])
    model = _make_upstream_model(_MODEL)
    await get_model_registry().update(
        {"plus": [model]},
        per_account_results={owner: ("plus", [model]) for owner in accounts.values()},
        active_account_plans={owner: "plus" for owner in accounts.values()},
    )
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "astra-wire",
            "allowedModels": [_MODEL],
            "assignedAccountIds": sorted(eligible),
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    provider = _Provider()
    server = web.Application()
    server.router.add_post("/backend-api/codex/responses", provider.serve)
    assert settings.json()["upstreamStreamTransport"] == "http"
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        yield provider, eligible, key


async def _send(client, key, path, stream, **overrides):
    headers = {"Authorization": f"Bearer {key['key']}"}
    body = {"model": _MODEL, "instructions": "answer briefly", "input": "hello", "stream": stream, **overrides}
    return await client.post(path, headers=headers, json=body)


def _terminal_error(result):
    if result.headers["content-type"].startswith("text/event-stream"):
        events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: {")]
        assert not any(event["type"] == "response.completed" for event in events)
        (terminal,) = [event for event in events if event["type"] in {"error", "response.failed"}]
        return terminal.get("error") or terminal["response"]["error"]
    return result.json()["error"]


async def _assert_settled(app_instance, eligible, key, expected, *, initial_errors=None, neutral=True, reauth=None):
    service = get_proxy_service_for_app(app_instance)
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    for account_id in eligible:
        assert await service._load_balancer.account_pressure_snapshot(account_id) == (0, 0, 0.0)
        if neutral:
            runtime = service._load_balancer._runtime.get(account_id)
            assert (runtime.error_count if runtime else 0) == (initial_errors or {}).get(account_id, 0)
    async with SessionLocal() as db:
        accounts = (await db.scalars(select(Account))).all()
        assert len(accounts) == 3
        assert all(
            a.status == (AccountStatus.REAUTH_REQUIRED if a.chatgpt_account_id == reauth else AccountStatus.ACTIVE)
            for a in accounts
        )
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == 12 * expected.count("finalized")
        reservations = await db.scalars(
            select(ApiKeyUsageReservation.status).where(ApiKeyUsageReservation.api_key_id == key["id"])
        )
        assert sorted(reservations) == expected


@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize(
    "mode", ["typed", "message", "detail", "sse_error", "sse_failed", "sse_message", "sse_failed_message", "refresh"]
)
async def test_astra_entitlement_before_output(
    async_client, app_instance, monkeypatch, astra_route, path, stream, mode
):
    provider, eligible, key = astra_route
    refreshed = []
    initial_errors = {}
    if mode == "refresh":
        service = get_proxy_service_for_app(app_instance)

        async def fresh(account, **kwargs):
            if kwargs.get("force"):
                refreshed.append(account.chatgpt_account_id)
                initial_errors[account.id] = service._load_balancer._runtime[account.id].error_count
            return account

        monkeypatch.setattr(service, "_ensure_fresh_with_budget", fresh)
        provider.replies = ["expired", "sse_error"]
    else:
        provider.replies = [mode]
    result = await _send(async_client, key, path, stream)
    assert provider.models == [_MODEL] * (3 if mode == "refresh" else 2)
    assert set(provider.attempts) == {"acc_astra_a", "acc_astra_b"}
    if mode == "refresh":
        assert refreshed == [provider.attempts[0]] == [provider.attempts[1]]
    assert result.status_code == 200 and _MESSAGE not in result.text
    if stream:
        events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: {")]
        kinds = [event["type"] for event in events if event["type"] != "codex.keepalive"]
        assert kinds == ["response.output_text.delta", "response.completed"]
        assert [event["delta"] for event in events if event["type"] == "response.output_text.delta"] == ["ok"]
        response = next(event["response"] for event in events if event["type"] == "response.completed")
    else:
        response = result.json()
    assert (response["id"], response["status"]) == ("resp_astra_success", "completed")
    assert response["output"][0]["content"][0]["text"] == "ok"
    if mode == "refresh":
        assert list(initial_errors.values()) == [1]  # The initial HTTP 401 predates the model rejection.
    await _assert_settled(app_instance, eligible, key, ["finalized"], initial_errors=initial_errors)


@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("mode", ["typed", "sse_error"])
async def test_astra_entitlement_pinned(async_client, app_instance, astra_route, path, stream, mode):
    provider, eligible, key = astra_route
    provider.replies = ["initial", mode]
    initial = await _send(async_client, key, path, stream)
    assert initial.status_code == 200 and "resp_astra_first" in initial.text
    await proxy_module.get_settings_cache().invalidate(propagate=False)
    result = await _send(async_client, key, path, stream, previous_response_id="resp_astra_first", input="continue")
    assert provider.models == [_MODEL, _MODEL]
    assert provider.attempts[0] == provider.attempts[1]
    if mode == "typed":
        assert result.status_code == 400
    assert _terminal_error(result)["message"] == _MESSAGE
    await _assert_settled(app_instance, eligible, key, ["finalized", "released"])


@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize(
    "mode",
    ["top_id", "nested_id", "created", "visible", "other_model", "extra_text", "validation", "policy", "reasoning"],
)
async def test_astra_replay_guard(async_client, app_instance, astra_route, path, stream, mode):
    provider, eligible, key = astra_route
    provider.replies = ["sse_error" if mode == "reasoning" else mode]
    body = {}
    if mode == "reasoning":
        body["input"] = [{"type": "reasoning", "id": "rs_astra", "encrypted_content": "owner-bound"}]
    result = await _send(async_client, key, path, stream, **body)
    assert provider.models == [_MODEL]
    assert provider.attempts[0] in {"acc_astra_a", "acc_astra_b"}
    error = _terminal_error(result)
    assert error["type"] == "invalid_request_error"
    expected_message = {
        "other_model": _MESSAGE.replace(_MODEL, "other-model"),
        "extra_text": _MESSAGE + " Check input.",
        "validation": "Invalid model name",
    }.get(mode, _MESSAGE)
    assert error["message"] == expected_message
    if stream and mode in {"top_id", "nested_id", "created"}:
        assert "resp_accepted" in result.text
    if stream and mode == "visible":
        assert result.text.count("partial") == 1
    await _assert_settled(app_instance, eligible, key, ["released"])


@pytest.mark.parametrize("astra_route", [(1, True), (2, False)], indirect=True, ids=["only-one", "disabled"])
@pytest.mark.parametrize("path,stream", _PATHS)
async def test_astra_no_replacement(async_client, app_instance, astra_route, path, stream):
    provider, eligible, key = astra_route
    provider.replies = ["sse_error"]
    result = await _send(async_client, key, path, stream)
    assert provider.models == [_MODEL]
    if len(eligible) == 1:
        assert provider.attempts == ["acc_astra_a"]
    assert _terminal_error(result).items() >= _REJECTION.items()
    await _assert_settled(app_instance, eligible, key, ["released"])


@pytest.mark.parametrize("astra_route", [(3, True)], indirect=True)
@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("replacement", ["second_sse", "second_http", "second_503"])
async def test_astra_last_rejection_wins(async_client, app_instance, astra_route, path, stream, replacement):
    provider, eligible, key = astra_route
    provider.replies = ["sse_error", replacement]
    result = await _send(async_client, key, path, stream)
    assert provider.models == [_MODEL, _MODEL]
    assert provider.attempts[0] != provider.attempts[1]
    error = _terminal_error(result)
    if replacement == "second_503":
        assert result.status_code == 503
        assert (error["code"], error["message"]) == ("server_error", "Replacement busy")
    else:
        if replacement == "second_http":
            assert result.status_code == 400
        assert error.items() >= _SECOND_ERROR.items()
    await _assert_settled(app_instance, eligible, key, ["released"], neutral=replacement != "second_503")


@pytest.mark.parametrize("astra_route", [(3, True)], indirect=True)
@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("after_refresh", ["second_sse", "second_http", "expired", "second_503"])
async def test_astra_replacement_refresh_keeps_limit(
    async_client, app_instance, monkeypatch, astra_route, path, stream, after_refresh
):
    provider, eligible, key = astra_route
    refreshed = []

    async def fresh(account, **kwargs):
        if kwargs.get("force"):
            refreshed.append(account.chatgpt_account_id)
        return account

    monkeypatch.setattr(get_proxy_service_for_app(app_instance), "_ensure_fresh_with_budget", fresh)
    provider.replies = ["sse_error", "expired", after_refresh]
    result = await _send(async_client, key, path, stream)
    assert provider.models == [_MODEL] * 3
    first, second, retried = provider.attempts
    assert first != second and [second] == refreshed == [retried]
    error = _terminal_error(result)
    if after_refresh == "expired":
        assert (result.status_code, error["code"], error["message"]) == (401, "invalid_api_key", "Expired")
    elif after_refresh == "second_503":
        assert (result.status_code, error["code"], error["message"]) == (503, "server_error", "Replacement busy")
    else:
        assert error.items() >= _SECOND_ERROR.items()
    await _assert_settled(app_instance, eligible, key, ["released"], neutral=False)


@pytest.mark.parametrize("astra_route", [(3, True)], indirect=True)
@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("reason", ["refresh_claim_timeout", "transport_error", "invalid_grant", "unavailable"])
async def test_astra_replacement_refresh_failure(
    async_client, app_instance, monkeypatch, astra_route, path, stream, reason
):
    provider, eligible, key = astra_route
    refreshed = []

    async def fresh(account, **kwargs):
        if kwargs.get("force"):
            refreshed.append(account.chatgpt_account_id)
            raise RefreshError(
                reason,
                "Replacement refresh failed",
                reason == "invalid_grant",
                transport_error=reason == "transport_error",
            )
        return account

    monkeypatch.setattr(get_proxy_service_for_app(app_instance), "_ensure_fresh_with_budget", fresh)
    provider.replies = ["sse_error", "expired"]
    result = await _send(async_client, key, path, stream)
    assert provider.models == [_MODEL, _MODEL]
    first, second = provider.attempts
    assert first != second and [second] == refreshed
    error = _terminal_error(result)
    assert error["message"] == "Replacement refresh failed"
    assert error["code"] == ("invalid_grant" if reason == "invalid_grant" else "upstream_unavailable")
    await _assert_settled(
        app_instance, eligible, key, ["released"], neutral=False, reauth=second if reason == "invalid_grant" else None
    )
