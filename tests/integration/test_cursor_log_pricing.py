from __future__ import annotations

from functools import partial
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.crypto import TokenEncryptor
from app.db.models import RequestLog
from app.db.session import SessionLocal
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import cursor_serving
from app.modules.proxy import api as proxy_api
from app.modules.request_logs.cost_backfill import backfill_missing_costs
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _read_key
from tests.integration.test_cursor_subscription_responses import _confirm_cursor_mapping, _create_cursor_source
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_responses import _reservations
from tests.unit.test_cursor_serving import _b, _end, _frame, _Stream, _text, _v

pytestmark = pytest.mark.integration
_MODEL = "cursor/code"
_RATES = {"inputPer1M": 2.0, "outputPer1M": 4.0}
_DISCOUNT = {**_RATES, "cachedInputPer1M": 0.5}
_PATHS = ("/v1/responses", "/backend-api/codex/responses/")


def _mapping(rates: dict[str, float]) -> dict[str, str | float]:
    return {"model": _MODEL, "rawMetadataJson": '{"upstream_model":"cursor-agent-v1"}', **rates}


def _wire(monkeypatch: pytest.MonkeyPatch, frames: list[tuple[bytes, ...]]) -> None:
    async def open_agent(token: str, **kwargs: object) -> _Stream:
        assert token == "test-grant"
        native = _Stream()
        native.emit(_text("ok"), *frames.pop(0), _end())
        return native

    monkeypatch.setattr(
        proxy_api,
        "open_cursor_source_stream",
        partial(
            cursor_serving.open_cursor_source_stream,
            agent_opener=open_agent,
            route_resolver=AsyncMock(return_value=None),
            pool=ProviderServingPool(SessionLocal, TokenEncryptor()),
        ),
    )


def _turn(fields: bytes) -> bytes:
    return _frame(_b(1, _b(14, fields)))


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
@pytest.mark.parametrize("bridge", [False, True], ids=["http", "bridge"])
async def test_cursor_cost_uses_observations_and_dispatch_prices(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, stream: bool, bridge: bool
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    _transport(monkeypatch, sticky=False, bridge=bridge)
    key = await _key(async_client, [source_id], weeklyTokenLimit=1000000)
    samples: list[tuple[dict[str, float], int | None, float | None]] = [
        ({}, 800, None),
        ({"inputPer1M": 0, "outputPer1M": 0}, None, 0),
        (_DISCOUNT, 800, 0.00082),
        (_DISCOUNT, None, None),
        (_DISCOUNT, 1001, None),
        (_DISCOUNT, 0, 0.00202),
        ({"inputPer1M": 2}, 0, None),
        ({"outputPer1M": 4}, 0, None),
        (_RATES, None, 0.00202),
        ({"cachedInputPer1M": 1, "outputPer1M": 0}, 1000, 0.001),
        ({"inputPer1M": 0.0001, "outputPer1M": 0}, 0, 0.0000001),
    ]
    frames: list[tuple[bytes, ...]] = [
        (_turn(_v(1, 1000) + _v(2, 5) + (_v(3, cached) if cached is not None else b"")),) for _, cached, _ in samples
    ]
    _wire(monkeypatch, frames)
    request_ids: list[str] = []
    for index, (rates, _, _) in enumerate(samples):
        update = await async_client.patch(f"/api/model-sources/{source_id}", json={"models": [_mapping(rates)]})
        assert update.status_code == 200
        response = await async_client.post(
            _PATHS[(index + int(bridge)) % 2],
            headers={"Authorization": f"Bearer {key['key']}"},
            json={"model": _MODEL, "input": "hello", "stream": stream},
        )
        result, _ = _read_turn(response, stream=stream)
        assert result["usage"]["total_tokens"] == 1005 and result["model"] == _MODEL
        request_ids.append(result["id"])
    assert not frames
    reservations = await _reservations(key["id"])
    assert [(r.status, r.input_tokens, r.output_tokens) for r in reservations] == [("finalized", 1000, 5)] * len(
        samples
    )
    assert (await _read_key(async_client, key["id"]))["limits"][0]["currentValue"] == 1005 * len(samples)
    assert (await async_client.delete(f"/api/model-sources/{source_id}")).is_success
    history = await async_client.get("/api/request-logs", params={"apiKeyId": key["id"], "model": _MODEL})
    assert history.status_code == 200 and history.json()["total"] == len(samples)
    rows = {r["requestId"]: r for r in history.json()["requests"]}
    expected = [amount for _, _, amount in samples]
    async with SessionLocal() as session:
        assert (await backfill_missing_costs(session)).updated == 0
        logs = list(
            await session.scalars(select(RequestLog).where(RequestLog.api_key_id == key["id"]).order_by(RequestLog.id))
        )
        assert [r.request_id for r in logs] == request_ids
        assert [r.cost_usd for r in logs] == pytest.approx(expected)
    assert [rows[rid]["costUsd"] for rid in request_ids] == pytest.approx(expected)
    assert [rows[rid]["costBreakdown"]["totalUsd"] for rid in request_ids] == pytest.approx(expected)
    for rid, (_, cached, _) in zip(request_ids, samples, strict=True):
        measured = cached is not None and cached <= 1000
        assert rows[rid]["cacheReported"] is measured
        assert rows[rid]["cachedInputTokens"] == (cached if measured else None)


async def test_cursor_partial_output_is_distinct_from_zero_and_reported_deltas(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    key = await _key(async_client, [source_id], weeklyTokenLimit=1000000)
    update = await async_client.patch(f"/api/model-sources/{source_id}", json={"models": [_mapping(_RATES)]})
    assert update.status_code == 200
    frames = [
        (_turn(_v(1, 1000)),),
        (_turn(_v(1, 1000) + _v(2, 0)),),
        (_frame(_b(1, _b(8, _v(1, 5)))), _turn(_v(1, 1000))),
    ]
    _wire(monkeypatch, frames)
    ids: list[str] = []
    for wire_output in [0, 0, 5]:
        result = await async_client.post(
            _PATHS[0], headers={"Authorization": f"Bearer {key['key']}"}, json={"model": _MODEL, "input": "test"}
        )
        assert result.status_code == 200 and result.json()["usage"]["output_tokens"] == wire_output
        ids.append(result.json()["id"])
    assert not frames
    assert (await _read_key(async_client, key["id"]))["limits"][0]["currentValue"] == 3005
    history = await async_client.get("/api/request-logs", params={"model": _MODEL})
    rows = {r["requestId"]: r for r in history.json()["requests"]}
    assert [rows[rid]["outputTokensRaw"] for rid in ids] == [None, 0, 5]
    assert [rows[rid]["outputTokens"] for rid in ids] == [None, 0, 5]
    assert [rows[rid]["tokens"] for rid in ids] == [None, 1000, 1005]
    assert [rows[rid]["costUsd"] for rid in ids] == pytest.approx([None, 0.002, 0.00202])


async def test_cursor_history_keeps_original_totals_and_ignores_native_pricing(async_client: AsyncClient) -> None:
    async with SessionLocal() as session:
        for index, (amount, origin) in enumerate(
            [(0, None), (0.25, None), (None, "provider"), (0, "provider"), (0, "estimated"), (0, "unavailable")]
        ):
            session.add(
                RequestLog(
                    request_id=f"prior-{index}",
                    model="gpt-5.1",
                    model_source_id="deleted-cursor",
                    model_source_kind="cursor_subscription",
                    status="success",
                    input_tokens=1000,
                    output_tokens=5,
                    cached_input_tokens=0,
                    cost_usd=amount,
                    usage_origin=origin,
                )
            )
        await session.commit()
        assert (await backfill_missing_costs(session)).updated == 0
    history = await async_client.get("/api/request-logs", params={"model": "gpt-5.1"})
    rows = sorted(history.json()["requests"], key=lambda row: row["requestId"])
    expected = [None, 0.25, None, 0, None, None]
    assert [r["costUsd"] for r in rows] == [r["costBreakdown"]["totalUsd"] for r in rows] == expected
    assert all(r["costBreakdown"][field] is None for r in rows for field in ("inputUsd", "cachedInputUsd", "outputUsd"))
