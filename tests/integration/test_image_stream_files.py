"""Exercise fragmented Responses SSE on both sides of a loopback Metis instance."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from httpx import AsyncClient, Response
from PIL import Image

from app.core.config.settings import get_settings
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.source_dispatch import SourceStreamingResponse
from tests.integration.test_grok_subscription_path import gateway as gateway
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _import_account

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PATHS = [f"{root}/images/{method}" for root in ("/v1", "/backend-api/codex") for method in ("generations", "edits")]
_SETTINGS = {"size": "1024x1024", "quality": "low", "background": "opaque", "output_format": "png"}
_USAGE = {"input_tokens": 9, "output_tokens": 26, "input_tokens_details": {"cached_tokens": 3}}
_PREVIEW_COLOR = (190, 100, 1)
_FINAL_COLOR = (32, 54, 255)


def _image(color: tuple[int, int, int]) -> bytes:
    with Image.new("RGB", (1024, 1024), color) as image, BytesIO() as data:
        image.putpixel((0, 0), (0, 0, 0))
        image.save(data, "PNG", compress_level=1)
        return data.getvalue()


_PREVIEW = _image(_PREVIEW_COLOR)
_FINAL = _image(_FINAL_COLOR)


def _check_file(event: dict[str, Any], *, preview: bool) -> None:
    raw = base64.b64decode(event["b64_json"], validate=True)
    assert raw == (_PREVIEW if preview else _FINAL)
    with Image.open(BytesIO(raw)) as image:
        image.load()
        assert (image.format, image.size) == ("PNG", (1024, 1024))
        assert image.getpixel((0, 0)) == (0, 0, 0)
        assert image.getpixel((512, 512)) == (_PREVIEW_COLOR if preview else _FINAL_COLOR)
    assert all(event[key] == value for key, value in _SETTINGS.items())


def _event(payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {payload['type']}\r\ndata: {data}\r\n\r\n".encode()


async def _write_split(response: web.StreamResponse, event: bytes) -> None:
    assert len(event) > 16 * 1024
    cuts = [0, 3, 73, len(event) // 2, len(event) - 3, len(event) - 1, len(event)]
    for start, end in zip(cuts, cuts[1:]):
        await response.write(event[start:end])
        await asyncio.sleep(0)


@dataclass
class _Provider:
    calls: list[dict[str, Any]] = field(default_factory=list)
    preview_seen: asyncio.Event = field(default_factory=asyncio.Event)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    mode: str = "success"

    def _frames(self) -> tuple[dict[str, Any], ...]:
        created = {"type": "response.created", "response": {"id": "resp_frames", "status": "in_progress"}}
        preview = {
            "type": "response.image_generation_call.partial_image",
            "item_id": "ig_frames",
            "output_index": 0,
            "partial_image_index": 0,
            "partial_image_b64": base64.b64encode(_PREVIEW).decode(),
            **_SETTINGS,
        }
        item = {
            "type": "image_generation_call",
            "id": "ig_frames",
            "status": "incomplete" if self.mode == "incomplete" else "completed",
            "result": base64.b64encode(_FINAL[:-48] if self.mode == "truncated_png" else _FINAL).decode(),
            "revised_prompt": "синий квадрат",
            **_SETTINGS,
        }
        provisional = dict(item)
        if self.mode == "late_id":
            provisional.pop("id")
        elif self.mode == "earlier_incomplete":
            provisional["status"] = "incomplete"
        if self.mode == "terminal_failure":
            item = {**item, "status": "failed", "error": {"code": "image_rejected", "message": "Rejected"}}
        elif self.mode == "early_id":
            item.pop("id")
        elif self.mode == "metadata_only":
            item.pop("result")
            item["revised_prompt"] = "финальный квадрат"
        elif self.mode == "conflict_id":
            item["id"] = "ig_changed"
        elif self.mode == "conflict_file":
            item["result"] = base64.b64encode(_PREVIEW).decode()
        terminal = {
            "id": "resp_frames",
            "status": "completed",
            "output": [item],
            "tool_usage": {"image_gen": _USAGE},
        }
        return (
            created,
            preview,
            {"type": "response.output_item.done", "output_index": 0, "item": provisional},
            {"type": "response.completed", "response": terminal},
        )

    async def serve_websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.calls.append(await ws.receive_json(timeout=8))
        for frame in self._frames():
            await ws.send_json(frame)
        await ws.close()
        return ws

    async def serve(self, request: web.Request) -> web.StreamResponse:
        self.calls.append(await request.json())
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        created, preview, item, terminal = self._frames()
        await response.write(_event(created))
        await _write_split(response, _event(preview))
        try:
            await asyncio.wait_for(self.preview_seen.wait(), 12)
        except asyncio.CancelledError:
            self.disconnected.set()
            raise
        block = _event(item)
        if self.mode == "mid_item":
            await response.write(block[: len(block) // 2])
            await response.write_eof()
            return response
        if self.mode != "terminal_only":
            await _write_split(response, block)
        if self.mode != "after_item":
            if self.mode == "metadata_only":
                await response.write(_event(terminal))
            else:
                await _write_split(response, _event(terminal))
        await response.write_eof()
        return response


@pytest.fixture
async def provider(gateway: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Provider]:
    state = _Provider()
    server = web.Application()
    server.router.add_post("/backend-api/codex/responses", state.serve)
    server.router.add_get("/backend-api/codex/responses", state.serve_websocket)
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        yield state


async def _events(response: Response) -> AsyncIterator[dict[str, Any]]:
    async for line in response.aiter_lines():
        if line.startswith("data: "):
            yield {"type": "[DONE]"} if line == "data: [DONE]" else json.loads(line[6:])


def _request(path: str) -> dict[str, Any]:
    params: dict[str, Any] = {
        "prompt": "test stream",
        "model": "gpt-image-2",
        "partial_images": 1,
        "stream": True,
        **_SETTINGS,
    }
    if path == "/v1/images/edits":
        return {"data": {**params, "stream": "true"}, "files": {"image": ("source.png", _PREVIEW, "image/png")}}
    if path.endswith("/edits"):
        params["images"] = [{"image_url": "data:image/png;base64," + base64.b64encode(_PREVIEW).decode()}]
    return {"json": params}


async def _frame_access(gateway: AsyncClient, *, transport: str = "http") -> tuple[str, str, dict[str, str]]:
    settings = await gateway.put(
        "/api/settings",
        json={
            "stickyThreadsEnabled": False,
            "preferEarlierResetAccounts": False,
            "apiKeyAuthEnabled": True,
            "upstreamStreamTransport": transport,
        },
    )
    assert settings.status_code == 200 and settings.json()["upstreamStreamTransport"] == transport
    owner = await _import_account(gateway, "acc_frames", "frames@example.com")
    created = await gateway.post(
        "/api/api-keys/",
        json={
            "name": "frame-test",
            "assignedAccountIds": [owner],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    headers = {"Authorization": f"Bearer {key['key']}"}
    return owner, key["id"], headers


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize(
    "mode", ["success", "terminal_only", "mid_item", "after_item", "truncated_png", "incomplete", "terminal_failure"]
)
async def test_image_stream_live_frames(app_instance, gateway: AsyncClient, provider: _Provider, path: str, mode: str):
    provider.mode = mode
    _, key_id, headers = await _frame_access(gateway)
    prefix = "image_edit" if path.endswith("/edits") else "image_generation"
    try:
        async with gateway.stream("POST", path, headers=headers, **_request(path)) as response:
            assert response.status_code == 200 and "text/event-stream" in response.headers["content-type"]
            events = _events(response)
            preview = await asyncio.wait_for(anext(events), timeout=8)
            assert preview["type"] == f"{prefix}.partial_image" and preview["partial_image_index"] == 0
            assert "usage" not in preview
            _check_file(preview, preview=True)
            assert [r.status for r in await _reservations(key_id)] == ["reserved"]
            provider.preview_seen.set()
            tail = [event async for event in events]
    finally:
        provider.preview_seen.set()
    (sent,) = provider.calls
    (tool,) = sent["tools"]
    assert (tool["model"], tool["partial_images"]) == ("gpt-image-2", 1)
    assert sent["stream"] is True
    assert (tool.get("action") == "edit") == path.endswith("/edits")
    if mode in {"success", "terminal_only"}:
        assert [event["type"] for event in tail] == [f"{prefix}.completed", "[DONE]"]
        _check_file(tail[0], preview=False)
        assert tail[0]["revised_prompt"] == "синий квадрат"
        assert tail[0]["usage"] == {**_USAGE, "total_tokens": 35}
    else:
        assert [event["type"] for event in tail] == ["error", "[DONE]"]
        assert tail[0]["error"]["code"] and "b64_json" not in tail[0]
        if mode == "terminal_failure":
            assert tail[0]["error"]["code"] == "image_rejected"
    assert await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
    reported = mode not in {"mid_item", "after_item"}
    (reservation,) = await _reservations(key_id)
    assert reservation.status == ("finalized" if reported else "released")
    logs = await gateway.get("/api/request-logs", params={"apiKeyId": key_id})
    assert logs.status_code == 200
    (entry,) = logs.json()["requests"]
    assert entry["model"] == "gpt-image-2"
    if not reported:
        assert (entry["status"], entry["errorCode"], entry["failureDetail"]) == (
            "error",
            "stream_incomplete",
            "upstream_eof_before_terminal_event",
        )
        assert entry.get("imageOutcomeUnknown") is True
    else:
        assert "imageOutcomeUnknown" not in entry
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
        assert limit.current_value == (35 if reported else 0)


@pytest.mark.parametrize("transport", ["http", "websocket"])
@pytest.mark.parametrize(
    ("path", "stream", "mode"),
    [
        ("/v1/images/generations", True, "late_id"),
        ("/backend-api/codex/images/edits", True, "early_id"),
        ("/v1/images/edits", False, "metadata_only"),
        ("/v1/images/generations", False, "earlier_incomplete"),
        ("/backend-api/codex/images/generations", True, "conflict_id"),
        ("/v1/images/edits", True, "conflict_file"),
    ],
)
async def test_image_terminal_copy_is_reconciled_once(
    app_instance,
    gateway: AsyncClient,
    provider: _Provider,
    path: str,
    stream: bool,
    mode: str,
    transport: str,
):
    provider.mode = mode
    provider.preview_seen.set()
    owner, key_id, headers = await _frame_access(gateway, transport=transport)
    request = _request(path)
    if not stream:
        fields = request.get("data", request.get("json"))
        assert fields is not None
        fields.pop("partial_images")
        fields.pop("stream")
    service = get_proxy_service_for_app(app_instance)
    with patch.object(
        ApiKeysService,
        "finalize_usage_reservation",
        autospec=True,
        side_effect=ApiKeysService.finalize_usage_reservation,
    ) as finalize:
        response = await gateway.post(path, headers=headers, **request)
        assert await service.drain_persistence_tasks(timeout_seconds=5)
        finalize.assert_awaited_once()
    (sent,) = provider.calls
    assert (sent.get("type") == "response.create") == (transport == "websocket")
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
    assert [row.status for row in await _reservations(key_id)] == ["finalized"]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
        assert limit.current_value == 35

    if stream:
        assert response.status_code == 200
        events = [event async for event in _events(response)]
        prefix = "image_edit" if path.endswith("/edits") else "image_generation"
        rejected = mode in {"conflict_id", "conflict_file"}
        assert [event["type"] for event in events] == [
            f"{prefix}.partial_image",
            "error" if rejected else f"{prefix}.completed",
            "[DONE]",
        ]
        _check_file(events[0], preview=True)
        if rejected:
            assert "b64_json" not in events[1]
        else:
            _check_file(events[1], preview=False)
            assert events[1]["usage"]["total_tokens"] == 35
    elif mode == "metadata_only":
        assert response.status_code == 200
        body = response.json()
        (item,) = body["data"]
        assert base64.b64decode(item["b64_json"], validate=True) == _FINAL
        assert item["revised_prompt"] == "финальный квадрат"
        assert body["output_format"] == "png" and body["usage"]["total_tokens"] == 35
    else:
        assert response.status_code == 502
        assert response.headers["x-should-retry"] == "false"
        assert "data" not in response.json() and "b64_json" not in response.text


@pytest.mark.parametrize("path", _PATHS)
async def test_image_disconnect_after_delivered_preview(app_instance, gateway: AsyncClient, provider: _Provider, path):
    owner, key_id, headers = await _frame_access(gateway)
    service = get_proxy_service_for_app(app_instance)
    prefix = "image_edit" if path.endswith("/edits") else "image_generation"
    returned = asyncio.Event()
    respond = SourceStreamingResponse.__call__

    async def observe_exit(self, scope, receive, send):
        await respond(self, scope, receive, send)
        returned.set()

    with (
        patch.object(SourceStreamingResponse, "__call__", observe_exit),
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
        try:
            async with gateway.stream("POST", path, headers=headers, **_request(path)) as response:
                assert response.status_code == 200
                # Keep the iterator alive so HTTPX cannot close the socket before the checks below.
                events = _events(response)
                preview = await asyncio.wait_for(anext(events), timeout=8)
                assert preview["type"] == f"{prefix}.partial_image" and "usage" not in preview
                _check_file(preview, preview=True)
                (pending,) = await _reservations(key_id)
                assert pending.status == "reserved"
                assert (await service._load_balancer.account_pressure_snapshot(owner))[1] == 1
                assert not returned.is_set() and not provider.disconnected.is_set()

            # The provider is silent: a later socket write cannot trigger cleanup.
            async with asyncio.timeout(6):
                await returned.wait()
                assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
                await provider.disconnected.wait()
            assert await service.drain_persistence_tasks(timeout_seconds=5)
            release.assert_awaited_once()
            finalize.assert_not_awaited()
        finally:
            provider.preview_seen.set()

    (cancelled,) = await _reservations(key_id)
    assert (cancelled.id, cancelled.status) == (pending.id, "released")
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
        assert limit.current_value == 0
    logs = await gateway.get("/api/request-logs", params={"apiKeyId": key_id})
    assert logs.status_code == 200
    (entry,) = logs.json()["requests"]
    assert (entry["model"], entry["status"], entry["errorCode"]) == ("gpt-image-2", "cancelled", "client_disconnected")
    assert entry["failureDetail"] == "client_disconnected_before_terminal_event"
    assert entry.get("imageOutcomeUnknown") is True
    assert service._load_balancer._runtime[owner].error_count == 0
    assert len(provider.calls) == 1

    followup = await gateway.post(path, headers=headers, **_request(path))
    assert followup.status_code == 200
    frames = [event async for event in _events(followup)]
    assert [frame["type"] for frame in frames] == [f"{prefix}.partial_image", f"{prefix}.completed", "[DONE]"]
    _check_file(frames[1], preview=False)
    assert len(provider.calls) == 2
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    rows = await _reservations(key_id)
    assert len(rows) == 2 and {row.id: row.status for row in rows}.get(pending.id) == "released"
    assert [row.status for row in rows if row.id != pending.id] == ["finalized"]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
        assert limit.current_value == 35
