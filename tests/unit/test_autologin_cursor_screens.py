"""Pure classification and state-machine tests for the Cursor sign-in screens."""

from __future__ import annotations

import pytest

from app.modules.autologin.local import cursor_screens
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

pytestmark = pytest.mark.unit

LOGIN_URL = "https://cursor.com/loginDeepControl?challenge=abc&uuid=def"


def _page(**kwargs) -> PageSnapshot:
    kwargs.setdefault("ready", "complete")
    return PageSnapshot(**kwargs)


def _started_flow(login_url: str = LOGIN_URL, **kwargs) -> cursor_screens.CursorFlow:
    """A flow past its initial navigation, ready to decide real screens."""

    flow = cursor_screens.CursorFlow(login_url, **kwargs)
    flow.gotos = 1
    return flow


def test_host_scoping_refuses_foreign_pages() -> None:
    for url in (
        "https://evil.com/loginDeepControl",
        "https://cursor.com.evil.com/signin",
        "https://notcursor.com/",
        "about:blank",
    ):
        page = _page(url=url, inputs=(InputSnapshot(type="email", name="email"),))
        assert cursor_screens.classify(page) == "unknown"
    assert cursor_screens.is_cursor_url("https://www.cursor.com/signin") is True
    assert cursor_screens.is_cursor_url("https://sub.cursor.com/x") is True
    assert cursor_screens.is_cursor_url("https://cursor.com.evil.com/") is False
    assert cursor_screens.is_cursor_url("https://accounts.spacexsi.com/sign-in") is True
    assert cursor_screens.is_cursor_url("https://accounts.x.ai/sign-in") is True
    assert cursor_screens.is_cursor_url("https://authenticator.cursor.sh/login") is True


def test_loading_and_captcha_conditions() -> None:
    assert cursor_screens.classify(PageSnapshot(url=LOGIN_URL, ready=None)) == "loading"
    moment = _page(url=LOGIN_URL, title="Just a moment...")
    assert cursor_screens.classify(moment) == "loading"
    challenge = _page(url=LOGIN_URL, text="Please verify you are human to continue")
    assert cursor_screens.classify(challenge) == "captcha"


def test_combined_and_split_credential_screens() -> None:
    combined = _page(
        url="https://cursor.com/signin",
        inputs=(InputSnapshot(type="email", name="email"), InputSnapshot(type="password", name="password")),
    )
    assert cursor_screens.classify(combined) == "credentials"
    email_only = _page(url="https://cursor.com/signin", inputs=(InputSnapshot(type="email", name="email"),))
    assert cursor_screens.classify(email_only) == "email"
    password_only = _page(url="https://cursor.com/signin", inputs=(InputSnapshot(type="password", name="password"),))
    assert cursor_screens.classify(password_only) == "password"


def test_code_screens_distinguish_totp_verification_and_unknown() -> None:
    code = InputSnapshot(ac="one-time-code", name="code")
    assert (
        cursor_screens.classify(_page(url=LOGIN_URL, text="Enter your two-factor authenticator code", inputs=(code,)))
        == "totp"
    )
    assert (
        cursor_screens.classify(
            _page(url=LOGIN_URL, text="We've sent a code to your email. Check your email.", inputs=(code,))
        )
        == "verification"
    )
    assert cursor_screens.classify(_page(url=LOGIN_URL, text="Confirm it is you", inputs=(code,))) == "code_unknown"


def test_approve_and_done_screens() -> None:
    approve = _page(url="https://cursor.com/loginDeepControl/approve", buttons=("Continue",))
    assert cursor_screens.classify(approve) == "approve"
    done = _page(
        url="https://cursor.com/loginDeepControl/done", text="Successfully logged in. You can close this window."
    )
    assert cursor_screens.classify(done) == "done"


def test_error_detection_tables() -> None:
    errs = cursor_screens.detect_errors(_page(url=LOGIN_URL, text="Incorrect password. Too many attempts?"))
    assert errs == {"bad_password", "too_many"}
    assert cursor_screens.detect_errors(_page(url=LOGIN_URL, text="Неверный код подтверждения")) == {"bad_code"}
    assert cursor_screens.detect_errors(_page(url=LOGIN_URL, text="All good here")) == set()


def test_flow_navigates_to_the_login_url_first() -> None:
    flow = cursor_screens.CursorFlow(LOGIN_URL)
    foreign = _page(url="https://evil.com/", inputs=(InputSnapshot(ac="one-time-code"),))
    action = flow.decide(foreign, 0.0)
    assert action["do"] == "goto"
    assert action["url"] == LOGIN_URL
    assert flow.gotos == 1


def test_combined_form_types_identifier_then_password_once() -> None:
    flow = cursor_screens.CursorFlow(LOGIN_URL)
    now = 100.0
    assert flow.decide(_page(url=LOGIN_URL, ready=None), now)["do"] == "goto"
    now += 5
    combined = _page(
        url="https://cursor.com/signin",
        inputs=(InputSnapshot(type="email", name="email"), InputSnapshot(type="password", name="password")),
    )
    email_fill = flow.decide(combined, now)
    assert email_fill == {"do": "fill", "kind": "email", "secret": "email", "submit": False}
    now += 2
    filled_email = _page(
        url="https://cursor.com/signin",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password"),
        ),
    )
    password_fill = flow.decide(filled_email, now)
    assert password_fill["do"] == "fill"
    assert password_fill["secret"] == "password"
    assert password_fill["submit"] is True
    now += 5
    typed_password = _page(
        url="https://cursor.com/signin",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ),
    )
    # Within the submit window the flow waits instead of retyping.
    assert flow.decide(typed_password, now)["do"] == "wait"


def test_wrong_password_is_a_terminal_one_shot_failure() -> None:
    flow = cursor_screens.CursorFlow(LOGIN_URL)
    now = 100.0
    flow.decide(_page(url=LOGIN_URL, ready=None), now)
    now += 5
    typed = _page(
        url="https://cursor.com/signin",
        text="Incorrect password",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ),
    )
    flow.decide(typed, now)
    now += 5
    action = flow.decide(typed, now)
    assert action["do"] == "fail"
    assert action["code"] == "bad_password"
    assert action["code"] in cursor_screens.PERMANENT


def test_totp_uses_secret_when_stored_and_owner_inbox_otherwise() -> None:
    code = InputSnapshot(ac="one-time-code", name="code")
    page = _page(url=LOGIN_URL, text="Two-factor authentication code from your authenticator", inputs=(code,))
    with_secret = _started_flow(totp_available=True)
    action = with_secret.decide(page, 100.0)
    assert action["do"] == "fill"
    assert action["secret"] == "totp"
    assert action["fresh_window"] is True

    secretless = _started_flow(totp_available=False)
    need = secretless.decide(page, 100.0)
    assert need == {"do": "need", "what": "sms_code", "bad": False}


def test_verification_screen_always_asks_the_owner() -> None:
    code = InputSnapshot(ac="one-time-code", name="code")
    page = _page(url=LOGIN_URL, text="Enter the verification code we sent to your email", inputs=(code,))
    for totp_available in (True, False):
        flow = _started_flow(totp_available=totp_available)
        assert flow.decide(page, 100.0) == {"do": "need", "what": "sms_code", "bad": False}
    bad = _page(url=LOGIN_URL, text="Invalid code. We sent a code to your email", inputs=(code,))
    flow = _started_flow(totp_available=False)
    assert flow.decide(bad, 100.0) == {"do": "need", "what": "sms_code", "bad": True}


def test_undecidable_code_screen_degrades_to_owner_help_after_grace() -> None:
    code = InputSnapshot(ac="one-time-code", name="code")
    page = _page(url=LOGIN_URL, text="Confirm it is you", inputs=(code,))
    flow = _started_flow()
    assert flow.decide(page, 1.0) == {"do": "wait", "s": 2}
    action = flow.decide(page, 1.0 + cursor_screens.UNKNOWN_GRACE)
    assert action["do"] == "help"
    assert action["why"] == "code_unknown"


def test_approval_and_success_close_the_browser_side() -> None:
    flow = _started_flow()
    now = 5.0
    approve = _page(url="https://cursor.com/approve", buttons=("Continue",))
    action = flow.decide(approve, now)
    assert action["do"] == "click"
    # Approval texts are repository constants matched case-insensitively.
    assert "continue" in action["texts"]
    now += 5
    done = _page(url="https://cursor.com/done", text="You can close this window")
    assert flow.decide(done, now) == {"do": "await_token"}


def test_email_method_and_cookie_banner_are_handled_not_helped() -> None:
    flow = _started_flow()
    now = 5.0
    method = _page(url=LOGIN_URL, buttons=("Continue with email", "Continue with Google"))
    assert flow.decide(method, now)["do"] == "click"
    now += 5
    banner = _page(url=LOGIN_URL, buttons=("Reject all", "Accept all"))
    assert flow.decide(banner, now) == {"do": "click", "texts": ["reject all"]}


def test_observed_spacexsi_login_with_email_is_actionable() -> None:
    flow = _started_flow()
    method = _page(
        url="https://accounts.spacexsi.com/sign-in",
        title="Sign In to Your Grok Build Account | SpaceXSI Accounts",
        text="Log into your Grok Build account",
        buttons=("Login with Google", "Login with 𝕏", "Login with email", "Login with phone"),
    )
    assert cursor_screens.classify(method) == "email_method"
    action = flow.decide(method, 5.0)
    assert action["do"] == "click"
    assert "login with email" in action["texts"]


def test_too_many_attempts_fail_without_submitting() -> None:
    flow = _started_flow()
    now = 5.0
    limited = _page(url="https://cursor.com/signin", text="Too many attempts", inputs=(InputSnapshot(type="email"),))
    action = flow.decide(limited, now)
    assert action["do"] == "fail"
    assert action["code"] == "too_many"
