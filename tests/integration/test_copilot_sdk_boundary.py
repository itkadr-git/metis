"""Exercise the installed SDK from the HTTP boundary without a GitHub connection."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from copilot import CopilotClient
from copilot.client import JsonRpcClient

from app.modules.account_providers.copilot_sessions import CopilotSessionManager
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from tests.integration.test_copilot_session_access import _BASE, _quota, _session
from tests.integration.test_copilot_session_access import ready as ready

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def sdk_boundary(ready, app_instance, monkeypatch):
    http, _ = ready
    monkeypatch.setattr(app_instance.state, "copilot_session_manager", CopilotSessionManager())
    calls = []
    owners = []

    async def start_transport(client):
        options = client._options
        owners.append((options.mode, options.use_logged_in_user, options.github_token, options.base_directory))
        client._process = Mock()

    async def request(_transport, method, params=None, **kwargs):
        calls.append((method, params))
        if method == "connect":
            return {"ok": True, "protocolVersion": 4, "version": "test"}
        if method == "models.list":
            return {"models": [{"id": "model-test", "name": "Private name", "capabilities": {}}]}
        if method == "account.getQuota":
            return {"quotaSnapshots": {"premium_interactions": _quota().to_dict()}}
        if method in {"session.create", "session.resume"}:
            assert isinstance(params, dict)
            return {"sessionId": params["sessionId"]}
        if method in {"session.options.update", "session.detach", "session.abort", "session.delete"}:
            return {"success": True}
        pytest.fail(f"Unexpected SDK method: {method}")

    monkeypatch.delenv("COPILOT_SDK_DEFAULT_CONNECTION", raising=False)
    monkeypatch.setattr(CopilotClient, "_resolve_inprocess_runtime", lambda self: "offline-fixture")
    monkeypatch.setattr(CopilotClient, "_start_cli_server", start_transport)
    monkeypatch.setattr(JsonRpcClient, "start", lambda self, loop: None)
    monkeypatch.setattr(JsonRpcClient, "request", request)
    return http, calls, owners


async def test_real_factory_scopes_model_catalogs_to_each_owner(sdk_boundary):
    http, calls, owners = sdk_boundary
    for owner in ("a", "b"):
        http.cookies.set(DASHBOARD_SESSION_COOKIE, _session(f"user-{owner}"))
        response = await http.get(f"{_BASE}/models", params={"accountKey": f"account-{owner}"})
        assert response.status_code == 200
        assert [row["id"] for row in response.json()["data"]] == ["model-test"]
        assert "Private name" not in response.text and "token-" not in response.text
    assert [name for name, _ in calls] == ["connect", "models.list"] * 2
    assert [owner[:3] for owner in owners] == [("empty", False, "token-a"), ("empty", False, "token-b")]
    assert owners[0][3] != owners[1][3]


async def test_real_sdk_connects_before_quota_and_uses_session_auth(sdk_boundary):
    http, calls, owners = sdk_boundary
    response = await http.post(f"{_BASE}/sessions", json={"accountKey": "account-a", "model": "model-test"})
    assert response.status_code == 200, response.text
    session_id = response.json()["sessionId"]
    assert [method for method, _ in calls] == [
        "connect",
        "account.getQuota",
        "session.create",
        "session.options.update",
        "session.detach",
    ]
    assert calls[1][1] == {"gitHubToken": "token-a"}
    assert calls[2][1]["sessionId"] == session_id
    assert calls[2][1]["github"]["tokenProviderRegistrationId"]
    assert "token" not in calls[2][1]["github"]
    assert calls[2][1]["tools"]["availableTools"] == ["custom:echo_marker"]
    calls.clear()
    cancelled = await http.post(f"{_BASE}/sessions/{session_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert [method for method, _ in calls] == [
        "connect",
        "session.resume",
        "session.options.update",
        "session.abort",
        "session.delete",
    ]
    assert calls[1][1]["github"]["tokenProviderRegistrationId"]
    assert "token" not in calls[1][1]["github"]
    assert calls[1][1]["tools"]["availableTools"] == ["custom:echo_marker"]
    assert [owner[:3] for owner in owners] == [("empty", False, None)] * 2
    assert owners[0][3] == owners[1][3]
