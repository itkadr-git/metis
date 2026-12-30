"""Owner-scoped Copilot SDK sessions and their durable lifecycle."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from copilot import CopilotClient, CreateSessionOptions, ResumeSessionOptions, RuntimeConnection
from copilot.rpc import AccountGetQuotaRequest, PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.session_events import (
    AssistantMessageData,
    PermissionRequest,
    PermissionRequestCustomTool,
    UsageGetMetricsResult,
)
from copilot.tools import Tool, ToolInvocation, ToolResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.exceptions import (
    AppError,
    DashboardAuthError,
    DashboardNotFoundError,
    DashboardPermissionError,
    DashboardServiceUnavailableError,
)
from app.core.utils.time import utcnow
from app.db.models import CopilotSessionRecord, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

_ACTIVE = "active"
_CANCELLED = "cancelled"
_IDLE_SECONDS = 900
_USAGE_UNAVAILABLE = "copilot_usage_unavailable"
_TURN_UNCONFIRMED = "copilot_turn_unconfirmed"


@dataclass(frozen=True, slots=True)
class CopilotUsageSnapshot:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    premium_request_cost: float
    total_nano_aiu: float | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class CopilotTurnResult:
    session_id: str
    content: str
    model: str
    turn_count: int
    usage: CopilotUsageSnapshot | None = None
    usage_error: str | None = None


@dataclass(frozen=True, slots=True)
class CopilotModelResult:
    id: str


@dataclass(frozen=True, slots=True)
class CopilotOwnerUsageResult:
    account_key: str
    sessions: tuple[CopilotSessionRecord, ...]


def _usage_snapshot(metrics: UsageGetMetricsResult) -> CopilotUsageSnapshot:
    model_usage = [metric.usage for metric in metrics.model_metrics.values()]
    return CopilotUsageSnapshot(
        input_tokens=sum(usage.input_tokens for usage in model_usage),
        output_tokens=sum(usage.output_tokens for usage in model_usage),
        cache_read_tokens=sum(usage.cache_read_tokens for usage in model_usage),
        cache_write_tokens=sum(usage.cache_write_tokens for usage in model_usage),
        premium_request_cost=metrics.total_premium_request_cost,
        total_nano_aiu=metrics.total_nano_aiu,
        recorded_at=utcnow(),
    )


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

    async def list_for_owner(self, account_key: str, owner_user_id: str) -> list[CopilotSessionRecord]:
        rows = await self._session.scalars(
            select(CopilotSessionRecord)
            .where(
                CopilotSessionRecord.provider_key == ProviderKey.GITHUB_COPILOT.value,
                CopilotSessionRecord.account_key == account_key,
                CopilotSessionRecord.owner_user_id == owner_user_id,
            )
            .order_by(CopilotSessionRecord.created_at, CopilotSessionRecord.id)
        )
        return list(rows)

    async def record_turn(
        self,
        row: CopilotSessionRecord,
        usage: CopilotUsageSnapshot | None,
        usage_error: str | None,
    ) -> CopilotSessionRecord:
        row.turn_count += 1
        row.last_used_at = utcnow()
        if usage is not None:
            row.input_tokens = usage.input_tokens
            row.output_tokens = usage.output_tokens
            row.cache_read_tokens = usage.cache_read_tokens
            row.cache_write_tokens = usage.cache_write_tokens
            row.premium_request_cost = usage.premium_request_cost
            row.total_nano_aiu = usage.total_nano_aiu
            row.usage_recorded_at = usage.recorded_at
        row.last_error = usage_error
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def cancel(self, row: CopilotSessionRecord, last_error: str | None = None) -> CopilotSessionRecord:
        row.state = _CANCELLED
        row.last_error = last_error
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

    async def _owned_account(self, account_key: str, owner_user_id: str) -> ProviderAccount:
        async with SessionLocal() as db:
            account = await ProviderAccountRepository(db, TokenEncryptor()).get(ProviderKey.GITHUB_COPILOT, account_key)
        if account is None or account.owner_user_id != owner_user_id:
            raise DashboardNotFoundError("Copilot account is unavailable", code="copilot_account_not_found")
        return account

    async def _account(self, account_key: str, owner_user_id: str) -> ProviderAccount:
        account = await self._owned_account(account_key, owner_user_id)
        if account.state != ProviderAccountState.ACTIVE.value:
            raise DashboardNotFoundError("Copilot account is unavailable", code="copilot_account_not_found")
        if account.access_expires_at is not None and account.access_expires_at <= utcnow():
            raise DashboardAuthError("Copilot access token expired", code="copilot_access_expired")
        return account

    async def _check_quota(self, client: CopilotClient, account_key: str, owner_user_id: str) -> None:
        account = await self._account(account_key, owner_user_id)
        try:
            response = await client.rpc.account.get_quota(
                AccountGetQuotaRequest(git_hub_token=TokenEncryptor().decrypt(account.access_token_encrypted))
            )
        except Exception:
            raise DashboardServiceUnavailableError(
                "Copilot quota is unavailable", code="copilot_quota_unavailable"
            ) from None
        quota = response.quota_snapshots.get("premium_interactions")
        if quota is None or quota.is_unlimited_entitlement or quota.entitlement_requests == -1:
            return
        exhausted = quota.remaining_percentage <= 0 or (
            quota.entitlement_requests >= 0 and quota.used_requests >= quota.entitlement_requests
        )
        if not exhausted:
            return
        if quota.usage_allowed_with_exhausted_quota and not quota.overage_allowed_with_exhausted_quota:
            return
        raise DashboardPermissionError(
            "Copilot premium-interactions quota is exhausted", code="copilot_quota_exhausted"
        )

    def _token_provider(self, account_key: str, owner_user_id: str) -> Callable[..., Awaitable[dict[str, object]]]:
        async def provide(_args: dict[str, object]) -> dict[str, object]:
            account = await self._account(account_key, owner_user_id)
            token = TokenEncryptor().decrypt(account.access_token_encrypted)
            remaining = (
                max(1, int((account.access_expires_at - utcnow()).total_seconds()))
                if account.access_expires_at is not None
                else 8 * 60 * 60
            )
            return {"kind": "token", "accessToken": token, "expiresIn": remaining}

        return provide

    def _options_dict(self, account: ProviderAccount, owner_user_id: str, model: str) -> dict[str, object]:
        options: dict[str, object] = {
            "model": model,
            "github": {"token_provider": self._token_provider(account.account_key, owner_user_id)},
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

    def _create_options(
        self, account: ProviderAccount, owner_user_id: str, session_id: str, model: str
    ) -> CreateSessionOptions:
        return CreateSessionOptions(**self._options_dict(account, owner_user_id, model), session_id=session_id)

    def _resume_options(self, account: ProviderAccount, owner_user_id: str, model: str) -> ResumeSessionOptions:
        return ResumeSessionOptions(**self._options_dict(account, owner_user_id, model))

    async def create(self, account_key: str, owner_user_id: str, model: str) -> CopilotSessionRecord:
        account = await self._account(account_key, owner_user_id)
        session_id = uuid4().hex
        client = self._client(owner_user_id)
        try:
            await self._check_quota(client, account.account_key, owner_user_id)
            await client.create_session(**self._create_options(account, owner_user_id, session_id, model))
        except AppError:
            raise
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
        usage_snapshot: CopilotUsageSnapshot | None = None
        usage_error: str | None = None
        try:
            await self._check_quota(client, account.account_key, owner_user_id)
            try:
                session = await client.resume_session(
                    record.id, **self._resume_options(account, owner_user_id, record.model)
                )
            except AppError:
                raise
            except Exception:
                raise DashboardServiceUnavailableError(
                    "Copilot session could not be resumed", code="copilot_resume_unavailable"
                ) from None
            try:
                event = await session.send_and_wait(prompt)
            except Exception:
                try:
                    await session.abort()
                except Exception:
                    pass
                try:
                    await client.delete_session(record.id)
                except Exception:
                    pass
                async with SessionLocal() as db:
                    current = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
                    if current is not None:
                        await CopilotSessionRepository(db).cancel(current, _TURN_UNCONFIRMED)
                raise DashboardServiceUnavailableError(
                    "Copilot turn outcome is unconfirmed; session disabled", code=_TURN_UNCONFIRMED
                ) from None
            if event is None or not isinstance(event.data, AssistantMessageData):
                raise DashboardServiceUnavailableError(
                    "Copilot returned no assistant message", code="copilot_empty_response"
                )
            content = event.data.content
            try:
                usage_snapshot = _usage_snapshot(await session.rpc.usage.get_metrics())
            except Exception:
                usage_error = _USAGE_UNAVAILABLE
        finally:
            await client.stop()
        async with SessionLocal() as db:
            current = await CopilotSessionRepository(db).get_for_owner(session_id, owner_user_id)
            if current is None:
                raise DashboardNotFoundError("Copilot session not found", code="copilot_session_not_found")
            updated = await CopilotSessionRepository(db).record_turn(current, usage_snapshot, usage_error)
        return CopilotTurnResult(
            session_id=session_id,
            content=content,
            model=record.model,
            turn_count=updated.turn_count,
            usage=usage_snapshot,
            usage_error=usage_error,
        )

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
            session = await client.resume_session(
                record.id, **self._resume_options(account, owner_user_id, record.model)
            )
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

    async def usage(self, account_key: str, owner_user_id: str) -> CopilotOwnerUsageResult:
        await self._owned_account(account_key, owner_user_id)
        async with SessionLocal() as db:
            sessions = await CopilotSessionRepository(db).list_for_owner(account_key, owner_user_id)
        return CopilotOwnerUsageResult(account_key=account_key, sessions=tuple(sessions))
