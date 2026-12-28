from __future__ import annotations

import json
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from app.core.clients import cursor
from app.core.clock import REAL_SCHEDULER
from app.db.models import ModelSource, ModelSourceModel, RequestLog
from app.db.session import SessionLocal
from app.modules.model_sources.cursor_projection import CursorResponsesProjector
from app.modules.model_sources.cursor_runner import CursorFunctionCall, CursorRunnerEvent, CursorUsage
from app.modules.model_sources.cursor_serving import CURSOR_SOURCE_UPSTREAM_TRANSPORT, CursorSourceResponsesStream
from app.modules.model_sources.forwarding import SourceStreamTransport, SourceUsageHolder
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.proxy import api as proxy_api
from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth

pytestmark = pytest.mark.integration


async def _create_cursor_source(client, overrides: dict | None = None) -> str:
    metadata = {"upstream_model": "cursor-agent-v1"}
    if overrides is not None:
        metadata["source_request_overrides"] = overrides
    response = await client.post(
        "/api/model-sources/",
        json={
            "name": "Cursor test source",
            "kind": "cursor_subscription",
            "baseUrl": "https://api2.cursor.sh",
            "supportsResponses": True,
            "models": [
                {
                    "model": "cursor/code",
                    "displayName": "Cursor Code",
                    "supportsStreaming": True,
                    "supportsTools": True,
                    "rawMetadataJson": json.dumps(metadata),
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _confirm_cursor_mapping(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cursor, "fetch_user", AsyncMock(return_value=cursor.CursorUser(42)))
    monkeypatch.setattr(
        cursor, "exchange_user_api_key", AsyncMock(return_value=cursor.CursorExchangeResult("test-grant"))
    )
    usage = cursor.CursorUsageSnapshot(plan_usage=cursor.CursorPlanUsage())
    monkeypatch.setattr(cursor, "fetch_current_period_usage", AsyncMock(return_value=usage))
    monkeypatch.setattr(cursor, "list_cursor_models", AsyncMock(return_value=("cursor-agent-v1",)))
    response = await client.post("/api/provider-accounts/cursor/onboard", json={"apiKey": "test-personal"})
    assert response.status_code == 200 and response.json()["account"]["sourceSetup"]["models"] == ["cursor/code"]


def _install_synthetic_cursor(
    monkeypatch: pytest.MonkeyPatch, *, tool_call: bool = False, report_usage: bool = True
) -> list[dict]:
    calls = []

    async def open_stream(payload, **kwargs):
        calls.append({"payload": payload, **kwargs})
        holder = SourceUsageHolder()
        projector = CursorResponsesProjector(kwargs["public_model"], holder)
        call = CursorFunctionCall("call-1", "lookup", "{}") if tool_call else None
        events = (
            [CursorRunnerEvent("function_call", call=call)]
            if tool_call
            else [CursorRunnerEvent("text", text="from cursor")]
        )
        if report_usage:
            events.append(CursorRunnerEvent("turn_ended", usage=CursorUsage(input_tokens=7, output_tokens=4)))
        events.append(CursorRunnerEvent("done"))

        async def body():
            for event in events:
                for frame in projector.observe(event):
                    yield frame

        return CursorSourceResponsesStream(
            body=body(),
            usage_holder=holder,
            upstream_status_code=200,
            transport=SourceStreamTransport(AsyncExitStack(), scheduler=REAL_SCHEDULER),
            projector=projector,
        )

    monkeypatch.setattr(proxy_api, "open_cursor_source_stream", open_stream)
    return calls


async def _create_assigned_key(client, source_id: str) -> str:
    response = await client.post("/api/api-keys/", json={"name": "cursor-key", "assignedSourceIds": [source_id]})
    assert response.status_code == 200, response.text
    return response.json()["key"]


async def test_cursor_json_and_stream_responses_use_source_and_log_transport(
    async_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    key = await _create_assigned_key(async_client, source_id)
    calls = _install_synthetic_cursor(monkeypatch)
    headers = {"Authorization": f"Bearer {key}"}
    codex_catalog = await async_client.get("/backend-api/codex/models", headers=headers)
    assert codex_catalog.status_code == 200
    assert all(entry.get("slug") != "cursor/code" for entry in codex_catalog.json()["models"])
    source_catalog = await async_client.get("/v1/models", headers=headers)
    assert "cursor/code" in {entry["id"] for entry in source_catalog.json()["data"]}

    json_response = await async_client.post(
        "/v1/responses", headers=headers, json={"model": "cursor/code", "input": "hello"}
    )
    assert json_response.status_code == 200, json_response.text
    body = json_response.json()
    assert body["model"] == "cursor/code"
    assert body["status"] == "completed"
    assert body["output"][0]["content"][0]["text"] == "from cursor"
    assert body["usage"]["output_tokens"] == 4
    assert calls[-1]["upstream_model"] == "cursor-agent-v1"
    assert calls[-1]["source_id"] == source_id
    assert calls[-1]["assigned_source_ids"] == {source_id}

    stream_response = await async_client.post(
        "/v1/responses", headers=headers, json={"model": "cursor/code", "input": "hello", "stream": True}
    )
    assert stream_response.status_code == 200, stream_response.text
    assert "response.completed" in stream_response.text
    assert "from cursor" in stream_response.text

    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model_source_id == source_id))
        logs = result.scalars().all()
        assert len(logs) == 2
        assert all(log.upstream_transport == CURSOR_SOURCE_UPSTREAM_TRANSPORT for log in logs)
        assert all(log.output_tokens == 4 for log in logs)

    updated = await async_client.patch(
        f"/api/model-sources/{source_id}",
        headers=headers,
        json={
            "supportsResponses": True,
            "models": [
                {
                    "model": "cursor/code",
                    "supportsStreaming": False,
                    "supportsTools": True,
                    "rawMetadataJson": json.dumps({"upstream_model": "cursor-agent-v1"}),
                }
            ],
        },
    )
    assert updated.status_code == 200, updated.text
    source_catalog = await async_client.get("/v1/models", headers=headers)
    assert "cursor/code" not in {entry["id"] for entry in source_catalog.json()["data"]}
    denied = await async_client.post("/v1/responses", headers=headers, json={"model": "cursor/code", "input": "hello"})
    assert denied.status_code == 503
    assert denied.json()["error"]["code"] == "model_source_streaming_disabled"


async def test_cursor_source_assignment_and_missing_model_have_fixed_denials(async_client) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    other_source = await _create_model_source(
        async_client,
        name="other-compatible",
        model="other-model",
        base_url="https://other.invalid/v1",
        supports_responses=True,
    )
    other = await async_client.post("/api/api-keys/", json={"name": "other-key", "assignedSourceIds": [other_source]})
    assert other.status_code == 200
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {other.json()['key']}"},
        json={"model": "cursor/code", "input": "hello"},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "model_source_not_assigned"

    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {other.json()['key']}"},
        json={"model": "cursor/missing", "input": "hello"},
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "model_not_found"
    assert source_id


async def test_cursor_namespace_cannot_route_through_openai_compatible_chat(async_client) -> None:
    await _enable_api_key_auth(async_client)
    cursor_source = await _create_cursor_source(async_client)
    compatible_source = await _create_model_source(
        async_client,
        name="compatible-cursor-id",
        model="other-model",
        base_url="https://other.invalid/v1",
    )
    async with SessionLocal() as session:
        await session.execute(
            text(
                "INSERT INTO model_source_models (source_id, model) "
                "SELECT :source_id, :model FROM model_sources WHERE id = :source_id"
            ),
            {"source_id": compatible_source, "model": "cursor/code"},
        )
        await session.execute(
            text(
                "INSERT INTO model_source_models (source_id, model) "
                "SELECT :source_id, :model FROM model_sources WHERE id = :source_id"
            ),
            {"source_id": compatible_source, "model": "cursor/legacy"},
        )
        await session.commit()
    created = await async_client.post(
        "/api/api-keys/",
        json={"name": "mixed-source-key", "assignedSourceIds": [cursor_source, compatible_source]},
    )
    assert created.status_code == 200, created.text
    response = await async_client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {created.json()['key']}"},
        json={"model": "cursor/code", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "model_not_found"
    catalog = await async_client.get("/v1/models", headers={"Authorization": f"Bearer {created.json()['key']}"})
    assert "cursor/legacy" not in {entry["id"] for entry in catalog.json()["data"]}


async def test_cursor_turn_state_is_rejected_before_codex_or_cursor_dispatch(async_client, monkeypatch) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    key = await _create_assigned_key(async_client, source_id)
    calls = _install_synthetic_cursor(monkeypatch)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {key}", "x-codex-turn-state": "opaque-probe"},
        json={"model": "cursor/code", "input": "hello"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "model_source_continuity_unsupported"
    assert calls == []


async def test_cursor_file_pin_is_rejected_before_codex_or_cursor_dispatch(async_client, monkeypatch) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    key = await _create_assigned_key(async_client, source_id)
    calls = _install_synthetic_cursor(monkeypatch)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": "cursor/code",
            "input": [
                {"role": "user", "content": "inspect"},
                {"type": "function_call", "call_id": "call-1", "name": "camera", "arguments": "{}"},
                {
                    "type": "function_call_output",
                    "call_id": "call-1",
                    "output": [
                        {"type": "output_text", "text": "photo"},
                        {
                            "type": "input_image",
                            "image_url": "data:image/png;base64,cG5n",
                            "file_id": "file-pin",
                        },
                    ],
                },
            ],
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "model_source_continuity_unsupported"
    assert calls == []


async def test_cursor_overrides_are_revalidated_before_opener(async_client, monkeypatch) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client, {"tool_choice": "auto", "parallel_tool_calls": True})
    key = await _create_assigned_key(async_client, source_id)
    calls = _install_synthetic_cursor(monkeypatch)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "cursor/code", "input": "hello", "tool_choice": "none", "parallel_tool_calls": False},
    )
    assert response.status_code == 200, response.text
    assert calls[-1]["payload"]["tool_choice"] == "none"
    assert calls[-1]["payload"]["parallel_tool_calls"] is False

    invalid_source = await _create_cursor_source(async_client, {"input": []})
    invalid_key = await _create_assigned_key(async_client, invalid_source)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {invalid_key}"},
        json={"model": "cursor/code", "input": "hello"},
    )
    assert response.status_code == 400, response.text
    assert len(calls) == 1


async def test_cursor_function_call_without_usage_settles_estimate_for_limited_key(async_client, monkeypatch) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    created = await async_client.post(
        "/api/api-keys/",
        json={
            "name": "limited-cursor-key",
            "assignedSourceIds": [source_id],
            "limits": [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 1000}],
        },
    )
    assert created.status_code == 200, created.text
    _install_synthetic_cursor(monkeypatch, tool_call=True, report_usage=False)
    response = await async_client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {created.json()['key']}"},
        json={"model": "cursor/code", "input": "hello"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["output"][0]["type"] == "function_call"
    async with SessionLocal() as session:
        log = (await session.execute(select(RequestLog).where(RequestLog.model_source_id == source_id))).scalar_one()
        assert log.usage_origin == "estimated"
        assert log.input_tokens is None
        assert log.output_tokens is None
        assert log.cost_usd is None
    response = await async_client.get("/api/request-logs", params={"model": "cursor/code"})
    (entry,) = response.json()["requests"]
    assert entry["usageOrigin"] == "estimated" and entry["costUsd"] is entry["costBreakdown"]["totalUsd"] is None


async def test_model_source_create_rolls_back_parent_and_children_on_child_failure(async_client) -> None:
    async with SessionLocal() as session:
        repository = ModelSourcesRepository(session)
        source = ModelSource(
            id="src_atomic_cursor",
            name="atomic",
            kind="cursor_subscription",
            base_url="https://api2.cursor.sh",
            is_enabled=True,
            supports_responses=True,
            models=[ModelSourceModel(model="cursor/code"), ModelSourceModel(model="cursor/code")],
        )
        with pytest.raises(Exception):
            await repository.create(source)
        await session.rollback()
        assert await repository.get_by_id("src_atomic_cursor") is None
