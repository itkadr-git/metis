from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient, Response

from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.proxy import api as proxy_api
from app.modules.proxy.service import ProxyService
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _key
from tests.integration.test_grok_subscription_responses import PUBLIC_MODEL, _create_grok_source, _reservations

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize("route", ["/v1/responses", "/backend-api/codex/responses"], ids=["v1", "native"]),
]

_OTHER_MODEL = "gpt-5.6-sol"
_CALL_ID = "call_private_history"
_UNKNOWN_ID = "call_private_unknown"
_ITEM_ID = "fc_private_item"
_SECOND_ITEM_ID = "fc_private_second"
_FUNCTION = "private_history_function"
_ARGUMENT = "private_history_argument"
_RESULT = "private_history_result"
_CONVERSATION = "conv_private_history"


def _call() -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": _ITEM_ID,
        "call_id": _CALL_ID,
        "name": _FUNCTION,
        "arguments": f'{{"query":"{_ARGUMENT}"}}',
    }


def _output(call_id: str | int = _CALL_ID) -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": call_id, "output": _RESULT}


@pytest.fixture
async def grok_source(async_client: AsyncClient) -> str:
    await _enable_api_key_auth(async_client)
    return await _create_grok_source(async_client)


@pytest.fixture
def guard_counters(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    lookup = AsyncMock(return_value=None)
    for method in ("find_responses_source_for_model", "find_grok_subscription_claim_for_model"):
        monkeypatch.setattr(ModelSourcesRepository, method, lookup)
    blocked = {
        "subscription_admission": (proxy_api, "_opportunistic_admission_denial", AsyncMock),
        "source_admission": (proxy_api, "try_claim_source_admission", Mock),
        "reservation": (proxy_api, "_enforce_request_limits", AsyncMock),
        "provider_account": (ProviderServingPool, "acquire", AsyncMock),
        "subscription_http": (ProxyService, "stream_http_responses", Mock),
        "subscription_stream": (ProxyService, "stream_responses", Mock),
    }
    counters: dict[str, Mock] = {"source_lookup": lookup}
    for name, (owner, method, mock) in blocked.items():
        counters[name] = mock(side_effect=AssertionError(f"unexpected {name}"))
        monkeypatch.setattr(owner, method, counters[name])
    return counters


async def _assert_rejected(
    response: Response,
    key_id: str,
    counters: dict[str, Mock],
    *,
    code: str = "invalid_tool_call_history",
    status: int = 400,
    error_type: str = "invalid_request_error",
) -> None:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error.get("code") == code
    assert error.get("type") == error_type
    message = error.get("message")
    assert isinstance(message, str) and bool(message.strip())
    if code == "invalid_tool_call_history":
        param = error.get("param")
        assert isinstance(param, str) and param.startswith("input")
    elif code == "model_source_continuity_unsupported":
        assert "full conversation input" in message.lower()
    private_values = (_CALL_ID, _UNKNOWN_ID, _ITEM_ID, _SECOND_ITEM_ID, _FUNCTION, _ARGUMENT, _RESULT, _CONVERSATION)
    assert not any(value in response.text for value in private_values), "request data leaked in the error envelope"
    assert {name: mock.call_count for name, mock in counters.items()} == dict.fromkeys(counters, 0)
    assert len(await _reservations(key_id)) == 0


@pytest.mark.parametrize(
    ("history", "stream"),
    [
        pytest.param([_call(), _output(_UNKNOWN_ID)], False, id="unknown-json"),
        pytest.param([_call(), _output(_UNKNOWN_ID)], True, id="unknown-sse"),
        pytest.param([_call(), {"type": "function_call_output", "output": _RESULT}], False, id="missing-id"),
        pytest.param([_call(), _output("")], True, id="empty-id"),
        pytest.param([_call(), _output(" \t")], False, id="blank-id"),
        pytest.param([_call(), _output(17)], True, id="non-string-id"),
        pytest.param([_call(), _output(), _output()], False, id="repeated-output"),
        pytest.param([_call(), _output(), {**_call(), "id": _SECOND_ITEM_ID}, _output()], True, id="repeated-call"),
        pytest.param([_output(), _call()], False, id="output-before-call"),
        pytest.param([_call()], True, id="missing-output"),
        pytest.param([_call(), _output(_ITEM_ID)], False, id="item-id-only-match"),
        pytest.param([_call(), _output(f" {_CALL_ID}")], True, id="inexact-id"),
    ],
)
async def test_invalid_grok_function_history(
    async_client: AsyncClient,
    route: str,
    grok_source: str,
    guard_counters: dict[str, Mock],
    history: list[dict[str, Any]],
    stream: bool,
) -> None:
    key_id, headers = await _key(async_client, "history", assignedSourceIds=[grok_source], weeklyTokenLimit=10000)
    response = await async_client.post(
        route, headers=headers, json={"model": PUBLIC_MODEL, "instructions": "Hi", "input": history, "stream": stream}
    )
    await _assert_rejected(response, key_id, guard_counters)


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_grok_conversation_denial_precedes_function_history_validation(
    async_client: AsyncClient, route: str, grok_source: str, guard_counters: dict[str, Mock], stream: bool
) -> None:
    key_id, headers = await _key(async_client, "conversation", assignedSourceIds=[grok_source], weeklyTokenLimit=10000)
    response = await async_client.post(
        route,
        headers=headers,
        json={
            "model": PUBLIC_MODEL,
            "instructions": "Hi",
            "input": [_output(_UNKNOWN_ID)],
            "conversation": _CONVERSATION,
            "stream": stream,
        },
    )
    await _assert_rejected(response, key_id, guard_counters, code="model_source_continuity_unsupported")


async def test_enforced_grok_model_validates_history_from_messages(
    async_client: AsyncClient, route: str, grok_source: str, guard_counters: dict[str, Mock]
) -> None:
    key_id, headers = await _key(
        async_client, "enforced", assignedSourceIds=[grok_source], enforcedModel=PUBLIC_MODEL, weeklyTokenLimit=10000
    )
    response = await async_client.post(
        route,
        headers=headers,
        json={
            "model": _OTHER_MODEL,
            "messages": [
                {"role": "user", "content": "Hi"},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": _CALL_ID,
                            "type": "function",
                            "function": {"name": _FUNCTION, "arguments": _call()["arguments"]},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": _UNKNOWN_ID, "content": _RESULT},
            ],
            "stream": True,
        },
    )
    await _assert_rejected(response, key_id, guard_counters)


async def test_grok_model_permission_denial_precedes_function_history_validation(
    async_client: AsyncClient, route: str, grok_source: str, guard_counters: dict[str, Mock]
) -> None:
    key_id, headers = await _key(
        async_client,
        "restricted",
        assignedSourceIds=[grok_source],
        allowedModels=[_OTHER_MODEL],
        weeklyTokenLimit=10000,
    )
    response = await async_client.post(
        route,
        headers=headers,
        json={"model": PUBLIC_MODEL, "instructions": "Hi", "input": [_output(_UNKNOWN_ID)], "stream": False},
    )
    await _assert_rejected(
        response, key_id, guard_counters, code="model_not_allowed", status=403, error_type="permission_error"
    )
