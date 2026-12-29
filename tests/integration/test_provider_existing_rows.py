"""Read compatibility for provider accounts stored before the app starts."""

from __future__ import annotations

from datetime import datetime

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import insert, select
from sqlalchemy.engine import RowMapping

from app.db.models import ProviderAccount
from app.db.session import SessionLocal

pytestmark = pytest.mark.integration

_LIST_URL = "/api/provider-accounts"
_ACCOUNT_KEY = "shared-existing-account"
_STATES = {
    "antigravity": "paused",
    "cursor": "active",
    "gemini": "reauth_required",
    "github_copilot": "retired",
}
_TIMESTAMP = datetime(2026, 12, 20)
_ACCESS = b"synthetic-access-blob"
_REFRESH = b"synthetic-refresh-blob"
_ID = b"synthetic-id-blob"
_TABLE = ProviderAccount.__table__


async def _read_rows() -> list[RowMapping]:
    async with SessionLocal() as session:
        result = await session.execute(select(_TABLE).order_by(_TABLE.c.provider_key, _TABLE.c.account_key))
        return list(result.mappings())


@pytest_asyncio.fixture
async def existing_provider_rows(db_setup: bool) -> list[RowMapping]:
    async with SessionLocal() as session:
        await session.execute(
            insert(ProviderAccount),
            [
                {
                    "provider_key": provider,
                    "account_key": _ACCOUNT_KEY,
                    "state": state,
                    "access_token_encrypted": _ACCESS,
                    "refresh_token_encrypted": _REFRESH if provider in {"antigravity", "gemini"} else None,
                    "id_token_encrypted": _ID,
                    "last_refresh": _TIMESTAMP,
                    "created_at": _TIMESTAMP,
                    "updated_at": _TIMESTAMP,
                }
                for provider, state in _STATES.items()
            ],
        )
        await session.commit()
    return await _read_rows()


@pytest_asyncio.fixture(name="app_instance")
async def app_with_existing_provider_rows(
    app_instance: FastAPI,
    existing_provider_rows: list[RowMapping],
) -> FastAPI:
    """Make the shared client's lifespan wait for the committed seed rows."""
    return app_instance


@pytest.mark.asyncio
async def test_existing_provider_rows_survive_startup_and_list_reads(
    async_client: AsyncClient,
    existing_provider_rows: list[RowMapping],
) -> None:
    timestamp = _TIMESTAMP.isoformat() + "Z"
    cursor_ref = next(row["request_log_ref"] for row in existing_provider_rows if row["provider_key"] == "cursor")
    assert isinstance(cursor_ref, str) and len(cursor_ref) == 32
    cursor_fields = {
        "providerAccountRef": cursor_ref,
        "sourceSetup": {"status": "not_synced", "sourceId": None, "models": [], "lastSuccessAt": None},
    }
    expected = [
        {
            "provider": provider,
            "accountKey": _ACCOUNT_KEY,
            "state": state,
            "email": None,
            "displayName": None,
            "identitySubject": None,
            "lastRefresh": timestamp,
            "createdAt": timestamp,
            "updatedAt": timestamp,
            **(cursor_fields if provider == "cursor" else {}),
        }
        for provider, state in _STATES.items()
    ]

    unfiltered = await async_client.get(_LIST_URL)
    assert unfiltered.status_code == 200, unfiltered.text
    assert unfiltered.json() == {"accounts": expected}

    for provider, account in zip(_STATES, expected, strict=True):
        filtered = await async_client.get(_LIST_URL, params={"provider": provider})
        assert filtered.status_code == 200, filtered.text
        assert filtered.json() == {"accounts": [account]}

    assert await _read_rows() == existing_provider_rows
