"""Unit tests of the parameterized Antigravity sign-in service seams.

The completion pipeline is the shared Google sign-in service's own; these
tests pin the Antigravity provider facts: its own client identity in the
authorization URL, its own bounded flow store, the strict callback-state gate
before the exchange, and the exchange-error mapping -- with fake client entry
points and a fake onboarding sink, no database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio

import app.modules.account_providers.antigravity_auth as antigravity_auth
from app.core.clients.antigravity import (
    ANTIGRAVITY_OAUTH_CLIENT_ID,
    ANTIGRAVITY_OAUTH_SCOPES,
    AntigravityClientError,
    AntigravityTokens,
    callback_redirect_uri,
)
from app.core.clients.google_oauth import GoogleOAuthError, GoogleUserIdentity
from app.modules.account_providers.gemini_auth import GeminiSignInFlowCapacityError, GeminiSignInFlowUnknownError

pytestmark = pytest.mark.unit

SUBJECT = "google-subject-1"
EMAIL = "first@example.org"
ACCESS_TOKEN = "antigravity-access-token-secret"
REFRESH_TOKEN = "1//antigravity-refresh-token-secret"


@dataclass
class _Onboarded:
    created: bool = True
    previous_state: Any = None


class FakeOnboarding:
    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.error: Exception | None = None

    async def onboard_account(self, request: Any) -> _Onboarded:
        if self.error is not None:
            raise self.error
        self.requests.append(request)
        return _Onboarded()


class FakeClients:
    def __init__(self) -> None:
        self.exchange_results: list[AntigravityTokens | Exception] = []
        self.exchange_kwargs: list[dict[str, Any]] = []
        self.identity_results: list[GoogleUserIdentity | Exception] = []
        self.identity_kwargs: list[dict[str, Any]] = []

    async def exchange(self, **kwargs: Any) -> AntigravityTokens:
        self.exchange_kwargs.append(dict(kwargs))
        item = self.exchange_results.pop(0) if self.exchange_results else _tokens()
        if isinstance(item, Exception):
            raise item
        return item

    async def identity(self, **kwargs: Any) -> GoogleUserIdentity:
        self.identity_kwargs.append(dict(kwargs))
        item = (
            self.identity_results.pop(0)
            if self.identity_results
            else GoogleUserIdentity(subject=SUBJECT, email=EMAIL, name="First Example")
        )
        if isinstance(item, Exception):
            raise item
        return item


def _tokens(*, refresh_token: str | None = REFRESH_TOKEN) -> AntigravityTokens:
    return AntigravityTokens(
        access_token=ACCESS_TOKEN,
        refresh_token=refresh_token,
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        scope="email",
    )


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> FakeClients:
    fake = FakeClients()
    monkeypatch.setattr(antigravity_auth, "exchange_authorization_code", fake.exchange)
    return fake


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.account_providers import gemini_auth

    async def fetch(**kwargs: Any) -> GoogleUserIdentity:
        return GoogleUserIdentity(subject=SUBJECT, email=EMAIL, name="First Example")

    monkeypatch.setattr(gemini_auth, "fetch_google_user_identity", fetch)


@pytest_asyncio.fixture(autouse=True)
async def _reset_antigravity_flow_store():
    await antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE.reset()
    yield
    await antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE.reset()


def _service(clients: FakeClients, onboarding: FakeOnboarding) -> antigravity_auth.AntigravitySignInOnboardingService:
    return antigravity_auth.AntigravitySignInOnboardingService(onboarding, None)  # ty: ignore[invalid-argument-type]


@pytest.mark.asyncio
async def test_start_flow_builds_the_antigravity_client_identity_url(clients: FakeClients) -> None:
    service = _service(clients, FakeOnboarding())
    started = await service.start_flow()

    assert started.authorization_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    query = parse_qs(urlsplit(started.authorization_url).query)
    assert query["client_id"] == [ANTIGRAVITY_OAUTH_CLIENT_ID]
    assert query["redirect_uri"] == [callback_redirect_uri()]
    assert query["prompt"] == ["consent"]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == [" ".join(ANTIGRAVITY_OAUTH_SCOPES)]
    assert query["state"] and len(query["state"][0]) == 64
    # The published URL carries no secret-shaped state (the state is random),
    # and no exchange happened.
    assert clients.exchange_kwargs == []


@pytest.mark.asyncio
async def test_a_wrong_or_foreign_callback_state_writes_nothing(clients: FakeClients) -> None:
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", "b" * 64)

    assert outcome.status == "error"
    assert outcome.error_code == "state_mismatch"
    assert clients.exchange_kwargs == []
    assert onboarding.requests == []
    # A terminal flow dropped its secrets.
    flow = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id]
    assert flow.state_value == "" and flow.code_verifier == ""


@pytest.mark.asyncio
async def test_a_missing_state_is_a_mismatch_for_the_loopback_flow(clients: FakeClients) -> None:
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345")

    assert outcome.status == "error"
    assert outcome.error_code == "state_mismatch"
    assert clients.exchange_kwargs == []


@pytest.mark.asyncio
async def test_a_matching_state_completes_through_the_antigravity_client(clients: FakeClients, identity: None) -> None:
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()
    flow = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id]
    state, verifier = flow.state_value, flow.code_verifier

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", state)

    assert outcome.status == "success"
    assert outcome.account_key == SUBJECT
    assert outcome.account_created is True
    request = onboarding.requests[0]
    assert request.provider_key == "antigravity"
    assert request.account_key == SUBJECT
    assert request.identity_subject == SUBJECT
    assert request.access_token == ACCESS_TOKEN
    assert request.refresh_token == REFRESH_TOKEN
    assert clients.exchange_kwargs[0]["allow_direct_egress"] is True
    assert clients.exchange_kwargs[0]["code_verifier"] == verifier


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (AntigravityClientError("invalid_grant", "Antigravity authorization code was rejected"), "code_rejected"),
        (AntigravityClientError("access_denied", "Antigravity authorization was denied"), "antigravity_error"),
        (RuntimeError("transport blow-up"), "google_error"),
    ],
)
async def test_exchange_failures_map_to_fixed_terminal_answers(
    clients: FakeClients,
    identity: None,
    error: Exception,
    expected_code: str,
) -> None:
    clients.exchange_results = [error]
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()
    state = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id].state_value

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", state)

    assert outcome.status == "error"
    assert outcome.error_code == expected_code
    assert onboarding.requests == []


@pytest.mark.asyncio
async def test_a_missing_refresh_token_writes_nothing(clients: FakeClients, identity: None) -> None:
    clients.exchange_results = [_tokens(refresh_token=None)]
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()
    state = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id].state_value

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", state)

    assert outcome.status == "error"
    assert outcome.error_code == "missing_refresh"
    assert onboarding.requests == []


@pytest.mark.asyncio
async def test_an_identity_proof_failure_writes_nothing(clients: FakeClients, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.account_providers import gemini_auth

    async def failing_identity(**kwargs: Any) -> GoogleUserIdentity:
        raise GoogleOAuthError("invalid_token", "Google access token was rejected")

    monkeypatch.setattr(gemini_auth, "fetch_google_user_identity", failing_identity)
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()
    state = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id].state_value

    outcome = await service.complete_flow(started.flow_id, "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", state)

    assert outcome.status == "error"
    assert outcome.error_code == "identity_failed"
    assert onboarding.requests == []


@pytest.mark.asyncio
async def test_a_malformed_code_is_refused_before_the_state_gate(clients: FakeClients) -> None:
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    started = await service.start_flow()
    state = antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE._flows[started.flow_id].state_value

    outcome = await service.complete_flow(started.flow_id, "not-a-code", state)

    assert outcome.status == "error"
    assert outcome.error_code == "code_rejected"
    assert clients.exchange_kwargs == []


@pytest.mark.asyncio
async def test_an_unknown_flow_and_the_bounded_store_fail_closed(clients: FakeClients) -> None:
    onboarding = FakeOnboarding()
    service = _service(clients, onboarding)
    with pytest.raises(GeminiSignInFlowUnknownError):
        await service.complete_flow("no-such-flow", "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345", "a" * 64)

    # The provider keeps its own bounded flow store: eight pending flows fill it.
    started = [await service.start_flow() for _ in range(8)]
    assert all(item.flow_id for item in started)
    assert len({item.flow_id for item in started}) == 8
    with pytest.raises(GeminiSignInFlowCapacityError):
        await service.start_flow()
    # The Gemini global store stays untouched by Antigravity sign-ins.
    from app.modules.account_providers import gemini_auth

    assert len(gemini_auth._GEMINI_SIGN_IN_FLOW_STORE._flows) == 0
