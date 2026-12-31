from __future__ import annotations

import re
from typing import Any

from app.modules.accounts.service import AccountsService
from app.modules.autologin.local.countries import parse_phone
from app.modules.autologin.local.importer import LocalAutologinImporter
from app.modules.autologin.local.onboarding import LocalAutologinOnboarding
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore, requires_manual_resume
from app.modules.autologin.local.supervisor import (
    BrowserControlError,
    BrowserWindowNotFound,
    LocalAutologinSupervisor,
    get_local_autologin_supervisor,
)
from app.modules.autologin.relogin import (
    AutologinIdentity,
    MetisAccountView,
    email_recovery_target,
    linked_pool_accounts,
    stop_reason,
)
from app.modules.autologin.service import AutologinClient, AutologinUpstreamError

_ACTIVE_STATES = frozenset({"running", "need_phone", "need_sms_code", "need_help", "waiting_owner"})
_STATE_RU = {
    "running": "входит автоматически",
    "need_phone": "нужен номер телефона",
    "need_sms_code": "нужен код из SMS",
    "need_help": "нужна помощь — сделайте шаг в окне браузера",
    "waiting_owner": "ждёт вас — окно браузера ещё открыто",
    "parked": "вход приостановлен — нажмите «Продолжить вход»",
}


class LocalAutologinClient(AutologinClient):
    def __init__(self, store: LocalAutologinStore, supervisor: LocalAutologinSupervisor | None = None) -> None:
        super().__init__(None, None)
        self._store = store
        self._supervisor = supervisor
        self._importer = LocalAutologinImporter(store)

    @classmethod
    def from_settings(cls) -> LocalAutologinClient:
        supervisor = get_local_autologin_supervisor()
        return cls(supervisor.store, supervisor=supervisor)

    async def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        query: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        try:
            if method == "GET" and path == "/accounts":
                return {
                    "accounts": [
                        self._view(account)
                        for account in self._store.list_accounts()
                        if self._store.supported_provider(account) is not None
                    ]
                }
            if method == "POST" and path == "/accounts/import":
                data = payload or {}
                return self._importer.import_batch(
                    str(data["text"]),
                    record_separator=data.get("record_separator"),
                    email_password_separator=data.get("email_password_separator"),
                    password_totp_separator=data.get("password_totp_separator"),
                    keep_profiles=bool(data.get("keep_profiles")),
                    provider=str(data.get("provider") or "openai"),
                )
            record_path = re.match(r"/accounts/(\d+)/", path)
            if record_path:
                self._require_supported(int(record_path.group(1)))
            input_action = re.fullmatch(r"/accounts/(\d+)/(phone|phone_replace|phone_clear|sms_code)", path)
            if method == "POST" and input_action is not None:
                n = int(input_action.group(1))
                operation = input_action.group(2)
                state = self._store.load_state(n)
                current = state.get("state")
                if operation == "phone" and current != "need_phone":
                    raise LocalAutologinConflictError("Сейчас это поле не запрашивается")
                if operation == "phone_replace" and current not in {"need_phone", "need_sms_code"}:
                    raise LocalAutologinConflictError("Сейчас шаг телефона не идёт")
                if operation == "sms_code" and current != "need_sms_code":
                    raise LocalAutologinConflictError("Сейчас это поле не запрашивается")
                if operation in {"phone", "phone_replace"}:
                    info = parse_phone(str((payload or {})["phone"]), (payload or {}).get("country"))
                    self._store.put_inbox(n, operation, info["e164"])
                    self._store.put_inbox(n, "country", info["iso"])
                    return {
                        "ok": True,
                        "country": {"iso": info["iso"], "name_ru": info["name_ru"], "dial": info["dial"]},
                    }
                if operation == "sms_code":
                    self._store.put_inbox(n, operation, str((payload or {})["code"]))
                    return {"ok": True}
                if self._supervisor is None:
                    raise LocalAutologinConflictError("Internal browser worker is not available")
                if current not in {"need_phone", "need_sms_code"}:
                    raise LocalAutologinConflictError("Сейчас шаг телефона не идёт")
                await self._supervisor.clear_phone(n)
                return {"ok": True}
            action = re.fullmatch(r"/accounts/(\d+)/(autologin/cancel|autologin|screen|input|reload|back)", path)
            if action is not None and self._supervisor is not None:
                n = int(action.group(1))
                operation = action.group(2)
                if method == "POST" and operation == "autologin":
                    await self._supervisor.start(n)
                    return self._account_view(n)
                if method == "POST" and operation == "autologin/cancel":
                    await self._supervisor.cancel(n)
                    return self._account_view(n)
                if method == "GET" and operation == "screen":
                    return await self._supervisor.screen(n, (query or {}).get("w", 960))
                if method == "POST" and operation == "input":
                    data = (payload or {}).get("input") or {}
                    if data.get("kind") != "click":
                        raise ValueError("Unsupported browser input")
                    await self._supervisor.click(n, int(data["x"]), int(data["y"]))
                    return {"ok": True}
                if method == "POST" and operation == "reload":
                    await self._supervisor.reload(n)
                    return {"ok": True}
                if method == "POST" and operation == "back":
                    await self._supervisor.back(n)
                    return {"ok": True}
            if method == "POST" and path == "/sms/links":
                return self._store.add_sms_links(str((payload or {})["text"]))
            if method == "GET" and path == "/sms/settings":
                return self._store.sms_settings_view()
            if method == "PUT" and path == "/sms/settings":
                data = payload or {}
                return self._store.update_sms_settings(
                    provider=data.get("provider"),
                    onlinesim_key=data.get("onlinesim_key"),
                    onlinesim_country=data.get("onlinesim_country"),
                    yescaptcha_key=data.get("yescaptcha_key"),
                )
            if method == "POST" and path == "/sms/control":
                data = payload or {}
                return self._store.request_sms_control(int(data["n"]), str(data["action"]))
        except BrowserWindowNotFound as exc:
            raise AutologinUpstreamError(404, "Browser window not available") from exc
        except BrowserControlError as exc:
            raise AutologinUpstreamError(503, str(exc)) from exc
        except LookupError as exc:
            raise AutologinUpstreamError(404, "Autologin account not found") from exc
        except LocalAutologinConflictError as exc:
            raise AutologinUpstreamError(409, str(exc)) from exc
        except ValueError as exc:
            raise AutologinUpstreamError(400, str(exc)[:300]) from exc
        raise AutologinUpstreamError(409, "Internal browser or SMS worker is not available")

    def attach_pool_recovery(self, rows: list[dict[str, Any]], accounts: list[MetisAccountView]) -> None:
        identities = [
            AutologinIdentity(
                row["n"], row.get("email"), (self._store.view_onboarding(row["n"]) or {}).get("account_id")
            )
            for row in rows
            if row["provider"] == "openai"
        ]
        links = linked_pool_accounts(accounts, identities)
        for row in rows:
            auto = row["auto"]
            account = links.get(row["n"])
            if account is not None:
                row["pool_status"] = account.status.value
            row["email_recovery_account_id"] = email_recovery_target(account, auto["state"], auto["step"])
            if not auto["attempt_active"] and (
                auto["halt"] or auto["failures"] or auto["error"] or auto["state"] in {"failed", "rate_limited"}
            ):
                row["stop_reason"] = stop_reason(auto["state"], auto["step"], auto["failures"], bool(auto["error"]))

    def _require_supported(self, n: int) -> None:
        if self._store.supported_provider(self._store.get_account(n)) is None:
            raise AutologinUpstreamError(404, "Autologin account not found")

    async def delete(self, n: int, accounts: AccountsService) -> dict[str, Any]:
        self._require_supported(n)
        if self._supervisor is not None:
            try:
                await self._supervisor.cancel(n)
            except BrowserControlError as exc:
                raise AutologinUpstreamError(503, str(exc)) from exc
        await LocalAutologinOnboarding(self._store, accounts).remove(n)
        return {"deleted": n}

    def _account_view(self, n: int) -> dict[str, Any]:
        account = self._store.get_account(n)
        if account is None:
            raise LookupError("Autologin account not found")
        return self._view(account)

    def _view(self, account: dict[str, Any]) -> dict[str, Any]:
        n = int(account["n"])
        state = self._store.load_state(n)
        auto_state = str(state.get("state") or "idle")
        active = self._store.is_active(n)
        onboarding = self._store.view_onboarding(n) or {}
        error = _bounded_error(state.get("error"))
        result: dict[str, Any] = {
            "n": n,
            "label": account["label"],
            "provider": self._store.account_provider(n),
            "email": account.get("email"),
            "state": "active" if onboarding.get("state") == "done" else "not_logged_in",
            "state_ru": "работает" if onboarding.get("state") == "done" else "вход не выполнен",
            "error": error if auto_state == "failed" else None,
            "verification_url": state.get("verification_url"),
            "user_code": state.get("user_code"),
            "expires_at": state.get("expires_at"),
            "auto": {
                "state": auto_state,
                "step": state.get("step"),
                "failures": int(state.get("failures", 0)),
                "halt": bool(state.get("halt"))
                or (not active and requires_manual_resume(auto_state, state.get("step"))),
                "last_attempt": state.get("last_attempt"),
                "attempt_active": active,
                "window": (
                    auto_state in _ACTIVE_STATES
                    and active
                    and self._supervisor is not None
                    and self._supervisor.has_browser(n)
                ),
                "error": error,
            },
        }
        queue = self._store.queue_position(n)
        if queue is not None:
            result["queue"] = {"pos": queue[0], "total": queue[1]}
        if active:
            public_state = "auto_login" if auto_state == "running" else auto_state
            result.update(state=public_state, state_ru=_STATE_RU[auto_state], error=None)
        elif auto_state == "parked" and result["state"] == "not_logged_in":
            result.update(state="parked", state_ru=_STATE_RU["parked"])
        return result


def _bounded_error(value: object) -> str | None:
    return value[:300] if isinstance(value, str) else None
