"""Exercise the subscription adapter through the packaged HTTP/2 worker on loopback."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx2
import openai
import pytest
from fastapi import FastAPI
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.errors import ErrorCodes
from h2.events import DataReceived, RequestReceived, StreamReset
from httpx import AsyncClient

from app.core.clients.cursor_agent_v1 import config
from app.core.clients.cursor_agent_v1.connect import ConnectDecoder, frame_connect
from app.core.clients.cursor_agent_v1.wire import decode_proto_fields
from app.core.clients.native_egress import NativeHttp2BidiRequest, SubprocessNativeEgressClient
from app.core.crypto import TokenEncryptor
from app.db.session import SessionLocal
from app.dependencies import get_proxy_service_for_app
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipIndex
from app.modules.proxy.source_admission import get_source_bulkhead
from app.modules.proxy.source_dispatch import SourceStreamingResponse
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key, _read_key
from tests.integration.test_cursor_http_disconnect import _snapshot
from tests.integration.test_cursor_http_turns import _REQUEST, _field, _Peer
from tests.integration.test_cursor_subscription_responses import _confirm_cursor_mapping, _create_cursor_source
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_path import gateway as gateway
from tests.integration.test_grok_subscription_responses import _drain, _reservations, _source_rows
from tests.integration.test_native_http2_bidi import native_worker as native_worker
from tests.integration.test_native_sse_egress import _local_h2_tls
from tests.unit.test_cursor_runner import _exec
from tests.unit.test_cursor_serving import _end, _text, _turn_end

pytestmark = pytest.mark.integration


@asynccontextmanager
async def _loopback(
    native_worker: SubprocessNativeEgressClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    serve: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Coroutine[Any, Any, None]],
) -> AsyncGenerator[None]:
    async with asyncio.timeout(20), asyncio.TaskGroup() as tasks:

        def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            tasks.create_task(serve(reader, writer))

        server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=_local_h2_tls(tmp_path, monkeypatch))
        async with server:
            port = server.sockets[0].getsockname()[1]
            send = native_worker.http2_bidi

            async def loopback(request: NativeHttp2BidiRequest):
                assert request.url == f"https://agent.cursor.sh{config.CURSOR_AGENT_RUN_PATH}"
                assert request.proxy_url is None
                url = f"https://localhost:{port}{config.CURSOR_AGENT_RUN_PATH}"
                return await send(replace(request, url=url, connect_timeout_seconds=3))

            monkeypatch.setattr(native_worker, "http2_bidi", loopback)
            monkeypatch.setattr(config, "discover_native_egress_client", lambda: native_worker)
            monkeypatch.setattr(config, "resolve_agent_base_url", AsyncMock(return_value="https://agent.cursor.sh"))
            monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda _: None)
            yield


@pytest.mark.parametrize("path,stream", [("/v1/responses", False), ("/backend-api/codex/responses/", True)])
@pytest.mark.parametrize("early_headers", [False, True], ids=["read-run-first", "headers-first"])
async def test_cursor_http_one_initial_run(
    native_worker: SubprocessNativeEgressClient,
    async_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    stream: bool,
    early_headers: bool,
) -> None:
    monkeypatch.setattr(cursor_serving, "_pool", ProviderServingPool(SessionLocal, TokenEncryptor()))
    ownership = CursorOwnershipIndex()
    monkeypatch.setattr(cursor_serving, "_ownership", ownership)
    await _enable_api_key_auth(async_client)
    source_id = await _create_cursor_source(async_client)
    await _confirm_cursor_mapping(async_client, monkeypatch)
    key = await _key(async_client, [source_id], weeklyTokenLimit=100_000)
    prompt = "a" * 70_000
    instructions = "Respond with a short message."
    seen: list[int] = []
    heads: list[int] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        h2 = H2Connection(H2Configuration(client_side=False))
        decoder = ConnectDecoder()
        headers = [(":status", "200"), ("content-type", "application/connect+proto")]
        try:
            assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == "h2"
            h2.initiate_connection()
            writer.write(h2.data_to_send())
            await writer.drain()
            while data := await reader.read(65_536):
                for event in h2.receive_data(data):
                    if isinstance(event, RequestReceived):
                        heads.append(event.stream_id)
                        request_headers = dict(event.headers)
                        assert request_headers[b":path"] == config.CURSOR_AGENT_RUN_PATH.encode()
                        assert request_headers[b"content-type"] == b"application/connect+proto"
                        if early_headers:
                            h2.send_headers(event.stream_id, headers)
                    elif isinstance(event, DataReceived):
                        h2.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                        for frame in decoder.feed(event.data):
                            ((kind, _, body),) = decode_proto_fields(frame.payload)
                            assert isinstance(body, bytes)
                            seen.append(kind)
                            if seen == [1]:
                                assert _field(body, 3, 1) == b"cursor-agent-v1"
                                assert _field(body, 2, 1, 1, 1) == prompt.encode()
                                (handle,) = ownership._claims
                                assert _field(body, 5) == ownership._items[handle].upstream_uuid.encode()
                                if not early_headers:
                                    h2.send_headers(event.stream_id, headers)
                                context = _exec(10, b"", numeric_id=1, exec_id="context")
                                h2.send_data(event.stream_id, context[:3])
                                h2.send_data(event.stream_id, context[3:])
                            else:
                                assert seen == [1, 2]
                                assert _field(body, 10, 1, 1, 16) == instructions.encode()
                                h2.send_data(event.stream_id, _text("from h2") + _turn_end() + _end(), end_stream=True)
                writer.write(h2.data_to_send())
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with _loopback(native_worker, tmp_path, monkeypatch, serve), asyncio.timeout(10):
        response = await async_client.post(
            path,
            headers={"Authorization": f"Bearer {key['key']}"},
            json={"model": "cursor/code", "input": prompt, "instructions": instructions, "stream": stream},
        )
    assert len(heads) == 1, response.status_code
    assert not ownership._active and not ownership._claims
    assert seen == [1, 2], (response.status_code, seen)
    result, _ = _read_turn(response, stream=stream)
    assert result["output"][0]["content"][0]["text"] == "from h2"
    assert result["model"] == "cursor/code"
    await _drain(async_client)
    (row,) = await _source_rows(source_id)
    (reservation,) = await _reservations(key["id"])
    assert (row.status, row.input_tokens, row.output_tokens) == ("success", 10, 4)
    assert (reservation.status, reservation.input_tokens, reservation.output_tokens) == ("finalized", 10, 4)
    assert not native_worker._streams


async def _reply(peer: _Peer, payload: bytes) -> tuple[bytes, bool]:
    await peer.send_bytes(frame_connect(payload))
    chunks: list[bytes] = []
    while not peer.queue.empty():
        part = peer.queue.get_nowait()
        if part is None:
            return b"".join(chunks), True
        assert isinstance(part, bytes)
        chunks.append(part)
    return b"".join(chunks), False


class _ToolJourney:
    def __init__(self) -> None:
        self.runs: list[_Peer] = []
        self.cancelled = asyncio.Event()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        h2 = H2Connection(H2Configuration(client_side=False))
        decoder = ConnectDecoder()
        peer = _Peer()
        interrupted = False
        try:
            assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == "h2"
            h2.initiate_connection()
            writer.write(h2.data_to_send())
            await writer.drain()
            while data := await reader.read(65_536):
                for event in h2.receive_data(data):
                    if isinstance(event, RequestReceived):
                        assert dict(event.headers)[b":path"] == config.CURSOR_AGENT_RUN_PATH.encode()
                        self.runs.append(peer)
                        interrupted = len(self.runs) == 2
                        h2.send_headers(
                            event.stream_id, [(":status", "200"), ("content-type", "application/connect+proto")]
                        )
                    elif isinstance(event, StreamReset) and interrupted:
                        assert event.error_code == ErrorCodes.CANCEL
                        self.cancelled.set()
                        return
                    elif isinstance(event, DataReceived):
                        h2.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                        for frame in decoder.feed(event.data):
                            reply, final = await _reply(peer, frame.payload)
                            if interrupted and final:
                                h2.send_data(event.stream_id, _text("partial"))
                            elif reply:
                                h2.send_data(event.stream_id, reply, end_stream=final)
                writer.write(h2.data_to_send())
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


@pytest.mark.parametrize("prefix", ["/v1", "/backend-api/codex"])
async def test_sdk_reuses_tool_result_after_native_disconnect(
    gateway: AsyncClient,
    app_instance: FastAPI,
    native_worker: SubprocessNativeEgressClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
) -> None:
    monkeypatch.setattr(cursor_serving, "_pool", ProviderServingPool(SessionLocal, TokenEncryptor()))
    ownership = CursorOwnershipIndex()
    monkeypatch.setattr(cursor_serving, "_ownership", ownership)
    await _enable_api_key_auth(gateway)
    source_id = await _create_cursor_source(gateway)
    await _confirm_cursor_mapping(gateway, monkeypatch)
    key = await _key(gateway, [source_id], weeklyTokenLimit=100_000)
    service = get_proxy_service_for_app(app_instance)
    exited = asyncio.Event()
    respond = SourceStreamingResponse.__call__

    async def observe_exit(self, scope, receive, send):
        await respond(self, scope, receive, send)
        if scope["path"] == prefix + "/responses":
            exited.set()

    monkeypatch.setattr(SourceStreamingResponse, "__call__", observe_exit)
    journey = _ToolJourney()
    marker = uuid4().hex
    lookup = Mock(return_value=marker)
    request: dict[str, Any] = {
        **_REQUEST,
        "input": [
            {"role": "user", "content": "Start."},
            {"role": "assistant", "content": "ready"},
            {"role": "user", "content": "Look it up."},
        ],
    }
    async with (
        _loopback(native_worker, tmp_path, monkeypatch, journey.serve),
        httpx2.AsyncClient(trust_env=False) as http,
        openai.AsyncOpenAI(
            base_url=str(gateway.base_url.join(prefix)), api_key=key["key"], http_client=http, max_retries=0
        ) as client,
    ):
        first = await client.responses.create(**request, stream=False)
        assert first.status == "completed" and first.usage and first.usage.total_tokens == 14
        (call,) = first.output
        assert call.type == "function_call" and call.name == "lookup" and call.call_id == "call-1"
        result = lookup(**json.loads(call.arguments))
        request["input"].extend(
            [
                call.model_dump(mode="json", exclude_none=True),
                {"type": "function_call_output", "call_id": call.call_id, "output": result},
            ]
        )
        interrupted_id = None
        async with client.responses.stream(**request) as stream:
            async for event in stream:
                if event.type == "response.created":
                    interrupted_id = event.response.id
                assert event.type not in ("response.completed", "response.function_call_arguments.delta")
                if event.type == "response.output_text.delta":
                    assert event.delta == "partial"
                    break
            else:
                pytest.fail("Expected a partial answer before closing the SDK stream")
        assert interrupted_id
        await journey.cancelled.wait()
        await exited.wait()
        assert await service.drain_persistence_tasks(timeout_seconds=5)
        assert not ownership._active and not ownership._claims and not native_worker._streams
        assert get_source_bulkhead().in_flight(source_id) == 0
        before, logs, charged = await _snapshot(source_id, key["id"])
        assert len(logs) == len(before) == 2
        assert ("finalized", 10, 4) in before.values()
        (estimate,) = [item for item in before.values() if item[2] == 2048]
        assert estimate[0] == "finalized" and estimate[1] and estimate[1] > 0
        assert charged == 14 + estimate[1] + 2048

        exited.clear()
        async with client.responses.stream(**request) as retry:
            events = [event async for event in retry]
            final = await retry.get_final_response()
        await exited.wait()
        assert [e.delta for e in events if e.type == "response.output_text.delta"] == [marker]
        assert sum(e.type == "response.completed" for e in events) == 1
        assert not any(e.type.startswith("response.function_call_arguments.") for e in events)
        assert final.status == "completed" and final.output_text == marker
        assert final.usage and final.usage.total_tokens == 14
        assert [item.type for item in final.output] == ["message"]
        lookup.assert_called_once_with(key="value")

    start, cancelled, resumed = journey.runs
    assert len({run.conversation_id for run in journey.runs}) == 3
    assert start.action == "Look it up."
    assert cancelled.history == resumed.history
    assert resumed.action == cancelled.action == "Continue, using the tool results above."
    assert [m["role"] for m in resumed.history] == ["user", "assistant", "user", "assistant", "tool"]
    assert resumed.history[-1]["content"] == [
        {"type": "tool-result", "toolCallId": call.call_id, "toolName": call.name, "result": marker}
    ]
    assert not ownership._active and not ownership._claims and not native_worker._streams
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert await service.drain_persistence_tasks(timeout_seconds=5)
    after, recorded, total = await _snapshot(source_id, key["id"])
    assert len(recorded) == len(after) == 3
    assert before.items() <= after.items() and logs.items() <= recorded.items()
    (new_id,) = after.keys() - before.keys()
    assert after[new_id] == ("finalized", 10, 4)
    (account_ref,) = {entry[3] for entry in recorded.values()}
    assert account_ref
    assert total == charged + 14 == (await _read_key(gateway, key["id"]))["limits"][0]["currentValue"]
    journal = await gateway.get("/api/request-logs", params={"apiKeyId": key["id"]})
    assert journal.status_code == 200 and journal.json()["total"] == 3 and marker not in journal.text
    rows = {r["requestId"]: r for r in journal.json()["requests"]}
    assert len(rows) == 3 and set(rows) == {first.id, interrupted_id, final.id}
    for row in rows.values():
        assert (row["modelSourceId"], row["apiKeyId"], row["upstreamTransport"]) == (
            source_id,
            key["id"],
            "cursor_agent_v1_h2",
        )
    for rid in (first.id, final.id):
        assert (rows[rid]["status"], rows[rid]["usageOrigin"], rows[rid]["tokens"]) == ("ok", "provider", 14)
    stopped = rows[interrupted_id]
    assert (stopped["status"], stopped["usageOrigin"], stopped["errorCode"]) == (
        "cancelled",
        "estimated",
        "client_disconnected",
    )
    assert stopped["tokens"] is stopped["costUsd"] is None
