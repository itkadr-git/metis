from __future__ import annotations

from app.modules.accounts.service import AccountsService
from app.modules.autologin.local.store import LocalAutologinStore

_MAX_AUTH_BYTES = 1024 * 1024


class LocalAutologinOnboarding:
    def __init__(self, store: LocalAutologinStore, accounts: AccountsService) -> None:
        self._store = store
        self._accounts = accounts

    async def import_auth(self, n: int, raw: bytes) -> dict[str, object]:
        if self._store.get_account(n) is None:
            raise LookupError("Autologin account not found")
        if not raw or len(raw) > _MAX_AUTH_BYTES:
            raise ValueError("OAuth payload is empty or too large")
        try:
            imported = await self._accounts.import_account(raw)
            self._store.set_account_email(n, imported.email)
            return self._store.mark_onboarding(n, "done", account_id=imported.account_id)
        except Exception as exc:
            marker = self._store.view_onboarding(n) or {}
            self._store.mark_onboarding(
                n,
                "failed",
                account_id=marker.get("account_id"),
                error=type(exc).__name__,
            )
            raise

    async def remove(self, n: int) -> None:
        marker = self._store.view_onboarding(n) or {}
        account_id = marker.get("account_id")
        if account_id:
            await self._accounts.delete_account(account_id)
        self._store.purge(n)
