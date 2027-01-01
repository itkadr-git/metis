from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from cryptography.fernet import InvalidToken

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.totp import normalize_secret, totp

_CREDENTIAL_FIELDS = ("email", "password", "totp_secret", "refresh_token")
_ACTIVE_STATES = frozenset({"running", "need_phone", "need_sms_code", "need_help", "waiting_owner"})
_SMS_PROVIDERS = frozenset({"manual", "cdkfast", "onlinesim"})
_SMS_ACTIONS = frozenset({"refresh", "next_link", "retry"})
_CDK_LINK_RE = re.compile(r"https?://phone\.cdkfast\.com/cdk/([A-Za-z0-9]+)", re.IGNORECASE)
_RETRY_GAP_SECONDS = 30 * 60
_QUEUE_START_GAP_SECONDS = 90
_MAX_FAILURES = 3
_INBOX_KINDS = frozenset({"phone", "phone_replace", "sms_code", "country"})
LOCAL_PROVIDERS = frozenset({"openai", "grok"})
# Required credential fields per record provider. The OpenAI/ChatGPT record
# keeps its original completeness rule (email, password and a TOTP secret);
# a Grok record needs only email and password -- xAI two-factor codes are
# taken from the stored secret when present, or asked from the owner through
# the existing SMS-code inbox when not.
_PROVIDER_REQUIRED_CREDENTIALS = {
    "openai": ("email", "password", "totp_secret"),
    "grok": ("email", "password"),
}
_CREDENTIALS_HINT_RU = {
    "openai": "Данные входа не заданы: укажите почту, пароль и секрет TOTP",
    "grok": "Данные входа не заданы: укажите почту и пароль (секрет TOTP — при использовании 2FA)",
}


def is_email_challenge(state: str | None, step: str | None) -> bool:
    return step == "email_code" and state in {"need_help", "waiting_owner", "parked", "failed"}


def requires_manual_resume(state: str | None, step: str | None) -> bool:
    return state == "parked" or is_email_challenge(state, step)


class LocalAutologinConflictError(Exception):
    pass


class QueueStartDeferred(LocalAutologinConflictError):
    """The start interval blocks the entire queue, not just this record."""


class LocalAutologinStore:
    def __init__(self, root: Path, encryptor: TokenEncryptor) -> None:
        self.root = root
        self._encryptor = encryptor
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    @classmethod
    def from_settings(cls) -> LocalAutologinStore:
        return cls(get_settings().data_dir / "autologin", TokenEncryptor())

    @contextmanager
    def _locked(self) -> Generator[None, None, None]:
        lock_path = self.root / ".lock"
        with lock_path.open("a") as lock_file:
            lock_path.chmod(0o600)
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _path(self, collection: str, n: int, suffix: str = ".json") -> Path:
        return self.root / collection / f"acc{n}{suffix}"

    def _read_json(self, path: Path) -> dict[str, Any]:
        try:
            with path.open(encoding="utf-8") as stream:
                value = json.load(stream)
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Autologin state cannot be read") from exc
        if not isinstance(value, dict):
            raise ValueError("Autologin state is invalid")
        return value

    def _write_json(self, path: Path, value: dict[str, Any]) -> None:
        self._write_bytes(path, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def _write_bytes(self, path: Path, value: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
        temporary = path.with_name(path.name + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)

    def _read_encrypted_json(self, path: Path, label: str) -> dict[str, Any]:
        try:
            encrypted = path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise ValueError(f"{label} cannot be read") from exc
        try:
            value = json.loads(self._encryptor.decrypt(encrypted))
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"{label} cannot be decrypted") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{label} is invalid")
        return value

    def _write_encrypted_json(self, path: Path, value: dict[str, Any]) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        self._write_bytes(path, self._encryptor.encrypt(payload))

    def _registry(self) -> dict[str, Any]:
        registry = self._read_json(self.root / "registry.json")
        registry.setdefault("next_id", 1)
        registry.setdefault("accounts", {})
        return registry

    def list_accounts(self) -> list[dict[str, Any]]:
        accounts = self._registry()["accounts"].values()
        return sorted((dict(account) for account in accounts), key=lambda account: account["n"])

    def get_account(self, n: int) -> dict[str, Any] | None:
        account = self._registry()["accounts"].get(str(n))
        return dict(account) if account else None

    @staticmethod
    def supported_provider(account: dict[str, Any] | None) -> str | None:
        if account is None:
            return None
        provider = account.get("provider", "openai")
        return provider if isinstance(provider, str) and provider in LOCAL_PROVIDERS else None

    def _supported_numbers(self) -> set[int]:
        return {account["n"] for account in self._registry()["accounts"].values() if self.supported_provider(account)}

    def create_account(self, label: str, *, provider: str = "openai") -> int:
        if provider not in LOCAL_PROVIDERS:
            raise ValueError("Unknown autologin record provider")
        cleaned = re.sub(r"[\x00-\x1f\t]", " ", label).strip()[:80]
        if not cleaned:
            raise ValueError("Метка учётной записи не должна быть пустой")
        with self._locked():
            registry = self._registry()
            n = int(registry["next_id"])
            registry["next_id"] = n + 1
            registry["accounts"][str(n)] = {
                "n": n,
                "label": cleaned,
                "provider": provider,
                "created": time.time(),
            }
            self._write_json(self.root / "registry.json", registry)
        return n

    def account_provider(self, n: int) -> str:
        """The record's provider; only legacy records without the key default to ``openai``."""
        account = self.get_account(n)
        if account is None:
            raise LookupError("Autologin account not found")
        provider = self.supported_provider(account)
        if provider is None:
            raise ValueError("Unknown autologin record provider")
        return provider

    def set_account_email(self, n: int, email: str) -> None:
        with self._locked():
            registry = self._registry()
            account = registry["accounts"].get(str(n))
            if account is None:
                raise LookupError("Autologin account not found")
            account["email"] = email
            self._write_json(self.root / "registry.json", registry)

    def load_credentials(self, n: int) -> dict[str, Any]:
        path = self._path("credentials", n, ".enc")
        try:
            encrypted = path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise ValueError("Autologin credentials cannot be read") from exc
        try:
            value = json.loads(self._encryptor.decrypt(encrypted))
        except (ValueError, InvalidToken) as exc:
            raise ValueError("Autologin credentials cannot be decrypted") from exc
        if not isinstance(value, dict):
            raise ValueError("Autologin credentials are invalid")
        return value

    def save_credentials(self, n: int, **fields: Any) -> None:
        clean: dict[str, str] = {}
        if fields.get("email") is not None:
            email = str(fields["email"]).strip()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
                raise ValueError("Почта указана неверно")
            clean["email"] = email
        if fields.get("password") is not None:
            password = str(fields["password"])
            if not password or len(password) > 512 or "\n" in password or "\r" in password:
                raise ValueError("Пароль пустой или слишком длинный")
            clean["password"] = password
        if fields.get("totp_secret") is not None:
            secret = normalize_secret(str(fields["totp_secret"]))
            totp(secret)
            clean["totp_secret"] = secret
        if fields.get("refresh_token") is not None:
            refresh_token = str(fields["refresh_token"]).strip()
            if (
                not refresh_token
                or len(refresh_token) > 4096
                or "\n" in refresh_token
                or "\r" in refresh_token
                or not refresh_token.startswith("1//")
            ):
                raise ValueError("Refresh-токен указан неверно")
            clean["refresh_token"] = refresh_token
        unknown = set(fields) - set(_CREDENTIAL_FIELDS)
        if unknown:
            raise ValueError("Неизвестные поля данных входа")
        if not clean:
            raise ValueError("Нет данных для сохранения")
        with self._locked():
            current = self.load_credentials(n)
            current.update(clean)
            current["updated"] = time.time()
            payload = json.dumps(current, ensure_ascii=False)
            self._write_bytes(self._path("credentials", n, ".enc"), self._encryptor.encrypt(payload))

    def credentials_complete(self, n: int) -> bool:
        return self.record_credentials_complete(n, self.account_provider(n))

    def record_credentials_complete(self, n: int, provider: str) -> bool:
        credentials = self.load_credentials(n)
        return all(credentials.get(field) for field in _PROVIDER_REQUIRED_CREDENTIALS[provider])

    def load_state(self, n: int) -> dict[str, Any]:
        return self._read_json(self._path("state", n))

    def _update_state(self, n: int, fields: dict[str, Any], now: float) -> dict[str, Any]:
        state = self.load_state(n)
        state.update(fields)
        state["updated"] = now
        self._write_json(self._path("state", n), state)
        return state

    def save_state(self, n: int, **fields: Any) -> dict[str, Any]:
        with self._locked():
            return self._update_state(n, fields, time.time())

    def rearm_after_import(self, n: int) -> None:
        with self._locked():
            state = self.load_state(n)
            if state.get("state") in _ACTIVE_STATES:
                return
            fields: dict[str, Any] = {"failures": 0, "halt": False}
            if requires_manual_resume(state.get("state"), state.get("step")):
                fields.update(state="idle", step=None, error=None)
            self._update_state(n, fields, time.time())

    def is_active(self, n: int, now: float | None = None) -> bool:
        state = self.load_state(n)
        timestamp = time.time() if now is None else now
        return state.get("state") in _ACTIVE_STATES and timestamp - state.get("updated", 0) < 180

    def current_attempt(self, now: float | None = None) -> dict[str, Any] | None:
        marker = self._read_json(self.root / "attempt.json")
        try:
            n = int(marker["n"])
            attempt_id = str(marker["attempt_id"])
        except (KeyError, TypeError, ValueError):
            return None
        state = self.load_state(n)
        if state.get("attempt_id") != attempt_id or not self.is_active(n, now):
            return None
        return {"n": n, "attempt_id": attempt_id}

    def stale_active_attempts(self, now: float | None = None) -> list[dict[str, Any]]:
        timestamp = time.time() if now is None else now
        stale: list[dict[str, Any]] = []
        for account in self.list_accounts():
            n = int(account["n"])
            state = self.load_state(n)
            attempt_id = state.get("attempt_id")
            if state.get("state") in _ACTIVE_STATES and attempt_id and not self.is_active(n, timestamp):
                stale.append({"n": n, "attempt_id": str(attempt_id)})
        return stale

    def claim_attempt(self, n: int, *, manual: bool = False, now: float | None = None) -> dict[str, Any]:
        timestamp = time.time() if now is None else now
        with self._locked():
            if self.get_account(n) is None:
                raise LookupError("Autologin account not found")
            if not self.credentials_complete(n):
                raise ValueError(_CREDENTIALS_HINT_RU[self.account_provider(n)])
            if self.current_attempt(timestamp) is not None or self.is_active(n, timestamp):
                raise LocalAutologinConflictError("Автоматический вход уже выполняется")
            state = self.load_state(n)
            if not manual:
                if (
                    requires_manual_resume(state.get("state"), state.get("step"))
                    or state.get("halt")
                    or int(state.get("failures", 0)) >= _MAX_FAILURES
                ):
                    raise LocalAutologinConflictError("Автоматические попытки остановлены")
                if timestamp - float(state.get("last_attempt", 0) or 0) < _RETRY_GAP_SECONDS:
                    raise LocalAutologinConflictError("Повторная попытка ещё отложена")
            queue = self._read_json(self.root / "queue.json")
            queue.setdefault("items", [])
            queue.setdefault("last_start", 0)
            if not manual and timestamp - float(queue["last_start"]) < _QUEUE_START_GAP_SECONDS:
                raise QueueStartDeferred("Очередь ещё ожидает интервал запуска")
            attempt_id = uuid.uuid4().hex
            fields: dict[str, Any] = {
                "state": "running",
                "step": "queued",
                "attempt_id": attempt_id,
                "last_attempt": timestamp,
                "started": timestamp,
                "error": None,
            }
            if manual:
                fields.update(failures=0, halt=False)
            self._update_state(n, fields, timestamp)
            queue["items"] = [item for item in queue["items"] if item["n"] != n]
            queue["last_start"] = timestamp
            self._write_json(self.root / "queue.json", queue)
            self._write_json(self.root / "attempt.json", {"n": n, "attempt_id": attempt_id})
        return {"n": n, "attempt_id": attempt_id, "started": timestamp}

    def heartbeat_attempt(
        self,
        n: int,
        attempt_id: str,
        *,
        status: str | None = None,
        step: str | None = None,
        verification_url: str | None = None,
        user_code: str | None = None,
        expires_at: float | None = None,
        error: str | None = None,
        clear_error: bool = False,
        now: float | None = None,
    ) -> bool:
        if status is not None and status not in _ACTIVE_STATES:
            raise ValueError("Invalid active autologin state")
        timestamp = time.time() if now is None else now
        with self._locked():
            if self.current_attempt(timestamp) != {"n": n, "attempt_id": attempt_id}:
                return False
            fields: dict[str, Any] = {}
            if status is not None:
                fields["state"] = status
            if step is not None:
                current_state = self.load_state(n).get("state")
                if status is not None or current_state in (None, "running"):
                    fields["step"] = step
            if verification_url is not None:
                fields["verification_url"] = verification_url
            if user_code is not None:
                fields["user_code"] = user_code
            if expires_at is not None:
                fields["expires_at"] = expires_at
            if error is not None:
                fields["error"] = error[:300]
            if clear_error:
                fields["error"] = None
            self._update_state(n, fields, timestamp)
        return True

    def finish_attempt(
        self,
        n: int,
        attempt_id: str,
        *,
        status: str,
        step: str | None = None,
        error: str | None = None,
        halt: bool | None = None,
        now: float | None = None,
        stale: bool = False,
    ) -> bool:
        if status not in {"done", "failed", "parked"}:
            raise ValueError("Invalid terminal autologin state")
        timestamp = time.time() if now is None else now
        with self._locked():
            if stale:
                current = self.load_state(n)
                if (
                    current.get("attempt_id") != attempt_id
                    or current.get("state") not in _ACTIVE_STATES
                    or self.is_active(n, timestamp)
                ):
                    return False
            elif self.current_attempt(timestamp) != {"n": n, "attempt_id": attempt_id}:
                return False
            current = self.load_state(n)
            owner_step = current.get("step") if current.get("state") != "running" else None
            if (
                status == "failed"
                and step in {"cancelled", "browser", "browser_closed", "browser_dead"}
                and is_email_challenge(current.get("state"), owner_step)
            ):
                status, error = "parked", None
            fields: dict[str, Any] = {
                "state": status,
                "step": step,
                "error": error[:300] if isinstance(error, str) else None,
                "finished": timestamp,
                "verification_url": None,
                "user_code": None,
                "expires_at": None,
            }
            if status == "done":
                fields.update(failures=0, halt=False)
            elif status == "failed" and step != "cancelled":
                fields["failures"] = int(current.get("failures", 0)) + 1
            if status == "parked":
                fields.update(halt=True, step=owner_step or step or "owner_wait")
            elif halt is not None:
                fields["halt"] = halt
            self._update_state(n, fields, timestamp)
            self.clear_inbox(n)
            (self.root / "attempt.json").unlink(missing_ok=True)
        return True

    def keep_profile(self, n: int) -> None:
        profile = self.browser_dir(n) / "profile"
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        profile.chmod(0o700)
        marker = self.browser_dir(n) / ".keep-profile"
        marker.touch(mode=0o600, exist_ok=True)
        marker.chmod(0o600)

    def browser_dir(self, n: int) -> Path:
        return self.root / "browser" / f"acc{n}"

    def enqueue(self, n: int, now: float | None = None) -> int:
        with self._locked():
            supported = self._supported_numbers()
            if n not in supported:
                raise ValueError("Unknown autologin record provider")
            queue = self._read_json(self.root / "queue.json")
            items = queue.setdefault("items", [])
            queue.setdefault("last_start", 0)
            numbers = [item["n"] for item in items if item["n"] in supported]
            if n not in numbers:
                items.append({"n": n, "added": time.time() if now is None else now})
                self._write_json(self.root / "queue.json", queue)
                numbers.append(n)
            return numbers.index(n) + 1

    def remove_from_queue(self, n: int) -> None:
        with self._locked():
            queue = self._read_json(self.root / "queue.json")
            items = [item for item in queue.setdefault("items", []) if item["n"] != n]
            if len(items) != len(queue["items"]):
                queue["items"] = items
                self._write_json(self.root / "queue.json", queue)

    def queue_position(self, n: int) -> tuple[int, int] | None:
        numbers = [item["n"] for item in self.queue_items()]
        return (numbers.index(n) + 1, len(numbers)) if n in numbers else None

    def queue_items(self) -> list[dict[str, Any]]:
        return self._queue_for()

    def _queue_for(self, supported: set[int] | None = None) -> list[dict[str, Any]]:
        items = self._read_json(self.root / "queue.json").get("items", [])
        if supported is None:
            supported = self._supported_numbers()
        return [item for item in items if item["n"] in supported]

    def coverage_inventory(self) -> tuple[list[dict[str, Any]], set[int]]:
        records = self.list_accounts()
        supported = {record["n"] for record in records if self.supported_provider(record)}
        return records, {int(item["n"]) for item in self._queue_for(supported)}

    def view_onboarding(self, n: int) -> dict[str, Any] | None:
        marker = self._read_json(self._path("onboarding", n))
        if not marker:
            return None
        return {
            key: marker[key]
            for key in ("state", "account_id", "provider", "provider_account_key", "updated", "error")
            if key in marker
        }

    def mark_onboarding(
        self,
        n: int,
        state: str,
        *,
        account_id: str | None = None,
        error: str | None = None,
        provider: str | None = None,
        provider_account_key: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            marker = self._read_json(self._path("onboarding", n))
            marker.update(
                state=state,
                account_id=account_id or marker.get("account_id"),
                error=error,
                updated=time.time(),
            )
            if provider:
                marker["provider"] = provider
            if provider_account_key:
                marker["provider_account_key"] = provider_account_key
            self._write_json(self._path("onboarding", n), marker)
        return self.view_onboarding(n) or {}

    def put_inbox(self, n: int, kind: str, value: str) -> None:
        if kind not in _INBOX_KINDS:
            raise ValueError("Unsupported autologin input")
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 128 or any(ord(character) < 32 for character in cleaned):
            raise ValueError("Invalid autologin input")
        if kind == "sms_code" and not re.fullmatch(r"\d{4,10}", cleaned):
            raise ValueError("Invalid SMS code")
        if kind == "country" and not re.fullmatch(r"[A-Z]{2}", cleaned):
            raise ValueError("Invalid phone country")
        with self._locked():
            if self.get_account(n) is None:
                raise LookupError("Autologin account not found")
            inbox = self._read_encrypted_json(self._path("inbox", n, ".enc"), "Autologin inbox")
            inbox[kind] = cleaned
            self._write_encrypted_json(self._path("inbox", n, ".enc"), inbox)

    def take_inbox(self, n: int, kind: str) -> str | None:
        if kind not in _INBOX_KINDS:
            raise ValueError("Unsupported autologin input")
        with self._locked():
            path = self._path("inbox", n, ".enc")
            inbox = self._read_encrypted_json(path, "Autologin inbox")
            value = inbox.pop(kind, None)
            if value is None:
                return None
            self._write_encrypted_json(path, inbox)
            return str(value)

    def clear_inbox(self, n: int) -> None:
        self._path("inbox", n, ".enc").unlink(missing_ok=True)

    def request_onboarding(self, n: int) -> dict[str, Any]:
        current = self.view_onboarding(n)
        if current and current.get("state") == "done":
            return current
        return self.mark_onboarding(n, "pending")

    def _sms_path(self, name: str, suffix: str = ".json") -> Path:
        return self.root / "sms" / f"{name}{suffix}"

    def _sms_settings(self) -> dict[str, Any]:
        return self._read_encrypted_json(self._sms_path("settings", ".enc"), "SMS settings")

    def load_sms_state(self) -> dict[str, Any]:
        state = self._read_encrypted_json(self._sms_path("state", ".enc"), "SMS state")
        state.setdefault("attempt", None)
        state.setdefault("cooldown", {})
        state.setdefault("gave_up", {})
        state.setdefault("os_close", [])
        state.setdefault("pause_until", 0)
        return state

    def save_sms_state(self, state: dict[str, Any]) -> None:
        with self._locked():
            state["updated"] = time.time()
            self._write_encrypted_json(self._sms_path("state", ".enc"), state)

    def sms_link_counts(self) -> dict[str, int]:
        links = self._read_json(self._sms_path("links")).get("links", [])
        attempt = self.load_sms_state().get("attempt") or {}
        statuses = [link.get("status", "free") for link in links]
        in_use = int(
            bool(attempt.get("code"))
            and any(link.get("code") == attempt["code"] and link.get("status", "free") == "free" for link in links)
        )
        return {
            "total": len(links),
            "free": sum(status == "free" for status in statuses) - in_use,
            "in_use": in_use,
            "used": sum(status in ("used", "revoked") for status in statuses),
            "failed": sum(status not in ("free", "used", "revoked") for status in statuses),
        }

    def add_sms_links(self, text: str) -> dict[str, int]:
        codes = list(dict.fromkeys(match.group(1).upper() for match in _CDK_LINK_RE.finditer(text)))
        if not codes:
            raise ValueError("Ссылки cdkfast не найдены")
        with self._locked():
            data = self._read_json(self._sms_path("links"))
            links = data.setdefault("links", [])
            existing = {str(link.get("code")).upper() for link in links}
            added = 0
            for code in codes:
                if code not in existing:
                    links.append({"code": code, "status": "free", "added": time.time()})
                    existing.add(code)
                    added += 1
            self._write_json(self._sms_path("links"), data)
        return {"added": added, "found": len(codes)}

    def sms_settings_view(self) -> dict[str, Any]:
        settings = self._sms_settings()
        counts = self.sms_link_counts()
        provider = settings.get("provider")
        if provider not in _SMS_PROVIDERS:
            provider = "cdkfast" if counts["free"] > 0 else "manual"
        return {
            "provider": provider,
            "onlinesim_key_set": bool(settings.get("onlinesim_key")),
            "onlinesim_country": str(settings.get("onlinesim_country") or "27"),
            "yescaptcha_key_set": bool(settings.get("yescaptcha_key")),
            "links": counts,
        }

    def update_sms_settings(
        self,
        *,
        provider: str | None = None,
        onlinesim_key: str | None = None,
        onlinesim_country: str | None = None,
        yescaptcha_key: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            settings = self._sms_settings()
            if provider is not None:
                if provider not in _SMS_PROVIDERS:
                    raise ValueError("Неизвестный способ получения СМС")
                settings["provider"] = provider
            if onlinesim_key is not None:
                key = onlinesim_key.strip()
                if key and (len(key) > 200 or any(character.isspace() for character in key)):
                    raise ValueError("Ключ onlinesim должен быть одной строкой без пробелов")
                if key:
                    settings["onlinesim_key"] = key
            if yescaptcha_key is not None:
                key = yescaptcha_key.strip()
                if key and (len(key) > 200 or any(character.isspace() for character in key)):
                    raise ValueError("Ключ YesCaptcha должен быть одной строкой без пробелов")
                if key:
                    settings["yescaptcha_key"] = key
            if onlinesim_country is not None:
                country = onlinesim_country.strip()
                if not country.isdigit() or not 1 <= len(country) <= 4:
                    raise ValueError("Код страны onlinesim — только цифры (например, 27)")
                settings["onlinesim_country"] = country
            self._write_encrypted_json(self._sms_path("settings", ".enc"), settings)
        return self.sms_settings_view()

    def yescaptcha_key(self) -> str | None:
        key = str(self._sms_settings().get("yescaptcha_key") or "").strip()
        return key or None

    def request_sms_control(self, n: int, action: str) -> dict[str, Any]:
        if action not in _SMS_ACTIONS:
            raise ValueError("Неизвестная команда SMS-автопилота")
        with self._locked():
            if self.supported_provider(self.get_account(n)) is None:
                raise LookupError("Autologin account not found")
            attempt = self.load_sms_state().get("attempt")
            if action != "retry" and (not attempt or attempt.get("n") != n):
                raise LocalAutologinConflictError("No matching active SMS attempt")
            command = {"id": uuid.uuid4().hex, "n": n, "action": action, "created": time.time()}
            path = self._sms_path("commands")
            data = self._read_json(path)
            data.setdefault("commands", []).append(command)
            self._write_json(path, data)
        return {"accepted": True, "id": command["id"], "n": n, "action": action}

    def take_sms_commands(self) -> list[dict[str, Any]]:
        with self._locked():
            path = self._sms_path("commands")
            data = self._read_json(path)
            commands = data.get("commands", [])
            if not commands:
                return []
            supported = self._supported_numbers()
            ready = [command for command in commands if command["n"] in supported]
            if ready:
                data["commands"] = [command for command in commands if command["n"] not in supported]
                self._write_json(path, data)
            return ready

    def purge(self, n: int) -> None:
        with self._locked():
            registry = self._registry()
            registry["accounts"].pop(str(n), None)
            self._write_json(self.root / "registry.json", registry)
            queue = self._read_json(self.root / "queue.json")
            queue["items"] = [item for item in queue.get("items", []) if item["n"] != n]
            self._write_json(self.root / "queue.json", queue)
            attempt = self._read_json(self.root / "attempt.json")
            if attempt.get("n") == n:
                (self.root / "attempt.json").unlink(missing_ok=True)
            for path in (
                self._path("credentials", n, ".enc"),
                self._path("state", n),
                self._path("onboarding", n),
                self._path("inbox", n, ".enc"),
            ):
                path.unlink(missing_ok=True)
            sms_state = self.load_sms_state()
            attempt = sms_state.get("attempt") or {}
            if attempt.get("n") == n:
                sms_state["attempt"] = None
                self._write_encrypted_json(self._sms_path("state", ".enc"), sms_state)
            commands_path = self._sms_path("commands")
            commands = self._read_json(commands_path)
            commands["commands"] = [command for command in commands.get("commands", []) if command.get("n") != n]
            self._write_json(commands_path, commands)
            shutil.rmtree(self.browser_dir(n), ignore_errors=True)
