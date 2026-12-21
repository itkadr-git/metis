from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import aiohttp
import pytest

from app.modules.autologin.local import browser
from app.modules.autologin.local.browser import BrowserAgentClient
from app.modules.autologin.local.screens import FrameSnapshot, InputSnapshot, PageSnapshot, SwitchSnapshot
from app.modules.autologin.local.supervisor import BrowserControlError, BrowserHandle, BrowserWindowNotFound

_ORIGIN = "http://browser.invalid:7900"
_TOKEN = "fixture-attempt-token"


class _Stream:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    async def read(self, size: int) -> bytes:
        end = min(self.offset + size, len(self.data))
        chunk = self.data[self.offset : end]
        self.offset = end
        return chunk


@dataclass
class _Response:
    status: int
    content: _Stream
    content_type: str = "application/json"
    content_length: int | None = None


class _Session:
    def __init__(self, *responses: _Response | Exception) -> None:
        self.responses = iter(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.released = 0
        self.closed = False

    @asynccontextmanager
    async def request(self, method: str, url: str, **kwargs: Any) -> AsyncGenerator[_Response]:
        self.calls.append((method, url.removeprefix(_ORIGIN), kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        try:
            yield response
        finally:
            self.released += 1

    async def close(self) -> None:
        self.closed = True


def _json(payload: object, status: int = 200) -> _Response:
    return _Response(status, _Stream(json.dumps(payload).encode()))


def _jpeg(width: int, height: int) -> bytes:
    # Synthetic JPEG frame metadata, sufficient for the client's dimension check.
    return b"\xff\xd8\xff\xc0\x00\x0b\x08" + height.to_bytes(2) + width.to_bytes(2) + b"\x01\x01\x11\x00\xff\xd9"


def _client(session: _Session, **kwargs: Any) -> BrowserAgentClient:
    return BrowserAgentClient(_ORIGIN, _TOKEN, session=cast(aiohttp.ClientSession, session), **kwargs)


@pytest.mark.asyncio
async def test_screen_and_controls_preserve_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    jpeg = _jpeg(481, 301)
    session = _Session(
        _json(
            {
                "state": "ready",
                "step": "waiting_owner",
                "url": "https://auth.openai.com/path?private=yes",
                "title": "private page text",
            }
        ),
        _Response(200, _Stream(jpeg), "image/jpeg"),
        *(_json({"ok": True}) for _ in range(3)),
    )
    client: BrowserHandle = _client(session)
    monkeypatch.setattr(browser, "time", lambda: 200.0)

    assert await client.screen(481) == {
        "jpeg_b64": base64.b64encode(jpeg).decode("ascii"),
        "w": 481,
        "screen_w": 1280,
        "screen_h": 800,
        "state": "ready",
        "step": "waiting_owner",
        "url_host": "auth.openai.com",
        "ts": 200.0,
    }
    await client.click(1279, 799)
    await client.reload()
    await client.back()
    assert [(method, path) for method, path, _ in session.calls] == [
        ("GET", "/status"),
        ("GET", "/shot"),
        ("POST", "/click"),
        ("POST", "/reload"),
        ("POST", "/key"),
    ]
    assert session.calls[1][2]["params"] == {"w": 481, "q": 55}
    assert [call[2]["json"] for call in session.calls[2:]] == [{"x": 1279, "y": 799}, {}, {"key": "alt+Left"}]
    for _, _, kwargs in session.calls:
        assert kwargs["headers"]["Authorization"] == f"Bearer {_TOKEN}"
        assert kwargs["timeout"].total == 15
        assert kwargs["allow_redirects"] is False
        assert kwargs["auto_decompress"] is False
    assert _TOKEN not in repr(client)
    assert session.released == 5


@pytest.mark.asyncio
async def test_bad_dimensions_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "time", lambda: 200.0)
    session = _Session(_json({}), _Response(200, _Stream(_jpeg(960, 599)), "image/jpeg"))
    client = _client(session)
    for width in (479, 1281, True):
        with pytest.raises(ValueError, match="Invalid screenshot width"):
            await client.screen(width)
    for x, y in ((-1, 0), (0, -1), (1280, 0), (0, 800), (True, 0)):
        with pytest.raises(ValueError, match="outside the browser viewport"):
            await client.click(x, y)
    assert session.calls == []
    with pytest.raises(BrowserControlError, match="invalid screenshot"):
        await client.screen(960)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_goto", [False, True])
async def test_reload_falls_back_on_404(legacy_goto: bool) -> None:
    url = "https://auth.openai.com/codex/device?keep=value"
    responses = [_json({}, 404), _json({"state": "ready", "url": url})]
    if legacy_goto:
        responses.append(_json({}, 404))
    responses.append(_json({"ok": True}))
    session = _Session(*responses)
    await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload", "/status", "/go"] + (["/goto"] if legacy_goto else [])
    assert all(call[2]["json"] == {"url": url} for call in session.calls[2:])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "",
        "about:blank",
        "http://auth.openai.com",
        "https://openai.com.example.invalid",
        "https://private@openai.com",
        "https://openai.com:8443",
        "https://openai.com\\@example.invalid",
    ],
)
async def test_reload_does_not_navigate_unsuitable_urls(url: str) -> None:
    session = _Session(_json({}, 404), _json({"state": "ready", "url": url}))
    with pytest.raises(BrowserControlError, match="cannot reload the current page"):
        await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload", "/status"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 503])
async def test_reload_rejection_does_not_read_error_body_or_fall_back(status: int) -> None:
    response = _json({"error": _TOKEN}, status)
    session = _Session(response)
    with pytest.raises(BrowserControlError, match="^Browser agent rejected the request$"):
        await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload"]
    assert response.content.offset == 0
    assert session.released == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shot", [False, True])
@pytest.mark.parametrize("known_length", [False, True])
async def test_bounded_success_response_reads(shot: bool, known_length: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "_MAX_JPEG_BYTES" if shot else "_MAX_JSON_BYTES", 10)
    response = _Response(
        200, _Stream(b"x" * 50), "image/jpeg" if shot else "application/json", 50 if known_length else None
    )
    session = _Session(*([_json({})] if shot else []), response)
    with pytest.raises(BrowserControlError, match="response is too large"):
        await _client(session).screen(960)
    assert response.content.offset == (0 if known_length else 11)
    assert session.released == (2 if shot else 1)


@pytest.mark.asyncio
async def test_invalid_payloads_and_transport_errors_are_sanitized() -> None:
    session = _Session(
        _Response(200, _Stream(_TOKEN.encode())),
        _json({"ok": False, "error": _TOKEN}),
        aiohttp.ClientConnectionError(_TOKEN),
    )
    client = _client(session)
    for message in ("returned invalid JSON", "rejected the action", "request failed"):
        with pytest.raises(BrowserControlError, match=f"^Browser agent {message}$") as caught:
            await client.back()
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None


@pytest.mark.asyncio
async def test_close_releases_owned_resources_and_unblocks_waiters(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_json({"ok": True}))
    monkeypatch.setattr(browser.aiohttp, "ClientSession", lambda **kwargs: session)
    stops = 0

    async def stop() -> None:
        nonlocal stops
        stops += 1

    client = BrowserAgentClient(_ORIGIN, _TOKEN, stop=stop)
    await client.back()
    waiter = asyncio.create_task(client.wait())
    await asyncio.sleep(0)
    assert not waiter.done()
    await asyncio.gather(client.close(), client.close())
    await asyncio.wait_for(waiter, timeout=1)
    assert session.closed
    assert stops == 1
    with pytest.raises(BrowserWindowNotFound):
        await client.back()
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_wait_observes_launcher_exit_and_close_keeps_borrowed_session() -> None:
    session = _Session()
    stopped = asyncio.Event()
    client = _client(session, stopped=stopped)
    stopped.set()
    await asyncio.wait_for(client.wait(), timeout=1)
    await client.close()
    assert not session.closed
    with pytest.raises(BrowserWindowNotFound):
        await client.reload()


@pytest.mark.asyncio
async def test_stop_error_is_sanitized_and_unblocks_wait() -> None:
    async def stop() -> None:
        raise OSError(_TOKEN)

    client = _client(_Session(), stop=stop)
    with pytest.raises(BrowserControlError, match="^Browser agent close failed$") as caught:
        await client.close()
    assert caught.value.__context__ is None
    await asyncio.wait_for(client.wait(), timeout=1)
    await client.close()


@pytest.mark.asyncio
async def test_snapshot_maps_legacy_page_fields() -> None:
    session = _Session(
        _json(
            {
                "url": "https://auth.openai.com/log-in",
                "title": "Sign in",
                "text": "Welcome\nSign in",
                "inputs": [
                    {
                        "type": "password",
                        "name": "pass",
                        "id": "p",
                        "ac": "current-password",
                        "im": "text",
                        "ph": "Password",
                        "aria": "Enter password",
                        "disabled": True,
                        "filled": True,
                        "value": _TOKEN,
                    }
                ],
                "switches": [{"label": "Device sign-in", "checked": True, "disabled": False}],
                "frames": ["https://example.invalid/frame"],
                "buttons": ["Continue"],
                "hasPrompt": True,
                "combos": 2,
                "busy": True,
                "ready": "complete",
            }
        ),
        _json({}),
    )
    client = _client(session)
    assert await client.snapshot() == PageSnapshot(
        url="https://auth.openai.com/log-in",
        title="Sign in",
        text="Welcome\nSign in",
        inputs=(
            InputSnapshot(
                "password", "pass", "p", "current-password", "text", "Password", "Enter password", True, filled=True
            ),
        ),
        switches=(SwitchSnapshot("Device sign-in", True),),
        frames=(FrameSnapshot("https://example.invalid/frame"),),
        buttons=("Continue",),
        has_prompt=True,
        combos=2,
        busy=True,
        ready="complete",
    )
    assert await client.snapshot() == PageSnapshot()
    assert [(method, path) for method, path, _ in session.calls] == [("GET", "/page")] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"url": 42},
        {"inputs": {}},
        {"inputs": [{"disabled": "false"}]},
        {"inputs": [{"filled": "false"}]},
        {"switches": [{}]},
        {"frames": [False]},
        {"buttons": [None]},
        {"hasPrompt": 1},
        {"combos": True},
        {"combos": -1},
        {"ready": _TOKEN},
    ],
)
async def test_snapshot_rejects_malformed_fields_with_fixed_error(payload: object) -> None:
    session = _Session(_json(payload))
    with pytest.raises(BrowserControlError, match="^Browser agent returned an invalid page snapshot$") as error:
        await _client(session).snapshot()
    assert error.value.__context__ is None
    assert session.released == 1


@pytest.mark.asyncio
async def test_snapshot_bounds_fields_and_uses_a_separate_body_limit() -> None:
    large = _json(
        {
            "text": "x" * 5000,
            "inputs": [{"name": "n" * 300}] * 140,
            "buttons": ["b" * 90] * 45,
            "switches": [{"label": "s" * 180}] * 140,
            "frames": ["f" * 4200] * 12,
            "combos": 500,
        }
    )
    oversized = _Response(200, _Stream(b"x" * (browser._MAX_PAGE_BYTES + 100)))
    large_control = _json({"ok": True, "extra": "x" * browser._MAX_JSON_BYTES})
    session = _Session(large, oversized, large_control)
    client = _client(session)
    page = await client.snapshot()
    assert page.text == "x" * 4000
    assert len(page.inputs) == len(page.switches) == page.combos == 128
    assert page.inputs[-1].name == "n" * 256
    assert page.switches[-1].label == "s" * 160
    assert page.buttons == ("b" * 80,) * 40
    assert page.frames == (FrameSnapshot("f" * 4096),) * 10
    with pytest.raises(BrowserControlError, match="response is too large"):
        await client.snapshot()
    assert oversized.content.offset == browser._MAX_PAGE_BYTES + 1
    with pytest.raises(BrowserControlError, match="response is too large"):
        await client.submit()
    assert large_control.content.offset == browser._MAX_JSON_BYTES + 1


@pytest.mark.asyncio
async def test_dispatches_sign_in_controls_and_preserves_false_results() -> None:
    session = _Session(*(_json({"ok": result}) for result in (True, False, True, False, True, False, True, True, True)))
    client = _client(session)
    url = "https://auth.openai.com/codex/device"
    await client.goto(url)
    assert await client.wait_ready() is False
    assert await client.click_texts(("Continue", "Продолжить")) is True
    assert await client.focus("password") is False
    await client.type_text("fixture text")
    assert await client.submit() is False
    await client.key("ctrl+a")
    await client.scroll(-900)
    assert await client.click_switch("Device sign-in") is True
    assert [(method, path, kw["json"], kw["params"]) for method, path, kw in session.calls] == [
        ("POST", "/goto", {"url": url}, None),
        ("GET", "/ready", None, {"t": 15}),
        ("POST", "/clickbtn", {"texts": ["Continue", "Продолжить"]}, None),
        ("POST", "/focus", {"kind": "password"}, None),
        ("POST", "/type", {"text": "fixture text", "human": True}, None),
        ("POST", "/submit", {}, None),
        ("POST", "/key", {"key": "ctrl+a"}, None),
        ("POST", "/scroll", {"dy": -900}, None),
        ("POST", "/clickswitch", {"match": "Device sign-in"}, None),
    ]
    assert session.calls[1][2]["timeout"].total > 15
    assert session.calls[4][2]["timeout"].total == 30 + len("fixture text")


@pytest.mark.asyncio
async def test_navigation_audit_logs_only_hosts_after_acceptance(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=browser.__name__)
    session = _Session(_json({"ok": True}), _json({"error": "rejected"}, 400))
    client = _client(session)
    url = "https://auth.openai.com/codex/device?user_code=PRIVATE-DEVICE-CODE&private=yes"

    await client.goto(url)
    with pytest.raises(BrowserControlError):
        await client.goto("https://auth.openai.com/rejected?private=yes")

    assert "client=browser.invalid" in caplog.text
    assert "target_host=auth.openai.com" in caplog.text
    assert caplog.text.count("Autologin browser navigation accepted") == 1
    assert "/codex" not in caplog.text
    assert "PRIVATE-DEVICE-CODE" not in caplog.text
    assert "private=yes" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "arg"),
    [
        ("goto", "http://chatgpt.com"),
        ("goto", "https://chatgpt.com.example.invalid"),
        ("goto", "https://private@openai.com"),
        ("goto", "https://openai.com:8443"),
        ("goto", "https://example.invalid\\@openai.com"),
        ("goto", "about:blank"),
        ("click_texts", "Continue"),
        ("click_texts", []),
        ("click_texts", ["ok"] * 11),
        ("click_texts", [" "]),
        ("focus", "selector"),
        ("key", "alt+F4"),
        ("key", "Return BackSpace"),
        ("scroll", 1281),
        ("scroll", True),
        ("type_text", "x" * 257),
        ("type_text", "bad\ntext"),
        ("click_switch", "x" * 161),
    ],
)
async def test_invalid_sign_in_controls_fail_before_http(method: str, arg: object) -> None:
    session = _Session()
    with pytest.raises(ValueError, match="^Invalid browser"):
        await getattr(_client(session), method)(arg)
    assert session.calls == []


@pytest.mark.asyncio
async def test_action_result_requires_a_json_boolean() -> None:
    session = _Session(_json({"ok": 1, "error": _TOKEN}), _json({"state": "complete"}))
    client = _client(session)
    for action in (client.submit, client.wait_ready):
        with pytest.raises(BrowserControlError, match="^Browser agent returned an invalid action result$"):
            await action()


@pytest.mark.asyncio
async def test_captcha_click_uses_agent_and_coordinate_fallback() -> None:
    native = _Session(_json({"ok": True}))
    assert await _client(native).captcha_click(213, 336) is True
    assert [call[1] for call in native.calls] == ["/captcha_click"]

    fallback = _Session(_json({}, 404), _json({"ok": True}))
    assert await _client(fallback).captcha_click(213, 336) is True
    assert [call[1] for call in fallback.calls] == ["/captcha_click", "/click"]
    assert fallback.calls[1][2]["json"] == {"x": 213, "y": 336}


@pytest.mark.asyncio
async def test_phone_country_filters_payload_and_response_and_supports_old_agent() -> None:
    info = {"iso": "VN", "dial": "84", "name": "Vietnam", "name_ru": "Вьетнам"}
    old_agent = _json({"error": _TOKEN}, 404)
    session = _Session(_json({"ok": True, "shown": _TOKEN}), _json({"ok": False, "method": _TOKEN}), old_agent)
    client = _client(session)
    for expected in ({"ok": True}, {"ok": False}, None):
        assert await client.phone_country({**info, "extra": _TOKEN}) == expected
    assert [(method, path, kw["json"]) for method, path, kw in session.calls] == [("POST", "/phone_country", info)] * 3
    assert old_agent.content.offset == 0


@pytest.mark.asyncio
async def test_phone_country_rejects_bad_input_and_does_not_fall_back_on_other_errors() -> None:
    info = {"iso": "VN", "dial": "84", "name": "Vietnam"}
    session = _Session(_json({"error": _TOKEN}, 503), _json({"ok": _TOKEN}))
    client = _client(session)
    with pytest.raises(ValueError, match="^Invalid browser phone country$"):
        await client.phone_country({**info, "dial": _TOKEN})
    assert session.calls == []
    with pytest.raises(BrowserControlError, match="^Browser agent rejected the request$"):
        await client.phone_country(info)
    with pytest.raises(BrowserControlError, match="^Browser agent returned an invalid action result$"):
        await client.phone_country(info)


@pytest.mark.asyncio
async def test_sms_channel_returns_only_strict_boolean_fields() -> None:
    session = _Session(
        _json({"found": True, "checked": False, "extra": _TOKEN}),
        _json({"found": False, "checked": False}),
        _json({"found": 1, "checked": _TOKEN}),
        _json({"found": True}),
    )
    client = _client(session)
    assert await client.sms_channel() == {"found": True, "checked": False}
    assert await client.sms_channel() == {"found": False, "checked": False}
    for _ in range(2):
        with pytest.raises(BrowserControlError, match="^Browser agent returned an invalid SMS channel result$"):
            await client.sms_channel()
    assert [(method, path, kw["json"]) for method, path, kw in session.calls] == [("POST", "/sms_channel", {})] * 4


@pytest.mark.asyncio
async def test_find_auth_code_maps_found_not_found_and_request_shape() -> None:
    session = _Session(_json({"found": True, "match": "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"}), _json({"found": False}))
    client = _client(session)
    assert await client.find_auth_code() == "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
    assert await client.find_auth_code() is None
    assert [(method, path, call["json"]) for method, path, call in session.calls] == [
        ("POST", "/find", {"pattern": browser.GOOGLE_AUTH_CODE_PATTERN}),
        ("POST", "/find", {"pattern": browser.GOOGLE_AUTH_CODE_PATTERN}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"found": 1},
        {"found": "yes"},
        {},
        {"found": True},
        {"found": True, "match": 42},
        {"found": True, "match": ""},
        {"found": True, "match": "not-a-code"},
        {"found": True, "match": "4/short"},
        {"found": True, "match": "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345 with tail"},
        {"found": True, "match": "4/" + "x" * 513},
    ],
)
async def test_find_auth_code_refuses_malformed_or_overbroad_matches(payload: object) -> None:
    session = _Session(_json(payload))
    with pytest.raises(BrowserControlError, match="find result"):
        await _client(session).find_auth_code()


_CALLBACK_STATE = "a" * 64
_CALLBACK_CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
_CALLBACK_URL = f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}"


@pytest.mark.asyncio
async def test_find_oauth_callback_maps_found_not_found_and_request_shape() -> None:
    session = _Session(
        _json({"found": True, "match": _CALLBACK_URL}),
        _json({"found": False}),
    )
    client = _client(session)
    assert await client.find_oauth_callback() == (_CALLBACK_CODE, _CALLBACK_STATE)
    assert await client.find_oauth_callback() is None
    assert [(method, path, call["json"]) for method, path, call in session.calls] == [
        ("POST", "/find_history", {"pattern": browser.ANTIGRAVITY_CALLBACK_PATTERN}),
        ("POST", "/find_history", {"pattern": browser.ANTIGRAVITY_CALLBACK_PATTERN}),
    ]
    # The pattern is pinned to the Antigravity client's own callback constants.
    assert browser.ANTIGRAVITY_CALLBACK_PATTERN.startswith("http://localhost:51121/oauth\\-callback")


@pytest.mark.asyncio
async def test_find_oauth_callback_falls_back_to_page_find_for_older_agents() -> None:
    session = _Session(
        _json({"error": "not found"}, status=404),
        _json({"found": True, "match": _CALLBACK_URL}),
    )
    assert await _client(session).find_oauth_callback() == (_CALLBACK_CODE, _CALLBACK_STATE)
    assert [path for _method, path, _call in session.calls] == ["/find_history", "/find"]


@pytest.mark.asyncio
async def test_find_oauth_callback_decodes_percent_encoded_codes() -> None:
    session = _Session(
        _json(
            {
                "found": True,
                "match": f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code=4%2F0AbCdEfGhIjKlMnOpQrStUvWxYz-12345&scope=email",
            }
        )
    )
    assert await _client(session).find_oauth_callback() == (_CALLBACK_CODE, _CALLBACK_STATE)


@pytest.mark.asyncio
async def test_find_oauth_callback_accepts_google_issuer_metadata() -> None:
    url = (
        f"http://localhost:51121/oauth-callback?authuser=0&code={_CALLBACK_CODE}"
        f"&iss=https://accounts.google.com&prompt=none&scope=email&state={_CALLBACK_STATE}"
    )
    assert re.search(browser.ANTIGRAVITY_CALLBACK_PATTERN, url) is not None
    session = _Session(_json({"found": True, "match": url}))

    assert await _client(session).find_oauth_callback() == (_CALLBACK_CODE, _CALLBACK_STATE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "match",
    [
        "",
        "not-a-url",
        "http://localhost:51121/oauth-callback",  # no query at all
        f"https://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}",  # wrong scheme
        f"http://127.0.0.1:51121/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}",  # wrong host
        f"http://localhost:51122/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}",  # wrong port
        f"http://localhost:51121/oauth2callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}",  # wrong path
        f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code=4/short",  # short code
        f"http://localhost:51121/oauth-callback?state=xyz&code={_CALLBACK_CODE}",  # foreign state shape
        # uppercase state
        f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE.upper()}&code={_CALLBACK_CODE}",
        f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}",  # missing code
        f"http://localhost:51121/oauth-callback?code={_CALLBACK_CODE}",  # missing state
        # duplicate code
        f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}"
        f"&code=4/0AbCdEfGhIjKlMnOpQrStUvWxYz-98765",
        # foreign callback
        f"http://evil.example/oauth-callback?state={_CALLBACK_STATE}&code={_CALLBACK_CODE}",
        # over-long code
        f"http://localhost:51121/oauth-callback?state={_CALLBACK_STATE}&code={'4/' + 'x' * 513}",
    ],
)
async def test_find_oauth_callback_refuses_malformed_or_foreign_matches(match: str) -> None:
    session = _Session(_json({"found": True, "match": match}))
    with pytest.raises(BrowserControlError, match="find result"):
        await _client(session).find_oauth_callback()


@pytest.mark.asyncio
async def test_find_oauth_callback_refuses_invalid_find_payloads() -> None:
    for payload in ({"found": 1}, {}, {"found": True}, {"found": True, "match": 42}):
        session = _Session(_json(payload))
        with pytest.raises(BrowserControlError, match="find result"):
            await _client(session).find_oauth_callback()


@pytest.mark.asyncio
@pytest.mark.parametrize("parameter", ["access_token", "refresh_token", "device_code", "id_token"])
async def test_oauth_callback_never_matches_token_parameters(parameter: str) -> None:
    import re

    url = f"{_CALLBACK_URL}&{parameter}=fixture-value"
    assert re.search(browser.ANTIGRAVITY_CALLBACK_PATTERN, url) is None
    session = _Session(_json({"found": True, "match": url}))
    with pytest.raises(BrowserControlError, match="find result"):
        await _client(session).find_oauth_callback()
