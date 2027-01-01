from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from aiohttp import web

from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.account_providers import catalog_repository
from app.modules.account_providers.catalog_repository import model_observations
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner, ServingSelection
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_catalog import sync_gemini_catalog
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_transport import _ACCOUNT, _METADATA, _NATIVE, _PROJECT, _USAGE, _Case, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import ACCESS, _seed
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PROVIDER = ProviderKey.GEMINI
_NEXT = "page+2/opaque=&?"
_OTHER = {"name": "models/other", "supportedGenerationMethods": ["generateContent", "countTokens"]}
_EMBED = {"name": "models/text-only", "supportedGenerationMethods": ["embedContent"]}


async def _refresh(case: _Case, session_factory, *, pool=None, owner=None, approve=None, direct=True):
    async def approval(selected: ServingOwner) -> str | None:
        assert selected == case.scope.owner
        return case.access.approved_api_project

    return await sync_gemini_catalog(
        owner or case.scope.owner,
        pool=pool or case.pool,
        session_factory=session_factory,
        resolve_approved_project=approve or approval,
        route=None,
        allow_direct_egress=direct,
    )


async def _eligible(session_factory, project=_PROJECT, accounts=None):
    async with session_factory() as session:
        return await confirmed_provider_models(
            session, _PROVIDER, provider_project_id=project, allowed_account_keys=accounts
        )


async def _observation(session_factory):
    async with session_factory() as session:
        attempts, models = await model_observations(session, _PROVIDER, [_ACCOUNT])
        return attempts[_ACCOUNT], models.get(_ACCOUNT, set())


@pytest.mark.parametrize("case", ["cold"], indirect=True)
@pytest.mark.parametrize("stream", [False, True])
async def test_cold_catalog_through_generation(case, session_factory, monkeypatch, stream):
    requests = []
    assert await _eligible(session_factory) == set()
    turn = await case.turn(stream)
    with pytest.raises(ModelSourceForwardingError) as caught:
        async with case.open(turn):
            pytest.fail("cold account cannot send a prompt")
    assert _code(caught.value) == "gemini_owner_unavailable"

    async def provider(request):
        requests.append(request.method)
        assert request.headers["Authorization"] == f"Bearer {ACCESS}"
        assert request.headers["x-goog-user-project"] == _PROJECT
        if request.path == "/v1/models":
            assert request.method == "GET" and not await request.read()
            assert request.query["pageSize"] == "100"
            if len(requests) == 1:
                assert set(request.query) == {"pageSize"}
                return web.json_response({"models": [_METADATA, _EMBED], "nextPageToken": _NEXT})
            assert dict(request.query) == {"pageSize": "100", "pageToken": _NEXT}
            assert not await _eligible(session_factory)
            return web.json_response({"models": [_OTHER, _METADATA]})
        if request.method == "GET":
            assert request.path == f"/v1/models/{_NATIVE}"
            return web.json_response(_METADATA)
        assert await request.json() == turn.body
        event = _event({"text": "Ответ"}) | _USAGE
        if stream:
            return web.Response(text=format_sse_event(event), content_type="text/event-stream")
        return web.json_response(event)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _refresh(case, session_factory) == (_NATIVE, "other")
        assert await _eligible(session_factory) == {_NATIVE, "other"}
        sync, models = await _observation(session_factory)
        assert sync.status == "configured" and sync.grant_refreshed_at == case.scope.owner.last_refresh
        assert models == {_NATIVE, "other"} and sync.last_success_at
        async with case.open(turn) as exchange:
            events = [parse_sse_data_json(frame.decode()) async for frame in exchange.frames]
            completion = exchange.projector.completion()
            assert events[-1] is not None and events[-1]["response"] == completion.payload
            assert completion.payload["output"][0]["content"][0]["text"] == "Ответ"
            assert completion.usage.measured_cached_input_tokens == 9
        assert requests == ["GET", "GET", "GET", "POST"]


async def test_complete_replacement_and_empty_are_project_local(case, session_factory, encryptor, monkeypatch):
    await _seed(
        session_factory,
        encryptor,
        GEMINI_PROVIDER,
        "second",
        provider_project_id="second-project",
        access="synthetic-other",
    )
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(_PROVIDER, "second")
        assert row is not None
        other = ServingOwner.from_grant(
            "gemini", "second", row.last_refresh, row.access_token_encrypted, "second-project"
        )

    async def second_approval(owner):
        assert owner == other
        return "second-project"

    pages = [[_METADATA], [_OTHER], [], [_OTHER], [_EMBED]]

    async def provider(request):
        second = len(pages) == 5
        assert request.headers["x-goog-user-project"] == ("second-project" if second else _PROJECT)
        assert request.headers["Authorization"] == ("Bearer synthetic-other" if second else f"Bearer {ACCESS}")
        return web.json_response({"models": pages.pop(0)})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _refresh(case, session_factory, owner=other, approve=second_approval) == (_NATIVE,)
        assert not await _eligible(session_factory, accounts={"second"})
        outside = ServingSelection(upstream_model=_NATIVE, required_owner=other, provider_project_id=_PROJECT)
        assert await case.pool.acquire(_PROVIDER, selection=outside) is None
        for expected in [("other",), (), ("other",), ()]:
            assert await _refresh(case, session_factory) == expected
            assert await _eligible(session_factory) == set(expected)
            assert await _eligible(session_factory, "second-project") == {_NATIVE}
            sync, models = await _observation(session_factory)
            assert sync.status == ("configured" if expected else "empty") and models == set(expected)
    assert not pages


@pytest.mark.parametrize(
    "problem,code",
    [
        ("missing", "gemini_project_required"),
        ("other", "gemini_api_not_approved"),
        ("none", "gemini_api_not_approved"),
        ("provider", "gemini_access_changed"),
        ("unavailable", "model_source_lookup_unavailable"),
        ("stale", "gemini_owner_unavailable"),
        ("route", "model_source_unreachable"),
    ],
)
async def test_no_contact_without_authority(case, session_factory, monkeypatch, problem, code):
    owner = case.scope.owner
    if problem == "missing":
        owner = replace(owner, provider_project_id=None)
    elif problem == "provider":
        owner = replace(owner, provider_key="antigravity")
    elif problem == "stale":
        owner = replace(owner, generation=b"other")

    async def approve(selected):
        if problem == "unavailable":
            raise RuntimeError("private-marker")
        return {"other": "other-project", "none": None}.get(problem, _PROJECT)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected session or claim")

    with monkeypatch.context() as patch:
        patch.setattr(transport.aiohttp, "ClientSession", forbidden)
        if problem not in ("stale", "route"):
            patch.setattr(case.pool, "acquire", forbidden)
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _refresh(case, session_factory, owner=owner, approve=approve, direct=problem != "route")
    assert _code(caught.value) == code and "private-marker" not in str(caught.value)
    assert await _eligible(session_factory) == {_NATIVE}


@pytest.mark.parametrize(
    "problem",
    [
        "401",
        "403",
        "embedded",
        "429",
        "503",
        "redirect",
        "invalid",
        "data",
        "cycle",
        "conflict",
        "secret",
        "oversized",
        "limit",
        "bad_token",
        "row_limit",
        "missing",
        "mixed",
        "bad_name",
        "echo",
        "page_error",
    ],
)
async def test_page_two_failure_is_atomic_and_safe(case, session_factory, encryptor, monkeypatch, problem):
    count = 0
    before, _ = await _observation(session_factory)
    if problem == "limit":
        monkeypatch.setattr(transport, "_MAX_PAGES", 2)

    async def provider(request):
        nonlocal count
        count += 1
        if count == 1:
            return web.json_response({"models": [_OTHER], "nextPageToken": "private-cursor"})
        assert count == 2
        if problem.isdigit():
            return web.Response(status=int(problem), text="private-marker")
        if problem == "redirect":
            return web.Response(status=307, headers={"Location": "/private-marker"})
        if problem == "invalid":
            return web.Response(content_type="application/json", text='{"models":[],"models":[]}')
        if problem == "oversized":
            return web.json_response({"models": [], "diagnostic": "x" * (transport._PAGE_BYTES + 1)})
        if problem == "data":
            return web.Response(text="{}")
        return web.json_response(
            {
                "embedded": {"error": {"code": 403, "message": "private-marker"}},
                "cycle": {"models": [], "nextPageToken": "private-cursor"},
                "conflict": {"models": [_OTHER | {"supportedGenerationMethods": ["countTokens"]}]},
                "secret": {"models": [_OTHER | {"name": f"models/{ACCESS}"}]},
                "limit": {"models": [], "nextPageToken": "different"},
                "bad_token": {"models": [], "nextPageToken": "invalid\n"},
                "row_limit": {"models": [_OTHER] * 101},
                "missing": {},
                "mixed": {"models": [_METADATA, {"name": "models/opaque", "supportedGenerationMethods": [True]}]},
                "bad_name": {"models": [_OTHER | {"name": "models/../../bad"}]},
                "echo": {"models": [_OTHER | {"name": "models/private-cursor"}]},
                "page_error": {"models": [_METADATA], "errors": ["private-marker"]},
            }[problem]
        )

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _refresh(case, session_factory)
    assert count == 2
    assert all(value not in str(caught.value) for value in (ACCESS, _PROJECT, "private-marker", "private-cursor"))
    status = {"401": "reauth_required", "403": "project_denied", "embedded": "project_denied"}.get(
        problem, "catalog_unavailable"
    )
    sync, models = await _observation(session_factory)
    assert sync.status == status and sync.last_success_at == before.last_success_at and models == {_NATIVE}
    assert await _eligible(session_factory) == ({_NATIVE} if status == "catalog_unavailable" else set())
    if problem == "401":
        assert await case.pool.acquire(_PROVIDER, selection=ServingSelection(exclusive=True)) is None
        await _seed(
            session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, access="renewed", provider_project_id=_PROJECT
        )
        assert await _eligible(session_factory) == set()
        assert await case.pool.acquire(_PROVIDER, selection=ServingSelection(required_owner=case.scope.owner)) is None


@pytest.mark.parametrize("problem", ["project", "grant", "approval", "before_publish", "newer", "commit"])
async def test_race_or_failed_publication_cannot_publish_partial_inventory(
    case, session_factory, encryptor, monkeypatch, problem
):
    seen = []

    async def winner(request):
        return web.json_response({"models": [_OTHER | {"name": "models/winner"}]})

    async def provider(request):
        seen.append(request.method)
        if problem == "project":
            async with session_factory() as session:
                repo = ProviderAccountRepository(session, encryptor)
                stored = await repo.get(_PROVIDER, _ACCOUNT)
                assert stored is not None
                assert await repo.set_provider_project_id_if_unchanged(
                    _PROVIDER,
                    _ACCOUNT,
                    expected_access_token_encrypted=stored.access_token_encrypted,
                    expected_provider_project_id=_PROJECT,
                    provider_project_id="project-two",
                )
        elif problem == "grant":
            await _seed(
                session_factory,
                encryptor,
                GEMINI_PROVIDER,
                _ACCOUNT,
                provider_project_id=_PROJECT,
                last_refresh=case.scope.owner.last_refresh,
                access="changed",
            )
        elif problem in ("approval", "before_publish"):
            case.access = replace(case.access, approved_api_project=None)
        elif problem == "newer":
            second = ProviderServingPool(session_factory, encryptor)
            with monkeypatch.context() as patch:
                patch.setattr(transport, "_MODELS", other_url)
                assert await _refresh(case, session_factory, pool=second) == ("winner",)
        elif problem == "commit":
            original = catalog_repository.replace_capabilities

            async def fail(*args):
                await original(*args)
                raise RuntimeError("private-marker")

            monkeypatch.setattr(catalog_repository, "replace_capabilities", fail)
        extra = {} if problem in ("before_publish", "commit") else {"nextPageToken": "second"}
        return web.json_response({"models": [_OTHER], **extra})

    async with stub_source_upstreams() as start:
        other_url = f"{await start(winner)}/models"
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as caught:
            await _refresh(case, session_factory)
    assert seen == ["GET"]
    assert _code(caught.value) == {
        "commit": "model_source_lookup_unavailable",
        "approval": "gemini_api_not_approved",
        "before_publish": "gemini_api_not_approved",
    }.get(problem, "gemini_access_changed")
    assert "private-marker" not in str(caught.value)
    expected = {"newer": {"winner"}, "project": set(), "grant": set()}.get(problem, {_NATIVE})
    assert await _eligible(session_factory) == expected
    assert not await _eligible(session_factory, "project-two")
    sync, models = await _observation(session_factory)
    assert sync.status == {"newer": "configured", "commit": "catalog_unavailable"}.get(problem, "superseded")
    assert models == ({"winner"} if problem == "newer" else {_NATIVE})


@pytest.mark.parametrize("stop", ["cancel", "timeout"])
async def test_interrupted_refresh_releases_claim_and_recovers(case, session_factory, monkeypatch, stop):
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def provider(request):
        if not waiting.is_set():
            waiting.set()
            await resume.wait()
        return web.json_response({"models": [_OTHER]})

    async with stub_source_upstreams() as start:
        url = await start(provider, handler_cancellation=True, shutdown_timeout=0.1)
        monkeypatch.setattr(transport, "_MODELS", f"{url}/models")
        if stop == "timeout":
            monkeypatch.setattr(transport, "SOURCE_HEADER_DEADLINE_SECONDS", 1.0)
        task = asyncio.create_task(_refresh(case, session_factory))
        try:
            await asyncio.wait_for(waiting.wait(), 5)
            with pytest.raises(ModelSourceForwardingError) as busy:
                await _refresh(case, session_factory)
            assert _code(busy.value) == "model_source_busy"
            if stop == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(ModelSourceForwardingError) as caught:
                    await task
                assert _code(caught.value) == "model_source_timeout"
        finally:
            resume.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await case.assert_free()
        sync, _ = await _observation(session_factory)
        assert sync.status == ("cancelled" if stop == "cancel" else "catalog_unavailable")
        assert await _eligible(session_factory) == {_NATIVE}
        assert await _refresh(case, session_factory) == ("other",)
        assert await _eligible(session_factory) == {"other"}
