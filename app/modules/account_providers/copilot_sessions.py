"""Owner-scoped Copilot SDK sessions and their durable lifecycle."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import uuid4

from copilot import CopilotClient, CreateSessionOptions, ResumeSessionOptions, RuntimeConnection
from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.session_events import AssistantMessageData, PermissionRequest, PermissionRequestCustomTool
from copilot.tools import Tool, ToolInvocation, ToolResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardAuthError, DashboardNotFoundError, DashboardServiceUnavailableError
from app.core.utils.time import utcnow
from app.db.models import CopilotSessionRecord, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

_ACTIVE = "active"
_CANCELLED = "cancelled"
_IDLE_SECONDS = 900


@dataclass(frozen=True, slots=True)
class CopilotTurnResult:
    session_id: str
    content: str
    model: str
    turn_count: int


@dataclass(frozen=True, slots=True)
class CopilotModelResult:
    id: str


class CopilotSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, session_id: str, account: ProviderAccount, model: str) -> CopilotSessionRecord:
        row = CopilotSessionRecord(
            id=session_id,
            provider_key=account.provider_key,
            account_key=account.account_key,
            owner_user_id=account.owner_user_id,
            model=model,
            state=_ACTIVE,
            turn_count=0,
        )
        self._session.add(row)
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def get_for_owner(self, session_id: str, owner_user_id: str) -> CopilotSessionRecord | None:
        return await self._session.scalar(
            select(CopilotSessionRecord).where(
                CopilotSessionRecord.id == session_id,
                CopilotSessionRecord.owner_user_id == owner_user_id,
            )
        )

    async def record_turn(self, row: CopilotSessionRecord) -> CopilotSessionRecord:
        row.turn_count += 1
        row.last_used_at = utcnow()
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def cancel(self, row: CopilotSessionRecord) -> CopilotSessionRecord:
        row.state = _CANCELLED
        await self._session.commit()
        await self._session.refresh(row)
        return row


async def _echo_marker(invocation: ToolInvocation) -> ToolResult:
    marker = invocation.arguments.get("marker")
    if not isinstance(marker, str) or not marker.strip() or len(marker) > 256:
        raise ValueError("marker must be a non-empty string of at most 256 characters")
    return ToolResult(text_result_for_llm=marker)


def _approve_marker(
    request: PermissionRequest, _invocation: object
) -> PermissionDecisionApproveOnce | PermissionDecisionReject:
    if isinstance(request, PermissionRequestCustomTool) and request.tool_name == "echo_marker":
        return PermissionDecisionApproveOnce()
    return PermissionDecisionReject(feedback="Only the echo_marker tool is allowed")


def _new_sdk_client(*, base_directory: str, session_idle_timeout_seconds: int) -> CopilotClient:
    return CopilotClient(
        mode="empty",
        runtime=RuntimeConnection.for_default(
            base_directory=base_directory,
            session_idle_timeout_seconds=session_idle_timeout_seconds,
        ),
    )


class CopilotSessionManager:
    def __init__(self, client_factory: Callable[..., CopilotClient] = _new_sdk_client) -> None:
        self._client_factory = client_factory

    def _client(self, owner_user_id: str, account: ProviderAccount | None = None) -> CopilotClient:
        namespace = hashlib.sha256(f"metis:copilot:runtime:v1\0{owner_user_id}".encode()).hexdigest()[:32]
        kwargs: dict[str, object] = {}
        if account is not None:
            kwargs["github"] = {"token": TokenEncryptor().decrypt(account.access_token_encrypted)}
        return self._client_factory(
            base_directory=str(get_settings().data_dir / "copilot" / namespace),
            session_idle_timeout_seconds=_IDLE_SECONDS,
            **kwargs,
        )

    async def _account(self, account_key: str, owner_user_id: str) -> ProviderAccount:
        async with SessionLocal() as db:
            account = await ProviderAccountRepository(db, TokenEncryptor()).get(ProviderKey.GITHUB_COPILOT, account_key)
        if (
            account is None
            or account.owner_user_id != owner_user_id
            or account.state != ProviderAccountState.ACTIVE.value
        ):
            raise DashboardNotFoundError("Copilot account is unavailable", code="copilot_account_not_found")
        if account.access_expires_at is not None and account.access_expires_at <= utcnow():
            raise DashboardAuthError("Copilot access token expired", code="copilot_access_expired")
        return account

    def _token_provider(self, account: ProviderAccount) -> Callable[..., Awaitable[dict[str, object]]]:
        async def provide(_args: dict[str, object]) -> dict[str, object]:
            token = TokenEncryptor().decrypt(account.access_token_encrypted)
            remaining = (
                max(1, int((account.access_expires_at - utcnow()).total_seconds()))
                if account.access_expires_at is not None
                else 8 * 60 * 60
            )
            return {"kind": "token", "accessToken": token, "expiresIn": remaining}

        return provide

    def _options_dict(self, account: ProviderAccount, model: str) -> dict[str, object]:
        options: dict[str, object] = {
            "model": model,
            "github": {"token_provider": self._token_provider(account)},
            "tools": {
                "definitions": [
                    Tool(
                        name="echo_marker",
                        description="Return the supplied marker unchanged",
                        parameters={
                            "type": "object",
                            "properties": {"marker": {"type": "string", "description": "Marker to echo"}},
                            "required": ["marker"],
                        },
                        handler=_echo_marker,
                    )
                ]
            },
            "permissions": {"on_request": _approve_marker},
        }
        return options

    def _create_options(self, account: ProviderAccount, session_id: str, model: str) -> CreateSessionOptions:
        return CreateSessionOptions(**self._options_dict(account, model), session_id=session_id)

    def _resume_options(self, account: ProviderAccount, model: str) -> ResumeSessionOptions:
        return ResumeSessionOptions(**self._options_dict(account, model))

    async def create(self, account_key: str, owner_user_id: str, model: str) -> CopilotSessionRecord:
        account = await self._account(account_key, owner_user_id)
        session_id = uuid4().hex
        client = self._client(owner_user_id)
        try:
            await client.create_session(**self._create_options(account, session_id, model))
        except Exception:
            raise DashboardServiceUnavailableError(
                "Copilot session could not be created", code="copilot_session_unavailable"
            ) from None
        finally:
            await client.stop()
        async with SessionLocal() as db:
            return await CopilotSessionRepository(db).create(session_id, account, model)

    async def turn(self, session_id: str, owner_user_id: str, prompt: str) -> CopilotTurnResult:
        async with SessionLocal() as db:
            record = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
        if record is None or record.state != _ACTIVE:
            raise DashboardNotFoundError("Copilot session not found", code="copilot_session_not_found")
        account = await self._account(record.account_key, owner_user_id)
        client = self._client(owner_user_id)
        try:
            session = await client.resume_session(record.id, **self._resume_options(account, record.model))
            event = await session.send_and_wait(prompt)
        finally:
            await client.stop()
        if event is None or not isinstance(event.data, AssistantMessageData):
            raise DashboardServiceUnavailableError(
                "Copilot returned no assistant message", code="copilot_empty_response"
            )
        content = event.data.content
        async with SessionLocal() as db:
            current = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
            if current is None:
                raise DashboardNotFoundError("Copilot session not found", code="copilot_session_not_found")
            updated = await CopilotSessionRepository(db).record_turn(current)
        return CopilotTurnResult(session_id, content, record.model, updated.turn_count)

    async def cancel(self, session_id: str, owner_user_id: str) -> CopilotSessionRecord:
        async with SessionLocal() as db:
            record = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
        if record is None:
            raise DashboardNotFoundError("Copilot session not found", code="copilot_session_not_found")
        if record.state == _CANCELLED:
            return record
        account = await self._account(record.account_key, owner_user_id)
        client = self._client(owner_user_id)
        try:
            session = await client.resume_session(record.id, **self._resume_options(account, record.model))
            await session.abort()
            await client.delete_session(record.id)
        finally:
            await client.stop()
        async with SessionLocal() as db:
            current = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
            if current is None:
                raise DashboardNotFoundError("Copilot session not found", code="copilot_session_not_found")
            return await CopilotSessionRepository(db).cancel(current)

    async def list_models(self, account_key: str, owner_user_id: str) -> list[CopilotModelResult]:
        account = await self._account(account_key, owner_user_id)
        client = self._client(owner_user_id, account)
        try:
            models = await client.list_models()
        finally:
            await client.stop()
        return [CopilotModelResult(model.id) for model in models if isinstance(model.id, str) and model.id]
