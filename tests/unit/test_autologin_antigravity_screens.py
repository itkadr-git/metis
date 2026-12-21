"""Completion-page recognition for the Antigravity loopback callback."""

from __future__ import annotations

import pytest

from app.modules.autologin.local import antigravity_screens, gemini_screens
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

pytestmark = pytest.mark.unit

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=antigravity&state=s&code_challenge=c"
STATE = "a" * 64
CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
CALLBACK_PAGE = PageSnapshot(
    url=f"http://localhost:51121/oauth-callback?state={STATE}&code={CODE}",
    text="This site can't be reached",
    ready="complete",
)
AUTHCODE_PAGE = PageSnapshot(url="https://codeassist.google.com/authcode?code=4%2Fabc", text="code", ready="complete")
EMAIL_PAGE = PageSnapshot(
    url="https://accounts.google.com/o/oauth2/v2/auth",
    text="Sign in. Use your Google Account",
    ready="complete",
    inputs=(InputSnapshot(type="email", name="email"),),
)
CONSENT_PAGE = PageSnapshot(
    url="https://accounts.google.com/consent",
    text="Antigravity wants to access your Google Account",
    ready="complete",
    buttons=("Cancel", "Continue"),
)
BLANK_PAGE = PageSnapshot(url="about:blank", ready="complete")


def test_is_callback_url_accepts_only_the_pinned_address() -> None:
    assert antigravity_screens.is_callback_url(CALLBACK_PAGE.url) is True
    assert antigravity_screens.is_callback_url("http://localhost:51121/oauth-callback?code=4%2Fabc&state=b") is True
    for url in (
        "",
        "https://codeassist.google.com/authcode?code=4%2Fabc",
        "http://127.0.0.1:51121/oauth-callback?code=4%2Fabc&state=b",
        "http://localhost:51122/oauth-callback?code=4%2Fabc&state=b",
        "http://localhost:51121/oauth2callback?code=4%2Fabc&state=b",
        "https://evil.example/oauth-callback?code=4%2Fabc&state=b",
    ):
        assert antigravity_screens.is_callback_url(url) is False


def test_the_flow_classifies_the_callback_as_the_completion_screen() -> None:
    flow = antigravity_screens.AntigravityFlow(AUTH_URL, email="first@example.org")
    # The first decision is always the attempt's authorization URL.
    assert flow.decide(BLANK_PAGE, 0.0) == {
        "do": "goto",
        "url": AUTH_URL,
    }
    assert gemini_screens.classify(CALLBACK_PAGE, code_page=antigravity_screens.is_callback_url) == "code"
    # The shared machine keeps the Google screens unchanged.
    assert gemini_screens.classify(EMAIL_PAGE) == "email"
    assert gemini_screens.classify(CONSENT_PAGE) == "consent"


def test_the_callback_completion_waits_bounded_then_asks_for_help() -> None:
    flow = antigravity_screens.AntigravityFlow(AUTH_URL)
    flow.decide(BLANK_PAGE, 0.0)  # the first navigation always goes to the authorization URL
    assert flow.decide(CALLBACK_PAGE, 0.0)["do"] == "submit_code"
    flow.mark_code(1.0)
    assert flow.decide(CALLBACK_PAGE, 2.0) == {"do": "await_token"}

    fresh = antigravity_screens.AntigravityFlow(AUTH_URL)
    fresh.decide(BLANK_PAGE, 0.0)
    assert fresh.decide(CALLBACK_PAGE, 0.0)["do"] == "submit_code"
    # Past the completion grace the screen becomes owner help.
    assert fresh.decide(CALLBACK_PAGE, 10_000.0) == {"do": "help", "why": "code_not_found"}


def test_the_gemini_machine_keeps_its_own_completion_page() -> None:
    flow = gemini_screens.GeminiFlow(AUTH_URL)
    flow.decide(BLANK_PAGE, 0.0)
    assert flow.decide(AUTHCODE_PAGE, 0.0)["do"] == "submit_code"
    # A callback page is not the Gemini completion screen.
    assert flow.decide(CALLBACK_PAGE, 0.0)["do"] == "wait"


def test_chromium_error_page_can_recover_only_the_pinned_callback() -> None:
    flow = antigravity_screens.AntigravityFlow(AUTH_URL)
    flow.decide(BLANK_PAGE, 0.0)
    page = PageSnapshot(url="chrome-error://chromewebdata/", ready="complete")
    assert flow.decide(page, 1.0)["do"] == "submit_code"
    assert not antigravity_screens.is_callback_completion_url("https://evil.example/")
    assert not antigravity_screens.is_callback_url(page.url)
