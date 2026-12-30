from __future__ import annotations

from dataclasses import dataclass

from app.core.balancer import permanent_failure_code_blocks_routing
from app.core.clients.proxy import ProxyResponseError, is_confirmed_pre_dispatch_transport_error
from app.db.models import Account
from app.modules.proxy._load_balancer.quarantine import quarantine_permanent_failure
from app.modules.proxy._service.http_bridge.protocol import _HTTPBridgeServiceProtocol
from app.modules.proxy._service.support import _DeferredAccountBackoffLifecycle, _DeferredKeyedStreamHealthPenalty
from app.modules.proxy.helpers import _normalize_error_code, _parse_openai_error, _upstream_error_from_openai
from app.modules.proxy.load_balancer import AccountLease


def _confirmed_access_rejection_code(exc: ProxyResponseError) -> str | None:
    if exc.failure_phase != "connect":
        return None
    error = _parse_openai_error(exc.payload)
    if error is None:
        return None
    code = _normalize_error_code(error.code, error.type)
    return code if permanent_failure_code_blocks_routing(code) else None


@dataclass
class _HTTPBridgePreDispatchFailover:
    """Bridge-session startup failover for failures before request dispatch.

    A confirmed dead proxy route or structured access-token rejection releases
    the failed account's stream lease before health work. Keyed requests defer
    full health writes until their singular reservation settles. A hard-required
    account fails closed on the original sanitized failure. The preserved
    ``last_error`` keeps that failure authoritative when selection cannot
    produce a replacement, instead of a generated ``no_accounts``.
    """

    excluded_account_ids: set[str]
    preferred_account_id: str | None
    reallocate_sticky: bool
    last_error: ProxyResponseError | None = None

    async def handle(
        self,
        service: _HTTPBridgeServiceProtocol,
        account: Account,
        lease: AccountLease | None,
        exc: ProxyResponseError,
        *,
        required_account: bool,
        deferred_account_backoff_lifecycle: _DeferredAccountBackoffLifecycle | None = None,
        defer_account_health_write: bool = False,
    ) -> bool:
        access_rejection_code = _confirmed_access_rejection_code(exc)
        if access_rejection_code is None and not is_confirmed_pre_dispatch_transport_error(exc):
            return False
        await service._load_balancer.release_account_lease(lease)
        defer_health = (
            defer_account_health_write
            and deferred_account_backoff_lifecycle is not None
            and not deferred_account_backoff_lifecycle.settlement_confirmed
        )
        if access_rejection_code is not None:
            if defer_health and deferred_account_backoff_lifecycle is not None:
                await quarantine_permanent_failure(service._load_balancer, account, access_rejection_code)
                deferred_account_backoff_lifecycle.pending_health.append(
                    _DeferredKeyedStreamHealthPenalty(
                        account=account,
                        error=_upstream_error_from_openai(_parse_openai_error(exc.payload)),
                        code=access_rejection_code,
                    )
                )
            else:
                await service._handle_proxy_error(account, exc)
        elif defer_health and deferred_account_backoff_lifecycle is not None:
            deferred_account_backoff_lifecycle.pending_backoffs.setdefault(account.id, account)
        else:
            await service._load_balancer.record_error_backoff(account)
        if required_account:
            raise exc
        self.last_error = exc
        self.excluded_account_ids.add(account.id)
        self.preferred_account_id = None
        self.reallocate_sticky = True
        return True
