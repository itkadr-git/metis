from __future__ import annotations

import json
from datetime import datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.db.models import (
    ApiKeyModelSourceAssignment,
    DashboardUser,
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountModelCapability,
    ProviderAccountModelSync,
)
from app.db.session import SessionLocal
from app.gemini_pilot import build_pilot_app
from app.main import create_app
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from app.modules.model_sources.gemini_mapping import gemini_source_id
from tests.integration.test_gemini_configured_pilot import configured as configured
from tests.integration.test_gemini_enrollment import catalog as catalog
from tests.integration.test_gemini_owner import _PROJECT, _SUBJECT
from tests.integration.test_gemini_owner import google as google
from tests.integration.test_gemini_owner import idp as idp
from tests.integration.test_gemini_pilot import _ORIGIN, _ROOT, _session
from tests.integration.test_gemini_pilot_source import _CONFIRM, _PUBLIC
from tests.integration.test_gemini_pilot_source import enrolled as enrolled
from tests.integration.test_gemini_transport import _NATIVE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _expected(status="configured"):
    from unittest.mock import ANY

    return {
        **({} if status in ("reauth_required", "account_inactive") else {"refreshRef": ANY}),
        "status": status,
        "label": "Проверка каталога",
        "billing": "free_tier",
        "models": [_PUBLIC] if status == "configured" else [],
    }


async def _summary(client, suffix=""):
    response = await client.get(_ROOT + suffix)
    assert response.status_code == 200
    for private in (_PROJECT, _SUBJECT, gemini_source_id(_PROJECT), "private-marker", "upstream_model"):
        assert private not in response.text
    (row,) = response.json()["accounts"]
    assert row["identitySubject"] is None and "providerAccountRef" not in row and "sourceSetup" not in row
    if "geminiSetup" in row:
        assert response.json()["geminiOnboarding"] is True
        assert "no-store" in response.headers["cache-control"]
    return row.get("geminiSetup")


async def test_list_reconciles_source_across_worker_restart_and_filters(enrolled):
    client, path, _, confirm = enrolled
    assert await _summary(client) == _expected("not_configured")
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    assert await _summary(client) == _expected()
    assert await _summary(client, "?provider=gemini") == _expected()
    assert (await client.get(_ROOT + "?provider=cursor")).json()["accounts"] == []
    async with SessionLocal() as db, db.begin():
        source = await db.scalar(select(ModelSource))
        assert source is not None
        source.models.append(
            ModelSourceModel(model="gemini/second", raw_metadata_json=json.dumps({"upstream_model": "second"}))
        )
    fresh = build_pilot_app(path)
    async with AsyncClient(transport=ASGITransport(app=fresh), base_url=_ORIGIN) as reopened:
        reopened.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
        assert await _summary(reopened) == _expected()
    fresh.state.gemini_pilot.close()
    async with SessionLocal() as db:
        assert await db.scalar(select(ApiKeyModelSourceAssignment)) is None
        assert len((await db.scalars(select(ModelSourceModel))).all()) == 2
        assert await db.scalar(select(ProviderAccount.identity_subject)) == _SUBJECT


@pytest.mark.parametrize("reason", ["worker", "admin", "owner", "project", "policy", "manual", "provider"])
async def test_unrelated_records_and_actors_do_not_inherit_the_summary(enrolled, reason):
    client, path, _, confirm = enrolled
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    if reason == "worker":
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url=_ORIGIN) as ordinary:
            ordinary.cookies.set(DASHBOARD_SESSION_COOKIE, _session())
            assert await _summary(ordinary) is None
        return
    if reason == "admin":
        cookie = get_dashboard_session_store().create_user_session(
            "other-admin", 0, password_verified=True, totp_verified=True, ttl_seconds=900
        )
        client.cookies.set(DASHBOARD_SESSION_COOKIE, cookie)
    elif reason == "policy":
        path.unlink()
    elif reason in ("manual", "provider"):
        async with SessionLocal() as db, db.begin():
            key = await db.scalar(select(ProviderAccount.account_key))
            db.add(
                ProviderAccount(
                    provider_key="gemini" if reason == "manual" else "antigravity",
                    account_key="manual" if reason == "manual" else key,
                    provider_project_id=_PROJECT,
                    identity_subject="manual-owner" if reason == "manual" else _SUBJECT,
                    access_token_encrypted=b"synthetic",
                    last_refresh=datetime(2026, 1, 1),
                )
            )
        listed = await client.get(_ROOT)
        assert listed.status_code == 200
        records = listed.json()["accounts"]
        assert len(records) == 2 and [r["geminiSetup"] for r in records if "geminiSetup" in r] == [_expected()]
        for row in records:
            if row["provider"] != "gemini" or row["accountKey"] == "manual":
                assert "geminiSetup" not in row
        return
    else:
        async with SessionLocal() as db, db.begin():
            if reason == "owner":
                await db.execute(update(ProviderAccount).values(identity_subject=_SUBJECT.lower()))
            else:
                await db.execute(update(ProviderAccount).values(provider_project_id="foreign-project"))
    assert await _summary(client) is None


@pytest.mark.parametrize(
    "change,status",
    [
        ("paused", "account_inactive"),
        ("expired", "reauth_required"),
        ("null_expiry", "reauth_required"),
        ("reauth", "reauth_required"),
        ("stale", "not_synced"),
        ("missing", "not_synced"),
        ("disabled", "source_disabled"),
        ("off", "source_disabled"),
        ("malformed", "review_required"),
        ("destination", "review_required"),
        ("alias", "review_required"),
        ("duplicate", "review_required"),
    ],
)
async def test_list_withholds_models_when_prerequisites_change(enrolled, change, status):
    client, _, _, confirm = enrolled
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    async with SessionLocal() as db, db.begin():
        statements = {
            "paused": update(ProviderAccount).values(state="paused"),
            "reauth": update(ProviderAccount).values(state="reauth_required"),
            "expired": update(ProviderAccount).values(access_expires_at=datetime(2000, 1, 1)),
            "null_expiry": update(ProviderAccount).values(access_expires_at=None),
            "stale": update(ProviderAccountModelSync).values(grant_refreshed_at=None),
            "missing": delete(ProviderAccountModelCapability).where(
                ProviderAccountModelCapability.upstream_model == _NATIVE
            ),
            "disabled": update(ModelSource).values(is_enabled=False),
            "off": update(ModelSourceModel).values(is_enabled=False),
            "malformed": update(ModelSourceModel).values(raw_metadata_json="private-marker"),
            "destination": update(ModelSource).values(base_url="https://example.invalid"),
            "alias": update(ModelSourceModel).values(model="gemini/private-marker"),
        }
        if change == "duplicate":
            db.add(
                ModelSourceModel(
                    source_id=gemini_source_id(_PROJECT),
                    model="gemini/other",
                    raw_metadata_json=json.dumps({"upstream_model": _NATIVE}),
                )
            )
        else:
            await db.execute(statements[change])
    assert await _summary(client) == _expected(status)


async def test_pause_during_list_read_updates_both_state_and_setup(enrolled, monkeypatch):
    from app.modules.account_providers import gemini_pilot

    client, _, _, confirm = enrolled
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    original = gemini_pilot.model_observations

    async def pause(db, provider, keys):
        result = await original(db, provider, keys)
        await db.execute(update(ProviderAccount).values(state="paused").execution_options(synchronize_session=False))
        return result

    monkeypatch.setattr(gemini_pilot, "model_observations", pause)
    response = await client.get(_ROOT)
    assert response.status_code == 200
    (row,) = response.json()["accounts"]
    assert row["geminiSetup"] == _expected("account_inactive")
    assert row["state"] == "paused"


@pytest.mark.parametrize("change", ["permit", "owner", "grant", "session"])
async def test_list_rechecks_authority_after_reading_inventory(enrolled, monkeypatch, change):
    from app.modules.account_providers import gemini_pilot

    client, path, _, confirm = enrolled
    assert (await client.post(_CONFIRM, json=confirm)).status_code == 200
    original = gemini_pilot.model_observations
    observed = False

    async def revoke(db, provider, keys):
        nonlocal observed
        result = await original(db, provider, keys)
        observed = True
        if change == "permit":
            path.unlink()
        elif change == "owner":
            await db.execute(
                update(ProviderAccount)
                .values(identity_subject="replacement")
                .execution_options(synchronize_session=False)
            )
        elif change == "grant":
            await db.execute(
                update(ProviderAccount)
                .values(access_token_encrypted=b"replaced")
                .execution_options(synchronize_session=False)
            )
        else:
            await db.execute(
                update(DashboardUser).values(session_generation=1).execution_options(synchronize_session=False)
            )
        return result

    monkeypatch.setattr(gemini_pilot, "model_observations", revoke)
    assert await _summary(client) is None
    assert observed
