from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy import service as proxy_module
from tests.fixtures.image_frames import raster_frame
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class _BlockedWrite(_AsgiStream):
    held: asyncio.Event
    needle: bytes

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body" and self.needle in message.get("body", b""):
            self.held.set()
            await asyncio.Event().wait()
        await super()._send(message)


@pytest.mark.parametrize("path", ["/v1/images/generations", "/backend-api/codex/images/edits"])
@pytest.mark.parametrize(
    "boundary", ["headers", "preview", "final", "repeat_cancel", "terminal_at_start", "handoff_cancel", "done"]
)
async def test_image_disconnect_at_write(async_client, app_instance, monkeypatch, path, boundary):
    await _enable_api_key_auth(async_client)
    account = await _import_account(async_client, "acc_stream_exit", "stream-exit@example.com")
    response = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "stream-exit",
            "assignedAccountIds": [account],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert response.status_code == 200
    key = response.json()
    service = get_proxy_service_for_app(app_instance)
    closed = asyncio.Event()
    active: list[AsyncGenerator[str]] = []
    retained: list[StreamingResponse] = []
    original_send = StreamingResponse.stream_response

    async def retain_response(self, send):
        # Cleanup must complete even while the response object and provider generator remain reachable.
        retained.append(self)
        await original_send(self, send)

    closing = asyncio.Event()
    allow_close = asyncio.Event()
    stall_headers = boundary in {"headers", "terminal_at_start"}
    charged = boundary in {"terminal_at_start", "final", "handoff_cancel", "done"}
    settle = service.settle_image_api_key_usage

    async def register_usage(*args, **kwargs):
        if boundary == "handoff_cancel":
            closing.set()
            await allow_close.wait()
        return await settle(*args, **kwargs)

    async def provider() -> AsyncGenerator[str]:
        item = {"type": "image_generation_call", "id": "ig_exit", "status": "completed", "result": raster_frame(2)}
        usage = {"image_gen": {"input_tokens": 9, "output_tokens": 26}}
        try:
            if boundary != "terminal_at_start":
                yield _sse({"type": "response.created", "response": {"id": "resp_exit", "status": "in_progress"}})
                yield _sse(
                    {
                        "type": "response.image_generation_call.partial_image",
                        "partial_image_index": 0,
                        "partial_image_b64": raster_frame(1),
                    }
                )
                yield _sse({"type": "response.output_item.done", "output_index": 0, "item": item})
            yield _sse(
                {
                    "type": "response.completed",
                    "response": {"id": "resp_exit", "status": "completed", "tool_usage": usage, "output": [item]},
                }
            )
        finally:
            if boundary == "repeat_cancel":
                closing.set()
                await allow_close.wait()
            closed.set()

    def open_stream(*args, **kwargs):
        active.append(provider())
        return active[-1]

    monkeypatch.setattr(StreamingResponse, "stream_response", retain_response)
    monkeypatch.setattr(proxy_module, "core_stream_responses", open_stream)
    body: dict[str, Any] = {"model": "gpt-image-2", "prompt": "test stream exit", "stream": True, "partial_images": 1}
    if path.endswith("/edits"):
        body["images"] = [{"image_url": "data:image/png;base64," + raster_frame(0)}]
    stream = _BlockedWrite(
        app=app_instance,
        path=path,
        headers={"authorization": f"Bearer {key['key']}"},
        body=json.dumps(body).encode(),
        stall_response_start=stall_headers,
    )
    stream.held = asyncio.Event()
    stream.needle = {
        "final": b".completed",
        "done": b"data: [DONE]",
        "handoff_cancel": b"data: [DONE]",
    }.get(boundary, b".partial_image")
    with (
        patch.object(service, "settle_image_api_key_usage", side_effect=register_usage) as handoff,
        patch.object(
            ApiKeysService,
            "release_usage_reservation",
            autospec=True,
            side_effect=ApiKeysService.release_usage_reservation,
        ) as release,
        patch.object(
            ApiKeysService,
            "finalize_usage_reservation",
            autospec=True,
            side_effect=ApiKeysService.finalize_usage_reservation,
        ) as finalize,
    ):
        runner = asyncio.create_task(stream.run())
        try:
            await stream.wait_for_response_start(timeout=6)
            assert stream.status == 200
            if boundary == "handoff_cancel":
                await asyncio.wait_for(closing.wait(), timeout=6)
            elif not stall_headers:
                await asyncio.wait_for(stream.held.wait(), timeout=6)
            assert len(active) == 1
            if boundary in {"done", "handoff_cancel"}:
                assert (handoff.await_count, closed.is_set()) == (1, True)
                assert await service._load_balancer.account_pressure_snapshot(account) == (0, 0, 0.0)
                if boundary == "done":
                    assert await service.drain_persistence_tasks(timeout_seconds=5)
                    assert [r.status for r in await _reservations(key["id"])] == ["finalized"]
                else:
                    assert not stream.held.is_set()
                    assert [r.status for r in await _reservations(key["id"])] == ["reserved"]
            else:
                assert not closed.is_set()
                assert [r.status for r in await _reservations(key["id"])] == ["reserved"]
                assert (await service._load_balancer.account_pressure_snapshot(account))[1] == 1
            if boundary in {"repeat_cancel", "handoff_cancel"}:
                runner.cancel()
                await asyncio.wait_for(closing.wait(), timeout=6)
                runner.cancel()
                await asyncio.sleep(0)
                assert not runner.done() and closed.is_set() == (boundary == "handoff_cancel")
                allow_close.set()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(runner, timeout=8)
                if boundary == "handoff_cancel":
                    assert not stream.held.is_set()
            else:
                stream.disconnect()
                await asyncio.wait_for(runner, timeout=8)
            handoff.assert_awaited_once()
            closed_at_exit = closed.is_set()
            pressure = await service._load_balancer.account_pressure_snapshot(account)
            assert await service.drain_persistence_tasks(timeout_seconds=5)
            (reservation,) = await _reservations(key["id"])
            observed = (closed_at_exit, pressure, release.await_count, finalize.await_count, reservation.status)
            assert observed == (
                True,
                (0, 0, 0.0),
                int(not charged),
                int(charged),
                "finalized" if charged else "released",
            )
            async with SessionLocal() as db:
                (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
                assert limit.current_value == (35 if charged else 0)
                (row,) = (await db.scalars(select(RequestLog).where(RequestLog.api_key_id == key["id"]))).all()
                assert row.model == "gpt-image-2"
                assert row.account_id == account
                if not charged:
                    assert row.error_code == "client_disconnected"
            logs = await async_client.get("/api/request-logs", params={"apiKeyId": key["id"]})
            assert logs.status_code == 200
            (entry,) = logs.json()["requests"]
            if charged:
                assert "imageOutcomeUnknown" not in entry
            else:
                assert entry["status"] == "cancelled" and entry["errorCode"] == "client_disconnected"
                assert entry["failureDetail"] == "client_disconnected_before_terminal_event"
                assert entry.get("imageOutcomeUnknown") is True
            assert len(active) == 1
            assert service._load_balancer._runtime[account].error_count == 0
        finally:
            allow_close.set()
            if not runner.done():
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            for response in retained:
                close = getattr(response.body_iterator, "aclose", None)
                if close:
                    await close()
            for iterator in active:
                await iterator.aclose()
