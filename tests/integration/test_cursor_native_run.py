"""Exercise the subscription adapter through the packaged HTTP/2 worker on loopback."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, RequestReceived
from httpx import AsyncClient

from app.core.clients.cursor_agent_v1 import config
from app.core.clients.cursor_agent_v1.connect import ConnectDecoder
from app.core.clients.cursor_agent_v1.wire import decode_proto_fields
from app.core.clients.native_egress import NativeHttp2BidiRequest, SubprocessNativeEgressClient
from app.core.crypto import TokenEncryptor
from app.db.session import SessionLocal
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipIndex
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_api_key_source_policy import _key
from tests.integration.test_cursor_http_turns import _field
from tests.integration.test_cursor_subscription_responses import _confirm_cursor_mapping, _create_cursor_source
from tests.integration.test_grok_function_history import _read_turn
from tests.integration.test_grok_subscription_responses import _drain, _reservations, _source_rows
from tests.integration.test_native_http2_bidi import native_worker as native_worker
from tests.integration.test_native_sse_egress import _local_h2_tls
from tests.unit.test_cursor_runner import _exec
from tests.unit.test_cursor_serving import _end, _text, _turn_end

pytestmark = pytest.mark.integration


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
    tasks: set[asyncio.Task[None]] = set()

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

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        tasks.add(asyncio.create_task(serve(reader, writer)))

    server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=_local_h2_tls(tmp_path, monkeypatch))
    port = server.sockets[0].getsockname()[1]
    send = native_worker.http2_bidi

    async def loopback(request: NativeHttp2BidiRequest):
        assert request.url == f"https://agent.cursor.sh{config.CURSOR_AGENT_RUN_PATH}"
        assert request.proxy_url is None
        return await send(
            replace(request, url=f"https://localhost:{port}{config.CURSOR_AGENT_RUN_PATH}", connect_timeout_seconds=3)
        )

    monkeypatch.setattr(native_worker, "http2_bidi", loopback)
    monkeypatch.setattr(config, "discover_native_egress_client", lambda: native_worker)
    monkeypatch.setattr(config, "resolve_agent_base_url", AsyncMock(return_value="https://agent.cursor.sh"))
    monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda _: None)
    try:
        async with server, asyncio.timeout(10):
            response = await async_client.post(
                path,
                headers={"Authorization": f"Bearer {key['key']}"},
                json={"model": "cursor/code", "input": prompt, "instructions": instructions, "stream": stream},
            )
    finally:
        async with asyncio.timeout(5):
            await asyncio.gather(*tasks)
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
