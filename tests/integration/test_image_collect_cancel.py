from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.db.models import ApiKeyLimit
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.proxy import service as proxy_module
from tests.fixtures.image_frames import raster_frame
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_image_collect_cancel_after_response_created(
    async_client: AsyncClient, app_instance: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _enable_api_key_auth(async_client)
    account_id = await _import_account(async_client, "acc_image_collect_cancel", "image-collect-cancel@example.com")
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "image-collect-cancel",
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000_000}],
        },
    )
    assert created.status_code == 200
    key = created.json()

    service = get_proxy_service_for_app(app_instance)
    waiting_for_next_event = asyncio.Event()
    upstream_closed = asyncio.Event()
    hold = asyncio.Event()

    async def upstream() -> AsyncGenerator[str]:
        try:
            yield _sse(
                {
                    "type": "response.created",
                    "sequence_number": 0,
                    "response": {"id": "resp_image_collect_cancel", "status": "in_progress", "output": []},
                }
            )
            waiting_for_next_event.set()
            await hold.wait()
        finally:
            upstream_closed.set()

    # Keep the generator alive so garbage collection cannot satisfy the close assertion.
    generator = upstream()
    monkeypatch.setattr(proxy_module, "core_stream_responses", lambda *args, **kwargs: generator)
    request = asyncio.create_task(
        async_client.post(
            "/v1/images/generations",
            headers={"Authorization": f"Bearer {key['key']}"},
            json={"model": "gpt-image-2", "prompt": "a red circle", "size": "1024x1024", "stream": False},
        )
    )
    try:
        await asyncio.wait_for(waiting_for_next_event.wait(), timeout=5)
        assert not request.done()
        (pending,) = await _reservations(key["id"])
        assert pending.status == "reserved"
        assert (await service._load_balancer.account_pressure_snapshot(account_id))[1] == 1

        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, timeout=5)

        assert await service.drain_persistence_tasks(timeout_seconds=5)
        assert upstream_closed.is_set()
        assert await service._load_balancer.account_pressure_snapshot(account_id) == (0, 0, 0.0)
        (reservation,) = await _reservations(key["id"])
        async with SessionLocal() as db:
            limit_values = await db.scalars(
                select(ApiKeyLimit.current_value).where(ApiKeyLimit.api_key_id == key["id"])
            )
            (limit_used,) = limit_values.all()
        assert reservation.id == pending.id
        assert (reservation.status, limit_used) == ("released", 0)
    finally:
        if not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        await generator.aclose()


async def test_image_provider_eof_before_first_frame(async_client, app_instance, monkeypatch):
    owner = await _import_account(async_client, "acc_image_eof", "image-eof@example.com")
    service = get_proxy_service_for_app(app_instance)
    calls: list[str] = []

    async def empty_stream(payload, *args, **kwargs):
        calls.append(payload.model)
        for frame in ():
            yield frame

    monkeypatch.setattr(proxy_module, "core_stream_responses", empty_stream)
    response = await async_client.post(
        "/v1/images/generations", json={"model": "gpt-image-2", "prompt": "test EOF", "stream": True}
    )
    assert response.status_code == 200 and "data: [DONE]" in response.text
    assert '"error"' in response.text and "image_generation.completed" not in response.text
    assert len(calls) == 1
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
    logs = await async_client.get("/api/request-logs")
    assert logs.status_code == 200
    (entry,) = logs.json()["requests"]
    assert (entry["model"], entry["status"], entry["errorCode"]) == ("gpt-image-2", "error", "stream_incomplete")
    assert entry["failureDetail"] == "upstream_eof_before_terminal_event"
    assert entry.get("imageOutcomeUnknown") is True


@pytest.mark.parametrize("route", ["generations", "edits"])
async def test_native_image_cancel_during_post(async_client, app_instance, monkeypatch, route):
    await _enable_api_key_auth(async_client)
    account_id = await _import_account(async_client, "acc_image_native_cancel", "image-native-cancel@example.com")
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "image-native-cancel",
            "assignedAccountIds": [account_id],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    service = get_proxy_service_for_app(app_instance)
    posted = asyncio.Event()
    calls: list[str] = []

    async def native(path, **kwargs):
        calls.append(path)
        posted.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(proxy_module, "core_codex_control_request", native)
    monkeypatch.setattr(proxy_module, "core_stream_responses", lambda *a, **k: pytest.fail("unexpected fallback"))
    body: dict[str, object] = {"model": "gpt-image-2", "prompt": "test interrupted POST"}
    if route == "edits":
        body["images"] = [{"image_url": "data:image/png;base64," + raster_frame(1)}]
    request = asyncio.create_task(
        async_client.post(
            f"/backend-api/codex/images/{route}", headers={"Authorization": f"Bearer {key['key']}"}, json=body
        )
    )
    try:
        await asyncio.wait_for(posted.wait(), timeout=6)
        assert (await service._load_balancer.account_pressure_snapshot(account_id))[1] == 1
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, timeout=6)
    finally:
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    assert calls == [f"images/{route}"]
    assert await service._load_balancer.account_pressure_snapshot(account_id) == (0, 0, 0.0)
    assert [r.status for r in await _reservations(key["id"])] == ["released"]
    logs = await async_client.get("/api/request-logs", params={"apiKeyId": key["id"]})
    assert logs.status_code == 200
    (entry,) = logs.json()["requests"]
    assert (entry["model"], entry["status"], entry["errorCode"]) == ("gpt-image-2", "cancelled", "client_disconnected")
    assert entry["failureDetail"] == "client_disconnected_before_image_response"
    assert entry.get("imageOutcomeUnknown") is True
