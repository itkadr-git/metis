from __future__ import annotations

import asyncio
import json
from base64 import b64decode, b64encode
from io import BytesIO

import pytest
from aiohttp import web
from PIL import Image, ImageDraw
from sqlalchemy import select, update

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.images import V1ImageResponse, V1ImageUsage
from app.core.types import JsonObject, JsonValue
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import ApiKeyLimit, ApiKeyUsageReservation, LimitType, ModelSourceModel, RequestLog
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GeminiMapping, GeminiModel
from app.modules.proxy import gemini_input
from app.modules.proxy.gemini_output import GeminiImageRequest, check_gemini_image, open_gemini_image
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key, _open, _request
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _METADATA, _NAME, _NATIVE, _PROJECT, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.integration.test_gemini_vision_check import _downstream
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _sample(color="red", fmt="PNG"):
    with Image.new("RGB", (256, 256), "white") as image, BytesIO() as data:
        ImageDraw.Draw(image).rectangle((64, 64, 191, 191), fill=color)
        image.save(data, format=fmt)
        return b64encode(data.getvalue()).decode("ascii")


def _inline(encoded):
    return {"inlineData": {"mimeType": "image/png", "data": encoded}}


async def test_image_choice_is_pending_not_advertised_until_checked(project, session_factory):
    await _key(session_factory, await project.configure((_ALIAS,)))
    async with session_factory() as session:
        flags = {"upstream_model": _NATIVE, "image_generation": True}
        await session.execute(update(ModelSourceModel).values(raw_metadata_json=json.dumps(flags)))
        await session.commit()
    (entry,) = await project.discover(_KEY)
    assert entry.image_generation == "check_required"
    assert entry.image_edit == entry.partial_images == "unsupported"
    assert not entry.vision


async def test_text_exchange_rejects_unsolicited_raster(case, project, session_factory, monkeypatch):
    await _key(session_factory, await project.configure((_ALIAS,)))
    data = _sample()

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        return web.json_response(_event(_inline(data)) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with _open(case, project, _request(False)) as exchange:
            frames = b"".join([f async for f in exchange.frames])
            assert data.encode() not in frames and b"response.failed" in frames
            with pytest.raises(ModelSourceForwardingError) as err:
                exchange.projector.completion()
            assert _code(err.value) == "model_source_response_invalid"


@pytest.fixture
async def configured(project, session_factory):
    model = GeminiModel(_NAME, image_generation=True, image_edit=True)
    sid = await project.configure((GeminiMapping(model, _NATIVE),))
    await _key(session_factory, sid)
    async with session_factory() as session:
        await session.execute(update(ModelSourceModel).values(input_per_1m=2, output_per_1m=5))
        await session.commit()
    yield sid
    assert get_source_bulkhead().in_flight(sid) == 0


def _options(case):
    return dict(downstream=_downstream(), api_key_id=_KEY, pool=case.pool, route=None, allow_direct_egress=True)


async def _check(case, project, operation="generation", stream=False):
    return await check_gemini_image(project, _NAME, operation, stream=stream, **_options(case))


def _send(case, project, *, stream=False, original=None):
    operation = "edit" if original is not None else "generation"
    image = GeminiImageRequest(_NAME, operation, "private-prompt", original, stream)
    return open_gemini_image(project, image, session_id="ordinary-session", **_options(case))


async def _response(request, image, *, stream, thought=None):
    parts: list[JsonValue] = []
    if thought:
        parts.append(_inline(thought) | {"thought": True})
    parts.extend([{"text": "private-description"}, _inline(image) | {"thoughtSignature": "private-signature"}])
    if not stream:
        return web.json_response(_event(*parts) | _USAGE)
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)
    events: list[JsonObject] = [
        {"candidates": [{"content": {"role": "model", "parts": parts}}]},
        {"candidates": [{"finishReason": "STOP"}]},
        _USAGE,
    ]
    for event in events:
        frame = format_sse_event(event).encode()
        for chunk in (frame[:3], frame[3:-1], frame[-1:]):
            await response.write(chunk)
    await response.write_eof()
    return response


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_separate_probes_and_roundtrip(
    case, project, configured, session_factory, monkeypatch, caplog, stream, fmt
):
    await _limit(session_factory)
    red, blue, private = _sample("red", fmt), _sample("blue", fmt), _sample("black")
    calls = []
    original = f"data:image/{fmt.lower()};base64,{red}"

    async def provider(request):
        assert request.headers["x-goog-user-project"] == _PROJECT
        if request.method == "GET":
            return web.json_response(_METADATA)
        body = await request.json()
        assert body["generationConfig"] == {"responseModalities": ["IMAGE"]}
        assert body.keys() == {"generationConfig", "contents"} and len(body["contents"]) == 1
        parts = body["contents"][0]["parts"]
        edit = len(parts) == 2
        ordinary = parts[0]["text"] == "private-prompt"
        calls.append((edit, ordinary))
        if edit:
            blob = parts[1]["inlineData"]
            with Image.open(BytesIO(b64decode(blob["data"], validate=True))) as im:
                center = im.getpixel((im.width // 2, im.height // 2))
                assert isinstance(center, tuple) and center[0] > 220
            if ordinary:
                assert blob == {"mimeType": "image/" + fmt.lower(), "data": red}
        assert request.path.endswith(":streamGenerateContent" if stream else ":generateContent")
        return await _response(request, blue if edit else red, stream=stream, thought=private)

    async def deliver(edit):
        async with _send(case, project, stream=stream, original=original if edit else None) as result:
            if stream:
                frames = [frame async for frame in result]
                assert len(frames) == 2 and frames[-1] == "data: [DONE]\n\n"
                assert all(x not in frames[0] for x in (private, "private-", _PROJECT, _NATIVE, "thought"))
                event = parse_sse_data_json(frames[0])
                assert event is not None and event["type"] == (
                    "image_edit.completed" if edit else "image_generation.completed"
                )
                assert event["size"] == "256x256" and event["output_format"] == fmt.lower()
                usage = V1ImageUsage.model_validate(event["usage"])
                assert usage.total_tokens == 25 and usage.cached_tokens == 9
                assert isinstance(event["b64_json"], str)
                return event["b64_json"]
            assert isinstance(result, V1ImageResponse) and result.output_format == fmt.lower()
            assert result.usage is not None and result.usage.total_tokens == 25 and result.usage.cached_tokens == 9
            assert len(result.data) == 1 and result.data[0].revised_prompt is None
            return result.data[0].b64_json

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        for edit in (False, True):
            with pytest.raises(ClientPayloadError) as waiting:
                await deliver(edit)
            assert waiting.value.code == "gemini_image_check_required"
            assert await _check(case, project, "edit" if edit else "generation", stream) == "verified"
            (entry,) = await project.discover(_KEY)
            assert entry.image_generation == "verified" and entry.image_edit == (
                "verified" if edit else "check_required"
            )
            assert not entry.vision and entry.partial_images == "unsupported"
            data = await deliver(edit)
            assert data == (blue if edit else red)
            with Image.open(BytesIO(b64decode(data, validate=True))) as file:
                file.load()
                assert file.size == (256, 256) and file.format == fmt
                color = file.getpixel((128, 128))
                corner = file.getpixel((0, 0))
                assert isinstance(color, tuple) and color[2 if edit else 0] > 220
                assert isinstance(corner, tuple) and min(corner) > 220
    assert calls == [(False, False), (False, True), (True, False), (True, True)]
    assert all(x not in caplog.text for x in (red, blue, private, "private-prompt", "private-signature"))
    async with session_factory() as session:
        logs = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert [r.request_kind for r in logs] == ["warmup", "normal"] * 2
        assert all(r.status == "success" and r.cached_input_tokens == 9 and r.cost_usd is None for r in logs)
        reservations = list(await session.scalars(select(ApiKeyUsageReservation)))
        assert len(reservations) == 4 and all(
            r.status == "finalized" and r.cost_microdollars is None for r in reservations
        )
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 100
    await case.assert_free()


@pytest.mark.parametrize(
    "outcome",
    ["late", "truncated", "corrupt", "multiple", "thought_only", "blocked", "missing_usage", "revoked", "settlement"],
)
async def test_no_premature_delivery_or_retry(case, project, configured, session_factory, monkeypatch, outcome):
    await _limit(session_factory)
    calls = []
    data = _sample()
    original = ApiKeysService.finalize_usage_reservation

    async def settle(self, reservation_id, **kwargs):
        if len(calls) == 2 and outcome == "settlement":
            raise RuntimeError("private-settlement")
        result = await original(self, reservation_id, **kwargs)
        if len(calls) == 2 and outcome == "revoked":
            async with session_factory() as session:
                await session.execute(update(ModelSourceModel).values(is_enabled=False))
                await session.commit()
        return result

    monkeypatch.setattr(ApiKeysService, "finalize_usage_reservation", settle)

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        calls.append(request.method)
        if len(calls) == 1:
            return await _response(request, data, stream=False)
        part = _inline(data)
        if outcome == "corrupt":
            part = _inline(b64encode(b64decode(data)[:-8]).decode())
        if outcome == "thought_only":
            part["thought"] = True
        event = _event(part, part) if outcome == "multiple" else _event(part)
        if outcome == "truncated":
            del event["candidates"][0]["finishReason"]
        elif outcome == "blocked":
            event["candidates"][0]["finishReason"] = "IMAGE_SAFETY"
        events = [event]
        if outcome != "missing_usage":
            events.append(_USAGE)
        if outcome == "late":
            events.append({"error": {"code": 429, "message": "private-error"}})
        return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project) == "verified"
        async with _send(case, project, stream=True) as result:
            frames = [frame async for frame in result]
            assert len(frames) == 2 and frames[1] == "data: [DONE]\n\n"
            assert all(x not in frames[0] for x in (data[:32], "b64_json", "private-", ".completed"))
            event = parse_sse_data_json(frames[0])
            assert event is not None and event["type"] == "error"
            if outcome == "late":
                detail = event["error"]
                assert isinstance(detail, dict) and detail["code"] == "gemini_rate_limited"
                assert not case.pool.project_cooldown_remaining(_PROJECT, _NATIVE)
        if outcome == "late":
            assert case.pool.project_cooldown_remaining(_PROJECT, _NATIVE).total_seconds() > 0
            with pytest.raises(ModelSourceForwardingError) as paused:
                async with _send(case, project):
                    pytest.fail("paused operation was dispatched")
            assert _code(paused.value) == "gemini_project_cooldown"
    assert calls == ["POST"] * 2
    charged = outcome in ("corrupt", "multiple", "thought_only", "revoked")
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == (50 if charged else 25)
        assert sorted(await session.scalars(select(ApiKeyUsageReservation.status))) == [
            "finalized",
            "finalized" if charged else "released",
        ]
        log = await session.scalar(select(RequestLog).where(RequestLog.request_kind == "normal"))
        assert log.status == "error" and log.cost_usd is None
    await case.assert_free()


@pytest.mark.parametrize("operation", ["generation", "edit"])
async def test_wrong_pixels_do_not_unlock_output(case, project, configured, session_factory, monkeypatch, operation):
    await _limit(session_factory)

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        return await _response(request, _sample("red" if operation == "edit" else "blue"), stream=False)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project, operation) == "mismatch"
        (entry,) = await project.discover(_KEY)
        assert entry.image_generation == entry.image_edit == "check_required"
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 25


async def test_no_text_pricing_on_dollar_limited_images(case, project, configured, session_factory, monkeypatch):
    await _limit(session_factory, LimitType.COST_USD)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected HTTP")

    monkeypatch.setattr(transport.aiohttp, "ClientSession", forbidden)
    with pytest.raises(ModelSourceForwardingError) as error:
        await _check(case, project)
    assert _code(error.value) == "pricing_unavailable"
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 0
        assert await session.scalar(select(ApiKeyUsageReservation.status)) == "released"


async def test_cancel_during_raster_inspection_settles_once(case, project, configured, session_factory, monkeypatch):
    await _limit(session_factory)
    started = asyncio.Event()

    async def inspect(_):
        started.set()
        await asyncio.Event().wait()

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        return await _response(request, _sample(), stream=False)

    monkeypatch.setattr(gemini_input, "inspect_gemini_raster", inspect)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with asyncio.TaskGroup() as group:
            task = group.create_task(_check(case, project))
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
        assert task.cancelled()
    assert (await project.discover(_KEY))[0].image_generation == "check_required"
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 25
        assert list(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized"]
    await case.assert_free()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n": 2},
        {"mask": "private-mask"},
        {"partial_images": 1},
        {"operation": "edit"},
        {"image": "https://example.invalid"},
        {"operation": "edit", "image": "https://example.invalid"},
    ],
)
async def test_unsupported_image_options_are_local(kwargs):
    with pytest.raises(ClientPayloadError) as caught:
        GeminiImageRequest(**({"model": _NAME, "operation": "generation", "prompt": "test"} | kwargs))
    assert caught.value.code == "gemini_image_unsupported" and "private" not in str(caught.value)
