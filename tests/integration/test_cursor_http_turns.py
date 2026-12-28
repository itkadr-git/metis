from __future__ import annotations

import json
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.core.crypto import TokenEncryptor
from app.db.session import SessionLocal
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipIndex
from app.modules.proxy import api as proxy_api
from app.modules.proxy.service import ProxyService
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _read_key
from tests.integration.test_cursor_subscription_responses import _confirm_cursor_mapping, _create_cursor_source
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_responses import _drain, _reservations, _source_rows
from tests.unit.test_cursor_agent_wire import _fields
from tests.unit.test_cursor_runner import _b, _exec, _kv, _mcp, _outer
from tests.unit.test_cursor_serving import _end, _history_roots, _Stream, _text, _turn_end

pytestmark = pytest.mark.integration
_PATHS = ("/v1/responses", "/backend-api/codex/responses/")
_SCHEMA = {"type": "object", "properties": {"key": {"type": "string"}}}
_REQUEST = {
    "model": "cursor/code",
    "instructions": "Верни метку из результата инструмента.",
    "tools": [{"type": "function", "name": "lookup", "parameters": _SCHEMA}],
}


def _field(data: bytes, *numbers: int) -> bytes:
    for number in numbers:
        value = _fields(data)[number]
        assert isinstance(value, bytes)
        data = value
    return data


class _Peer(_Stream):
    def __init__(self) -> None:
        super().__init__()
        self.history: list[dict[str, Any]] = []
        self.context = b""
        self.root_count = 0
        self.conversation_id = b""
        self.action = ""

    async def send_bytes(self, data: bytes) -> None:
        await super().send_bytes(data)
        number, body = _outer(data)
        if number == 1:
            self.conversation_id = _field(body, 5)
            self.action = _field(body, 2, 1, 1, 1).decode()
            roots = _history_roots(data)
            self.root_count = len(roots)
            self.emit(_exec(10, b"", numeric_id=1, exec_id="context"))
            for i, root in enumerate(roots, 1):
                self.emit(_kv(2, _b(1, root), numeric_id=i))
            return
        if number == 2:
            self.context = _field(body, 10, 1, 1)
        elif number == 3:
            self.history.append(json.loads(_field(body, 2, 1)))
        else:
            return
        if not self.context or len(self.history) != self.root_count:
            return
        if not self.history:
            self.emit(_text("ready"), _turn_end(), _end())
        elif self.history[-1]["role"] == "tool":
            self.emit(_text(self.history[-1]["content"][0]["result"]), _turn_end(), _end())
        else:
            arguments = _b(2, _b(1, b"key") + _b(2, _b(3, b"value")))
            self.emit(_mcp(arguments=arguments) + _turn_end(), _end())


def _install_peer(monkeypatch: pytest.MonkeyPatch) -> list[_Peer]:
    peers: list[_Peer] = []

    async def open_agent(token: str, *, body: bytes, **kwargs: object) -> _Peer:
        assert token == "test-grant"
        peer = _Peer()
        peers.append(peer)
        await peer.send_bytes(body)
        return peer

    monkeypatch.setattr(
        proxy_api,
        "open_cursor_source_stream",
        partial(
            cursor_serving.open_cursor_source_stream,
            agent_opener=open_agent,
            route_resolver=AsyncMock(return_value=None),
            pool=ProviderServingPool(SessionLocal, TokenEncryptor()),
            ownership=CursorOwnershipIndex(),
        ),
    )
    return peers


@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("bridge", [False, True], ids=["http", "bridge"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_cursor_three_http_turns(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str, bridge: bool, stream: bool
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    _transport(monkeypatch, sticky=False, bridge=bridge)
    codex = Mock(side_effect=AssertionError("Cursor entered Codex routing"))
    monkeypatch.setattr(ProxyService, "stream_responses", codex)
    monkeypatch.setattr(ProxyService, "stream_http_responses", codex)
    peers = _install_peer(monkeypatch)
    keys = [await _key(async_client, [source_id], weeklyTokenLimit=100000) for _ in range(2)]
    markers = [uuid4().hex for _ in keys]
    histories: list[list[dict[str, Any]]] = [[], []]
    request_ids: list[list[str]] = [[], []]
    questions = ["Start.", "Look it up."]
    for turn in range(3):
        for i, key in enumerate(keys):
            history = histories[i]
            if turn < 2:
                history.append({"role": "user", "content": questions[turn]})
            else:
                history.append(
                    {"type": "function_call_output", "call_id": history[-1]["call_id"], "output": markers[i]}
                )
                if i == 1:
                    history.append({"role": "user", "content": "Use this result."})
            response = await async_client.post(
                path,
                headers={"Authorization": f"Bearer {key['key']}"},
                json={**_REQUEST, "input": history, "stream": stream},
            )
            result, events = _read_turn(response, stream=stream)
            assert result["model"] == "cursor/code" and result["status"] == "completed"
            assert markers[1 - i] not in response.text
            request_ids[i].append(result["id"])
            [item] = result["output"]
            history.append(item)
            peer = peers[-1]
            assert peer.closed and peer.conversation_id
            assert _field(peer.context, 16).decode() == _REQUEST["instructions"]
            assert _field(peer.context, 7, 1) == b"lookup" and json.loads(_field(peer.context, 7, 6)) == _SCHEMA
            if stream:
                assert [e["item"] for e in events if e["type"] == "response.output_item.done"] == [item]
            if turn == 0:
                assert peer.action == questions[0] and not peer.history
                assert item["content"][0]["text"] == "ready"
            elif turn == 1:
                assert peer.action == questions[1]
                assert [m["content"][0]["text"] for m in peer.history] == [questions[0], "ready"]
                assert (item["type"], item["call_id"], item["name"]) == ("function_call", "call-1", "lookup")
                assert json.loads(item["arguments"]) == {"key": "value"}
            else:
                assert [m["role"] for m in peer.history] == ["user", "assistant", "user", "assistant", "tool"]
                assert [m["content"][0]["text"] for m in peer.history[:3]] == [questions[0], "ready", questions[1]]
                identity = {"toolCallId": "call-1", "toolName": "lookup"}
                assert peer.history[3]["content"] == [{**identity, "type": "tool-call", "args": {"key": "value"}}]
                assert peer.history[4]["content"] == [{**identity, "type": "tool-result", "result": markers[i]}]
                assert peer.action == ("Use this result." if i else "Continue, using the tool results above.")
                assert item["type"] == "message" and item["content"][0]["text"] == markers[i]

    foreign = await async_client.post(
        path,
        headers={"Authorization": f"Bearer {keys[1]['key']}"},
        json={**_REQUEST, "input": "Continue.", "stream": stream, "previous_response_id": request_ids[0][-1]},
    )
    assert foreign.status_code == 400 and foreign.json()["error"]["code"] == "model_source_continuity_unsupported"
    assert markers[0] not in foreign.text
    assert len({p.conversation_id for p in peers}) == len(peers) == 6
    codex.assert_not_called()
    await _drain(async_client)
    logs = await _source_rows(source_id)
    assert len(logs) == 6
    for key, ids in zip(keys, request_ids, strict=True):
        rows = [r for r in logs if r.api_key_id == key["id"]]
        assert {r.request_id for r in rows} == set(ids) and len(set(ids)) == 3
        assert all(r.status == "success" and r.upstream_transport == "cursor_agent_v1_h2" for r in rows)
        reservations = await _reservations(key["id"])
        assert [(r.status, r.input_tokens, r.output_tokens) for r in reservations] == [("finalized", 10, 4)] * 3
        assert (await _read_key(async_client, key["id"]))["limits"][0]["currentValue"] == 42
    journal = await async_client.get("/api/request-logs", params={"model": "cursor/code"})
    assert journal.json()["total"] == 6 and all(marker not in journal.text for marker in markers)


@pytest.mark.parametrize("path", _PATHS)
async def test_cursor_rejects_bad_tool_history_before_reservation(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    key = await _key(async_client, [source_id], weeklyTokenLimit=100000)
    peers = _install_peer(monkeypatch)
    user = {"role": "user", "content": "Look it up."}
    call = {"type": "function_call", "call_id": "call-1", "name": "lookup", "arguments": "{}"}
    output = {"type": "function_call_output", "call_id": "call-1", "output": "result"}
    for items in (
        [output],
        [call],
        [call, {**output, "call_id": "other"}],
        [call, output, output],
        [call, call, output],
    ):
        response = await async_client.post(
            path, headers={"Authorization": f"Bearer {key['key']}"}, json={**_REQUEST, "input": [user, *items]}
        )
        assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_tool_call_history"
    assert not peers and not await _reservations(key["id"])
