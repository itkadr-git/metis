"""Unit coverage for the isolated Grok billing observation client.

Focus: both billing windows through the bounded egress policy (route via
CodexClient, direct egress only on explicit opt-in), partial-window snapshots,
last-success merge by domain, plan/money normalization, bounded/invalid body
rejection, redirect refusal, and credential-free errors on every failure path.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, cast

import aiohttp
import pytest

import app.core.clients.grok_billing as billing_module
from app.core.clients.codex import CodexTransportError
from app.core.clients.grok import (
    GROK_CLI_CHAT_PROXY_BASE_URL,
    GROK_CLI_CLIENT_IDENTIFIER,
    GROK_CLI_CLIENT_VERSION,
    GROK_CLI_TOKEN_AUTH,
    GROK_CLI_USER_AGENT,
)
from app.core.clients.grok_billing import (
    GROK_BILLING_MAX_BYTES,
    GROK_BILLING_MONTHLY_PATH,
    GROK_BILLING_TIMEOUT_SECONDS,
    GROK_BILLING_WEEKLY_PATH,
    GrokBillingSnapshot,
    GrokUpstreamError,
    get_grok_billing_snapshot,
    merge_grok_billing_snapshots,
)
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

TOKEN = "tok_billing_secret"
ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_grok",
    endpoint=ResolvedProxyEndpoint("ep_grok", "socks5", "proxy.test", 1080),
)

WEEKLY_URL = f"{GROK_CLI_CHAT_PROXY_BASE_URL}{GROK_BILLING_WEEKLY_PATH}"
MONTHLY_URL = f"{GROK_CLI_CHAT_PROXY_BASE_URL}{GROK_BILLING_MONTHLY_PATH}"


@pytest.mark.parametrize(
    "value",
    ["2028-02-29", "2027-01-02T03:04Z", "2027-01-02T03:04:05.001-05:30", "2027-01-02T03:04:05+08:00"],
)
def test_period_accepts_calendar_dates_or_explicit_offsets(value: str):
    assert billing_module.billing_period_stamp(f" {value} ") == value


@pytest.mark.parametrize(
    "value", [None, 42, "private", "2027-02-29", "2027-01-02T03:04", "2027-01-02T24:00Z", "2027-01-02T03:04+00:60"]
)
def test_period_rejects_impossible_or_ambiguous_values(value: object):
    assert billing_module.billing_period_stamp(value) is None


WEEKLY_BODY = {
    "config": {
        "currentPeriod": {"type": "weekly", "start": "2026-01-05", "end": "2026-01-12"},
        "creditUsagePercent": 42.5,
        "productUsage": [{"product": "grok-code", "usagePercent": 30.0}],
        "prepaidBalance": {"val": 12.5},
        "onDemandCap": 40,
        "onDemandUsed": "5.5",
    }
}
MONTHLY_BODY = {
    "config": {
        "monthlyLimit": 15000,
        "used": 3750,
        "billingPeriodStart": "2026-01-01",
        "billingPeriodEnd": "2026-01-31",
    }
}


def _snapshot(**overrides: Any) -> GrokBillingSnapshot:
    return GrokBillingSnapshot(**overrides)


# -- fakes ---------------------------------------------------------------------


class _FakeContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    def iter_chunked(self, _size: int) -> AsyncIterator[bytes]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk

    async def read(self, _size: int = -1) -> bytes:
        return b"".join(self._chunks)


class _FakeResponse:
    def __init__(
        self,
        *,
        status: int,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        error_after: BaseException | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {}
        self.content: Any = _FakeContent(chunks or [])
        self.released = 0

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.released += 1
        return False

    async def release(self) -> None:
        self.released += 1


class _FakeSession:
    def __init__(
        self,
        *,
        responses: dict[str, _FakeResponse] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._responses = responses or {}
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self._error is not None:
            raise self._error
        return self._responses[url]


class _SessionLease:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    def __call__(self, _session: Any = None) -> _SessionLease:
        return self

    async def __aenter__(self) -> _FakeSession:
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        return False


class _FakeCodexClient:
    def __init__(self, *, responses: dict[str, _FakeResponse], error: BaseException | None = None) -> None:
        self._responses = responses
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    async def request(self, method: str, url: str, *, route: Any, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, "route": route, **kwargs})
        if self._error is not None:
            raise self._error
        return self._responses[url]

    async def close(self) -> None:
        self.closed += 1


def _install_session(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> None:
    monkeypatch.setattr(billing_module, "lease_http_session", _SessionLease(session))


def _billing_responses(
    *,
    weekly: _FakeResponse,
    monthly: _FakeResponse,
) -> dict[str, _FakeResponse]:
    return {WEEKLY_URL: weekly, MONTHLY_URL: monthly}


def _ok(body: dict[str, Any], *, status: int = 200) -> _FakeResponse:
    return _FakeResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        chunks=[json.dumps(body).encode()],
    )


# -- success paths ---------------------------------------------------------------


async def test_snapshot_reads_both_windows_with_pinned_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY)))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert [call["url"] for call in session.calls] == [WEEKLY_URL, MONTHLY_URL]
    for call in session.calls:
        assert call["headers"] == {
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": GROK_CLI_USER_AGENT,
            "X-XAI-Token-Auth": GROK_CLI_TOKEN_AUTH,
            "x-grok-client-version": GROK_CLI_CLIENT_VERSION,
            "x-grok-client-identifier": GROK_CLI_CLIENT_IDENTIFIER,
        }
        assert call["timeout"] == aiohttp.ClientTimeout(total=GROK_BILLING_TIMEOUT_SECONDS)
        assert call["allow_redirects"] is call["auto_decompress"] is call["raise_for_status"] is False
    assert snapshot == _snapshot(
        plan="SuperGrok",
        usage_percent=42.5,
        used_percent=25.0,
        monthly_limit_cents=15000.0,
        used_cents=3750.0,
        period_start="2026-01-05",
        period_end="2026-01-12",
        billing_period_start="2026-01-01",
        billing_period_end="2026-01-31",
        prepaid_balance=12.5,
        on_demand_cap=40.0,
        on_demand_used=5.5,
        partial=False,
        failed_windows=(),
    )


async def test_snapshot_routes_both_windows_through_borrowed_codex_client() -> None:
    responses = _billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY))
    client = _FakeCodexClient(responses=responses)
    session = _FakeSession()
    _install_session(pytest.MonkeyPatch(), session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, route=ROUTE, codex_client=cast(Any, client))

    assert [call["url"] for call in client.calls] == [WEEKLY_URL, MONTHLY_URL]
    assert all(call["method"] == "GET" and call["route"] is ROUTE for call in client.calls)
    assert all(call["buffer_response"] is False for call in client.calls)
    assert client.closed == 0
    assert all(resp.released == 1 for resp in responses.values())
    assert not session.calls
    assert snapshot.plan == "SuperGrok" and snapshot.usage_percent == 42.5


async def test_snapshot_closes_owned_codex_client(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = _billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY))
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(responses=responses)
        constructed.append(client)
        return client

    monkeypatch.setattr(billing_module, "create_codex_session", object)
    monkeypatch.setattr(billing_module, "CodexClient", _owned_factory)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, route=ROUTE)

    assert snapshot.plan == "SuperGrok"
    assert len(constructed) == 1 and constructed[0].closed == 1


# -- partial windows and merge ---------------------------------------------------


async def test_weekly_only_refresh_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY, status=503)))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.partial is True
    assert snapshot.failed_windows == ("monthly",)
    assert snapshot.usage_percent == 42.5 and snapshot.period_end == "2026-01-12"
    assert snapshot.monthly_limit_cents is None and snapshot.plan is None and snapshot.used_percent is None


async def test_monthly_only_refresh_is_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok(WEEKLY_BODY, status=429), monthly=_ok(MONTHLY_BODY)))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.partial is True
    assert snapshot.failed_windows == ("weekly",)
    assert snapshot.monthly_limit_cents == 15000.0 and snapshot.plan == "SuperGrok"
    assert snapshot.usage_percent is None and snapshot.period_end is None


async def test_transport_failure_of_one_window_does_not_block_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY)))
    original_get = session.get
    attempts: list[str] = []

    def flaky_get(url: str, **kwargs: Any) -> _FakeResponse:
        attempts.append(url)
        if url == WEEKLY_URL:
            raise RuntimeError(f"private transport {TOKEN}")
        return original_get(url, **kwargs)

    monkeypatch.setattr(session, "get", flaky_get)
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.failed_windows == ("weekly",)
    assert snapshot.plan == "SuperGrok" and snapshot.monthly_limit_cents == 15000
    assert attempts == [WEEKLY_URL, MONTHLY_URL]


def test_merge_preserves_previous_domain_after_partial_refresh() -> None:
    previous = _snapshot(
        plan="SuperGrok",
        monthly_limit_cents=15000.0,
        used_cents=1000.0,
        used_percent=10000.0 / 15000.0 * 100,
        billing_period_start="2025-12-01",
        billing_period_end="2025-12-31",
        usage_percent=10.0,
        period_start="2025-12-29",
        period_end="2026-01-04",
    )
    current = _snapshot(
        usage_percent=80.0,
        period_start="2026-01-05",
        period_end="2026-01-12",
        partial=True,
        failed_windows=("monthly",),
    )

    merged = merge_grok_billing_snapshots(previous, current)

    assert merged.usage_percent == 80.0
    assert merged.period_start == "2026-01-05" and merged.period_end == "2026-01-12"
    assert merged.plan == "SuperGrok"
    assert merged.monthly_limit_cents == 15000.0 and merged.used_cents == 1000.0
    assert merged.billing_period_start == "2025-12-01" and merged.billing_period_end == "2025-12-31"
    assert merged.partial is True and merged.failed_windows == ("monthly",)


def test_merge_replaces_whole_domain_on_success_and_handles_previous_none() -> None:
    previous = _snapshot(usage_percent=10.0, period_start="2025-12-29", period_end="2026-01-04", prepaid_balance=1.0)
    current = _snapshot(usage_percent=90.0, period_start="2026-01-05", period_end="2026-01-12")

    merged = merge_grok_billing_snapshots(previous, current)
    assert merged.usage_percent == 90.0 and merged.prepaid_balance is None
    assert merged.partial is False and merged.failed_windows == ()

    from_none = merge_grok_billing_snapshots(None, current)
    assert from_none == _snapshot(usage_percent=90.0, period_start="2026-01-05", period_end="2026-01-12")


def test_merge_applies_plan_change_from_new_monthly_window() -> None:
    previous = _snapshot(plan="SuperGrok", monthly_limit_cents=15000.0, used_percent=25.0)
    current = _snapshot(
        plan="SuperGrok Heavy",
        monthly_limit_cents=150000.0,
        used_cents=30000.0,
        used_percent=20.0,
        billing_period_start="2026-01-01",
        billing_period_end="2026-01-31",
        partial=True,
        failed_windows=("weekly",),
    )

    merged = merge_grok_billing_snapshots(previous, current)

    assert merged.plan == "SuperGrok Heavy" and merged.monthly_limit_cents == 150000.0
    assert merged.used_percent == 20.0
    assert merged.usage_percent is None and merged.period_end is None
    assert merged.partial is True and merged.failed_windows == ("weekly",)


# -- normalization ---------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        (15000, 15000.0),
        ("3750", 3750.0),
        ({"val": 12.5}, 12.5),
        ({"val": "40"}, 40.0),
        ({"val": 12.5, "currency": "usd"}, None),
        ({"amount": 12.5}, None),
        (True, None),
        (None, None),
        ("", None),
        ("not-a-number", None),
        ("nan", None),
        ("inf", None),
    ],
)
async def test_money_value_forms(monkeypatch: pytest.MonkeyPatch, raw: Any, expected: float | None) -> None:
    # ``used`` keeps the window informative even when monthlyLimit is malformed
    # (a window with only unparseable values is a failed window, not zeros).
    body = {"config": {"monthlyLimit": raw, "used": 1}}
    session = _FakeSession(responses=_billing_responses(weekly=_ok(body), monthly=_ok({"config": {}})))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.monthly_limit_cents == expected


@pytest.mark.parametrize(
    "limit,plan",
    [(15000, "SuperGrok"), (150000, "SuperGrok Heavy"), (999, None), ("15000", "SuperGrok"), (None, None)],
)
async def test_plan_resolution_and_change(monkeypatch: pytest.MonkeyPatch, limit: Any, plan: str | None) -> None:
    body = {"config": {"monthlyLimit": limit, "used": 1, "billingPeriodEnd": "2026-01-31"}}
    session = _FakeSession(responses=_billing_responses(weekly=_ok({"config": {}}), monthly=_ok(body)))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.plan == plan


async def test_period_stamps_must_be_bounded_printable_strings(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {
        "config": {
            "currentPeriod": {"start": 1735689600, "end": "2026-01-12"},
            "billingPeriodStart": "x" * 65,
            "billingPeriodEnd": "2026-01-31 ",
        }
    }
    session = _FakeSession(responses=_billing_responses(weekly=_ok(body), monthly=_ok({"config": {}})))
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.period_start is None
    assert snapshot.period_end == "2026-01-12"
    assert snapshot.billing_period_start is None
    assert snapshot.billing_period_end == "2026-01-31"


async def test_non_informative_config_is_a_failed_window(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok({"config": {}}), monthly=_ok({"config": {}})))
    _install_session(monkeypatch, session)

    with pytest.raises(GrokUpstreamError) as err:
        await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)
    assert err.value.code == "invalid_response"
    assert not session.calls or all("billing" in call["url"] for call in session.calls)


# -- failure paths ---------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b'{"config": "nope"}',
        b'{"config": {"monthlyLimit": 1, "monthlyLimit": 2}}',
        b'{"config": {"monthlyLimit": NaN}}',
        b"\xff\xfe invalid utf-8",
    ],
)
async def test_invalid_bodies_fail_that_window(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    session = _FakeSession(
        responses=_billing_responses(
            weekly=_FakeResponse(status=200, headers={"Content-Type": "application/json"}, chunks=[body]),
            monthly=_ok(MONTHLY_BODY),
        )
    )
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.partial is True
    assert snapshot.failed_windows == ("weekly",)
    assert snapshot.monthly_limit_cents == 15000.0


async def test_oversize_body_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    big = b"x" * (GROK_BILLING_MAX_BYTES + 1)
    session = _FakeSession(
        responses=_billing_responses(
            weekly=_FakeResponse(
                status=200, chunks=[big[: GROK_BILLING_MAX_BYTES // 2], big[: GROK_BILLING_MAX_BYTES // 2] + b"x"]
            ),
            monthly=_ok(MONTHLY_BODY),
        )
    )
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.failed_windows == ("weekly",)


async def test_compressed_encoding_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        responses=_billing_responses(
            weekly=_FakeResponse(status=200, headers={"Content-Encoding": "gzip"}, chunks=[b"zzz"]),
            monthly=_ok(MONTHLY_BODY),
        )
    )
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.failed_windows == ("weekly",)


async def test_both_windows_failing_raises_credential_safe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        responses=_billing_responses(
            weekly=_FakeResponse(status=401, headers={"Location": "https://elsewhere.invalid/"}, chunks=[b"secret"]),
            monthly=_FakeResponse(status=503, chunks=[b"down"]),
        )
    )
    _install_session(monkeypatch, session)

    with pytest.raises(GrokUpstreamError) as err:
        await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert (err.value.code, err.value.status_code) == ("invalid_credentials", 401)
    assert TOKEN not in str(err.value) and WEEKLY_URL not in str(err.value) and "secret" not in str(err.value)


async def test_transport_failure_of_both_windows_is_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(error=RuntimeError(f"connect boom {TOKEN} {WEEKLY_URL}"))
    _install_session(monkeypatch, session)

    with pytest.raises(GrokUpstreamError) as err:
        await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert err.value.code == "transport_error"
    assert err.value.message == billing_module.GROK_TRANSPORT_ERROR_MESSAGE
    assert TOKEN not in err.value.message and WEEKLY_URL not in err.value.message


async def test_codex_transport_error_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(responses={}, error=CodexTransportError(f"proxy credential {TOKEN}"))

    with pytest.raises(GrokUpstreamError) as err:
        await get_grok_billing_snapshot(access_token=TOKEN, route=ROUTE, codex_client=cast(Any, client))

    assert err.value.code == "transport_error"
    assert TOKEN not in err.value.message


@pytest.mark.parametrize("status", [301, 302, 307])
async def test_redirects_are_rejected(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    session = _FakeSession(
        responses=_billing_responses(
            weekly=_FakeResponse(
                status=status,
                headers={"Location": "https://elsewhere.invalid/billing"},
                error_after=AssertionError("redirect body was read"),
            ),
            monthly=_ok(MONTHLY_BODY),
        )
    )
    _install_session(monkeypatch, session)

    snapshot = await get_grok_billing_snapshot(access_token=TOKEN, allow_direct_egress=True)

    assert snapshot.failed_windows == ("weekly",)
    assert snapshot.monthly_limit_cents == 15000.0


@pytest.mark.parametrize(
    "token,direct,code",
    [("", True, "invalid_request"), ("bad\r\n", True, "invalid_request"), (TOKEN, False, "transport_error")],
)
async def test_token_and_egress_requirements(
    monkeypatch: pytest.MonkeyPatch, token: str, direct: bool, code: str
) -> None:
    session = _FakeSession(responses=_billing_responses(weekly=_ok(WEEKLY_BODY), monthly=_ok(MONTHLY_BODY)))
    _install_session(monkeypatch, session)

    with pytest.raises(GrokUpstreamError) as err:
        await get_grok_billing_snapshot(access_token=token, allow_direct_egress=direct)

    assert err.value.code == code
    assert not session.calls
