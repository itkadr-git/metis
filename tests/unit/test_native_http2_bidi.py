import asyncio
import base64
import json
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from app.core.clients import native_egress as native_egress_module
from app.core.clients.native_egress import (
    NativeEgressProtocolError,
    NativeEgressTransportError,
    NativeEgressUnavailable,
    NativeHttp2BidiRequest,
    SubprocessNativeEgressClient,
)


def _write_helper(path: Path, body: str, *, capabilities: list[str] | None = None) -> None:
    advertised = (
        capabilities
        if capabilities is not None
        else sorted(native_egress_module._REQUIRED_NATIVE_CAPABILITIES | {"http2_bidi_v1"})
    )
    path.write_text(
        f"""#!{sys.executable}
import json
import sys
hello = json.loads(sys.stdin.readline())
print(json.dumps({{"type":"server_hello","protocol_version":1,"capabilities":{advertised!r}}}), flush=True)
{body}
""",
        encoding="utf-8",
    )
    path.chmod(0o700)


async def _wait_for_command_types(path: Path, expected: list[str]) -> list[dict[str, object]]:
    async with asyncio.timeout(2.0):
        while True:
            if path.exists():
                try:
                    commands = json.loads(path.read_text())
                except json.JSONDecodeError:
                    commands = []
                if [command["type"] for command in commands] == expected:
                    return commands
            await asyncio.sleep(0.01)


async def test_http2_bidi_open_send_finish_and_chunks(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""import base64
commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({{
            "type":"http2_bidi_head", "request_id":request_id, "status":200,
            "headers":[["content-type","application/connect+proto"]],
        }}), flush=True)
        print(json.dumps({{
            "type":"http2_bidi_chunk", "request_id":request_id,
            "data":base64.b64encode(b"first").decode(),
        }}), flush=True)
    elif kind == "http2_bidi_send_bytes":
        print(json.dumps({{
            "type":"http2_bidi_sent", "request_id":request_id, "command_id":command["command_id"],
        }}), flush=True)
        print(json.dumps({{"type":"http2_bidi_chunk","request_id":request_id,"data":command["data"]}}), flush=True)
    elif kind == "http2_bidi_finish":
        print(json.dumps({{
            "type":"http2_bidi_sent", "request_id":request_id, "command_id":command["command_id"],
        }}), flush=True)
        print(json.dumps({{"type":"http2_bidi_end","request_id":request_id}}), flush=True)
    elif kind == "cancel":
        print(json.dumps({{"type":"cancelled","request_id":request_id}}), flush=True)
with open({str(log)!r}, "w") as target:
    json.dump(commands, target)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(
            url="https://example.test/agent.v1.AgentService/Run",
            headers={"content-type": "application/connect+proto"},
            body=b"initial",
            connect_timeout_seconds=2.0,
        )
    )
    assert stream.status == 200
    await stream.send_bytes(b"next")
    await stream.finish()
    assert [chunk async for chunk in stream.iter_bytes()] == [b"first", b"next"]
    await client.aclose()

    commands = json.loads(log.read_text())
    assert [command["type"] for command in commands] == [
        "http2_bidi_open",
        "http2_bidi_send_bytes",
        "http2_bidi_finish",
    ]
    assert base64.b64decode(commands[0]["body"]) == b"initial"
    assert base64.b64decode(commands[1]["data"]) == b"next"


async def test_http2_bidi_rejects_old_helper(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    capabilities = sorted(native_egress_module._REQUIRED_NATIVE_CAPABILITIES)
    _write_helper(helper, "sys.stdin.read()\n", capabilities=capabilities)
    client = SubprocessNativeEgressClient(helper)
    with pytest.raises(NativeEgressUnavailable, match="does not support HTTP/2"):
        await client.http2_bidi(
            NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
        )
    await client.aclose()


async def test_http2_bidi_setup_error_does_not_close_stream(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
    elif kind == "http2_bidi_send_bytes":
        print(json.dumps({
            "type":"http2_bidi_error", "request_id":request_id, "command_id":command["command_id"],
            "message":"native HTTP/2 command rejected", "failure_phase":"setup",
            "retryable_same_contract":False, "is_tls_verification_failure":False,
        }), flush=True)
    elif kind == "http2_bidi_finish":
        print(json.dumps({
            "type":"http2_bidi_sent", "request_id":request_id, "command_id":command["command_id"],
        }), flush=True)
        print(json.dumps({"type":"http2_bidi_end","request_id":request_id}), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type":"cancelled","request_id":request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    with pytest.raises(NativeEgressTransportError, match="command rejected"):
        await stream.send_bytes(b"data")
    await stream.finish()
    assert [chunk async for chunk in stream.iter_bytes()] == []
    await client.aclose()


async def test_http2_bidi_rejects_invalid_chunk_and_cleans_up(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
        print(json.dumps({"type":"http2_bidi_chunk","request_id":request_id,"data":"%%%"}), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type":"cancelled","request_id":request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    with pytest.raises(NativeEgressProtocolError, match="invalid base64"):
        assert [chunk async for chunk in stream.iter_bytes()] == []
    assert not client._streams
    assert process is not None and process.returncode is None
    await client.aclose()


async def test_http2_bidi_close_cancels_before_unregistering(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({{"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}}), flush=True)
    elif kind == "cancel":
        print(json.dumps({{"type":"cancelled","request_id":request_id}}), flush=True)
with open({str(log)!r}, "w") as target:
    json.dump(commands, target)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    await asyncio.wait_for(stream.aclose(), timeout=0.5)
    assert not client._streams
    await client.aclose()
    commands = json.loads(log.read_text())
    assert [command["type"] for command in commands] == ["http2_bidi_open", "cancel"]


async def test_http2_bidi_open_cleanup_survives_repeated_cancellation(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    with open({str(log)!r}, "w") as target:
        json.dump(commands, target)
    if command["type"] == "cancel":
        print(json.dumps({{"type":"cancelled","request_id":command["request_id"]}}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    opening = asyncio.create_task(
        client.http2_bidi(NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=5.0))
    )
    await _wait_for_command_types(log, ["http2_bidi_open"])
    await client._write_lock.acquire()
    opening.cancel()
    await asyncio.sleep(0)
    opening.cancel()
    client._write_lock.release()
    with pytest.raises(asyncio.CancelledError):
        await opening
    await client.aclose()
    commands = await _wait_for_command_types(log, ["http2_bidi_open", "cancel"])
    assert len(commands) == 2


async def test_http2_bidi_cancelled_finish_is_not_replayed(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    with open({str(log)!r}, "w") as target:
        json.dump(commands, target)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({{"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}}), flush=True)
    elif kind == "cancel":
        print(json.dumps({{"type":"cancelled","request_id":request_id}}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    finishing = asyncio.create_task(stream.finish())
    await _wait_for_command_types(log, ["http2_bidi_open", "http2_bidi_finish"])
    finishing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finishing
    await stream.finish()
    await stream.aclose()
    commands = await _wait_for_command_types(log, ["http2_bidi_open", "http2_bidi_finish", "cancel"])
    assert len(commands) == 3


async def test_http2_bidi_early_end_fails_pending_as_transport(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    with open({str(log)!r}, "w") as target:
        json.dump(commands, target)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({{"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}}), flush=True)
    elif kind == "http2_bidi_send_bytes":
        print(json.dumps({{"type":"http2_bidi_chunk","request_id":request_id,"data":"YW5zd2Vy"}}), flush=True)
        print(json.dumps({{"type":"http2_bidi_end","request_id":request_id}}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    sending = asyncio.create_task(stream.send_bytes(b"data"))
    await _wait_for_command_types(log, ["http2_bidi_open", "http2_bidi_send_bytes"])
    with pytest.raises(NativeEgressTransportError, match="before command acknowledgement") as exc:
        await sending
    assert exc.value.failure_phase == "end"
    assert [chunk async for chunk in stream.iter_bytes()] == [b"answer"]
    await client.aclose()


async def test_http2_bidi_cancel_timeout_completes_bounded_cleanup(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    with pytest.raises(NativeEgressTransportError, match="not acknowledged"):
        await stream.aclose()
    assert not client._streams
    await client.aclose()


async def test_http2_bidi_head_timeout_is_not_retryable(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(helper, "sys.stdin.read()\n")
    client = SubprocessNativeEgressClient(helper)
    with pytest.raises(NativeEgressTransportError, match="response head timed out") as exc:
        await client.http2_bidi(
            NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=0.05)
        )
    assert exc.value.failure_phase == "timeout"
    assert exc.value.retryable_same_contract is False
    await client.aclose()


async def test_http2_bidi_cancel_dispatch_timeout_completes_bounded_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.05)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    if command["type"] == "http2_bidi_open":
        print(json.dumps({
            "type":"http2_bidi_head", "request_id":command["request_id"], "status":200, "headers":[],
        }), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    await client._write_lock.acquire()
    closing = asyncio.create_task(stream.aclose())
    with pytest.raises(NativeEgressTransportError, match="command dispatch timed out"):
        await closing
    client._write_lock.release()
    assert not client._streams
    assert process is not None and process.returncode is not None
    await client.aclose()


async def test_http2_bidi_close_preserves_caller_cancellation(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type":"cancelled","request_id":request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    await client._write_lock.acquire()
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0)
    closing.cancel()
    client._write_lock.release()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert not client._streams
    await client.aclose()


async def test_http2_bidi_close_cancellation_wins_over_ack_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.05)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    if command["type"] == "http2_bidi_open":
        print(json.dumps({
            "type":"http2_bidi_head", "request_id":command["request_id"], "status":200, "headers":[],
        }), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    await client._write_lock.acquire()
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0)
    closing.cancel()
    client._write_lock.release()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert not client._streams
    await client.aclose()


async def test_http2_bidi_close_cancellation_during_ack_wait_is_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.05)
    helper = tmp_path / "helper"
    log = tmp_path / "commands.json"
    _write_helper(
        helper,
        f"""commands = []
for line in sys.stdin:
    command = json.loads(line)
    commands.append(command)
    with open({str(log)!r}, "w") as target:
        json.dump(commands, target)
    if command["type"] == "http2_bidi_open":
        print(json.dumps({{
            "type":"http2_bidi_head", "request_id":command["request_id"], "status":200, "headers":[],
        }}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    closing = asyncio.create_task(stream.aclose())
    await _wait_for_command_types(log, ["http2_bidi_open", "cancel"])
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert not client._streams
    await client.aclose()


async def test_http2_bidi_close_does_not_replay_previously_handled_cancellation(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type":"cancelled","request_id":request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )

    started = asyncio.Event()

    async def close_after_handled_cancel() -> None:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            pass
        await stream.aclose()

    closing = asyncio.create_task(close_after_handled_cancel())
    await started.wait()
    closing.cancel()
    await closing
    assert stream._completed
    await client.aclose()


async def test_http2_bidi_close_cancellation_wins_over_dispatch_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.05)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    if command["type"] == "http2_bidi_open":
        print(json.dumps({
            "type":"http2_bidi_head", "request_id":command["request_id"], "status":200, "headers":[],
        }), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    await client._write_lock.acquire()
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    client._write_lock.release()
    assert not client._streams
    await client.aclose()


async def test_http2_bidi_cancellation_during_fallback_still_finishes_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.01)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    request_id = command["request_id"]
    if command["type"] == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    original_abort = client._abort_request

    async def slow_abort(
        request_id: str, generation: int, events: asyncio.Queue[dict[str, object] | BaseException]
    ) -> bool:
        await asyncio.sleep(0.02)
        return await original_abort(request_id, generation, events)

    monkeypatch.setattr(client, "_abort_request", slow_abort)
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0.02)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert not client._streams
    assert stream._completed
    await client.aclose()


async def test_http2_bidi_successful_cancel_retry_keeps_worker_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
    elif kind == "cancel":
        print(json.dumps({"type":"cancelled","request_id":request_id}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    original_send = client._send_command
    attempts = 0

    async def fail_first(process: asyncio.subprocess.Process, generation: int, command: Mapping[str, object]) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise NativeEgressTransportError("first cancel failed", is_dispatch_timeout=True)
        await original_send(process, generation, command)

    monkeypatch.setattr(client, "_send_command", fail_first)
    with pytest.raises(NativeEgressTransportError, match="first cancel failed"):
        await stream.aclose()
    assert not client._streams
    assert process is not None and process.returncode is None
    await client.aclose()


async def test_http2_bidi_ack_timeout_failed_retry_stops_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.01)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    request_id = command["request_id"]
    if command["type"] == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    original_send = client._send_command
    attempts = 0

    async def fail_retry(process: asyncio.subprocess.Process, generation: int, command: Mapping[str, object]) -> None:
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            raise NativeEgressTransportError("retry failed", is_dispatch_timeout=True)
        await original_send(process, generation, command)

    monkeypatch.setattr(client, "_send_command", fail_retry)
    with pytest.raises(NativeEgressTransportError, match="not acknowledged"):
        await stream.aclose()
    assert not client._streams
    assert process is not None and process.returncode is not None
    await client.aclose()


async def test_http2_bidi_local_pump_failure_is_not_cancel_ack(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
        print(json.dumps({"type":"http2_bidi_chunk","request_id":request_id,"data":"%%%"}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    await stream._pump_task
    with pytest.raises(NativeEgressTransportError, match="not acknowledged"):
        await stream.aclose()
    assert not client._streams
    assert process is not None and process.returncode is not None
    await client.aclose()


async def test_http2_bidi_completed_pump_cancellation_still_stops_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
        print(json.dumps({"type":"http2_bidi_chunk","request_id":request_id,"data":"%%%"}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    await stream._pump_task
    original_stop = native_egress_module._stop_process

    async def slow_stop(process: asyncio.subprocess.Process) -> None:
        await asyncio.sleep(0.02)
        await original_stop(process)

    monkeypatch.setattr(native_egress_module, "_stop_process", slow_stop)

    async def consume() -> list[bytes]:
        return [chunk async for chunk in stream.iter_bytes()]

    closing = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert not client._streams
    assert process is not None and process.returncode is not None
    await client.aclose()


async def test_http2_bidi_setup_command_error_is_not_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_egress_module, "_NATIVE_CANCEL_TIMEOUT_SECONDS", 0.01)
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    kind = command["type"]
    request_id = command["request_id"]
    if kind == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
        print(json.dumps({"type":"http2_bidi_chunk","request_id":request_id,"data":"%%%"}), flush=True)
        print(
            json.dumps({
                "type":"http2_bidi_error","request_id":request_id,"command_id":"cmd-1",
                "message":"queue full","failure_phase":"setup","retryable_same_contract":False,
                "is_tls_verification_failure":False,
            }),
            flush=True,
        )
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    process = client._process
    with pytest.raises(NativeEgressTransportError, match="not acknowledged"):
        await stream.aclose()
    assert not client._streams
    assert process is not None and process.returncode is not None
    await client.aclose()


async def test_http2_bidi_cancel_request_exception_is_not_terminal(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    request_id = command["request_id"]
    if command["type"] == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    request_id = stream._request_id
    generation = stream._generation
    events = client._streams[request_id][1]
    events.put_nowait(NativeEgressTransportError("local queue failure"))

    assert await client._cancel_request(request_id, generation, events) is False
    await client.aclose()


async def test_http2_bidi_cancel_request_invalid_event_type_is_not_terminal(tmp_path: Path) -> None:
    helper = tmp_path / "helper"
    _write_helper(
        helper,
        """for line in sys.stdin:
    command = json.loads(line)
    request_id = command["request_id"]
    if command["type"] == "http2_bidi_open":
        print(json.dumps({"type":"http2_bidi_head","request_id":request_id,"status":200,"headers":[]}), flush=True)
""",
    )
    client = SubprocessNativeEgressClient(helper)
    stream = await client.http2_bidi(
        NativeHttp2BidiRequest(url="https://example.test", headers={}, connect_timeout_seconds=1.0)
    )
    request_id = stream._request_id
    generation = stream._generation
    events = client._streams[request_id][1]
    events.put_nowait({"type": []})

    assert await client._cancel_request(request_id, generation, events) is False
    await client.aclose()
