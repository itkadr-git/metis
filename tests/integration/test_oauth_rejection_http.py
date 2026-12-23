from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy import select

from app.core.balancer.logic import PERMANENT_FAILURE_CODES
from app.core.config.settings import get_settings
from app.db.models import Account, AccountStatus, ApiKeyUsageReservation
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.proxy import service as proxy_module
from tests.integration.test_proxy_sticky_sessions import _import_account

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_MESSAGE = "Encountered invalidated oauth token for user, failing request"
_MODEL = "gpt-5.6-sol"
_PATHS = [("/v1/responses", False), ("/backend-api/codex/responses", True)]
_NAMES = ("acc_auth_a", "acc_auth_b", "acc_auth_denied")


def _events(*frames: dict) -> web.Response:
    text = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    return web.Response(text=text, content_type="text/event-stream")


@dataclass
class _Provider:
    rejection: str = ""
    attempts: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    async def serve(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.attempts.append(request.headers["chatgpt-account-id"])
        self.models.append(body["model"])
        mode, self.rejection = self.rejection, ""
        if mode == "gateway":
            return web.Response(status=502, text="Bad gateway")
        if mode == "plain":
            return web.Response(status=502, text=_MESSAGE)
        if mode == "message":
            return web.json_response({"error": {"message": _MESSAGE}}, status=502)
        if mode == "revoked":
            error = {"type": "authentication_error", "code": "token_revoked", "message": _MESSAGE}
            return web.json_response({"error": error}, status=502)
        assert not mode
        response = {
            "id": f"resp_auth_{len(self.attempts)}",
            "object": "response",
            "model": body["model"],
            "status": "completed",
            "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": {"input_tokens": 9, "output_tokens": 3},
        }
        return _events({"type": "response.completed", "response": response})


@pytest.fixture
async def oauth_route(async_client, monkeypatch, request):
    count, failover = getattr(request, "param", (2, True))
    settings = await async_client.put(
        "/api/settings",
        json={
            "apiKeyAuthEnabled": True,
            "routingStrategy": "round_robin",
            "stickyThreadsEnabled": False,
            "upstreamStreamTransport": "http",
            "deterministicFailoverEnabled": failover,
        },
    )
    assert settings.status_code == 200
    accounts = {name: await _import_account(async_client, name, f"{name}@example.invalid") for name in _NAMES}
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "oauth-wire",
            "allowedModels": [_MODEL],
            "assignedAccountIds": [accounts[name] for name in _NAMES[:count]],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    provider = _Provider()
    server = web.Application()
    server.router.add_post("/backend-api/codex/responses", provider.serve)
    assert settings.json()["upstreamStreamTransport"] == "http"
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        yield provider, created.json(), accounts


async def _send(client, key, path, stream, **overrides):
    headers = {"Authorization": f"Bearer {key['key']}"}
    body = {"model": _MODEL, "instructions": "answer briefly", "input": "hello", "stream": stream, **overrides}
    return await client.post(path, headers=headers, json=body)


def _assert_success(result, stream, index):
    assert result.status_code == 200
    assert _MESSAGE not in result.text
    if stream:
        frames = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: {")]
        assert not any(frame["type"] in {"error", "response.failed"} for frame in frames)
        (response,) = [frame["response"] for frame in frames if frame["type"] == "response.completed"]
    else:
        response = result.json()
    assert (response["status"], response["id"]) == ("completed", f"resp_auth_{index}")
    assert response["output"][0]["content"][0]["text"] == "ok"


async def _assert_state(app_instance, oauth_route, expected, *, revoked=None):
    provider, key, accounts = oauth_route
    assert provider.models == [_MODEL] * len(provider.attempts)
    assert _NAMES[2] not in provider.attempts
    service = get_proxy_service_for_app(app_instance)
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    for account_id in accounts.values():
        assert await service._load_balancer.account_pressure_snapshot(account_id) == (0, 0, 0.0)
    async with SessionLocal() as db:
        rows = (await db.execute(select(Account.chatgpt_account_id, Account.status, Account.deactivation_reason))).all()
        assert len(rows) == len(accounts)
        for name, status, reason in rows:
            if name == revoked:
                assert status == AccountStatus.REAUTH_REQUIRED
                assert reason == PERMANENT_FAILURE_CODES["token_revoked"]
            else:
                assert status == AccountStatus.ACTIVE and reason is None
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == 12 * expected.count("finalized")
        states = await db.scalars(
            select(ApiKeyUsageReservation.status).where(ApiKeyUsageReservation.api_key_id == key["id"])
        )
        assert sorted(states) == expected


@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("mode", ["gateway", "plain", "message", "revoked"])
async def test_http_502_fresh_request(async_client, app_instance, oauth_route, path, stream, mode):
    provider, key, _ = oauth_route
    provider.rejection = mode
    result = await _send(async_client, key, path, stream)
    first, second = provider.attempts
    assert {first, second} == set(_NAMES[:2])
    _assert_success(result, stream, 2)
    revoked = first if mode == "revoked" else None
    await _assert_state(app_instance, oauth_route, ["finalized"], revoked=revoked)
    if revoked:
        following = await _send(async_client, key, path, stream, input="another independent request")
        _assert_success(following, stream, 3)
        assert provider.attempts == [first, second, second]
        await _assert_state(app_instance, oauth_route, ["finalized", "finalized"], revoked=revoked)


@pytest.mark.parametrize("path,stream", _PATHS)
@pytest.mark.parametrize("mode", ["plain", "revoked"])
@pytest.mark.parametrize(
    "oauth_route,pinned",
    [((1, True), False), ((2, False), False), ((2, True), True)],
    indirect=["oauth_route"],
    ids=["only-one", "disabled", "owner"],
)
async def test_http_502_no_move(async_client, app_instance, oauth_route, path, stream, mode, pinned):
    provider, key, _ = oauth_route
    followup = {}
    if pinned:
        _assert_success(await _send(async_client, key, path, stream), stream, 1)
        await proxy_module.get_settings_cache().invalidate(propagate=False)
        followup = {"previous_response_id": "resp_auth_1", "input": "continue"}
    provider.rejection = mode
    result = await _send(async_client, key, path, stream, **followup)
    first = provider.attempts[0]
    assert provider.attempts == [first] * (2 if pinned else 1)
    assert result.status_code == 502
    error = result.json()["error"]
    assert error["message"] == _MESSAGE
    assert error["code"] == ("token_revoked" if mode == "revoked" else "upstream_error")
    expected = ["finalized", "released"] if pinned else ["released"]
    await _assert_state(app_instance, oauth_route, expected, revoked=first if mode == "revoked" else None)
