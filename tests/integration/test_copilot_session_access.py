from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.session_events import AssistantMessageData, PermissionRequestCustomTool

from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import DashboardUser, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.registry import DEFAULT_REGISTRY
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_BASE = "/api/provider-accounts/copilot"


class _FakeSession:
    def __init__(self, client, session_id):
        self.client = client
        self.session_id = session_id
        self.turns = 0

    async def send_and_wait(self, prompt, **kwargs):
        self.turns += 1
        if prompt == "echo":
            permission = self.client.permission_handler(
                PermissionRequestCustomTool(tool_name="echo_marker", tool_description="Echo a marker"), {}
            )
            assert isinstance(permission, PermissionDecisionApproveOnce)
            self.client.approval_calls += 1
            invocation = SimpleNamespace(arguments={"marker": "MARK-27"})
            result = await self.client.tool_definition.handler(invocation)
            content = result.text_result_for_llm
        else:
            content = f"answer-{self.turns}"
        return SimpleNamespace(
            data=AssistantMessageData(
                content=content,
                message_id=f"message-{self.turns}",
                model="gpt-test",
            )
        )

    async def abort(self):
        self.client.aborts += 1


class _FakeClient:
    def __init__(self):
        self.sessions = {}
        self.tokens = []
        self.approval_calls = 0
        self.aborts = 0
        self.deleted = []
        self.stopped = 0

    async def create_session(self, **kwargs):
        token = await self._token(kwargs)
        self.tokens.append(token)
        self.tool_definition = kwargs["tools"]["definitions"][0]
        self.permission_handler = kwargs["permissions"]["on_request"]
        session = _FakeSession(self, kwargs["session_id"])
        self.sessions[kwargs["session_id"]] = session
        return session

    async def resume_session(self, session_id, **kwargs):
        token = await self._token(kwargs)
        self.tokens.append(token)
        self.tool_definition = kwargs["tools"]["definitions"][0]
        self.permission_handler = kwargs["permissions"]["on_request"]
        return self.sessions[session_id]

    async def _token(self, kwargs):
        result = await kwargs["github"]["token_provider"]({"host": "github.com"})
        assert result["kind"] == "token" and result["expiresIn"] > 0
        return result["accessToken"]

    async def list_models(self):
        token = self.tokens[-1] if self.tokens else "missing"
        return [SimpleNamespace(id="model-a" if token == "token-a" else "model-b")]

    async def delete_session(self, session_id):
        self.deleted.append(session_id)

    async def stop(self):
        self.stopped += 1


@pytest.fixture
async def ready(app_instance, async_client):
    for user_id in ("user-a", "user-b"):
        async with SessionLocal() as db, db.begin():
            db.add(DashboardUser(id=user_id, username=user_id, role_id=PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]))
    async with SessionLocal() as db:
        repository = ProviderAccountRepository(db, TokenEncryptor())
        for account_key, owner, subject, token in (
            ("account-a", "user-a", "1001", "token-a"),
            ("account-b", "user-b", "1002", "token-b"),
        ):
            await repository.upsert(
                ProviderAccountSnapshot(
                    provider=DEFAULT_REGISTRY.get(ProviderKey.GITHUB_COPILOT),
                    account_key=account_key,
                    state=ProviderAccountState.ACTIVE,
                ),
                access_token=token,
                identity_subject=subject,
                provider_project_id="required-org",
                owner_user_id=owner,
                access_expires_at=utcnow() + timedelta(hours=1),
            )
    client = _FakeClient()

    def factory(**kwargs):
        token = kwargs.get("github", {}).get("token")
        if token:
            client.tokens.append(token)
        return client

    app_instance.state.copilot_session_manager._client_factory = factory
    async_client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    return async_client, client


def _session(user_id):
    return get_dashboard_session_store().create_user_session(
        user_id,
        0,
        password_verified=True,
        totp_verified=True,
        ttl_seconds=900,
        step_up_verified_at=1,
    )


async def test_second_turn_tool_and_cancel_are_owner_scoped(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    assert created.status_code == 200, created.text
    session_id = created.json()["sessionId"]
    assert created.json()["turnCount"] == 0
    denied_tool = sdk.permission_handler(
        PermissionRequestCustomTool(tool_name="unregistered", tool_description="Not registered"), {}
    )
    assert isinstance(denied_tool, PermissionDecisionReject)

    first = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})
    assert first.status_code == 200 and first.json()["content"] == "answer-1"
    second = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "second"})
    assert second.status_code == 200 and second.json()["content"] == "answer-2"
    marker = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "echo"})
    assert marker.status_code == 200 and marker.json()["content"] == "MARK-27"
    assert sdk.tokens == ["token-a", "token-a", "token-a", "token-a"]
    assert sdk.approval_calls == 1

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    denied = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "other"})
    assert denied.status_code == 404
    assert (await client.post(_BASE + f"/sessions/{session_id}/cancel")).status_code == 404
    assert sdk.deleted == []

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    cancelled = await client.post(_BASE + f"/sessions/{session_id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert sdk.deleted == [session_id] and sdk.aborts == 1
    assert (await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "late"})).status_code == 404
    assert sdk.deleted == [session_id]


async def test_model_catalogs_use_each_users_token(ready):
    client, sdk = ready
    first = await client.get(_BASE + "/models", params={"accountKey": "account-a"})
    assert first.status_code == 200, first.text
    assert [row["id"] for row in first.json()["data"]] == ["model-a"]
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    second = await client.get(_BASE + "/models", params={"accountKey": "account-b"})
    assert second.status_code == 200, second.text
    assert [row["id"] for row in second.json()["data"]] == ["model-b"]
    assert sdk.tokens == ["token-a", "token-b"]


async def test_expired_account_stops_before_sdk(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.access_expires_at = datetime(2000, 1, 1)

    response = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "expired"})

    assert response.status_code == 401
    assert sdk.deleted == [] and sdk.tokens == ["token-a"]
