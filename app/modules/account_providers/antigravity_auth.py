"""Sign-in onboarding of Antigravity accounts over the loopback Google flow.

Wires the isolated Antigravity client (`app.core.clients.antigravity`) into
the Google sign-in onboarding service
(`app.modules.account_providers.gemini_auth.GeminiSignInOnboardingService`)
through its provider seams: the local autologin worker opens one
authorization flow (`start_flow` -- the real Google authorization URL of the
Antigravity client identity, carrying a PKCE S256 challenge and a state value
with the loopback `http://localhost:51121/oauth-callback` redirect,
`offline access` and `prompt=consent`), the login browser performs the
email/password sign-in (plus any two-factor or verification step) on the
Google hosts, and the driver hands the loopback callback's (code, state) pair
back to the worker, which runs `complete_flow` exactly once. Completion is
server-side: the state is compared with the flow's own value under the flow
lock, the code is exchanged with the flow's PKCE verifier over the unchanged
Antigravity client -- its own client id/secret/six-scope set, never the
Gemini CLI pair -- a durable refresh token is required, the account identity
is proved against the existing Google userinfo endpoint (an Antigravity
access token is a Google token carrying the userinfo scopes), and only then
are the tokens persisted through the encrypted onboarding path, keyed by the
Google subject under the ``antigravity`` provider key.

Credential discipline (inherited from the parameterized Google sign-in
service):

- the PKCE verifier and the state value never leave the service's memory: no
  response field, log line, or marker carries them, and the authorization URL
  published to the operator carries only the challenge and the state;
- the authorization code exists only as the driver's in-memory find result
  and the exchange call's argument; token values exist only as in-flight
  client results and onboarding request arguments that the repository
  encrypts; every result carries identity and lifecycle state only;
- provider failures surface through the Antigravity client's fixed
  credential-safe messages; upstream error text, URLs and transport details
  are never echoed.

Flow state is process-local and deliberately in-memory -- this provider keeps
its own bounded `GoogleSignInFlowStore` instance, so a restart loses pending
flows and the operator simply starts a new one.

No activation happens here: the sign-in persists the durable credential only,
and the stored account stays consumable by the existing Antigravity
account-activation and promo services and endpoints. There is no dashboard
REST surface for the flow itself; the local autologin console is the
operator-facing increment.
"""

from __future__ import annotations

import hmac
import re
from typing import Final

from app.core.clients.antigravity import (
    AntigravityClientError,
    AntigravityTokens,
    build_authorization_url,
    exchange_authorization_code,
)
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import (
    GeminiSignInOnboardingService,
    GoogleSignInFlowStore,
    _GeminiSignInFlow,
    _SignInMessages,
)
from app.modules.account_providers.onboarding import ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository

# Provider identity this surface onboards for; the flow always talks to the
# Antigravity client identity, so the provider key is fixed and never taken
# from a request.
_ANTIGRAVITY_PROVIDER_KEY: Final[str] = ProviderKey.ANTIGRAVITY.value

# The authorization code the browser hands over must fit Google's code shape
# (the same code family the loopback callback releases); the browser seam
# already applies the same strict shape, so this is the service-side second
# gate before anything is spent on an exchange.
_AUTH_CODE_SHAPE: Final[re.Pattern[str]] = re.compile(r"4/[0-9A-Za-z_-]{20,512}")

# Fixed credential-safe messages (mirrors the Google sign-in service's table).
_MISSING_IDENTITY_MESSAGE: Final[str] = "Google userinfo did not include an account identity"
_MISSING_REFRESH_MESSAGE: Final[str] = "Antigravity authorization did not include a refresh token"
_INTERNAL_ERROR_MESSAGE: Final[str] = "Antigravity sign-in onboarding failed; start a new sign-in"
_CODE_SHAPE_MESSAGE: Final[str] = "The found authorization code does not fit the expected shape; start a new sign-in"
_STATE_MISMATCH_MESSAGE: Final[str] = "The authorization callback did not match this sign-in flow; start a new sign-in"

# One bounded flow store for this provider's pending sign-ins; the class is
# the shared Google sign-in machinery, the instance is Antigravity's own.
_ANTIGRAVITY_SIGN_IN_FLOW_STORE = GoogleSignInFlowStore()


class AntigravitySignInOnboardingService(GeminiSignInOnboardingService):
    """The Google sign-in onboarding service parameterized to Antigravity.

    Only the provider facts differ from the Gemini sign-in: the provider key,
    the authorization URL of the Antigravity client identity (loopback
    callback, consent prompt, six scopes), the exchange entry point and its
    error mapping, the fixed message table, and the callback-state gate the
    loopback redirect requires. The bounded flow store, the strict
    pre-exchange gates, the userinfo identity proof, and the encrypted
    subject-keyed persistence are the shared service's own behavior.
    """

    def __init__(
        self,
        onboarding: ProviderAccountOnboardingService,
        repository: ProviderAccountRepository,
        *,
        store: GoogleSignInFlowStore = _ANTIGRAVITY_SIGN_IN_FLOW_STORE,
    ) -> None:
        super().__init__(onboarding, repository, store=store)

    def _provider_key(self) -> str:
        return _ANTIGRAVITY_PROVIDER_KEY

    def _build_authorization_url(self, *, state: str, code_challenge: str) -> str:
        # The Antigravity client's own URL builder: loopback redirect, consent
        # prompt, offline access and its six-scope set -- never the Gemini
        # client identity.
        return build_authorization_url(state=state, code_challenge=code_challenge)

    def _code_shape(self) -> re.Pattern[str]:
        return _AUTH_CODE_SHAPE

    def _callback_state_matches(self, flow: _GeminiSignInFlow, state: str | None) -> bool:
        """Compare the handed callback state with this flow's own state value.

        Constant-time over the ASCII pair; a missing, non-ASCII or unexpected
        value is a mismatch before the comparison runs.
        """

        expected = flow.state_value
        if not isinstance(state, str) or not state or not state.isascii() or not isinstance(expected, str):
            return False
        return hmac.compare_digest(state, expected)

    async def _exchange_authorization_code(self, *, code: str, code_verifier: str) -> AntigravityTokens:
        # Resolved through the module attribute so tests can rebind the client
        # entry point the same way the Google sign-in tests do.
        return await exchange_authorization_code(code=code, code_verifier=code_verifier, allow_direct_egress=True)

    def _map_exchange_error(self, exc: Exception) -> tuple[str, str] | None:
        if isinstance(exc, AntigravityClientError):
            if exc.code == "invalid_grant":
                return "code_rejected", exc.message
            return "antigravity_error", exc.message
        return None

    def _messages(self) -> _SignInMessages:
        return _SignInMessages(
            missing_identity=_MISSING_IDENTITY_MESSAGE,
            missing_refresh=_MISSING_REFRESH_MESSAGE,
            internal=_INTERNAL_ERROR_MESSAGE,
            code_shape=_CODE_SHAPE_MESSAGE,
            state_mismatch=_STATE_MISMATCH_MESSAGE,
        )


__all__ = [
    "AntigravitySignInOnboardingService",
]
