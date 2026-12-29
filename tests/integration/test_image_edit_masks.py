from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from httpx import AsyncClient, Response
from PIL import Image
from sqlalchemy import select

from app.core.config.settings import get_settings
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.proxy import service as proxy_module
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_PUBLIC = "/v1/images/edits"
_CODEX = "/backend-api/codex/images/edits"
_PROMPT = "Перекрась выделенную часть в синий."
_SIZE = (1024, 1024)
_USAGE = {"input_tokens": 9, "output_tokens": 22}
_ORANGE = (253, 120, 25, 255)
_BLUE = (16, 40, 211, 255)


def _png(image: Image.Image) -> bytes:
    with BytesIO() as data:
        image.save(data, "PNG")
        return data.getvalue()


def _url(image: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(image).decode("ascii")


def _make_mask() -> bytes:
    with Image.new("RGBA", _SIZE, (3, 15, 29, 255)) as image:
        image.paste((3, 15, 29, 0), (0, 0, _SIZE[0] // 2, _SIZE[1]))
        return _png(image)


_SOURCE = _png(Image.new("RGBA", _SIZE, _ORANGE))
_REFERENCE = _png(Image.new("RGB", (64, 32), "white"))
_MASK = _make_mask()


@dataclass
class _Provider:
    key_id: str
    headers: dict[str, str] = field(repr=False)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list, repr=False)
    refuse: bool = False
    stream_error: bool = False

    async def handle(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append((request.path, body))
        native = request.path == _CODEX
        if self.refuse or self.stream_error:
            error = {
                "type": "invalid_request_error",
                "code": "invalid_image_mask",
                "message": f"Mask rejected: {_url(_MASK)}",
            }
            if self.stream_error:
                created = {"id": "resp_mask", "status": "in_progress"}
                failed = {"id": "resp_mask", "status": "failed", "error": error}
                events = _sse({"type": "response.created", "response": created})
                events += _sse({"type": "response.failed", "response": failed})
                return web.Response(text=events, content_type="text/event-stream")
            return web.json_response({"error": error}, status=400)
        if native:
            source = body["images"][0]["image_url"]
            mask = body.get("mask")
        else:
            source = body["input"][0]["content"][1]["image_url"]
            mask = body["tools"][0].get("input_image_mask")
        result = source.split(",")[1]
        if mask:
            mask_bytes = base64.b64decode(mask["image_url"].split(",")[1], validate=True)
            with (
                Image.open(BytesIO(base64.b64decode(result, validate=True))) as image,
                Image.open(BytesIO(mask_bytes)) as area,
            ):
                with Image.new("RGBA", image.size, _BLUE) as changed:
                    edited = Image.composite(image, changed, area.getchannel("A"))
                    result = base64.b64encode(_png(edited)).decode("ascii")
        if native:
            return web.json_response({"created": 1, "data": [{"b64_json": result}], "usage": _USAGE})
        item = {"type": "image_generation_call", "id": "ig_mask", "status": "completed", "result": result}
        done = {"id": "resp_mask", "status": "completed", "tool_usage": {"image_gen": _USAGE}}
        events = _sse({"type": "response.created", "response": {"id": "resp_mask", "status": "in_progress"}})
        events += _sse({"type": "response.output_item.done", "output_index": 0, "item": item})
        events += _sse({"type": "response.completed", "response": done})
        return web.Response(text=events, content_type="text/event-stream")


@pytest.fixture
async def provider(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
    await _enable_api_key_auth(async_client)
    owner = await _import_account(async_client, "acc_mask", "image-mask@example.com")
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "masked-edit",
            "assignedAccountIds": [owner],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    provider = _Provider(key["id"], {"Authorization": f"Bearer {key['key']}"})
    server = web.Application()
    server.router.add_post(_CODEX, provider.handle)
    server.router.add_post("/backend-api/codex/responses", provider.handle)
    dashboard = await proxy_module.get_settings_cache().get()
    monkeypatch.setattr(dashboard, "upstream_stream_transport", "http")
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        yield provider


async def _post(
    client: AsyncClient,
    provider: _Provider,
    path: str,
    *,
    source: bytes = _SOURCE,
    mask: bytes = _MASK,
    stream: bool = False,
) -> Response:
    common = {"prompt": _PROMPT, "model": "gpt-image-2", "size": "1024x1024"}
    if path.rstrip("/") == _CODEX:
        return await client.post(
            path,
            headers=provider.headers,
            json={
                **common,
                "stream": stream,
                "images": [{"image_url": _url(data)} for data in (source, _REFERENCE)],
                "mask": {"image_url": _url(mask)},
            },
        )
    return await client.post(
        path,
        headers=provider.headers,
        data={**common, "stream": str(stream).lower()},
        files=[
            ("image", ("original.png", source, "image/png")),
            ("mask", ("area.png", mask, "image/png")),
            ("image[]", ("ref.png", _REFERENCE, "image/png")),
        ],
    )


def _assert_wire(provider: _Provider, *, native: bool) -> None:
    ((destination, actual),) = provider.calls
    images = [{"image_url": _url(source)} for source in (_SOURCE, _REFERENCE)]
    if native:
        assert destination == _CODEX
        assert actual["prompt"] == _PROMPT
        assert actual.get("mask") == {"image_url": _url(_MASK)}
        assert actual["images"] == images
    else:
        assert destination == "/backend-api/codex/responses"
        (message,) = actual["input"]
        prompt, *sources = message["content"]
        assert prompt == {"type": "input_text", "text": _PROMPT}
        assert sources == [{"type": "input_image", **item} for item in images]
        (tool,) = actual["tools"]
        assert tool["action"] == "edit"
        assert tool["input_image_mask"] == {"image_url": _url(_MASK)}
    assert json.dumps(actual).count(_url(_MASK)) == 1


@pytest.mark.parametrize("path", [_PUBLIC, _CODEX, _PUBLIC + "/", _CODEX + "/"])
@pytest.mark.parametrize("stream", [False, True])
async def test_edit_region_survives_http_dispatch(async_client, provider, path, stream, caplog):
    caplog.set_level(logging.INFO)
    response = await _post(async_client, provider, path, stream=stream)
    if path.endswith("/"):
        assert response.status_code == 405 and response.json()["error"]["type"] == "invalid_request_error"
        assert not provider.calls and not await _reservations(provider.key_id)
        return
    assert response.status_code == 200
    _assert_wire(provider, native=path == _CODEX and not stream)
    if stream:
        assert "text/event-stream" in response.headers["content-type"]
        lines = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        final, end = lines
        event = json.loads(final)
        assert end == "[DONE]" and event["type"] == "image_edit.completed"
        result = event["b64_json"]
    else:
        (item,) = response.json()["data"]
        result = item["b64_json"]
    with Image.open(BytesIO(base64.b64decode(result, validate=True))) as image:
        assert (image.format, image.mode, image.size) == ("PNG", "RGBA", _SIZE)
        assert image.getpixel((511, 512)) == _BLUE
        assert image.getpixel((512, 512)) == _ORANGE
    assert [row.status for row in await _reservations(provider.key_id)] == ["finalized"]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(provider.key_id)
        assert limit.current_value == 31
    assert _PROMPT not in caplog.text and _url(_MASK) not in caplog.text


@pytest.mark.parametrize("path", [_PUBLIC, _CODEX])
async def test_provider_rejection_never_replays_without_mask(async_client, provider, path, caplog, monkeypatch):
    provider.refuse = True
    caplog.set_level(logging.INFO)
    channels = frozenset({"shape", "payload", "upstream_summary", "upstream_payload"})
    monkeypatch.setattr(get_settings(), "trace_channels", channels)
    response = await _post(async_client, provider, path)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_image_mask"
    _assert_wire(provider, native=path == _CODEX)
    assert [row.status for row in await _reservations(provider.key_id)] == ["released"]
    assert "upstream_request_start" in caplog.text
    assert '"redacted":"masked image edit"' in caplog.text
    assert _PROMPT not in caplog.text and json.dumps(_PROMPT) not in caplog.text
    if path == _PUBLIC:
        assert "proxy_request_shape" in caplog.text and "tools_hash=sha256:" in caplog.text
    async with SessionLocal() as db:
        (row,) = (await db.scalars(select(RequestLog).where(RequestLog.api_key_id == provider.key_id))).all()
        assert row.error_code == "invalid_image_mask"
        stored = row.error_message or ""
    logs = await async_client.get("/api/request-logs")
    assert logs.status_code == 200 and len(logs.json()["requests"]) == 1
    for data in (_MASK, _SOURCE, _REFERENCE):
        marker = _url(data).split(",")[1][:64]
        locations = {"trace": caplog.text, "response": response.text, "database": stored, "dashboard": logs.text}
        assert [label for label, value in locations.items() if marker in value] == []


@pytest.mark.parametrize("path", [_PUBLIC, _CODEX])
async def test_stream_error_keeps_mask_private(async_client, provider, path, caplog):
    provider.stream_error = True
    caplog.set_level(logging.INFO)
    response = await _post(async_client, provider, path, stream=True)
    _assert_wire(provider, native=False)
    assert response.status_code == 200 and "text/event-stream" in response.headers["content-type"]
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
    assert [event["type"] for event in events] == ["error"]
    assert events[0]["error"]["code"] == "invalid_image_mask"
    async with SessionLocal() as db:
        (row,) = (await db.scalars(select(RequestLog).where(RequestLog.api_key_id == provider.key_id))).all()
        assert row.error_code == "invalid_image_mask"
        stored = row.error_message or ""
    assert [row.status for row in await _reservations(provider.key_id)] == ["released"]
    marker = _url(_MASK).split(",")[1][:64]
    locations = {"trace": caplog.text, "response": response.text, "database": stored}
    assert [label for label, value in locations.items() if marker in value] == []


@pytest.mark.parametrize("path", [_PUBLIC, _CODEX])
@pytest.mark.parametrize("stream", [False, True])
async def test_masked_edit_rejects_damaged_pngs_before_dispatch(async_client, provider, path, stream, caplog):
    caplog.set_level(logging.INFO)
    for source, mask, param in (
        (_SOURCE[:-4], _MASK, "image"),
        (_SOURCE, _MASK[:-4], "mask"),
        (_SOURCE[:-1] + b"\x00", _MASK, "image"),
        (_SOURCE, _MASK[:-1] + b"\x00", "mask"),
    ):
        caplog.clear()
        rejected = await _post(async_client, provider, path, source=source, mask=mask, stream=stream)
        assert rejected.status_code == 400
        error = rejected.json()["error"]
        assert (error["type"], error["param"]) == ("invalid_request_error", param)
        assert caplog.text.count("images_route_complete route=edits") == 1
        assert "data:image/" not in rejected.text + caplog.text
    assert not provider.calls and not await _reservations(provider.key_id)

    accepted = await _post(async_client, provider, path, stream=stream)
    assert accepted.status_code == 200
    _assert_wire(provider, native=path == _CODEX and not stream)
    assert [row.status for row in await _reservations(provider.key_id)] == ["finalized"]


@pytest.mark.parametrize("path", [_PUBLIC, _CODEX])
async def test_bad_mask_is_local_and_does_not_consume_quota(async_client, provider, path, caplog):
    caplog.set_level(logging.INFO)
    cases = [b"not-a-mask", _MASK[:96], _png(Image.new("RGB", _SIZE)), _SOURCE, _png(Image.new("RGBA", (10, 10)))]
    for mask in cases:
        caplog.clear()
        response = await _post(async_client, provider, path, mask=mask)
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["type"] == "invalid_request_error" and error["param"] == "mask"
        assert _url(mask) not in response.text + caplog.text
        assert caplog.text.count("images_route_complete route=edits") == 1
    assert not provider.calls and not await _reservations(provider.key_id)
    assert (await _post(async_client, provider, path)).status_code == 200
    assert len(provider.calls) == 1


async def test_json_edit_rejects_bad_mask_references_before_dispatch(async_client, provider):
    for mask in (
        {},
        "file-ref",
        {"file_id": "file-test"},
        {"image_url": "https://example.com/mask.png"},
        {"image_url": _url(_MASK), "file_id": "file-test"},
        {"image_url": "data:image/png;base64,!"},
    ):
        response = await async_client.post(
            _CODEX,
            headers=provider.headers,
            json={"prompt": _PROMPT, "images": [{"image_url": _url(_SOURCE)}], "mask": mask, "stream": True},
        )
        assert response.status_code == 400 and response.json()["error"]["param"] == "mask"
    assert not provider.calls and not await _reservations(provider.key_id)
