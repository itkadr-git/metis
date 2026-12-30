from __future__ import annotations

import json

import pytest
from aiohttp import web

from app.core.clients import copilot_oauth
from tests.integration.model_source_helpers import stub_source_upstreams

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_device_token_user_and_organization_over_loopback(async_client, monkeypatch):
    calls = []

    async def device(request):
        form = await request.post()
        assert form["client_id"] == "client-id"
        assert form["scope"] == "read:user user:email read:org"
        calls.append("device")
        return web.json_response(
            {
                "device_code": "secret-device",
                "user_code": "USER-CODE",
                "verification_uri": "https://github.com/login/device",
                "interval": 5,
                "expires_in": 600,
            }
        )

    async def token(request):
        form = await request.post()
        assert form["client_id"] == "client-id"
        assert form["device_code"] == "secret-device"
        assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"
        calls.append("token")
        if len(calls) == 2:
            return web.json_response({"error": "authorization_pending"})
        return web.json_response({"access_token": "secret-github-token", "expires_in": 3600})

    async def user(request):
        assert request.headers["Authorization"] == "Bearer secret-github-token"
        calls.append("user")
        return web.json_response({"id": 123456, "login": "octocat", "name": "Octo Cat", "email": "octo@example.org"})

    async def orgs(request):
        assert request.headers["Authorization"] == "Bearer secret-github-token"
        calls.append("orgs")
        return web.json_response([{"login": "required-org"}])

    async def handler(request):
        if request.path == "/v1/device":
            return await device(request)
        if request.path == "/v1/token":
            return await token(request)
        if request.path == "/v1/user":
            return await user(request)
        if request.path == "/v1/orgs":
            return await orgs(request)
        raise AssertionError(request.path)

    async with stub_source_upstreams() as start:
        base = await start(handler)
        monkeypatch.setattr(copilot_oauth, "_DEVICE_CODE_URL", base + "/device")
        monkeypatch.setattr(copilot_oauth, "_TOKEN_URL", base + "/token")
        monkeypatch.setattr(copilot_oauth, "_USER_URL", base + "/user")
        monkeypatch.setattr(copilot_oauth, "_ORGS_URL", base + "/orgs")

        device_code = await copilot_oauth.request_copilot_device_code("client-id")
        assert device_code.device_code == "secret-device"
        assert (
            await copilot_oauth.poll_copilot_device_token("client-id", device_code.device_code)
        ) == copilot_oauth.CopilotDevicePending()
        token_result = await copilot_oauth.poll_copilot_device_token("client-id", device_code.device_code)
        assert isinstance(token_result, copilot_oauth.CopilotToken) and token_result.expires_at is not None
        profile = await copilot_oauth.fetch_copilot_user(token_result.access_token)
        organizations = await copilot_oauth.list_copilot_organizations(token_result.access_token)

    assert profile == copilot_oauth.CopilotUser(123456, "octocat", "Octo Cat", "octo@example.org")
    assert organizations == {"required-org"}
    assert calls == ["device", "token", "token", "user", "orgs"]


async def test_transport_error_is_credential_safe(async_client, monkeypatch):
    async def stop(request):
        raise web.HTTPInternalServerError(text=json.dumps({"error": "invalid_client"}))

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(copilot_oauth, "_DEVICE_CODE_URL", f"{await start(stop)}/device")
        with pytest.raises(copilot_oauth.CopilotOAuthError) as error:
            await copilot_oauth.request_copilot_device_code("client-id")
    assert error.value.code == "invalid_client"
    assert error.value.message == "GitHub OAuth client was rejected"
    assert "client-id" not in str(error.value)
