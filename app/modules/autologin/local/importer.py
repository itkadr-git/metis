from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.modules.autologin.local.import_parser import ImportRecord, find_account, parse
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

_WORKING_STATES = frozenset({"active", "rate_limited"})
_MAX_FAILURES = 3


class LocalAutologinImporter:
    def __init__(self, store: LocalAutologinStore) -> None:
        self._store = store

    def import_batch(
        self,
        text: str,
        *,
        record_separator: str | None = None,
        email_password_separator: str | None = None,
        password_totp_separator: str | None = None,
        keep_profiles: bool = False,
        provider: str = "openai",
    ) -> dict[str, Any]:
        records, errors = parse(
            text=text,
            record_separator=record_separator,
            email_password_separator=email_password_separator,
            password_totp_separator=password_totp_separator,
            require_totp=provider == "openai",
        )
        result = self.import_records(records, keep_profiles=keep_profiles, provider=provider)
        result["errors"] = errors + result["errors"]
        result["queue"] = {"length": len(self._store.queue_items())}
        return result

    def import_records(
        self,
        records: Sequence[ImportRecord],
        *,
        keep_profiles: bool = False,
        provider: str = "openai",
    ) -> dict[str, Any]:
        if provider not in {"openai", "github_copilot", "grok", "cursor", "gemini", "antigravity"}:
            raise ValueError("Unknown autologin record provider")
        for record in records:
            n = self._find_account(record)
            if n is not None and self._store.account_provider(n) != provider:
                raise LocalAutologinConflictError(
                    f"Учётка из строки {record['line']} уже принадлежит другому провайдеру "
                    f"{self._store.account_provider(n)}; импорт для {provider} отклонён"
                )
        result: dict[str, Any] = {
            "linked_active": 0,
            "queued_login": 0,
            "created": 0,
            "errors": [],
            "skipped": [],
            "items": [],
        }
        for record in records:
            self._import_record(record, result, keep_profiles=keep_profiles, provider=provider)
        return result

    def _import_record(
        self,
        record: ImportRecord,
        result: dict[str, Any],
        *,
        keep_profiles: bool,
        provider: str,
    ) -> None:
        n = self._find_account(record)
        credentials = {
            "email": record["email"],
            "password": record["password"],
        }
        if record["totp_secret"]:
            credentials["totp_secret"] = record["totp_secret"]
        if n is None:
            n = self._store.create_account(record["email"], provider=provider)
            self._store.set_account_email(n, record["email"])
            self._save_credentials(n, credentials, rearm=True)
            self._prepare_login(n, keep_profiles=keep_profiles)
            result["created"] += 1
            result["queued_login"] += 1
            result["items"].append({"line": record["line"], "n": n, "result": "created"})
            return

        current = self._store.load_credentials(n)
        changed = any(current.get(key) != value for key, value in credentials.items())
        if changed:
            self._save_credentials(n, credentials, rearm=True)
        if keep_profiles:
            self._store.keep_profile(n)
        self._store.request_onboarding(n)
        if self._account_state(n) in _WORKING_STATES:
            result["linked_active"] += 1
            result["items"].append(
                {
                    "line": record["line"],
                    "n": n,
                    "result": "linked_active",
                    "saved": changed,
                }
            )
            return
        if self._store.is_active(n):
            result["queued_login"] += 1
            result["items"].append({"line": record["line"], "n": n, "result": "login_in_progress"})
            return
        state = self._store.load_state(n)
        blocked = state.get("halt") or state.get("failures", 0) >= _MAX_FAILURES
        if blocked and not changed:
            result["skipped"].append(
                {
                    "line": record["line"],
                    "n": n,
                    "reason": "автовход остановлен после неудач: исправьте данные входа",
                }
            )
            return
        self._store.enqueue(n)
        result["queued_login"] += 1
        result["items"].append(
            {
                "line": record["line"],
                "n": n,
                "result": "queued",
                "saved": changed,
            }
        )

    def _find_account(self, record: ImportRecord) -> int | None:
        accounts = [(account["n"], account["label"]) for account in self._store.list_accounts()]
        return find_account(
            record["email"],
            accounts,
            self._account_email,
            self._credentials_email,
        )

    def _prepare_login(self, n: int, *, keep_profiles: bool) -> None:
        if keep_profiles:
            self._store.keep_profile(n)
        self._store.request_onboarding(n)
        self._store.enqueue(n)

    def _save_credentials(self, n: int, credentials: dict[str, str], *, rearm: bool) -> None:
        self._store.save_credentials(n, **credentials)
        if rearm:
            self._store.save_state(n, failures=0, halt=False)

    def _account_email(self, n: int) -> str | None:
        account = self._store.get_account(n)
        return (account.get("email") or account.get("label")) if account else None

    def _credentials_email(self, n: int) -> str | None:
        return self._store.load_credentials(n).get("email")

    def _account_state(self, n: int) -> str:
        onboarding = self._store.view_onboarding(n)
        if onboarding and onboarding.get("state") == "done":
            return "active"
        return "not_logged_in"
