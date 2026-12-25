import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, RequestReceived, StreamEnded

from app.core.clients.native_egress import NativeHttp2BidiRequest, SubprocessNativeEgressClient
from tests.integration.test_native_sse_egress import _local_h2_tls

pytestmark = pytest.mark.integration


@pytest.fixture
async def native_worker() -> AsyncIterator[SubprocessNativeEgressClient]:
    helper_value = os.environ.get("CODEX_LB_NATIVE_EGRESS_TEST_BINARY")
    if not helper_value:
        pytest.skip("set CODEX_LB_NATIVE_EGRESS_TEST_BINARY to run the native HTTP/2 bidi wire probe")
    helper = Path(helper_value)
    if not helper.is_file():
        pytest.fail(f"native worker is missing: {helper}")
    client = SubprocessNativeEgressClient(helper)
    try:
        yield client
    finally:
        await client.aclose()


async def test_native_http2_bidi_end_to_end(
    native_worker: SubprocessNativeEgressClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = H2Connection(H2Configuration(client_side=False))
        stream_id = None
        try:
            assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == "h2"
            connection.initiate_connection()
            writer.write(connection.data_to_send())
            await writer.drain()
            ended = False
            while not ended:
                data = await reader.read(65536)
                if not data:
                    return
                events = connection.receive_data(data)
                for event in events:
                    if isinstance(event, RequestReceived):
                        stream_id = event.stream_id
                        connection.send_headers(
                            stream_id,
                            [(":status", "200"), ("content-type", "application/connect+proto")],
                        )
                    elif isinstance(event, DataReceived):
                        connection.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                        if event.data == b"initial":
                            connection.send_data(event.stream_id, b"first")
                        elif event.data == b"next":
                            connection.send_data(event.stream_id, event.data)
                    elif isinstance(event, StreamEnded):
                        connection.end_stream(event.stream_id)
                        ended = True
                writer.write(connection.data_to_send())
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=_local_h2_tls(tmp_path, monkeypatch))
    async with server:
        port = server.sockets[0].getsockname()[1]
        stream = await native_worker.http2_bidi(
            NativeHttp2BidiRequest(
                url=f"https://localhost:{port}/agent.v1.AgentService/Run",
                headers={"content-type": "application/connect+proto"},
                body=b"initial",
                connect_timeout_seconds=5.0,
            )
        )
        await stream.send_bytes(b"next")
        await stream.finish()
        assert [chunk async for chunk in stream.iter_bytes()] == [b"first", b"next"]
    assert not native_worker._streams
