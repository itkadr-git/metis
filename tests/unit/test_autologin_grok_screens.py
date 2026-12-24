from __future__ import annotations

from dataclasses import replace

import pytest

from app.modules.autologin.local import grok_screens
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

pytestmark = pytest.mark.unit

VERIFICATION_URL = "https://accounts.x.ai/device"
EMAIL = "first@example.org"


def _email_page(*, text: str = "Sign in with your email") -> PageSnapshot:
    return PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        text=text,
        ready="complete",
        inputs=(InputSnapshot(type="email", name="email"),),
    )


def _password_page(*, text: str = "Enter your password") -> PageSnapshot:
    return PageSnapshot(
        url="https://accounts.x.ai/sign-in/password",
        text=text,
        ready="complete",
        inputs=(InputSnapshot(type="password", name="password"),),
    )


def test_combined_email_password_form_is_credentials() -> None:
    page = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        ready="complete",
        inputs=(InputSnapshot(type="email", name="email"), InputSnapshot(type="password", name="password")),
    )
    assert grok_screens.classify(page) == "credentials"


def test_split_email_and_password_forms_are_recognized() -> None:
    assert grok_screens.classify(_email_page()) == "email"
    assert grok_screens.classify(_password_page()) == "password"


def test_observed_xai_email_method_and_cookie_banner_are_actionable() -> None:
    method = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        title="Sign In to Your SpaceXSI API Account | SpaceXSI Accounts",
        text="Log into your account",
        ready="complete",
        buttons=("Login with Google", "Login with 𝕏", "Login with email", "Login with phone"),
    )
    flow = _flow()
    flow.gotos = 1
    assert grok_screens.classify(method) == "email_method"
    assert flow.decide(method, 1.0) == {"do": "click", "texts": list(grok_screens.EMAIL_METHOD_BUTTONS)}

    with_cookie = replace(method, buttons=("Reject All", "Accept All Cookies", *method.buttons))
    assert flow.decide(with_cookie, 2.0) == {"do": "click", "texts": list(grok_screens.COOKIE_REJECT_BUTTONS)}


def test_totp_screen_is_distinguished_from_the_device_code_entry() -> None:
    totp_page = PageSnapshot(
        url="https://accounts.x.ai/sign-in/two-factor",
        text="Enter the code from your authenticator app (2FA)",
        ready="complete",
        inputs=(InputSnapshot(name="code", ac="one-time-code"),),
    )
    device_page = PageSnapshot(
        url=VERIFICATION_URL,
        text="Enter the device code shown in your terminal",
        ready="complete",
        inputs=(InputSnapshot(name="user_code"),),
    )
    assert grok_screens.classify(totp_page) == "totp"
    assert grok_screens.classify(device_page) == "device_code"


def test_code_screen_without_markers_is_unknown_code() -> None:
    page = PageSnapshot(
        url="https://accounts.x.ai/verify",
        text="Enter the code",
        ready="complete",
        inputs=(InputSnapshot(name="verification_code"),),
    )
    assert grok_screens.classify(page) == "code_unknown"


def test_consent_and_success_are_button_and_text_marked() -> None:
    consent = PageSnapshot(
        url="https://accounts.x.ai/authorize",
        text="Grok CLI wants to access your account",
        ready="complete",
        buttons=("Authorize Grok CLI",),
    )
    done = PageSnapshot(
        url="https://accounts.x.ai/device/success",
        text="Authorization successful. You can close this window.",
        ready="complete",
    )
    assert grok_screens.classify(consent) == "consent"
    assert grok_screens.classify(done) == "device_done"


def test_non_xai_host_and_loading_pages_are_not_decided() -> None:
    assert grok_screens.classify(PageSnapshot(url=VERIFICATION_URL)) == "loading"
    foreign = PageSnapshot(url="https://github.com/login/device", text="Sign in to GitHub", ready="complete")
    assert grok_screens.classify(foreign) == "unknown"


def test_observed_cloudflare_challenge_is_bounded_before_owner_help() -> None:
    page = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        text="Cloudflare. Verify you are human. Complete the verification challenge, then try again.",
        ready="complete",
        inputs=(InputSnapshot(type="password", name="password", filled=True),),
        buttons=("Login",),
    )
    flow = _flow()
    flow.gotos = 1
    assert grok_screens.classify(page) == "captcha"
    for _ in range(3):
        assert flow.decide(page, 1.0) == {"do": "captcha"}
    assert flow.decide(page, 1.0) == {"do": "help", "why": "captcha"}


def test_error_detection_is_fixed_and_value_free() -> None:
    page = PageSnapshot(
        url="https://accounts.x.ai/sign-in/password",
        text="Incorrect password. Try again.",
        ready="complete",
        inputs=(InputSnapshot(type="password", name="password"),),
    )
    assert grok_screens.detect_errors(page) == {"bad_password"}


def _flow() -> grok_screens.GrokFlow:
    return grok_screens.GrokFlow(VERIFICATION_URL, totp_available=True)


def test_first_decision_navigates_to_the_verification_url() -> None:
    action = _flow().decide(PageSnapshot(url="about:blank", ready="complete"), 0.0)
    assert action["do"] == "goto"
    assert action["url"] == VERIFICATION_URL


def test_email_and_password_are_filled_with_credential_names_only() -> None:
    flow = _flow()
    flow.gotos = 1
    assert flow.decide(_email_page(), 1.0) == {
        "do": "fill",
        "kind": "email",
        "secret": "email",
        "submit": True,
    }
    assert flow.decide(_password_page(), 10.0) == {
        "do": "fill",
        "kind": "password",
        "secret": "password",
        "submit": True,
    }


def test_wrong_password_fails_permanently_fast() -> None:
    flow = _flow()
    flow.gotos = 1
    flow.decide(_password_page(), 1.0)
    action = flow.decide(_password_page(text="Incorrect password. Try again."), 10.0)
    assert action["do"] == "fail"
    assert action["code"] == "bad_password"
    assert action["code"] in grok_screens.PERMANENT


def test_totp_without_secret_asks_the_owner_inbox() -> None:
    flow = grok_screens.GrokFlow(VERIFICATION_URL, totp_available=False)
    flow.gotos = 1
    totp_page = PageSnapshot(
        url="https://accounts.x.ai/sign-in/two-factor",
        text="Enter the code from your authenticator app (2FA)",
        ready="complete",
        inputs=(InputSnapshot(name="code", ac="one-time-code"),),
    )
    action = flow.decide(totp_page, 5.0)
    assert action == {"do": "need", "what": "sms_code", "bad": False}
    bad = flow.decide(replace(totp_page, text="Invalid code. Authenticator (2FA)"), 10.0)
    assert bad == {"do": "need", "what": "sms_code", "bad": True}


def test_totp_retries_once_with_a_fresh_window_then_fails() -> None:
    flow = _flow()
    totp_page = lambda: PageSnapshot(  # noqa: E731
        url="https://accounts.x.ai/sign-in/two-factor",
        text="Enter the code from your authenticator app (2FA)",
        ready="complete",
        inputs=(InputSnapshot(name="code", ac="one-time-code"),),
    )
    flow.gotos = 1
    flow.decide(totp_page(), 10.0)
    # The submit window passes without an error: type the code again (fresh window).
    assert flow.decide(totp_page(), 30.0) == {
        "do": "fill",
        "kind": "code",
        "secret": "totp",
        "submit": True,
        "fresh_window": True,
    }
    rejected_page = replace(totp_page(), text="Invalid code (2FA)")
    rejected = flow.decide(rejected_page, 60.0)
    assert rejected["do"] == "fill" and rejected.get("fresh_window") is True
    assert flow.decide(rejected_page, 90.0)["code"] == "bad_totp"


def test_user_code_is_filled_and_rejection_is_terminal() -> None:
    flow = _flow()
    flow.gotos = 1
    page = lambda text="Enter the device code": PageSnapshot(  # noqa: E731
        url=VERIFICATION_URL,
        text=text,
        ready="complete",
        inputs=(InputSnapshot(name="user_code"),),
    )
    assert flow.decide(page(), 10.0)["secret"] == "user_code"
    assert flow.decide(page("Invalid code"), 20.0)["code"] == "device_rejected"


def test_consent_clicks_and_success_awaits_the_token() -> None:
    flow = _flow()
    flow.gotos = 1
    consent = PageSnapshot(
        url="https://accounts.x.ai/authorize",
        text="Grok CLI wants to access your account",
        ready="complete",
        buttons=("Authorize Grok CLI",),
    )
    assert flow.decide(consent, 1.0)["texts"] == list(grok_screens.CONSENT_BUTTONS)
    done = PageSnapshot(
        url="https://accounts.x.ai/device/success",
        text="Authorization successful. You can close this window.",
        ready="complete",
    )
    assert flow.decide(done, 5.0) == {"do": "await_token"}


def test_unknown_and_code_unknown_screens_degrade_to_owner_help_after_grace() -> None:
    flow = _flow()
    flow.gotos = 1
    unknown = PageSnapshot(url="https://accounts.x.ai/something", text="Mystery page", ready="complete")
    assert flow.decide(unknown, 1.0)["do"] == "wait"
    action = flow.decide(unknown, 1.0 + grok_screens.UNKNOWN_GRACE)
    assert action == {"do": "help", "why": "unknown_screen"}
    flow2 = _flow()
    flow2.gotos = 1
    code_unknown = PageSnapshot(
        url="https://accounts.x.ai/verify",
        text="Enter the code",
        ready="complete",
        inputs=(InputSnapshot(name="verification_code"),),
    )
    assert flow2.decide(code_unknown, 1.0)["do"] == "wait"
    assert flow2.decide(code_unknown, 1.0 + grok_screens.UNKNOWN_GRACE) == {"do": "help", "why": "code_unknown"}


def test_rate_limit_request_is_a_non_permanent_stop() -> None:
    flow = _flow()
    flow.gotos = 1
    page = PageSnapshot(url="https://accounts.x.ai/sign-in", text="Too many attempts", ready="complete")
    action = flow.decide(page, 1.0)
    assert action["do"] == "fail" and action["code"] == "too_many"
    assert action["code"] not in grok_screens.PERMANENT


def test_stuck_combined_form_reaches_owner_help() -> None:
    flow = _flow()
    flow.gotos = 1
    page = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        ready="complete",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ),
    )
    now = 10.0
    action: grok_screens.GrokAction | None = None
    for _ in range(10):
        action = flow.decide(page, now)
        now += 15.0
        if action["do"] == "help":
            break
    assert action is not None and action["why"] == "stuck_on_credentials"
