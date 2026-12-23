from __future__ import annotations

from app.core.auth import claims_from_auth, parse_auth_json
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
            _validate_identity(self._store.get_account(n) or {}, raw)
            imported = await self._accounts.import_account(raw, reauthorize=True)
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
        if account_id and self._store.account_provider(n) == "openai" and not marker.get("provider"):
            await self._accounts.delete_account(account_id)
        self._store.purge(n)


def _validate_identity(account: dict[str, object], raw: bytes) -> None:
    try:
        claims = claims_from_auth(parse_auth_json(raw))
    except (ValueError, TypeError):
        return
    expected = str(account.get("email") or account.get("label") or "").strip().casefold()
    actual = (claims.email or "").strip().casefold()
    if expected and actual and expected != actual:
        raise ValueError("Signed-in account does not match the imported account")
