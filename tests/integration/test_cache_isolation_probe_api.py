"""Operator cache diagnostics against stubs and a loopback SSE provider."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from app.core import conversation_archive
from app.core.clients import proxy as proxy_client
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.openai.requests import ResponsesRequest
from app.core.rate_limiter.db_rate_limiter import DatabaseRateLimiter
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.cache_isolation_probe import api as probe_api
from app.modules.cache_isolation_probe import service as probe_service
from app.modules.cache_isolation_probe.sender import ProbeSendResult
from app.modules.cache_isolation_probe.service import CacheIsolationProbeService

pytestmark = pytest.mark.integration

_INPUT_TOKENS = 28_168
_HIT_TOKENS = 28_032


async def _create_accounts(count: int, *, status: AccountStatus = AccountStatus.ACTIVE) -> None:
    encryptor = TokenEncryptor()
    async with SessionLocal() as session:
        repo = AccountsRepository(session)
        for index in range(count):
            account_id = f"probe-{index:02d}"
            await repo.upsert(
                Account(
                    id=account_id,
                    chatgpt_account_id=account_id,
                    email=f"{account_id}@example.com",
                    plan_type="plus",
                    access_token_encrypted=encryptor.encrypt(f"access-{account_id}"),
                    refresh_token_encrypted=encryptor.encrypt(f"refresh-{account_id}"),
                    id_token_encrypted=encryptor.encrypt(f"id-{account_id}"),
                    last_refresh=utcnow(),
                    status=status,
                    deactivation_reason=None,
                )
            )


class _StubSender:
    def __init__(self, *, cross_account_hit: bool = True) -> None:
        self.cross_account_hit = cross_account_hit
        self.calls: list[str] = []

    async def send(self, account_id: str, *, model: str, prefix: str, tool_input=None) -> ProbeSendResult:
        del model, prefix, tool_input
        self.calls.append(account_id)
        cached = _HIT_TOKENS if (self.cross_account_hit or account_id.endswith("00")) else 0
        return ProbeSendResult(ok=True, latency_ms=900, input_tokens=_INPUT_TOKENS, cached_tokens=cached)


@pytest.fixture
def stub_sender(app_instance, monkeypatch) -> Iterator[_StubSender]:
    sender = _StubSender()
    service = CacheIsolationProbeService(sender=sender)
    monkeypatch.setattr(probe_service, "default_probe_model", lambda: "gpt-probe")
    app_instance.dependency_overrides[probe_api.get_cache_isolation_probe_service] = lambda: service
    yield sender
    app_instance.dependency_overrides.pop(probe_api.get_cache_isolation_probe_service, None)


@pytest.fixture(autouse=True)
def fresh_rate_limit_budget(app_instance, monkeypatch):
    """Each test gets its own limiter ``type`` so the shared hourly budget of
    one test does not leak into the next."""

    limiter = DatabaseRateLimiter(max_attempts=3, window_seconds=3600, type=f"probe_{utcnow().timestamp()}")
    app_instance.dependency_overrides[probe_api.get_cache_isolation_probe_rate_limiter] = lambda: limiter
    monkeypatch.setattr(probe_api, "get_cache_isolation_probe_rate_limiter", lambda: limiter)
    yield limiter
    app_instance.dependency_overrides.pop(probe_api.get_cache_isolation_probe_rate_limiter, None)


async def test_plan_prices_the_run_and_reports_pool_health(async_client, stub_sender) -> None:
    await _create_accounts(6)

    response = await async_client.get("/api/diagnostics/cache-isolation-probe")

    assert response.status_code == 200
    body = response.json()
    assert body["seedAccount"]["accountId"] == "probe-00"
    # Every candidate, capped at five, so the dashboard can reprice a different
    # sibling count without another round trip.
    assert [account["accountId"] for account in body["availableOtherAccounts"]] == [
        "probe-01",
        "probe-02",
        "probe-03",
        "probe-04",
        "probe-05",
    ]
    # The totals still describe the default selection of four siblings.
    assert body["totalCalls"] == 7
    assert body["estimatedTotalInputTokens"] == body["estimatedInputTokensPerCall"] * 7
    assert body["maxSeedRepetitions"] == 5
    assert body["maxOtherAccounts"] == 5
    assert body["pressure"]["underPressure"] is False
    assert stub_sender.calls == []


async def test_run_without_confirmation_spends_nothing(async_client, stub_sender) -> None:
    await _create_accounts(6)

    response = await async_client.post("/api/diagnostics/cache-isolation-probe/run", json={"confirm": False})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "cache_probe_confirmation_required"
    assert stub_sender.calls == []


async def test_run_with_no_body_at_all_spends_nothing(async_client, stub_sender) -> None:
    await _create_accounts(6)

    response = await async_client.post("/api/diagnostics/cache-isolation-probe/run")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "cache_probe_confirmation_required"
    assert stub_sender.calls == []


async def test_confirmed_run_returns_the_result_table(async_client, stub_sender) -> None:
    await _create_accounts(6)

    response = await async_client.post(
        "/api/diagnostics/cache-isolation-probe/run",
        json={"confirm": True, "seedRepetitions": 2, "otherAccountCount": 3},
    )

    assert response.status_code == 200
    body = response.json()
    assert [call["sequence"] for call in body["calls"]] == [1, 2, 3, 4, 5]
    assert [call["role"] for call in body["calls"]] == ["seed", "seed", "other", "other", "other"]
    assert [call["accountId"] for call in body["calls"]] == [
        "probe-00",
        "probe-00",
        "probe-01",
        "probe-02",
        "probe-03",
    ]
    assert all(call["cachedTokens"] == _HIT_TOKENS for call in body["calls"])
    assert body["crossAccountHit"] is True
    assert body["verdict"] == "cross_account_sharing"
    assert stub_sender.calls == ["probe-00", "probe-00", "probe-01", "probe-02", "probe-03"]


async def test_counts_beyond_the_cap_are_rejected_before_any_call(async_client, stub_sender) -> None:
    await _create_accounts(8)

    response = await async_client.post(
        "/api/diagnostics/cache-isolation-probe/run",
        json={"confirm": True, "seedRepetitions": 9, "otherAccountCount": 9},
    )

    assert response.status_code == 422
    assert stub_sender.calls == []


async def test_a_pressured_pool_refuses_the_run(async_client, stub_sender) -> None:
    await _create_accounts(6)
    async with SessionLocal() as session:
        repo = AccountsRepository(session)
        for account_id in ("probe-04", "probe-05"):
            account = await repo.get_by_id_fresh(account_id)
            assert account is not None
            account.status = AccountStatus.RATE_LIMITED
        await session.commit()

    response = await async_client.post("/api/diagnostics/cache-isolation-probe/run", json={"confirm": True})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "pool_under_pressure"
    assert stub_sender.calls == []


async def test_a_pool_too_small_to_answer_the_question_refuses(async_client, stub_sender) -> None:
    await _create_accounts(1)

    response = await async_client.post("/api/diagnostics/cache-isolation-probe/run", json={"confirm": True})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "insufficient_eligible_accounts"
    assert stub_sender.calls == []


async def test_the_hourly_budget_is_shared_not_per_caller(async_client, stub_sender) -> None:
    await _create_accounts(6)
    payload = {"confirm": True, "seedRepetitions": 1, "otherAccountCount": 1}

    for _ in range(3):
        assert (await async_client.post("/api/diagnostics/cache-isolation-probe/run", json=payload)).status_code == 200

    throttled = await async_client.post("/api/diagnostics/cache-isolation-probe/run", json=payload)

    assert throttled.status_code == 429
    assert len(stub_sender.calls) == 6


async def test_an_unconfirmed_run_does_not_consume_the_budget(async_client, stub_sender) -> None:
    await _create_accounts(6)

    for _ in range(5):
        await async_client.post("/api/diagnostics/cache-isolation-probe/run", json={"confirm": False})
    accepted = await async_client.post(
        "/api/diagnostics/cache-isolation-probe/run",
        json={"confirm": True, "seedRepetitions": 1, "otherAccountCount": 1},
    )

    assert accepted.status_code == 200


_PLAN = "/api/diagnostics/cache-isolation-probe"
_COMPARE = f"{_PLAN}/tool-comparison"
_CONFIRM = {"confirm": True, "expectedAccountId": "probe-00", "expectedModel": "gpt-probe"}


async def test_tool_comparison_plan_and_shared_confirmation_budget(async_client, stub_sender):
    await _create_accounts(3)
    plan = (await async_client.get(_PLAN)).json()
    comparison = plan["toolComparison"]
    assert comparison["totalCalls"] == 8 and comparison["comparisonsPerSeries"] == 2
    assert comparison["estimatedTotalInputTokens"] > plan["estimatedInputTokensPerCall"] * 8
    for payload in ({}, {**_CONFIRM, "confirm": False}, {**_CONFIRM, "confirm": 1}, {**_CONFIRM, "confirm": "true"}):
        assert (await async_client.post(_COMPARE, json=payload)).status_code in (400, 422)
    for payload in ({**_CONFIRM, "expectedModel": "another"}, {**_CONFIRM, "expectedAccountId": "probe-01"}):
        refused = await async_client.post(_COMPARE, json=payload)
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "cache_probe_plan_changed"
    assert stub_sender.calls == []
    for _ in range(2):
        assert (await async_client.post(f"{_PLAN}/run", json={"confirm": True})).status_code == 200
    stub_sender.calls.clear()
    assert (await async_client.post(_COMPARE, json=_CONFIRM)).status_code == 200
    assert stub_sender.calls == ["probe-00"] * 8
    assert (await async_client.post(f"{_PLAN}/run", json={"confirm": True})).status_code == 429
    assert (await async_client.post(_COMPARE, json=_CONFIRM)).status_code == 429
    assert len(stub_sender.calls) == 8


async def test_tool_comparison_measures_provider_samples_and_preserves_order(
    async_client, stub_sender, monkeypatch, caplog
):
    from app.modules.cache_isolation_probe.prefix import PROBE_INSTRUCTIONS

    await _create_accounts(3)
    samples = [(1000, 999), (1000, 800), (2000, None), (1000, -1), (1000, 999), (1000, 1001), (500, 0), (4000, 0)]
    prefixes = []
    tools = []
    audit = Mock()
    monkeypatch.setattr(probe_api.AuditService, "log_async", audit)
    monkeypatch.setattr(conversation_archive, "resolve_archive_enabled", lambda *a, **kw: True)

    async def send(account_id, *, model, prefix, tool_input):
        assert model == "gpt-probe" and account_id == "probe-00"
        assert not conversation_archive.archive_enabled()
        size, cached = samples[len(tools)]
        prefixes.append(prefix)
        tools.append(tool_input.tools)
        return ProbeSendResult(ok=True, latency_ms=1, input_tokens=size, cached_tokens=cached)

    monkeypatch.setattr(stub_sender, "send", send)
    response = await async_client.post(_COMPARE, json=_CONFIRM)
    assert response.status_code == 200
    body = response.json()
    assert body["totalCalls"] == len(tools) == 8 and body["stoppedReason"] is None
    assert len(set(prefixes)) == 2 and prefixes[:4] == [prefixes[0]] * 4 and prefixes[4:] == [prefixes[4]] * 4
    encoded = [json.dumps(declarations) for declarations in tools]
    assert encoded[0] == encoded[1] == encoded[4] == encoded[7]
    assert tools[2] == tools[0] and encoded[2] == encoded[6] != encoded[0]
    assert tools[3] != tools[0] and encoded[3] == encoded[5]
    assert [row["change"] for row in body["series"]] == ["unchanged", "reordered", "changed"]
    assert [
        (row["attempted"], row["measured"], row["cachedTokens"], row["inputTokens"], row["cacheHitRatio"])
        for row in body["series"]
    ] == [(2, 2, 800, 5000, 0.16), (2, 1, 0, 500, 0), (2, 0, 0, 0, None)]
    assert conversation_archive.archive_enabled()
    audit.assert_called_once()
    emitted = response.text + caplog.text + str(audit.call_args)
    for marker in (PROBE_INSTRUCTIONS, tools[0][0]["name"], prefixes[0].splitlines()[0], prefixes[4].splitlines()[0]):
        assert marker not in emitted


async def test_tool_comparison_stops_when_seed_paused(async_client, stub_sender, monkeypatch):
    await _create_accounts(4)

    async def send(account_id, **kwargs):
        stub_sender.calls.append(account_id)
        if len(stub_sender.calls) == 2:
            assert (await async_client.post(f"/api/accounts/{account_id}/pause")).status_code == 200
        return ProbeSendResult(ok=True, latency_ms=1, input_tokens=100, cached_tokens=80)

    monkeypatch.setattr(stub_sender, "send", send)
    response = await async_client.post(_COMPARE, json=_CONFIRM)
    assert response.status_code == 200 and response.json()["stoppedReason"] == "account_unavailable"
    assert response.json()["totalCalls"] == 2 and response.json()["series"][0]["cacheHitRatio"] == 0.8
    assert stub_sender.calls == ["probe-00", "probe-00"]


async def test_tool_comparison_failure_is_private_and_ends_the_run(async_client, stub_sender, monkeypatch, caplog):
    await _create_accounts(3)

    async def fail(account_id, **kwargs):
        stub_sender.calls.append(account_id)
        raise RuntimeError("synthetic-private-exception")

    monkeypatch.setattr(stub_sender, "send", fail)
    response = await async_client.post(_COMPARE, json=_CONFIRM)
    assert response.status_code == 200 and response.json()["stoppedReason"] == "call_failed"
    assert response.json()["totalCalls"] == 1 and stub_sender.calls == ["probe-00"]
    assert all(row["attempted"] == 0 and row["cacheHitRatio"] is None for row in response.json()["series"])
    assert "synthetic-private-exception" not in response.text + caplog.text


async def test_tool_comparison_refuses_pressure_and_shares_run_lock(async_client, stub_sender):
    await _create_accounts(4)
    async with probe_service._run_lock:
        refused = await async_client.post(_COMPARE, json=_CONFIRM)
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "probe_already_running"
    async with SessionLocal() as db:
        account = await db.get(Account, "probe-02")
        assert account is not None
        account.status = AccountStatus.QUOTA_EXCEEDED
        await db.commit()
    refused = await async_client.post(_COMPARE, json=_CONFIRM)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "pool_under_pressure"
    assert stub_sender.calls == []


async def test_tool_comparison_cancellation_restores_lock_and_archive(stub_sender, monkeypatch):

    await _create_accounts(3)
    monkeypatch.setattr(conversation_archive, "resolve_archive_enabled", lambda *a, **kw: True)
    started = asyncio.Event()
    closed = asyncio.Event()

    async def pending(account_id, **kwargs):
        stub_sender.calls.append(account_id)
        assert not conversation_archive.archive_enabled()
        started.set()
        try:
            await asyncio.Future()
        finally:
            closed.set()

    monkeypatch.setattr(stub_sender, "send", pending)
    service = CacheIsolationProbeService(sender=stub_sender)
    task = asyncio.create_task(
        service.compare_tools(expected_account_id="probe-00", expected_model="gpt-probe", reserve_run=AsyncMock())
    )
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert probe_service._run_lock.locked() and conversation_archive.archive_enabled()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and closed.is_set() and not probe_service._run_lock.locked()
    assert stub_sender.calls == ["probe-00"]


async def test_tool_comparison_preserves_results_on_eligibility_read_error(
    async_client, stub_sender, monkeypatch, caplog
):
    await _create_accounts(3)
    read_accounts = CacheIsolationProbeService._list_accounts

    async def read(service):
        if len(stub_sender.calls) == 2:
            raise RuntimeError("private eligibility details")
        return await read_accounts(service)

    monkeypatch.setattr(CacheIsolationProbeService, "_list_accounts", read)
    response = await async_client.post(_COMPARE, json=_CONFIRM)
    assert response.status_code == 200 and response.json()["stoppedReason"] == "call_failed"
    assert response.json()["totalCalls"] == len(stub_sender.calls) == 2
    assert response.json()["series"][0]["cachedTokens"] == _HIT_TOKENS
    assert "private eligibility details" not in response.text + caplog.text


@pytest.mark.parametrize("mode", ["ok", "invalid_counts", "throttled", "schema_mismatch"])
async def test_tool_comparison_http_wire(async_client, monkeypatch, caplog, mode):
    from app.modules.proxy.account_cache import get_routing_availability_cache

    await _create_accounts(3)
    routing = get_routing_availability_cache()
    await routing.refresh_from_db()
    assert not routing.is_unavailable("probe-00")
    enqueue = Mock()
    monkeypatch.setattr(conversation_archive, "_enqueue_record", enqueue)
    monkeypatch.setattr(probe_service, "default_probe_model", lambda: "gpt-probe")
    monkeypatch.setattr(probe_api, "_service", CacheIsolationProbeService())
    monkeypatch.setattr(proxy_client, "discover_native_egress_client", lambda: None)
    monkeypatch.setattr(conversation_archive, "resolve_archive_enabled", lambda *a, **kw: True)
    monkeypatch.setattr(get_settings(), "trace_channels", frozenset({"upstream_payload", "upstream_summary"}))
    caplog.set_level(logging.INFO)
    calls = []
    samples: list[int | float | None] = [999, 800, None, -1, 999, 1001, 0, 0]
    if mode == "invalid_counts":
        samples[3], samples[5] = True, 1.0
    if mode == "schema_mismatch":
        serialize = ResponsesRequest.to_payload

        def altered(request):
            return {**serialize(request), "tools": []}

        monkeypatch.setattr(ResponsesRequest, "to_payload", altered)

    async def serve(request: web.Request) -> web.Response:
        index = len(calls)
        calls.append((request.headers.get("ChatGPT-Account-Id"), await request.json()))
        if mode == "throttled" and index >= 2:
            return web.json_response(
                {"error": {"message": "private provider reply", "code": "rate_limit_exceeded"}}, status=429
            )
        response = {"id": f"resp_{index}", "status": "completed"}
        if samples[index] is not None:
            response["usage"] = {
                "input_tokens": 4000 if index == 7 else 1000,
                "input_tokens_details": {"cached_tokens": samples[index]},
                "output_tokens": 1,
            }
        frames = [
            {
                "type": "response.in_progress",
                "response": {"usage": {"input_tokens": 42, "input_tokens_details": {"cached_tokens": 42}}},
            },
            {"type": "response.output_text.delta", "delta": "private provider reply"},
            {"type": "response.completed", "response": response},
        ]
        return web.Response(
            text="".join(f"data: {json.dumps(frame)}\n\n" for frame in frames), content_type="text/event-stream"
        )

    server = web.Application()
    server.router.add_post("/backend-api/codex/responses", serve)
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        result = await async_client.post(_COMPARE, json=_CONFIRM)
    assert result.status_code == 200
    body = result.json()
    assert conversation_archive.archive_enabled()
    enqueue.assert_not_called()
    assert "private provider reply" not in caplog.text + result.text
    proxy_client._maybe_log_upstream_request_start(
        kind="responses",
        method="POST",
        url="https://example.invalid/",
        headers={},
        payload_summary="control",
        payload_json='{"input":"ordinary-trace-control"}',
    )
    assert "ordinary-trace-control" in caplog.text
    if mode == "schema_mismatch":
        assert body["stoppedReason"] == "schema_mismatch" and calls == []
        return
    assert body["totalCalls"] == len(calls) == (3 if mode == "throttled" else 8)
    assert all(account == "probe-00" for account, _ in calls)
    payloads = [payload for _, payload in calls]
    assert all(
        p["model"] == "gpt-probe" and p["stream"] and not p["store"] and p["tool_choice"] == "none" for p in payloads
    )
    for marker in (
        payloads[0]["instructions"],
        payloads[0]["tools"][0]["name"],
        "BEGIN CODEX-LB CACHE ISOLATION PROBE",
    ):
        assert marker not in caplog.text + result.text
    if mode == "throttled":
        assert body["stoppedReason"] == "call_failed" and body["series"][0]["cacheHitRatio"] == 0.8
        assert [row["attempted"] for row in body["series"]] == [1, 1, 0]
        return
    assert body["stoppedReason"] is None
    assert payloads[0]["input"] != payloads[4]["input"]
    assert all(p["input"] == payloads[i // 4 * 4]["input"] for i, p in enumerate(payloads))
    tools = [p["tools"] for p in payloads]
    encoded = [json.dumps(declarations) for declarations in tools]
    assert encoded[0] == encoded[1] == encoded[4] == encoded[7]
    assert tools[2] == tools[0] and encoded[2] == encoded[6] != encoded[0]
    assert tools[3] != tools[0] and encoded[3] == encoded[5]
    assert [(row["measured"], row["cacheHitRatio"]) for row in body["series"]] == [(2, 0.16), (1, 0), (0, None)]
