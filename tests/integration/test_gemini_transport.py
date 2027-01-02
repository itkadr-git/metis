from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import pytest
from aiohttp import web

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import ModelSource, ModelSourceModel
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner, ServingSelection
from app.modules.api_keys.service import ApiKeyData
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GEMINI_API_BASE, gemini_source_id
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope, GeminiToolTurn
from app.modules.model_sources.gemini_transport import GeminiApiAccess, open_gemini_exchange
from app.modules.proxy.gemini_input import prepare_gemini_request
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.unit.test_account_provider_serving import ACCESS, _seed
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event, _part, _result
from tests.unit.test_provider_project_grants import _observe
from tests.unit.test_upstream_proxy_types import _FakeConnectProxy

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PROJECT = "project-one"
_ACCOUNT = "fixture-account"
_NATIVE = "gemini-2.5-flash"
_NAME = "gemini/short"
_METADATA = {"name": f"models/{_NATIVE}", "supportedGenerationMethods": ["generateContent"]}
_USAGE = {"usageMetadata": {"promptTokenCount": 21, "candidatesTokenCount": 4, "cachedContentTokenCount": 9}}
_USER = {"role": "user", "content": "private-question"}
_TERMINALS = {"response.completed", "response.incomplete", "response.failed", "error"}


@dataclass(repr=False)
class _Case:
    pool: ProviderServingPool
    scope: GeminiToolScope
    history: GeminiToolHistory
    access: GeminiApiAccess

    async def resolve(self) -> GeminiApiAccess:
        return self.access

    async def turn(self, stream: bool, *items: Any) -> GeminiToolTurn:
        request = ResponsesRequest.model_validate(
            {
                "model": _NAME,
                "input": [_USER, *items],
                "instructions": "",
                "tools": [{"type": "function", "name": "lookup"}],
                "stream": stream,
            }
        )
        return await prepare_gemini_request(self.history, self.scope, request, source=self.access.source)

    def open(self, turn: GeminiToolTurn, *, direct: bool = True):
        return open_gemini_exchange(
            self.history, turn, pool=self.pool, resolve_access=self.resolve, route=None, allow_direct_egress=direct
        )

    async def assert_free(self):
        lease = await self.pool.acquire(ProviderKey.GEMINI, selection=ServingSelection(exclusive=True))
        assert lease is not None
        self.pool.release(lease)


@pytest.fixture
async def case(session_factory, encryptor, request: pytest.FixtureRequest) -> AsyncGenerator[_Case, None]:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, provider_project_id=_PROJECT)
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        if getattr(request, "param", None) != "cold":
            await _observe(session, repo, ProviderKey.GEMINI, _ACCOUNT, _NATIVE)
        account = await repo.get(ProviderKey.GEMINI, _ACCOUNT)
        assert account is not None
        owner = ServingOwner.from_grant(
            "gemini", _ACCOUNT, account.last_refresh, account.access_token_encrypted, _PROJECT
        )
    key = ApiKeyData(
        id="k",
        name="local",
        key_prefix="test",
        allowed_models=[_NAME],
        enforced_model=None,
        enforced_reasoning_effort=None,
        enforced_service_tier=None,
        expires_at=None,
        is_active=True,
        created_at=datetime(2026, 1, 1),
        last_used_at=None,
        source_assignment_scope_enabled=True,
        assigned_source_ids=[gemini_source_id(_PROJECT)],
        account_assignment_scope_enabled=True,
        assigned_account_ids=[_ACCOUNT],
    )
    scope = GeminiToolScope.for_key(
        key,
        owner=owner,
        key_generation=b"client-generation",
        source_id=gemini_source_id(_PROJECT),
        public_model=_NAME,
        upstream_model=_NATIVE,
        session_id="local-session",
    )
    row = ModelSourceModel(
        model=_NAME,
        is_enabled=True,
        supports_streaming=True,
        supports_tools=True,
        raw_metadata_json=json.dumps({"upstream_model": _NATIVE}),
    )
    source = ModelSource(
        id=scope.source_id,
        kind="gemini_api",
        is_enabled=True,
        supports_responses=True,
        supports_chat_completions=False,
        base_url=GEMINI_API_BASE,
        models=[row],
    )
    result = _Case(
        ProviderServingPool(session_factory, encryptor),
        scope,
        GeminiToolHistory(),
        GeminiApiAccess(key, source, _PROJECT, key_generation=b"client-generation"),
    )
    yield result
    await result.assert_free()


def _code(exc: ModelSourceForwardingError) -> str:
    error = exc.payload["error"]
    assert isinstance(error, dict) and isinstance(code := error.get("code"), str)
    return code


def _events(frames: list[bytes]) -> list[dict[str, Any]]:
    for private in (
        _PROJECT,
        ACCESS,
        _ACCOUNT,
        "private-marker",
        "local-session",
        "thoughtSignature",
        "private-question",
    ):
        assert private.encode() not in b"".join(frames)
    events = [parse_sse_data_json(frame.decode()) for frame in frames]
    assert all(isinstance(item, dict) for item in events)
    return [event for event in events if event is not None]


async def test_proxy_rejection_preserves_fixed_destination_and_no_fallback(case):
    async with _FakeConnectProxy() as proxy:
        endpoint = ResolvedProxyEndpoint("local", "http", "127.0.0.1", proxy.port, "local", "private-marker")
        route = ResolvedUpstreamRoute("test", "local", endpoint)
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with open_gemini_exchange(
                case.history, await case.turn(True), pool=case.pool, resolve_access=case.resolve, route=route
            ):
                pytest.fail("unexpected exchange")
    assert _code(caught.value) == "model_source_unreachable"
    (head,) = proxy.heads
    assert head.startswith("CONNECT generativelanguage.googleapis.com:443 HTTP/1.1\r\n")
    assert "Proxy-Authorization:" in head and "private-marker" not in str(caught.value)
    assert all(value not in head for value in (ACCESS, _ACCOUNT, _PROJECT, "private-question"))


@pytest.mark.parametrize("stream", [False, True])
async def test_current_project_two_turns_and_measured_usage(case, monkeypatch, stream):
    assert transport._MODELS == "https://generativelanguage.googleapis.com/v1beta/models"
    seen = []

    async def provider(request):
        assert request.headers["Authorization"] == f"Bearer {ACCESS}"
        assert request.headers["x-goog-user-project"] == _PROJECT
        assert "cookie" not in request.headers and "x-goog-api-key" not in request.headers
        assert request.headers["Accept-Encoding"] == "identity"
        seen.append(request.method)
        if request.method == "GET":
            assert request.path_qs == f"/v1/models/{_NATIVE}" and not await request.read()
            response = web.json_response(_METADATA)
            response.set_cookie("fixture", "local")
            return response
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        assert request.path_qs == f"/v1/models/{_NATIVE}:{method}"
        assert request.headers["Accept"] == ("text/event-stream" if stream else "application/json")
        raw = await request.read()
        assert all(value.encode() not in raw for value in (ACCESS, _ACCOUNT, _PROJECT, "local-session", _NAME))
        body = json.loads(raw)
        assert body["contents"][0]["parts"] == [{"text": "private-question"}]
        if len(seen) == 2:
            event = _event(_part())
        else:
            assert body["contents"][1]["parts"] == [_part()]
            assert body["contents"][2]["parts"][0]["functionResponse"]["id"] == "native-id"
            event = _event({"text": "Ответ"})
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(_USAGE), content_type="text/event-stream"
            )
        return web.json_response(event | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        turn = await case.turn(stream)
        for step in (1, 2):
            async with case.open(turn) as exchange:
                events = _events([frame async for frame in exchange.frames])
                completion = exchange.projector.completion()
                assert events[-1]["response"] == completion.payload
                assert [e["type"] for e in events if e["type"] in _TERMINALS] == ["response.completed"]
                assert completion.payload["model"] == _NAME
                assert completion.usage.measured_cached_input_tokens == 9
                assert completion.usage == exchange.usage_holder.usage
                (item,) = completion.payload["output"]
                staged = exchange.projector.tool_step
            await case.assert_free()
            if step == 1:
                assert item["type"] == "function_call" and staged is not None
                result = _result(item)
                with pytest.raises(ClientPayloadError):
                    await case.turn(stream, item, result)
                case.history.commit(case.scope, staged)
                turn = await case.turn(stream, item, result)
            else:
                assert item["content"][0]["text"] == "Ответ" and staged is None
    assert seen == ["GET", "POST"] * 2


@pytest.mark.parametrize(
    "problem,code",
    [
        ("missing", "gemini_project_required"),
        ("other", "gemini_api_not_approved"),
        ("unapproved", "gemini_api_not_approved"),
        ("wrong_provider", "gemini_access_changed"),
        ("unsafe_model", "gemini_access_changed"),
        ("egress", "model_source_unreachable"),
        ("owner", "gemini_owner_unavailable"),
        ("tool_disabled", "gemini_access_changed"),
        ("key", "gemini_access_changed"),
        ("unconfirmed", "gemini_owner_unavailable"),
    ],
)
async def test_local_refusal_before_lookup(case, monkeypatch, problem, code):
    turn = await case.turn(True)
    if problem in ("unapproved", "other"):
        case.access = replace(case.access, approved_api_project=None if problem == "unapproved" else "project-two")
    elif problem == "key":
        case.access = replace(case.access, key=replace(case.access.key, assigned_account_ids=["elsewhere"]))
    elif problem == "tool_disabled":
        case.access.source.models[0].supports_tools = False
    elif problem in ("missing", "wrong_provider", "owner"):
        changes = {
            "missing": {"provider_project_id": None},
            "wrong_provider": {"provider_key": "antigravity"},
            "owner": {"generation": b"new"},
        }[problem]
        turn = replace(turn, scope=replace(case.scope, owner=replace(case.scope.owner, **changes)))
    elif problem in ("unsafe_model", "unconfirmed"):
        turn = replace(turn, scope=replace(case.scope, upstream_model="a/b" if problem == "unsafe_model" else "other"))
        if problem == "unconfirmed":
            case.access.source.models[0].raw_metadata_json = json.dumps({"upstream_model": "other"})

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected HTTP session")

    with monkeypatch.context() as patch:
        if problem in ("unapproved", "other", "key"):
            patch.setattr(case.pool, "acquire", forbidden)
        patch.setattr(transport.aiohttp, "ClientSession", forbidden)
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with case.open(turn, direct=problem != "egress"):
                pytest.fail("unexpected exchange")
    assert _code(caught.value) == code
    assert caught.value.upstream_status_code is None


@pytest.mark.parametrize(
    "problem,code",
    [
        ("project_changed", "gemini_access_changed"),
        ("key_revoked", "gemini_access_changed"),
        ("key_rotated", "gemini_access_changed"),
        ("disabled", "gemini_access_changed"),
        ("approval", "gemini_api_not_approved"),
        ("mismatch", "gemini_model_mismatch"),
        ("unsupported", "gemini_generation_unsupported"),
        ("embedded", "gemini_project_denied"),
        ("invalid", "model_source_response_invalid"),
        ("redirect", "model_source_response_failed"),
        ("denied", "gemini_project_denied"),
        ("rejected", "gemini_grant_rejected"),
        ("unknown", "gemini_model_unavailable"),
        ("large", "model_source_response_invalid"),
        ("media", "model_source_response_invalid"),
    ],
)
async def test_lookup_and_authorization_fail_closed(case, session_factory, encryptor, monkeypatch, problem, code):
    seen = []

    async def provider(request):
        seen.append(request.method)
        if problem == "project_changed":
            async with session_factory() as session:
                repo = ProviderAccountRepository(session, encryptor)
                row = await repo.get(ProviderKey.GEMINI, _ACCOUNT)
                assert row is not None
                assert await repo.set_provider_project_id_if_unchanged(
                    ProviderKey.GEMINI,
                    _ACCOUNT,
                    expected_provider_project_id=_PROJECT,
                    expected_access_token_encrypted=row.access_token_encrypted,
                    provider_project_id="project-two",
                )
        elif problem == "key_revoked":
            case.access = replace(case.access, key=replace(case.access.key, is_active=False))
        elif problem == "key_rotated":
            case.access = replace(
                case.access,
                key_generation=b"rotated",
            )
        elif problem == "disabled":
            case.access.source.models[0].supports_streaming = False
        elif problem == "approval":
            case.access = replace(case.access, approved_api_project=None)
        elif problem == "mismatch":
            return web.json_response(_METADATA | {"name": "models/other"})
        elif problem == "unsupported":
            return web.json_response(_METADATA | {"supportedGenerationMethods": ["embedContent"]})
        elif problem == "embedded":
            return web.json_response(_METADATA | {"error": {"code": 403, "message": "private-marker"}})
        elif problem == "redirect":
            return web.Response(status=307, headers={"Location": "/private-marker"})
        elif problem in ("denied", "rejected", "unknown"):
            return web.Response(status={"denied": 403, "rejected": 401, "unknown": 404}[problem], text="private-marker")
        elif problem == "invalid":
            return web.Response(text="private-marker", content_type="application/json")
        elif problem == "large":
            return web.json_response(_METADATA | {"description": "x" * 300000})
        elif problem == "media":
            return web.Response(text=json.dumps(_METADATA))
        return web.json_response(_METADATA)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with case.open(await case.turn(True)):
                pytest.fail("unexpected exchange")
        assert _code(caught.value) == code
        assert all(marker not in str(caught.value) for marker in (ACCESS, _PROJECT, "private-marker"))
        assert seen == ["GET"]


@pytest.mark.parametrize(
    "problem,code",
    [
        ("late", "gemini_project_denied"),
        ("rate", "gemini_rate_limited"),
        ("invalid_tail", "model_source_response_invalid"),
        ("truncated", "model_source_stream_truncated"),
        ("revoked", "gemini_access_changed"),
        ("timeout", "model_source_timeout"),
        ("dropped", "model_source_unreachable"),
        ("json_error", "gemini_project_denied"),
    ],
)
async def test_failure_after_http_200_has_no_signed_step(case, monkeypatch, problem, code):
    seen = []
    stream = problem != "json_error"
    stall = asyncio.Event()
    if problem == "timeout":
        monkeypatch.setattr(transport, "SOURCE_FIRST_FRAME_DEADLINE_SECONDS", 0.02)

    async def provider(request):
        seen.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        error = {"error": {"code": 429 if problem == "rate" else 403, "message": "private-marker"}}
        if not stream:
            return web.json_response(error)
        if problem == "timeout":
            reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await reply.prepare(request)
            await stall.wait()
            return reply
        text: dict[str, JsonValue] = {"candidates": [{"content": {"role": "model", "parts": [{"text": "partial"}]}}]}
        content = format_sse_event(text)
        if problem != "truncated":
            content += format_sse_event(_event(_part()))
        if problem in ("rate", "late"):
            content += format_sse_event(error)
        if problem == "invalid_tail":
            content += 'data: {"partial":'
        if problem == "revoked":
            case.access = replace(case.access, key=replace(case.access.key, assigned_source_ids=[]))
        if problem == "dropped":
            reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await reply.prepare(request)
            await reply.write(content.encode())
            request.transport.close()
            return reply
        return web.Response(text=content, content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        address = await start(provider, handler_cancellation=True, shutdown_timeout=0.1)
        monkeypatch.setattr(transport, "_MODELS", f"{address}/models")
        try:
            async with case.open(await case.turn(stream)) as exchange:
                frames = [frame async for frame in exchange.frames]
                events = _events(frames)
                assert [e["type"] for e in events if e["type"] in _TERMINALS] == ["response.failed"]
                assert b"function_call" not in b"".join(frames) and exchange.projector.tool_step is None
                assert exchange.usage_holder.terminal_failure.code == code
                with pytest.raises(ModelSourceForwardingError) as caught:
                    exchange.projector.completion()
                assert caught.value.payload["error"] == events[-1]["response"]["error"]
                assert caught.value.upstream_status_code == 200
        finally:
            stall.set()
    assert seen == ["GET", "POST"]


@pytest.mark.parametrize("status", [307, 401, 403, 429, 500])
async def test_generation_failure_does_not_redirect_or_retry(case, monkeypatch, status):
    seen = []

    async def provider(request):
        seen.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        return web.Response(status=status, headers={"Location": "/private-marker"}, text="private-marker")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with case.open(await case.turn(False)):
                pytest.fail("unexpected exchange")
        assert caught.value.upstream_status_code == status and "private-marker" not in str(caught.value)
        assert seen == ["GET", "POST"]


@pytest.mark.parametrize("stage", ["before_body", "during_stream", "during_lookup"])
async def test_close_releases_exclusive_claim_and_connection(case, monkeypatch, stage):
    started, closed, wait = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def provider(request):
        if request.method == "GET" and stage != "during_lookup":
            return web.json_response(_METADATA)
        try:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            if stage != "during_lookup":
                await response.prepare(request)
                text: dict[str, JsonValue] = {
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "hello"}]}}]
                }
                await response.write(format_sse_event(text).encode())
            if stage == "during_lookup":
                started.set()
            await wait.wait()
            return response
        finally:
            closed.set()

    async with stub_source_upstreams() as start:
        address = await start(provider, handler_cancellation=True, shutdown_timeout=0.1)
        monkeypatch.setattr(transport, "_MODELS", f"{address}/models")
        turn = await case.turn(True)

        async def consume():
            async with case.open(turn) as exchange:
                if stage == "before_body":
                    started.set()
                    await wait.wait()
                async for frame in exchange.frames:
                    if b"response.output_text.delta" in frame:
                        started.set()

        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(started.wait(), 5)
            with pytest.raises(ModelSourceForwardingError) as caught:
                async with case.open(turn):
                    pytest.fail("busy owner was acquired twice")
            assert _code(caught.value) == "model_source_busy"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closed.wait(), 5)
            await case.assert_free()
        finally:
            wait.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
