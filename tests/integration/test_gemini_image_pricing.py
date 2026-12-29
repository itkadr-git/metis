from __future__ import annotations

import json

import pytest
from aiohttp import web
from sqlalchemy import select, update

from app.core.openai.images import V1ImageResponse
from app.core.types import JsonObject, JsonValue
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import (
    ApiKeyLimit,
    ApiKeyUsageReservation,
    ApiKeyUsageReservationItem,
    LimitType,
    ModelSourceModel,
    RequestLog,
)
from app.modules.model_sources import gemini_transport as transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import GeminiMapping, GeminiModel, stored_gemini_mapping
from app.modules.model_sources.gemini_pricing import GeminiImageRates
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_gemini_image_output import _check, _inline, _sample, _send
from tests.integration.test_gemini_image_output import configured as configured
from tests.integration.test_gemini_project_source import _KEY, _key
from tests.integration.test_gemini_project_source import project as project
from tests.integration.test_gemini_settlement import _limit
from tests.integration.test_gemini_transport import _METADATA, _NAME, _NATIVE, _code
from tests.integration.test_gemini_transport import case as case
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_gemini_tools import _event

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_RATES = {"input_per_1m": 0.5, "cached_input_per_1m": 0.1, "text_output_per_1m": 3, "image_output_per_1m": 60}
_USAGE: dict[str, JsonValue] = {
    "promptTokenCount": 21,
    "cachedContentTokenCount": 9,
    "candidatesTokenCount": 1122,
    "thoughtsTokenCount": 5,
    "totalTokenCount": 1148,
    "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1120}, {"modality": "TEXT", "tokenCount": 2}],
}


async def _configure_rates(session_factory, rates):
    metadata = {"upstream_model": _NATIVE, "image_generation": True, "image_edit": True, "image_rates": rates}
    async with session_factory() as session:
        await session.execute(update(ModelSourceModel).values(raw_metadata_json=json.dumps(metadata)))
        await session.commit()


async def test_image_rate_card_reaches_dollar_limited_check(case, project, configured, session_factory, monkeypatch):
    await _configure_rates(session_factory, _RATES)
    await _limit(session_factory, LimitType.COST_USD)
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        return web.json_response(_event(_inline(_sample())) | {"usageMetadata": _USAGE})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project) == "verified"
    assert calls == ["GET", "POST"]
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 67227
        assert await session.scalar(select(ApiKeyUsageReservation.cost_microdollars)) == 67227
        assert await session.scalar(select(RequestLog.cost_usd)) == pytest.approx(0.0672279)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("operation", ["generation", "edit"])
async def test_checked_mapping_prices_admission_and_final_usage(
    case, project, session_factory, monkeypatch, stream, operation
):
    model = GeminiModel(_NAME, image_generation=True, image_edit=True)
    rates = GeminiImageRates(0.5, 3, 60, 0.1)
    source_id = await project.configure((GeminiMapping(model, _NATIVE, rates),))
    await _key(session_factory, source_id)
    assert await project.configure((GeminiMapping(model, _NATIVE, GeminiImageRates(1, 1, 1)),)) == source_id
    async with session_factory() as session:
        row = await session.scalar(select(ModelSourceModel))
        assert row is not None
        saved = stored_gemini_mapping(row)
        assert saved is not None and saved.image_rates == rates
    await _limit(session_factory, LimitType.COST_USD)
    await _limit(session_factory, LimitType.TOTAL_TOKENS)
    edit = operation == "edit"
    image = _sample("blue" if edit else "red")
    original = "data:image/png;base64," + _sample() if edit else None
    reserved = []

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        body = await request.json()
        assert "image_rates" not in body and "image_output_per_1m" not in str(body)
        async with session_factory() as session:
            reservation = await session.scalar(
                select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.status == "reserved")
            )
            assert reservation is not None
            items = list(
                await session.scalars(
                    select(ApiKeyUsageReservationItem).where(
                        ApiKeyUsageReservationItem.reservation_id == reservation.id
                    )
                )
            )
            budgets = {item.limit_type: item.reserved_delta for item in items}
            assert len(budgets) == 2
            inputs = budgets["total_tokens"] - 2048
            assert inputs == 8192 if edit else 0 < inputs < 8192
            assert budgets["cost_usd"] == (inputs + 1) // 2 + 2048 * 60
            reserved.append(budgets["cost_usd"])
        event = _event(_inline(image))
        if not stream:
            return web.json_response(event | {"usageMetadata": _USAGE})
        early: JsonObject = {
            "usageMetadata": {
                "promptTokenCount": 1,
                "candidatesTokenCount": 1,
                "cachedContentTokenCount": 0,
                "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1}],
            }
        }
        events: list[JsonObject] = [early, event, {"usageMetadata": _USAGE}]
        return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project, operation, stream) == "verified"
        assert "rates" not in repr(await project.discover(_KEY))
        async with _send(case, project, stream=stream, original=original) as result:
            if stream:
                frame, done = [chunk async for chunk in result]
                parsed = parse_sse_data_json(frame)
                assert parsed is not None and parsed["b64_json"] == image and done == "data: [DONE]\n\n"
                assert "candidatesTokensDetails" not in frame and "per_1m" not in frame
            else:
                assert isinstance(result, V1ImageResponse) and result.data[0].b64_json == image
                assert result.usage is not None and result.usage.total_tokens == 1148
    assert len(reserved) == 2
    async with session_factory() as session:
        limits = {r.limit_type: r.current_value for r in await session.scalars(select(ApiKeyLimit))}
        assert limits == {LimitType.COST_USD: 134454, LimitType.TOTAL_TOKENS: 2296}
        logs = list(await session.scalars(select(RequestLog).order_by(RequestLog.id)))
        assert [r.request_kind for r in logs] == ["warmup", "normal"]
        for row in logs:
            assert (row.input_tokens, row.output_tokens, row.reasoning_tokens, row.cached_input_tokens) == (
                21,
                1127,
                5,
                9,
            )
            assert row.cost_usd == pytest.approx(0.0672279, abs=1e-12)
        assert list(await session.scalars(select(ApiKeyUsageReservation.cost_microdollars))) == [67227, 67227]


@pytest.mark.parametrize(
    "failure", ["missing_split", "bad_split", "unknown_cache", "early_only", "replaced", "late", "truncated", "corrupt"]
)
async def test_image_pricing_never_reuses_provisional_cost(
    case, project, configured, session_factory, monkeypatch, failure
):
    await _configure_rates(session_factory, _RATES)
    await _limit(session_factory, LimitType.COST_USD)
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            return web.json_response(_METADATA)
        event = _event(_inline("invalid" if failure == "corrupt" else _sample()))
        snapshot = dict(_USAGE)
        if failure in ("missing_split", "replaced"):
            del snapshot["candidatesTokensDetails"]
        if failure == "bad_split":
            snapshot["candidatesTokensDetails"] = [{"modality": "IMAGE", "tokenCount": 1}]
        if failure == "unknown_cache":
            del snapshot["cachedContentTokenCount"]
        events: list[JsonObject] = []
        if failure == "early_only":
            events.append({"usageMetadata": _USAGE})
        elif failure == "truncated":
            del event["candidates"][0]["finishReason"]
        elif failure == "replaced":
            event["usageMetadata"] = _USAGE
        events.append(event)
        if failure != "early_only":
            events.append({"usageMetadata": snapshot})
        if failure == "late":
            events.append({"error": {"code": 429, "message": "private-marker"}})
        return web.Response(text="".join(map(format_sse_event, events)), content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        with pytest.raises(ModelSourceForwardingError) as err:
            await _check(case, project, stream=True)
        expected = {
            "late": "gemini_rate_limited",
            "truncated": "model_source_stream_truncated",
            "corrupt": "model_source_response_invalid",
        }.get(failure, "pricing_unavailable")
        assert _code(err.value) == expected and "private-marker" not in str(err.value)
        assert (await project.discover(_KEY))[0].image_generation == "check_required"
    assert calls == ["GET", "POST"]
    charged = failure == "corrupt"
    async with session_factory() as session:
        (log,) = await session.scalars(select(RequestLog))
        (reservation,) = await session.scalars(select(ApiKeyUsageReservation))
        assert log.status == "error" and log.cost_usd == (pytest.approx(0.0672279) if charged else None)
        assert reservation.status == ("finalized" if charged else "released")
        assert await session.scalar(select(ApiKeyLimit.current_value)) == (67227 if charged else 0)
    await case.assert_free()


@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize("split", [False, True])
async def test_token_only_and_unlimited_preserve_unknown_valuation(
    case, project, configured, session_factory, monkeypatch, limited, split
):
    await _configure_rates(session_factory, _RATES)
    if limited:
        await _limit(session_factory)

    async def provider(request):
        if request.method == "GET":
            return web.json_response(_METADATA)
        usage = dict(_USAGE)
        if not split:
            del usage["candidatesTokensDetails"]
        return web.json_response(_event(_inline(_sample())) | {"usageMetadata": usage})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project) == "verified"
    async with session_factory() as session:
        (log,) = await session.scalars(select(RequestLog))
        assert log.cost_usd == (pytest.approx(0.0672279) if split else None)
        assert log.usage_origin == "provider" and log.input_tokens + log.output_tokens == 1148
        reservation = await session.scalar(select(ApiKeyUsageReservation))
        if limited:
            assert reservation is not None and reservation.status == "finalized"
            assert reservation.cost_microdollars == (67227 if split else None)
            assert await session.scalar(select(ApiKeyLimit.current_value)) == 1148
        else:
            assert reservation is None


async def test_changed_tariff_fences_same_timestamp_and_prevents_post(
    case, project, configured, session_factory, monkeypatch
):
    await _configure_rates(session_factory, _RATES)
    await _limit(session_factory, LimitType.COST_USD)
    calls = []

    async def provider(request):
        calls.append(request.method)
        if request.method == "GET":
            if len(calls) == 3:
                async with session_factory() as session:
                    row = await session.scalar(select(ModelSourceModel))
                    data = json.loads(row.raw_metadata_json)
                    data["image_rates"]["image_output_per_1m"] = 45
                    await session.execute(
                        update(ModelSourceModel).values(raw_metadata_json=json.dumps(data), updated_at=row.updated_at)
                    )
                    await session.commit()
            return web.json_response(_METADATA)
        return web.json_response(_event(_inline(_sample())) | {"usageMetadata": _USAGE})

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(transport, "_MODELS", f"{await start(provider)}/models")
        assert await _check(case, project) == "verified"
        with pytest.raises(ModelSourceForwardingError) as err:
            async with _send(case, project):
                pytest.fail("stale mapping sent a generation")
        assert _code(err.value) == "gemini_access_changed"
        assert (await project.discover(_KEY))[0].image_generation == "check_required"
    assert calls == ["GET", "POST", "GET"]
    async with session_factory() as session:
        assert await session.scalar(select(ApiKeyLimit.current_value)) == 67227
        assert sorted(await session.scalars(select(ApiKeyUsageReservation.status))) == ["finalized", "released"]


@pytest.mark.parametrize("rates", [None, {}, {**_RATES, "bogus": 1}, {**_RATES, "input_per_1m": True}])
async def test_invalid_tariffs_are_not_interpreted_as_free(project, configured, session_factory, rates):
    await _configure_rates(session_factory, rates)
    with pytest.raises(ModelSourceForwardingError) as error:
        await project.discover(_KEY)
    assert _code(error.value) == "gemini_source_conflict"
