from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from aiohttp import web
from sqlalchemy import delete, select, update

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.model_registry import get_model_registry
from app.db.models import (
    ApiKeyLimit,
    ApiKeyModelSourceAssignment,
    ApiKeyUsageReservation,
    LimitType,
    ModelSourceModel,
    RequestLog,
)
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeysService
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.catalog import list_gemini_catalog_models
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GeminiMapping, GeminiModel
from app.modules.model_sources.gemini_pricing import GeminiImageRates
from app.modules.model_sources.gemini_vision import GeminiVisionIndex
from app.modules.proxy import api as proxy_api
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_image_output import _check, _inline, _sample, _send
from tests.integration.test_gemini_image_output import configured as configured
from tests.integration.test_gemini_project_cache import projects as projects
from tests.integration.test_gemini_project_source import _ALIAS, _KEY, _key
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _ACCOUNT, _METADATA, _NAME, _NATIVE, _PROJECT, _USAGE, _code
from tests.integration.test_gemini_transport import case as case
from tests.integration.test_gemini_vision_check import _answer, _image
from tests.integration.test_gemini_vision_check import _check as _read_check
from tests.integration.test_gemini_vision_check import _send as _read
from tests.integration.test_gemini_vision_check import label as label
from tests.simulation.virtual_time import VirtualClock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("model_filter", [None, _NAME])
async def test_current_dollar_limit_overrides_previous_image_proof(
    case, project, configured, session_factory, monkeypatch, model_filter
):
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        return web.json_response(_event(_inline(_sample())) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project) == "verified"
        await _limit(session_factory, LimitType.COST_USD)
        async with session_factory() as session:
            await session.execute(update(ApiKeyLimit).values(model_filter=_NATIVE))
            await session.commit()
        assert (await project.discover(_KEY))[0].image_generation == "verified"
        async with session_factory() as session:
            await session.execute(update(ApiKeyLimit).values(model_filter=model_filter))
            await session.commit()
        (entry,) = await project.discover(_KEY)
        async with session_factory() as session:
            assert await session.scalar(select(ApiKeyUsageReservation.status)) is None
            assert list(await session.scalars(select(RequestLog.request_kind))) == ["warmup"]
        with pytest.raises(ModelSourceForwardingError) as error:
            async with _send(case, project):
                pytest.fail("missing image rates")
        assert _code(error.value) == "pricing_unavailable"
        assert calls == ["GET", "POST"]
        assert entry.image_generation == entry.image_edit == "pricing_unavailable"
        assert entry.responses == "available"
        assert "тарифы" in entry.unavailable_reason("image_generation")
        assert entry.unavailable_reason("responses") is None
        (model,) = await list_gemini_catalog_models(project, _KEY)
        assert model.raw["supports_image_generation"] is False


@pytest.mark.parametrize("bad", ["input", "output", "cache"])
async def test_image_price_never_substitutes_for_text_or_reading(project, session_factory, bad):
    model = GeminiModel(_NAME, vision=True, image_generation=True)
    mapping = GeminiMapping(model, _NATIVE, GeminiImageRates(1, 2, 3))
    await _key(session_factory, await project.configure((mapping,)))
    await _limit(session_factory, LimitType.COST_USD)
    async with session_factory() as session:
        row = await session.scalar(select(ModelSourceModel))
        assert row is not None
        row.input_per_1m = None if bad == "input" else 0
        row.output_per_1m = None if bad == "output" else 0
        row.cached_input_per_1m = -1 if bad == "cache" else None
        await session.commit()
    (entry,) = await project.discover(_KEY)
    assert entry.responses == entry.image_input == "pricing_unavailable"
    assert entry.image_generation == "check_required"
    assert "токены" in entry.unavailable_reason("image_input")
    assert "проверку" in entry.unavailable_reason("image_generation")
    assert "не включена" in entry.unavailable_reason("image_edit")
    assert "промежуточных" in entry.unavailable_reason("partial_images")
    assert await list_gemini_catalog_models(project, _KEY) == []
    async with session_factory() as session:
        await session.execute(
            update(ModelSourceModel).values(input_per_1m=0, output_per_1m=0, cached_input_per_1m=None)
        )
        await session.commit()
    (allowed,) = await list_gemini_catalog_models(project, _KEY)
    assert allowed.slug == _NAME and allowed.input_modalities == ("text",)
    assert not allowed.supports_parallel_tool_calls
    async with session_factory() as session:
        assert await session.scalar(select(RequestLog.id)) is None
        assert await session.scalar(select(ApiKeyUsageReservation.status)) is None


@pytest.mark.parametrize("operation", ["generation", "edit"])
async def test_pending_probe_does_not_authorize_another_action(
    case, project, configured, session_factory, monkeypatch, operation
):
    started, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        started.set()
        await resume.wait()
        return web.json_response(_event(_inline(_sample("blue" if operation == "edit" else "red"))) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        async with asyncio.TaskGroup() as group:
            task = group.create_task(_check(case, project, operation))
            try:
                await asyncio.wait_for(started.wait(), 5)
                (entry,) = await project.discover(_KEY)
                action = "image_edit" if operation == "edit" else "image_generation"
                assert "идёт" in entry.unavailable_reason(action)
                assert "отключено" in entry.unavailable_reason("image_input")
                assert {entry.image_generation, entry.image_edit} == {"checking", "check_required"}
                (pending,) = await list_gemini_catalog_models(project, _KEY)
                assert not pending.raw["supports_image_generation"] and not pending.raw["supports_image_edit"]
            finally:
                resume.set()
        assert task.result() == "verified"
        (verified,) = await project.discover(_KEY)
        assert verified.unavailable_reason(action) is None
        (ready,) = await list_gemini_catalog_models(project, _KEY)
        assert ready.raw["supports_image_generation"] is (operation == "generation")
        assert ready.raw["supports_image_edit"] is (operation == "edit")
        assert ready.input_modalities == ("text",)
        assert calls == ["GET", "POST"]


async def test_client_discovery_keeps_project_and_key_separate(case, projects, session_factory, monkeypatch, label):
    (first, second), (sid, _) = projects
    timer = VirtualClock()
    first = replace(first, vision=GeminiVisionIndex(clock=timer, ttl_seconds=30))
    second = replace(second, vision=first.vision)

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        return _answer(label, False)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _read_check(case, first) == "verified"
    assert (await list_gemini_catalog_models(first, _KEY))[0].input_modalities == ("text", "image")
    assert (await list_gemini_catalog_models(second, _KEY))[0].input_modalities == ("text",)
    assert await list_gemini_catalog_models(first, "missing-key") == []
    timer.advance(30)
    assert (await list_gemini_catalog_models(first, _KEY))[0].input_modalities == ("text",)
    async with session_factory() as session:
        await session.execute(delete(ApiKeyModelSourceAssignment).where(ApiKeyModelSourceAssignment.source_id == sid))
        await session.commit()
    assert await list_gemini_catalog_models(first, _KEY) == []
    assert (await list_gemini_catalog_models(second, _KEY))[0].slug == _NAME


async def test_rotation_requires_fresh_read_generation_and_edit_checks(
    case, project, session_factory, monkeypatch, label
):
    model = GeminiModel(_NAME, vision=True, image_generation=True, image_edit=True)
    await _key(session_factory, await project.configure((GeminiMapping(model, _NATIVE),)))
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        body = await request.json()
        if "responseModalities" not in body["generationConfig"]:
            return _answer(label, False)
        edit = len(body["contents"][0]["parts"]) == 2
        return web.json_response(_event(_inline(_sample("blue" if edit else "red"))) | _USAGE)

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _read_check(case, project) == "verified"
        for operation in ("generation", "edit"):
            assert await _check(case, project, operation) == "verified"
        (before,) = await project.discover(_KEY)
        assert before.image_input == before.image_generation == before.image_edit == "verified"
        async with session_factory() as session:
            await ApiKeysService(ApiKeysRepository(session)).regenerate_key(_KEY)
        (after,) = await project.discover(_KEY)
        assert after.image_input == after.image_generation == after.image_edit == "check_required"
        with pytest.raises(ClientPayloadError) as pending:
            await _read(case, project, _image())
        assert pending.value.code == "gemini_vision_check_required"
        for original in (None, "data:image/png;base64," + _sample()):
            with pytest.raises(ClientPayloadError) as blocked:
                async with _send(case, project, original=original):
                    pytest.fail("reused a previous credential's image check")
            assert blocked.value.code == "gemini_image_check_required"
        assert calls == ["GET", "POST"] * 3
        assert await _read_check(case, project) == "verified"
        (fresh,) = await project.discover(_KEY)
        assert fresh.vision and fresh.image_generation == fresh.image_edit == "check_required"


@pytest.mark.parametrize("streaming", [False, True])
async def test_checked_project_through_existing_catalog_serializers(
    case, project, session_factory, async_client, monkeypatch, label, streaming
):
    mapping = GeminiMapping(
        GeminiModel(_NAME, streaming=streaming, tools=True, vision=True, image_generation=True, image_edit=True),
        _NATIVE,
        GeminiImageRates(2, 3, 10),
    )
    sid = await project.configure((mapping,))
    await _key(session_factory, sid)
    async with session_factory() as session:
        await session.execute(
            update(ModelSourceModel).values(display_name="private-name", context_window=32768, max_output_tokens=4096)
        )
        await session.commit()
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        if len(calls) == 2:
            return _answer(label, streaming)
        return web.json_response(_event(_inline(_sample())) | _USAGE)

    async def sources(api_key, *, require_responses=False):
        return await list_gemini_catalog_models(project, _KEY)

    async def overrides():
        return {_NAME: 65536}

    # Only this fixture injects the selected project into the HTTP catalog.
    registry = get_model_registry()
    monkeypatch.setattr(registry, "get_models_with_fallback", lambda: {})
    monkeypatch.setattr(registry, "get_models_for_metadata", lambda: {})
    monkeypatch.setattr(proxy_api, "_list_enabled_source_catalog_models", sources)
    monkeypatch.setattr(proxy_api, "_effective_context_window_overrides", overrides)
    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        before = (await async_client.get("/v1/models")).json()["data"][0]
        assert before["modalities"]["input"] == ["text"] and not before["supports_image_in"]
        assert not before["capabilities"]["supports_image_generation"]
        assert not calls
        assert await _read_check(case, project, stream=streaming) == "verified"
        assert await _check(case, project) == "verified"
        detail = await async_client.get(f"/v1/models/{_NAME}?client_version=1")
        assert detail.status_code == 200
        item = detail.json()
        assert item["id"] == item["display_name"] == _NAME
        assert item["protocol"] == "response" and item["api_types"] == ["responses"]
        assert item["limit"]["context"] == item["context_length"] == item["metadata"]["input_context_window"] == 65536
        assert item["max_output_tokens"] == 4096
        assert item["supports_tool_use"] and item["supports_image_in"] and item["supportsVision"]
        assert item["modalities"] == {"input": ["text", "image"], "output": ["text"]}
        caps = item["capabilities"]
        assert caps["supports_streaming"] is streaming
        assert (
            caps["supports_image_generation"]
            and not caps["supports_image_edit"]
            and not caps["supports_partial_images"]
        )
        assert caps["output_modalities"] == ["text"]
        for path in ("/v1/models", "/v1/models/", "/v1/models?client_version=1", "/backend-api/codex/models"):
            response = await async_client.get(path)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "private, no-cache"
            assert "authorization" in response.headers["vary"].lower()
            for private in (
                sid,
                _KEY,
                _ACCOUNT,
                _PROJECT,
                _NATIVE,
                "private-name",
                "upstream_model",
                "image_rates",
                "per_1m",
            ):
                assert private not in response.text
            body = response.json()
            if path in ("/v1/models", "/v1/models/"):
                assert body == {"object": "list", "data": [item]}
            elif streaming:
                (native,) = body["models"]
                assert native["slug"] == _NAME and native["context_window"] == native["max_context_window"] == 65536
                assert native["supports_parallel_tool_calls"] and native["input_modalities"] == ["text", "image"]
                assert native["experimental_supported_tools"] == [] and native["prefer_websockets"] is False
                for flag in ("supports_image_generation", "supports_image_edit", "supports_partial_images"):
                    assert native[flag] == caps[flag]
                (alias,) = body["data"]
                assert alias["capabilities"] == caps and alias["protocol"] == "response"
            else:
                assert body["models"] == body["data"] == []
        async with session_factory() as session:
            await session.execute(delete(ApiKeyModelSourceAssignment))
            await session.commit()
        assert (await async_client.get("/v1/models")).json()["data"] == []
        assert (await async_client.get(f"/v1/models/{_NAME}")).status_code == 404
        assert (await async_client.get("/backend-api/codex/models")).json()["models"] == []
    assert calls == ["GET", "POST", "GET", "POST"]


@pytest.mark.parametrize("context,output", [(0, None), (-1, 200), (128000, 0), (None, -10)])
async def test_invalid_budget_cannot_break_an_entire_client_list(project, session_factory, context, output):
    await _key(session_factory, await project.configure((_ALIAS,)))
    async with session_factory() as session:
        await session.execute(update(ModelSourceModel).values(context_window=context, max_output_tokens=output))
        await session.commit()
    assert await list_gemini_catalog_models(project, _KEY) == []
