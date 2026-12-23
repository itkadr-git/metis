from __future__ import annotations

import base64
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.core.openai.models import CompactResponsePayload
from app.modules.proxy import service as proxy_module
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth, stub_source_upstreams
from tests.integration.test_http_bridge_inline_images import (
    _THREAD_KEY,
    _VALID_PNG_DATA_URL,
    _body,
    _collect_input_image_urls,
    _image_turn,
    _text_turn,
)
from tests.integration.test_http_responses_bridge import (
    _assert_created_text_delta_completed,
    _cleanup_http_bridge_sessions,  # noqa: F401
    _collect_sse_events,
    _make_auth_json,
    _PromotionUpstreamWebSocket,
)
from tests.integration.test_http_responses_bridge import promotion_transport as promotion_transport
from tests.integration.test_model_source_dispatch import (
    _USAGE,
    _completed,
    _create_unlimited_key,
    _created,
    _reservations,
    _sse_handler,
    _StubState,
)

pytestmark = pytest.mark.integration
_ROUTES = ["/v1/responses", "/backend-api/codex/responses"]


def _gif(data: bytes) -> str:
    return "data:image/gif;base64," + base64.b64encode(data).decode("ascii")


_BROKEN = _gif(b"GIF89a\x03\x00\x02\x00\x00\x00\x00\xffbroken-block;")


@pytest.fixture
def animation() -> str:
    with Image.new("RGBA", (3, 2), "red") as first, Image.new("RGBA", (3, 2), "blue") as second, BytesIO() as data:
        first.putpixel((0, 0), (0, 0, 0, 0))
        first.save(data, "GIF", save_all=True, append_images=[second], duration=60, loop=0, comment=b"gif-note")
        return _gif(data.getvalue())


def _assert_first_frame(url: str) -> None:
    header, data = url.split(",", 1)
    assert header == "data:image/png;base64"
    with Image.open(BytesIO(base64.b64decode(data, validate=True))) as image:
        image.load()
        assert (image.format, image.mode, image.size) == ("PNG", "RGBA", (3, 2))
        assert image.getpixel((0, 0)) == (0, 0, 0, 0)
        assert image.getpixel((2, 1)) == (255, 0, 0, 255)
        assert not image.info


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [*_ROUTES, "/v1/responses/"])
async def test_gif_later_turn_and_replay_stay_on_bridge(async_client, promotion_transport, path, animation):
    sockets, raw, _ = promotion_transport
    first = _text_turn("first")
    second = _image_turn(animation, _VALID_PNG_DATA_URL)
    for items in ((first,), (first, second), (first, second, _text_turn("continue"))):
        events = await _collect_sse_events(async_client, path, json_body=_body(*items))
        _assert_created_text_delta_completed(events)
    assert not raw
    (upstream,) = sockets
    initial, current, replay = upstream.sent_text
    assert not _collect_input_image_urls(initial)
    png, original = _collect_input_image_urls(current)
    _assert_first_frame(png)
    assert original == _VALID_PNG_DATA_URL
    assert _collect_input_image_urls(replay) == [png, original]
    assert all(json.loads(frame)["prompt_cache_key"] == _THREAD_KEY for frame in upstream.sent_text)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _ROUTES)
@pytest.mark.parametrize("stream", [True, False])
async def test_gif_forced_http_before_dispatch_and_reservation(
    async_client, promotion_transport, path, stream, animation, monkeypatch, caplog
):
    sockets, _, dashboard = promotion_transport
    dashboard.http_downstream_transport_policy = "always_http"
    sent: list[str] = []

    async def stream_response(payload, *args, **kwargs):
        sent.append(json.dumps(payload.to_payload()))
        yield 'data: {"type":"response.completed","response":{"id":"resp_gif","status":"completed","output":[]}}\n\n'

    monkeypatch.setattr(proxy_module, "core_stream_responses", stream_response)
    await _enable_api_key_auth(async_client)
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "inline-gif",
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1_000_000}],
        },
    )
    assert created.status_code == 200
    key = created.json()
    headers = {"Authorization": f"Bearer {key['key']}"}
    for bad, code in (
        (_BROKEN, "invalid_image"),
        ("data:image/gif;base64,!bad-gif!", "invalid_image"),
        (_gif(b"GIF89a\xff\xff\xff\xff\x00\x00\x00;"), "payload_too_large"),
    ):
        response = await async_client.post(path, headers=headers, json={**_body(_image_turn(bad)), "stream": stream})
        assert response.status_code == 400
        error = response.json()["error"]
        assert (error["code"], error["type"], error["param"]) == (code, "invalid_request_error", "input")
        assert bad.split(",")[1] not in response.text + caplog.text
    assert not sockets and not sent
    assert not await _reservations(key["id"])
    tool = {
        "type": "function_call_output",
        "call_id": "call_capture",
        "output": [{"type": "input_image", "image_url": animation, "detail": "low"}],
    }
    body = {**_body(_text_turn("look"), tool), "stream": stream}
    response = await async_client.post(path, json=body, headers=headers)
    assert response.status_code == 200
    if stream:
        assert "response.completed" in response.text and "text/event-stream" in response.headers["content-type"]
    else:
        assert response.json()["id"] == "resp_gif"
    assert not sockets
    (frame,) = sent
    (png,) = _collect_input_image_urls(frame)
    _assert_first_frame(png)
    assert json.loads(frame)["input"][-1]["output"][0]["detail"] == "low"
    assert len(await _reservations(key["id"])) == 1


@pytest.mark.parametrize("path", _ROUTES)
def test_gif_ws_reject_then_recover_on_same_socket(app_instance, monkeypatch, path, animation):
    upstream = _PromotionUpstreamWebSocket()
    connects: list[str] = []

    async def connect(headers, access_token, account_id_header, **kwargs):
        connects.append(account_id_header)
        return upstream

    monkeypatch.setattr(proxy_module, "connect_responses_websocket", connect)
    with TestClient(app_instance, base_url="http://localhost", client=("127.0.0.1", 50000)) as client:
        auth = _make_auth_json("acc_gif_ws", "gif-ws@example.com")
        imported = client.post(
            "/api/accounts/import", files={"auth_json": ("auth.json", json.dumps(auth), "application/json")}
        )
        assert imported.status_code == 200
        with client.websocket_connect(f"ws://localhost{path}") as ws:
            ws.send_json({"type": "response.create", **_body(_image_turn(_BROKEN))})
            failure = ws.receive_json()
            assert failure["type"] == "error"
            assert failure["status"] == 400 and failure["error"]["code"] == "invalid_image"
            assert not connects and not upstream.sent_text
            ws.send_json({"type": "response.create", **_body(_image_turn(animation))})
            assert ws.receive_json()["type"] == "response.created"
            assert ws.receive_json()["type"] == "response.output_text.delta"
            assert ws.receive_json()["type"] == "response.completed"
    assert connects == ["acc_gif_ws"]
    (frame,) = upstream.sent_text
    (png,) = _collect_input_image_urls(frame)
    _assert_first_frame(png)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _ROUTES)
async def test_gif_compact_history(async_client, promotion_transport, monkeypatch, path, animation):
    sent: list[str] = []

    async def compact(payload, *args, **kwargs):
        sent.append(json.dumps(payload.to_payload()))
        return CompactResponsePayload.model_validate(
            {"object": "response.compaction", "compaction_summary": {"id": "cmp_gif", "encrypted_content": "ok"}}
        )

    monkeypatch.setattr(proxy_module, "core_compact_responses", compact)
    for url, status in ((_BROKEN, 400), (animation, 200)):
        response = await async_client.post(
            path + "/compact", json={"model": "gpt-5.4", "instructions": "", "input": [_image_turn(url)]}
        )
        assert response.status_code == status
        if status == 400:
            assert response.json()["error"]["code"] == "invalid_image"
    (frame,) = sent
    (png,) = _collect_input_image_urls(frame)
    _assert_first_frame(png)


@pytest.mark.asyncio
async def test_chat_adapter_converts_after_mapping_and_rejects_bad_data(async_client, promotion_transport, animation):
    sockets, raw, _ = promotion_transport
    for url, status in ((_BROKEN, 400), (animation, 200)):
        part = {"type": "image_url", "image_url": {"url": url, "detail": "low"}}
        response = await async_client.post(
            "/v1/chat/completions",
            headers={"session_id": _THREAD_KEY},
            json={"model": "gpt-5.4", "messages": [{"role": "user", "content": [part]}], "stream": True},
        )
        assert response.status_code == status
        if status == 400:
            assert response.json()["error"]["code"] == "invalid_image"
            assert not raw and not sockets
    assert not raw and "[DONE]" in response.text
    (upstream,) = sockets
    (frame,) = upstream.sent_text
    (png,) = _collect_input_image_urls(frame)
    _assert_first_frame(png)


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", [{"file_id": "file_img"}, {"image_url": "sediment://file_img"}])
async def test_gif_does_not_remove_file_restrictions(async_client, promotion_transport, animation, reference):
    sockets, raw, _ = promotion_transport
    turn = _image_turn(animation)
    turn["content"].append({"type": "input_image", **reference})
    response = await async_client.post("/v1/responses", json=_body(turn))
    assert response.status_code == 400 and response.json()["error"]["code"] == "unsupported_input_image_format"
    assert not raw and not sockets


@pytest.mark.asyncio
async def test_selected_model_source_gets_original_data(async_client, animation):
    await _enable_api_key_auth(async_client)
    state = _StubState()
    model = "external-image-source"
    async with stub_source_upstreams() as start:
        endpoint = await start(_sse_handler(state, before_hold=[_created(), _completed(_USAGE)]))
        source = await _create_model_source(
            async_client, name=model, model=model, base_url=endpoint, supports_responses=True
        )
        key, _ = await _create_unlimited_key(async_client, source, name="gif-source")
        response = await async_client.post(
            "/v1/responses",
            headers={"Authorization": f"Bearer {key}"},
            json={**_body(_image_turn(animation)), "model": model},
        )
        assert response.status_code == 200 and "response.completed" in response.text
    (request,) = state.requests
    assert _collect_input_image_urls(json.dumps(request)) == [animation]


def _label_png(label: str) -> str:
    with Image.new("RGB", (80, 48), "white") as image, BytesIO() as data:
        ImageDraw.Draw(image).text((5, 5), label, fill="black", font_size=32)
        image.save(data, "PNG")
        return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii")


@pytest.mark.asyncio
async def test_png_history_then_replacement_keeps_exact_pixels(async_client, promotion_transport):
    sockets, raw, _ = promotion_transport
    r7, p4 = _label_png("R7"), _label_png("P4")
    assert r7 != p4
    question = _text_turn("What did the image say?")
    first = _image_turn(r7)
    for items in ((first,), (first, question), (first, question, _image_turn(p4))):
        events = await _collect_sse_events(async_client, "/v1/responses", json_body=_body(*items))
        _assert_created_text_delta_completed(events)
    assert not raw
    (upstream,) = sockets
    assert [_collect_input_image_urls(frame) for frame in upstream.sent_text] == [[r7], [r7], [r7, p4]]
    assert all(not json.loads(frame).get("tools") for frame in upstream.sent_text)
