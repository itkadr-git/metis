from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.totp import normalize_secret, totp

_CREDENTIAL_FIELDS = ("email", "password", "totp_secret", "refresh_token")
_ACTIVE_STATES = frozenset({"running", "need_phone", "need_sms_code", "need_help", "waiting_owner"})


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

    def create_account(self, label: str) -> int:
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
                "created": time.time(),
            }
            self._write_json(self.root / "registry.json", registry)
        return n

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
        except (ValueError, json.JSONDecodeError) as exc:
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
        credentials = self.load_credentials(n)
        return any(credentials.get(field) for field in _CREDENTIAL_FIELDS)

    def load_state(self, n: int) -> dict[str, Any]:
        return self._read_json(self._path("state", n))

    def save_state(self, n: int, **fields: Any) -> dict[str, Any]:
        with self._locked():
            state = self.load_state(n)
            state.update(fields)
            state["updated"] = time.time()
            self._write_json(self._path("state", n), state)
            return state

    def is_active(self, n: int, now: float | None = None) -> bool:
        state = self.load_state(n)
        timestamp = time.time() if now is None else now
        return state.get("state") in _ACTIVE_STATES and timestamp - state.get("updated", 0) < 180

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
            queue = self._read_json(self.root / "queue.json")
            items = queue.setdefault("items", [])
            queue.setdefault("last_start", 0)
            numbers = [item["n"] for item in items]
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
        items = self._read_json(self.root / "queue.json").get("items", [])
        numbers = [item["n"] for item in items]
        return (numbers.index(n) + 1, len(numbers)) if n in numbers else None

    def queue_items(self) -> list[dict[str, Any]]:
        return list(self._read_json(self.root / "queue.json").get("items", []))

    def view_onboarding(self, n: int) -> dict[str, Any] | None:
        marker = self._read_json(self._path("onboarding", n))
        if not marker:
            return None
        return {key: marker[key] for key in ("state", "account_id", "updated", "error") if key in marker}

    def mark_onboarding(
        self,
        n: int,
        state: str,
        *,
        account_id: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        with self._locked():
            marker = self._read_json(self._path("onboarding", n))
            marker.update(
                state=state,
                account_id=account_id or marker.get("account_id"),
                error=error,
                updated=time.time(),
            )
            self._write_json(self._path("onboarding", n), marker)
        return self.view_onboarding(n) or {}

    def request_onboarding(self, n: int) -> dict[str, Any]:
        current = self.view_onboarding(n)
        if current and current.get("state") == "done":
            return current
        return self.mark_onboarding(n, "pending")

    def purge(self, n: int) -> None:
        with self._locked():
            registry = self._registry()
            registry["accounts"].pop(str(n), None)
            self._write_json(self.root / "registry.json", registry)
            queue = self._read_json(self.root / "queue.json")
            queue["items"] = [item for item in queue.get("items", []) if item["n"] != n]
            self._write_json(self.root / "queue.json", queue)
            for path in (
                self._path("credentials", n, ".enc"),
                self._path("state", n),
                self._path("onboarding", n),
            ):
                path.unlink(missing_ok=True)
            shutil.rmtree(self.browser_dir(n), ignore_errors=True)
