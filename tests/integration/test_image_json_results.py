from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image

from app.core.clients.proxy import CodexControlResponse
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy import image_results
from app.modules.proxy import service as proxy_module
from tests.fixtures.image_frames import raster_frame
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PATHS = [f"{root}/images/{op}" for root in ("/v1", "/backend-api/codex") for op in ("generations", "edits")]
_USAGE = {"input_tokens": 9, "output_tokens": 26, "input_tokens_details": {"cached_tokens": 3}}


@pytest.fixture
async def scoped_key(async_client):
    await _enable_api_key_auth(async_client)
    owner = await _import_account(async_client, "acc_image_json", "image-json@example.com")
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "image-json",
            "assignedAccountIds": [owner],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    return owner, created.json()


def _image_request(path, key):
    fields = {"model": "gpt-image-2", "prompt": "a square", "output_format": "png"}
    headers = {"Authorization": f"Bearer {key['key']}"}
    if path == "/v1/images/edits":
        data = base64.b64decode(raster_frame(7))
        return {"headers": headers, "data": fields, "files": {"image": ("source.png", data, "image/png")}}
    if path.endswith("/edits"):
        return {
            "headers": headers,
            "json": {**fields, "images": [{"image_url": "data:image/png;base64," + raster_frame(7)}]},
        }
    return {"headers": headers, "json": fields}


def _provider(monkeypatch, mode: str):
    calls: list[str] = []
    encoded = raster_frame(12, "webp", "transparent") if mode == "webp" else raster_frame(13, "jpeg")
    if mode == "truncated":
        encoded = base64.b64encode(base64.b64decode(raster_frame(1))[:-16]).decode()
    if mode == "text":
        encoded = base64.b64encode(b"not an image; must not be echoed").decode()
    if mode == "invalid":
        encoded = "not_base64_secret_marker"
    status = "incomplete" if mode == "incomplete" else "completed"

    async def responses(payload, *args, **kwargs):
        calls.append("responses")
        item = {
            "type": "image_generation_call",
            "id": "ig_format",
            "output_format": "png",
            "result": encoded,
            "status": status,
            "revised_prompt": "square",
        }
        yield _sse({"type": "response.output_item.done", "output_index": 0, "item": item})
        yield _sse(
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_format",
                    "status": "completed",
                    "tool_usage": {"image_gen": _USAGE},
                },
            }
        )

    async def native(path, **kwargs):
        calls.append(path)
        result = {
            "id": "img_result",
            "b64_json": encoded,
            "revised_prompt": "square",
            "status": status,
            "output_format": "png",
        }
        raw = {"created": 1, "data": [result], "output_format": "png", "usage": _USAGE}
        return CodexControlResponse(200, json.dumps(raw).encode(), {"X-Codex-Imagegen-Request-ID": "req_result"})

    async def fresh(self, account, **kwargs):
        return account

    monkeypatch.setattr(proxy_module.ProxyService, "_ensure_fresh_with_budget", fresh)
    monkeypatch.setattr(proxy_module, "core_stream_responses", responses)
    monkeypatch.setattr(proxy_module, "core_codex_control_request", native)
    return encoded, calls


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("mode", ["jpeg", "webp", "truncated", "invalid", "text", "incomplete"])
async def test_json_result_integrity(async_client, app_instance, scoped_key, path, mode, monkeypatch, caplog):
    owner, key = scoped_key
    service = get_proxy_service_for_app(app_instance)
    encoded, calls = _provider(monkeypatch, mode)
    native = path.startswith("/backend-api/")
    with patch.object(
        ApiKeysService,
        "finalize_usage_reservation",
        autospec=True,
        side_effect=ApiKeysService.finalize_usage_reservation,
    ) as finalize:
        response = await async_client.post(path, **_image_request(path, key))
        assert await service.drain_persistence_tasks(timeout_seconds=5)
        finalize.assert_awaited_once()
    assert calls == [path.split("codex/")[-1] if native else "responses"]
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
    assert [r.status for r in await _reservations(key["id"])] == ["finalized"]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == 35
    if native:
        assert response.headers["x-codex-imagegen-request-id"] == "req_result"
    body = response.json()
    if mode in {"jpeg", "webp"}:
        assert response.status_code == 200
        assert body.get("output_format") == mode
        (item,) = body["data"]
        assert item["b64_json"] == encoded and item["revised_prompt"] == "square"
        assert body["usage"]["input_tokens_details"]["cached_tokens"] == 3
        if native:
            assert item["id"] == "img_result" and item["output_format"] == mode
        with Image.open(BytesIO(base64.b64decode(item["b64_json"], validate=True))) as image:
            image.load()
            assert image.format == mode.upper()
            if mode == "webp":
                assert image.getpixel((0, 0)) == (0, 0, 0, 0)
    else:
        assert response.status_code == 502
        assert response.headers.get("x-should-retry") == "false"
        assert body["error"]["code"] == "invalid_response" and "data" not in body
        assert encoded not in response.text and encoded not in caplog.text


@pytest.mark.parametrize("path", ["/v1/images/generations", "/backend-api/codex/images/edits"])
async def test_cancel_during_image_decode(async_client, app_instance, scoped_key, path, monkeypatch):
    owner, key = scoped_key
    service = get_proxy_service_for_app(app_instance)
    _, calls = _provider(monkeypatch, "webp")
    entered = asyncio.Event()
    allow = asyncio.Event()
    original = image_results.to_thread.run_sync

    async def block_decoder(fn, *args, **kwargs):
        if getattr(fn, "__module__", None) == image_results.__name__:
            entered.set()
            await allow.wait()
        return await original(fn, *args, **kwargs)

    monkeypatch.setattr(image_results.to_thread, "run_sync", block_decoder)
    with patch.object(
        ApiKeysService,
        "finalize_usage_reservation",
        autospec=True,
        side_effect=ApiKeysService.finalize_usage_reservation,
    ) as finalize:
        request = asyncio.create_task(async_client.post(path, **_image_request(path, key)))
        try:
            await asyncio.wait_for(entered.wait(), 6)
            request.cancel()
            allow.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(request, timeout=6)
        finally:
            allow.set()
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        assert await service.drain_persistence_tasks(timeout_seconds=5)
        finalize.assert_awaited_once()
    assert len(calls) == 1
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)
    assert [r.status for r in await _reservations(key["id"])] == ["finalized"]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == 35
