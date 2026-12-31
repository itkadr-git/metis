from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.client import LocalAutologinClient
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.supervisor import LocalAutologinSupervisor
from app.modules.autologin.service import AutologinClient

pytestmark = pytest.mark.integration


class _Browser:
    def __init__(self) -> None:
        self.closed = False
        self.clicks = []
        self._closed = asyncio.Event()

    async def screen(self, width):
        return {
            "jpeg_b64": "ZmFrZQ==",
            "w": width,
            "screen_w": 1280,
            "screen_h": 800,
            "state": "running",
            "step": "browser",
            "url_host": "auth.openai.com",
            "ts": 1000.0,
        }

    async def click(self, x, y):
        self.clicks.append((x, y))

    async def reload(self):
        pass

    async def back(self):
        pass

    async def wait(self):
        await self._closed.wait()

    async def close(self):
        self.closed = True
        self._closed.set()


class _BrowserFactory:
    def __init__(self) -> None:
        self.browser = _Browser()
        self.started = asyncio.Event()

    async def start(self, n, attempt_id, profile_dir, *, allowed_hosts=None):
        self.started.set()
        return self.browser


def _request_mock(monkeypatch, result=None) -> AsyncMock:
    request = AsyncMock(return_value=result if result is not None else {})
    monkeypatch.setattr(AutologinClient, "request", request)
    return request


@pytest.mark.asyncio
async def test_autologin_list_filters_connector_only_and_sensitive_fields(async_client, monkeypatch):
    request = _request_mock(
        monkeypatch,
        {
            "accounts": [
                {
                    "n": 7,
                    "label": "acc7",
                    "state": "need_phone",
                    "state_ru": "нужен номер",
                    "email": "acc7@example.com",
                    "auto": {"state": "need_phone", "step": "phone", "window": True},
                    "credentials": {"password": True, "totp_secret": True},
                    "access_token": "must-not-leak",
                    "emailRecoveryAccountId": "foreign-target",
                    "email_recovery_account_id": "foreign-target",
                    "poolStatus": "active",
                    "pool_status": "reauth_required",
                    "stopReason": "bad_password",
                    "stop_reason": "email_code",
                }
            ],
        },
    )
    response = await async_client.get("/api/autologin")
    assert response.status_code == 200, response.text
    assert response.json()["accounts"][0]["n"] == 7
    assert response.json()["accounts"][0]["auto"]["state"] == "need_phone"
    assert "credentials" not in response.text
    assert "must-not-leak" not in response.text
    assert "foreign-target" not in response.text
    row = response.json()["accounts"][0]
    assert {"poolStatus", "pool_status", "stopReason", "stop_reason"}.isdisjoint(row)
    request.assert_awaited_once_with("GET", "/accounts")


@pytest.mark.asyncio
async def test_autologin_import_forwards_custom_separators_and_profile_policy(async_client, monkeypatch):
    request = _request_mock(
        monkeypatch,
        {
            "created": 1,
            "queued_login": 1,
            "items": [{"line": 1, "n": 8, "result": "created"}],
            "queue": {"length": 1},
        },
    )
    response = await async_client.post(
        "/api/autologin/import",
        json={
            "text": "user@example.com::password##JBSWY3DPEHPK3PXP",
            "recordSeparator": "\\n",
            "emailPasswordSeparator": "::",
            "passwordTotpSeparator": "##",
            "keepProfiles": True,
        },
    )
    assert response.status_code == 200, response.text
    request.assert_awaited_once_with(
        "POST",
        "/accounts/import",
        payload={
            "text": "user@example.com::password##JBSWY3DPEHPK3PXP",
            "provider": "openai",
            "record_separator": "\\n",
            "email_password_separator": "::",
            "password_totp_separator": "##",
            "keep_profiles": True,
            "onboard_codex_lb": True,
        },
    )
    assert "password" not in response.text
    assert "JBSWY3DPEHPK3PXP" not in response.text


@pytest.mark.asyncio
async def test_autologin_import_forwards_the_requested_provider(async_client, monkeypatch):
    request = _request_mock(monkeypatch)
    response = await async_client.post("/api/autologin/import", json={"text": "a@x.org;pw1", "provider": "grok"})
    assert response.status_code == 200, response.text
    request.assert_awaited_once_with(
        "POST",
        "/accounts/import",
        payload={
            "text": "a@x.org;pw1",
            "provider": "grok",
            "record_separator": None,
            "email_password_separator": None,
            "password_totp_separator": None,
            "keep_profiles": False,
            "onboard_codex_lb": True,
        },
    )


@pytest.mark.asyncio
async def test_autologin_import_rejects_oversized_batch_before_connector(async_client, monkeypatch):
    request = _request_mock(monkeypatch)
    response = await async_client.post("/api/autologin/import", json={"text": "x" * (64 * 1024 + 1)})
    assert response.status_code == 422
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_autologin_unconfigured_returns_explicit_503(async_client, monkeypatch):
    monkeypatch.setattr(AutologinClient, "from_settings", classmethod(lambda cls: cls(None, None)))
    response = await async_client.get("/api/autologin")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "autologin_not_configured"


@pytest.mark.asyncio
async def test_autologin_phone_replacement_does_not_default_country(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"ok": True})
    response = await async_client.post(
        "/api/autologin/7/phone?replacement=true",
        json={"phone": "+26771234567"},
    )
    assert response.status_code == 200, response.text
    request.assert_awaited_once_with(
        "POST",
        "/accounts/7/phone_replace",
        payload={"phone": "+26771234567"},
    )


@pytest.mark.asyncio
async def test_autologin_mutation_requires_write_access(async_client, app_instance, monkeypatch):
    from app.core.auth.dependencies import require_dashboard_write_access
    from app.core.exceptions import DashboardPermissionError

    request = _request_mock(monkeypatch)

    async def _deny():
        raise DashboardPermissionError("Read-only", code="read_only_access")

    app_instance.dependency_overrides[require_dashboard_write_access] = _deny
    try:
        response = await async_client.post("/api/autologin/7/retry")
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert response.status_code == 403
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_autologin_sms_settings_never_expose_existing_key(async_client, monkeypatch):
    request = _request_mock(
        monkeypatch,
        {
            "provider": "onlinesim",
            "onlinesim_key_set": True,
            "onlinesim_country": "27",
            "yescaptcha_key_set": True,
            "links": {"free": 4, "used": 2, "in_use": 0},
        },
    )
    response = await async_client.put(
        "/api/autologin/settings",
        json={
            "provider": "onlinesim",
            "onlinesimKey": "new-secret-key",
            "onlinesimCountry": "267",
            "yescaptchaKey": "new-captcha-secret",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["onlinesimKeySet"] is True
    assert response.json()["yescaptchaKeySet"] is True
    assert "new-secret-key" not in response.text
    assert "new-captcha-secret" not in response.text
    request.assert_awaited_once_with(
        "PUT",
        "/sms/settings",
        payload={
            "provider": "onlinesim",
            "onlinesim_key": "new-secret-key",
            "onlinesim_country": "267",
            "yescaptcha_key": "new-captcha-secret",
        },
    )


@pytest.mark.asyncio
async def test_autologin_sms_control_forwards_operator_command(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"accepted": True, "id": "command-1", "n": 7, "action": "next_link"})
    response = await async_client.post("/api/autologin/7/sms-control", json={"action": "next_link"})
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] is True
    request.assert_awaited_once_with("POST", "/sms/control", payload={"n": 7, "action": "next_link"})


@pytest.mark.asyncio
async def test_autologin_import_adds_dedicated_sms_links(async_client, monkeypatch):
    request = _request_mock(monkeypatch)
    request.side_effect = [
        {"created": 0, "queued_login": 0, "errors": [{"line": 1, "reason": "invalid"}]},
        {"added": 2},
    ]
    response = await async_client.post(
        "/api/autologin/import",
        json={
            "text": "invalid",
            "smsLinks": "https://phone.cdkfast.com/cdk/AAA11111\nhttps://phone.cdkfast.com/cdk/BBB22222",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["smsLinksAdded"] == 2
    assert request.await_count == 2
    assert request.await_args_list[0].kwargs["payload"]["onboard_codex_lb"] is True
    assert "sms_links" not in request.await_args_list[0].kwargs["payload"]
    assert request.await_args_list[1].args == ("POST", "/sms/links")


@pytest.mark.asyncio
async def test_autologin_adds_links_without_account_import(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"added": 2, "found": 2})
    response = await async_client.post(
        "/api/autologin/sms-links",
        json={
            "text": "https://phone.cdkfast.com/cdk/AAA11111\nhttps://phone.cdkfast.com/cdk/BBB22222",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"added": 2, "found": 2}
    request.assert_awaited_once_with(
        "POST",
        "/sms/links",
        payload={
            "text": "https://phone.cdkfast.com/cdk/AAA11111\nhttps://phone.cdkfast.com/cdk/BBB22222",
        },
    )


@pytest.mark.asyncio
async def test_autologin_delete_uses_existing_direct_connector(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"deleted": 295})
    response = await async_client.delete("/api/autologin/295")
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    request.assert_awaited_once_with("DELETE", "/accounts/295")


@pytest.mark.asyncio
async def test_autologin_click_forwards_scaled_browser_input(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"ok": True})
    response = await async_client.post(
        "/api/autologin/7/input",
        json={"kind": "click", "x": 213, "y": 336},
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    request.assert_awaited_once_with(
        "POST",
        "/accounts/7/input",
        payload={"input": {"kind": "click", "x": 213, "y": 336}},
    )


@pytest.fixture
def mixed_records(app_instance, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalAutologinStore:
    store = LocalAutologinStore(tmp_path / "mixed", TokenEncryptor(key=Fernet.generate_key()))
    inactive = store.create_account("archived@example.test")
    store.save_credentials(inactive, email="archived@example.test")
    store.enqueue(inactive, now=1000)
    store.save_state(inactive, state="need_sms_code", step="owner", error="private-diagnostic")
    legacy = store.create_account("legacy@example.test")
    grok = store.create_account("active@example.test", provider="grok")
    store.enqueue(grok, now=2000)
    path = store.root / "registry.json"
    registry = json.loads(path.read_text())
    registry["accounts"][str(inactive)]["provider"] = "gemini"
    del registry["accounts"][str(legacy)]["provider"]
    path.write_text(json.dumps(registry))
    client = LocalAutologinClient(store, LocalAutologinSupervisor(store))
    monkeypatch.setitem(app_instance.dependency_overrides, AutologinClient.from_settings, lambda: client)
    return store


async def test_mixed_registry_only_lists_supported_records_and_visible_positions(async_client, mixed_records) -> None:
    response = await async_client.get("/api/autologin")
    assert response.status_code == 200
    records = response.json()["accounts"]
    assert [(row["n"], row["provider"]) for row in records] == [(2, "openai"), (3, "grok")]
    assert records[1]["queue"] == {"pos": 1, "total": 1}
    assert "archived" not in response.text and "private-diagnostic" not in response.text
    assert mixed_records.get_account(1)["provider"] == "gemini"
    assert mixed_records.queue_position(1) is None


async def test_inactive_unreadable_profile_is_skipped_during_unrelated_import(async_client, mixed_records) -> None:
    archived = mixed_records.root / "credentials" / "acc1.enc"
    archived.write_bytes(b"not-readable-by-this-build")
    before = archived.read_bytes()
    response = await async_client.post(
        "/api/autologin/import", json={"provider": "grok", "text": "new@example.test;test-value"}
    )
    assert response.status_code == 200
    assert response.json()["created"] == 1
    assert response.json()["queue"] == {"length": 2}
    assert archived.read_bytes() == before
    assert mixed_records.get_account(1)["provider"] == "gemini"
    assert [item["n"] for item in json.loads((mixed_records.root / "queue.json").read_text())["items"]] == [1, 3, 4]


async def test_inactive_autologin_actions_fail_before_mutation(async_client, mixed_records) -> None:
    def snapshot() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in mixed_records.root.rglob("*") if p.is_file()}

    before = snapshot()
    for method, suffix, body in [
        ("POST", "/cancel", None),
        ("POST", "/retry", None),
        ("GET", "/screen", None),
        ("POST", "/sms-control", {"action": "retry"}),
        ("POST", "/sms", {"code": "000000"}),
        ("DELETE", "", None),
    ]:
        response = await async_client.request(method, f"/api/autologin/1{suffix}", json=body)
        assert response.status_code == 404, (method, suffix, response.status_code)
        assert response.json()["error"]["code"] == "autologin_not_found"
    assert before == snapshot()


@pytest.mark.parametrize("existing, owner", [("archived", "gemini"), ("legacy", "openai")])
async def test_provider_conflict_rejects_all_lines_before_writing(async_client, mixed_records, existing, owner) -> None:
    before = mixed_records.list_accounts()
    queue = (mixed_records.root / "queue.json").read_bytes()
    response = await async_client.post(
        "/api/autologin/import",
        json={
            "provider": "grok",
            "text": f"unrelated@example.test;test-value\n{existing}@example.test;test-value",
            "smsLinks": "https://phone.cdkfast.com/cdk/TestValue123",
        },
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "autologin_conflict"
    assert owner in error["message"] and "grok" in error["message"]
    assert "test-value" not in response.text and "@example.test" not in response.text
    assert mixed_records.list_accounts() == before
    assert (mixed_records.root / "queue.json").read_bytes() == queue
    assert mixed_records.sms_link_counts()["total"] == 0


async def test_email_wait_without_screen_has_same_activity_as_pool(async_client, app_instance, tmp_path, monkeypatch):
    from app.core.config.settings import get_settings
    from app.db.models import AccountStatus
    from app.db.session import SessionLocal
    from tests.integration.test_dashboard_overview import _make_account
    from tests.snapshot_helpers import prepare_read_snapshot

    store = LocalAutologinStore(tmp_path / "email-wait", TokenEncryptor(key=Fernet.generate_key()))
    client = LocalAutologinClient(store)
    monkeypatch.setitem(app_instance.dependency_overrides, AutologinClient.from_settings, lambda: client)
    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    async with SessionLocal() as session:
        session.add(_make_account("current", "current@example.org", status=AccountStatus.REAUTH_REQUIRED))
        await session.commit()
    n = store.create_account("current")
    store.set_account_email(n, "current@example.org")
    store.save_state(n, state="need_help", step="email_code")
    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200
    pool = response.json()["summary"]["pool"]
    assert pool["autologinRunningAccounts"] == pool["autologinEmailCodeAccounts"] == 1
    assert pool["autologinAttentionAccounts"] == pool["autologinStoppedAccounts"] == 0
    assert pool["autologinStoppedReasons"] == {}
    response = await async_client.get("/api/autologin")
    assert response.status_code == 200
    (row,) = response.json()["accounts"]
    assert row["emailRecoveryAccountId"] == "current"
    assert row["auto"]["window"] is False
    assert row["auto"]["attemptActive"] is True
    assert row["poolStatus"] == "reauth_required"
    assert "stopReason" not in row

    store.save_state(n, state="parked", step="email_code")
    (held,) = (await async_client.get("/api/autologin")).json()["accounts"]
    assert held["auto"]["attemptActive"] is False
    assert held["auto"]["halt"] is True
    assert held["emailRecoveryAccountId"] == "current"
    assert held["stopReason"] == "email_code"
    assert not store.queue_items()


async def test_stopped_reasons_follow_planner_and_preserve_history(async_client, app_instance, tmp_path, monkeypatch):
    from app.core.config.settings import get_settings
    from app.db.models import AccountStatus
    from app.db.session import SessionLocal
    from tests.integration.test_dashboard_overview import _make_account
    from tests.snapshot_helpers import prepare_read_snapshot

    store = LocalAutologinStore(tmp_path / "stops", TokenEncryptor(key=Fernet.generate_key()))
    client = LocalAutologinClient(store)
    monkeypatch.setitem(app_instance.dependency_overrides, AutologinClient.from_settings, lambda: client)
    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    cases = {
        "email": dict(state="parked", step="email_code"),
        "blocked": dict(state="failed", step="account_blocked", failures=3, halt=True),
        "legacy": dict(state="idle", halt=True, failures=0),
        "unknown": dict(state="failed", step="private-step", error="private-error", halt=True),
        "limit": dict(state="failed", failures=3, error="private-error"),
        "live": dict(state="need_help", step="email_code", halt=True, failures=3),
        "history": dict(state="failed", step="account_blocked", halt=True),
        "ambiguous": dict(state="parked", step="email_code"),
    }
    async with SessionLocal() as session:
        for name in cases:
            status = AccountStatus.ACTIVE if name == "history" else AccountStatus.REAUTH_REQUIRED
            session.add(_make_account(name, f"{name}@example.org", status=status))
        await session.commit()
    for name in [*cases, "ambiguous"]:
        n = store.create_account(name)
        store.set_account_email(n, f"{name}@example.org")
        store.save_state(n, **cases[name])
        if name == "history":
            store.mark_onboarding(n, "done", account_id=name)

    response = await async_client.get("/api/autologin")
    assert response.status_code == 200
    rows = response.json()["accounts"]
    assert [row.get("stopReason") for row in rows] == [
        "email_code",
        "account_blocked",
        "no_reason",
        "other_error",
        "retry_limit",
        None,
        "account_blocked",
        "email_code",
        "email_code",
    ]
    assert rows[6]["poolStatus"] == "active"
    assert rows[6]["state"] == "active"
    assert all("poolStatus" not in row for row in rows[-2:])
    await prepare_read_snapshot("/api/dashboard/overview")
    overview = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert overview.status_code == 200
    pool = overview.json()["summary"]["pool"]
    assert pool["autologinPendingAccounts"] == 1
    assert pool["autologinStoppedAccounts"] == 6
    assert "private-" not in json.dumps(pool)
    assert pool["autologinStoppedReasons"] == {
        "email_code": 1,
        "account_blocked": 1,
        "no_reason": 1,
        "other_error": 1,
        "retry_limit": 1,
        "ambiguous_identity": 1,
    }


async def test_email_recovery_targets_only_current_unambiguous_pool_accounts(
    async_client, app_instance, tmp_path, monkeypatch
) -> None:
    from app.db.models import AccountStatus
    from app.db.session import SessionLocal
    from tests.integration.test_dashboard_overview import _make_account

    store = LocalAutologinStore(tmp_path / "email-group", TokenEncryptor(key=Fernet.generate_key()))
    client = LocalAutologinClient(store)
    monkeypatch.setitem(app_instance.dependency_overrides, AutologinClient.from_settings, lambda: client)
    accounts = [
        _make_account("first", "first@example.org", status=AccountStatus.REAUTH_REQUIRED),
        _make_account("second", "second@example.org", status=AccountStatus.REAUTH_REQUIRED),
        _make_account("working", "working@example.org"),
        _make_account("same", "duplicate@example.org", status=AccountStatus.REAUTH_REQUIRED),
        _make_account("duplicate", "duplicate@example.org"),
        _make_account("limited", "limited@example.org", status=AccountStatus.RATE_LIMITED),
        _make_account("unknown", "unknown@example.org", status=AccountStatus.REAUTH_REQUIRED),
    ]
    async with SessionLocal() as session:
        session.add_all(accounts)
        await session.commit()
    for i, name in enumerate(("first", "second", "working", "duplicate", "limited", "unknown", "outside", "first")):
        address = name + "@example.org"
        n = store.create_account(address, provider="grok" if i == 7 else "openai")
        store.set_account_email(n, address.upper())
        store.save_state(n, state="parked", step="owner_wait" if name == "unknown" else "email_code", halt=True)
        if name in {"second", "limited"}:
            store.mark_onboarding(n, "done", account_id=name)
    response = await async_client.get("/api/autologin")
    assert response.status_code == 200
    result = response.json()
    assert result["poolReauthCount"] == 4
    assert [row.get("poolStatus") for row in result["accounts"]] == [
        "reauth_required",
        "reauth_required",
        "active",
        None,
        "rate_limited",
        "reauth_required",
        None,
        None,
    ]
    assert result["accounts"][5]["stopReason"] == "owner_wait"
    assert result["accounts"][4]["stopReason"] == "email_code"
    assert not any(row.get("emailRecoveryAccountId") for row in result["accounts"] if row["provider"] != "openai")
    assert [row.get("emailRecoveryAccountId") for row in result["accounts"]] == [
        "first",
        "second",
        None,
        None,
        None,
        None,
        None,
        None,
    ]
    assert not store.queue_items() and not store.current_attempt()
    from app.core.config.settings import get_settings
    from tests.snapshot_helpers import prepare_read_snapshot

    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    await prepare_read_snapshot("/api/dashboard/overview")
    overview = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert overview.status_code == 200
    pool = overview.json()["summary"]["pool"]
    assert pool["reauthRequiredAccounts"] == result["poolReauthCount"]
    assert pool["autologinEmailCodeAccounts"] == 2
    assert pool["autologinAttentionAccounts"] == 8
    assert pool["autologinAttentionActiveRecords"] == pool["autologinAttentionLimitedRecords"] == 1
    assert pool["autologinAttentionReauthRecords"] == 3
    assert pool["autologinStoppedAccounts"] == 4
    assert pool["autologinStoppedReasons"] == {"email_code": 3, "owner_wait": 1}
    async with SessionLocal() as session:
        from app.db.models import Account

        first = await session.get(Account, "first")
        assert first is not None and first.status == AccountStatus.REAUTH_REQUIRED
        first.status = AccountStatus.ACTIVE
        await session.commit()
    assert (await async_client.delete("/api/accounts/second")).status_code == 200
    after = (await async_client.get("/api/autologin")).json()
    assert after["poolReauthCount"] == 2
    assert all(not row.get("emailRecoveryAccountId") for row in after["accounts"])
    assert len(after["accounts"]) == 8


@pytest.mark.asyncio
async def test_internal_autologin_api_import_list_delete(async_client, app_instance, tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    factory = _BrowserFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    client = LocalAutologinClient(store, supervisor)
    app_instance.dependency_overrides[AutologinClient.from_settings] = lambda: client

    imported = await async_client.post(
        "/api/autologin/import",
        json={"text": "internal@example.org:test-password:JBSWY3DPEHPK3PXP"},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["created"] == 1
    assert "test-password" not in imported.text
    assert "JBSWY3DPEHPK3PXP" not in imported.text

    listed = await async_client.get("/api/autologin")
    assert listed.status_code == 200, listed.text
    assert listed.json()["accounts"][0]["email"] == "internal@example.org"
    assert listed.json()["accounts"][0]["queue"] == {"pos": 1, "total": 1}

    started = await async_client.post("/api/autologin/1/retry")
    assert started.status_code == 200, started.text
    await asyncio.wait_for(factory.started.wait(), timeout=1)
    screen = await async_client.get("/api/autologin/1/screen?w=960")
    assert screen.status_code == 200, screen.text
    assert screen.json()["screenW"] == 1280
    clicked = await async_client.post("/api/autologin/1/input", json={"kind": "click", "x": 213, "y": 336})
    assert clicked.status_code == 200, clicked.text
    assert factory.browser.clicks == [(213, 336)]
    assert (await async_client.post("/api/autologin/1/reload")).status_code == 200
    assert (await async_client.post("/api/autologin/1/back")).status_code == 200

    store.save_state(1, state="need_phone", step="phone")
    phone = await async_client.post("/api/autologin/1/phone", json={"phone": "+267 71 234 567"})
    assert phone.status_code == 200, phone.text
    assert phone.json()["country"]["iso"] == "BW"
    store.save_state(1, state="need_sms_code", step="sms_code")
    sms = await async_client.post("/api/autologin/1/sms", json={"code": "123456"})
    assert sms.status_code == 200, sms.text
    inbox_raw = (store.root / "inbox" / "acc1.enc").read_bytes()
    assert b"+26771234567" not in inbox_raw
    assert b"123456" not in inbox_raw

    links = await async_client.post(
        "/api/autologin/sms-links",
        json={"text": "https://phone.cdkfast.com/cdk/AAA11111\nhttps://phone.cdkfast.com/cdk/BBB22222"},
    )
    assert links.status_code == 200, links.text
    assert links.json() == {"added": 2, "found": 2}
    settings = await async_client.put(
        "/api/autologin/settings",
        json={"provider": "onlinesim", "onlinesimKey": "test-api-key", "onlinesimCountry": "267"},
    )
    assert settings.status_code == 200, settings.text
    assert settings.json()["onlinesimKeySet"] is True
    assert "test-api-key" not in settings.text
    conflict = await async_client.post("/api/autologin/1/sms-control", json={"action": "next_link"})
    assert conflict.status_code == 409

    deleted = await async_client.delete("/api/autologin/1")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"ok": True}
    assert factory.browser.closed is True
    assert store.get_account(1) is None

    empty = await async_client.get("/api/autologin")
    assert empty.json() == {"accounts": []}
    app_instance.dependency_overrides.pop(AutologinClient.from_settings, None)
    await supervisor.close()
