from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from hashlib import sha256
from urllib.parse import parse_qsl, urlsplit

import pytest
from aiohttp import web
from sqlalchemy import select

from app.core.clients.oauth import pkce_challenge
from app.core.utils.time import to_utc_naive
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers import gemini_auth as auth
from tests.fixtures.fake_idp import CLIENT_SECRET, FakeIdp, SigningKey, b64url
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.simulation.virtual_time import VirtualClock

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_ID = "fixture.apps.googleusercontent.com"
_CALLBACK = "https://metis.example.org/api/provider-accounts/gemini/auth/callback"
_ISSUER = "https://accounts.google.com"
_PERMISSION = "https://www.googleapis.com/auth/generative-language.retriever"
_SUBJECT = "Unique-Owner"
_BINDING = "session-private-marker"
_PROJECT = "selected-project"
_ACCESS = "access-fixture"
_CODE = "code-private-marker"
_REFRESH = "refresh-fixture"


def _flow(clock=None, *, client_id=_ID, client_secret=CLIENT_SECRET, redirect_uri=_CALLBACK):
    return auth.GeminiOwnerFlow(
        clock=clock or VirtualClock(epoch_value=time.time()),
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
    )


def _begin(flow, subject=_SUBJECT):
    link = flow.begin(session_binding=_BINDING, project=_PROJECT, expected_subject=subject)
    url = urlsplit(link)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    params = dict(parse_qsl(url.query, strict_parsing=True))
    assert len(params) == len(parse_qsl(url.query))
    assert params["client_id"] == _ID and params["redirect_uri"] == _CALLBACK
    assert params["code_challenge_method"] == "S256" and params["response_type"] == "code"
    assert set(params["scope"].split()) == {"openid", "email", _PERMISSION}
    assert params["access_type"] == "offline" and "consent" in params["prompt"].split()
    assert params["state"] != params["nonce"] and len(params["state"]) >= 43
    assert all(value not in link for value in (CLIENT_SECRET, _BINDING, _PROJECT, _SUBJECT))
    return params


async def _finish(flow, params, **options):
    defaults = dict(session_binding=_BINDING, state=params["state"], code=_CODE, route=None, allow_direct_egress=True)
    return await flow.complete(**(defaults | options))


@pytest.fixture(scope="module")
def idp():
    return FakeIdp()


def _tokens(idp, params, *, signer=None, **claims):
    payload = {
        "iss": _ISSUER,
        "aud": _ID,
        "azp": _ID,
        "at_hash": b64url(sha256(_ACCESS.encode()).digest()[:16]),
        "email": "Owner@Example.ORG",
        "email_verified": True,
    }
    token = idp.id_token(nonce=params["nonce"], subject=_SUBJECT, claims=payload | claims, key=signer)
    return dict(
        access_token=_ACCESS,
        refresh_token=_REFRESH,
        id_token=token,
        token_type="Bearer",
        expires_in=3600,
        scope=f"https://www.googleapis.com/auth/userinfo.email {_PERMISSION} openid",
    )


@pytest.fixture
async def google(monkeypatch, idp):
    calls = []
    replies: dict[str, web.Response | Callable[[], Awaitable[web.Response]]] = {
        "keys": web.json_response(idp.jwks_document())
    }

    async def handler(request):
        action = request.path.split("/")[-1]
        calls.append((action, request.method, dict(await request.post()), dict(request.headers)))
        reply = replies[action]
        return reply if isinstance(reply, web.Response) else await reply()

    assert auth._TOKEN == "https://oauth2.googleapis.com/token"
    assert auth._KEYS == "https://www.googleapis.com/oauth2/v3/certs"
    async with stub_source_upstreams() as start:
        base = await start(handler, shutdown_timeout=1)
        monkeypatch.setattr(auth, "_TOKEN", f"{base}/token")
        monkeypatch.setattr(auth, "_KEYS", f"{base}/keys")
        yield calls, replies


@pytest.mark.parametrize("verified,subject", [(True, None), ("true", _SUBJECT), (False, _SUBJECT), (None, _SUBJECT)])
@pytest.mark.usefixtures("db_setup")
async def test_signed_google_grant_is_scoped_and_inert(idp, google, caplog, verified, subject):
    calls, replies = google
    clock = VirtualClock(epoch_value=time.time())
    flow = _flow(clock)
    params = _begin(flow, subject)
    tokens = _tokens(idp, params, email_verified=verified)
    replies["token"] = web.json_response(tokens, headers={"Set-Cookie": "unused=abc"})
    proof = await _finish(flow, params)
    assert [item[:2] for item in calls] == [("token", "POST"), ("keys", "GET")]
    form = calls[0][2]
    verifier = form.pop("code_verifier")
    assert pkce_challenge(verifier) == params["code_challenge"]
    assert form == {
        "code": _CODE,
        "client_id": _ID,
        "client_secret": CLIENT_SECRET,
        "redirect_uri": _CALLBACK,
        "grant_type": "authorization_code",
    }
    assert not calls[1][2]
    for *_, headers in calls:
        assert not {"Authorization", "Cookie", "x-goog-user-project"}.intersection(headers)
    assert proof.subject == _SUBJECT and proof.project == _PROJECT
    assert proof.email == ("owner@example.org" if verified else None)
    assert proof.expires_at == to_utc_naive(clock.now()) + timedelta(seconds=3600)
    assert proof.access_token == _ACCESS and proof.refresh_token == _REFRESH
    rendered = repr(proof) + repr(flow) + caplog.text
    for marker in (
        CLIENT_SECRET,
        params["state"],
        params["nonce"],
        _BINDING,
        _CODE,
        _SUBJECT,
        _PROJECT,
        verifier,
        _ACCESS,
        _REFRESH,
        tokens["id_token"],
        "@example.org",
    ):
        assert marker not in rendered
    async with SessionLocal() as db:
        assert (await db.scalar(select(ProviderAccount).where(ProviderAccount.provider_key == "gemini"))) is None
    with pytest.raises(auth.GeminiOwnerError, match="attempt"):
        await _finish(flow, params)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "option",
    [
        {"client_id": ""},
        {"client_secret": " "},
        {"redirect_uri": "http://metis.example.org/api/provider-accounts/gemini/auth/callback"},
        {"redirect_uri": _CALLBACK + "?return=private-marker"},
        {"redirect_uri": _CALLBACK.replace("gemini", "cursor")},
        {"redirect_uri": _CALLBACK.replace("metis.", "a@metis.")},
        {"redirect_uri": _CALLBACK.replace("metis.example.org", "127.0.0.1")},
    ],
)
async def test_rejects_bad_client_configuration(option):
    with pytest.raises(auth.GeminiOwnerError, match="config") as caught:
        _flow(**option)
    assert "private-marker" not in str(caught.value)


async def test_invalid_or_expired_attempts_do_not_exchange(google):
    calls, _ = google
    clock = VirtualClock(epoch_value=time.time())
    flow = _flow(clock)
    for options in ({"project": "bad_project"}, {"expected_subject": " "}, {"session_binding": ""}):
        with pytest.raises(auth.GeminiOwnerError):
            flow.begin(**({"session_binding": _BINDING, "project": _PROJECT} | options))
    params = _begin(flow)
    for options in ({"session_binding": "other"}, {"state": "different"}, {"state": "\ud800"}):
        with pytest.raises(auth.GeminiOwnerError, match="attempt"):
            await _finish(flow, params, **options)
    with pytest.raises(auth.GeminiOwnerError, match="denied"):
        await _finish(flow, params, error="private-marker", code=None)
    with pytest.raises(auth.GeminiOwnerError, match="attempt"):
        await _finish(flow, params)
    for extra in ({"code": "  "}, {"code": "a" * 10000}, {"error": "access_denied"}, {"allow_direct_egress": False}):
        params = _begin(flow)
        with pytest.raises(auth.GeminiOwnerError):
            await _finish(flow, params, **extra)
        with pytest.raises(auth.GeminiOwnerError, match="attempt"):
            await _finish(flow, params)
    pending = [_begin(flow) for _ in range(8)]
    assert len({p["state"] for p in pending}) == len({p["nonce"] for p in pending}) == 8
    with pytest.raises(auth.GeminiOwnerError, match="busy"):
        _begin(flow)
    clock.advance(600)
    with pytest.raises(auth.GeminiOwnerError, match="attempt"):
        await _finish(flow, pending[-1])
    _begin(flow)
    assert not calls


@pytest.mark.parametrize("cancel", [False, True])
async def test_concurrent_callback_consumes_one_attempt(idp, google, cancel):
    calls, replies = google
    flow = _flow()
    params = _begin(flow)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed():
        entered.set()
        await release.wait()
        return web.json_response(_tokens(idp, params))

    replies["token"] = delayed
    first = asyncio.create_task(_finish(flow, params))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        with pytest.raises(auth.GeminiOwnerError, match="attempt"):
            await _finish(flow, params)
        if cancel:
            first.cancel()
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            assert (await first).subject == _SUBJECT
        with pytest.raises(auth.GeminiOwnerError, match="attempt"):
            await _finish(flow, params)
        assert [c[0] for c in calls] == (["token"] if cancel else ["token", "keys"])
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)


@pytest.mark.parametrize(
    "case",
    [
        "iss",
        "aud",
        "azp",
        "exp",
        "iat",
        "sub",
        "nonce",
        "at_hash",
        "other_subject",
        "other_signer",
        "unknown_key",
        "duplicate_key",
        "bad_keys",
        "missing_access_hash",
        "expired_access",
        "access_token",
        "refresh_token",
        "token_type",
        "bool_lifetime",
        "scope",
        "wrong_scope",
        "extra_scope",
        "missing_email_scope",
        "redirect",
        "key_redirect",
        "http",
        "too_big",
        "duplicate_field",
        "bad_type",
        "bad_token",
        "late",
        "interrupted",
    ],
)
async def test_refused_or_incomplete_proof_stays_private_and_single_use(case, idp, google, caplog):
    calls, replies = google
    clock = VirtualClock(epoch_value=time.time())
    flow = _flow(clock)
    params = _begin(flow)
    claims = {
        "iss": "https://other.invalid",
        "aud": "alien",
        "azp": "alien",
        "iat": int(time.time()) - 180,
        "exp": int(time.time()) - 1,
        "sub": " ",
        "nonce": "other",
        "at_hash": "other",
    }
    token = _tokens(idp, params, **({case: claims[case]} if case in claims else {}))
    if case == "other_subject":
        token = _tokens(idp, params, sub=_SUBJECT.lower())
    if case == "other_signer":
        token = _tokens(idp, params, signer=SigningKey.rsa(idp.keys[0].kid))
    if case == "unknown_key":
        token = _tokens(idp, params, signer=SigningKey.rsa("other"))
    if case == "duplicate_key":
        replies["keys"] = web.json_response({"keys": [idp.keys[0].jwk()] * 2})
    if case == "bad_keys":
        replies["keys"] = web.json_response({"keys": []})
    if case == "missing_access_hash":
        token = _tokens(idp, params, at_hash=None)
    if case in {"access_token", "refresh_token", "scope"}:
        token.pop(case)
    if case == "expired_access":
        token["expires_in"] = 0
    if case == "bool_lifetime":
        token["expires_in"] = True
    if case == "token_type":
        token["token_type"] = "Other"
    if case == "wrong_scope":
        token["scope"] = "openid email"
    if case == "missing_email_scope":
        token["scope"] = f"openid {_PERMISSION}"
    if case == "extra_scope":
        token["scope"] = f"openid email {_PERMISSION} https://www.googleapis.com/auth/cloud-platform"
    if case == "bad_token":
        token["id_token"] = "private-marker"
    replies["token"] = web.json_response(token)
    if case in {"redirect", "key_redirect"}:
        replies["token" if case == "redirect" else "keys"] = web.Response(
            status=307, headers={"Location": "/private-marker"}
        )
    if case == "http":
        replies["token"] = web.json_response(
            {"error": "invalid_grant", "error_description": "private-marker"}, status=400
        )
    if case == "too_big":
        replies["token"] = web.json_response(token | {"padding": "x" * 262145})
    if case == "duplicate_field":
        replies["token"] = web.Response(
            text='{"id_token":"private-marker","id_token":"x"}', content_type="application/json"
        )
    if case == "bad_type":
        replies["keys"] = web.Response(text="{}")
    if case in {"late", "interrupted"}:

        async def late():
            if case == "interrupted":
                clock.advance(600)
            else:
                clock.advance(2)
            return web.json_response(idp.jwks_document())

        if case == "late":
            replies["token"] = web.json_response(token | {"expires_in": 1})
        replies["keys"] = late
    with pytest.raises(auth.GeminiOwnerError) as caught:
        await _finish(flow, params)
    with pytest.raises(auth.GeminiOwnerError, match="attempt"):
        await _finish(flow, params)
    assert [c[0] for c in calls] in (["token"], ["token", "keys"])
    if case in {"scope", "wrong_scope", "missing_email_scope", "extra_scope"}:
        assert len(calls) == 1
        expected = "unexpected" if case == "extra_scope" else "missing"
        assert str(caught.value) == f"gemini_owner_scope_{expected}"
    if case == "other_subject":
        assert str(caught.value) == "gemini_owner_mismatch"
    rendered = repr(caught.value) + str(caught.value) + caplog.text
    for marker in (
        _CODE,
        _ACCESS,
        _REFRESH,
        _PROJECT,
        _SUBJECT,
        CLIENT_SECRET,
        "private-marker",
        params["state"],
        params["nonce"],
    ):
        assert marker not in rendered
