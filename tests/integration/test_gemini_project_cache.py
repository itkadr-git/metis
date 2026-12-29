from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web
from fastapi import Request
from sqlalchemy import delete, select, update

from app.core.utils.sse import format_sse_event
from app.db.models import RequestLog
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.gemini_mapping import gemini_source_id
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.read_snapshots.collectors import report_snapshot
from app.modules.read_snapshots.keys import report_parameters
from app.modules.reports.repository import ReportsRepository
from app.modules.reports.rollup import fold_next_report_slice
from app.modules.reports.service import ReportsService
from app.modules.request_logs.repository import RequestLogsRepository
from app.modules.request_logs.service import RequestLogsService
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_transport import _METADATA, _NAME, _NATIVE, _PROJECT
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import _seed
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event
from tests.unit.test_provider_project_grants import _observe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_OTHER = "project-two"
_START = datetime(2026, 3, 10, 4)
_END = _START + timedelta(hours=1)


@pytest.fixture
async def projects(case, project, session_factory, encryptor):
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, "second", provider_project_id=_OTHER, access="synthetic-other"
    )
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, ProviderKey.GEMINI, "second", _NATIVE)
        row = await repo.get(ProviderKey.GEMINI, "second")
        assert row is not None
        other = ServingOwner.from_grant("gemini", "second", row.last_refresh, row.access_token_encrypted, _OTHER)

    async def approval(owner):
        assert owner == other
        return _OTHER

    second = GeminiProjectSource(other, session_factory, approval)
    ids = await project.configure((_ALIAS,)), await second.configure((_ALIAS,))
    await _key(session_factory, *ids)
    return (project, second), ids


def _downstream():
    async def receive():
        return {"type": "http.request", "body": b""}

    headers = [(b"user-agent", b"codex"), (b"thread-id", b"external-marker"), (b"session_id", b"local-session")]
    return Request({"type": "http", "headers": headers}, receive)


@pytest.mark.parametrize("stream", [False, True])
async def test_identical_continuations_keep_distinct_project_threads(
    case, projects, session_factory, monkeypatch, stream
):
    pair, (left, right) = projects
    observed = {_PROJECT: [], _OTHER: []}
    samples = {_PROJECT: (800, 0, None), _OTHER: (0, 3000, 1000)}

    async def provider(request):
        project_id = request.headers["x-goog-user-project"]
        assert project_id in observed
        assert all("session" not in h.lower() and "thread" not in h.lower() for h in request.headers)
        if request.method == "GET":
            return web.json_response(_METADATA)
        index = len(observed[project_id])
        body = await request.read()
        assert b"local-session" not in body and b"external-marker" not in body
        observed[project_id].append(body)
        usage = {"promptTokenCount": (1000, 4000, 5000)[index], "candidatesTokenCount": 3}
        if (cached := samples[project_id][index]) is not None:
            usage["cachedContentTokenCount"] = cached
        event = _event({"text": "ok"})
        trailer = {"usageMetadata": usage}
        if stream:
            return web.Response(
                text=format_sse_event(event) + format_sse_event(trailer), content_type="text/event-stream"
            )
        return web.json_response(event | trailer)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        items = [{"role": "user", "content": "private-prompt"}, {"role": "assistant", "content": "first"}]
        for index in range(3):
            items.append({"role": "user", "content": f"next {index}"})
            request = _request(stream, v1=stream).model_copy(
                update={"input": list(items), "instructions": "private-note"}
            )
            for selected in reversed(pair) if index % 2 else pair:
                async with _open(case, selected, request, downstream=_downstream() if stream else None) as ex:
                    assert [frame async for frame in ex.frames]
                    assert ex.projector.completion().payload["status"] == "completed"
            items.append({"role": "assistant", "content": "ok"})
    assert len(set(observed[_PROJECT])) == 3 and observed[_PROJECT] == observed[_OTHER]
    async with session_factory() as session:
        await session.execute(update(RequestLog).values(requested_at=_START))
        await session.commit()
        service = ReportsService(ReportsRepository(session))
        day = _START.date()
        report = await service.get_reports(day, day, "UTC", model=_NAME, api_key_ids=[_KEY])
        assert report.summary.total_conversations == 2
        assert report.summary.total_requests == 6 and report.summary.cache_hit_ratio == pytest.approx(0.32)
        assert report.summary.cache_usage_known_requests == 5
        _, params, _ = report_parameters(day, day, "UTC", api_keys=[_KEY], model=_NAME)
        snapshot = (await report_snapshot(session, params))["report"]
        assert isinstance(snapshot, dict) and snapshot["summary"] == report.summary.model_dump(by_alias=True)
        logs = list(await session.scalars(select(RequestLog)))
        refs = set()
        for source in (left, right):
            scoped = [row for row in logs if row.model_source_id == source]
            assert len(scoped) == 3 and len({row.conversation_id for row in scoped}) == 1
            assert all(row.conversation_id and row.session_id == row.conversation_id for row in scoped)
            assert all(row.route_reason == "owner" and row.account_id is None for row in scoped)
            assert len({row.provider_account_ref for row in scoped}) == 1
            refs.add(scoped[0].provider_account_ref)
            for private in ("private-prompt", "private-note", "local-session", "external-marker", _PROJECT, _OTHER):
                assert all(private not in str(vars(row)) for row in scoped)
        assert len(refs) == 2 and None not in refs
        journal = RequestLogsService(RequestLogsRepository(session))
        for sensitive, identity in ((True, True), (True, False), (False, True)):
            page = await journal.list_recent(
                upstreams=[left], include_sensitive_metadata=sensitive, include_account_identity=identity
            )
            assert len(page.requests) == 3
            for entry in page.requests:
                assert bool(entry.conversation_id) == sensitive
                assert bool(entry.provider_account_ref) == (sensitive and identity)
                assert entry.route_reason == ("owner" if sensitive and identity else None)
        comparison = await service.compare_gemini_cache(
            _START, _END, source_ids=(left, right), api_key_id=_KEY, model=_NAME
        )
        a, b = comparison
        assert (a.source_id, a.known_requests, a.eligible_requests, a.cache_hit_ratio) == (left, 2, 3, 0.16)
        assert (b.source_id, b.known_requests, b.eligible_requests, b.cache_hit_ratio) == (right, 3, 3, 0.4)
        assert (a.missing_requests, a.zero_requests, a.sample_input_tokens, a.sample_cached_tokens) == (1, 1, 5000, 800)
        assert (b.missing_requests, b.zero_requests, b.sample_input_tokens, b.sample_cached_tokens) == (
            0,
            1,
            10000,
            4000,
        )
        while await fold_next_report_slice(session, _END):
            pass
        await session.execute(delete(RequestLog))
        await session.commit()
        folded = await service.get_reports(day, day, "UTC", model=_NAME, api_key_ids=[_KEY])
        assert folded.summary == report.summary
        retained = await service.compare_gemini_cache(
            _START, _END, source_ids=(left, right), api_key_id=_KEY, model=_NAME
        )
        assert all(not row.eligible_requests and row.cache_hit_ratio is None for row in retained)


async def test_retained_comparison_respects_scope_and_coverage(session_factory):
    left, right = gemini_source_id(_PROJECT), gemini_source_id(_OTHER)
    common = dict(
        model_source_kind="gemini_api",
        model_source_id=left,
        api_key_id=_KEY,
        model=_NAME,
        usage_origin="provider",
        requested_at=_START,
        status="success",
        input_tokens=100,
        cached_input_tokens=90,
        cache_reported=True,
    )
    variants = [
        {"requested_at": _START - timedelta(microseconds=1)},
        {"requested_at": _END},
        {"source": "limit_warmup"},
        {"request_kind": "warmup"},
        {"request_kind": "limit_warmup"},
        {"status": "error"},
        {"status": "cancelled"},
        {"api_key_id": "another"},
        {"model": "gemini/another"},
        {"model_source_kind": "gemini_subscription"},
        {"model_source_id": gemini_source_id("third-project")},
        {"cache_reported": False},
        {"cache_reported": None},
        {"usage_origin": "estimated"},
        {"cached_input_tokens": 101},
        {"cached_input_tokens": -1},
        {"input_tokens": None},
        {"cached_input_tokens": 0},
        {"model_source_id": right, "cached_input_tokens": None},
        {"model_source_id": right, "input_tokens": 0, "cached_input_tokens": 0},
    ]
    async with session_factory() as session:
        session.add_all([RequestLog(request_id=str(i), **(common | changes)) for i, changes in enumerate(variants)])
        await session.commit()
        service = ReportsService(ReportsRepository(session))
        local = timezone(timedelta(hours=8))
        start = _START.replace(tzinfo=timezone.utc).astimezone(local)
        b, a = await service.compare_gemini_cache(start, _END, source_ids=(right, left), api_key_id=_KEY, model=_NAME)
        assert (a.source_id, a.eligible_requests, a.known_requests, a.missing_requests) == (left, 7, 1, 6)
        assert (a.zero_requests, a.sample_input_tokens, a.cache_hit_ratio) == (1, 100, 0.0)
        assert (b.source_id, b.eligible_requests, b.known_requests, b.zero_requests) == (right, 2, 1, 1)
        assert b.sample_input_tokens == 0 and b.cache_hit_ratio is None


async def test_refuse_unbounded_or_ambiguous_project_comparison(session_factory, monkeypatch):
    left, right = gemini_source_id(_PROJECT), gemini_source_id(_OTHER)
    async with session_factory() as session:
        service = ReportsService(ReportsRepository(session))
        monkeypatch.setattr(session, "execute", lambda *a, **kw: pytest.fail("invalid comparison queried history"))
        for sources, key, model, end in [
            ((left, left), _KEY, _NAME, _END),
            ((left, ""), _KEY, _NAME, _END),
            ((left, _OTHER), _KEY, _NAME, _END),
            ((left, right), " ", _NAME, _END),
            ((left, right), _KEY, "other", _END),
            ((left, right), _KEY, _NAME, _START),
            ((left, right), _KEY, _NAME, _START + timedelta(days=8)),
        ]:
            with pytest.raises(ValueError):
                await service.compare_gemini_cache(_START, end, source_ids=sources, api_key_id=key, model=model)
