"""Private, single-worker launch of the Gemini API enrollment pilot."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import time
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.upstream_proxy import ResolvedUpstreamRoute, resolve_upstream_route
from app.db.models import AccountProxyBinding, DashboardSettings, DashboardUserStatus, LocalLoginPolicy
from app.modules.account_providers.gemini_auth import GeminiOwnerError, GeminiOwnerFlow
from app.modules.account_providers.gemini_enrollment import GeminiCatalogApproval
from app.modules.account_providers.gemini_pilot import GeminiPilot, GeminiProject
from app.modules.model_sources.gemini_wire import parse_gemini_object

if TYPE_CHECKING:
    from fastapi import FastAPI

_MAX_BYTES = 16 * 1024
_INVALID = "Проверьте файл разрешения Gemini, его владельца, права доступа и срок действия."
_DEPLOYMENT = "Проверьте настройки запуска gemini-pilot: изоляцию, режим входа и параметры служб."
_STORAGE = "Проверьте хранилище gemini-pilot: путь, права доступа, файл ключа и схему базы данных."
_OPERATOR = "Нужен активный администратор панели с локальным паролем без требования сменить его."
_POLICY = "Проверьте сохранённую политику локального входа в панели gemini-pilot."
_EMERGENCY = "Политика допускает только аварийный вход. Проверьте статус администратора и настройку второго фактора."


class _Approval(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True, frozen=True)

    client_id: str = Field(alias="clientId", repr=False)
    secret: SecretStr = Field(alias="clientSecret", repr=False)
    callback: str = Field(alias="redirectUri", repr=False)
    operator: str = Field(alias="operatorId", pattern=r"^[A-Za-z0-9_-]{1,128}$", repr=False)
    subject: str = Field(pattern=r"^[A-Za-z0-9._-]{1,255}$", repr=False)
    project: str = Field(repr=False)
    label: str = Field(repr=False)
    billing: Literal["free_tier", "paid_api"]
    models: list[str] = Field(min_length=1, max_length=100, repr=False)
    expires: int = Field(alias="expiresAt")
    egress: Literal["direct", "default_pool"]
    allow_reconnect: bool = Field(default=False, alias="allowReconnect")


def _file_id(info: os.stat_result) -> tuple[int, ...]:
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or not 0 < info.st_size <= _MAX_BYTES
    ):
        raise ValueError(_INVALID)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(path: Path) -> tuple[bytes, tuple[int, ...]]:
    if os.name != "posix" or not path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError(_INVALID)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    parent = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        directory = os.fstat(parent)
        if directory.st_uid not in (0, os.geteuid()) or directory.st_mode & 0o022:
            raise ValueError(_INVALID)
        with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
            identity = _file_id(os.fstat(stream.fileno()))
            raw = stream.read(_MAX_BYTES + 1)
            if len(raw) != identity[2] or _file_id(os.fstat(stream.fileno())) != identity:
                raise ValueError(_INVALID)
            return raw, identity
    finally:
        os.close(parent)


@dataclass(slots=True, repr=False)
class _Permit:
    path: Path
    identity: tuple[int, ...]
    digest: bytes
    operator: str
    subject: str
    expires: int
    choice: GeminiProject
    flow: GeminiOwnerFlow
    egress: Literal["direct", "default_pool"]
    allow_reconnect: bool = False
    revoked: bool = False

    def projects(self, operator: str) -> tuple[GeminiProject, ...]:
        if self.revoked or self.operator != operator:
            return ()
        try:
            raw, identity = _read(self.path)
            if identity == self.identity and sha256(raw).digest() == self.digest and time() < self.expires:
                return (self.choice,)
        except (OSError, ValueError):
            pass
        self.revoked = True
        return ()

    def approved(self, operator: str, scope: GeminiCatalogApproval) -> bool:
        return (
            self.operator == operator
            and self.subject == scope.subject
            and self.choice.project == scope.project
            and scope.model in self.choice.models
            and (
                scope.reconnect is None
                or (
                    self.allow_reconnect
                    and scope.reconnect.identity_subject == self.subject
                    and scope.reconnect.provider_project_id == self.choice.project
                )
            )
        )

    async def route(self, db: AsyncSession) -> ResolvedUpstreamRoute | None:
        if self.egress == "default_pool":
            route = await resolve_upstream_route(db, account_id=None, operation="oauth", scope="bootstrap", strict=True)
            if route is None or route.mode != "default_pool":
                raise GeminiOwnerError("gemini_owner_route_required")
            return route
        active_binding = select(AccountProxyBinding.id).where(AccountProxyBinding.is_active.is_(True)).exists()
        allowed = await db.scalar(
            select(DashboardSettings.id).where(
                DashboardSettings.id == 1, DashboardSettings.upstream_proxy_routing_enabled.is_(False), ~active_binding
            )
        )
        if allowed is None:
            raise GeminiOwnerError("gemini_owner_route_required")
        return None


def _load(path: Path) -> _Permit:
    try:
        raw, identity = _read(path)
        cfg = _Approval.model_validate(parse_gemini_object(raw.decode("utf-8")))
        now = time()
        secret = cfg.secret.get_secret_value()
        if not now < cfg.expires <= now + 86400:
            raise ValueError(_INVALID)
        flow = GeminiOwnerFlow(client_id=cfg.client_id, client_secret=secret, redirect_uri=cfg.callback)
        callback = urlsplit(flow.callback_uri)
        host = callback.hostname or ""
        port = "" if callback.port in (None, 443) else f":{callback.port}"
        if (
            callback.netloc != host + port
            or len(host) > 253
            or "." not in host
            or any(not part or len(part) > 63 or part.startswith("-") or part.endswith("-") for part in host.split("."))
        ):
            raise ValueError(_INVALID)
        project = GeminiProject(cfg.project, cfg.label, cfg.billing, tuple(cfg.models))
        private = (cfg.project, cfg.subject, cfg.operator, cfg.client_id, secret)
        if any(value.casefold() in text.casefold() for value in private for text in (project.label, *project.models)):
            raise ValueError(_INVALID)
        return _Permit(
            path,
            identity,
            sha256(raw).digest(),
            cfg.operator,
            cfg.subject,
            cfg.expires,
            project,
            flow,
            cfg.egress,
            allow_reconnect=cfg.allow_reconnect,
        )
    except (OSError, ValueError, GeminiOwnerError):
        raise ValueError(_INVALID) from None


def _assemble(permit: _Permit) -> FastAPI:
    from app.main import create_app

    pilot = GeminiPilot(
        flow=permit.flow,
        projects_for=permit.projects,
        approved=permit.approved,
        expected_subject=permit.subject,
        allow_reconnect=permit.allow_reconnect,
        route=None,
        route_resolver=permit.route,
        allow_direct_egress=permit.egress == "direct",
    )
    return create_app(gemini_pilot=pilot)


def build_pilot_app(path: Path) -> FastAPI:
    return _assemble(_load(path))


def _store_issue(root: Path, operator: str) -> str | None:
    from app.db.session import engine
    from app.modules.dashboard_users.break_glass import is_admin_preset, qualifies

    database = root / "store.db"
    if engine.url.drivername != "sqlite+aiosqlite" or engine.url.database != str(database):
        return _STORAGE
    try:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            return _STORAGE
        for path in (database, root / "encryption.key"):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                return _STORAGE
            if path.name == "encryption.key" and info.st_mode & 0o077:
                return _STORAGE
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute(
                "SELECT s.local_login_policy, u.role_id, u.status, u.must_change_password, u.is_break_glass, "
                "u.password_hash IS NOT NULL AND u.password_hash != '', u.totp_secret_encrypted IS NOT NULL "
                "FROM dashboard_settings AS s LEFT JOIN dashboard_users AS u ON u.id=? WHERE s.id=1",
                (operator,),
            ).fetchone()
    except (OSError, sqlite3.Error):
        return _STORAGE
    if row is None:
        return _POLICY
    policy, role, status, must_change, emergency, has_password, has_totp = row
    if policy not in LocalLoginPolicy:
        return _POLICY
    if status != DashboardUserStatus.ACTIVE.value or not is_admin_preset(role) or must_change != 0 or not has_password:
        return _OPERATOR
    if policy == LocalLoginPolicy.BREAK_GLASS_ONLY.value and not qualifies(
        is_break_glass=emergency == 1,
        role_id=role,
        status=status,
        has_password=bool(has_password),
        has_totp=bool(has_totp),
    ):
        return _EMERGENCY
    return None


def _preflight(permit: _Permit) -> None:
    from app.core.auth.dashboard_mode import DashboardAuthMode
    from app.core.config.settings import get_settings

    settings = get_settings()
    if (
        settings.dashboard_auth_mode != DashboardAuthMode.STANDARD
        or settings.metrics_enabled
        or settings.otel_enabled
        or settings.autologin_backend == "internal"
        or settings.autologin_api_base_url
        or settings.autologin_api_token_file
        or settings.database_migrate_on_startup
        or settings.encryption_key_fingerprint_mode != "enforce"
        or settings.forwarded_allow_ips not in (None, "127.0.0.1")
        or len(settings.http_responses_session_bridge_instance_ring) > 1
    ):
        raise SystemExit(_DEPLOYMENT)
    root = settings.data_dir
    try:
        if (
            not root.is_absolute()
            or root.resolve() != root
            or root.name != "gemini-pilot"
            or settings.database_url != f"sqlite+aiosqlite:///{root / 'store.db'}"
            or settings.encryption_key_file != root / "encryption.key"
            or permit.path.is_relative_to(root)
        ):
            raise SystemExit(_STORAGE)
    except OSError:
        raise SystemExit(_STORAGE) from None
    if issue := _store_issue(root, permit.operator):
        raise SystemExit(issue)
    if not permit.projects(permit.operator):
        raise SystemExit(_INVALID)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Проверка и запуск пилота Gemini API.", allow_abbrev=False)
    parser.add_argument(
        "action",
        choices=("check", "preflight", "serve"),
        help="check — файл разрешения; preflight — условия запуска и допуск администратора; serve — запуск пилота.",
    )
    parser.add_argument("--config", required=True, type=Path, help="Абсолютный путь к закрытому файлу разрешения.")
    args = parser.parse_args(argv)
    try:
        permit = _load(args.config)
    except ValueError:
        raise SystemExit(_INVALID) from None
    if args.action != "check":
        _preflight(permit)
    if args.action != "serve":
        status = "valid" if args.action == "check" else "local_checks_passed"
        print(json.dumps({"status": status, "billing": permit.choice.billing, "models": len(permit.choice.models)}))
        return

    from app.cli import _build_log_config, _run_server
    from app.core.ingress_limits import MAX_DECOMPRESSED_RESPONSES_BODY_BYTES

    _run_server(
        _assemble(permit),
        host="127.0.0.1",
        port=2456,
        proxy_headers=False,
        timeout_keep_alive=300,
        ws_max_size=MAX_DECOMPRESSED_RESPONSES_BODY_BYTES,
        log_level="info",
        log_config=_build_log_config("info", None),
    )


if __name__ == "__main__":
    main()
