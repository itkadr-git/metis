from __future__ import annotations

import inspect

import pytest

from app.modules.autologin.local.browser import BrowserAgentClient, _navigation_allowed
from app.modules.autologin.local.launcher import ChromiumBrowserFactory

pytestmark = pytest.mark.unit

BASE_URL = "http://127.0.0.1:7900"
TOKEN = "attempt-token"


def test_default_allowlist_stays_the_openai_sign_in_pair() -> None:
    client = BrowserAgentClient(BASE_URL, TOKEN)
    assert client._allowed_hosts == ("openai.com", "chatgpt.com")
    assert _navigation_allowed("https://auth.openai.com/log-in", client._allowed_hosts) is True
    assert _navigation_allowed("https://github.com/login/device", client._allowed_hosts) is False


def test_copilot_attempts_widen_the_allowlist_to_github() -> None:
    client = BrowserAgentClient(BASE_URL, TOKEN, allowed_hosts=("github.com",))
    assert client._allowed_hosts == ("github.com",)
    assert _navigation_allowed("https://github.com/login/device", client._allowed_hosts) is True
    assert _navigation_allowed("https://example.com/login", client._allowed_hosts) is False


@pytest.mark.asyncio
async def test_disallowed_navigation_is_refused_before_any_request() -> None:
    client = BrowserAgentClient(BASE_URL, TOKEN)
    with pytest.raises(ValueError, match="navigation"):
        await client.goto("https://github.com/login/device")


def test_invalid_allowlists_are_refused() -> None:
    for hosts in ((), ("",), ("GitHub.com",), ("github.com/x",), ("github com",)):
        with pytest.raises(ValueError, match="allowlist"):
            BrowserAgentClient(BASE_URL, TOKEN, allowed_hosts=hosts)


def test_launcher_start_takes_the_allowlist() -> None:
    signature = inspect.signature(ChromiumBrowserFactory.start)
    assert signature.parameters["allowed_hosts"].default is None
