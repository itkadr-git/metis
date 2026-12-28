from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from app.core.clients import cursor_browser as sdk

pytestmark = pytest.mark.unit
URL = (
    "https://cursor.com/loginDeepControl?challenge="
    + "A" * 43
    + "&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk"
)


def _command(tmp_path: Path, code: str) -> tuple[str, ...]:
    script = tmp_path / "fixture.py"
    script.write_text("import json, os, sys, time\n" + code)
    return sys.executable, "-I", str(script)


def _message(data: object) -> str:
    return f"print({json.dumps(data)!r}, flush=True)\n"


async def test_helper_framing_keeps_credential_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "ambient")
    monkeypatch.setenv("NODE_OPTIONS", "untrusted")
    cmd = _command(
        tmp_path,
        "assert not any(k in os.environ for k in ('CURSOR_API_KEY','NODE_OPTIONS'))\n"
        + _message({"verificationUrl": URL})
        + _message({"apiKey": "synthetic-grant", "apiKeyExpiresAtMs": 4_102_444_800_000}),
    )
    links: list[str] = []
    grant = await sdk.login(links.append, command=cmd)
    assert links == [URL] and grant.api_key == "synthetic-grant"
    assert "synthetic-grant" not in repr(grant)


@pytest.mark.parametrize(
    "link",
    [
        URL.replace("https:", "http:"),
        URL.replace("cursor.com", "cursor.com.example.org"),
        URL.replace("cursor.com", "spoof@cursor.com"),
        URL.replace("cursor.com", "cursor.com:8443"),
        URL.replace("DeepControl", "DeepControl/other"),
        URL.replace("mode=login", "mode=other"),
        URL + "&mode=login",
        URL + "&url=other",
        URL + "#extra",
        URL + "\n",
        URL.replace("challenge=", "challenge=%0A"),
        "not a link",
    ],
)
def test_only_sdk_approval_url_is_forwarded(link: str) -> None:
    with pytest.raises(sdk.CursorLoginFailed):
        sdk.approval_url(link)


@pytest.mark.parametrize(
    "result",
    [
        {"apiKey": "", "apiKeyExpiresAtMs": 4_102_444_800_000},
        {"apiKey": "synthetic-grant\n", "apiKeyExpiresAtMs": 4_102_444_800_000},
        {"apiKey": "synthetic-grant", "apiKeyExpiresAtMs": 1},
        {"apiKey": "synthetic-grant", "apiKeyExpiresAtMs": True},
        {"apiKey": "synthetic-grant"},
        {"other": "synthetic-grant"},
        {"apiKey": "synthetic-grant" * 8000, "apiKeyExpiresAtMs": 4_102_444_800_000},
    ],
    ids=["empty", "control", "expired", "bool", "missing-expiry", "invalid", "oversized"],
)
async def test_malformed_grant_is_never_returned(
    result: dict[str, str | int], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cmd = _command(tmp_path, _message({"verificationUrl": URL}) + _message(result))
    with pytest.raises(sdk.CursorLoginFailed) as exc:
        await sdk.login(lambda _: None, command=cmd)
    assert "synthetic-grant" not in str(exc.value) + caplog.text
    assert URL not in str(exc.value) + caplog.text


async def test_cancellation_reaps_the_specific_helper(tmp_path: Path) -> None:
    pid_path = tmp_path / "pid"
    code = (
        f"with open({str(pid_path)!r}, 'w') as f: f.write(str(os.getpid()))\n"
        + _message({"verificationUrl": URL})
        + "time.sleep(30)\n"
    )
    notified = asyncio.Event()
    task = asyncio.create_task(sdk.login(lambda _: notified.set(), command=_command(tmp_path, code)))
    try:
        await asyncio.wait_for(notified.wait(), 4)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert not Path("/proc", pid_path.read_text()).exists()


async def test_unavailable_runtime_is_safe(tmp_path: Path) -> None:
    with pytest.raises(sdk.CursorLoginUnavailable) as exc:
        await sdk.login(lambda _: pytest.fail("unexpected URL"), command=(str(tmp_path / "missing"),))
    assert str(tmp_path) not in str(exc.value)
