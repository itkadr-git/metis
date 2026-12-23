from __future__ import annotations

from dataclasses import replace

import pytest

from app.modules.autologin.local import screens as s
from app.modules.autologin.local.screens import (
    Flow,
    FrameBounds,
    FrameSnapshot,
    InputSnapshot,
    PageSnapshot,
    SwitchSnapshot,
)

AUTH = "https://auth.openai.com"
LOGIN = PageSnapshot(url=s.LOGIN_URL)
EMAIL = replace(LOGIN, inputs=(InputSnapshot(type="email"),))
PASSWORD = replace(LOGIN, inputs=(InputSnapshot(type="password"),))
TOTP = replace(LOGIN, text="Enter the code from your authenticator app", inputs=(InputSnapshot(ac="one-time-code"),))
PHONE = replace(LOGIN, inputs=(InputSnapshot(type="tel"),))
SMS = replace(LOGIN, text="We sent a text message", inputs=(InputSnapshot(name="code"),))
DEVICE = PageSnapshot(url=s.DEVICE_URL, inputs=tuple(InputSnapshot(name=f"character_{n}") for n in range(1, 10)))
CONSENT = PageSnapshot(url=s.DEVICE_URL, text="Continue to Codex", buttons=("Continue",))
DONE = PageSnapshot(url=f"{s.DEVICE_URL}/success", text="You can close this window")
CALLBACK_DONE = PageSnapshot(
    url=f"{AUTH}{s.DEVICE_CALLBACK_PATH}", text="Signed in to Codex\nYou may now close this page"
)
OFF = replace(CONSENT, text="Enable device code sign-in for Codex in ChatGPT Security Settings")
SWITCH = SwitchSnapshot("Enable device code sign-in for Codex, Excel, PowerPoint, and Word")
SETTINGS = PageSnapshot(
    url=s.SETTINGS_URL, has_prompt=True, inputs=(InputSnapshot(ph="Search settings"),), switches=(SWITCH,)
)
SETTINGS_ON = replace(
    SETTINGS, switches=(SwitchSnapshot("Authenticator app", checked=True), replace(SWITCH, checked=True))
)
LANDING = PageSnapshot(
    url=s.SETTINGS_URL, has_prompt=True, inputs=(InputSnapshot(type="file"),), buttons=("Log in", "Sign up")
)
ERROR = replace(LOGIN, text="Oops, an error occurred! Route Error (400 Invalid content type)", buttons=("Try again",))
SERVER_ERROR = replace(LOGIN, text="This page isn’t working\nHTTP ERROR 500")
CF_FRAME = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/turnstile/example"


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (EMAIL, "email"),
        (PASSWORD, "password"),
        (TOTP, "totp"),
        (replace(TOTP, text="Введите код из приложения-аутентификатора"), "totp"),
        (PHONE, "phone"),
        (SMS, "sms"),
        (replace(SMS, text="Check your inbox. We emailed a code"), "email_code"),
        (replace(SMS, text="Something odd"), "code_unknown"),
        (DEVICE, "device_code"),
        (replace(DEVICE, url=f"{AUTH}/deviceauth/callback"), "device_code"),
        (CONSENT, "device_consent"),
        (DONE, "device_done"),
        (CALLBACK_DONE, "device_done"),
        (OFF, "device_switch_off"),
        (LANDING, "landing"),
        (SETTINGS_ON, "logged_in"),
        (ERROR, "error_page"),
        (SERVER_ERROR, "server_error"),
        (replace(LOGIN, url="chrome-error://chromewebdata/"), "server_error"),
        (replace(SERVER_ERROR, url="https://notopenai.com/"), "unknown"),
        (replace(PASSWORD, text="HTTP ERROR 500"), "password"),
        (replace(LOGIN, text="Your session has ended", buttons=("Log in",)), "session_ended"),
        (LOGIN, "loading"),
        (replace(EMAIL, ready="loading"), "loading"),
        (replace(PASSWORD, frames=(FrameSnapshot("https://www.google.com/recaptcha/api2/anchor"),)), "captcha"),
        (replace(PASSWORD, text="Please verify you are human"), "captcha"),
        (replace(PASSWORD, frames=(FrameSnapshot(CF_FRAME),)), "cloudflare"),
    ],
)
def test_classify(page: PageSnapshot, expected: s.Screen) -> None:
    assert s.classify(page) == expected


@pytest.mark.parametrize("url", ["about:blank", "chrome://newtab/", "https://start.duckduckgo.com/"])
def test_fresh_browser_starts_at_chatgpt_login(url: str) -> None:
    flow = Flow()

    assert flow.decide(PageSnapshot(url=url), 0) == {"do": "goto", "url": s.CHATGPT_LOGIN_URL}


def test_google_identifier_recovers_to_native_login_once() -> None:
    page = PageSnapshot(
        url="https://accounts.google.com/v3/signin/identifier?flowName=example",
        text="Sign in to continue",
        inputs=(InputSnapshot(type="email", ph="Email or phone"),),
    )
    flow = Flow()

    assert s.classify(page) == "google_identifier"
    assert flow.decide(page, 0) == {"do": "goto", "url": s.LOGIN_URL}
    assert flow.decide(EMAIL, 4)["secret"] == "email"
    assert flow.decide(SERVER_ERROR, 6)["do"] == "goto"
    assert flow.decide(page, 10) == {"do": "help", "why": "federated_sign_in"}
    assert flow.decide(PHONE, 12) == {"do": "need", "what": "phone"}
    assert s.classify(replace(page, url=f"{AUTH}/v3/signin/identifier")) == "phone"


def test_known_initial_sign_in_page_does_not_add_navigation() -> None:
    flow = Flow()

    assert flow.decide(EMAIL, 0) == {"do": "fill", "kind": "email", "secret": "email", "submit": True}


def test_sign_in_through_settings_to_consent_and_token() -> None:
    flow = Flow()
    assert flow.decide(LANDING, 0) == {"do": "goto", "url": s.CHATGPT_LOGIN_URL}
    assert flow.decide(EMAIL, 5) == {"do": "fill", "kind": "email", "secret": "email", "submit": True}
    assert flow.decide(EMAIL, 6)["do"] == "wait"
    assert flow.decide(PASSWORD, 10)["secret"] == "password"
    assert flow.decide(TOTP, 15) == {
        "do": "fill",
        "kind": "code",
        "secret": "totp",
        "submit": True,
        "fresh_window": True,
    }
    assert flow.decide(DEVICE, 20) == {"do": "goto", "url": s.SETTINGS_URL}
    assert flow.decide(DEVICE, 22)["do"] == "wait"
    assert flow.decide(SETTINGS, 24) == {"do": "scroll", "dy": s.SWITCH_SCROLL_DY}
    assert flow.decide(SETTINGS, 26) == {"do": "switch", "match": "device code"}
    assert flow.decide(SETTINGS_ON, 29) == {"do": "goto", "url": s.DEVICE_URL}
    assert flow.decide(DEVICE, 32)["secret"] == "device_code"
    assert flow.decide(CONSENT, 35) == {"do": "click", "texts": list(s.CONSENT_BUTTONS)}
    assert flow.decide(DONE, 37) == {"do": "await_token"}
    assert flow.decide(CALLBACK_DONE, 38) == {"do": "await_token"}


def test_non_success_device_callback_does_not_complete() -> None:
    page = PageSnapshot(url=f"{AUTH}{s.DEVICE_CALLBACK_PATH}", text="Authorization is pending", ready="complete")

    assert s.classify(page) != "device_done"


def test_deleted_or_deactivated_account_is_terminal() -> None:
    page = PageSnapshot(
        url=f"{AUTH}/mfa-challenge/fixture",
        title="Authentication Error - OpenAI",
        text="You do not have an account because it has been deleted or deactivated.",
        ready="complete",
        inputs=(InputSnapshot(type="textarea", filled=True),),
    )
    flow = Flow()
    flow.gotos = 1

    action = flow.decide(page, 0)

    assert action["do"] == "fail"
    assert action["code"] == "account_blocked"
    assert "account_blocked" in s.PERMANENT


def test_wrong_password_is_not_retried() -> None:
    flow = Flow()
    flow.decide(PASSWORD, 0)
    wrong = replace(PASSWORD, text="Incorrect email address or password")
    assert flow.decide(wrong, 1)["do"] == "wait"
    assert flow.decide(wrong, 5)["code"] == "bad_password"


def test_totp_retries_once_with_fresh_window() -> None:
    flow = Flow()
    flow.decide(TOTP, 0)
    wrong = replace(TOTP, text="Authenticator app: Invalid code")
    assert flow.decide(wrong, 5)["fresh_window"] is True
    assert flow.decide(wrong, 12)["code"] == "bad_totp"


def test_phone_and_sms_allow_replacement() -> None:
    flow = Flow()
    for t in (0, 20, 40):
        flow.mark("phone", t)
        assert flow.decide(PHONE, t + 15) == {"do": "need", "what": "phone"}
    assert flow.decide(SMS, 56) == {"do": "need", "what": "sms_code"}
    flow.mark("sms", 57)
    rejected = replace(SMS, text="We sent a text message. Invalid code")
    assert flow.decide(rejected, 60) == {"do": "need", "what": "sms_code", "bad": True}


def test_device_rejection_has_one_retry() -> None:
    flow = Flow()
    flow.decide(SETTINGS_ON, 0)
    flow.decide(SETTINGS_ON, 2)
    assert flow.decide(DEVICE, 5)["secret"] == "device_code"
    assert flow.decide(DEVICE, 10)["do"] == "wait"
    wrong = replace(DEVICE, text="Invalid code")
    assert flow.decide(wrong, 12)["secret"] == "device_code"
    assert flow.decide(wrong, 17)["code"] == "device_rejected"


def test_setting_disabled_gets_grace_and_switch_off_rechecks_settings() -> None:
    flow = Flow()
    assert flow.decide(OFF, 0)["url"] == s.SETTINGS_URL
    assert flow.decide(SETTINGS_ON, 5)["url"] == s.DEVICE_URL
    assert flow.decide(OFF, 10)["code"] == "device_disabled"

    flow = Flow()
    flow.decide(SETTINGS, 0)
    disabled = replace(SETTINGS, switches=(replace(SWITCH, disabled=True),))
    assert flow.decide(disabled, 3)["do"] == "wait"
    assert flow.decide(disabled, 3 + s.DISABLED_GRACE)["code"] == "device_disabled"


def test_missing_switch_proceeds_to_device_page() -> None:
    flow = Flow()
    settings = replace(SETTINGS, switches=())
    assert flow.decide(settings, 0)["url"] == s.SETTINGS_URL
    assert [flow.decide(settings, t)["do"] for t in range(2, 12, 2)] == ["wait"] * 5
    assert flow.decide(settings, 12)["url"] == s.DEVICE_URL


def test_toggle_misses_request_help_after_three_scrolls_and_clicks() -> None:
    flow = Flow()
    flow.decide(SETTINGS, 0)
    for t in (2, 12, 22):
        assert flow.decide(SETTINGS, t)["do"] == "scroll"
        assert flow.decide(SETTINGS, t + 2)["do"] == "switch"
        assert flow.decide(SETTINGS, t + 4)["do"] == "wait"
    assert flow.decide(SETTINGS, 32) == {"do": "help", "why": "settings_toggle"}


def test_logged_out_settings_page_reopens_settings_after_sign_in() -> None:
    flow = Flow()
    flow.decide(SETTINGS, 0)
    assert flow.decide(LANDING, 5)["url"] == s.CHATGPT_LOGIN_URL
    assert flow.decide(EMAIL, 10)["do"] == "fill"
    assert flow.decide(SETTINGS, 20)["url"] == s.SETTINGS_URL


def test_account_selection_is_bounded() -> None:
    page = PageSnapshot(url=f"{AUTH}/choose-an-account", buttons=("Select account", "Use another account"))
    assert s.classify(page) == "choose_account"
    flow = Flow()
    assert [flow.decide(page, t) for t in range(4)] == [{"do": "choose_account"}] * 4
    assert flow.decide(page, 4) == {"do": "help", "why": "choose_account_stuck"}


def test_workspace_selection_skips_personal_and_legal_links() -> None:
    page = replace(
        LOGIN, text="Choose a workspace", buttons=("Terms of use", "Personal account", "Acme EDU", "Privacy")
    )
    path_only = replace(page, url=f"{AUTH}/workspace", text="")
    assert s.classify(path_only) == "choose_workspace"
    assert s.classify(replace(page, inputs=EMAIL.inputs)) == "email"
    flow = Flow()
    assert [flow.decide(page, t) for t in range(4)] == [{"do": "click", "texts": ["Acme EDU"]}] * 4
    assert flow.decide(page, 4) == {"do": "help", "why": "workspace_stuck"}
    assert Flow().decide(replace(page, buttons=page.buttons[:2]), 0) == {"do": "help", "why": "workspace_unknown"}


def test_app_error_retries_twice_and_resets_on_new_step() -> None:
    flow = Flow()
    assert flow.decide(PASSWORD, 0)["do"] == "fill"
    retry = flow.decide(ERROR, 3)
    assert retry == {"do": "click", "texts": ["try again", "повторить", "попробовать снова"], "reload": True}
    assert flow.decide(ERROR, 5)["do"] == "wait"
    assert flow.decide(PASSWORD, 7)["do"] == "fill"
    assert flow.decide(ERROR, 10) == retry
    assert flow.decide(ERROR, 17) == {"do": "help", "why": "page_error"}
    assert flow.decide(TOTP, 20)["do"] == "fill"
    assert flow.decide(ERROR, 23) == retry


def test_app_error_without_retry_button_reopens_configured_device_page() -> None:
    flow = Flow(device_url=f"{s.DEVICE_URL}?example=1")
    assert flow.decide(replace(ERROR, buttons=()), 0) == {"do": "goto", "url": flow.device_url}


def test_server_error_restarts_same_attempt_three_times_then_requests_help() -> None:
    flow = Flow(start_url=s.LOGIN_URL)
    for t in (0, 10, 20):
        assert flow.decide(PASSWORD, t)["do"] == "fill"
        assert flow.decide(SERVER_ERROR, t + 1) == {"do": "goto", "url": s.LOGIN_URL, "step": "server_error_restart"}
    assert flow.decide(SERVER_ERROR, 25) == {"do": "help", "why": "server_error"}


def test_session_ended_clicks_login_four_times_then_requests_help() -> None:
    flow = Flow()
    page = replace(LOGIN, text="Your session has ended", buttons=("Log in",))
    assert [flow.decide(page, t)["do"] for t in range(4)] == ["click"] * 4
    assert flow.decide(page, 4) == {"do": "help", "why": "session_ended"}


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (replace(LOGIN, text="???"), "unknown_screen"),
        (replace(SMS, text="Something odd"), "unknown_code_screen"),
        (replace(SMS, text="Check your inbox"), "email_code"),
    ],
)
def test_unrecognized_or_manual_code_waits_then_requests_help(page: PageSnapshot, reason: str) -> None:
    flow = Flow()
    assert flow.decide(page, 0)["do"] == "wait"
    assert flow.decide(page, 45) == {"do": "help", "why": reason}
    assert flow.decide(EMAIL, 47)["do"] == "fill"


def test_loading_redirect_and_title_only_challenge_help() -> None:
    busy = replace(EMAIL, url=s.CHATGPT_LOGIN_URL, busy=True)
    flow = Flow()
    assert flow.decide(busy, 0)["do"] == "wait"
    assert flow.decide(busy, 45) == {"do": "goto", "url": s.LOGIN_URL}
    page = replace(LOGIN, title="Just a moment...")
    assert flow.decide(page, 50)["do"] == "wait"
    assert flow.decide(page, 95) == {"do": "help", "why": "captcha"}


def test_cookie_banner_and_rate_limit_footer() -> None:
    page = replace(EMAIL, buttons=("Continue", "Reject non-essential"), text="Your ChatGPT rate limits apply")
    flow = Flow()
    assert flow.decide(page, 0)["texts"][0] == "reject non-essential"
    assert flow.decide(page, 2)["do"] == "fill"
    assert flow.decide(replace(page, text="Too many requests"), 3)["code"] == "too_many"


def test_cloudflare_uses_visible_iframe_then_fallback_and_stops_after_three_clicks() -> None:
    flow = Flow()
    hidden = FrameSnapshot(CF_FRAME)
    visible = FrameSnapshot(CF_FRAME, FrameBounds(300, 225, 300, 70))
    page = replace(EMAIL, frames=(hidden, visible))
    assert flow.decide(page, 0) == {"do": "wait", "s": 3}
    assert flow.decide(page, 59)["do"] == "wait"
    assert flow.decide(page, 60) == {"do": "captcha", "x": 322, "y": 260}
    assert flow.decide(page, 61)["do"] == "wait"
    missing = replace(page, frames=(), text="Verify you are human. Performance & security by Cloudflare")
    offscreen = replace(page, frames=(replace(visible, bounds=FrameBounds(300, 850, 300, 70)),))
    assert flow.decide(missing, 120) == {"do": "captcha", "x": 213, "y": 336}
    assert flow.decide(offscreen, 180) == {"do": "captcha", "x": 213, "y": 336}
    assert flow.decide(offscreen, 239)["do"] == "wait"
    assert flow.decide(offscreen, 240) == {"do": "help", "why": "captcha"}
    assert flow.decide(offscreen, 300) == {"do": "help", "why": "captcha"}
    assert flow.decide(EMAIL, 302)["do"] == "fill"


def test_cloudflare_clearing_after_first_click_resumes_sign_in() -> None:
    flow = Flow()
    page = replace(LOGIN, frames=(FrameSnapshot(CF_FRAME),))
    assert flow.decide(page, 0)["do"] == "wait"
    assert flow.decide(page, 60)["do"] == "captcha"
    assert flow.decide(EMAIL, 65)["do"] == "fill"


@pytest.mark.parametrize(
    "frame_src",
    ["https://newassets.hcaptcha.com/captcha/v1/frame", "https://challenges.cloudflare.com.example.org/turnstile"],
)
def test_generic_captcha_waits_then_requests_help_without_clicking(frame_src: str) -> None:
    flow = Flow()
    page = replace(
        EMAIL,
        frames=(FrameSnapshot(frame_src, FrameBounds(300, 225, 300, 70)),),
        text="Verify you are human. Performance & security by Cloudflare",
    )
    assert s.classify(page) == "captcha"
    assert flow.decide(page, 0) == {"do": "wait", "s": 3}
    for t in (60, 120, 180, 240):
        assert flow.decide(page, t) == {"do": "help", "why": "captcha"}
    assert flow.decide(EMAIL, 242)["do"] == "fill"
