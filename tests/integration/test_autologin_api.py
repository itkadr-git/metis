from __future__ import annotations

import asyncio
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
            "provider": "openai",
            "text": "user@example.com::password##JBSWY3DPEHPK3PXP",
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
async def test_autologin_import_forwards_copilot_provider(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"created": 1, "queued_login": 1})

    response = await async_client.post(
        "/api/autologin/import",
        json={"provider": "github_copilot", "text": "user@example.com:password"},
    )

    assert response.status_code == 200, response.text
    assert request.await_args is not None
    assert request.await_args.kwargs["payload"]["provider"] == "github_copilot"


@pytest.mark.asyncio
async def test_autologin_import_rejects_unknown_provider_before_connector(async_client, monkeypatch):
    request = _request_mock(monkeypatch)

    response = await async_client.post(
        "/api/autologin/import",
        json={"provider": "unknown", "text": "user@example.com:password"},
    )

    assert response.status_code == 422
    request.assert_not_awaited()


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
            "links": {"free": 4, "used": 2, "in_use": 0},
        },
    )
    response = await async_client.put(
        "/api/autologin/settings",
        json={
            "provider": "onlinesim",
            "onlinesimKey": "new-secret-key",
            "onlinesimCountry": "267",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["onlinesimKeySet"] is True
    assert "new-secret-key" not in response.text
    request.assert_awaited_once_with(
        "PUT",
        "/sms/settings",
        payload={
            "provider": "onlinesim",
            "onlinesim_key": "new-secret-key",
            "onlinesim_country": "267",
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
async def test_autologin_import_forwards_cursor_provider(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"created": 1, "queued_login": 1})
    response = await async_client.post(
        "/api/autologin/import",
        json={"provider": "cursor", "text": "user@example.com:password"},
    )
    assert response.status_code == 200
    assert request.await_args is not None
    assert request.await_args.kwargs["payload"]["provider"] == "cursor"


@pytest.mark.asyncio
async def test_autologin_import_forwards_gemini_provider(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"created": 1, "queued_login": 1})
    response = await async_client.post(
        "/api/autologin/import",
        json={"provider": "gemini", "text": "user@example.com:password"},
    )
    assert response.status_code == 200
    assert request.await_args is not None
    assert request.await_args.kwargs["payload"]["provider"] == "gemini"


@pytest.mark.asyncio
async def test_autologin_import_forwards_antigravity_provider(async_client, monkeypatch):
    request = _request_mock(monkeypatch, {"created": 1, "queued_login": 1})
    response = await async_client.post(
        "/api/autologin/import",
        json={"provider": "antigravity", "text": "user@example.com:password"},
    )
    assert response.status_code == 200
    assert request.await_args is not None
    assert request.await_args.kwargs["payload"]["provider"] == "antigravity"
