"""Unit tests for the Gemini-owned model-source serving opener.

The transport, the Code Assist setup exchanges, the Google refresh grant and
the project persistence are all replaced at the module seams, so the opener's
account/route/setup/refresh/health discipline runs for real against scripted
attempts: refusal before acquisition, the fixed 503 empty-pool verdict, project
reuse and tier-appropriate onboarding, the one bounded refresh with its
compare-and-set rotation, and the exactly-once settlement table. No database,
no network, no production credentials.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest

import app.modules.model_sources.gemini as gemini_adapter
import app.modules.model_sources.gemini_serving as gemini_serving
from app.core.clients.gemini_code_assist import (
    GeminiCodeAssistStreamEvent,
    GeminiCodeAssistUpstreamError,
    code_assist_operation_from_payload,
    code_assist_response_from_payload,
    code_assist_stream_event_from_payload,
)
from app.core.clients.google_oauth import GoogleTokens
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json
from app.modules.account_providers.descriptors import GEMINI_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.repository import ProviderAccountCredentials
from app.modules.account_providers.serving import ServingFailureKind, ServingLease
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceResponsesCompletion

pytestmark = pytest.mark.unit

UPSTREAM_MODEL = "gemini-3-pro-preview"
PUBLIC_MODEL = "gemini/pro"
ACCESS_PLAIN = "ya29.unit-access-token"
FRESH_ACCESS = "ya29.refreshed-access-token"
REFRESH_PLAIN = "1//unit-google-refresh-token"
ACCOUNT_KEY = "gemini-account-1"
_STORED_PROJECT = "proj-stored-7"

_SERVING_PAYLOAD: dict[str, JsonValue] = {
    "model": UPSTREAM_MODEL,
    "public_model": PUBLIC_MODEL,
    "base_url": None,
    "input": "Reply exactly: OK",
}
_OFFICIAL_METADATA = {
    "ideType": "IDE_UNSPECIFIED",
    "platform": "PLATFORM_UNSPECIFIED",
    "pluginType": "GEMINI",
}


# -- fakes --------------------------------------------------------------------------------------


class _FakeServingPool:
    """Records acquisitions, settlements and rotations for one opener run."""

    def __init__(
        self,
        lease: ServingLease | None,
        *,
        error: Exception | None = None,
        refreshed_lease: ServingLease | None = None,
    ) -> None:
        self._lease = lease
        self._error = error
        self._refreshed_lease = refreshed_lease
        self.acquire_calls: list[Any] = []
        self.settlements: list[str] = []
        self.rotations: list[dict[str, Any]] = []

    async def acquire(self, provider: Any) -> ServingLease | None:
        self.acquire_calls.append(provider)
        if self._error is not None:
            raise self._error
        return self._lease

    def report_success(self, lease: ServingLease) -> None:
        self.settlements.append("success")

    def release(self, lease: ServingLease) -> None:
        self.settlements.append("release")

    def report_failure(self, lease: ServingLease, kind: ServingFailureKind) -> timedelta:
        del lease
        self.settlements.append(f"failure:{kind.value}")
        return timedelta(seconds=30)

    async def report_auth_rejected(self, lease: ServingLease) -> bool:
        del lease
        self.settlements.append("auth_rejected")
        return True

    async def persist_rotation(
        self, lease: ServingLease, *, access_token: str, refresh_token: str | None, access_expires_at: datetime
    ) -> ServingLease | None:
        self.rotations.append(
            {
                "lease": lease,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": access_expires_at,
            }
        )
        return self._refreshed_lease


def _lease(
    *, refresh: str | None = REFRESH_PLAIN, access: str = ACCESS_PLAIN, project: str | None = _STORED_PROJECT
) -> ServingLease:
    return ServingLease(
        provider_key="gemini",
        account_key=ACCOUNT_KEY,
        credentials=ProviderAccountCredentials(access_token=access, refresh_token=refresh, id_token=None),
        expected_access_token_encrypted=b"enc-generation-1",
        expected_last_refresh=datetime(2026, 1, 1),
        provider_project_id=project,
    )


class _FakeRelay:
    """Deterministic stand-in for the bridge's ``stream_generate_content``."""

    def __init__(self, attempts: Sequence[Sequence[Any]]) -> None:
        self.attempts = [list(attempt) for attempt in attempts]
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        def factory(payload: dict[str, JsonValue], **kwargs: Any) -> AsyncIterator[GeminiCodeAssistStreamEvent]:
            fake.calls.append({"payload": payload, **kwargs})
            script = fake.attempts[len(fake.calls) - 1] if len(fake.calls) <= len(fake.attempts) else []

            async def run() -> AsyncIterator[GeminiCodeAssistStreamEvent]:
                try:
                    for item in script:
                        if isinstance(item, BaseException):
                            raise item
                        yield item
                finally:
                    fake.closed += 1

            return run()

        monkeypatch.setattr(gemini_adapter, "stream_generate_content", factory)


class _FakeGenerate:
    """Deterministic stand-in for the bridge's ``generate_content``."""

    def __init__(self, attempts: Sequence[dict[str, JsonValue] | BaseException]) -> None:
        self.attempts = list(attempts)
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        async def call(payload: dict[str, JsonValue], **kwargs: Any) -> Any:
            fake.calls.append({"payload": payload, **kwargs})
            item = fake.attempts[len(fake.calls) - 1] if len(fake.calls) <= len(fake.attempts) else None
            if isinstance(item, BaseException):
                raise item
            assert isinstance(item, dict)
            return code_assist_response_from_payload(item)

        monkeypatch.setattr(gemini_adapter, "generate_content", call)


class _FakeSetup:
    """Scripted ``loadCodeAssist`` / ``onboardUser`` / LRO polling."""

    def __init__(
        self,
        *,
        load_response: dict[str, JsonValue] | None = None,
        load_error: Exception | None = None,
        lro_response: dict[str, JsonValue] | None = None,
        lro_pending: bool = False,
    ) -> None:
        self.load_response = load_response or {}
        self.load_error = load_error
        self.lro_response = lro_response
        self.lro_pending = lro_pending
        self.load_calls: list[dict[str, Any]] = []
        self.onboard_calls: list[dict[str, Any]] = []
        self.poll_calls: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        async def fake_load(payload: dict[str, JsonValue], **kwargs: Any) -> dict[str, JsonValue]:
            fake.load_calls.append({"payload": payload, **kwargs})
            if fake.load_error is not None:
                raise fake.load_error
            return dict(fake.load_response)

        async def fake_onboard(payload: dict[str, JsonValue], **kwargs: Any) -> Any:
            fake.onboard_calls.append({"payload": payload, **kwargs})
            if fake.lro_pending:
                return code_assist_operation_from_payload({"name": "operations/onb-1", "done": False})
            return code_assist_operation_from_payload({"done": True, "response": fake.lro_response})

        async def fake_poll(name: str, **kwargs: Any) -> Any:
            fake.poll_calls.append(name)
            return code_assist_operation_from_payload({"name": name, "done": True, "response": fake.lro_response})

        monkeypatch.setattr(gemini_serving, "load_code_assist", fake_load)
        monkeypatch.setattr(gemini_serving, "onboard_user", fake_onboard)
        monkeypatch.setattr(gemini_serving, "await_code_assist_operation", fake_poll)


class _FakePersist:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        async def persist(lease: ServingLease, project_id: str) -> bool:
            fake.calls.append({"lease": lease, "project": project_id})
            return True

        monkeypatch.setattr(gemini_serving, "_persist_provider_project", persist)


class _FakeRefresh:
    def __init__(self, *, tokens: GoogleTokens | None = None, error: Exception | None = None) -> None:
        self.tokens = tokens
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        async def refresh(**kwargs: Any) -> GoogleTokens:
            fake.calls.append(kwargs)
            if fake.error is not None:
                raise fake.error
            assert fake.tokens is not None
            return fake.tokens

        monkeypatch.setattr(gemini_serving, "refresh_google_tokens", refresh)


def _route_resolver(recorder: list[int] | None = None, *, error: Exception | None = None) -> Any:
    async def resolve(*args: Any, **kwargs: Any) -> None:
        if recorder is not None:
            recorder.append(1)
        del args, kwargs
        if error is not None:
            raise error
        return None

    return resolve


def _wrapped(
    text: str | None = "hi",
    *,
    finish: str | None = None,
    usage: dict[str, JsonValue] | None = None,
    blocked: str | None = None,
) -> dict[str, JsonValue]:
    response: dict[str, JsonValue] = {}
    parts: list[JsonValue] = []
    if text is not None:
        parts.append({"text": text})
    candidate: dict[str, JsonValue] = {"index": 0}
    if parts:
        candidate["content"] = {"role": "model", "parts": parts}
    if finish is not None:
        candidate["finishReason"] = finish
    response["candidates"] = [candidate]
    if usage is not None:
        response["usageMetadata"] = usage
    if blocked is not None:
        response["promptFeedback"] = {"blockReason": blocked}
    return {"response": response, "traceId": "trace-1"}


def _event(wrapped: dict[str, JsonValue]) -> GeminiCodeAssistStreamEvent:
    return code_assist_stream_event_from_payload(wrapped)


_SUCCESS_ATTEMPT = [
    _event(_wrapped("hello ")),
    _event(_wrapped(text=None, finish="STOP", usage={"promptTokenCount": 11, "candidatesTokenCount": 7})),
]
_COMPLETED_WRAPPED = _wrapped("final answer", finish="STOP", usage={"promptTokenCount": 4, "candidatesTokenCount": 2})
_BLOCKED_WRAPPED = _wrapped(text=None, blocked="SAFETY", usage={"promptTokenCount": 5})


async def _collect(body: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in body]


def _frames(chunks: list[bytes]) -> list[str]:
    decoded = b"".join(chunks).decode("utf-8")
    return [
        event_type
        for block in decoded.split("\n\n")
        if block.strip() and (event_type := extract_sse_event_type(block)) is not None
    ]


def _error(exc: ModelSourceForwardingError) -> Mapping[str, JsonValue]:
    error = exc.payload["error"]
    assert is_json_mapping(error)
    return error


async def _open_stream(
    pool: _FakeServingPool,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, JsonValue] | None = None,
    *,
    relay: _FakeRelay | None = None,
    setup: _FakeSetup | None = None,
    persist: _FakePersist | None = None,
    refresh: _FakeRefresh | None = None,
    route_error: Exception | None = None,
) -> Any:
    if relay is not None:
        relay.install(monkeypatch)
    monkeypatch.setattr(gemini_serving, "_pool", pool)
    monkeypatch.setattr(gemini_serving, "resolve_upstream_route", _route_resolver(error=route_error))
    if setup is not None:
        setup.install(monkeypatch)
    if persist is not None:
        persist.install(monkeypatch)
    if refresh is not None:
        refresh.install(monkeypatch)
    return await gemini_serving.open_gemini_source_stream(dict(_SERVING_PAYLOAD if payload is None else payload))


async def _open_completion(
    pool: _FakeServingPool,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, JsonValue] | None = None,
    *,
    generate: _FakeGenerate | None = None,
    setup: _FakeSetup | None = None,
    persist: _FakePersist | None = None,
    refresh: _FakeRefresh | None = None,
) -> SourceResponsesCompletion:
    if generate is not None:
        generate.install(monkeypatch)
    monkeypatch.setattr(gemini_serving, "_pool", pool)
    monkeypatch.setattr(gemini_serving, "resolve_upstream_route", _route_resolver())
    if setup is not None:
        setup.install(monkeypatch)
    if persist is not None:
        persist.install(monkeypatch)
    if refresh is not None:
        refresh.install(monkeypatch)
    return await gemini_serving.open_gemini_source_completion(dict(_SERVING_PAYLOAD if payload is None else payload))


# -- acquisition discipline ---------------------------------------------------------------------


async def test_refusal_rejects_the_payload_before_acquiring(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, {**_SERVING_PAYLOAD, "tools": [{"type": "web_search"}]}, relay=relay)
    assert _error(excinfo.value)["code"] == "model_source_tools_unsupported"
    assert excinfo.value.status_code == 400
    assert pool.acquire_calls == []
    assert relay.calls == []


async def test_only_gemini_accounts_are_acquired(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    assert pool.acquire_calls == [GEMINI_PROVIDER]
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"


async def test_empty_pool_answers_503_without_a_route_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(None)
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    route_probe: list[int] = []
    monkeypatch.setattr(gemini_serving, "_pool", pool)
    monkeypatch.setattr(gemini_serving, "resolve_upstream_route", _route_resolver(route_probe))
    relay.install(monkeypatch)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await gemini_serving.open_gemini_source_stream(dict(_SERVING_PAYLOAD))
    assert excinfo.value.status_code == 503
    assert _error(excinfo.value)["code"] == "gemini_no_active_account"
    assert route_probe == []
    assert relay.calls == []


async def test_undecryptable_credentials_answer_the_fixed_credential_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease(), error=AccountProviderError("cannot decrypt"))
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch)
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert excinfo.value.status_code == 502
    assert "cannot decrypt" not in str(excinfo.value.payload)


async def test_broken_egress_settles_release_and_answers_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(
            pool, monkeypatch, relay=relay, route_error=RuntimeError("resolver configuration unreadable")
        )
    error = _error(excinfo.value)
    assert error["code"] == "model_source_unreachable"
    assert excinfo.value.status_code == 502
    assert pool.settlements == ["release"]
    assert relay.calls == []


async def test_lost_model_mapping_fails_closed_before_the_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    payload = {key: value for key, value in _SERVING_PAYLOAD.items() if key != "public_model"}
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, payload, relay=relay)
    error = _error(excinfo.value)
    assert error["code"] == "invalid_upstream_response"
    assert pool.settlements == ["release"]
    assert relay.calls == []


# -- stream success and the settlement table -----------------------------------------------------


async def test_stream_success_credits_the_account_and_reuses_the_stored_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup()
    stream = await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert setup.load_calls == []
    assert relay.calls[0]["payload"]["project"] == _STORED_PROJECT
    assert relay.calls[0]["allow_direct_egress"] is True
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"
    assert pool.settlements == ["success"]


async def test_stream_success_reports_the_public_model_not_the_upstream_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    decoded = b"".join(await _collect(stream.body)).decode("utf-8")
    first_block = decoded.split("\n\n")[0]
    created = parse_sse_data_json(first_block)
    assert is_json_mapping(created)
    created_response = created["response"]
    assert is_json_mapping(created_response)
    assert created_response["model"] == PUBLIC_MODEL
    assert UPSTREAM_MODEL not in decoded


async def test_mid_stream_client_departure_settles_release(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    async for _chunk in stream.body:
        break
    # The dispatch consumer closes the body iterator it was iterating (the
    # ASGI teardown): the settlement wrapper's finally settles release; the
    # stream's latch then releases the relay exactly once.
    await stream.body.aclose()
    await stream.aclose()
    assert pool.settlements == ["release"]
    assert relay.closed == 1


async def test_never_started_stream_settles_release(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    await stream.aclose()
    assert pool.settlements == ["release"]
    assert relay.closed == 1


async def test_content_filter_terminal_settles_release(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([[_event(_BLOCKED_WRAPPED)]])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.incomplete"
    assert pool.settlements == ["release"]


async def test_max_tokens_terminal_still_credits_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([[_event(_wrapped("capped", finish="MAX_TOKENS", usage={"promptTokenCount": 3}))]])
    stream = await _open_stream(pool, monkeypatch, relay=relay)
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.incomplete"
    assert pool.settlements == ["success"]


async def test_rate_limit_cools_the_account_without_a_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([[GeminiCodeAssistUpstreamError("rate_limited", "fixed", 429)]])
    refresh = _FakeRefresh(tokens=GoogleTokens(FRESH_ACCESS, REFRESH_PLAIN, datetime(2026, 3, 1, 12), None))
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    error = _error(excinfo.value)
    assert error["code"] == "gemini_rate_limited"
    assert excinfo.value.status_code == 429
    assert pool.settlements == ["failure:rate_limited"]
    assert refresh.calls == []


async def test_quota_exhaustion_cools_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([[GeminiCodeAssistUpstreamError("quota_exhausted", "fixed", 429)]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay)
    assert _error(excinfo.value)["code"] == "gemini_quota_exhausted"
    assert excinfo.value.status_code == 429
    assert pool.settlements == ["failure:quota_exhausted"]


async def test_transport_failure_is_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay([[GeminiCodeAssistUpstreamError("transport_error", "fixed", None)]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay)
    assert _error(excinfo.value)["code"] == "model_source_unreachable"
    assert pool.settlements == ["failure:transient"]


# -- project setup -------------------------------------------------------------------------------


async def test_setup_discovers_and_persists_the_current_tier_project(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(
        load_response={"currentTier": {"id": "standard-tier"}, "cloudaicompanionProject": "proj-discovered-9"}
    )
    persist = _FakePersist()
    stream = await _open_stream(pool, monkeypatch, relay=relay, setup=setup, persist=persist)
    assert setup.load_calls[0]["payload"] == {"metadata": _OFFICIAL_METADATA}
    assert persist.calls == [{"lease": persist.calls[0]["lease"], "project": "proj-discovered-9"}]
    assert relay.calls[0]["payload"]["project"] == "proj-discovered-9"
    assert setup.onboard_calls == []
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"
    assert pool.settlements == ["success"]


async def test_current_tier_without_a_project_answers_project_required(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(load_response={"currentTier": {"id": "standard-tier"}})
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert _error(excinfo.value)["code"] == "gemini_project_required"
    assert pool.settlements == ["release"]
    assert setup.onboard_calls == []
    assert relay.calls == []


async def test_free_tier_onboards_without_a_project_and_polls_the_lro(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(
        load_response={"allowedTiers": [{"id": "free-tier", "isDefault": True}]},
        lro_pending=True,
        lro_response={"cloudaicompanionProject": {"id": "proj-free-3"}},
    )
    persist = _FakePersist()
    stream = await _open_stream(pool, monkeypatch, relay=relay, setup=setup, persist=persist)
    onboard_payload = setup.onboard_calls[0]["payload"]
    assert onboard_payload["tierId"] == "free-tier"
    assert "cloudaicompanionProject" not in onboard_payload
    assert "duetProject" not in onboard_payload["metadata"]
    assert setup.poll_calls == ["operations/onb-1"]
    assert persist.calls[0]["project"] == "proj-free-3"
    assert relay.calls[0]["payload"]["project"] == "proj-free-3"
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"
    assert pool.settlements == ["success"]


async def test_free_tier_onboarding_without_a_returned_project_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(load_response={"allowedTiers": [{"id": "free-tier", "isDefault": True}]}, lro_pending=True)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert _error(excinfo.value)["code"] == "gemini_project_required"
    assert pool.settlements == ["release"]
    assert relay.calls == []


async def test_non_free_onboarding_requires_a_really_available_project(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(load_response={"allowedTiers": [{"id": "standard-tier", "isDefault": True}]})
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert _error(excinfo.value)["code"] == "gemini_project_required"
    assert pool.settlements == ["release"]
    assert setup.onboard_calls == []


async def test_missing_tier_information_falls_back_to_the_project_requiring_legacy_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease(project=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(load_response={})
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert _error(excinfo.value)["code"] == "gemini_project_required"
    assert setup.onboard_calls == []


async def test_setup_credential_rejection_without_refresh_settles_reauth(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None, refresh=None))
    relay = _FakeRelay([_SUCCESS_ATTEMPT])
    setup = _FakeSetup(load_error=GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401))
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, setup=setup)
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert pool.settlements == ["auth_rejected"]


# -- the one bounded refresh ----------------------------------------------------------------------


_REFRESH_TOKENS = GoogleTokens(FRESH_ACCESS, REFRESH_PLAIN, datetime(2026, 3, 1, 12, 0, 0), None)


def _refreshed_lease() -> ServingLease:
    return ServingLease(
        provider_key="gemini",
        account_key=ACCOUNT_KEY,
        credentials=ProviderAccountCredentials(access_token=FRESH_ACCESS, refresh_token=REFRESH_PLAIN, id_token=None),
        expected_access_token_encrypted=b"enc-generation-2",
        expected_last_refresh=datetime(2026, 1, 2),
        provider_project_id=_STORED_PROJECT,
    )


async def test_credential_rejection_refreshes_once_persists_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(), refreshed_lease=_refreshed_lease())
    relay = _FakeRelay(
        [
            [GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)],
            _SUCCESS_ATTEMPT,
        ]
    )
    refresh = _FakeRefresh(tokens=_REFRESH_TOKENS)
    stream = await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    assert refresh.calls == [{"refresh_token": REFRESH_PLAIN, "route": None, "allow_direct_egress": True}]
    assert len(pool.rotations) == 1
    rotation = pool.rotations[0]
    assert rotation["access_token"] == FRESH_ACCESS
    assert rotation["expires_at"] == datetime(2026, 3, 1, 12, 0, 0)
    assert relay.calls[0]["access_token"] == ACCESS_PLAIN
    assert relay.calls[1]["access_token"] == FRESH_ACCESS
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"
    assert pool.settlements == ["release", "success"]


async def test_refresh_without_an_expiry_fact_persists_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay(
        [
            [GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)],
            _SUCCESS_ATTEMPT,
        ]
    )
    refresh = _FakeRefresh(tokens=GoogleTokens(FRESH_ACCESS, REFRESH_PLAIN, None, None))
    stream = await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    assert pool.rotations == []
    assert relay.calls[1]["access_token"] == FRESH_ACCESS
    frames = _frames(await _collect(stream.body))
    assert frames[-1] == "response.completed"
    assert pool.settlements == ["release", "success"]


async def test_refresh_cas_conflict_answers_the_safe_error_and_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(), refreshed_lease=None)
    relay = _FakeRelay(
        [
            [GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)],
            _SUCCESS_ATTEMPT,
        ]
    )
    refresh = _FakeRefresh(tokens=_REFRESH_TOKENS)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    error = _error(excinfo.value)
    assert error["code"] == "model_source_credentials_error"
    assert excinfo.value.status_code == 502
    assert len(pool.rotations) == 1
    assert pool.settlements == ["release", "release"]
    assert FRESH_ACCESS not in str(excinfo.value.payload)


async def test_failed_refresh_exchange_settles_reauth_and_answers_502(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    relay = _FakeRelay(
        [
            [GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)],
            _SUCCESS_ATTEMPT,
        ]
    )
    refresh = _FakeRefresh(error=RuntimeError("token endpoint unreachable"))
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    error = _error(excinfo.value)
    assert error["code"] == "model_source_credentials_error"
    assert excinfo.value.status_code == 502
    assert "token endpoint" not in str(excinfo.value.payload)
    assert REFRESH_PLAIN not in str(excinfo.value.payload)
    assert pool.settlements == ["release", "auth_rejected"]
    assert relay.closed == 1


async def test_second_rejection_settles_reauth_without_another_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(), refreshed_lease=_refreshed_lease())
    relay = _FakeRelay(
        [
            [GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)],
            [GeminiCodeAssistUpstreamError("credential_forbidden", "fixed", 403)],
        ]
    )
    refresh = _FakeRefresh(tokens=_REFRESH_TOKENS)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open_stream(pool, monkeypatch, relay=relay, refresh=refresh)
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert len(refresh.calls) == 1
    assert len(pool.rotations) == 1
    assert pool.settlements == ["release", "auth_rejected"]


# -- the non-streaming native completion ----------------------------------------------------------


async def test_completion_serves_one_complete_response_and_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    generate = _FakeGenerate([_COMPLETED_WRAPPED])
    completion = await _open_completion(pool, monkeypatch, generate=generate)
    assert completion.payload["status"] == "completed"
    assert completion.payload["model"] == PUBLIC_MODEL
    assert completion.payload["output_text"] == "final answer"
    assert completion.usage is not None and completion.usage.input_tokens == 4
    assert generate.calls[0]["payload"]["project"] == _STORED_PROJECT
    assert pool.settlements == ["success"]


async def test_completion_content_filter_settles_release(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    generate = _FakeGenerate([_BLOCKED_WRAPPED])
    completion = await _open_completion(pool, monkeypatch, generate=generate)
    assert completion.payload["status"] == "incomplete"
    assert completion.payload["incomplete_details"] == {"reason": "content_filter"}
    assert pool.settlements == ["release"]


async def test_completion_refreshes_retries_and_credits_once(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(), refreshed_lease=_refreshed_lease())
    generate = _FakeGenerate([GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401), _COMPLETED_WRAPPED])
    refresh = _FakeRefresh(tokens=_REFRESH_TOKENS)
    completion = await _open_completion(pool, monkeypatch, generate=generate, refresh=refresh)
    assert completion.payload["status"] == "completed"
    assert len(generate.calls) == 2
    assert generate.calls[0]["access_token"] == ACCESS_PLAIN
    assert generate.calls[1]["access_token"] == FRESH_ACCESS
    assert pool.settlements == ["release", "success"]


async def test_completion_setup_discovery_persists_the_project(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease(project=None))
    generate = _FakeGenerate([_COMPLETED_WRAPPED])
    setup = _FakeSetup(load_response={"currentTier": {"id": "standard-tier"}, "cloudaicompanionProject": "proj-c-4"})
    persist = _FakePersist()
    completion = await _open_completion(pool, monkeypatch, generate=generate, setup=setup, persist=persist)
    assert completion.payload["status"] == "completed"
    assert persist.calls[0]["project"] == "proj-c-4"
    assert generate.calls[0]["payload"]["project"] == "proj-c-4"
    assert pool.settlements == ["success"]
