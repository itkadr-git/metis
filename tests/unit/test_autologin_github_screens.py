from __future__ import annotations

from dataclasses import replace

import pytest

from app.modules.autologin.local import github_screens
from app.modules.autologin.local.github_screens import GitHubFlow
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

pytestmark = pytest.mark.unit

LOGIN = PageSnapshot(
    url="https://github.com/login",
    text="Sign in to GitHub to continue to the device flow",
    ready="complete",
)
IDENTIFIER_INPUT = InputSnapshot(type="text", name="login", id="login_field")
PASSWORD_INPUT = InputSnapshot(type="password", name="password")
CREDENTIALS = replace(LOGIN, inputs=(IDENTIFIER_INPUT, PASSWORD_INPUT))
CREDENTIALS_EMAIL_FILLED = replace(
    CREDENTIALS,
    inputs=(replace(IDENTIFIER_INPUT, filled=True), PASSWORD_INPUT),
)
CREDENTIALS_BOTH_FILLED = replace(
    CREDENTIALS,
    inputs=(replace(IDENTIFIER_INPUT, filled=True), replace(PASSWORD_INPUT, filled=True)),
)
CREDENTIALS_BAD_PASSWORD = replace(
    CREDENTIALS_BOTH_FILLED,
    text="Incorrect username or password. Sign in to GitHub",
)
IDENTIFIER_PAGE = replace(LOGIN, inputs=(IDENTIFIER_INPUT,))
PASSWORD_PAGE = replace(LOGIN, inputs=(PASSWORD_INPUT,))
TOTP_INPUT = InputSnapshot(name="otp", ac="one-time-code")
TOTP_PAGE = PageSnapshot(
    url="https://github.com/two-factor",
    text="Two-factor authentication. Enter the code from your two-factor app.",
    ready="complete",
    inputs=(TOTP_INPUT,),
)
TOTP_BAD_CODE = replace(TOTP_PAGE, text="The two-factor code you entered has expired. Two-factor authentication")
SMS_PAGE = PageSnapshot(
    url="https://github.com/sms/two-factor",
    text="We sent you a text message with a security code",
    ready="complete",
    inputs=(TOTP_INPUT,),
)
DEVICE_PAGE = PageSnapshot(
    url="https://github.com/login/device",
    text="Enter your device code",
    ready="complete",
    inputs=(InputSnapshot(name="user_code"),),
)
CONSENT_PAGE = PageSnapshot(
    url="https://github.com/login/oauth/authorize",
    text="GitHub Copilot Chat by github wants to access your account",
    ready="complete",
    buttons=("Authorize github", "Cancel"),
)
DONE_PAGE = PageSnapshot(
    url="https://github.com/login/device/success",
    text="Congratulations, you're all set! Your device is now connected.",
    ready="complete",
)
UNKNOWN_PAGE = PageSnapshot(url="https://github.com/somewhere", text="Something else entirely", ready="complete")
FOREIGN_PAGE = PageSnapshot(url="https://example.com/login", text="Sign in", ready="complete")


def test_classifier_recognizes_the_github_sign_in_screens() -> None:
    assert github_screens.classify(CREDENTIALS) == "credentials"
    assert github_screens.classify(IDENTIFIER_PAGE) == "identifier"
    assert github_screens.classify(PASSWORD_PAGE) == "password"
    assert github_screens.classify(TOTP_PAGE) == "totp"
    assert github_screens.classify(SMS_PAGE) == "sms"
    assert github_screens.classify(DEVICE_PAGE) == "device_code"
    assert github_screens.classify(CONSENT_PAGE) == "consent"
    assert github_screens.classify(DONE_PAGE) == "device_done"


def test_classifier_degrades_loading_foreign_and_unknown_screens() -> None:
    assert github_screens.classify(replace(LOGIN, ready="loading")) == "loading"
    assert github_screens.classify(FOREIGN_PAGE) == "unknown"
    assert github_screens.classify(UNKNOWN_PAGE) == "unknown"
    assert github_screens.classify(replace(LOGIN, ready="loading", busy=True)) == "loading"


def test_error_detection_is_phrase_scoped() -> None:
    assert github_screens.detect_errors(CREDENTIALS_BAD_PASSWORD) == {"bad_password"}
    assert github_screens.detect_errors(TOTP_BAD_CODE) == {"bad_code"}
    too_many = replace(LOGIN, text="You have exceeded the maximum number of login attempts")
    assert github_screens.detect_errors(too_many) == {"too_many"}
    assert github_screens.detect_errors(CREDENTIALS) == set()


def test_flow_starts_by_navigating_to_the_device_page() -> None:
    flow = GitHubFlow()
    action = flow.decide(PageSnapshot(), 0.0)
    assert action == {"do": "goto", "url": github_screens.GITHUB_DEVICE_URL}
    assert flow.gotos == 1


def test_flow_fills_identifier_then_password_on_the_combined_form() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    now = 1.0
    email = flow.decide(CREDENTIALS, now)
    assert email["do"] == "fill" and email["secret"] == "email" and email["submit"] is False
    password = flow.decide(CREDENTIALS_EMAIL_FILLED, now + 2.0)
    assert password["do"] == "fill" and password["secret"] == "password" and password["submit"] is True
    assert flow.sub == ("password", 3.0)


def test_flow_fails_permanently_on_a_wrong_password_without_refilling() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    flow.decide(CREDENTIALS, 1.0)
    flow.decide(CREDENTIALS_EMAIL_FILLED, 3.0)
    action = flow.decide(CREDENTIALS_BAD_PASSWORD, 6.0)
    assert action["do"] == "fail"
    assert action["code"] == "bad_password"
    assert action["code"] in github_screens.PERMANENT


def test_flow_waits_then_reports_help_on_a_silent_credentials_page() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    flow.decide(CREDENTIALS, 1.0)
    flow.decide(CREDENTIALS_EMAIL_FILLED, 3.0)
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 5.0)["do"] == "wait"
    # 4 s < SUBMIT_WAIT: keep waiting
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 7.0)["do"] == "wait"
    # past SUBMIT_WAIT without an error: a sign-in press, counted as a submit
    press = flow.decide(CREDENTIALS_BOTH_FILLED, 16.0)
    assert press == {"do": "click", "texts": list(github_screens.SIGNIN_BUTTONS)}
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 18.0)["do"] == "wait"
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 21.0)["do"] == "wait"
    # a second press after another silent window, then safe owner help
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 31.0) == {
        "do": "click",
        "texts": list(github_screens.SIGNIN_BUTTONS),
    }
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 34.0)["do"] == "wait"
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 41.0)["do"] == "wait"
    assert flow.decide(CREDENTIALS_BOTH_FILLED, 46.0) == {"do": "help", "why": "stuck_on_credentials"}


def test_flow_retypes_the_password_when_the_field_stayed_empty() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    flow.decide(CREDENTIALS, 1.0)
    flow.decide(CREDENTIALS_EMAIL_FILLED, 3.0)
    refill = flow.decide(CREDENTIALS_EMAIL_FILLED, 16.0)
    assert refill["do"] == "fill" and refill["secret"] == "password" and refill["submit"] is True


def test_flow_answers_totp_from_the_stored_secret_with_one_retry() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    first = flow.decide(TOTP_PAGE, 1.0)
    assert first["do"] == "fill" and first["secret"] == "totp" and first["fresh_window"] is True
    retry = flow.decide(TOTP_BAD_CODE, 5.0)
    assert retry["do"] == "fill" and retry["fresh_window"] is True
    assert flow.totp_retries == 1
    final = flow.decide(TOTP_BAD_CODE, 10.0)
    assert final["do"] == "fail" and final["code"] == "bad_totp"


def test_flow_asks_the_owner_for_the_code_when_no_totp_secret_is_stored() -> None:
    flow = GitHubFlow(totp_available=False)
    flow.decide(PageSnapshot(), 0.0)
    action = flow.decide(TOTP_PAGE, 1.0)
    assert action == {"do": "need", "what": "sms_code", "bad": False}
    bad = flow.decide(TOTP_BAD_CODE, 5.0)
    assert bad == {"do": "need", "what": "sms_code", "bad": True}


def test_flow_routes_sms_pages_through_the_owner_inbox() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    assert flow.decide(SMS_PAGE, 1.0) == {"do": "need", "what": "sms_code", "bad": False}


def test_flow_enters_the_user_code_and_rejects_only_after_an_error() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    fill = flow.decide(DEVICE_PAGE, 1.0)
    assert fill["do"] == "fill" and fill["secret"] == "user_code" and fill["submit"] is True
    assert flow.decide(DEVICE_PAGE, 3.0)["do"] == "wait"
    rejected = flow.decide(replace(DEVICE_PAGE, text="The code you entered is not valid"), 8.0)
    assert rejected["do"] == "fail" and rejected["code"] == "device_rejected"


def test_flow_clicks_authorize_then_stops_at_the_connected_confirmation() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    flow.decide(DEVICE_PAGE, 1.0)
    assert flow.decide(CONSENT_PAGE, 5.0) == {"do": "click", "texts": list(github_screens.CONSENT_BUTTONS)}
    assert flow.decide(DONE_PAGE, 10.0) == {"do": "await_token"}


def test_flow_degrades_unknown_screens_to_owner_help_after_the_grace_period() -> None:
    flow = GitHubFlow()
    flow.decide(PageSnapshot(), 0.0)
    assert flow.decide(UNKNOWN_PAGE, 1.0)["do"] == "wait"
    assert flow.decide(UNKNOWN_PAGE, 10.0)["do"] == "wait"
    assert flow.decide(UNKNOWN_PAGE, github_screens.UNKNOWN_GRACE + 2) == {
        "do": "help",
        "why": "unknown_screen",
    }


def test_flow_fails_fast_on_github_rate_limiting() -> None:
    flow = GitHubFlow()
    too_many = replace(CREDENTIALS, text="maximum number of login attempts reached")
    action = flow.decide(too_many, 0.0)
    assert action["do"] == "fail" and action["code"] == "too_many"
