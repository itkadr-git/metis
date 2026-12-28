from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.modules.account_providers.descriptors import ProviderKey
from app.modules.autologin.local.import_parser import ImportRecord, find_account, parse
from app.modules.autologin.local.store import (
    LOCAL_PROVIDERS,
    LocalAutologinConflictError,
    LocalAutologinStore,
    requires_manual_resume,
)

_WORKING_STATES = frozenset({"active", "rate_limited"})
_MAX_FAILURES = 3


def _check_provider(provider: str) -> None:
    if provider not in LOCAL_PROVIDERS:
        raise ValueError("Неизвестный провайдер записи autologin")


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
        _check_provider(provider)
        records, errors = parse(
            text=text,
            record_separator=record_separator,
            email_password_separator=email_password_separator,
            password_totp_separator=password_totp_separator,
            provider=provider,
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
        _check_provider(provider)
        result: dict[str, Any] = {
            "linked_active": 0,
            "queued_login": 0,
            "created": 0,
            "errors": [],
            "skipped": [],
            "items": [],
        }
        registry = {account["n"]: account for account in self._store.list_accounts()}
        accounts = [(n, account["label"]) for n, account in registry.items()]
        matches: list[tuple[ImportRecord, int | None]] = []
        for record in records:
            n = find_account(
                record["email"],
                accounts,
                lambda key: registry[key].get("email") or registry[key]["label"],
                lambda key: self._credentials_email(key) if self._store.supported_provider(registry[key]) else None,
            )
            if n is not None and self._store.supported_provider(registry[n]) != provider:
                owner = registry[n].get("provider", "openai")
                if not isinstance(owner, str) or (owner not in LOCAL_PROVIDERS and owner not in ProviderKey):
                    owner = "неизвестный"
                raise LocalAutologinConflictError(
                    f"Строка {record['line']}: запись #{n} принадлежит провайдеру {owner}; "
                    f"импорт для {provider} отклонён"
                )
            matches.append((record, n))
        for record, n in matches:
            self._import_record(record, n, result, keep_profiles=keep_profiles, provider=provider)
        return result

    def _import_record(
        self,
        record: ImportRecord,
        n: int | None,
        result: dict[str, Any],
        *,
        keep_profiles: bool,
        provider: str,
    ) -> None:
        credentials = {
            "email": record["email"],
            "password": record["password"],
            "totp_secret": record["totp_secret"],
        }
        if n is None:
            n = self._store.create_account(record["email"], provider=provider)
            self._store.set_account_email(n, record["email"])
            self._save_credentials(n, credentials, rearm=True)
            self._prepare_login(n, keep_profiles=keep_profiles)
            result["created"] += 1
            result["queued_login"] += 1
            result["items"].append({"line": record["line"], "n": n, "result": "created"})
            return
        if self._store.account_provider(n) != provider:
            raise LocalAutologinConflictError("Провайдер записи изменился. Повторите проверку импорта.")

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
        blocked = (
            requires_manual_resume(state.get("state"), state.get("step"))
            or state.get("halt")
            or state.get("failures", 0) >= _MAX_FAILURES
        )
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

    def _prepare_login(self, n: int, *, keep_profiles: bool) -> None:
        if keep_profiles:
            self._store.keep_profile(n)
        self._store.request_onboarding(n)
        self._store.enqueue(n)

    def _save_credentials(self, n: int, credentials: dict[str, str], *, rearm: bool) -> None:
        # An empty optional secret means "not used" and is dropped instead of
        # failing the save (the OpenAI format always carries a secret, so its
        # behavior is unchanged).
        fields = {key: value for key, value in credentials.items() if value != "" or key != "totp_secret"}
        self._store.save_credentials(n, **fields)
        if rearm:
            self._store.rearm_after_import(n)

    def _credentials_email(self, n: int) -> str | None:
        return self._store.load_credentials(n).get("email")

    def _account_state(self, n: int) -> str:
        onboarding = self._store.view_onboarding(n)
        if onboarding and onboarding.get("state") == "done":
            return "active"
        return "not_logged_in"
