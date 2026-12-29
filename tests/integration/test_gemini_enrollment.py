from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from aiohttp import web
from sqlalchemy import select

from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import ModelSource, ProviderAccount, ProviderAccountModelCapability, ProviderAccountModelSync
from app.db.session import SessionLocal
from app.modules.account_providers import catalog_repository
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import GeminiOwnerProof
from app.modules.account_providers.gemini_enrollment import GeminiCatalogApproval, GeminiEnrollmentError, enroll_gemini
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner, ServingSelection
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources import gemini_transport
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_owner import _ACCESS, _PROJECT, _REFRESH, _SUBJECT, _begin, _finish, _flow, _tokens
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_transport import _METADATA, _NATIVE
from tests.integration.test_provider_accounts_api import ONBOARD_URL, _onboard_payload, _set_state

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PROVIDER = ProviderKey.GEMINI
_SECOND = {"name": "models/second", "supportedGenerationMethods": ["generateContent"]}
_EMBED = {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}
_EMAIL = "owner@example.org"


def _proof(**changes):
    return replace(
        GeminiOwnerProof(_SUBJECT, _EMAIL, _PROJECT, _ACCESS, _REFRESH, utcnow() + timedelta(minutes=30)), **changes
    )


def _approved(reconnect=None):
    return GeminiCatalogApproval(_SUBJECT, _PROJECT, _NATIVE, reconnect)


async def _enroll(proof=None, *, reconnect=None, approval=None, model=_NATIVE, direct=True):
    return await enroll_gemini(
        proof or _proof(),
        model=model,
        reconnect=reconnect,
        current_approval=approval or (lambda: _approved(reconnect)),
        session_factory=SessionLocal,
        encryptor=TokenEncryptor(),
        route=None,
        allow_direct_egress=direct,
    )


async def _stored():
    async with SessionLocal() as db:
        result = []
        for table in (ProviderAccount, ProviderAccountModelCapability, ProviderAccountModelSync, ModelSource):
            result.append(
                tuple((await db.execute(select(table.__table__).order_by(*table.__table__.primary_key))).all())
            )
        return tuple(result)


@pytest.fixture
async def catalog(db_setup, monkeypatch):
    calls = []

    async def default(request):
        return web.json_response({"models": [_METADATA]})

    handlers = [default]

    async def serve(request):
        calls.append((request.method, request.path, request.headers.get("x-goog-user-project")))
        assert request.method == "GET" and request.path == "/v1/models" and not await request.read()
        assert request.headers["x-goog-user-project"] == _PROJECT
        return await handlers[0](request)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(serve, shutdown_timeout=1)}/models")
        yield calls, handlers


async def test_google_consent_to_encrypted_account_and_confirmed_catalog(idp, google, catalog):
    auth_calls, replies = google
    flow = _flow()
    params = _begin(flow)
    replies["token"] = web.json_response(_tokens(idp, params))
    grant = await _finish(flow, params)
    calls, handlers = catalog

    async def page(request):
        assert request.headers["Authorization"] == f"Bearer {_ACCESS}"
        assert await _stored() == ((), (), (), ())
        if len(calls) == 1:
            return web.json_response({"models": [_SECOND, _EMBED], "nextPageToken": "opaque"})
        assert request.query["pageToken"] == "opaque"
        return web.json_response({"models": [_METADATA, _SECOND]})

    handlers[0] = page
    result = await _enroll(grant)
    assert result.created and result.previous_state is None and result.state == ProviderAccountState.ACTIVE
    assert result.models == (_NATIVE, "second") and len(auth_calls) == len(calls) == 2
    assert all(value not in repr(result) for value in (_ACCESS, _REFRESH, _EMAIL, _SUBJECT, _PROJECT))
    account = result.owner.account_key
    assert account.startswith("gemini-api-") and _SUBJECT not in account
    async with SessionLocal() as db:
        row = await db.get(ProviderAccount, ("gemini", account))
        assert row is not None
        assert (row.identity_subject, row.email, row.provider_project_id, row.access_expires_at) == (
            _SUBJECT,
            _EMAIL,
            _PROJECT,
            grant.expires_at,
        )
        assert row.request_log_ref and row.id_token_encrypted is None
        assert row.refresh_token_encrypted is not None
        assert (
            _ACCESS.encode() not in row.access_token_encrypted and _REFRESH.encode() not in row.refresh_token_encrypted
        )
        stored = ProviderAccountRepository(db, TokenEncryptor()).decrypt_credentials(row)
        assert stored.access_token == _ACCESS and stored.refresh_token == _REFRESH
        assert await confirmed_provider_models(db, _PROVIDER, provider_project_id=_PROJECT) == {_NATIVE, "second"}
        assert not await confirmed_provider_models(db, _PROVIDER, provider_project_id="another-project")
        assert not await db.scalar(select(ModelSource))
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    lease = await pool.acquire(
        _PROVIDER,
        selection=ServingSelection(
            required_owner=result.owner, provider_project_id=_PROJECT, upstream_model=_NATIVE, exclusive=True
        ),
    )
    assert lease and ServingOwner.from_lease(lease) == result.owner
    pool.release(lease)


@pytest.mark.parametrize(
    "problem,reason",
    [
        ("no_approval", "gemini_api_not_approved"),
        ("approval_subject", "gemini_api_not_approved"),
        ("approval_project", "gemini_api_not_approved"),
        ("approval_model", "gemini_api_not_approved"),
        ("approval_target", "gemini_api_not_approved"),
        ("invalid_project", "gemini_project_required"),
        ("expired", "gemini_grant_expired"),
        ("invalid_model", "gemini_model_unavailable"),
        ("wrong_project", "gemini_identity_conflict"),
        ("wrong_owner", "gemini_identity_conflict"),
        ("no_route", "model_source_unreachable"),
        ("lookup_error", "gemini_approval_unavailable"),
    ],
)
async def test_rejects_bad_enrollment_before_provider_io(catalog, problem, reason):
    calls, _ = catalog
    initial = await _enroll()
    calls.clear()
    before = await _stored()
    owner = initial.owner
    grant = _proof()
    approval = _approved(owner)
    model = _NATIVE
    if problem == "no_approval":
        approval = None
    elif problem == "approval_subject":
        approval = replace(approval, subject="other")
    elif problem == "approval_project":
        approval = replace(approval, project="other-project")
    elif problem == "approval_model":
        approval = replace(approval, model="second")
    elif problem == "approval_target":
        approval = replace(approval, reconnect=None)
    elif problem == "invalid_project":
        grant = replace(grant, project="")
    elif problem == "expired":
        grant = replace(grant, expires_at=utcnow())
    elif problem == "invalid_model":
        model = "models/missing"
    elif problem == "wrong_project":
        owner = replace(owner, provider_project_id="other-project")
        approval = _approved(owner)
    elif problem == "wrong_owner":
        owner = replace(owner, provider_key="antigravity")
        approval = _approved(owner)

    def resolve():
        if problem == "lookup_error":
            raise ValueError("private-marker")
        return approval

    with pytest.raises(GeminiEnrollmentError) as caught:
        await _enroll(grant, reconnect=owner, approval=resolve, model=model, direct=problem != "no_route")
    assert str(caught.value) == reason and not calls and await _stored() == before


@pytest.mark.parametrize(
    "problem,reason",
    [
        ("denied", "gemini_project_denied"),
        ("revoked", "gemini_grant_rejected"),
        ("missing", "gemini_model_unavailable"),
        ("empty", "gemini_model_unavailable"),
        ("incomplete", "gemini_catalog_unavailable"),
        ("consent_lost", "gemini_api_not_approved"),
        ("flushed", "gemini_api_not_approved"),
        ("db", "gemini_enrollment_unavailable"),
        ("cancelled", None),
    ],
)
async def test_failed_reconnect_preserves_working_grant_and_inventory(catalog, monkeypatch, caplog, problem, reason):
    calls, handlers = catalog
    first = await _enroll()
    before = await _stored()
    calls.clear()
    approval = _approved(first.owner)

    async def fail(request):
        nonlocal approval
        assert request.headers["Authorization"] == "Bearer new-access"
        if problem == "consent_lost":
            approval = None
        if len(calls) == 1:
            return web.json_response({"models": [] if problem == "empty" else [_SECOND], "nextPageToken": "cursor"})
        if problem in ("denied", "revoked"):
            return web.Response(status=403 if problem == "denied" else 401, text="private-marker")
        if problem == "incomplete":
            return web.json_response({"models": [{"error": "private-marker"}]})
        return web.json_response({"models": [] if problem in ("missing", "empty") else [_METADATA]})

    handlers[0] = fail
    original = catalog_repository.replace_capabilities

    async def after_write(*args):
        nonlocal approval
        await original(*args)
        if problem == "flushed":
            approval = None
        if problem == "db":
            raise RuntimeError("private-marker")
        if problem == "cancelled":
            raise asyncio.CancelledError

    monkeypatch.setattr(catalog_repository, "replace_capabilities", after_write)
    with pytest.raises(GeminiEnrollmentError if reason else asyncio.CancelledError) as caught:
        await _enroll(_proof(access_token="new-access"), reconnect=first.owner, approval=lambda: approval)
    if reason:
        assert str(caught.value) == reason
    assert len(calls) == (1 if problem == "consent_lost" else 2)
    assert "private-marker" not in caplog.text and await _stored() == before


@pytest.mark.parametrize("state", ["active", "paused", "reauth_required", "banned", "retired"])
async def test_reconnect_respects_operator_and_invalidates_old_generation(catalog, async_client, state):
    created = await _enroll()
    key = created.owner.account_key
    if state != "active":
        assert (await _set_state(async_client, "gemini", key, state)).status_code == 200
    before = await _stored()
    if state in ("retired", "banned"):
        with pytest.raises(GeminiEnrollmentError, match="gemini_account_inactive"):
            await _enroll(reconnect=created.owner)
        assert before == await _stored()
        return
    grant = _proof(email="changed@example.org", access_token="replacement")
    result = await _enroll(grant, reconnect=created.owner)
    assert not result.created and result.previous_state.value == state and result.owner != created.owner
    assert result.owner.account_key == key and result.state.value == ("paused" if state == "paused" else "active")
    after = await _stored()
    (row,) = after[0]
    assert row.email == grant.email and row.request_log_ref == before[0][0].request_log_ref
    async with SessionLocal() as db:
        assert await confirmed_provider_models(db, _PROVIDER) == (set() if state == "paused" else {_NATIVE})
    with pytest.raises(GeminiEnrollmentError, match="gemini_identity_conflict"):
        await _enroll(reconnect=created.owner)
    manual = await async_client.post(ONBOARD_URL, json=_onboard_payload(accountKey=key, identitySubject=None))
    assert manual.status_code == 409 and after == await _stored()


@pytest.mark.parametrize("collision", ["subject", "email", "other_provider"])
async def test_manual_hints_do_not_select_an_account(catalog, async_client, collision):
    other = collision == "other_provider"
    args = dict(
        provider="antigravity" if other else "gemini",
        identitySubject=None if collision == "email" else _SUBJECT,
        email=None if collision == "subject" else " OWNER@EXAMPLE.ORG ",
    )
    assert (await async_client.post(ONBOARD_URL, json=_onboard_payload(**args))).status_code == 200
    before = await _stored()
    if other:
        assert (await _enroll()).created
        assert len((await _stored())[0]) == 2
    else:
        with pytest.raises(GeminiEnrollmentError, match="gemini_identity_conflict"):
            await _enroll()
        assert before == await _stored()


async def test_manual_email_collision_during_discovery_wins_and_blocks_duplicate(catalog, async_client):
    calls, handlers = catalog

    async def concurrent_import(request):
        manual = _onboard_payload(email=" OWNER@EXAMPLE.ORG ", identitySubject=None)
        assert (await async_client.post(ONBOARD_URL, json=manual)).status_code == 200
        return web.json_response({"models": [_METADATA]})

    handlers[0] = concurrent_import
    with pytest.raises(GeminiEnrollmentError, match="gemini_identity_conflict"):
        await _enroll()
    accounts, capabilities, attempts, sources = await _stored()
    assert len(calls) == len(accounts) == 1 and accounts[0].identity_subject is None
    assert not capabilities and not attempts and not sources


async def test_enrolled_email_blocks_manual_alias_and_wrong_subject_reconnect(catalog, async_client):
    calls, _ = catalog
    first = await _enroll()
    before = await _stored()
    alias = _onboard_payload(email=" OWNER@EXAMPLE.ORG ", identitySubject=None)
    response = await async_client.post(ONBOARD_URL, json=alias)
    assert response.status_code == 409 and response.json()["error"]["code"] == "gemini_identity_conflict"
    with pytest.raises(GeminiEnrollmentError, match="gemini_identity_conflict"):
        await _enroll(
            _proof(subject="other"),
            reconnect=first.owner,
            approval=lambda: replace(_approved(first.owner), subject="other"),
        )
    assert len(calls) == 1 and await _stored() == before


@pytest.mark.parametrize("renew", [False, True])
async def test_concurrent_grants_have_one_winner(catalog, renew):
    _, handlers = catalog
    previous = (await _enroll()).owner if renew else None
    ready = asyncio.Barrier(2)

    async def both(request):
        await asyncio.wait_for(ready.wait(), 3)
        extra = request.headers["Authorization"].split()[-1].removeprefix("candidate-")
        return web.json_response({"models": [_METADATA, _SECOND | {"name": "models/" + extra}]})

    handlers[0] = both
    outcomes = await asyncio.gather(
        *(_enroll(_proof(access_token="candidate-" + name), reconnect=previous) for name in ("first", "second")),
        return_exceptions=True,
    )
    assert (
        sum(isinstance(item, GeminiEnrollmentError) and str(item) == "gemini_identity_conflict" for item in outcomes)
        == 1
    )
    (winner,) = [item for item in outcomes if not isinstance(item, BaseException)]
    assert winner.created is not renew
    async with SessionLocal() as db:
        (row,) = (await db.scalars(select(ProviderAccount))).all()
        actual = TokenEncryptor().decrypt(row.access_token_encrypted).removeprefix("candidate-")
        assert await confirmed_provider_models(db, _PROVIDER) == set(winner.models) == {actual, _NATIVE}
