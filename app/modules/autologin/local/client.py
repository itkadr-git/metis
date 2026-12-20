from __future__ import annotations

from typing import Any

from app.modules.accounts.service import AccountsService
from app.modules.autologin.local.importer import LocalAutologinImporter
from app.modules.autologin.local.onboarding import LocalAutologinOnboarding
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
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
    def __init__(self, store: LocalAutologinStore) -> None:
        super().__init__(None, None)
        self._store = store
        self._importer = LocalAutologinImporter(store)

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
                return {"accounts": [self._view(account) for account in self._store.list_accounts()]}
            if method == "POST" and path == "/accounts/import":
                data = payload or {}
                return self._importer.import_batch(
                    str(data["text"]),
                    record_separator=data.get("record_separator"),
                    email_password_separator=data.get("email_password_separator"),
                    password_totp_separator=data.get("password_totp_separator"),
                    keep_profiles=bool(data.get("keep_profiles")),
                )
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
                )
            if method == "POST" and path == "/sms/control":
                data = payload or {}
                return self._store.request_sms_control(int(data["n"]), str(data["action"]))
        except LookupError as exc:
            raise AutologinUpstreamError(404, "Autologin account not found") from exc
        except LocalAutologinConflictError as exc:
            raise AutologinUpstreamError(409, str(exc)) from exc
        except ValueError as exc:
            raise AutologinUpstreamError(400, str(exc)[:300]) from exc
        raise AutologinUpstreamError(409, "Internal browser or SMS worker is not available")

    async def delete(self, n: int, accounts: AccountsService) -> dict[str, Any]:
        if self._store.get_account(n) is None:
            raise AutologinUpstreamError(404, "Autologin account not found")
        await LocalAutologinOnboarding(self._store, accounts).remove(n)
        return {"deleted": n}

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
            "email": account.get("email"),
            "state": "active" if onboarding.get("state") == "done" else "not_logged_in",
            "state_ru": "работает" if onboarding.get("state") == "done" else "вход не выполнен",
            "error": error if auto_state == "failed" else None,
            "auto": {
                "state": auto_state,
                "step": state.get("step"),
                "failures": int(state.get("failures", 0)),
                "halt": bool(state.get("halt")),
                "last_attempt": state.get("last_attempt"),
                "window": auto_state in _ACTIVE_STATES and active,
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
