from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.auth.dashboard_access import Permission, guest_principal
from app.core.clients import grok
from app.core.clients.grok_billing import GrokBillingSnapshot
from app.db.models import ProviderAccountBillingSnapshot
from app.db.session import SessionLocal
from app.modules.model_sources import grok_onboarding
from tests.integration.test_dashboard_permission_gates import _principal_without, _use_principal
from tests.integration.test_grok_client_catalog import _SYNC, _onboard
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]
_ACCOUNTS = "/api/provider-accounts?provider=grok"
_OVERVIEW = "/api/dashboard/overview"
_INITIAL = GrokBillingSnapshot(
    plan="SuperGrok",
    usage_percent=10,
    used_percent=20,
    period_end="2027-01-08",
    billing_period_end="2027-01-31T23:59:00Z",
    prepaid_balance=999,
)


@pytest.fixture
async def billing(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo("alpha", "Alpha")]))
    stub = AsyncMock(return_value=_INITIAL)
    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", stub)
    return stub


async def test_alternating_failures_retain_each_window_and_plan_change(async_client: AsyncClient, billing: AsyncMock):
    await _onboard(async_client, "fixture-a")

    async def read():
        listing = await async_client.get(_ACCOUNTS)
        assert listing.status_code == 200
        return listing.json()["accounts"][0]["sourceSetup"]["billing"]

    async def sync(snapshot: GrokBillingSnapshot):
        billing.return_value = snapshot
        response = await async_client.post(_SYNC, json={"accountKey": "fixture-a"})
        assert response.status_code == 200
        saved = await read()
        assert saved == response.json()["billing"]
        return saved

    full = await read()
    assert full["weeklyObservedAt"] == full["monthlyObservedAt"] == full["observedAt"]
    weekly = GrokBillingSnapshot(usage_percent=75, period_end="2027-01-15", partial=True, failed_windows=("monthly",))
    first = await sync(weekly)
    assert (first["usagePercent"], first["usedPercent"]) == (75, 20)
    assert first["monthlyObservedAt"] == full["observedAt"] < first["weeklyObservedAt"] == first["observedAt"]
    again = await sync(weekly)
    assert again["monthlyObservedAt"] == full["observedAt"]
    monthly = GrokBillingSnapshot(plan="SuperGrok Heavy", used_percent=95, partial=True, failed_windows=("weekly",))
    changed = await sync(monthly)
    assert changed["weeklyObservedAt"] == again["observedAt"] < changed["monthlyObservedAt"] == changed["observedAt"]
    assert (changed["previousPlan"], changed["plan"]) == ("SuperGrok", "SuperGrok Heavy")
    assert changed["periodEnd"] == "2027-01-15" and changed["billingPeriodEnd"] is None
    retained = await sync(weekly)
    assert retained["previousPlan"] == "SuperGrok" and retained["monthlyObservedAt"] == changed["observedAt"]
    confirmed = await sync(monthly)
    assert confirmed.get("previousPlan") is None and confirmed["weeklyObservedAt"] == retained["observedAt"]
    assert billing.await_count == 6


async def test_old_partial_snapshot_has_unknown_failed_time_and_is_recoverable(
    async_client: AsyncClient, billing: AsyncMock
):
    await _onboard(async_client, "legacy")
    async with SessionLocal() as session, session.begin():
        row = await session.get(ProviderAccountBillingSnapshot, ("grok", "legacy"))
        assert row is not None
        row.snapshot_json = json.dumps(
            {
                "plan": "SuperGrok",
                "usage_percent": 12,
                "used_percent": 20,
                "partial": True,
                "failed_windows": ["weekly"],
                "period_end": "private-period",
            }
        )
        row.observed_at = datetime(2026, 1, 1)
    item = (await async_client.get(_ACCOUNTS)).json()["accounts"][0]["sourceSetup"]["billing"]
    assert item["monthlyObservedAt"] == item["observedAt"] and item.get("weeklyObservedAt") is None
    assert item["periodEnd"] is None and item["historical"] is True
    billing.return_value = GrokBillingSnapshot(used_percent=0, partial=True, failed_windows=("weekly",))
    saved = (await async_client.post(_SYNC, json={"accountKey": "legacy"})).json()["billing"]
    assert saved["usedPercent"] == 0 and saved["usagePercent"] == 12 and saved.get("weeklyObservedAt") is None
    assert saved["monthlyObservedAt"] == saved["observedAt"] and not saved.get("historical")


@pytest.mark.parametrize("damaged", ['{"usage_percent":NaN}', '{"used_percent":1e999}', '{"plan":[]}', "{"])
async def test_invalid_quota_does_not_break_other_accounts(async_client: AsyncClient, billing: AsyncMock, damaged: str):
    await _onboard(async_client, "good")
    await _onboard(async_client, "bad")
    async with SessionLocal() as session, session.begin():
        row = await session.get(ProviderAccountBillingSnapshot, ("grok", "bad"))
        assert row is not None
        row.snapshot_json = damaged
    await prepare_read_snapshot(_OVERVIEW)
    rows = (await async_client.get(_OVERVIEW)).json()["summary"]["pool"]["grokQuotas"]["accounts"]
    assert len(rows) == 1 and rows[0]["usagePercent"] == 10
    accounts = (await async_client.get(_ACCOUNTS)).json()["accounts"]
    assert [item["accountKey"] for item in accounts if item["sourceSetup"].get("billing")] == ["good"]
    assert billing.await_count == 2


async def test_overview_limits_quota_sample_and_redacts_shared_reads(
    async_client: AsyncClient, app_instance: FastAPI, monkeypatch: pytest.MonkeyPatch, billing: AsyncMock
):
    await prepare_read_snapshot(_OVERVIEW)
    assert "grokQuotas" not in (await async_client.get(_OVERVIEW)).json()["summary"]["pool"]
    for i in range(5):
        billing.return_value = replace(_INITIAL, usage_percent=i * 10)
        await _onboard(async_client, f"private-account-{i}")
    rows = (await async_client.get(_ACCOUNTS)).json()["accounts"]
    refs = {row["accountKey"]: row["providerAccountRef"] for row in rows}
    await prepare_read_snapshot(_OVERVIEW)
    for principal in (
        guest_principal(),
        _principal_without(Permission.ACCOUNTS_WRITE),
        _principal_without(Permission.CONVERSATIONS_READ),
        replace(_principal_without(), role_slug="custom"),
    ):
        with monkeypatch.context() as scoped:
            _use_principal(app_instance, scoped, principal)
            result = await async_client.get(_OVERVIEW)
            assert result.status_code == 200 and "grokQuotas" not in result.json()["summary"]["pool"]
            assert "SuperGrok" not in result.text
    for period in ("1d", "7d", "30d"):
        response = await async_client.get(_OVERVIEW, params={"timeframe": period})
        quotas = response.json()["summary"]["pool"]["grokQuotas"]
        assert quotas["total"] == 5
        assert [row["usagePercent"] for row in quotas["accounts"]] == [40, 30, 20]
        for i, row in zip((4, 3, 2), quotas["accounts"], strict=True):
            assert row["reference"] == refs[f"private-account-{i}"][:8]
            assert row["plan"] == "SuperGrok" and row["periodEnd"] == _INITIAL.period_end
            assert row["weeklyObservedAt"] == row["monthlyObservedAt"]
        for field in (
            "private-account",
            "prepaidBalance",
            "onDemand",
            "usedCents",
            "monthlyLimitCents",
            *refs.values(),
        ):
            assert field not in json.dumps(quotas)
    assert billing.await_count == 5
