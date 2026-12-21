from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select

from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
from app.core.types import JsonValue
from app.core.utils.sse import format_sse_event
from app.db.models import ApiKeyUsageReservation, RequestLog
from app.db.session import SessionLocal
from app.modules.model_sources.forwarding import (
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceStreamUsageParser,
    SourceUsage,
    SourceUsageHolder,
)
from app.modules.model_sources.selection import resolve_responses_model_source_ownership
from app.modules.proxy import api as proxy_api
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _enable_api_key_auth

pytestmark = pytest.mark.integration

PUBLIC_MODEL = "gemini/flash-latest"
UPSTREAM_MODEL = "gemini-2.5-flash"
UPSTREAM = "gemini-2.5-pro"


@pytest.fixture
def gemini_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def open_stream(payload: dict[str, Any], **kwargs: Any) -> SourceResponsesStream:
        calls.append(payload)
        holder = SourceUsageHolder()
        parser = SourceStreamUsageParser(holder, response_shape="responses")
        response: dict[str, JsonValue] = {
            "id": "resp_gemini_route",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": payload["public_model"],
            "output": [
                {
                    "type": "message",
                    "id": "msg_gemini_route",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "hello from Gemini", "annotations": []}],
                }
            ],
            "output_text": "hello from Gemini",
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "total_tokens": 18,
                "input_tokens_details": {"cached_tokens": 3},
                "output_tokens_details": {"reasoning_tokens": 2},
            },
        }
        frames: list[dict[str, JsonValue]] = [
            {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
            {
                "type": "response.output_text.delta",
                "item_id": "msg_gemini_route",
                "output_index": 0,
                "content_index": 0,
                "delta": "hello from Gemini",
            },
            {"type": "response.completed", "response": response},
        ]

        async def body() -> AsyncIterator[bytes]:
            for frame in frames:
                encoded = format_sse_event(frame).encode()
                parser.feed(encoded)
                yield encoded
            parser.finish()

        return SourceResponsesStream(body=body(), usage_holder=holder, upstream_status_code=200)

    async def open_completion(payload: dict[str, Any], **kwargs: Any) -> SourceResponsesCompletion:
        calls.append(payload)
        return SourceResponsesCompletion(
            payload={
                "id": "resp_gemini_route",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "model": payload["public_model"],
                "output": [],
                "output_text": "hello from Gemini",
                "usage": {
                    "input_tokens": 11,
                    "output_tokens": 7,
                    "total_tokens": 18,
                    "input_tokens_details": {"cached_tokens": 3},
                    "output_tokens_details": {"reasoning_tokens": 2},
                },
            },
            usage=SourceUsage(input_tokens=11, output_tokens=7, cached_input_tokens=3, reasoning_tokens=2),
            timings=None,
            upstream_status_code=200,
        )

    monkeypatch.setattr(proxy_api, "open_gemini_source_stream", open_stream)
    monkeypatch.setattr(proxy_api, "open_gemini_source_completion", open_completion)
    return calls


async def _create_source(async_client: Any, *, model: str = PUBLIC_MODEL, upstream: str = UPSTREAM_MODEL) -> str:
    response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Gemini subscription",
            "kind": MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
            "baseUrl": "https://cloudcode-pa.googleapis.com",
            "supportsResponses": True,
            "models": [
                {
                    "model": model,
                    "displayName": model,
                    "supportsStreaming": True,
                    "rawMetadataJson": json.dumps({"upstream_model": upstream}),
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _create_key(
    async_client: Any,
    *,
    source_ids: list[str] | None,
    limited: bool = False,
) -> tuple[str, str]:
    payload: dict[str, Any] = {"name": "gemini-route-key"}
    if source_ids is not None:
        payload["assignedSourceIds"] = source_ids
    if limited:
        payload["limits"] = [{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 100_000}]
    response = await async_client.post("/api/api-keys/", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    return body["key"], body["id"]


async def _drain(async_client: Any) -> None:
    service = getattr(async_client._transport.app.state, "proxy_service", None)
    if service is not None and hasattr(service, "drain_persistence_tasks"):
        await service.drain_persistence_tasks(timeout_seconds=5)


async def _rows(source_id: str) -> list[RequestLog]:
    async with SessionLocal() as session:
        result = await session.execute(select(RequestLog).where(RequestLog.model_source_id == source_id))
        return list(result.scalars().all())


async def _reservations(key_id: str) -> list[ApiKeyUsageReservation]:
    async with SessionLocal() as session:
        result = await session.execute(
            select(ApiKeyUsageReservation).where(ApiKeyUsageReservation.api_key_id == key_id)
        )
        return list(result.scalars().all())


def _error_code(response: Any) -> str | None:
    error = response.json().get("error")
    return error.get("code") if isinstance(error, dict) else None


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_gemini_streams_and_completes_over_real_responses_route(
    async_client: Any,
    gemini_calls: list[dict[str, Any]],
    stream: bool,
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_source(async_client)
    key, key_id = await _create_key(async_client, source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "hello", "stream": stream},
        headers={"authorization": f"Bearer {key}"},
    )
    await _drain(async_client)

    assert response.status_code == 200, response.text
    assert "hello from Gemini" in response.text
    assert len(gemini_calls) == 1
    assert gemini_calls[0]["model"] == UPSTREAM_MODEL
    assert gemini_calls[0]["public_model"] == PUBLIC_MODEL
    # The pinned Code Assist host is the transport's default: the parent pops
    # base_url from the wire payload after the source shaping, so serving
    # never receives an operator-controlled endpoint on this path.
    assert "base_url" not in gemini_calls[0]
    rows = await _rows(source_id)
    assert [row.status for row in rows] == ["success"]
    assert rows[0].model == PUBLIC_MODEL
    assert rows[0].model_source_kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert rows[0].upstream_transport == "gemini_code_assist_http"
    assert rows[0].input_tokens == 11
    assert rows[0].output_tokens == 7
    reservations = await _reservations(key_id)
    assert [reservation.status for reservation in reservations] == ["finalized"]
    assert reservations[0].input_tokens == 11
    assert reservations[0].output_tokens == 7
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.asyncio
async def test_gemini_source_is_selectable_without_source_scope_and_listed(
    async_client: Any,
    gemini_calls: list[dict[str, Any]],
) -> None:
    await _enable_api_key_auth(async_client)
    await _create_source(async_client)
    key, _key_id = await _create_key(async_client, source_ids=None)

    for path in ("/v1/models", "/backend-api/codex/models"):
        response = await async_client.get(path, headers={"authorization": f"Bearer {key}"})
        assert response.status_code == 200, response.text
        body = response.json()
        ids = {item["id"] for item in body.get("data", [])}
        slugs = {item["slug"] for item in body.get("models", [])}
        assert PUBLIC_MODEL in ids or PUBLIC_MODEL in slugs

    response = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "hello", "stream": False},
        headers={"authorization": f"Bearer {key}"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["model"] == PUBLIC_MODEL
    assert len(gemini_calls) == 1


@pytest.mark.asyncio
async def test_gemini_unknown_disabled_and_unassigned_models_never_fall_through(
    async_client: Any,
    gemini_calls: list[dict[str, Any]],
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_source(async_client)
    key, _key_id = await _create_key(async_client, source_ids=[source_id])

    unknown = await async_client.post(
        "/v1/responses",
        json={"model": "gemini/unknown", "input": "hello", "stream": True},
        headers={"authorization": f"Bearer {key}"},
    )
    assert unknown.status_code == 404
    assert _error_code(unknown) == "model_not_found"

    disabled = await async_client.patch(f"/api/model-sources/{source_id}", json={"isEnabled": False})
    assert disabled.status_code == 200
    denied = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "hello", "stream": True},
        headers={"authorization": f"Bearer {key}"},
    )
    assert denied.status_code == 503
    assert _error_code(denied) == "model_source_disabled"
    assert "Gemini subscription model source" in denied.json()["error"]["message"]
    assert gemini_calls == []

    other_source = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "other",
            "baseUrl": "https://source.invalid/v1",
            "supportsResponses": True,
            "models": [{"model": "other-model"}],
        },
    )
    assert other_source.status_code == 200
    scoped_key, _ = await _create_key(async_client, source_ids=[other_source.json()["id"]])
    unassigned = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "hello", "stream": True},
        headers={"authorization": f"Bearer {scoped_key}"},
    )
    assert unassigned.status_code == 403
    assert _error_code(unassigned) == "model_source_not_assigned"
    assert gemini_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "expected_code"),
    [
        ({"tools": [{"type": "web_search"}]}, "model_source_tools_unsupported"),
        ({"previous_response_id": "resp_previous"}, "model_source_continuity_unsupported"),
        ({"conversation": "conv_remote"}, "model_source_continuity_unsupported"),
    ],
)
async def test_gemini_unsupported_shapes_are_refused_before_serving(
    async_client: Any,
    gemini_calls: list[dict[str, Any]],
    extra: dict[str, Any],
    expected_code: str,
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_source(async_client)
    key, key_id = await _create_key(async_client, source_ids=[source_id], limited=True)

    response = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "hello", "stream": True, **extra},
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert _error_code(response) == expected_code
    assert gemini_calls == []
    assert await _reservations(key_id) == []


@pytest.mark.asyncio
async def test_gemini_owned_models_bounce_websocket_to_http(async_client: Any) -> None:
    await _enable_api_key_auth(async_client)
    unknown = await resolve_responses_model_source_ownership("gemini/unknown", None)
    assert unknown.value == "source_owned"
    await _create_source(async_client)
    known = await resolve_responses_model_source_ownership(PUBLIC_MODEL, None)
    assert known.value == "source_owned"
