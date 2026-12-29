from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest
from aiohttp import web
from sqlalchemy import update

from app.core.utils.sse import format_sse_event
from app.db.models import ProviderAccount
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ServingRoute, ServingSelection
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_transport import _ACCOUNT, _METADATA, _NATIVE, _PROJECT, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import _seed
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_gemini_grant_has_local_route(case, session_factory, encryptor):
    async with session_factory() as session:
        row = await ProviderAccountRepository(session, encryptor).get(ProviderKey.GEMINI, _ACCOUNT)
        assert row is not None
        ref = row.request_log_ref
    assert ref is not None and UUID(hex=ref).version == 4
    lease = await case.pool.acquire(
        ProviderKey.GEMINI,
        selection=ServingSelection(
            exclusive=True, required_owner=case.scope.owner, provider_project_id=_PROJECT, upstream_model=_NATIVE
        ),
    )
    assert lease is not None
    try:
        assert lease.route == ServingRoute(ref, "owner")
    finally:
        case.pool.release(lease)


@pytest.mark.parametrize("stream", [False, True])
async def test_exchange_observes_validated_route_once_before_http(
    case, monkeypatch, session_factory, encryptor, stream
):
    async with session_factory() as session:
        row = await ProviderAccountRepository(session, encryptor).get(ProviderKey.GEMINI, _ACCOUNT)
        assert row is not None
        expected = ServingRoute(row.request_log_ref, "owner")
    routes = []
    methods = []

    async def provider(request):
        assert routes == [expected]
        methods.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        event = _event({"text": "ok"})
        if stream:
            return web.Response(text=format_sse_event(event), content_type="text/event-stream")
        return web.json_response(event)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with transport.open_gemini_exchange(
            case.history,
            await case.turn(stream),
            pool=case.pool,
            resolve_access=case.resolve,
            route=None,
            allow_direct_egress=True,
            on_route=routes.append,
        ) as exchange:
            assert [frame async for frame in exchange.frames]
            assert exchange.projector.completion().payload["status"] == "completed"
    assert methods == ["GET", "POST"]
    assert routes == [expected]


async def test_gemini_reauth_sets_missing_ref_and_preserves_assigned_ref(case, session_factory, encryptor):
    async with session_factory() as session:
        await session.execute(
            update(ProviderAccount)
            .where(ProviderAccount.provider_key == ProviderKey.GEMINI.value, ProviderAccount.account_key == _ACCOUNT)
            .values(request_log_ref=None)
        )
        await session.commit()
    lease = await case.pool.acquire(
        ProviderKey.GEMINI, selection=ServingSelection(exclusive=True, required_owner=case.scope.owner)
    )
    assert lease is not None
    assert lease.route == ServingRoute(None, "owner")
    assert await case.pool.report_auth_rejected(lease)

    refs = []
    for access in ("reauthorized-fixture", "reauthorized-again-fixture"):
        await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, access=access, provider_project_id=_PROJECT)
        async with session_factory() as session:
            row = await ProviderAccountRepository(session, encryptor).get(ProviderKey.GEMINI, _ACCOUNT)
            assert row is not None
            refs.append(row.request_log_ref)
    assert refs[0] is not None and UUID(hex=refs[0]).version == 4
    assert refs[1] == refs[0]


async def test_exchange_does_not_observe_stale_lease(case, monkeypatch, session_factory, encryptor):
    routes = []
    access_checks = 0

    async def resolve():
        nonlocal access_checks
        access_checks += 1
        if access_checks == 2:
            await _seed(
                session_factory,
                encryptor,
                GEMINI_PROVIDER,
                _ACCOUNT,
                access="replacement",
                provider_project_id=_PROJECT,
            )
        return await case.resolve()

    def no_http(*args):
        pytest.fail("stale grant reached HTTP setup")

    monkeypatch.setattr(transport, "_session", no_http)
    with pytest.raises(ModelSourceForwardingError) as caught:
        async with transport.open_gemini_exchange(
            case.history,
            await case.turn(False),
            pool=case.pool,
            resolve_access=resolve,
            route=None,
            on_route=routes.append,
        ):
            pytest.fail("stale grant opened an exchange")
    assert _code(caught.value) == "gemini_access_changed"
    assert access_checks == 2
    assert routes == []


async def test_exchange_does_not_synthesize_missing_lease_route(case, monkeypatch):
    routes = []
    acquire = case.pool.acquire

    async def acquire_without_route(*args, **kwargs):
        lease = await acquire(*args, **kwargs)
        assert lease is not None
        return replace(lease, route=None)

    monkeypatch.setattr(case.pool, "acquire", acquire_without_route)
    with pytest.raises(ModelSourceForwardingError) as caught:
        async with transport.open_gemini_exchange(
            case.history,
            await case.turn(False),
            pool=case.pool,
            resolve_access=case.resolve,
            route=None,
            on_route=routes.append,
        ):
            pytest.fail("exchange opened without authorized egress")
    assert _code(caught.value) == "model_source_unreachable"
    assert routes == []
