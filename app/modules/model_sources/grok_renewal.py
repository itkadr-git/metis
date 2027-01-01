"""Renew expired, previously confirmed Grok access under the server's Guardian policy."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import datetime
from uuid import uuid4

from app.core import shutdown
from app.core.clients import xai_oauth
from app.core.config.background_jobs import background_job_enabled
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.scheduling.leader_election_handle import get_leader_election as _get_leader_election
from app.core.scheduling.task_shutdown import stop_task_after_grace
from app.core.upstream_proxy import resolve_upstream_route
from app.core.utils.time import utcnow
from app.db.models import ProviderAccount
from app.db.session import get_background_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.model_sources.grok_catalog_repository import CatalogAttempt, GrokCatalogRepository
from app.modules.model_sources.grok_onboarding import managed_grok_catalog_source, sync_grok_inventory

logger = logging.getLogger(__name__)
_BATCH_SIZE = 8
_INTERVAL_SECONDS = 60


def _valid_until(tokens: xai_oauth.XaiTokens, subject: str) -> datetime | None:
    if not tokens.access_token or any(not 33 <= ord(char) <= 126 for char in tokens.access_token):
        return None
    if not tokens.refresh_token or not tokens.refresh_token.strip():
        return None
    access = xai_oauth.extract_xai_account_claims(tokens.access_token)
    identity = xai_oauth.extract_xai_account_claims(tokens.id_token or "")
    if not subject.strip() or (identity.subject or access.subject) != subject:
        return None
    if tokens.id_token is not None and identity.subject != subject:
        return None
    if access.subject is not None and access.subject != subject:
        return None
    expiry = min((value for value in (tokens.expires_at, access.expires_at) if value is not None), default=None)
    return expiry if expiry is not None and expiry > utcnow() else None


async def _failure(
    account: ProviderAccount, claim: str, error: xai_oauth.XaiOAuthError | None = None, *, retry: bool = False
) -> str:
    async with get_background_session() as session:
        sync = await GrokCatalogRepository(session).lock_renewal(account, claim)
        if sync is None:
            return "superseded"
        status = error.status_code if error else None
        if error and error.code == "invalid_grant" and status in (400, 401, 403):
            sync.status = "reauth_required"
            sync.grant_refreshed_at = None
            accounts = ProviderAccountRepository(session, TokenEncryptor())
            applied = await accounts.mark_reauth_required_if_unchanged(
                ProviderKey.GROK,
                account.account_key,
                expected_access_token_encrypted=account.access_token_encrypted,
                expected_last_refresh=account.last_refresh,
                expected_provider_project_id=account.provider_project_id,
            )
            return "reauth_required" if applied else "superseded"
        if status and (status == 429 or 500 <= status < 600):
            sync.status = "renewal_retry" if retry else "renewal_exhausted"
            sync.attempted_at = utcnow()
            await session.commit()
            return "retry_later" if retry else "exhausted"
        sync.status = "renewal_unconfirmed"
        await session.commit()
        return "unconfirmed"


async def _publish(account: ProviderAccount, claim: str, tokens: xai_oauth.XaiTokens, expiry: datetime) -> str:
    async with get_background_session() as session:
        catalog = GrokCatalogRepository(session)
        accounts = ProviderAccountRepository(session, TokenEncryptor())
        sync = await catalog.lock_renewal(account, claim)
        if sync is None:
            return "superseded"
        rotated = await accounts.rotate_credentials_if_unchanged(
            ProviderKey.GROK,
            account.account_key,
            expected_access_token_encrypted=account.access_token_encrypted,
            expected_last_refresh=account.last_refresh,
            expected_provider_project_id=account.provider_project_id,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            id_token=tokens.id_token,
            access_expires_at=expiry,
            commit=False,
        )
        if rotated is None:
            return "superseded"
        row = await accounts.get(ProviderKey.GROK, account.account_key)
        if row is None:
            return "superseded"
        attempt = CatalogAttempt.from_account(row)
        sync.grant_refreshed_at = None
        sync.attempted_at = row.last_refresh
        sync.attempt_id = attempt.attempt_id
        sync.status = "syncing"
        await session.commit()
        setup = await sync_grok_inventory(session, accounts, row, renewal=attempt)
        return setup.status


async def _renew_one(key: str, previous: str, status: str) -> str:
    claim = uuid4().hex
    async with get_background_session() as session:
        catalog = GrokCatalogRepository(session)
        account = await ProviderAccountRepository(session, TokenEncryptor()).get(ProviderKey.GROK, key)
        if not account or not account.identity_subject or not account.refresh_token_encrypted:
            return "superseded"
        subject = account.identity_subject
        if await managed_grok_catalog_source(session, await catalog.sources()) is None:
            return "source_unavailable"
        route = await resolve_upstream_route(session, account_id=None, operation="grok_refresh", scope="service")
        if not await catalog.claim_renewal(account, previous, claim, utcnow()):
            return "superseded"
        session.expunge(account)
    try:
        async with asyncio.timeout(xai_oauth.XAI_OAUTH_TIMEOUT_SECONDS):
            tokens = await xai_oauth.refresh_xai_tokens(
                refresh_token=TokenEncryptor().decrypt(account.refresh_token_encrypted),
                route=route,
                allow_direct_egress=route is None,
            )
    except xai_oauth.XaiOAuthError as exc:
        return await _failure(account, claim, exc, retry=status != "renewal_retry")
    except asyncio.CancelledError:
        try:
            await _failure(account, claim)
        except Exception as exc:
            logger.warning("Grok renewal cleanup failed exception_type=%s", type(exc).__name__)
        raise
    except Exception as exc:
        logger.warning("Grok exchange failed exception_type=%s", type(exc).__name__)
        return await _failure(account, claim)
    expiry = _valid_until(tokens, subject)
    if expiry is None:
        return await _failure(account, claim)
    return await _publish(account, claim, tokens, expiry)


class GrokRenewalScheduler:
    def __init__(self) -> None:
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="grok-access-renewal")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await stop_task_after_grace(self._task)
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Grok renewal pass failed exception_type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def run_once(self) -> None:
        if shutdown.is_draining() or self._stop.is_set() or not get_settings().leader_election_enabled:
            return
        if await background_job_enabled("auth_guardian_enabled"):
            await _get_leader_election().run_if_leader(self._renew_expired)

    async def _renew_expired(self) -> None:
        async with get_background_session() as session:
            catalog = GrokCatalogRepository(session)
            pending = await catalog.renewal_candidates(utcnow(), limit=_BATCH_SIZE)
            if not pending:
                return
        outcomes: Counter[str] = Counter()
        for candidate in pending:
            if self._stop.is_set() or shutdown.is_draining():
                break
            try:
                outcomes[await _renew_one(*candidate)] += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Grok renewal failed exception_type=%s", type(exc).__name__)
                outcomes["failed"] += 1
        logger.info("Grok access renewal outcomes=%s", dict(outcomes))


def build_grok_renewal_scheduler() -> GrokRenewalScheduler:
    return GrokRenewalScheduler()
