from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from copilot import ClientGitHubOptions, Tool
from copilot.rpc import AccountQuotaSnapshot, PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.session_events import AssistantMessageData, PermissionRequestCustomTool

from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardConflictError, DashboardNotFoundError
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
_SDK_DIAGNOSTIC = "private SDK diagnostic"


def _quota(
    *,
    remaining: float = 50,
    used: int = 50,
    entitlement: int = 100,
    overage_allowed: bool = False,
    usage_allowed: bool = True,
) -> AccountQuotaSnapshot:
    return AccountQuotaSnapshot(
        entitlement_requests=entitlement,
        is_unlimited_entitlement=False,
        overage=0,
        overage_allowed_with_exhausted_quota=overage_allowed,
        remaining_percentage=remaining,
        usage_allowed_with_exhausted_quota=usage_allowed,
        used_requests=used,
        reset_date="2027-01-01T00:00:00Z",
    )


class _FakeAccountApi:
    def __init__(self, client):
        self.client = client

    async def get_quota(self, params):
        self.client.session_work("quota")
        token = params.git_hub_token
        sdk = self.client.sdk
        sdk.quota_tokens.append(token)
        if sdk.quota_error is not None:
            raise sdk.quota_error
        snapshot = sdk.quota_by_token.get(token) or _quota()
        return SimpleNamespace(quota_snapshots={"premium_interactions": snapshot})


class _FakeUsageApi:
    def __init__(self, session):
        self.session = session

    async def get_metrics(self):
        client = self.session.client
        client.session_work("metrics")
        sdk = client.sdk
        sdk.metrics_calls += 1
        if sdk.metrics_error is not None:
            raise sdk.metrics_error
        turns = self.session.turns
        usage = SimpleNamespace(
            input_tokens=100 * turns,
            output_tokens=10 * turns,
            cache_read_tokens=7 * turns,
            cache_write_tokens=3 * turns,
        )
        return SimpleNamespace(
            model_metrics={"gpt-test": SimpleNamespace(usage=usage)},
            total_premium_request_cost=1.5 * turns,
            total_nano_aiu=1_000_000_000 * turns,
        )


class _FakeSession:
    def __init__(self, client, session_id):
        self.client = client
        self.session_id = session_id
        self.turns = 0
        self.send_calls = 0
        self.rpc = SimpleNamespace(usage=_FakeUsageApi(self))

    async def send_and_wait(self, prompt, **kwargs):
        self.client.session_work("send")
        self.send_calls += 1
        if prompt == "disconnect":
            raise ConnectionError("connection lost after prompt submission")
        self.turns += 1
        sdk = self.client.sdk
        if prompt == "echo":
            permission = sdk.permission_handler(
                PermissionRequestCustomTool(tool_name="echo_marker", tool_description="Echo a marker"), {}
            )
            assert isinstance(permission, PermissionDecisionApproveOnce)
            sdk.approval_calls += 1
            invocation = SimpleNamespace(arguments={"marker": "MARK-27"})
            result = await sdk.tool_definition.handler(invocation)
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
        self.client.session_work("abort")
        sdk = self.client.sdk
        sdk.aborts += 1
        if sdk.abort_error is not None:
            raise sdk.abort_error


class _FakeSdk:
    tool_definition: Tool
    permission_handler: Callable[
        [PermissionRequestCustomTool, object], PermissionDecisionApproveOnce | PermissionDecisionReject
    ]

    def __init__(self):
        self.clients = []
        self.github_options = []
        self.sessions = {}
        self.tokens = []
        self.approval_calls = 0
        self.aborts = 0
        self.deleted = []
        self.create_calls = 0
        self.resume_calls = 0
        self.token_providers = []
        self.quota_tokens = []
        self.quota_by_token = {}
        self.factory_error = None
        self.start_error = None
        self.stop_error = None
        self.list_error = None
        self.quota_error = None
        self.metrics_error = None
        self.metrics_calls = 0
        self.resume_error = None
        self.abort_error = None

    def factory(self, *, base_directory: str, session_idle_timeout_seconds: int, github: ClientGitHubOptions):
        assert github.get("use_logged_in_user") is False
        self.github_options.append(github.copy())
        if self.factory_error is not None:
            raise self.factory_error
        client = _FakeClient(self, github.copy())
        self.clients.append(client)
        return client


class _FakeClient:
    def __init__(self, sdk: _FakeSdk, github: ClientGitHubOptions):
        self.sdk = sdk
        self.github = github
        self.events = []
        self.started = False
        self.stop_failed = False
        self._rpc = SimpleNamespace(account=_FakeAccountApi(self))

    async def start(self):
        assert not self.events
        self.events.append("start")
        if self.sdk.start_error is not None:
            raise self.sdk.start_error
        self.started = True

    @property
    def rpc(self):
        self._require_started()
        return self._rpc

    def _require_started(self):
        if not self.started:
            self.events.append("work_without_start")
            raise RuntimeError("Call start() before using the SDK client")

    def session_work(self, event):
        self._require_started()
        assert self.github == {"use_logged_in_user": False}
        self.events.append(event)

    async def create_session(self, **kwargs):
        self.session_work("create")
        self.sdk.create_calls += 1
        await self._configure_session(kwargs)
        session = _FakeSession(self, kwargs["session_id"])
        self.sdk.sessions[session.session_id] = session
        return session

    async def resume_session(self, session_id, **kwargs):
        self.session_work("resume")
        self.sdk.resume_calls += 1
        await self._configure_session(kwargs)
        if self.sdk.resume_error is not None:
            raise self.sdk.resume_error
        session = self.sdk.sessions[session_id]
        session.client = self
        return session

    async def _configure_session(self, kwargs):
        provider = kwargs["github"]["token_provider"]
        self.sdk.token_providers.append(provider)
        result = await provider({"host": "github.com"})
        assert result["kind"] == "token" and result["expiresIn"] > 0
        self.sdk.tokens.append(result["accessToken"])
        self.sdk.tool_definition = kwargs["tools"]["definitions"][0]
        self.sdk.permission_handler = kwargs["permissions"]["on_request"]

    async def list_models(self):
        self._require_started()
        self.events.append("list")
        token = self.github["token"]
        assert self.github == {"use_logged_in_user": False, "token": token}
        assert token in ("token-a", "token-b")
        self.sdk.tokens.append(token)
        if self.sdk.list_error is not None:
            raise self.sdk.list_error
        return [SimpleNamespace(id="model-a" if token == "token-a" else "model-b", private=_SDK_DIAGNOSTIC)]

    async def delete_session(self, session_id):
        self.session_work("delete")
        self.sdk.deleted.append(session_id)

    async def stop(self):
        self.events.append("stop")
        self.started = False
        if self.sdk.stop_error is not None:
            self.stop_failed = True
            raise self.sdk.stop_error

    async def force_stop(self):
        self.events.append("force_stop")
        self.started = False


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
                access_expires_at=utcnow() + timedelta(hours=8),
            )
    sdk = _FakeSdk()
    app_instance.state.copilot_session_manager._client_factory = sdk.factory
    async_client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    yield async_client, sdk
    for client in sdk.clients:
        assert client.events[:1] == ["start"]
        assert client.events.count("start") == 1
        assert client.events.count("stop") == 1
        cleanup = ["stop", "force_stop"] if client.stop_failed else ["stop"]
        assert client.events[client.events.index("stop") :] == cleanup
        assert not client.started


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
    assert sdk.github_options == [{"use_logged_in_user": False}] * 5
    assert sdk.clients[0].events == ["start", "quota", "create", "stop"]
    for turn_client in sdk.clients[1:4]:
        assert turn_client.events == ["start", "quota", "resume", "send", "metrics", "stop"]
    assert sdk.clients[4].events == ["start", "resume", "abort", "delete", "stop"]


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
    assert sdk.github_options == [
        {"use_logged_in_user": False, "token": "token-a"},
        {"use_logged_in_user": False, "token": "token-b"},
    ]
    assert [sdk_client.events for sdk_client in sdk.clients] == [["start", "list", "stop"]] * 2
    for response in (first, second):
        assert _SDK_DIAGNOSTIC not in response.text
        assert "token-a" not in response.text and "token-b" not in response.text


def _assert_safe_service_error(response, code):
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == code
    assert _SDK_DIAGNOSTIC not in response.text
    assert "token-a" not in response.text and "token-b" not in response.text


@pytest.mark.parametrize("failure", ["factory", "start"])
@pytest.mark.parametrize("operation", ["catalog", "create", "turn", "cancel"])
async def test_runtime_unavailable_stops_before_sdk_work(ready, failure, operation):
    client, sdk = ready
    session_id = None
    if operation in ("turn", "cancel"):
        created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
        assert created.status_code == 200, created.text
        session_id = created.json()["sessionId"]
    client_count = len(sdk.clients)
    setattr(sdk, f"{failure}_error", RuntimeError(_SDK_DIAGNOSTIC))

    if operation == "catalog":
        response = await client.get(_BASE + "/models", params={"accountKey": "account-a"})
    elif operation == "create":
        response = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    elif operation == "turn":
        response = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "never sent"})
    else:
        response = await client.post(_BASE + f"/sessions/{session_id}/cancel")

    _assert_safe_service_error(response, "copilot_runtime_unavailable")
    github: ClientGitHubOptions = {"use_logged_in_user": False}
    if operation == "catalog":
        github["token"] = "token-a"
    assert sdk.github_options[client_count:] == [github]
    expected_events = [] if failure == "factory" else [["start", "stop"]]
    assert [sdk_client.events for sdk_client in sdk.clients[client_count:]] == expected_events
    assert sdk.quota_tokens == ["token-a"] * client_count
    assert sdk.create_calls == client_count and sdk.resume_calls == sdk.aborts == 0
    assert sdk.deleted == []
    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert history.status_code == 200, history.text
    assert history.json()["sessionCount"] == client_count
    assert history.json()["turnCount"] == 0
    if session_id is not None:
        assert sdk.sessions[session_id].send_calls == 0
        assert history.json()["sessions"][0]["state"] == "active"


async def test_model_catalog_failure_is_safe_and_stops_client(ready):
    client, sdk = ready
    sdk.list_error = RuntimeError(_SDK_DIAGNOSTIC)

    response = await client.get(_BASE + "/models", params={"accountKey": "account-a"})

    _assert_safe_service_error(response, "copilot_catalog_unavailable")
    assert [sdk_client.events for sdk_client in sdk.clients] == [["start", "list", "stop"]]
    assert sdk.tokens == ["token-a"]


async def test_cancel_failure_preserves_active_session_and_stops_client(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    assert created.status_code == 200, created.text
    session_id = created.json()["sessionId"]
    sdk.abort_error = RuntimeError(_SDK_DIAGNOSTIC)

    response = await client.post(_BASE + f"/sessions/{session_id}/cancel")

    _assert_safe_service_error(response, "copilot_cancel_unavailable")
    assert sdk.clients[1].events == ["start", "resume", "abort", "stop"]
    assert sdk.aborts == 1 and sdk.deleted == []
    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert history.status_code == 200, history.text
    (session,) = history.json()["sessions"]
    assert session["sessionId"] == session_id and session["state"] == "active"
    assert session["turnCount"] == 0


async def test_short_session_grant_requires_renewal_before_runtime_and_at_callback(ready, monkeypatch):
    client, sdk = ready
    now = utcnow()
    monkeypatch.setattr("app.modules.account_providers.copilot_sessions.utcnow", lambda: now)
    payload = {"accountKey": "account-a", "model": "gpt-test"}
    created = await client.post(_BASE + "/sessions", json=payload)
    assert created.status_code == 200
    session_id = created.json()["sessionId"]
    provider = sdk.token_providers[-1]
    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.access_expires_at = now + timedelta(hours=1)

    for response in (
        await client.post(_BASE + "/sessions", json=payload),
        await client.post(f"{_BASE}/sessions/{session_id}/turns", json={"prompt": "never sent"}),
        await client.post(f"{_BASE}/sessions/{session_id}/cancel"),
    ):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "copilot_access_renewal_required"
    with pytest.raises(DashboardConflictError) as error:
        await provider({"host": "github.com"})
    assert error.value.code == "copilot_access_renewal_required"
    assert len(sdk.clients) == 1 and sdk.quota_tokens == ["token-a"]
    assert sdk.sessions[session_id].send_calls == 0
    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert history.json()["sessions"][0]["state"] == "active"
    catalog = await client.get(_BASE + "/models", params={"accountKey": "account-a"})
    assert catalog.status_code == 200

    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.access_expires_at = now + timedelta(seconds=3601)
    assert (await provider({"host": "github.com"}))["expiresIn"] == 3601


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


async def test_revocation_is_isolated_and_reauthentication_uses_rotated_token(ready):
    client, sdk = ready
    created_a = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_a = created_a.json()["sessionId"]
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    created_b = await client.post(_BASE + "/sessions", json={"accountKey": "account-b", "model": "gpt-test"})
    session_b = created_b.json()["sessionId"]

    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.state = ProviderAccountState.REAUTH_REQUIRED.value

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    revoked = await client.post(_BASE + f"/sessions/{session_a}/turns", json={"prompt": "revoked"})
    assert revoked.status_code == 404
    assert sdk.resume_calls == 0

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    allowed_b = await client.post(_BASE + f"/sessions/{session_b}/turns", json={"prompt": "allowed"})
    assert allowed_b.status_code == 200
    assert sdk.resume_calls == 1

    async with SessionLocal() as db:
        await ProviderAccountRepository(db, TokenEncryptor()).upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.GITHUB_COPILOT),
                account_key="account-a",
                state=ProviderAccountState.ACTIVE,
            ),
            access_token="token-a-new",
            identity_subject="1001",
            provider_project_id="required-org",
            owner_user_id="user-a",
            access_expires_at=utcnow() + timedelta(hours=2),
        )
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    reauthenticated = await client.post(_BASE + f"/sessions/{session_a}/turns", json={"prompt": "fresh"})
    assert reauthenticated.status_code == 200, reauthenticated.text
    assert sdk.tokens[-1] == "token-a-new"
    assert sdk.quota_tokens[-1] == "token-a-new"


async def test_exhausted_quota_and_overage_stop_create_and_resume(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    sdk.quota_by_token["token-a"] = _quota(remaining=0, used=100, overage_allowed=True)

    turn = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "exhausted"})
    assert turn.status_code == 403
    assert turn.json()["error"]["code"] == "copilot_quota_exhausted"
    assert sdk.resume_calls == 0

    another = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    assert another.status_code == 403
    assert sdk.create_calls == 1

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    allowed_b = await client.post(_BASE + "/sessions", json={"accountKey": "account-b", "model": "gpt-test"})
    assert allowed_b.status_code == 200


@pytest.mark.parametrize("stop_fails", [False, True])
async def test_quota_unavailable_stops_before_session_work(ready, stop_fails, caplog):
    client, sdk = ready
    sdk.quota_error = RuntimeError(_SDK_DIAGNOSTIC)
    if stop_fails:
        sdk.stop_error = RuntimeError(_SDK_DIAGNOSTIC)

    response = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})

    _assert_safe_service_error(response, "copilot_quota_unavailable")
    assert sdk.create_calls == 0
    (sdk_client,) = sdk.clients
    expected_events = ["start", "quota", "stop"]
    if stop_fails:
        expected_events.append("force_stop")
    assert sdk_client.events == expected_events
    assert _SDK_DIAGNOSTIC not in caplog.text


async def test_token_provider_rechecks_revocation_instead_of_using_cached_grant(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    assert created.status_code == 200
    provider = sdk.token_providers[-1]
    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.state = ProviderAccountState.REAUTH_REQUIRED.value

    with pytest.raises(DashboardNotFoundError):
        await provider({"host": "github.com"})


async def test_owner_usage_replaces_snapshots_and_survives_revocation(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    first = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})
    assert first.status_code == 200 and first.json()["usage"]["inputTokens"] == 100
    second = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "second"})
    assert second.status_code == 200
    assert second.json()["usage"] == {
        "inputTokens": 200,
        "outputTokens": 20,
        "cacheReadTokens": 14,
        "cacheWriteTokens": 6,
        "premiumRequestCost": 3.0,
        "totalNanoAiu": 2_000_000_000,
    }

    response = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accountKey"] == "account-a" and body["sessionCount"] == 1 and body["turnCount"] == 2
    assert body["inputTokens"] == 200 and body["outputTokens"] == 20
    assert body["premiumRequestCost"] == 3.0 and body["totalNanoAiu"] == 2_000_000_000
    assert body["sessions"][0]["sessionId"] == session_id
    assert body["sessions"][0]["inputTokens"] == 200
    assert "content" not in body["sessions"][0]
    metrics_calls = sdk.metrics_calls
    resume_calls = sdk.resume_calls

    async with SessionLocal() as db, db.begin():
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "account-a"))
        assert account is not None
        account.state = ProviderAccountState.REAUTH_REQUIRED.value

    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert history.status_code == 200
    assert history.json()["inputTokens"] == 200 and history.json()["turnCount"] == 2
    assert sdk.metrics_calls == metrics_calls and sdk.resume_calls == resume_calls
    denied = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "revoked"})
    assert denied.status_code == 404

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    other = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert other.status_code == 404
    created_b = await client.post(_BASE + "/sessions", json={"accountKey": "account-b", "model": "gpt-test"})
    session_b = created_b.json()["sessionId"]
    await client.post(_BASE + f"/sessions/{session_b}/turns", json={"prompt": "first"})
    usage_b = await client.get(_BASE + "/usage", params={"accountKey": "account-b"})
    assert usage_b.status_code == 200 and usage_b.json()["inputTokens"] == 100
    assert usage_b.json()["sessionCount"] == 1 and usage_b.json()["turnCount"] == 1


async def test_metrics_failure_preserves_previous_snapshot_without_repeating_turn(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    first = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})
    assert first.status_code == 200
    before = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    observed_at = before.json()["sessions"][0]["usageRecordedAt"]
    sdk.metrics_error = RuntimeError("metrics offline")

    second = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "second"})

    assert second.status_code == 200 and second.json()["content"] == "answer-2"
    assert second.json()["turnCount"] == 2 and second.json()["usageError"] == "copilot_usage_unavailable"
    assert "usage" not in second.json()
    assert sdk.sessions[session_id].turns == 2 and sdk.metrics_calls == 2
    after = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert after.status_code == 200
    assert after.json()["turnCount"] == 2 and after.json()["inputTokens"] == 100
    assert after.json()["sessions"][0]["lastError"] == "copilot_usage_unavailable"
    assert after.json()["sessions"][0]["usageRecordedAt"] == observed_at


async def test_stop_failure_preserves_confirmed_turn_without_replaying_prompt(ready, caplog):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    assert created.status_code == 200, created.text
    session_id = created.json()["sessionId"]
    sdk.stop_error = RuntimeError(_SDK_DIAGNOSTIC)

    response = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})

    assert response.status_code == 200, response.text
    assert response.json()["content"] == "answer-1" and response.json()["turnCount"] == 1
    assert sdk.sessions[session_id].send_calls == 1
    assert _SDK_DIAGNOSTIC not in response.text and _SDK_DIAGNOSTIC not in caplog.text
    _, turn_client = sdk.clients
    assert turn_client.events == ["start", "quota", "resume", "send", "metrics", "stop", "force_stop"]
    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    assert history.status_code == 200, history.text
    assert history.json()["turnCount"] == 1
    (session,) = history.json()["sessions"]
    assert session["sessionId"] == session_id and session["state"] == "active"
    assert session["turnCount"] == 1 and session["inputTokens"] == 100


async def test_resume_failure_can_be_retried_without_sending_prompt(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    sdk.resume_error = ConnectionError("resume connection lost")

    failed = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})

    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "copilot_resume_unavailable"
    assert sdk.sessions[session_id].send_calls == 0 and sdk.sessions[session_id].turns == 0
    assert sdk.deleted == [] and sdk.aborts == 0

    sdk.resume_error = None
    recovered = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "first"})
    assert recovered.status_code == 200 and recovered.json()["turnCount"] == 1
    assert sdk.sessions[session_id].send_calls == 1 and sdk.sessions[session_id].turns == 1


async def test_unconfirmed_turn_disables_session_without_replaying_prompt(ready):
    client, sdk = ready
    created = await client.post(_BASE + "/sessions", json={"accountKey": "account-a", "model": "gpt-test"})
    session_id = created.json()["sessionId"]
    sdk.abort_error = ConnectionError("abort connection lost")

    failed = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "disconnect"})

    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "copilot_turn_unconfirmed"
    assert sdk.sessions[session_id].send_calls == 1 and sdk.sessions[session_id].turns == 0
    assert sdk.aborts == 1 and sdk.deleted == [session_id]
    history = await client.get(_BASE + "/usage", params={"accountKey": "account-a"})
    session = history.json()["sessions"][0]
    assert session["state"] == "cancelled" and session["lastError"] == "copilot_turn_unconfirmed"
    assert session["turnCount"] == 0 and "content" not in session
    resume_calls = sdk.resume_calls

    later = await client.post(_BASE + f"/sessions/{session_id}/turns", json={"prompt": "later"})
    assert later.status_code == 404 and sdk.resume_calls == resume_calls
    cancelled = await client.post(_BASE + f"/sessions/{session_id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert sdk.aborts == 1 and sdk.deleted == [session_id]
