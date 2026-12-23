from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient

from app.core.utils.sse import parse_sse_data_json
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy import api as proxy_api
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_subscription_responses import (
    PUBLIC_MODEL,
    _create_grok_source,
    _create_key,
    _FakeRelay,
    _reservations,
    _seed_grok_account,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize("route", ["/v1/responses", "/backend-api/codex/responses"], ids=["v1", "native"]),
    pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"]),
]

_ITEM_ID = "msg_remote_fixture"
_CONTAINER_ID = "cntr_remote_fixture"
_SEARCH_ID = "fs_remote_fixture"
_VECTOR_STORE_ID = "vs_remote_fixture"
_APPROVAL_ID = "mcpr_remote_fixture"
_CALL_ID = "call_local_fixture"
_FUNCTION = "lookup_fixture"
_LOCAL_RESULT = "No file_id or container_id was supplied."


def _function_history(output: Any) -> list[dict[str, Any]]:
    return [
        {"type": "function_call", "name": _FUNCTION, "call_id": _CALL_ID, "arguments": "{}"},
        {"type": "function_call_output", "call_id": _CALL_ID, "output": output},
    ]


@pytest.fixture
async def grok_key(async_client: AsyncClient) -> tuple[str, dict[str, str]]:
    await _enable_api_key_auth(async_client)
    source_id = await _create_grok_source(async_client)
    key, key_id = await _create_key(async_client, name="remote-references", source_ids=[source_id], limited=True)
    return key_id, {"Authorization": f"Bearer {key}"}


@pytest.mark.parametrize("active_account", [False, True], ids=["no-account", "active-account"])
@pytest.mark.parametrize(
    "history",
    [
        pytest.param([{"type": "item_reference", "id": _ITEM_ID}], id="item-reference"),
        pytest.param(
            [
                {
                    "type": "code_interpreter_call",
                    "id": "ci_remote_fixture",
                    "container_id": _CONTAINER_ID,
                    "status": "completed",
                    "code": "print(1)",
                    "outputs": [],
                }
            ],
            id="code-interpreter-container",
        ),
        pytest.param(
            [{"type": "file_search_call", "id": _SEARCH_ID, "status": "completed", "queries": ["lookup"]}],
            id="file-search-call",
        ),
        pytest.param(
            [
                {
                    "type": "file_search_call",
                    "id": _SEARCH_ID,
                    "status": "completed",
                    "queries": ["lookup"],
                    "vector_store_ids": [_VECTOR_STORE_ID],
                }
            ],
            id="file-search-vector-store",
        ),
        pytest.param(
            [{"type": "mcp_approval_response", "approval_request_id": _APPROVAL_ID, "approve": True}],
            id="mcp-approval-response",
        ),
        pytest.param(
            _function_history([{"type": "item_reference", "id": _ITEM_ID}]),
            id="reference-in-function-output",
        ),
        pytest.param(
            [
                _function_history(_LOCAL_RESULT)[0],
                {
                    **_function_history(_LOCAL_RESULT)[1],
                    "content": [{"type": "item_reference", "id": _ITEM_ID}],
                },
            ],
            id="reference-in-retained-function-content",
        ),
    ],
)
async def test_grok_rejects_remote_references_before_dispatch(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_key: tuple[str, dict[str, str]],
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    route: str,
    stream: bool,
    active_account: bool,
    history: list[dict[str, Any]],
) -> None:
    if active_account:
        await _seed_grok_account()
    fake_relay.events = _success_events()
    acquire = AsyncMock(wraps=grok_pool.acquire)
    reserve = AsyncMock(wraps=proxy_api._enforce_request_limits)
    admit = Mock(wraps=proxy_api.try_claim_source_admission)
    monkeypatch.setattr(grok_pool, "acquire", acquire)
    monkeypatch.setattr(proxy_api, "_enforce_request_limits", reserve)
    monkeypatch.setattr(proxy_api, "try_claim_source_admission", admit)
    key_id, headers = grok_key

    response = await async_client.post(
        route,
        headers=headers,
        json={"model": PUBLIC_MODEL, "instructions": "Use the supplied history.", "input": history, "stream": stream},
    )

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error.get("code") == "model_source_continuity_unsupported"
    assert error.get("type") == "invalid_request_error"
    assert "full conversation input" in error["message"].lower()
    private_values = (_ITEM_ID, _CONTAINER_ID, _SEARCH_ID, _VECTOR_STORE_ID, _APPROVAL_ID, _CALL_ID, _LOCAL_RESULT)
    assert not any(value in response.text for value in private_values), "request data leaked in the error envelope"
    assert acquire.call_count == reserve.call_count == admit.call_count == fake_relay.started == 0
    assert await _reservations(key_id) == []


async def test_grok_accepts_function_schema_metadata_and_plain_output(
    async_client: AsyncClient,
    grok_key: tuple[str, dict[str, str]],
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    route: str,
    stream: bool,
) -> None:
    await _seed_grok_account()
    fake_relay.events = _success_events()
    key_id, headers = grok_key
    history = _function_history(_LOCAL_RESULT)
    tools = [
        {
            "type": "function",
            "name": _FUNCTION,
            "parameters": {
                "type": "object",
                "properties": {"file_id": {"type": "string"}, "container_id": {"type": "string"}},
            },
        }
    ]

    response = await async_client.post(
        route,
        headers=headers,
        json={
            "model": PUBLIC_MODEL,
            "instructions": "Use the supplied history.",
            "input": history,
            "tools": tools,
            "stream": stream,
        },
    )

    assert response.status_code == 200
    if stream:
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
        completed = [event["response"] for event in events if event.get("type") == "response.completed"]
        assert len(completed) == 1
        result = completed[0]
    else:
        assert response.headers["content-type"].startswith("application/json")
        result = response.json()
    assert isinstance(result, dict)
    assert result["status"] == "completed"
    assert result["model"] == PUBLIC_MODEL
    assert fake_relay.started == fake_relay.finished == 1
    assert fake_relay.calls[0].payload["input"] == history
    assert fake_relay.calls[0].payload["tools"] == tools
    assert [reservation.status for reservation in await _reservations(key_id)] == ["finalized"]
