"""Correlate the actual Grok HTTP attempt with its local account and usage observation."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.auth.dashboard_access import Permission, guest_principal
from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok_serving
from app.modules.request_logs import repository as logs_repository
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_dashboard_permission_gates import _principal_without, _use_principal
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key, _onboard
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_responses import _FakeRelay, _request_body, _reservations, _success_events
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool
from tests.integration.test_grok_tool_policy import _events

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses/"
_ACCOUNTS = "/api/provider-accounts"
_LOGS = "/api/request-logs"


async def _references(client: AsyncClient) -> dict[str, str]:
    listed = await client.get(_ACCOUNTS, params={"provider": "grok"})
    assert listed.status_code == 200
    refs = {row["accountKey"]: row["providerAccountRef"] for row in listed.json()["accounts"]}
    assert len(set(refs.values())) == len(refs)
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in refs.values())
    return refs


async def _logs(client: AsyncClient, **params: str) -> list[dict[str, Any]]:
    response = await client.get(_LOGS, params={"model": _PUBLIC, **params})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(body["requests"])
    return sorted(body["requests"], key=lambda row: row["requestId"])


@pytest.mark.parametrize("bridge", [True, False])
async def test_grok_wire_uses_actual_account_in_history_across_refresh_and_removal(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grok_pool: ProviderServingPool, bridge: bool
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    settings = await async_client.put(
        "/api/settings",
        json={"stickyThreadsEnabled": True, "preferEarlierResetAccounts": False, "apiKeyAuthEnabled": True},
    )
    assert settings.status_code == 200 and settings.json()["stickyThreadsEnabled"] is True
    _transport(monkeypatch, sticky=True, bridge=bridge)
    key, headers = await _key(async_client, "routed", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    headers["session_id"] = "private-session-fixture"
    sent: list[str] = []
    replies: list[str] = []

    async def upstream(request: web.Request) -> web.Response:
        fixture = {f"Bearer fixture-{name}": name for name in ("first", "second")}
        sent.append(fixture[request.headers["Authorization"]])
        data = await request.json()
        assert not {"provider_account_ref", "route_reason", "usage_origin"}.intersection(data)
        events = _events(len(sent), 10)
        return web.Response(text="".join(format_sse_event(e) for e in events), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(30):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for index in range(3):
            if index == 2:
                paused = await async_client.post(f"{_ACCOUNTS}/grok/first/state", json={"state": "paused"})
                assert paused.status_code == 200
            stream = bool(index % 2) == bridge
            response = await async_client.post(
                _NATIVE if index % 2 else _V1,
                headers=headers,
                json=_request_body(_PUBLIC, stream=stream, input="private-prompt-fixture"),
            )
            _read_turn(response, stream=stream)
            replies.append(response.text)
    assert sent == ["first", "first", "second"]
    rows = await _logs(async_client, apiKeyId=key)
    assert [row.get("routeReason") for row in rows] == ["rotation", "preferred", "preferred_unavailable"]
    refs = await _references(async_client)
    assert [row["providerAccountRef"] for row in rows] == [refs[name] for name in sent]
    assert all(row["accountId"] is None and row["usageOrigin"] == "provider" for row in rows)
    assert all(ref not in reply for ref in refs.values() for reply in replies)
    for private in ("private-prompt-fixture", "fixture-first", "fixture-second", headers["Authorization"]):
        assert private not in str(rows)
    assert len(await _logs(async_client, search=refs["first"])) == 2
    assert len(await _logs(async_client, search="preferred_unavailable")) == 1
    assert [r.status for r in await _reservations(key)] == ["finalized"] * 3
    assert await _onboard(async_client, "second") == source_id
    assert await _references(async_client) == refs
    assert (await async_client.delete(f"{_ACCOUNTS}/grok/second")).status_code == 200
    assert await _onboard(async_client, "second") == source_id
    assert (await _references(async_client))["second"] != refs["second"]
    (historical,) = await _logs(async_client, search=refs["second"])
    assert historical["providerAccountRef"] == refs["second"]


async def test_grok_attribution_visibility_and_search_require_both_permissions(
    async_client: AsyncClient,
    app_instance: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "test", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    response = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC))
    assert response.status_code == 200 and "response.completed" in response.text
    ref = (await _references(async_client))["first"]
    monkeypatch.setattr(logs_repository, "_COUNT_CACHE_TTL_SECONDS", 30.0)
    logs_repository._clear_recent_count_cache()
    assert len(await _logs(async_client, search=ref)) == 1
    assert len(await _logs(async_client, search="rotation")) == 1
    for principal in (
        guest_principal(),
        _principal_without(Permission.ACCOUNTS_WRITE),
        _principal_without(Permission.CONVERSATIONS_READ),
    ):
        with monkeypatch.context() as context:
            _use_principal(app_instance, context, principal)
            (entry,) = await _logs(async_client)
            assert entry["providerAccountRef"] is None and entry["routeReason"] is None
            assert entry["usageOrigin"] == "provider" and ref not in str(entry)
            assert await _logs(async_client, search=ref) == []
            assert await _logs(async_client, search="rotation") == []
            listed = await async_client.get(_ACCOUNTS)
            assert listed.status_code == (200 if principal.has(Permission.CONVERSATIONS_READ) else 403)
            assert ref not in listed.text
    assert len(await _logs(async_client, search=ref)) == 1


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("failure", ["route", "stale", "upstream"])
async def test_grok_attempt_attributed_only_after_grant_validation(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    failure: str,
    stream: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key, headers = await _key(async_client, "failure", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    if failure == "route":
        monkeypatch.setattr(
            grok_serving, "resolve_upstream_route", AsyncMock(side_effect=RuntimeError("private-fixture"))
        )
    elif failure == "stale":
        monkeypatch.setattr(grok_pool, "lease_is_current", AsyncMock(return_value=False))
    else:
        fake_relay.error = grok.GrokUpstreamError("rate_limited", "private-fixture", 429)
    response = await async_client.post(
        _NATIVE if stream else _V1, headers=headers, json=_request_body(_PUBLIC, stream=stream)
    )
    assert response.status_code == {"route": 502, "stale": 503, "upstream": 429}[failure]
    assert fake_relay.started == int(failure == "upstream")
    assert [r.status for r in await _reservations(key)] == ["released"]
    (row,) = await _logs(async_client)
    assert row["usageOrigin"] == "unavailable" and row["accountId"] is None
    assert "private-fixture" not in str(row) and "private-fixture" not in response.text
    if failure == "upstream":
        assert row["providerAccountRef"] == (await _references(async_client))["first"]
        assert row["routeReason"] == "rotation"
    else:
        assert row["providerAccountRef"] is None and row["routeReason"] is None


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("limited", [True, False])
async def test_grok_missing_usage_distinguishes_estimate_from_absence(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    stream: bool,
    limited: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key, headers = await _key(
        async_client, "estimate", assignedSourceIds=[source_id], weeklyTokenLimit=1000000 if limited else None
    )
    fake_relay.events = _success_events()
    terminal = fake_relay.events[-1].payload["response"]
    assert isinstance(terminal, dict)
    del terminal["usage"]
    response = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=stream))
    assert response.status_code == (502 if limited and not stream else 200)
    (entry,) = await _logs(async_client)
    assert entry["usageOrigin"] == ("estimated" if limited and stream else "unavailable")
    assert entry["costUsd"] is None and entry["costBreakdown"]["totalUsd"] is None
    assert entry["inputTokens"] is None and entry["outputTokens"] is None and entry["cacheReported"] is False
    if limited:
        (reservation,) = await _reservations(key)
        assert reservation.status == ("finalized" if stream else "released")
        if stream:
            assert reservation.input_tokens and reservation.output_tokens
