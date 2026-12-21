"""Pure GitHub sign-in recognition and attempt-local decisions for the Copilot autologin driver.

Mirrors :mod:`app.modules.autologin.local.screens` for ``github.com``: a
classifier with no I/O, fixed credential-safe message tables, and a
per-attempt :class:`GitHubFlow` state machine whose fill actions carry
credential names only. The recognized screens are the combined GitHub login
form (identifier plus password), the split identifier and password forms,
TOTP, SMS two-factor, the device-code page at ``/login/device``, the OAuth
authorize consent, and the connected confirmation. Every other screen
degrades to safe owner help after a grace period, and every error or help
message is a fixed repository string, so no credential value can be echoed
through a decision.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlparse

from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

GITHUB_HOST_DOMAIN = "github.com"
GITHUB_DEVICE_URL = "https://github.com/login/device"

SUBMIT_MIN = 2.5
SUBMIT_WAIT = 12
UNKNOWN_GRACE = 45
LOADING_MAX = 45

BAD_PASSWORD = (
    "incorrect username or password",
    "incorrect login or password",
    "incorrect password",
    "wrong password",
    "неверный пароль",
    "неправильный пароль",
)
BAD_CODE = (
    "code you entered",
    "invalid code",
    "incorrect code",
    "wrong code",
    "code has expired",
    "неверный код",
    "код недействителен",
)
TOO_MANY = (
    "too many failed",
    "maximum number of login attempts",
    "rate limit",
    "слишком много попыток",
)
TOTP_TEXT = ("two-factor", "двухфакторн", "authentication code", "two-step")
SMS_TEXT = ("text message", "sms", "смс")
SUCCESS_TEXT = (
    "congratulations",
    "all set",
    "device connected",
    "успешно",
    "можно закрыть",
)
CONSENT_BUTTONS = ("authorize",)
SIGNIN_BUTTONS = ("sign in", "подтвердить вход", "войти")
CONTINUE_BUTTONS = ("continue", "verify", "подтвердить", "продолжить")

type GitHubScreen = Literal[
    "credentials",
    "identifier",
    "password",
    "totp",
    "sms",
    "device_code",
    "consent",
    "device_done",
    "loading",
    "unknown",
]


class GitHubAction(TypedDict):
    do: Literal["goto", "fill", "click", "wait", "need", "help", "fail", "await_token"]
    url: NotRequired[str]
    kind: NotRequired[Literal["email", "password", "code", "first"]]
    what: NotRequired[Literal["sms_code"]]
    secret: NotRequired[Literal["email", "password", "totp", "user_code"]]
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
        "Неверный пароль GitHub. Проверьте данные входа; автоматические повторные попытки остановлены, "
        "чтобы не заблокировать аккаунт."
    ),
    "bad_email": "Имя аккаунта GitHub не принято: проверьте данные входа.",
    "bad_totp": "Код 2FA GitHub не принят дважды: проверьте секрет TOTP (и время на сервере).",
    "too_many": "GitHub просит подождать (слишком много попыток входа). Повторите позже.",
    "device_rejected": "Код устройства отклонён GitHub. Запустите вход заново позже.",
}
HELP_RU = {
    "page_stuck": (
        "Страница GitHub не отвечает. Обновите страницу в окне: вход продолжится сам, когда она загрузится."
    ),
    "unknown_screen": (
        "Экран входа GitHub не распознан. Сделайте нужный шаг в окне: вход продолжится сам, когда "
        "страница станет понятной."
    ),
    "stuck_on_credentials": (
        "Форма входа GitHub не продвигается после ввода данных. Проверьте данные и завершите вход в окне."
    ),
    "stuck_on_identifier": (
        "Форма входа GitHub не продвигается после ввода почты. Завершите вход в окне: он продолжится сам."
    ),
    "stuck_on_password": ("Страница пароля GitHub не продвигается. Проверьте пароль и завершите вход в окне."),
    "stuck_on_totp": "Страница кода 2FA не продвигается. Введите код в окне вручную: вход продолжится сам.",
    "device_code_stuck": (
        "Страница ввода кода устройства не продвигается. Введите код в окне вручную: вход продолжится сам."
    ),
}
PERMANENT = ("bad_password", "bad_email", "bad_totp")
NEED_CODE_MESSAGE = "Введите код двухфакторной проверки GitHub (страница открыта в окне браузера)."
NEED_CODE_BAD_MESSAGE = "Код не принят GitHub, введите новый код двухфакторной проверки."


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _host_path(url: str) -> tuple[str, str]:
    try:
        u = urlparse(url)
        return (u.hostname or "").lower(), (u.path or "").lower()
    except ValueError:
        return "", ""


def _attr(i: InputSnapshot) -> str:
    return " ".join((i.name, i.id, i.ac, i.ph, i.aria)).lower()


def _is_github(host: str) -> bool:
    return host == GITHUB_HOST_DOMAIN or host.endswith(f".{GITHUB_HOST_DOMAIN}")


def _is_identifier(i: InputSnapshot) -> bool:
    kind = i.type.lower()
    return "login" in _attr(i) or "username" in _attr(i) or kind == "email" or "email" in _attr(i)


def _is_code(i: InputSnapshot) -> bool:
    return i.ac.lower() == "one-time-code" or "code" in _attr(i) or i.im == "numeric"


def _visible_inputs(p: PageSnapshot) -> list[InputSnapshot]:
    return [i for i in p.inputs if not i.disabled and i.type.lower() not in ("file", "hidden")]


def classify(p: PageSnapshot) -> GitHubScreen:
    """Classify a GitHub sign-in snapshot without mutating it or performing browser I/O."""
    text = p.text.lower()
    inputs = _visible_inputs(p)
    host, path = _host_path(p.url)
    if (
        p.title.lower().startswith("just a moment")
        or (not text.strip() and not inputs and not p.buttons and not p.has_prompt and not p.switches)
        or (p.ready not in (None, "complete"))
    ):
        return "loading"
    if not _is_github(host):
        return "unknown"
    if any(i.type == "password" for i in inputs):
        if any(_is_identifier(i) for i in inputs):
            return "credentials"
        return "password"
    if inputs:
        if path.startswith("/login/device"):
            return "device_code"
        if any(_is_code(i) for i in inputs):
            if _has(text, TOTP_TEXT):
                return "totp"
            if _has(text, SMS_TEXT):
                return "sms"
            if _has(text, ("device code", "код устройства")):
                return "device_code"
        if any(_is_identifier(i) for i in inputs):
            return "identifier"
        return "unknown"
    if _has(text, SUCCESS_TEXT):
        return "device_done"
    buttons = [b.lower() for b in p.buttons]
    if any(_has(b, CONSENT_BUTTONS) for b in buttons):
        return "consent"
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


def wait(s: float = 2) -> GitHubAction:
    return {"do": "wait", "s": s}


def fail(code: str, msg: str) -> GitHubAction:
    return {"do": "fail", "code": code, "msg": msg}


class GitHubFlow:
    """One instance per attempt. Pass monotonic seconds to ``decide``.

    Fill actions contain credential names only. Execute each action once,
    then take a fresh snapshot. ``totp_available`` mirrors the stored
    credentials: a record without a TOTP secret asks the owner for the 2FA
    code through the existing SMS-code inbox instead of guessing, and an
    undecidable two-factor screen is safe owner help. Help leaves the
    browser open for operator input.
    """

    def __init__(self, device_url: str = GITHUB_DEVICE_URL, *, totp_available: bool = True) -> None:
        self.device_url = device_url
        self.totp_available = totp_available
        self.sub: tuple[str, float] | None = None  # (kind, time) of the last submit
        self.same = 0
        self.totp_retries = 0
        self.unknown_since: float | None = None
        self.loading_since: float | None = None
        self.gotos = 0
        self.last_goto = float("-inf")

    # called by the driver after it has typed an owner-provided 2FA code
    def mark(self, kind: Literal["totp", "sms"], now: float) -> None:
        self.sub = (kind, now)

    def _goto(self, url: str, now: float) -> GitHubAction:
        self.gotos += 1
        self.last_goto = now
        return {"do": "goto", "url": url}

    def decide(self, p: PageSnapshot, now: float) -> GitHubAction:
        kind = classify(p)
        errs = detect_errors(p)
        if "too_many" in errs:
            return fail("too_many", FAIL_MSG["too_many"])
        # The very first navigation always goes to the device-code page: an
        # already-signed-in session lands on the code entry, a signed-out one
        # is redirected to the GitHub login form and comes back after sign-in.
        if self.gotos == 0:
            return self._goto(self.device_url, now)
        if kind == "loading" or p.busy:
            if self.loading_since is None:
                self.loading_since = now
            if now - self.loading_since < LOADING_MAX:
                return wait(1.5)
            return {"do": "help", "why": "page_stuck"}
        self.loading_since = None
        if kind in ("credentials", "password") and "bad_password" in errs:
            return fail("bad_password", FAIL_MSG["bad_password"])
        if kind == "unknown":
            if self.unknown_since is None:
                self.unknown_since = now
            if now - self.unknown_since >= UNKNOWN_GRACE:
                return {"do": "help", "why": "unknown_screen"}
            return wait(2)
        self.unknown_since = None
        if kind == "credentials":
            return self._credentials(p, errs, now)
        if kind in ("identifier", "password"):
            return self._auth(kind, errs, now)
        if kind == "totp":
            return self._totp(errs, now)
        if kind == "sms":
            return {"do": "need", "what": "sms_code", "bad": "bad_code" in errs}
        if kind == "device_code":
            return self._device_code(errs, now)
        if kind == "consent":
            self.sub = None
            return {"do": "click", "texts": list(CONSENT_BUTTONS)}
        if kind == "device_done":
            return {"do": "await_token"}
        return wait(2)

    def _credentials(self, p: PageSnapshot, errs: set[str], now: float) -> GitHubAction:
        """The combined login form: type the identifier first, then the password + submit."""
        identifier = next((i for i in _visible_inputs(p) if _is_identifier(i)), None)
        password = next((i for i in _visible_inputs(p) if i.type == "password"), None)
        if password is None:
            return self._goto(self.device_url, now)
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
        # Both fields carry text but the page did not move: press the sign-in
        # button, counted like a submit so a stuck page reaches owner help.
        self.sub = ("password", now)
        return {"do": "click", "texts": list(SIGNIN_BUTTONS)}

    def _auth(self, kind: Literal["identifier", "password"], errs: set[str], now: float) -> GitHubAction:
        if self.sub and self.sub[0] == kind:
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if kind == "password" and "bad_password" in errs:
                return fail("bad_password", FAIL_MSG["bad_password"])
            if kind == "identifier" and errs:
                return fail("bad_email", FAIL_MSG["bad_email"])
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                return {"do": "help", "why": "stuck_on_" + kind}
            self.sub = None
        self.sub = (kind, now)
        if kind == "identifier":
            return {"do": "fill", "kind": "email", "secret": "email", "submit": True}
        return {"do": "fill", "kind": "password", "secret": "password", "submit": True}

    def _totp(self, errs: set[str], now: float) -> GitHubAction:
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

    def _device_code(self, errs: set[str], now: float) -> GitHubAction:
        if self.sub and self.sub[0] == "user_code":
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if "bad_code" in errs:
                return fail("device_rejected", FAIL_MSG["device_rejected"])
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                return {"do": "help", "why": "device_code_stuck"}
            self.sub = None
        self.sub = ("user_code", now)
        return {"do": "fill", "kind": "code", "secret": "user_code", "submit": True}
