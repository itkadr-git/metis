from __future__ import annotations

import base64
import json
from io import BytesIO
from unittest.mock import patch

import pytest
from httpx import AsyncClient, Response
from PIL import Image

import app.modules.proxy.service as proxy_module
from app.core.config.settings import Settings
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.api import CodexControlResponse
from app.modules.request_logs.repository import RequestLogsRepository
from tests.integration.test_proxy_images import _enable_api_key_auth, _import_account, _sse

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

MODEL = "gpt-image-2"
SIZE = (1024, 1024)
RESULT_COLOR = (31, 92, 161, 255)
CORNER_COLOR = (220, 60, 10, 255)
USAGE = {"input_tokens": 9, "output_tokens": 22}


def _png(color: tuple[int, int, int, int], corner: tuple[int, int, int, int]) -> bytes:
    with Image.new("RGBA", SIZE, color) as image, BytesIO() as buffer:
        image.putpixel((0, 0), corner)
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def _assert_result_png(response: Response) -> None:
    assert response.status_code == 200, response.text
    (item,) = response.json()["data"]
    with Image.open(BytesIO(base64.b64decode(item["b64_json"], validate=True))) as image:
        image.load()
        assert (image.format, image.size) == ("PNG", SIZE)
        assert image.getpixel((0, 0)) == CORNER_COLOR
        assert image.getpixel((1023, 1023)) == RESULT_COLOR


@pytest.fixture
def image_provider(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, dict, object]] = []
    result = base64.b64encode(_png(RESULT_COLOR, CORNER_COLOR)).decode("ascii")

    async def responses(payload, headers, access_token, account_id, **kwargs):
        (tool,) = payload.tools
        calls.append(("responses", tool, payload.input))
        yield _sse(
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {"type": "image_generation_call", "id": "ig_png", "status": "completed", "result": result},
            }
        )
        yield _sse(
            {
                "type": "response.completed",
                "response": {"id": "resp_png", "status": "completed", "tool_usage": {"image_gen": USAGE}},
            }
        )

    async def native(path, *, payload, **kwargs):
        calls.append(("native", json.loads(payload), path))
        body = {"created": 1, "data": [{"b64_json": result}], "usage": USAGE}
        return CodexControlResponse(200, json.dumps(body).encode(), {})

    async def fresh(self, account, **kwargs):
        return account

    settings = Settings(http_responses_session_bridge_enabled=False)
    monkeypatch.setattr(proxy_module, "get_settings", lambda: settings)
    monkeypatch.setattr(proxy_module, "core_stream_responses", responses)
    monkeypatch.setattr(proxy_module, "core_codex_control_request", native)
    monkeypatch.setattr(proxy_module.ProxyService, "_ensure_fresh_with_budget", fresh)
    return calls


async def _post_image(client: AsyncClient, route: str, **kwargs) -> Response:
    await _enable_api_key_auth(client)
    owner = await _import_account(client, "acc_image_png", "image-png@example.com")
    created = await client.post(
        "/api/api-keys/",
        json={
            "name": "image-png",
            "assignedAccountIds": [owner],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    with patch.object(
        ApiKeysService,
        "finalize_usage_reservation",
        autospec=True,
        side_effect=ApiKeysService.finalize_usage_reservation,
    ) as finalize:
        response = await client.post(route, headers={"Authorization": f"Bearer {key['key']}"}, **kwargs)
        _assert_result_png(response)
        finalize.assert_awaited_once()
    async with SessionLocal() as db:
        (limit,) = await ApiKeysRepository(db).get_limits_by_key(key["id"])
        assert limit.current_value == sum(USAGE.values())
    return response


@pytest.mark.parametrize(
    ("route", "transport"),
    [("/v1/images/generations", "responses"), ("/backend-api/codex/images/generations", "native")],
    ids=["compatible", "native"],
)
async def test_i02_generation_returns_png_once(async_client: AsyncClient, image_provider, route: str, transport: str):
    await _post_image(
        async_client,
        route,
        json={"model": MODEL, "prompt": "a blue square", "n": 1, "size": "1024x1024", "output_format": "png"},
    )
    ((actual_transport, request, target),) = image_provider
    assert actual_transport == transport
    assert request["model"] == MODEL
    assert request["output_format"] == "png"
    if transport == "native":
        assert target == "images/generations"
    else:
        assert request["type"] == "image_generation"


@pytest.mark.parametrize("fail_insert", [False, True])
async def test_image_log_persistence_does_not_replay_or_rewrite_other_rows(
    async_client, app_instance, image_provider, fail_insert, caplog
):
    async with SessionLocal() as db:
        await RequestLogsRepository(db).add_log(
            account_id=None,
            request_id="resp_png",
            model="gpt-5.1",
            status="success",
            input_tokens=42,
            output_tokens=1,
            latency_ms=10,
            error_code=None,
        )
    service = get_proxy_service_for_app(app_instance)
    original_add = RequestLogsRepository.add_log
    attempts = []

    async def insert(repo, **kwargs):
        attempts.append(kwargs["model"])
        if fail_insert:
            raise RuntimeError("synthetic insert failure")
        return await original_add(repo, **kwargs)

    with patch.object(RequestLogsRepository, "add_log", new=insert):
        await _post_image(async_client, "/v1/images/generations", json={"model": MODEL, "prompt": "one image"})
        assert await service.drain_persistence_tasks(timeout_seconds=5)
    assert len(image_provider) == 1
    assert attempts == [MODEL]
    assert ("Failed to persist request log" in caplog.text) is fail_insert
    logs = await async_client.get("/api/request-logs")
    assert logs.status_code == 200
    models = sorted(item["model"] for item in logs.json()["requests"] if item["requestId"] == "resp_png")
    assert models == (["gpt-5.1"] if fail_insert else ["gpt-5.1", MODEL])
    (owner,) = service._load_balancer._runtime
    assert await service._load_balancer.account_pressure_snapshot(owner) == (0, 0, 0.0)


async def test_i04_masked_edit_returns_png_once(async_client: AsyncClient, image_provider):
    original = _png((255, 255, 255, 255), CORNER_COLOR)
    mask = _png((0, 0, 0, 0), (0, 0, 0, 255))
    await _post_image(
        async_client,
        "/v1/images/edits",
        data={"model": MODEL, "prompt": "paint it blue", "size": "1024x1024", "output_format": "png"},
        files={"image": ("source.png", original, "image/png"), "mask": ("mask.png", mask, "image/png")},
    )
    ((transport, tool, messages),) = image_provider
    assert transport == "responses"
    assert (tool["model"], tool["action"]) == (MODEL, "edit")
    (message,) = messages
    assert message["content"] == [
        {"type": "input_text", "text": "paint it blue"},
        {"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(original).decode("ascii")},
    ]
    assert tool["input_image_mask"] == {"image_url": "data:image/png;base64," + base64.b64encode(mask).decode("ascii")}
