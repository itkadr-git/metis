from __future__ import annotations

import asyncio
from base64 import b64decode
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import delete, update

from app.core.openai.exceptions import ClientPayloadError
from app.core.utils.sse import parse_sse_data_json
from app.db.models import GeminiWebProfile
from app.db.session import SessionLocal
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.proxy import gemini_web_sessions as managed
from tests.integration.test_gemini_web_driver import _FIRST, _SCOPE, _SECOND, Output, _request
from tests.integration.test_gemini_web_images import Images, _sample
from tests.integration.test_gemini_web_images import _request as image
from tests.integration.test_gemini_web_media import Response, Session
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_COMPANY = str(uuid4())


def _address(number):
    return f"private-{number}@example.org"


class Client(Images):
    def __init__(self):
        super().__init__()
        self.shutdowns = 0
        self.shutdown_started = asyncio.Event()
        self.resume_close = asyncio.Event()
        self.resume_close.set()
        self.close_fails = False
        self.close_cancelled = False
        self.transport = Session(self, Response(self.raw), Response(_sample("WEBP", "blue"), "image/webp"))

    async def close(self):
        self.shutdowns += 1
        self.shutdown_started.set()
        await self.resume_close.wait()
        if self.close_cancelled:
            raise asyncio.CancelledError("private-cancel")
        if self.close_fails:
            raise RuntimeError("private-close")
        self.client = None


class Owner:
    def __init__(self):
        self.clock = VirtualClock()
        self.scheduler = VirtualScheduler(self.clock)
        self.calls = []
        self.confirmed = []
        self.allow = True
        self.expire_at_confirmation = False
        self.grants = {}
        self.sessions = managed.GeminiWebSessions(
            SessionLocal,
            resolve_grant=self.grants.get,
            authorize=self.authorize,
            confirm_unmetered=self.confirm,
            clock=self.clock,
            scheduler=self.scheduler,
        )

    async def authorize(self, scope, client, operation):
        self.calls.append((scope, client, operation))
        return self.allow

    async def confirm(self, scope, operation):
        self.confirmed.append((scope, operation))
        if self.expire_at_confirmation:
            self.clock.epoch_value += 300
        return True

    def issue(self, client, n=17, *, email=None, company=_COMPANY, expires=None, subject=None):
        self.grants[client] = managed.GeminiWebGrant(
            client=client,
            transport=client.client,
            profile_number=n,
            company_id=company,
            subject=subject if subject is not None else f"private-subject-{n}",
            email=_address(n) if email is None else email,
            email_verified=True,
            expires_at=self.clock.time() + 300 if expires is None else expires,
        )

    async def attach(self, client, n=17, *, email=None, company=_COMPANY, expires=None):
        self.issue(client, n, email=email, company=company, expires=expires)
        generation = await self.sessions.attach(client, profile_number=n, company_id=company)
        return replace(_SCOPE, profile_number=n, generation=generation)


@pytest.fixture
async def owner(db_setup):
    async with SessionLocal() as db, db.begin():
        for n in (17, 18):
            db.add(GeminiWebProfile(company_id=_COMPANY, number=n, email=_address(n)))
    o = Owner()
    yield o
    await o.scheduler.drain()
    assert not o.scheduler.owned_tasks and not o.scheduler.pending_timers


@pytest.mark.parametrize("first_image", [False, True])
async def test_one_turn_across_text_and_images_but_profiles_are_independent(owner, first_image):
    sessions = owner.sessions
    c, other = Client(), Client()
    scope, second = await owner.attach(c), await owner.attach(other, 18)
    c.wait_read = asyncio.Event()
    c.fault = "stall"
    first = (
        sessions.image(scope, image(False, False))
        if first_image
        else sessions.respond(scope, _request("one", stream=False))
    )
    task = asyncio.create_task(first)
    try:
        async with asyncio.timeout(3):
            await (c.blocked if first_image else c.wait_read).wait()
        for attempt in (
            sessions.image(scope, image(False, False)),
            sessions.respond(replace(scope, session_id="two"), _request("two", stream=False)),
        ):
            with pytest.raises(ModelSourceForwardingError) as busy:
                await attempt
            assert busy.value.status_code == 429
        answer = await sessions.respond(second, _request("other", stream=False))
        assert answer.payload["status"] == "completed" and other.closed == 1 and len(c.chats) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and c.closed == 1 and not c.shutdowns
    c.wait_read = None
    c.fault = ""
    await sessions.respond(scope, _request("new", stream=False))
    assert c.requests[-1][-1] == ("", "", "")
    await sessions.aclose()
    assert c.shutdowns == other.shutdowns == 1


async def test_managed_text_and_edit_keep_scoped_history_and_check_the_exact_operation(owner):
    sessions = owner.sessions
    c = Client()
    scope = await owner.attach(c)
    await sessions.respond(scope, _request("one"), send=c.write)
    assert c.events[-1]["type"] == "response.completed"
    for separate in (replace(scope, client_scope=b"other"), replace(scope, session_id="another")):
        with pytest.raises(ClientPayloadError):
            await sessions.respond(separate, _request("one", "first", "two", stream=False))
        await sessions.respond(separate, _request("separate", stream=False))
        assert c.requests[-1][-1] == ("", "", "")
    result = await sessions.image(scope, image(False, False))
    assert result and b64decode(result.data[0].b64_json) == c.raw

    async def send(frame):
        c.sent.append(frame)

    await sessions.image(scope, image(True, True), send=send)
    event, end = c.sent
    body = parse_sse_data_json(event)
    assert body and body["type"] == "image_edit.completed" and end == "data: [DONE]\n\n"
    encoded = body["b64_json"]
    assert isinstance(encoded, str) and b64decode(encoded, validate=True) == _sample("WEBP", "blue")
    c.results = [Output("second", metadata=list(_SECOND[:2]), rcid=_SECOND[2])]
    await sessions.respond(scope, _request("one", "first", "two", stream=False))
    assert c.requests[-1] == ("two", scope.upstream_model, _FIRST)
    assert {op for _, _, op in owner.calls} == {"text", "generation", "edit"}
    assert owner.confirmed == [(scope, "generation"), (scope, "edit")]
    await sessions.aclose()
    assert c.shutdowns == 1


@pytest.mark.parametrize(
    "reason",
    [
        "email",
        "organization",
        "missing",
        "empty",
        "expired",
        "infinite",
        "offline",
        "transport",
        "same_client",
        "same_profile",
        "shared_transport",
    ],
)
async def test_reject_invalid_or_duplicate_handoffs_before_taking_ownership(owner, reason, caplog):
    c = Client()
    duplicate = Client()
    kw = {}
    if reason == "email":
        kw["email"] = _address(18)
    if reason == "organization":
        kw["company"] = str(uuid4())
    if reason == "missing":
        kw["n"] = 19
    if reason == "empty":
        kw["n"] = True
    if reason == "expired":
        kw["expires"] = owner.clock.time()
    if reason == "infinite":
        kw["expires"] = float("inf")
    if reason == "offline":
        c.account_status.name = "UNAUTHENTICATED"
    if reason == "transport":
        c.client = None
    if reason in ("same_client", "same_profile", "shared_transport"):
        await owner.attach(duplicate)
        if reason == "same_client":
            c = duplicate
        if reason == "shared_transport":
            c.client = duplicate.client
        if reason != "same_profile":
            kw["n"] = 18
    with pytest.raises(ModelSourceForwardingError) as error:
        await owner.attach(c, **kw)
    assert "private-" not in str(error.value) + caplog.text and not c.shutdowns and not c.chats
    await owner.sessions.aclose()
    assert c.shutdowns == int(reason == "same_client")


@pytest.mark.parametrize("reason", ["removed", "different", "generation", "permission", "transport", "expired"])
async def test_invalid_binding_denies_both_paths_before_chat(owner, reason, caplog):
    c = Client()
    scope = await owner.attach(c)
    if reason in ("removed", "different"):
        async with SessionLocal() as db, db.begin():
            stmt = (
                delete(GeminiWebProfile)
                if reason == "removed"
                else update(GeminiWebProfile).values(email="private-new@example.org")
            )
            await db.execute(stmt.where(GeminiWebProfile.number == 17))
    if reason == "generation":
        scope = replace(scope, generation=b"old")
    if reason == "permission":
        owner.allow = False
    if reason == "transport":
        c.client = object()
    if reason == "expired":
        await owner.scheduler.advance(300)
    for turn in (
        owner.sessions.respond(scope, _request("a", stream=False)),
        owner.sessions.image(scope, image(False, False)),
    ):
        with pytest.raises(ModelSourceForwardingError) as error:
            await turn
        assert error.value.status_code == 403 and "private-" not in str(error.value) + caplog.text
    assert not c.chats and not owner.confirmed
    await owner.sessions.aclose()


async def test_revocation_during_stream_does_not_confirm_history(owner):
    c = Client()
    scope = await owner.attach(c)

    async def revoke(frame):
        await c.write(frame)
        if c.events[-1]["type"] == "response.output_text.delta":
            owner.allow = False

    with pytest.raises(ModelSourceForwardingError) as error:
        await owner.sessions.respond(scope, _request("one"), send=revoke)
    assert error.value.status_code == 403 and c.events[-1]["type"] == "response.failed"
    owner.allow = True
    await owner.sessions.respond(scope, _request("new", stream=False))
    assert c.requests[-1][-1] == ("", "", "")
    await owner.sessions.aclose()


async def test_retirement_drains_active_read_and_close_waiters_share_cancellation_safe_release(owner):
    sessions = owner.sessions
    c = Client()
    scope = await owner.attach(c)
    c.wait_read = asyncio.Event()
    c.resume_close.clear()
    turn = asyncio.create_task(sessions.respond(scope, _request("one", stream=False)))
    tasks = [turn]
    try:
        async with asyncio.timeout(3):
            await c.wait_read.wait()
        retire = asyncio.create_task(sessions.retire(17, scope.generation))
        stop = asyncio.create_task(sessions.aclose())
        tasks.extend([retire, stop])
        await owner.scheduler.drain()
        with pytest.raises(ModelSourceForwardingError) as denied:
            await sessions.image(scope, image(False, False))
        assert denied.value.status_code == 403 and not c.shutdowns
        turn.cancel()
        async with asyncio.timeout(3):
            await c.shutdown_started.wait()
        assert c.closed == 1 and c.shutdowns == 1
        retire.cancel()
        await owner.scheduler.drain()
        assert not retire.done() and not stop.done()
        c.resume_close.set()
        with pytest.raises(asyncio.CancelledError):
            await retire
        await stop
    finally:
        turn.cancel()
        c.resume_close.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    await sessions.aclose()
    with pytest.raises(ModelSourceForwardingError):
        await owner.attach(Client())
    assert c.shutdowns == 1


async def test_expiry_and_stale_retirement_do_not_close_a_replacement(owner):
    sessions = owner.sessions
    c, other, replacement = Client(), Client(), Client()
    old = await owner.attach(c)
    await owner.scheduler.advance(60)
    await owner.attach(other, 18)
    await owner.scheduler.advance(240)
    await sessions.sweep_expired()
    assert c.shutdowns == 1 and not other.shutdowns
    fresh = await owner.attach(replacement)
    assert old.generation != fresh.generation
    await sessions.retire(17, old.generation)
    with pytest.raises(ModelSourceForwardingError):
        await sessions.respond(old, _request("stale", stream=False))
    await sessions.respond(fresh, _request("fresh", stream=False))
    assert not replacement.shutdowns and len(replacement.chats) == 1
    await sessions.aclose()
    assert c.shutdowns == other.shutdowns == replacement.shutdowns == 1


async def test_expiry_during_image_confirmation_withholds_completed_bytes(owner):
    owner.expire_at_confirmation = True
    client = Client()
    scope = await owner.attach(client)
    with pytest.raises(ModelSourceForwardingError) as error:
        await owner.sessions.image(scope, image(False, True), send=client.send)
    assert error.value.status_code == 403 and not client.sent
    assert client.transport.closed == 1 and owner.confirmed == [(scope, "generation")]
    await owner.sessions.sweep_expired()
    assert client.shutdowns == 1


async def test_failed_new_history_keeps_the_last_confirmed_position(owner, monkeypatch):
    monkeypatch.setattr(managed, "_MAX_HISTORIES", 1)
    client = Client()
    scope = await owner.attach(client)
    other = replace(scope, session_id="second")
    await owner.sessions.respond(scope, _request("one", stream=False))
    owner.allow = False
    with pytest.raises(ModelSourceForwardingError):
        await owner.sessions.respond(other, _request("invalid", stream=False))
    owner.allow = True
    client.results = [Output("second", metadata=list(_SECOND[:2]), rcid=_SECOND[2])]
    await owner.sessions.respond(scope, _request("one", "first", "two", stream=False))
    assert client.requests[-1][-1] == _FIRST
    await owner.sessions.respond(other, _request("fresh", stream=False))
    with pytest.raises(ClientPayloadError):
        await owner.sessions.respond(scope, _request("one", "first", "two", "second", "three", stream=False))
    assert len(client.chats) == 3
    await owner.sessions.aclose()


async def test_caller_cancellation_during_admission_releases_the_profile(owner, monkeypatch):
    client = Client()
    scope = await owner.attach(client)
    started = asyncio.Event()

    async def verify(binding):
        started.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(owner.sessions, "_verify_inventory", verify)
        task = asyncio.create_task(owner.sessions.respond(scope, _request("one", stream=False)))
        try:
            async with asyncio.timeout(3):
                await started.wait()
            with pytest.raises(ModelSourceForwardingError) as busy:
                await owner.sessions.image(scope, image(False, False))
            assert busy.value.status_code == 429
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and not client.chats
    await owner.sessions.respond(scope, _request("fresh", stream=False))
    assert client.closed == 1
    await owner.sessions.aclose()


@pytest.mark.parametrize("reason", ["error", "timeout", "cancelled"])
async def test_close_failure_quarantines_only_its_profile_and_shutdown_drains_others(owner, reason, caplog):
    sessions = owner.sessions
    c, other = Client(), Client()
    scope = await owner.attach(c)
    await owner.attach(other, 18)
    if reason == "timeout":
        c.resume_close.clear()
    elif reason == "cancelled":
        c.close_cancelled = True
    else:
        c.close_fails = True
    task = asyncio.create_task(sessions.retire(17, scope.generation))
    try:
        async with asyncio.timeout(3):
            await c.shutdown_started.wait()
        if reason == "timeout":
            await owner.scheduler.advance(11)
        with pytest.raises(ModelSourceForwardingError) as error:
            await task
    finally:
        c.resume_close.set()
        await asyncio.gather(task, return_exceptions=True)
    assert "private-" not in str(error.value) + caplog.text
    with pytest.raises(ModelSourceForwardingError):
        await owner.attach(Client())
    with pytest.raises(ModelSourceForwardingError):
        await sessions.aclose()
    assert c.shutdowns == other.shutdowns == 1
