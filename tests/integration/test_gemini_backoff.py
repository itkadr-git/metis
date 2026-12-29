from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from sqlalchemy import select

from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonObject
from app.core.utils.sse import format_sse_event
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingAccountsBusy,
    ServingOwner,
    ServingSelection,
)
from app.modules.account_providers.states import ProviderAccountState
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_cache import projects as projects
from tests.integration.test_gemini_project_source import _ALIAS, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _ACCOUNT, _METADATA, _NATIVE, _PROJECT, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import _FakeClock, _seed, _state_of
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event, _part, _result
from tests.unit.test_provider_project_grants import _observe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def clock(case, session_factory, encryptor):
    timer = _FakeClock()
    case.pool = ProviderServingPool(session_factory, encryptor, clock=timer)
    yield timer
    timer.advance(601)


async def _submit(case, selected, *, stream=False, request=None):
    async with _open(case, selected, request or _request(stream, v1=stream)) as exchange:
        assert [frame async for frame in exchange.frames]
        return exchange.projector.completion().payload


@pytest.mark.parametrize("status,delay", [(429, 60), (503, 30)])
async def test_immediate_readmission_is_local_until_expiry(
    case, projects, clock, session_factory, monkeypatch, status, delay
):
    (first, second), _ = projects
    await _limit(session_factory)
    calls = []

    async def provider(request):
        calls.append((request.headers["x-goog-user-project"], request.method))
        if request.method == "GET":
            return web.json_response(_METADATA)
        if len(calls) == 2:
            return web.Response(status=status, text="private-reason")
        return web.json_response(_event({"text": "ok"}) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as refusal:
            await _submit(case, first)
        assert refusal.value.upstream_status_code == status
        with pytest.raises(ModelSourceForwardingError) as blocked:
            await _submit(case, first)
        assert len(calls) == 2
        assert blocked.value.retry_after == str(delay) and blocked.value.upstream_status_code is None
        assert _code(blocked.value) == ("gemini_project_cooldown" if status == 429 else "gemini_owner_cooldown")
        assert (await _submit(case, second))["status"] == "completed"
        clock.advance(delay - 0.1)
        with pytest.raises(ModelSourceForwardingError) as last:
            await _submit(case, first)
        assert last.value.retry_after == "1" and len(calls) == 4
        clock.advance(0.1)
        assert (await _submit(case, first))["status"] == "completed"
    assert [p for p, method in calls if method == "POST"] == [_PROJECT, second.owner.provider_project_id, _PROJECT]
    async with session_factory() as session:
        rows = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert [row.status for row in rows] == ["error", "success", "success"]
        assert sorted(await session.scalars(select(ApiKeyUsageReservation.status))) == [
            "finalized",
            "finalized",
            "released",
        ]


@pytest.fixture
async def sibling(session_factory, encryptor):
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, "sibling", provider_project_id=_PROJECT, access="synthetic-other"
    )
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, ProviderKey.GEMINI, "sibling", _NATIVE)
        row = await repo.get(ProviderKey.GEMINI, "sibling")
        assert row is not None
        owner = ServingOwner.from_grant(
            "gemini", row.account_key, row.last_refresh, row.access_token_encrypted, _PROJECT
        )

    async def approval(selected):
        assert selected == owner
        return _PROJECT

    return GeminiProjectSource(owner, session_factory, approval)


_QUOTA: JsonObject = {
    "code": 429,
    "message": "private-marker",
    "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": "private-id"}]}],
}


@pytest.mark.parametrize(
    "path,delay,code",
    [
        ("lookup", 120, "gemini_quota_exhausted"),
        ("post", 150, "gemini_quota_exhausted"),
        ("json", 120, "gemini_quota_exhausted"),
        ("late", 120, "gemini_quota_exhausted"),
        ("invalid", 60, "gemini_rate_limited"),
        ("oversized", 60, "gemini_rate_limited"),
        ("hint", 600, "gemini_rate_limited"),
    ],
)
async def test_quota_is_shared_across_grants_and_closed_failures(
    case, projects, sibling, clock, monkeypatch, path, delay, code
):
    (first, other), (source_id, _) = projects
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.headers["x-goog-user-project"] != _PROJECT or len(calls) > 2:
            if request.method == "GET":
                return web.json_response(_METADATA)
            return web.json_response(_event({"text": "ok"}) | _USAGE)
        if path == "lookup":
            return web.json_response({"error": _QUOTA}, status=429)
        if request.method == "GET":
            return web.json_response(_METADATA)
        if path == "late":
            events: list[JsonObject] = [_event(_part()), {"error": _QUOTA}]
            return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")
        if path == "json":
            return web.json_response(
                {
                    "error": {
                        "code": 429,
                        "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "QUOTA_EXCEEDED"}],
                    }
                }
            )
        if path == "post":
            return web.json_response({"error": _QUOTA}, status=429, headers={"Retry-After": "150"})
        if path == "oversized":
            return web.json_response({"error": _QUOTA, "description": "x" * 17000}, status=429)
        return web.Response(
            status=429,
            content_type="application/json",
            text="{",
            headers={"Retry-After": "999999999" if path == "hint" else "private-marker"},
        )

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        if path == "late":
            async with _open(case, first, _request(True)) as exchange:
                async for frame in exchange.frames:
                    assert b"private" not in frame and b"function_call" not in frame
                    if b"response.failed" in frame:
                        break
                assert exchange.usage_holder.terminal_failure.code == code
        else:
            with pytest.raises(ModelSourceForwardingError) as original:
                await _submit(case, first)
            assert _code(original.value) == code and "private" not in str(original.value)
            if path == "invalid":
                assert original.value.retry_after is None
        for selected in (sibling, first):
            with pytest.raises(ModelSourceForwardingError) as paused:
                await _submit(case, selected)
            assert _code(paused.value) == "gemini_project_cooldown"
            assert paused.value.retry_after == str(delay)
        assert calls == (["GET"] if path == "lookup" else ["GET", "POST"])
        assert get_source_bulkhead().in_flight(source_id) == 0
        assert (await _submit(case, other))["status"] == "completed"
        clock.advance(delay)
        assert (await _submit(case, sibling))["status"] == "completed"


@pytest.mark.parametrize("status", [429, 503])
async def test_signed_step_stays_with_its_original_grant(case, projects, sibling, clock, monkeypatch, status):
    (first, _), _ = projects
    attempts = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        contents = (await request.json())["contents"]
        attempts.append(len(contents))
        if len(attempts) == 2:
            return web.Response(status=status)
        if len(attempts) == 1:
            return web.json_response(_event(_part()) | _USAGE)
        if len(contents) > 1:
            assert contents[1]["parts"] == [_part()]
        return web.json_response(_event({"text": "ok"}) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        (call,) = (await _submit(case, first))["output"]
        followup = _request(False).model_copy(
            update={"input": [{"role": "user", "content": "hello"}, call, _result(call)]}
        )
        with pytest.raises(ModelSourceForwardingError) as refused:
            await _submit(case, first, request=followup)
        assert refused.value.upstream_status_code == status
        with pytest.raises(ClientPayloadError) as foreign:
            await _submit(case, sibling, request=followup)
        assert foreign.value.code == "invalid_tool_call_history"
        with pytest.raises(ModelSourceForwardingError) as paused:
            await _submit(case, first, request=followup)
        assert paused.value.retry_after == ("60" if status == 429 else "30")
        if status == 503:
            assert (await _submit(case, sibling))["status"] == "completed"
        else:
            with pytest.raises(ModelSourceForwardingError) as shared:
                await _submit(case, sibling)
            assert _code(shared.value) == "gemini_project_cooldown"
        clock.advance(60)
        assert (await _submit(case, first, request=followup))["status"] == "completed"
    assert attempts == ([1, 3, 3] if status == 429 else [1, 3, 1, 3])


@pytest.mark.parametrize("release", ["ok", "retry", "unconfirmed", "failed", "stale", "paused", "health_error"])
async def test_health_waits_for_confirmed_release_and_current_grant(
    case, projects, session_factory, encryptor, clock, monkeypatch, release
):
    (first, _), (source_id, _) = projects
    await _limit(session_factory)
    release_original = ApiKeysService.release_usage_reservation
    events = []
    calls = []

    async def checked_release(self, reservation_id):
        events.append("release")
        assert get_source_bulkhead().in_flight(source_id) == 1
        assert not case.pool.project_cooldown_remaining(_PROJECT, _NATIVE)
        with pytest.raises(ServingAccountsBusy):
            await case.pool.acquire(
                ProviderKey.GEMINI, selection=ServingSelection(exclusive=True, required_owner=first.owner)
            )
        if release == "failed" or (release == "retry" and len(events) == 1):
            raise RuntimeError("write failure")
        if release == "unconfirmed":
            return False
        result = await release_original(self, reservation_id)
        if release == "stale":
            await _seed(
                session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, provider_project_id=_PROJECT, access="replaced"
            )
        if release == "paused":
            async with session_factory() as session:
                await ProviderAccountRepository(session, encryptor).set_state(
                    ProviderKey.GEMINI, _ACCOUNT, ProviderAccountState.PAUSED
                )
        events.append("confirmed")
        return result

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        return web.Response(status=429)

    def broken_health(*args, **kwargs):
        events.append("health_error")
        raise RuntimeError("private-health-marker")

    monkeypatch.setattr(ApiKeysService, "release_usage_reservation", checked_release)
    if release == "health_error":
        monkeypatch.setattr(case.pool, "report_failure", broken_health)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _submit(case, first)
    assert _code(caught.value) == "gemini_rate_limited" and calls == ["GET", "POST"]
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert events.count("release") == (2 if release in ("unconfirmed", "failed", "retry") else 1)
    assert events.count("confirmed") == (0 if release in ("unconfirmed", "failed") else 1)
    if release == "health_error":
        assert events == ["release", "confirmed", "health_error"]
    assert case.pool.project_cooldown_remaining(_PROJECT, _NATIVE).total_seconds() == (
        60 if release in ("ok", "retry") else 0
    )
    clock.advance(601)
    state = await _state_of(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT)
    assert state == (ProviderAccountState.PAUSED if release == "paused" else ProviderAccountState.ACTIVE)
    if release == "paused":
        with pytest.raises(ModelSourceForwardingError) as paused:
            await _submit(case, first)
        assert _code(paused.value) == "gemini_model_unavailable"
    else:
        lease = await case.pool.acquire(
            ProviderKey.GEMINI, selection=ServingSelection(exclusive=True, allowed_account_keys=frozenset({_ACCOUNT}))
        )
        assert lease is not None
        case.pool.release(lease)


async def test_quota_arriving_during_lookup_blocks_generation(
    case, project, sibling, clock, session_factory, monkeypatch
):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    await _limit(session_factory)
    started, resume = asyncio.Event(), asyncio.Event()
    methods = []

    async def provider(request):
        methods.append(request.method)
        if request.method == "GET":
            if len(methods) == 1:
                started.set()
                await resume.wait()
            return web.json_response(_METADATA)
        return web.json_response({"error": _QUOTA}, status=429)

    async def attempt():
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _submit(case, project)
        return caught.value

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with asyncio.TaskGroup() as group:
            waiting = group.create_task(attempt())
            try:
                await asyncio.wait_for(started.wait(), 5)
                with pytest.raises(ModelSourceForwardingError) as refused:
                    await _submit(case, sibling)
                assert _code(refused.value) == "gemini_quota_exhausted"
            finally:
                resume.set()
        assert _code(waiting.result()) == "gemini_project_cooldown"
        assert waiting.result().retry_after == "120"
    assert methods == ["GET", "GET", "POST"]
    assert case.pool.project_cooldown_remaining(_PROJECT, _NATIVE).total_seconds() == 120
    assert get_source_bulkhead().in_flight(source_id) == 0
    async with session_factory() as session:
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["released", "released"]


@pytest.mark.parametrize("failure", ["embedded", "lookup", "content", "malformed", "client"])
async def test_only_confirmed_server_failures_affect_the_account(
    case, project, session_factory, clock, monkeypatch, failure
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _limit(session_factory, exhausted=failure == "client")
    calls = []

    async def provider(request):
        calls.append(request.method)
        if failure == "lookup":
            return web.json_response({"error": {"code": 502}})
        if request.method == "GET":
            return web.json_response(_METADATA)
        if failure == "content":
            return web.json_response({"promptFeedback": {"blockReason": "SAFETY"}})
        if failure == "malformed":
            return web.json_response({"error": {"code": "503"}})
        return web.Response(text=format_sse_event({"error": {"code": 503}}), content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as error:
            await _submit(case, project, stream=failure == "embedded")
    if failure == "client":
        assert _code(error.value) == "rate_limit_exceeded" and not calls
    else:
        assert _code(error.value) == "model_source_response_failed"
        assert calls == (["GET"] if failure == "lookup" else ["GET", "POST"])
    assert not case.pool.project_cooldown_remaining(_PROJECT, _NATIVE)
    expected = 30 if failure in ("lookup", "embedded") else 0
    assert case.pool.cooldown_remaining(ProviderKey.GEMINI, _ACCOUNT).total_seconds() == expected
