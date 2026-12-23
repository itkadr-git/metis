from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient

from app.core.types import JsonValue
from app.core.utils.sse import parse_sse_data_json
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy import api as proxy_api
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_subscription_responses import _FakeRelay, _reservations, _success_events
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize("route", ["/v1/responses", "/backend-api/codex/responses"], ids=["v1", "native"]),
    pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"]),
]

_FUNCTION = "lookup_tool_choice_fixture"
_UNDECLARED_FUNCTION = _FUNCTION.upper()
_INSTRUCTIONS = "private tool-choice instructions fixture"
_INPUT = "private tool-choice input fixture"
_DESCRIPTION = "private tool-choice schema fixture"
_FUNCTION_TOOL: JsonValue = {
    "type": "function",
    "name": _FUNCTION,
    "description": _DESCRIPTION,
    "parameters": {"type": "object", "properties": {}},
}
_SEARCH_ALIAS: JsonValue = {"type": "web_search_preview"}
_TOOLS_WITH_SEARCH: list[JsonValue] = [_FUNCTION_TOOL, _SEARCH_ALIAS]


@pytest.fixture
async def grok_key(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict[str, str]]:
    source_id = await _configure(async_client, monkeypatch)
    return await _key(
        async_client,
        "tool-choice-guards",
        assignedSourceIds=[source_id],
        limits=[{"limitType": "total_tokens", "limitWindow": "weekly", "maxValue": 100_000}],
    )


def _request_body(stream: bool, tools: list[JsonValue], tool_choice: JsonValue) -> dict[str, JsonValue]:
    return {
        "model": _PUBLIC,
        "stream": stream,
        "instructions": _INSTRUCTIONS,
        "input": _INPUT,
        "tools": tools,
        "tool_choice": tool_choice,
    }


@pytest.mark.parametrize(
    ("tools", "tool_choice"),
    [
        pytest.param(_TOOLS_WITH_SEARCH, {"type": "web_search"}, id="filtered-search"),
        pytest.param(
            _TOOLS_WITH_SEARCH,
            {"type": "allowed_tools", "mode": "auto", "tools": [{"type": "web_search"}]},
            id="filtered-allowed-tools",
        ),
        pytest.param([{"type": "web_search"}], "required", id="required-no-supported-tools"),
        pytest.param([_FUNCTION_TOOL], {"type": "function", "name": _UNDECLARED_FUNCTION}, id="undeclared-function"),
    ],
)
async def test_grok_rejects_unavailable_tool_choice_before_dispatch(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_key: tuple[str, dict[str, str]],
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    route: str,
    stream: bool,
    tools: list[JsonValue],
    tool_choice: JsonValue,
) -> None:
    fake_relay.events = _success_events()
    acquire = AsyncMock(wraps=grok_pool.acquire)
    reserve = AsyncMock(wraps=proxy_api._enforce_request_limits)
    admit = Mock(wraps=proxy_api.try_claim_source_admission)
    monkeypatch.setattr(grok_pool, "acquire", acquire)
    monkeypatch.setattr(proxy_api, "_enforce_request_limits", reserve)
    monkeypatch.setattr(proxy_api, "try_claim_source_admission", admit)
    key_id, headers = grok_key

    response = await async_client.post(route, headers=headers, json=_request_body(stream, tools, tool_choice))

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error["code"] == "grok_tool_choice_unavailable"
    assert error["type"] == "invalid_request_error"
    assert error["param"] == "tool_choice"
    private_values = (_FUNCTION, _UNDECLARED_FUNCTION, _INSTRUCTIONS, _INPUT, _DESCRIPTION)
    assert not any(value in response.text for value in private_values), "request data leaked in the error envelope"
    admit.assert_not_called()
    reserve.assert_not_called()
    acquire.assert_not_called()
    assert fake_relay.started == 0
    assert await _reservations(key_id) == []


async def test_grok_accepts_exact_function_tool_choice(
    async_client: AsyncClient,
    grok_key: tuple[str, dict[str, str]],
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    route: str,
    stream: bool,
) -> None:
    fake_relay.events = _success_events()
    key_id, headers = grok_key
    tool_choice: JsonValue = {"type": "function", "name": _FUNCTION}

    response = await async_client.post(
        route, headers=headers, json=_request_body(stream, _TOOLS_WITH_SEARCH, tool_choice)
    )

    assert response.status_code == 200
    if stream:
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
        (result,) = [event["response"] for event in events if event.get("type") == "response.completed"]
    else:
        assert response.headers["content-type"].startswith("application/json")
        result = response.json()
    assert isinstance(result, dict)
    assert result["status"] == "completed"
    assert result["model"] == _PUBLIC
    assert fake_relay.started == fake_relay.finished == 1
    assert fake_relay.calls[0].payload["tool_choice"] == tool_choice
    assert fake_relay.calls[0].payload["tools"] == [_FUNCTION_TOOL]
    assert [reservation.status for reservation in await _reservations(key_id)] == ["finalized"]
