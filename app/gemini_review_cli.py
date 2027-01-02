"""Read-only inventory review for an operator-supplied pair of metadata documents."""

from __future__ import annotations

import json
import os
import stat
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from app.core.types import JsonValue
from app.modules.account_providers import ProviderAccountState, ProviderKey
from app.modules.account_providers.schemas import ProviderAccountsResponse, ProviderAccountView
from app.modules.dashboard_users.repository import is_valid_email, normalize_email
from app.modules.model_sources.gemini_wire import parse_gemini_object

_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 1000
_LABELS = {
    "unusable_label": "Уточнить адрес профиля",
    "ambiguous": "Разобрать совпадения нескольких записей",
    "unmatched": "Адрес не найден в списке Gemini",
    "review_active": "Сверить владельца: активна",
    "review_paused": "Сверить владельца: на паузе",
    "review_reauth_required": "Сверить владельца: нужен повторный вход",
    "review_banned": "Сверить владельца: заблокирована",
    "review_retired": "Сверить владельца: выведена из работы",
}


class _Profile(BaseModel, strict=True, extra="forbid"):
    n: int = Field(gt=0, le=2**31 - 1)
    account: int
    label: str
    bridge: str = Field(pattern=r"^https?://[A-Za-z0-9._-]+(:[0-9]{1,5})?$")
    url: str


class _Registry(BaseModel, strict=True, extra="forbid"):
    company_id: str = Field(pattern=r"\S")
    accounts: list[_Profile] = Field(max_length=_MAX_ROWS)


@dataclass(frozen=True, slots=True)
class _Review:
    profiles: int
    accounts: int
    accounts_without_email: int
    groups: dict[str, list[int]]

    def render(self, as_json: bool) -> str:
        if as_json:
            return json.dumps(
                {
                    "profiles": self.profiles,
                    "accounts": self.accounts,
                    "accounts_without_email": self.accounts_without_email,
                    "groups": {name: {"count": len(ids), "profiles": ids} for name, ids in self.groups.items()},
                }
            )
        lines = [
            f"Профили Google AI: {self.profiles}. Учётки Gemini: {self.accounts}.",
            f"Учётки без адреса для сверки: {self.accounts_without_email}.",
            "Для совпавших адресов требуется подтверждение владельца.",
        ]
        for name, ids in self.groups.items():
            if ids:
                lines.append(f"{_LABELS[name]} ({len(ids)}): {', '.join(map(str, ids))}")
        return "\n".join(lines)


def _document(path: Path) -> dict[str, JsonValue]:
    if path == Path("-"):
        payload = sys.stdin.buffer.read(_MAX_BYTES + 1)
    else:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                raise ValueError
            payload = stream.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError
    return parse_gemini_object(payload.decode("utf-8"))


def _hint(label: str | None) -> str | None:
    value = normalize_email(label) if label and label.isprintable() else None
    return value if value and is_valid_email(value) else None


def read_google_profiles(path: Path) -> tuple[str, dict[int, str | None]]:
    registry = _Registry.model_validate(_document(path))
    profiles: dict[int, str | None] = {}
    for row in registry.accounts:
        if row.n in profiles or row.n != row.account or row.url != f"{row.bridge}/acc/{row.n}":
            raise ValueError
        profiles[row.n] = _hint(row.label)
    return registry.company_id, profiles


def _accounts(path: Path) -> list[ProviderAccountView]:
    data = _document(path)
    items = data.get("accounts")
    if not isinstance(items, list) or len(items) > _MAX_ROWS:
        raise ValueError
    rows = ProviderAccountsResponse.model_validate(data, extra="forbid", by_alias=True, by_name=False).accounts
    keys: set[str] = set()
    for row in rows:
        if row.provider != ProviderKey.GEMINI.value or not row.account_key.strip() or row.account_key in keys:
            raise ValueError
        if row.source_setup is not None or row.provider_account_ref is not None:
            raise ValueError
        keys.add(row.account_key)
    return rows


def _compare(profiles: dict[int, str | None], accounts: list[ProviderAccountView]) -> _Review:
    occurrences = Counter(profiles.values())
    states: dict[str, list[ProviderAccountState]] = defaultdict(list)
    missing = 0
    for account in accounts:
        if email := _hint(account.email):
            states[email].append(account.state)
        else:
            missing += 1
    groups: dict[str, list[int]] = {name: [] for name in _LABELS}
    for number, email in sorted(profiles.items()):
        if email is None:
            group = "unusable_label"
        elif occurrences[email] > 1 or len(states[email]) > 1:
            group = "ambiguous"
        elif not states[email]:
            group = "unmatched"
        else:
            group = f"review_{states[email][0].value}"
        groups[group].append(number)
    return _Review(len(profiles), len(accounts), missing, groups)


def run_review(registry: Path, accounts: Path, *, as_json: bool) -> None:
    if registry == accounts == Path("-"):
        raise SystemExit("Укажите - только для одного из параметров --registry и --accounts.")
    try:
        _, profiles = read_google_profiles(registry)
    except (OSError, ValueError):
        raise SystemExit("--registry: проверьте файл и формат опубликованного реестра Google AI.") from None
    try:
        rows = _accounts(accounts)
    except (OSError, ValueError):
        raise SystemExit("--accounts: требуется корректный список учёток только для Gemini.") from None
    print(_compare(profiles, rows).render(as_json))
