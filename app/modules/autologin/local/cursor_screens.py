"""Pure Cursor sign-in recognition and attempt-local decisions for the Cursor autologin driver.

Mirrors :mod:`app.modules.autologin.local.screens` and
:mod:`app.modules.autologin.local.grok_screens` for the Cursor deep-control
login: a classifier with no I/O, fixed credential-safe message tables, and a
per-attempt :class:`CursorFlow` state machine whose fill actions carry
credential names only. Recognition uses stable form facts only -- input
types, autocomplete hints and button/text markers -- never a proven DOM: the
Cursor sign-in is recognized by an identifier field, a password field, a
one-time-code field with two-factor or email-verification wording, an
approval-like consent button and a success text, and every unrecognized
screen degrades to safe owner help after a grace period. Every error or help
message is a fixed repository string, so no credential value can be echoed
through a decision.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlparse

from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

# The hosts the sign-in actually happens on: the deep-control login sends the
# browser to the Cursor login host, and the sign-in stays on the Cursor-owned
# hosts. Navigation is bounded by the browser agent's per-attempt allowlist;
# this module only refuses to classify pages from other hosts.
CURSOR_HOST_DOMAINS = ("cursor.com", "accounts.spacexsi.com", "accounts.x.ai", "authenticator.cursor.sh")

SUBMIT_MIN = 2.5
SUBMIT_WAIT = 12
UNKNOWN_GRACE = 45
LOADING_MAX = 45

BAD_PASSWORD = (
    "incorrect password",
    "wrong password",
    "password is incorrect",
    "invalid password",
    "incorrect email address or password",
    "неверный пароль",
    "неправильный пароль",
)
BAD_CODE = (
    "incorrect code",
    "invalid code",
    "wrong code",
    "code is incorrect",
    "code is invalid",
    "неверный код",
    "недействительный код",
    "неправильный код",
)
CAPTCHA_TEXT = (
    "verify you are human",
    "verifying you are human",
    "complete the verification challenge",
    "complete the captcha",
    "подтвердите, что вы человек",
)
TOO_MANY = (
    "too many attempts",
    "too many requests",
    "rate limit exceeded",
    "rate-limited",
    "слишком много попыток",
    "слишком много запросов",
)
TOTP_TEXT = (
    "two-factor",
    "2fa",
    "multi-factor",
    "authenticator",
    "двухфакторн",
    "аутентификатор",
)
# Email verification wording: a code Cursor sends to the account's mailbox.
# Unlike an authenticator-app code it can never be computed from a stored
# secret, so the verification screen always asks the owner.
VERIFICATION_TEXT = (
    "verification code",
    "verify your email",
    "check your email",
    "we sent a code",
    "we've sent a code",
    "код подтверждения",
    "подтвердите почту",
    "проверьте почту",
)
SUCCESS_TEXT = (
    "you can close",
    "successfully logged in",
    "login successful",
    "signed in",
    "approved",
    "успешно",
    "можно закрыть",
    "вход выполнен",
)
APPROVE_BUTTONS = (
    "confirm login",
    "approve",
    "allow access",
    "confirm access",
    "continue",
    "разрешить",
    "подтвердить",
    "продолжить",
)
EMAIL_METHOD_BUTTONS = (
    "continue with email",
    "sign in with email",
    "log in with email",
    "login with email",
    "войти по почте",
)
COOKIE_REJECT_BUTTONS = ("reject all",)
IDENTIFIER_TEXT = ("email", "почт", "e-mail", "username")

type CursorScreen = Literal[
    "credentials",
    "email_method",
    "email",
    "password",
    "totp",
    "verification",
    "code_unknown",
    "approve",
    "done",
    "captcha",
    "loading",
    "unknown",
]


class CursorAction(TypedDict):
    do: Literal["goto", "fill", "click", "wait", "need", "help", "fail", "await_token"]
    url: NotRequired[str]
    kind: NotRequired[Literal["email", "password", "code", "first"]]
    what: NotRequired[Literal["sms_code"]]
    secret: NotRequired[Literal["email", "password", "totp"]]
    submit: NotRequired[bool]
    fresh_window: NotRequired[bool]
    texts: NotRequired[list[str]]
    s: NotRequired[float]
    bad: NotRequired[bool]
    why: NotRequired[str]
    code: NotRequired[str]
    msg: NotRequired[str]
    step: NotRequired[str]


FAIL_MSG = {
    "bad_password": (
        "Неверный пароль Cursor. Проверьте данные входа; автоматические повторные попытки остановлены, "
        "чтобы не заблокировать аккаунт."
    ),
    "bad_totp": "Код 2FA Cursor не принят дважды: проверьте секрет TOTP (и время на сервере).",
    "too_many": "Cursor просит подождать (слишком много попыток входа). Повторите позже.",
    "flow_lost": "Данные авторизации потеряны при перезапуске процесса. Запустите вход заново.",
    "focus_lost": "Страница Cursor сменилась перед вводом. Значение не отправлено; запустите вход заново.",
    "submit_unavailable": (
        "Кнопка продолжения Cursor недоступна. Значение не отправлено повторно; запустите вход заново."
    ),
}
HELP_RU = {
    "captcha": ("Cursor просит пройти проверку (Cloudflare/Turnstile). Пройдите её в окне: вход продолжится сам."),
    "page_stuck": "Страница Cursor не отвечает. Обновите страницу в окне: вход продолжится сам, когда она загрузится.",
    "unknown_screen": (
        "Экран входа Cursor не распознан. Сделайте нужный шаг в окне браузера: вход продолжится сам, когда "
        "страница станет понятной."
    ),
    "code_unknown": "Cursor просит код, но неясно какой. Введите его в окне: вход продолжится сам.",
    "stuck_on_credentials": (
        "Форма входа Cursor не продвигается после ввода данных. Проверьте данные и завершите вход в окне."
    ),
    "stuck_on_email": (
        "Форма входа Cursor не продвигается после ввода почты. Завершите вход в окне: он продолжится сам."
    ),
    "stuck_on_password": "Страница пароля Cursor не продвигается. Проверьте пароль и завершите вход в окне.",
    "stuck_on_totp": "Страница кода 2FA не продвигается. Введите код в окне вручную: вход продолжится сам.",
    "stuck_on_verification": (
        "Страница кода из письма не продвигается. Введите код в окне вручную: вход продолжится сам."
    ),
    "approve_stuck": (
        "Страница подтверждения входа Cursor не продвигается. Подтвердите вход в окне: он продолжится сам."
    ),
}
PERMANENT = ("bad_password", "bad_totp")
NEED_CODE_MESSAGE = "Введите код подтверждения Cursor (страница открыта в окне браузера)."
NEED_CODE_BAD_MESSAGE = "Код не принят Cursor, введите новый код подтверждения."


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _host_path(url: str) -> tuple[str, str]:
    try:
        u = urlparse(url)
        return (u.hostname or "").lower(), (u.path or "").lower()
    except ValueError:
        return "", ""


def _is_cursor(host: str) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in CURSOR_HOST_DOMAINS)


def is_cursor_url(url: str) -> bool:
    host, _ = _host_path(url)
    return _is_cursor(host)


def _attr(i: InputSnapshot) -> str:
    return " ".join((i.name, i.id, i.ac, i.ph, i.aria)).lower()


def _is_identifier(i: InputSnapshot) -> bool:
    return i.type.lower() == "email" or "email" in _attr(i) or "username" in _attr(i)


def _is_code(i: InputSnapshot) -> bool:
    return i.ac.lower() == "one-time-code" or "code" in _attr(i) or i.im == "numeric"


def _visible_inputs(p: PageSnapshot) -> list[InputSnapshot]:
    return [i for i in p.inputs if not i.disabled and i.type.lower() not in ("file", "hidden")]


def _has_button(p: PageSnapshot, phrases: tuple[str, ...]) -> bool:
    return any(_has(button.lower(), phrases) for button in p.buttons)


def classify(p: PageSnapshot) -> CursorScreen:
    """Classify a Cursor sign-in snapshot without mutating it or performing browser I/O."""

    text = p.text.lower()
    inputs = _visible_inputs(p)
    host, _path = _host_path(p.url)
    if (
        p.title.lower().startswith("just a moment")
        or (not text.strip() and not inputs and not p.buttons and not p.has_prompt and not p.switches)
        or (p.ready not in (None, "complete"))
    ):
        return "loading"
    if not _is_cursor(host):
        return "unknown"
    if _has(text, CAPTCHA_TEXT):
        return "captcha"
    if any(i.type == "password" for i in inputs):
        if any(_is_identifier(i) for i in inputs):
            return "credentials"
        return "password"
    if inputs:
        codey = any(_is_code(i) for i in inputs)
        if codey and _has(text, TOTP_TEXT):
            return "totp"
        if codey and _has(text, VERIFICATION_TEXT):
            return "verification"
        if codey:
            return "code_unknown"
        if any(_is_identifier(i) for i in inputs) or _has(text, IDENTIFIER_TEXT):
            return "email"
        return "unknown"
    if _has(text, SUCCESS_TEXT):
        return "done"
    if _has_button(p, EMAIL_METHOD_BUTTONS):
        return "email_method"
    if _has_button(p, APPROVE_BUTTONS):
        return "approve"
    return "unknown"


def detect_errors(p: PageSnapshot) -> set[str]:
    text = p.text.lower()
    errors: set[str] = set()
    if _has(text, BAD_PASSWORD):
        errors.add("bad_password")
    if _has(text, BAD_CODE):
        errors.add("bad_code")
    if _has(text, TOO_MANY):
        errors.add("too_many")
    return errors


def wait(s: float = 2) -> CursorAction:
    return {"do": "wait", "s": s}


def fail(code: str, msg: str) -> CursorAction:
    return {"do": "fail", "code": code, "msg": msg}


class CursorFlow:
    """One instance per attempt. Pass monotonic seconds to ``decide``.

    The login URL is the actual Cursor deep-control login URL of this
    attempt's handshake, captured once at construction: the whole attempt
    navigates to that one link. Fill actions contain credential names only;
    execute each action once, then take a fresh snapshot.
    ``totp_available`` mirrors the stored credentials: a two-factor screen
    uses the stored secret when present, and a record without one asks the
    owner through the existing SMS-code inbox -- exactly like an email
    verification screen, which can never be computed from a secret. An
    undecidable code screen is safe owner help. Help leaves the browser open
    for operator input.
    """

    def __init__(self, login_url: str, *, totp_available: bool = True) -> None:
        self.login_url = login_url
        self.totp_available = totp_available
        self.sub: tuple[str, float] | None = None  # (kind, time) of the last submit
        self.same = 0
        self.totp_retries = 0
        self.unknown_since: float | None = None
        self.loading_since: float | None = None
        self.gotos = 0
        self.last_goto = float("-inf")

    # called by the driver after it has typed an owner-provided code
    def mark(self, kind: Literal["totp", "sms"], now: float) -> None:
        self.sub = (kind, now)

    def _goto(self, url: str, now: float) -> CursorAction:
        self.gotos += 1
        self.last_goto = now
        return {"do": "goto", "url": url}

    def decide(self, p: PageSnapshot, now: float) -> CursorAction:
        kind = classify(p)
        errs = detect_errors(p)
        if "too_many" in errs:
            return fail("too_many", FAIL_MSG["too_many"])
        # The very first navigation always goes to the attempt's login URL:
        # an already-signed-in profile lands on the approval step, a
        # signed-out one walks the sign-in form first.
        if self.gotos == 0:
            return self._goto(self.login_url, now)
        if kind == "loading" or p.busy:
            if self.loading_since is None:
                self.loading_since = now
            if now - self.loading_since < LOADING_MAX:
                return wait(1.5)
            return {"do": "help", "why": "page_stuck"}
        self.loading_since = None
        if kind == "captcha":
            return {"do": "help", "why": "captcha"}
        if _has_button(p, COOKIE_REJECT_BUTTONS):
            return {"do": "click", "texts": list(COOKIE_REJECT_BUTTONS)}
        if kind in ("unknown", "code_unknown"):
            if self.unknown_since is None:
                self.unknown_since = now
            if now - self.unknown_since >= UNKNOWN_GRACE:
                return {"do": "help", "why": "unknown_screen" if kind == "unknown" else "code_unknown"}
            return wait(2)
        self.unknown_since = None
        if kind == "credentials":
            return self._credentials(p, errs, now)
        if kind == "email_method":
            self.sub = None
            return {"do": "click", "texts": list(EMAIL_METHOD_BUTTONS)}
        if kind in ("email", "password"):
            return self._auth(kind, errs, now)
        if kind == "totp":
            return self._totp(errs, now)
        if kind == "verification":
            return {"do": "need", "what": "sms_code", "bad": "bad_code" in errs}
        if kind == "approve":
            self.sub = None
            return {"do": "click", "texts": list(_approve_texts())}
        if kind == "done":
            return {"do": "await_token"}
        return wait(2)

    def _credentials(self, p: PageSnapshot, errs: set[str], now: float) -> CursorAction:
        """The combined sign-in form: type the identifier first, then the password + submit."""

        identifier = next((i for i in _visible_inputs(p) if _is_identifier(i)), None)
        password = next((i for i in _visible_inputs(p) if i.type == "password"), None)
        if password is None:
            return self._goto(self.login_url, now)
        if identifier is not None and not identifier.filled:
            return {"do": "fill", "kind": "email", "secret": "email", "submit": False}
        if password.filled and self.sub and self.sub[0] == "password":
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if "bad_password" in errs:
                return fail("bad_password", FAIL_MSG["bad_password"])
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                return {"do": "help", "why": "stuck_on_credentials"}
            self.sub = None
        if not password.filled:
            self.sub = ("password", now)
            return {"do": "fill", "kind": "password", "secret": "password", "submit": True}
        # Both fields carry text but the page did not move: press the submit
        # button, counted like a submit so a stuck page reaches owner help.
        self.sub = ("password", now)
        return {"do": "click", "texts": list(_submit_texts())}

    def _auth(self, kind: Literal["email", "password"], errs: set[str], now: float) -> CursorAction:
        if self.sub and self.sub[0] == kind:
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if kind == "password" and "bad_password" in errs:
                return fail("bad_password", FAIL_MSG["bad_password"])
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                return {"do": "help", "why": "stuck_on_" + kind}
            self.sub = None
        self.sub = (kind, now)
        if kind == "email":
            return {"do": "fill", "kind": "email", "secret": "email", "submit": True}
        return {"do": "fill", "kind": "password", "secret": "password", "submit": True}

    def _totp(self, errs: set[str], now: float) -> CursorAction:
        if not self.totp_available:
            return {"do": "need", "what": "sms_code", "bad": "bad_code" in errs}
        if self.sub and self.sub[0] == "totp":
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if "bad_code" in errs:
                if self.totp_retries >= 1:
                    return fail("bad_totp", FAIL_MSG["bad_totp"])
                self.totp_retries += 1
                self.sub = ("totp", now)
                return {"do": "fill", "kind": "code", "secret": "totp", "submit": True, "fresh_window": True}
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                return {"do": "help", "why": "stuck_on_totp"}
            self.sub = None
        self.sub = ("totp", now)
        return {"do": "fill", "kind": "code", "secret": "totp", "submit": True, "fresh_window": True}


def _submit_texts() -> tuple[str, ...]:
    """Submit-button fallbacks for a form whose submit control is not found."""

    return ("log in", "sign in", "continue", "войти", "продолжить")


def _approve_texts() -> tuple[str, ...]:
    """Approval-button fallbacks on the deep-control confirmation page."""

    return tuple(APPROVE_BUTTONS)
