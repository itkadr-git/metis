from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.db.models import GeminiWebProfile
from app.db.session import SessionLocal
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.proxy import gemini_web_sessions as managed
from tests.integration.test_gemini_web_sessions import (
    _COMPANY,
    _SCOPE,
    Client,
    Owner,
    _address,
    _request,
    image,
)
from tests.integration.test_gemini_web_sessions import owner as _owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
owner = _owner


async def _select(authority: Owner, client: Client, number: int = 17):
    generation = await authority.sessions.attach(client, profile_number=number, company_id=_COMPANY)
    return replace(_SCOPE, profile_number=number, generation=generation)


async def test_selector_cannot_supply_or_extend_its_own_authority(owner):
    client = Client()
    with pytest.raises(ModelSourceForwardingError) as denied:
        await _select(owner, client)
    assert denied.value.status_code == 403
    owner.issue(client, expires=owner.clock.time() + 1)
    scope = await _select(owner, client)
    await owner.scheduler.advance(1)
    with pytest.raises(ModelSourceForwardingError) as expired:
        await owner.sessions.respond(scope, _request("fixture", stream=False))
    assert expired.value.status_code == 403 and not client.chats
    await owner.sessions.aclose()


@pytest.mark.parametrize(
    "fault",
    [
        "client",
        "transport",
        "company",
        "number",
        "bool_number",
        "other_address",
        "absent_address",
        "unverified",
        "truthy",
        "empty_subject",
        "long_subject",
        "subject_space",
        "control",
        "unicode",
        "missing",
        "invalid",
        "bool_expiry",
        "nan",
        "past",
        "too_far",
    ],
)
async def test_handoff_requires_independent_matching_evidence(owner, fault, caplog):
    client = Client()
    owner.issue(client)
    grant = owner.grants[client]
    assert "private-" not in repr(grant)
    fields = {
        "client": ("client", Client()),
        "transport": ("transport", object()),
        "company": ("company_id", str(uuid4())),
        "number": ("profile_number", 18),
        "bool_number": ("profile_number", True),
        "other_address": ("email", _address(18)),
        "absent_address": ("email", None),
        "unverified": ("email_verified", False),
        "truthy": ("email_verified", 1),
        "empty_subject": ("subject", ""),
        "long_subject": ("subject", "x" * 256),
        "subject_space": ("subject", " private-id"),
        "control": ("email", _address(17) + "\n"),
        "unicode": ("email", "prıvate-17@example.org"),
        "bool_expiry": ("expires_at", True),
        "nan": ("expires_at", float("nan")),
        "past": ("expires_at", owner.clock.time() - 1),
        "too_far": ("expires_at", 10**80),
    }
    if fault in fields:
        name, value = fields[fault]
        owner.grants[client] = replace(grant, **{name: value})
    else:
        owner.grants[client] = None if fault == "missing" else object()
    with pytest.raises(ModelSourceForwardingError) as error:
        await _select(owner, client)
    assert error.value.status_code == 403 and "private-" not in str(error.value) + caplog.text
    assert not owner.calls and not client.chats
    await owner.sessions.aclose()
    assert not client.shutdowns


async def test_verified_address_preserves_alias_and_uses_inventory_normalization(owner):
    async with SessionLocal() as db, db.begin():
        await db.execute(
            update(GeminiWebProfile).where(GeminiWebProfile.number == 17).values(email="member+web@example.org")
        )
    client = Client()
    owner.issue(client, email="member@example.org")
    with pytest.raises(ModelSourceForwardingError):
        await _select(owner, client)
    scope = await owner.attach(client, email=" Member+WEB@Example.ORG ")
    answer = await owner.sessions.respond(scope, _request("first", stream=False))
    assert answer.payload["status"] == "completed" and client.closed == 1
    await owner.sessions.aclose()


async def test_subject_cannot_move_or_be_replaced_even_after_retirement(owner):
    c, second = Client(), Client()
    first = await owner.attach(c)
    subject = owner.grants[c].subject
    owner.issue(second, n=18, subject=subject)
    for active in (True, False):
        with pytest.raises(ModelSourceForwardingError):
            await _select(owner, second, 18)
        if active:
            await owner.sessions.retire(17, first.generation)
    owner.issue(second, subject=subject.upper())
    with pytest.raises(ModelSourceForwardingError):
        await _select(owner, second)
    owner.issue(second, subject=subject)
    fresh = await _select(owner, second)
    assert first.generation != fresh.generation
    await owner.sessions.aclose()
    assert c.shutdowns == second.shutdowns == 1


@pytest.mark.parametrize("phase", ["attach", "admission", "authorization", "text", "image", "sweep"])
async def test_replacement_during_a_turn_rejects_success_and_cannot_resurrect_old_evidence(owner, phase, monkeypatch):
    c = Client()
    owner.issue(c)
    original = owner.grants[c]

    def renew():
        owner.grants[c] = replace(original, expires_at=original.expires_at + 300)

    async def inventory(binding):
        await saved_inventory(binding)
        renew()

    async def authorize(scope, client, operation):
        renew()
        return True

    async def emit(frame):
        await c.write(frame)
        renew()

    async def confirm(scope, operation):
        renew()
        return True

    sessions = owner.sessions
    saved_inventory = sessions._verify_inventory
    if phase == "attach":
        monkeypatch.setattr(sessions, "_verify_inventory", inventory)
        with pytest.raises(ModelSourceForwardingError):
            await _select(owner, c)
        await sessions.aclose()
        assert not c.shutdowns and not c.chats
        return
    scope = await _select(owner, c)
    if phase == "admission":
        monkeypatch.setattr(sessions, "_verify_inventory", inventory)
    elif phase == "authorization":
        monkeypatch.setattr(sessions, "_authorize", authorize)
    elif phase == "image":
        monkeypatch.setattr(sessions, "_confirm", confirm)
    if phase == "sweep":
        renew()
        await sessions.sweep_expired()
    else:
        with pytest.raises(ModelSourceForwardingError) as error:
            if phase == "image":
                await sessions.image(scope, image(False, True), send=c.send)
            else:
                await sessions.respond(scope, _request("first"), send=emit)
        assert error.value.status_code == 403
    assert not c.sent and not any(e["type"] == "response.completed" for e in c.events)
    if phase in ("sweep", "authorization", "admission"):
        assert not c.chats
    owner.grants[c] = original
    with pytest.raises(ModelSourceForwardingError):
        await sessions.respond(scope, _request("new", stream=False))
    await sessions.sweep_expired()
    assert c.shutdowns == 1
    await sessions.aclose()


async def test_issuer_failure_is_private_and_retired_evidence_cannot_be_submitted_again(owner, monkeypatch, caplog):
    c = Client()
    scope = await owner.attach(c)

    def unavailable(client):
        raise RuntimeError("private-issuer")

    with monkeypatch.context() as patch:
        patch.setattr(owner.sessions, "_resolve_grant", unavailable)
        with pytest.raises(ModelSourceForwardingError) as err:
            await owner.sessions.respond(scope, _request("fixture", stream=False))
        assert "private-" not in str(err.value) + caplog.text
    await owner.sessions.sweep_expired()
    assert c.shutdowns == 1
    c.client = c.transport
    with pytest.raises(ModelSourceForwardingError):
        await _select(owner, c)
    assert not c.chats
    await owner.sessions.aclose()


async def test_only_one_simultaneous_grant_can_pin_an_identity(owner):
    c, other = Client(), Client()
    owner.issue(c, subject="private-shared")
    owner.issue(other, 18, subject="private-shared")
    results = await asyncio.gather(_select(owner, c), _select(owner, other, 18), return_exceptions=True)
    assert sum(isinstance(result, managed.GeminiWebScope) for result in results) == 1
    assert sum(isinstance(result, ModelSourceForwardingError) for result in results) == 1
    await owner.sessions.aclose()
    assert c.shutdowns + other.shutdowns == 1
