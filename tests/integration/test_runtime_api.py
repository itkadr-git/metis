from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.modules.runtime import api as runtime_api
from app.modules.runtime.schemas import RuntimeVersionResponse
from app.modules.runtime.service import RuntimeVersionService
from scripts.release_versions import read_pyproject_version

pytestmark = pytest.mark.integration


class _RuntimeVersionServiceStub:
    async def get_version_status(self) -> RuntimeVersionResponse:
        return RuntimeVersionResponse(
            current_version="1.19.0",
            latest_version="1.20.0",
            update_available=True,
            checked_at=datetime(2026, 5, 26, 0, 0, 0),
            source="github",
            release_url="https://github.com/itkadr-git/metis/releases/latest",
        )


@pytest.mark.asyncio
async def test_runtime_version_endpoint_returns_camel_case_contract(async_client, monkeypatch) -> None:
    monkeypatch.setattr(runtime_api, "get_runtime_version_service", lambda: _RuntimeVersionServiceStub())

    response = await async_client.get("/api/runtime/version")

    assert response.status_code == 200
    assert response.json() == {
        "currentVersion": "1.19.0",
        "latestVersion": "1.20.0",
        "updateAvailable": True,
        "checkedAt": "2026-05-26T00:00:00Z",
        "source": "github",
        "releaseUrl": "https://github.com/itkadr-git/metis/releases/latest",
    }


@pytest.mark.asyncio
async def test_local_version_survives_private_release_lookup_failure(async_client, monkeypatch, caplog) -> None:
    version = read_pyproject_version(Path(__file__).resolve().parents[2])
    service = RuntimeVersionService()
    lookup = AsyncMock(side_effect=RuntimeError("private-upstream-detail"))
    monkeypatch.setattr(service, "_fetch_latest_release_version", lookup)
    monkeypatch.setattr(runtime_api, "get_runtime_version_service", lambda: service)
    ready = await async_client.get("/health/ready")
    assert ready.status_code == 200 and ready.headers["X-App-Version"] == version
    for _ in range(2):
        response = await async_client.get("/api/runtime/version")
        assert response.status_code == 200
        body = response.json()
        assert body["currentVersion"] == response.headers["X-App-Version"] == version
        assert body["latestVersion"] is None and not body["updateAvailable"]
        assert body["releaseUrl"] == "https://github.com/itkadr-git/metis/releases/latest"
        assert "private-upstream-detail" not in response.text + caplog.text
    lookup.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_version_endpoint_requires_dashboard_auth_for_remote_clients(app_instance) -> None:
    async with app_instance.router.lifespan_context(app_instance):
        transport = ASGITransport(app=app_instance, client=("203.0.113.11", 50001))
        async with AsyncClient(transport=transport, base_url="http://lb.example") as remote_client:
            response = await remote_client.get("/api/runtime/version")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "bootstrap_required"
