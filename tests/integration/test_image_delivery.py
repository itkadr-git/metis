from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core import conversation_archive
from app.core.config.settings import get_settings
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.proxy import service as proxy_module
from tests.fixtures.image_frames import raster_frame
from tests.integration.test_grok_subscription_path import gateway as gateway
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_ROOTS = ("/v1", "/backend-api/codex", "/backend-api/codex/v1")
_LINK = "https://example.invalid/temporary/owner-image"
_USAGE = {"input_tokens": 9, "output_tokens": 26, "input_tokens_details": {"cached_tokens": 3}}
_HOST_USAGE = {
    "input_tokens": 40,
    "output_tokens": 5,
    "input_tokens_details": {"cached_tokens": 17, "cache_write_tokens": 2},
    "output_tokens_details": {"reasoning_tokens": 1},
}


@dataclass
class _Provider:
    calls: list[str] = field(default_factory=list)
    image_usage: dict[str, object] | None = field(default_factory=lambda: dict(_USAGE))

    async def serve(self, request: web.Request) -> web.Response:
        self.calls.append(request.path)
        num = len(self.calls)
        image = raster_frame(70 + num)
        identity = f"img_delivery_{num}"
        links = {"url": _LINK, "download_url": _LINK, "image_url": _LINK}
        if request.path.endswith("/responses"):
            item = {"id": identity, "type": "image_generation_call", "result": image, "status": "completed", **links}
            output = {"id": f"resp_delivery_{num}", "output": [item], "status": "completed"}
            if self.image_usage is not None:
                output["tool_usage"] = {"image_gen": self.image_usage}
            events = ""
            if num == 1:
                output["usage"] = _HOST_USAGE
            else:
                events = _sse({"type": "response.created", "response": {"id": output["id"], "status": "in_progress"}})
            events += _sse({"type": "response.completed", "response": output})
            return web.Response(text=events, content_type="text/event-stream")
        item = {"id": identity, "b64_json": image, "revised_prompt": "square", **links}
        raw = {"created": 1, "output_format": "png", "data": [item], "usage": _USAGE, **links}
        return web.json_response(raw, headers={"X-Codex-Imagegen-Request-ID": f"req_{num}", "Location": _LINK})


@pytest.fixture
async def delivery(gateway, monkeypatch):
    await _enable_api_key_auth(gateway)
    account = await _import_account(gateway, "acc_delivery", "delivery@example.com")
    keys = []
    for name in ("first", "second"):
        created = await gateway.post(
            "/api/api-keys/",
            json={
                "name": name,
                "assignedAccountIds": [account],
                "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
            },
        )
        assert created.status_code == 200
        key = created.json()
        keys.append((key["id"], {"Authorization": f"Bearer {key['key']}"}))
    provider = _Provider()
    server = web.Application()
    for name in ("responses", "images/generations", "images/edits"):
        server.router.add_post(f"/backend-api/codex/{name}", provider.serve)
    settings = await proxy_module.get_settings_cache().get()
    monkeypatch.setattr(settings, "upstream_stream_transport", "http")
    async with TestServer(server) as upstream:
        monkeypatch.setattr(get_settings(), "upstream_base_url", str(upstream.make_url("/backend-api")))
        yield provider, keys


def _request(path: str, stream: bool):
    fields = {"model": "gpt-image-2", "prompt": "a square", "stream": stream}
    if path == "/v1/images/edits":
        return {
            "data": {**fields, "stream": str(stream).lower()},
            "files": {"image": ("source.png", base64.b64decode(raster_frame(2)), "image/png")},
        }
    if path.endswith("/edits"):
        fields["images"] = [{"image_url": "data:image/png;base64," + raster_frame(2)}]
    return {"json": fields}


@pytest.mark.parametrize("root", _ROOTS)
@pytest.mark.parametrize("operation", ["generations", "edits"])
@pytest.mark.parametrize("stream", [False, True])
async def test_image_delivery_is_private_per_key(gateway, app_instance, delivery, root, operation, stream):
    provider, keys = delivery
    path = f"{root}/images/{operation}"
    for n, (key_id, headers) in enumerate(keys, start=1):
        response = await gateway.post(path, headers=headers, **_request(path, stream))
        assert response.status_code == 200
        assert len(provider.calls) == n
        if stream:
            frames = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
            result, end = frames
            assert end == "[DONE]"
            item = json.loads(result)
            usage = item["usage"]
        else:
            body = response.json()
            (item,) = body["data"]
            usage = body["usage"]
            if root != "/v1":
                assert item["id"] == f"img_delivery_{n}"
                assert item["revised_prompt"] == "square"
                assert response.headers["x-codex-imagegen-request-id"] == f"req_{n}"
        assert item["b64_json"] == raster_frame(70 + n)
        assert (usage["input_tokens"], usage["output_tokens"], usage["input_tokens_details"]["cached_tokens"]) == (
            9,
            26,
            3,
        )
        assert _LINK not in response.text and "location" not in response.headers
        directives = {part.strip() for part in response.headers.get("cache-control", "").lower().split(",")}
        assert {"private", "no-store"} <= directives
        assert "authorization" in {part.strip() for part in response.headers.get("vary", "").lower().split(",")}
        if stream:
            assert "no-transform" in directives
        assert await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
        assert [row.status for row in await _reservations(key_id)] == ["finalized"]
        async with SessionLocal() as db:
            (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
            assert limit.current_value == 35
            row = (await db.scalars(select(RequestLog).where(RequestLog.api_key_id == key_id))).one()
            assert row.model == "gpt-image-2"
            assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == (9, 26, 3)
            assert (row.reasoning_tokens, row.cache_write_input_tokens) == (None, None)


@pytest.mark.parametrize(
    ("image_usage", "expected", "status"),
    [
        (None, (None, None, None), "released"),
        ({"input_tokens": 0, "input_tokens_details": {"cached_tokens": 0}}, (0, None, 0), "finalized"),
    ],
)
async def test_first_frame_image_log_keeps_unknown_and_zero_counts(
    gateway, app_instance, delivery, image_usage, expected, status
):
    provider, ((key_id, headers), _) = delivery
    provider.image_usage = image_usage
    path = "/v1/images/generations"
    response = await gateway.post(path, headers=headers, **_request(path, False))
    assert response.status_code == 200
    assert response.json()["data"][0]["b64_json"] == raster_frame(71)
    assert provider.calls == ["/backend-api/codex/responses"]
    assert await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
    assert [row.status for row in await _reservations(key_id)] == [status]
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
        assert limit.current_value == 0
        row = (await db.scalars(select(RequestLog).where(RequestLog.api_key_id == key_id))).one()
        assert (row.input_tokens, row.output_tokens, row.cached_input_tokens) == expected
        assert (row.reasoning_tokens, row.cache_write_input_tokens) == (None, None)


async def test_result_id_and_external_link_grant_no_read_or_edit(gateway, app_instance, delivery):
    provider, ((_, first), (second_id, second)) = delivery
    path = "/backend-api/codex/images/generations"
    response = await gateway.post(path, headers=first, **_request(path, False))
    assert response.status_code == 200
    (item,) = response.json()["data"]
    assert item["b64_json"] == raster_frame(71)
    for root in _ROOTS:
        for path_id in (item["id"], response.headers["x-codex-imagegen-request-id"]):
            lookup = await gateway.get(f"{root}/images/{path_id}", headers=second)
            assert lookup.status_code == 404
            assert item["b64_json"] not in lookup.text
    for root in _ROOTS[1:]:
        for ref in (_LINK, f"/v1/images/{item['id']}"):
            denied = await gateway.post(
                f"{root}/images/edits", headers=second, json={"prompt": "edit", "images": [{"image_url": ref}]}
            )
            assert denied.status_code == 400
            assert denied.json()["error"]["param"] == "images"
            assert ref not in denied.text and item["b64_json"] not in denied.text
    assert await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
    assert provider.calls == [path]
    assert not await _reservations(second_id)


async def test_proxy_keys_do_not_grant_operator_archive_access(gateway, app_instance, delivery, monkeypatch, tmp_path):
    provider, ((first_id, first), (_, second)) = delivery
    monkeypatch.setattr(get_settings(), "conversation_archive_dir", tmp_path)
    enabled = await gateway.put("/api/settings", json={"conversationArchiveEnabled": True})
    assert enabled.status_code == 200
    settings = await proxy_module.get_settings_cache().get()
    monkeypatch.setattr(settings, "upstream_stream_transport", "http")
    path = "/v1/images/generations"
    response = await gateway.post(path, headers=first, **_request(path, False))
    assert response.status_code == 200
    assert await get_proxy_service_for_app(app_instance).drain_persistence_tasks(timeout_seconds=5)
    conversation_archive.flush_archive_writer()
    history = await gateway.get("/api/request-logs", params={"apiKeyId": first_id})
    assert history.status_code == 200
    (row,) = history.json()["requests"]
    assert row["archiveRequestId"]
    params = {"requestId": row["archiveRequestId"]}
    archive_path = "/api/conversation-archive/records"
    records = await gateway.get(archive_path, params=params)
    assert records.status_code == 200 and records.json()["total"] > 0
    assert raster_frame(71) in records.text
    client = ASGITransport(app=app_instance, client=("203.0.113.11", 50235))
    async with AsyncClient(transport=client, base_url="http://lb.example", trust_env=False) as remote:
        for headers in ({}, first, second):
            denied = await remote.get(archive_path, params=params, headers=headers)
            assert denied.status_code == 401
            assert raster_frame(71) not in denied.text
        guest = await gateway.put("/api/settings", json={"guestAccessEnabled": True})
        assert guest.status_code == 200
        denied = await remote.get(archive_path, params=params, headers=second)
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "permission_required"
        assert raster_frame(71) not in denied.text
    assert provider.calls == ["/backend-api/codex/responses"]
    cache = {directive.strip() for directive in records.headers.get("cache-control", "").lower().split(",")}
    assert {"private", "no-store"} <= cache
