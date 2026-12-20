from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from app.modules.autologin.local.browser import BrowserAgentClient, _navigation_allowed
from app.modules.autologin.local.cursor_worker import CURSOR_BROWSER_HOSTS
from app.modules.autologin.local.grok_worker import GROK_BROWSER_HOSTS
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


def test_grok_attempts_widen_the_allowlist_to_the_xai_hosts_only() -> None:
    client = BrowserAgentClient(BASE_URL, TOKEN, allowed_hosts=GROK_BROWSER_HOSTS)
    assert client._allowed_hosts == ("accounts.x.ai", "auth.x.ai")
    assert _navigation_allowed("https://accounts.x.ai/device", client._allowed_hosts) is True
    assert _navigation_allowed("https://auth.x.ai/oauth2/device", client._allowed_hosts) is True
    assert _navigation_allowed("https://sub.accounts.x.ai/path", client._allowed_hosts) is True
    for foreign in (
        "https://github.com/login/device",
        "https://x.ai/",
        "https://example.com/login",
        "http://accounts.x.ai/device",
    ):
        assert _navigation_allowed(foreign, client._allowed_hosts) is False


def test_launcher_passes_the_same_hosts_to_the_browser_container() -> None:
    factory = ChromiumBrowserFactory("sha256:" + "a" * 64, network="metis-test")
    args = factory._create_args(
        "metis-login-test",
        "owner",
        Path("/tmp/metis-test-profile"),
        allowed_hosts=GROK_BROWSER_HOSTS,
    )
    assert "RB_ALLOWED_HOSTS=accounts.x.ai,auth.x.ai" in args
    assert "RB_ALLOW_ANY=0" in args
    assert args[-1] == "sha256:" + "a" * 64


def test_launcher_keeps_the_container_default_for_legacy_attempts() -> None:
    factory = ChromiumBrowserFactory("sha256:" + "a" * 64, network="metis-test")
    args = factory._create_args(
        "metis-login-test", "owner", Path("/tmp/metis-test-profile"), ("openai.com", "chatgpt.com")
    )
    assert "RB_ALLOWED_HOSTS=openai.com,chatgpt.com" in args
    assert "RB_ALLOW_ANY=0" in args


def test_cursor_attempts_widen_the_allowlist_to_the_cursor_hosts_only() -> None:
    client = BrowserAgentClient(BASE_URL, TOKEN, allowed_hosts=CURSOR_BROWSER_HOSTS)
    assert client._allowed_hosts == (
        "cursor.com",
        "www.cursor.com",
        "accounts.spacexsi.com",
        "accounts.x.ai",
        "authenticator.cursor.sh",
    )
    assert _navigation_allowed("https://cursor.com/loginDeepControl?challenge=x&uuid=y", client._allowed_hosts) is True
    assert _navigation_allowed("https://www.cursor.com/signin", client._allowed_hosts) is True
    assert _navigation_allowed("https://sub.cursor.com/path", client._allowed_hosts) is True
    assert _navigation_allowed("https://accounts.spacexsi.com/sign-in", client._allowed_hosts) is True
    assert _navigation_allowed("https://accounts.x.ai/sign-in", client._allowed_hosts) is True
    assert _navigation_allowed("https://authenticator.cursor.sh/login", client._allowed_hosts) is True
    for foreign in (
        "https://api2.cursor.sh/auth/poll",
        "https://cursor.com.evil.com/signin",
        "https://example.com/login",
        "http://cursor.com/signin",
    ):
        assert _navigation_allowed(foreign, client._allowed_hosts) is False


def test_gemini_attempts_widen_the_allowlist_to_the_google_hosts_only() -> None:
    from app.modules.autologin.local.gemini_worker import GEMINI_BROWSER_HOSTS

    client = BrowserAgentClient(BASE_URL, TOKEN, allowed_hosts=GEMINI_BROWSER_HOSTS)
    assert client._allowed_hosts == ("accounts.google.com", "codeassist.google.com")
    assert (
        _navigation_allowed(
            "https://accounts.google.com/o/oauth2/v2/auth?client_id=x&redirect_uri=https%3A%2F%2Fcodeassist.google.com%2Fauthcode",
            client._allowed_hosts,
        )
        is True
    )
    assert _navigation_allowed("https://accounts.google.com/signin/v2/identifier", client._allowed_hosts) is True
    assert _navigation_allowed("https://codeassist.google.com/authcode?code=4%2Fabc", client._allowed_hosts) is True
    assert _navigation_allowed("https://sub.accounts.google.com/path", client._allowed_hosts) is True
    for foreign in (
        "https://oauth2.googleapis.com/token",
        "https://www.googleapis.com/oauth2/v2/userinfo",
        "https://accounts.google.com.evil.com/signin",
        "https://example.com/signin",
        "http://accounts.google.com/signin",
    ):
        assert _navigation_allowed(foreign, client._allowed_hosts) is False
