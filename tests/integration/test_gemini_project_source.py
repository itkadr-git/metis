from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime

import pytest
from aiohttp import web
from fastapi import Request
from sqlalchemy import delete, select, update

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import (
    ApiKey,
    ApiKeyModelSourceAssignment,
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountModelCapability,
)
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.catalog_repository import replace_capabilities
from app.modules.account_providers.descriptors import ANTIGRAVITY_PROVIDER, GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.serving import ServingOwner
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GEMINI_API_BASE, GeminiMapping, GeminiModel, gemini_source_id
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.model_sources.gemini_vision import GeminiCatalogEntry
from app.modules.proxy.gemini_input import open_gemini_source
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_transport import _ACCOUNT, _NAME, _NATIVE, _PROJECT, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import ACCESS, _seed
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event, _part
from tests.unit.test_provider_project_grants import _observe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_KEY = "local-key"
_PUBLIC = GeminiModel(_NAME, tools=True, vision=True)
_ALIAS = GeminiMapping(_PUBLIC, _NATIVE)
_UNVERIFIED = GeminiCatalogEntry(_NAME, streaming=True, tools=True, image_input="check_required")


@pytest.fixture
async def project(case, session_factory):
    async def approval(owner):
        assert owner == case.scope.owner
        return case.access.approved_api_project

    return GeminiProjectSource(case.scope.owner, session_factory, approval)


async def _key(session_factory, *ids: str) -> None:
    async with session_factory() as session:
        session.add(
            ApiKey(
                id=_KEY, name="local", key_hash="synthetic", key_prefix="local", source_assignment_scope_enabled=True
            )
        )
        await session.flush()
        await ApiKeysRepository(session).replace_source_assignments(_KEY, list(ids))


def _request(stream: bool, v1: bool = False) -> ResponsesRequest:
    payload = {
        "model": _NAME,
        "input": "hello",
        "stream": stream,
        "instructions": "",
        "tools": [{"type": "function", "name": "lookup"}],
    }
    if v1:
        return V1ResponsesRequest.model_validate(payload).to_responses_request()
    return ResponsesRequest.model_validate(payload)


def _open(case, project, request, *, downstream=None):
    async def receive():
        return {"type": "http.request", "body": b""}

    return open_gemini_source(
        project,
        case.history,
        request,
        downstream=downstream or Request({"type": "http", "headers": []}, receive),
        api_key_id=_KEY,
        session_id="local-session",
        pool=case.pool,
        route=None,
        allow_direct_egress=True,
    )


async def test_setup_preserves_operator_choices_and_does_not_assign(case, project, session_factory):
    await _key(session_factory)
    source_id = await project.configure((_ALIAS,))
    assert source_id == gemini_source_id(_PROJECT) and _PROJECT not in source_id
    assert await project.discover(_KEY) == ()
    async with session_factory() as session:
        source = await session.get(ModelSource, source_id)
        assert source is not None and source.kind == "gemini_api" and source.base_url == GEMINI_API_BASE
        assert source.supports_responses and not source.supports_chat_completions and source.api_key_encrypted is None
        (row,) = source.models
        row.is_enabled = False
        row.input_per_1m = 7
        row.cached_input_per_1m = 1
        row.display_name = "Custom"
        await replace_capabilities(session, ProviderKey.GEMINI, _ACCOUNT, [_NATIVE, "native-2"])
        await ApiKeysRepository(session).replace_source_assignments(_KEY, [source_id])
    assert await project.configure() == source_id
    assert await project.configure((_ALIAS,)) == source_id
    assert await project.discover(_KEY) == (GeminiCatalogEntry("gemini/native-2", True, False, "disabled"),)
    async with session_factory() as session:
        saved = await session.get(ModelSource, source_id)
        assert saved is not None
        entries = {r.model: r for r in saved.models}
        assert set(entries) == {_NAME, "gemini/native-2"}
        old = entries[_NAME]
        assert not old.is_enabled and old.display_name == "Custom" and old.supports_vision and old.supports_tools
        assert (old.input_per_1m, old.cached_input_per_1m) == (7, 1)
        saved.is_enabled = False
        await session.commit()
    with pytest.raises(ModelSourceForwardingError) as caught:
        await project.configure()
    assert _code(caught.value) == "gemini_source_disabled" and await project.discover(_KEY) == ()


@pytest.mark.parametrize(
    "bad", ["prefix", "nested", "whitespace", "native", "empty", "duplicate", "alias", "collision"]
)
async def test_conflict_rolls_back_whole_batch(project, session_factory, bad):
    async with session_factory() as session:
        await replace_capabilities(session, ProviderKey.GEMINI, _ACCOUNT, [_NATIVE, "second", "third"])
        await session.commit()
    if bad in ("alias", "collision"):
        await project.configure((_ALIAS,))
    addition = GeminiMapping(GeminiModel("gemini/new"), "second")
    invalid = {
        "prefix": GeminiMapping(GeminiModel("grok/example"), _NATIVE),
        "nested": GeminiMapping(GeminiModel("gemini/bad/name"), _NATIVE),
        "whitespace": GeminiMapping(GeminiModel("gemini/bad "), _NATIVE),
        "native": GeminiMapping(_PUBLIC, "unobserved"),
        "duplicate": addition,
        "alias": GeminiMapping(GeminiModel("gemini/another"), _NATIVE),
        "collision": GeminiMapping(_PUBLIC, "third"),
    }
    with pytest.raises(ModelSourceForwardingError):
        await project.configure(() if bad == "empty" else (addition, invalid[bad]))
    async with session_factory() as session:
        rows = list(await session.scalars(select(ModelSourceModel.model)))
        assert rows == ([_NAME] if bad in ("alias", "collision") else [])
        assert bool(await session.get(ModelSource, gemini_source_id(_PROJECT))) == bool(rows)


async def test_concurrent_setup_is_idempotent(project, session_factory):
    results = await asyncio.gather(project.configure((_ALIAS,)), project.configure((_ALIAS,)), return_exceptions=True)
    assert results == [gemini_source_id(_PROJECT)] * 2
    async with session_factory() as session:
        assert list(await session.scalars(select(ModelSourceModel.model))) == [_NAME]


async def test_default_mapping_requires_explicit_tool_support(case, project, session_factory, monkeypatch):
    source_id = await project.configure()
    await _key(session_factory, source_id)
    name = f"gemini/{_NATIVE}"
    assert await project.discover(_KEY) == (GeminiCatalogEntry(name, True, False, "disabled"),)

    def forbidden(*args, **kwargs):
        pytest.fail("unsupported tool request reached HTTP")

    monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
    request = _request(False).model_copy(update={"model": name})
    with pytest.raises(ClientPayloadError) as caught:
        async with _open(case, project, request):
            pytest.fail("unexpected dispatch")
    assert caught.value.code == "gemini_model_unavailable"


@pytest.mark.parametrize("stream", [False, True])
async def test_antigravity_activation_cannot_replace_gemini_model_confirmation(
    case, project, session_factory, encryptor, monkeypatch, stream
):
    await _key(session_factory, await project.configure((_ALIAS,)))
    await _seed(
        session_factory,
        encryptor,
        ANTIGRAVITY_PROVIDER,
        _ACCOUNT,
        provider_project_id=_PROJECT,
        access="other-provider",
    )
    other = ProviderKey.ANTIGRAVITY
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        activations = ProviderActivationRepository(session)
        for program in ANTIGRAVITY_PROVIDER.activation_programs:
            await activations.set_state(other, _ACCOUNT, program, ProviderActivationState.ACTIVATED)
        assert len(await activations.list(other, account_key=_ACCOUNT)) == 2
        await _observe(session, repo, other, _ACCOUNT, _NATIVE)
        await replace_capabilities(session, ProviderKey.GEMINI, _ACCOUNT, [])
        await session.commit()
        assert await confirmed_provider_models(session, other, provider_project_id=_PROJECT) == {_NATIVE}

    def forbidden(*args, **kwargs):
        pytest.fail("a foreign observation must not authorize a Gemini lease or provider call")

    with monkeypatch.context() as guard:
        guard.setattr(case.pool, "acquire", forbidden)
        guard.setattr(transport.aiohttp, "ClientSession", forbidden)
        assert await project.discover(_KEY) == ()
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with _open(case, project, _request(stream)):
                pytest.fail("unexpected dispatch")
        assert _code(caught.value) == "gemini_model_unavailable"

    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, ProviderKey.GEMINI, _ACCOUNT, _NATIVE)
        await repo.set_state(other, _ACCOUNT, ProviderAccountState.PAUSED)
    assert await project.discover(_KEY) == (_UNVERIFIED,)
    calls = []

    async def provider(request):
        calls.append(request.method)
        assert request.headers["Authorization"] == f"Bearer {ACCESS}"
        assert request.headers["x-goog-user-project"] == _PROJECT
        if request.method == "GET":
            return web.json_response({"name": f"models/{_NATIVE}", "supportedGenerationMethods": ["generateContent"]})
        event = _event({"text": "ok"}) | _USAGE
        if stream:
            return web.Response(text=format_sse_event(event), content_type="text/event-stream")
        return web.json_response(event)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, _request(stream)) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["output"][0]["content"][0]["text"] == "ok"
    assert calls == ["GET", "POST"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("v1", [False, True])
async def test_same_alias_reaches_only_the_selected_project(
    case, project, session_factory, encryptor, monkeypatch, stream, v1
):
    other_project = "project-two"
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, "second", provider_project_id=other_project, access="local-second"
    )
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, ProviderKey.GEMINI, "second", "other-model")
        row = await repo.get(ProviderKey.GEMINI, "second")
        assert row is not None
        other = ServingOwner.from_grant("gemini", "second", row.last_refresh, row.access_token_encrypted, other_project)

    async def approved(owner):
        assert owner == other
        return other_project

    second = GeminiProjectSource(other, session_factory, approved)
    first_id = await project.configure((_ALIAS,))
    second_id = await second.configure((GeminiMapping(_PUBLIC, "other-model"),))
    assert first_id != second_id
    await _key(session_factory, first_id)
    assert await project.discover(_KEY) == (_UNVERIFIED,) and await second.discover(_KEY) == ()
    with pytest.raises(ModelSourceForwardingError):
        await second.select(_KEY, _NAME, "local-session")
    async with session_factory() as session:
        await ApiKeysRepository(session).replace_source_assignments(_KEY, [first_id, second_id])
    first_scope, _ = await project.select(_KEY, _NAME, "local-session")
    assert await second.resolve(first_scope) is None
    seen = []

    async def provider(request):
        seen.append(request.method)
        assert request.headers["x-goog-user-project"] == expected_project
        assert request.headers["Authorization"] == f"Bearer {expected_token}"
        if request.method == "GET":
            assert request.path == f"/v1/models/{native}"
            return web.json_response({"name": "models/" + native, "supportedGenerationMethods": ["generateContent"]})
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        assert request.path_qs == f"/v1/models/{native}:{method}"
        body = await request.json()
        assert body["contents"] == [{"role": "user", "parts": [{"text": "hello"}]}]
        event = _event({"text": "ok"}) | _USAGE
        if stream:
            return web.Response(text=format_sse_event(event), content_type="text/event-stream")
        return web.json_response(event)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        for selected, expected_project, expected_token, native in [
            (project, _PROJECT, ACCESS, _NATIVE),
            (second, other_project, "local-second", "other-model"),
        ]:
            assert await selected.discover(_KEY) == (_UNVERIFIED,)
            async with _open(case, selected, _request(stream, v1)) as exchange:
                frames = [frame async for frame in exchange.frames]
                for private in (native, expected_project, expected_token, first_id, second_id, "upstream_model"):
                    assert private.encode() not in b"".join(frames)
                terminal = parse_sse_data_json(frames[-1].decode())
                result = exchange.projector.completion()
                assert terminal is not None and terminal["response"] == result.payload
                assert result.payload["model"] == _NAME and result.payload["output"][0]["content"][0]["text"] == "ok"
                assert result.usage.measured_cached_input_tokens == 9
    assert seen == ["GET", "POST"] * 2


@pytest.mark.parametrize(
    "reason",
    [
        "expired",
        "inactive",
        "no_scope",
        "unassigned",
        "account",
        "allowed",
        "forced",
        "unconfirmed",
        "source",
        "model",
        "url",
        "kind",
        "credential",
        "chat",
        "grant",
        "subject",
    ],
)
async def test_stored_permissions_narrow_discovery_and_dispatch(
    case, project, session_factory, encryptor, monkeypatch, reason
):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    assert await project.discover(_KEY) == (_UNVERIFIED,)
    async with session_factory() as session:
        key = await session.get(ApiKey, _KEY)
        source = await session.get(ModelSource, source_id)
        assert source is not None and key is not None
        if reason == "expired":
            key.expires_at = datetime(2001, 1, 1)
        if reason == "inactive":
            key.is_active = False
        if reason == "no_scope":
            key.source_assignment_scope_enabled = False
        if reason == "unassigned":
            await session.execute(delete(ApiKeyModelSourceAssignment))
        if reason == "account":
            key.account_assignment_scope_enabled = True
        if reason == "allowed":
            key.allowed_models = json.dumps([_NATIVE])
        if reason == "forced":
            key.enforced_model = "gemini/not-this-one"
        if reason == "unconfirmed":
            await session.execute(delete(ProviderAccountModelCapability))
        if reason == "subject":
            await session.execute(update(ProviderAccount).values(identity_subject="replacement-owner"))
        if reason == "source":
            source.is_enabled = False
        if reason == "model":
            source.models[0].is_enabled = False
        if reason == "url":
            source.base_url = "https://example.invalid"
        if reason == "kind":
            source.kind = "gemini_subscription"
        if reason == "credential":
            source.api_key_encrypted = b"unexpected"
        if reason == "chat":
            source.supports_chat_completions = True
        await session.commit()
    if reason == "grant":
        await _seed(
            session_factory,
            encryptor,
            GEMINI_PROVIDER,
            _ACCOUNT,
            provider_project_id=_PROJECT,
            last_refresh=case.scope.owner.last_refresh,
            access="replaced",
        )
        async with session_factory() as session:
            await _observe(
                session, ProviderAccountRepository(session, encryptor), ProviderKey.GEMINI, _ACCOUNT, _NATIVE
            )
    assert await project.discover(_KEY) == ()

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected session")

    monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
    with pytest.raises(ModelSourceForwardingError) as caught:
        async with _open(case, project, _request(False)):
            pytest.fail("unexpected dispatch")
    assert _code(caught.value) == "gemini_model_unavailable"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "{}",
        "[]",
        '{"upstream_model":"a","upstream_model":"b"}',
        '{"upstream_model":"a","private":"private-marker"}',
        '{"upstream_model":"a/b"}',
    ],
)
async def test_malformed_mapping_is_private_and_never_adopted(project, session_factory, raw):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    async with session_factory() as session:
        await session.execute(update(ModelSourceModel).values(raw_metadata_json=raw))
        await session.commit()
    for action in (project.discover, project.configure):
        with pytest.raises(ModelSourceForwardingError) as caught:
            if action == project.discover:
                await project.discover(_KEY)
            else:
                await project.configure()
        assert _code(caught.value) == "gemini_source_conflict" and "private-marker" not in str(caught.value)


@pytest.mark.parametrize(
    "reason",
    [
        "assignment",
        "approval",
        "lookup",
        "model",
        "inventory",
        "alias",
        "tools",
        "subject",
        "before_final",
        "final_approval",
        "final_subject",
    ],
)
async def test_stored_access_revoked_after_lookup(case, project, session_factory, monkeypatch, reason):
    source_id = await project.configure((_ALIAS,))
    await _key(session_factory, source_id)
    sent = []
    final = reason in ("before_final", "final_approval", "final_subject")
    if reason == "lookup":

        async def broken_after_lookup(owner):
            if sent:
                raise RuntimeError("private-marker")
            return _PROJECT

        project = replace(project, resolve_approved_project=broken_after_lookup)

    async def provider(request):
        sent.append(request.method)
        if (final or reason == "lookup") and request.method == "GET":
            return web.json_response({"name": "models/" + _NATIVE, "supportedGenerationMethods": ["generateContent"]})
        async with session_factory() as session:
            if reason in ("assignment", "before_final"):
                await session.execute(delete(ApiKeyModelSourceAssignment))
            elif reason in ("approval", "final_approval"):
                case.access = replace(case.access, approved_api_project=None)
            elif reason in ("subject", "final_subject"):
                await session.execute(update(ProviderAccount).values(identity_subject="replacement-owner"))
            elif reason == "inventory":
                await session.execute(delete(ProviderAccountModelCapability))
            elif reason == "alias":
                await replace_capabilities(session, ProviderKey.GEMINI, _ACCOUNT, [_NATIVE, "other"])
                await session.execute(
                    update(ModelSourceModel).values(raw_metadata_json=json.dumps({"upstream_model": "other"}))
                )
            elif reason == "model":
                await session.execute(update(ModelSourceModel).values(is_enabled=False))
            else:
                await session.execute(update(ModelSourceModel).values(supports_tools=False))
            await session.commit()
        if request.method == "GET":
            return web.json_response({"name": "models/" + _NATIVE, "supportedGenerationMethods": ["generateContent"]})
        return web.Response(text=format_sse_event(_event(_part())), content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            async with _open(case, project, _request(True)) as exchange:
                frames = [frame async for frame in exchange.frames]
                assert final and exchange.projector.tool_step is None
                assert b"function_call" not in b"".join(frames)
                event = parse_sse_data_json(frames[-1].decode())
                assert event is not None and event["type"] == "response.failed"
                exchange.projector.completion()
        expected = {
            "approval": "gemini_api_not_approved",
            "final_approval": "gemini_api_not_approved",
            "lookup": "model_source_lookup_unavailable",
        }.get(reason, "gemini_access_changed")
        assert _code(caught.value) == expected and "private-marker" not in str(caught.value)
        assert caught.value.status_code == (503 if reason == "lookup" else 403)
        assert sent == (["GET", "POST"] if final else ["GET"])
        await case.assert_free()
