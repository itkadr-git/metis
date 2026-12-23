from __future__ import annotations

import base64
import hashlib
import json
import socket
from datetime import timedelta
from io import BytesIO

import pytest
from PIL import Image

from app.core.auth import dependencies as auth_dependencies
from app.core.auth.api_key_cache import get_api_key_cache
from app.core.clients.proxy import CodexControlResponse
from app.core.utils.time import utcnow
from app.db.session import SessionLocal
from app.modules.api_keys import service as keys_module
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.proxy import service as proxy_module
from tests.fixtures.image_frames import raster_frame
from tests.integration.test_model_source_dispatch import _reservations
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_USAGE = {"input_tokens": 9, "output_tokens": 26, "input_tokens_details": {"cached_tokens": 3}}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbid_network(original):
        def connect(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                pytest.fail("Unexpected network connection", pytrace=False)
            return original(sock, address)

        return connect

    monkeypatch.setattr(socket.socket, "connect", forbid_network(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", forbid_network(socket.socket.connect_ex))


@pytest.fixture
def provider_calls(monkeypatch):
    calls: list[str] = []

    async def responses(payload, *args, **kwargs):
        calls.append("responses")
        yield _sse(
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "image_generation_call",
                    "id": "ig_lifecycle",
                    "status": "completed",
                    "output_format": "png",
                    "result": raster_frame(len(calls)),
                    "revised_prompt": "square",
                },
            }
        )
        yield _sse(
            {
                "type": "response.completed",
                "response": {"id": "resp_lifecycle", "status": "completed", "tool_usage": {"image_gen": _USAGE}},
            }
        )

    async def native(path, **kwargs):
        calls.append(path)
        body = {
            "created": 1,
            "data": [{"b64_json": raster_frame(len(calls)), "revised_prompt": "square", "status": "completed"}],
            "output_format": "png",
            "usage": _USAGE,
        }
        return CodexControlResponse(200, json.dumps(body).encode(), {})

    async def fresh(self, account, **kwargs):
        return account

    monkeypatch.setattr(proxy_module, "core_stream_responses", responses)
    monkeypatch.setattr(proxy_module, "core_codex_control_request", native)
    monkeypatch.setattr(proxy_module.ProxyService, "_ensure_fresh_with_budget", fresh)
    return calls


async def _usage(key_id):
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key_id)
    return limit.current_value, [reservation.status for reservation in await _reservations(key_id)]


def _assert_image(response, *, stream, frame):
    assert response.status_code == 200
    if stream:
        assert "text/event-stream" in response.headers["content-type"]
        events = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        assert len(events) == 2
        assert events[-1] == "[DONE]"
        item = json.loads(events[0])
        assert item["type"] == "image_generation.completed"
        assert item["usage"]["total_tokens"] == 35
    else:
        body = response.json()
        assert body["output_format"] == "png"
        assert len(body["data"]) == 1
        item = body["data"][0]
    assert item["revised_prompt"] == "square"
    if item.get("b64_json") != raster_frame(frame):
        pytest.fail("Image bytes differ from the expected provider frame", pytrace=False)
    with Image.open(BytesIO(base64.b64decode(item["b64_json"], validate=True))) as image:
        image.load()
        assert (image.format, image.size, image.getpixel((0, 0))) == ("PNG", (8, 8), (frame, 89, 190, 255))


@pytest.mark.parametrize(
    ("action", "path", "stream"),
    [
        ("delete", "/v1/images/generations", False),
        ("disable", "/backend-api/codex/images/generations", True),
        ("expire", "/v1/images/generations", True),
        ("expire", "/backend-api/codex/images/generations", False),
    ],
)
async def test_image_key_lifecycle(async_client, provider_calls, action, path, stream, monkeypatch):
    now = utcnow()
    expiry = now + timedelta(hours=1)
    monkeypatch.setattr(auth_dependencies, "utcnow", lambda: now)
    monkeypatch.setattr(keys_module, "utcnow", lambda: now)
    await _enable_api_key_auth(async_client)
    owner = await _import_account(async_client, "acc_lifecycle", "lifecycle@example.invalid")

    async def create_key(name, *, expires_at=None):
        response = await async_client.post(
            "/api/api-keys/",
            json={
                "name": name,
                "assignedAccountIds": [owner],
                "allowedModels": ["gpt-image-2"],
                "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
                "expiresAt": expires_at,
            },
        )
        assert response.status_code == 200
        return response.json()

    key_a = await create_key("lifecycle-A", expires_at=expiry.isoformat() if action == "expire" else None)
    key_b = await create_key("lifecycle-B")
    assert key_a["id"] != key_b["id"]
    if key_a["key"] == key_b["key"]:
        pytest.fail("Expected independent API keys", pytrace=False)

    async def generate(key):
        return await async_client.post(
            path,
            headers={"Authorization": f"Bearer {key['key']}"},
            json={"model": "gpt-image-2", "prompt": "a square", "output_format": "png", "stream": stream},
        )

    provider = "images/generations" if path.startswith("/backend-api/") and not stream else "responses"
    _assert_image(await generate(key_a), stream=stream, frame=1)
    assert provider_calls == [provider]
    assert await _usage(key_a["id"]) == (35, ["finalized"])
    assert await _usage(key_b["id"]) == (0, [])

    key_hash = hashlib.sha256(key_a["key"].encode()).hexdigest()
    if await get_api_key_cache().get(key_hash) is None:
        pytest.fail("Successful request did not warm the API key cache", pytrace=False)

    if action == "delete":
        response = await async_client.delete(f"/api/api-keys/{key_a['id']}")
        assert response.status_code == 204
    elif action == "disable":
        response = await async_client.patch(f"/api/api-keys/{key_a['id']}", json={"isActive": False})
        assert response.status_code == 200
        assert response.json()["isActive"] is False
    else:
        # Advance wall time in both expiry checks, leaving the warmed TTL entry intact.
        now = expiry + timedelta(seconds=1)
        if await get_api_key_cache().get(key_hash) is None:
            pytest.fail("Expected cached key at the instant of expiry", pytrace=False)

    denied = await generate(key_a)
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "invalid_api_key"
    assert "data" not in denied.json()
    if "b64_json" in denied.text or raster_frame(1) in denied.text:
        pytest.fail("Rejected request returned image data", pytrace=False)
    assert provider_calls == [provider]
    assert await _usage(key_b["id"]) == (0, [])
    if action != "delete":
        assert await _usage(key_a["id"]) == (35, ["finalized"])

    _assert_image(await generate(key_b), stream=stream, frame=2)
    assert provider_calls == [provider, provider]
    assert await _usage(key_b["id"]) == (35, ["finalized"])
