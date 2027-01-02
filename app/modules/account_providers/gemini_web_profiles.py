"""Local Gemini Web inventory. No credential or routing authority lives here."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from re import fullmatch
from typing import Literal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.audit.types import AuditAuthMethod, AuditSeverity
from app.db.models import AuditLog, GeminiWebProfile

_MAX_PROFILES = 1000

type WebSessionState = Literal["missing", "idle", "busy", "expired", "unconfirmed", "closing", "cleanup_failed"]


class WebImportError(ValueError):
    pass


def _conflict(reason: str, numbers: set[int]) -> WebImportError:
    return WebImportError(f"{reason}: {', '.join(map(str, sorted(numbers)))}.")


@dataclass(frozen=True, slots=True, repr=False)
class WebProfileBatch:
    company_id: str
    assignments: tuple[tuple[int, str], ...]

    @classmethod
    def from_registry(cls, expected: str, company: str, profiles: Mapping[int, str | None]) -> WebProfileBatch:
        if not profiles or len(profiles) > _MAX_PROFILES:
            raise WebImportError("Ожидается от 1 до 1000 профилей Gemini Web.")
        if not UUID(expected).int or str(UUID(expected)) != expected or company != expected:
            raise WebImportError("Проверьте UUID организации в реестре и в команде.")
        counts = Counter(profiles.values())
        invalid: set[int] = set()
        entries = []
        for number, email in sorted(profiles.items()):
            if (
                not email
                or counts[email] != 1
                or not fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", email)
                or ".." in email
                or email.startswith(".")
                or ".@" in email
                or "@." in email
            ):
                invalid.add(number)
            else:
                entries.append((number, email))
        if invalid:
            raise _conflict("Уточните некорректные или повторяющиеся адреса профилей", invalid)
        return cls(company, tuple(entries))

    @property
    def digest(self) -> str:
        content = json.dumps([self.company_id, self.assignments], separators=(",", ":")).encode()
        return sha256(b"metis:gemini-web-import:v1\0" + content).hexdigest()


@dataclass(frozen=True, slots=True)
class WebImportResult:
    added: tuple[int, ...]
    existing: int
    total: int


def transfer_web_profiles(session: Session, batch: WebProfileBatch, *, apply: bool) -> WebImportResult:
    if apply:
        # Lock the empty inventory too: two organizations must never win the first import.
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("LOCK TABLE gemini_web_profiles IN SHARE ROW EXCLUSIVE MODE"))
        else:
            session.execute(text("UPDATE gemini_web_profiles SET number = number WHERE 1 = 0"))
    rows = session.scalars(select(GeminiWebProfile).limit(_MAX_PROFILES + 1)).all()
    if any(row.company_id != batch.company_id for row in rows):
        raise WebImportError("В Metis уже есть веб-профили другой организации.")
    by_number = {row.number: row.email for row in rows}
    by_email = {row.email: row.number for row in rows}
    conflicts: set[int] = set()
    additions = []
    for number, email in batch.assignments:
        if number in by_number and by_number[number] != email:
            conflicts.add(number)
        if email in by_email and by_email[email] != number:
            conflicts.update((number, by_email[email]))
        if number not in by_number:
            additions.append(GeminiWebProfile(company_id=batch.company_id, number=number, email=email))
    if conflicts:
        raise _conflict("Конфликт номеров или адресов в Metis", conflicts)
    total = len(rows) + len(additions)
    if total > _MAX_PROFILES:
        raise WebImportError("После переноса будет больше 1000 профилей Gemini Web.")
    result = WebImportResult(tuple(row.number for row in additions), len(batch.assignments) - len(additions), total)
    if apply and additions:
        session.add_all(additions)
        session.add(
            AuditLog(
                action="gemini_web_profiles_imported",
                details=json.dumps({"added": len(additions), "existing": result.existing, "total": total}),
                auth_method=AuditAuthMethod.CLI.value,
                severity=AuditSeverity.INFO.value,
                target_type="gemini_web_profiles",
            )
        )
        session.flush()
    return result


async def list_web_profiles(session: AsyncSession) -> Sequence[GeminiWebProfile]:
    return (await session.scalars(select(GeminiWebProfile).order_by(GeminiWebProfile.number))).all()
