"""Pure Google sign-in recognition and attempt-local decisions for the Gemini autologin driver.

Mirrors :mod:`app.modules.autologin.local.screens`,
:mod:`app.modules.autologin.local.grok_screens` and
:mod:`app.modules.autologin.local.cursor_screens` for the Google
authorization flow: a classifier with no I/O, fixed credential-safe message
tables, and a per-attempt :class:`GeminiFlow` state machine whose fill
actions carry credential names only. Recognition uses stable form facts only
-- input types, autocomplete hints, button/text markers and the URL host --
never a proven DOM: the Google sign-in is recognized by its identifier page,
its password page, its authenticator-app or e-mailed one-time-code wording,
the account chooser, the consent page and the manual
``codeassist.google.com/authcode`` redirect page, and every unrecognized
screen degrades to safe owner help after a grace period. Every error or help
message is a fixed repository string, so no credential value can be echoed
through a decision.

The authorization code itself is never classified here: the ``code`` screen
only tells the driver to run the narrow ``/find`` seam, and the value is
validated by the browser client and the onboarding service, never stored in
any decision or message.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlparse

from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot

# The hosts the sign-in actually happens on: the Google authorization, the
# sign-in pages and the manual redirect page that displays the code.
# Navigation is bounded by the browser agent's per-attempt allowlist; this
# module only refuses to classify pages from other hosts (SSO-hosted domains
# are intentionally unreachable and degrade to owner help).
GOOGLE_HOST_DOMAINS = ("accounts.google.com", "codeassist.google.com")

SUBMIT_MIN = 2.5
SUBMIT_WAIT = 12
UNKNOWN_GRACE = 45
LOADING_MAX = 45
# The manual redirect page shows the code once it renders; a page that stays
# unreadable for this long is owner help instead of an infinite wait.
CODE_FIND_MAX = 30

BAD_PASSWORD = (
    "wrong password",
    "incorrect password",
    "неверный пароль",
    "пароль неверен",
)
BAD_EMAIL = (
    "couldn’t find this account",
    "couldn't find this account",
    "couldn’t find your google account",
    "couldn't find your google account",
    "account not found",
    "аккаунт не найден",
)
BAD_CODE = (
    "wrong code",
    "incorrect code",
    "invalid code",
    "неверный код",
    "недействительный код",
    "попробуйте другой код",
)
CAPTCHA_TEXT = (
    "unusual traffic",
    "подозрительная активность",
    "not a robot",
    "вы не робот",
    "captcha",
)
TOO_MANY = (
    "too many",
    "слишком много",
)
TOTP_TEXT = (
    "2-step verification",
    "2-step",
    "двухэтапн",
    "authenticator",
    "аутентификатор",
)
# Email verification wording: a code Google sent to the account's mailbox.
# Unlike an authenticator-app code it can never be computed from a stored
# secret, so the verification screen always asks the owner.
AUTHENTICATOR_CHOICE = ("get a verification code from the google authenticator app",)
VERIFICATION_TEXT = (
    "verify it's you",
    "verify your email",
    "check your email",
    "we sent a code",
    "подтвердите, что это вы",
    "подтвердите почту",
    "проверьте почту",
    "код подтверждения",
)
CHOOSER_TEXT = (
    "choose an account",
    "выберите аккаунт",
    "pilih akun",
)
USE_ANOTHER_TEXT = (
    "use another account",
    "использовать другой аккаунт",
    "gunakan akun lain",
)
CONSENT_TEXT = (
    "wants to access your google account",
    "запрашивает доступ к вашему аккаунту",
    "hasn't verified this app",
    "не прошел проверку безопасности",
    " получите доступ к",  # "...to continue to <app>" consent variants
)
CONSENT_BUTTONS = (
    "continue",
    "продолжить",
    "allow",
    "разрешить",
)
FIRSTPARTY_CONSENT_TEXT = (
    "make sure you downloaded this app from google",
    "pastikan anda mendownload aplikasi ini dari google",
)
FIRSTPARTY_CONSENT_BUTTONS = (*CONSENT_BUTTONS, "login")
EMAIL_BUTTONS = ("next", "далее")

type GeminiScreen = Literal[
    "code",
    "credentials",
    "email",
    "password",
    "totp",
    "totp_choice",
    "verification",
    "code_unknown",
    "chooser",
    "consent",
    "captcha",
    "loading",
    "unknown",
]


class GeminiAction(TypedDict):
    do: Literal[
        "goto",
        "fill",
        "click",
        "wait",
        "need",
        "help",
        "fail",
        "submit_code",
        "await_token",
    ]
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
        "Неверный пароль Google. Проверьте данные входа; автоматические повторные попытки остановлены, "
        "чтобы не заблокировать аккаунт."
    ),
    "bad_email": "Google не нашёл этот аккаунт. Проверьте почту; повторные автоматические попытки остановлены.",
    "bad_totp": "Код 2FA Google не принят дважды: проверьте секрет TOTP (и время на сервере).",
    "too_many": "Google просит подождать (слишком много попыток входа). Повторите позже.",
    "flow_lost": "Данные авторизации потеряны при перезапуске процесса. Запустите вход заново.",
    "focus_lost": "Страница Google сменилась перед вводом. Значение не отправлено; запустите вход заново.",
    "submit_unavailable": (
        "Кнопка продолжения Google недоступна. Значение не отправлено повторно; запустите вход заново."
    ),
}
HELP_RU = {
    "captcha": ("Google просит пройти проверку (CAPTCHA). Пройдите её в окне: вход продолжится сам."),
    "page_stuck": "Страница Google не отвечает. Обновите страницу в окне: вход продолжится сам, когда она загрузится.",
    "unknown_screen": (
        "Экран входа Google не распознан. Сделайте нужный шаг в окне браузера: вход продолжится сам, когда "
        "страница станет понятной."
    ),
    "code_unknown": "Google просит код, но неясно какой. Введите его в окне: вход продолжится сам.",
    "code_not_found": (
        "Страница с кодом авторизации открылась, но код не виден. Скопируйте шаг вручную: вход продолжится сам, "
        "или запустите вход заново."
    ),
    "chooser_stuck": (
        "Google показывает выбор аккаунта без подходящей плитки. Выберите аккаунт в окне: вход продолжится сам."
    ),
    "stuck_on_credentials": (
        "Форма входа Google не продвигается после ввода данных. Проверьте данные и завершите вход в окне."
    ),
    "stuck_on_email": (
        "Форма входа Google не продвигается после ввода почты. Завершите вход в окне: он продолжится сам."
    ),
    "stuck_on_password": "Страница пароля Google не продвигается. Проверьте пароль и завершите вход в окне.",
    "stuck_on_totp": "Страница кода 2FA не продвигается. Введите код в окне вручную: вход продолжится сам.",
    "stuck_on_verification": (
        "Страница кода из письма не продвигается. Введите код в окне вручную: вход продолжится сам."
    ),
    "consent_stuck": ("Страница согласия Google не продвигается. Подтвердите доступ в окне: он продолжится сам."),
}
PERMANENT = ("bad_email", "bad_password", "bad_totp")
NEED_CODE_MESSAGE = "Введите код подтверждения Google (страница открыта в окне браузера)."
NEED_CODE_BAD_MESSAGE = "Код не принят Google, введите новый код подтверждения."


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


def _host_path(url: str) -> tuple[str, str]:
    try:
        u = urlparse(url)
        return (u.hostname or "").lower(), (u.path or "").lower()
    except ValueError:
        return "", ""


def _is_google(host: str) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in GOOGLE_HOST_DOMAINS)


def is_google_url(url: str) -> bool:
    host, _ = _host_path(url)
    return _is_google(host)


def is_authcode_url(url: str) -> bool:
    """Whether the page is the manual redirect page that displays the code."""

    host, path = _host_path(url)
    return host == "codeassist.google.com" and path.startswith("/authcode")


def _attr(i: InputSnapshot) -> str:
    return " ".join((i.name, i.id, i.ac, i.ph, i.aria)).lower()


def _is_identifier(i: InputSnapshot) -> bool:
    return i.type.lower() == "email" or "email" in _attr(i) or "identifier" in _attr(i)


def _is_code(i: InputSnapshot) -> bool:
    return i.ac.lower() == "one-time-code" or "code" in _attr(i) or i.im == "numeric"


def _visible_inputs(p: PageSnapshot) -> list[InputSnapshot]:
    return [i for i in p.inputs if not i.disabled and i.type.lower() not in ("file", "hidden")]


def _has_button(p: PageSnapshot, phrases: tuple[str, ...]) -> bool:
    return any(_has(button.lower(), phrases) for button in p.buttons)


def classify(p: PageSnapshot, *, code_page: Callable[[str], bool] | None = None) -> GeminiScreen:
    """Classify a Google sign-in snapshot without mutating it or performing browser I/O.

    ``code_page`` is the provider's completion-page predicate. The default is
    the manual ``codeassist.google.com/authcode`` page; a provider whose
    authorization completes on a non-Google page (the Antigravity loopback
    callback) supplies its own predicate, which is checked before the Google
    host gate because that completion page is not a Google host.
    """

    page_code = is_authcode_url if code_page is None else code_page
    if code_page is not None and code_page(p.url):
        return "code"
    text = p.text.lower()
    inputs = _visible_inputs(p)
    host, _path = _host_path(p.url)
    if (not text.strip() and not inputs and not p.buttons and not p.has_prompt and not p.switches) or (
        p.ready not in (None, "complete")
    ):
        return "loading"
    if page_code(p.url):
        return "code"
    if not _is_google(host):
        return "unknown"
    if _has(text, CAPTCHA_TEXT):
        return "captcha"
    if _has_button(p, AUTHENTICATOR_CHOICE):
        return "totp_choice"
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
        if any(_is_identifier(i) for i in inputs):
            return "email"
        if _has(text, CHOOSER_TEXT) or _has(text, USE_ANOTHER_TEXT):
            return "chooser"
        if _has(text, CONSENT_TEXT + FIRSTPARTY_CONSENT_TEXT) and _has_button(p, FIRSTPARTY_CONSENT_BUTTONS):
            return "consent"
        return "unknown"
    if _has(text, CHOOSER_TEXT) or _has_button(p, USE_ANOTHER_TEXT):
        return "chooser"
    if _has(text, CONSENT_TEXT + FIRSTPARTY_CONSENT_TEXT) and _has_button(p, FIRSTPARTY_CONSENT_BUTTONS):
        return "consent"
    return "unknown"


def detect_errors(p: PageSnapshot) -> set[str]:
    text = p.text.lower()
    errors: set[str] = set()
    if _has(text, BAD_EMAIL):
        errors.add("bad_email")
    if _has(text, BAD_PASSWORD):
        errors.add("bad_password")
    if _has(text, BAD_CODE):
        errors.add("bad_code")
    if _has(text, TOO_MANY):
        errors.add("too_many")
    return errors


def wait(s: float = 2) -> GeminiAction:
    return {"do": "wait", "s": s}


def fail(code: str, msg: str) -> GeminiAction:
    return {"do": "fail", "code": code, "msg": msg}


class GeminiFlow:
    """One instance per attempt. Pass monotonic seconds to ``decide``.

    The authorization URL is the actual Google authorization URL of this
    attempt's flow, captured once at construction: the whole attempt
    navigates to that one link, and the manual redirect page that displays
    the code is reached only by Google's own redirects. Fill actions contain
    credential names only; execute each action once, then take a fresh
    snapshot. ``totp_available`` mirrors the stored credentials: a
    two-factor screen uses the stored secret when present, and a record
    without one asks the owner through the existing SMS-code inbox -- exactly
    like an email verification screen, which can never be computed from a
    secret. An undecidable code screen is safe owner help. The account
    chooser is answered only through the confirmed tile of the record's own
    email or the explicit "use another account" control; anything else is
    owner help. Help leaves the browser open for operator input.
    """

    def __init__(
        self,
        authorization_url: str,
        *,
        totp_available: bool = True,
        email: str = "",
        code_page: Callable[[str], bool] | None = None,
    ) -> None:
        self.authorization_url = authorization_url
        self.totp_available = totp_available
        self.email = email.strip().lower()
        # The provider's completion-page predicate; ``None`` keeps the manual
        # authcode page (see ``classify``).
        self.code_page = code_page
        self.sub: tuple[str, float] | None = None  # (kind, time) of the last submit
        self.same = 0
        self.totp_retries = 0
        self.code_since: float | None = None
        self.unknown_since: float | None = None
        self.loading_since: float | None = None
        self.gotos = 0
        self.last_goto = float("-inf")

    # called by the driver after it has typed an owner-provided code
    def mark(self, kind: Literal["totp", "sms"], now: float) -> None:
        self.sub = (kind, now)

    # called by the driver after it handed the found authorization code over
    def mark_code(self, now: float) -> None:
        self.sub = ("code", now)

    @property
    def code_submitted(self) -> bool:
        return self.sub is not None and self.sub[0] == "code"

    def _goto(self, url: str, now: float) -> GeminiAction:
        self.gotos += 1
        self.last_goto = now
        return {"do": "goto", "url": url}

    def decide(self, p: PageSnapshot, now: float) -> GeminiAction:
        kind = classify(p, code_page=self.code_page)
        errs = detect_errors(p)
        if "too_many" in errs:
            return fail("too_many", FAIL_MSG["too_many"])
        # The very first navigation always goes to the attempt's authorization
        # URL: an already-signed-in profile lands on the chooser/consent step,
        # a signed-out one walks the sign-in form first.
        if self.gotos == 0:
            return self._goto(self.authorization_url, now)
        if kind == "loading" or (p.busy and kind in ("unknown", "code_unknown")):
            if self.loading_since is None:
                self.loading_since = now
            if now - self.loading_since < LOADING_MAX:
                return wait(1.5)
            return {"do": "help", "why": "page_stuck"}
        self.loading_since = None
        if kind == "code":
            if self.code_submitted:
                return {"do": "await_token"}
            if self.code_since is None:
                self.code_since = now
            if now - self.code_since >= CODE_FIND_MAX:
                return {"do": "help", "why": "code_not_found"}
            return {"do": "submit_code"}
        self.code_since = None
        if kind == "captcha":
            return {"do": "help", "why": "captcha"}
        if kind in ("unknown", "code_unknown"):
            if self.unknown_since is None:
                self.unknown_since = now
            if now - self.unknown_since >= UNKNOWN_GRACE:
                return {"do": "help", "why": "unknown_screen" if kind == "unknown" else "code_unknown"}
            return wait(2)
        self.unknown_since = None
        if kind == "credentials":
            return self._credentials(p, errs, now)
        if kind == "email":
            return self._auth("email", errs, now)
        if kind == "password":
            return self._auth("password", errs, now)
        if kind == "totp_choice":
            self.sub = None
            return {"do": "click", "texts": list(AUTHENTICATOR_CHOICE)}
        if kind == "totp":
            return self._totp(errs, now)
        if kind == "verification":
            return {"do": "need", "what": "sms_code", "bad": "bad_code" in errs}
        if kind == "chooser":
            return self._chooser(p, now)
        if kind == "consent":
            self.sub = None
            firstparty = _has(p.text.lower(), FIRSTPARTY_CONSENT_TEXT)
            return {"do": "click", "texts": list(FIRSTPARTY_CONSENT_BUTTONS if firstparty else CONSENT_BUTTONS)}
        return wait(2)

    def _credentials(self, p: PageSnapshot, errs: set[str], now: float) -> GeminiAction:
        """The combined sign-in form: type the identifier first, then the password + submit."""

        identifier = next((i for i in _visible_inputs(p) if _is_identifier(i)), None)
        password = next((i for i in _visible_inputs(p) if i.type == "password"), None)
        if password is None:
            return self._goto(self.authorization_url, now)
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
        return {"do": "click", "texts": list(EMAIL_BUTTONS)}

    def _chooser(self, p: PageSnapshot, now: float) -> GeminiAction:
        """Answer the account chooser only through a confirmed, explicit control."""

        self.sub = None
        tile = next(
            (
                button
                for button in p.buttons
                if self.email and self.email in button.lower() and "remove" not in button.lower()
            ),
            None,
        )
        if tile is not None:
            return {"do": "click", "texts": [tile]}
        if _has_button(p, USE_ANOTHER_TEXT):
            return {"do": "click", "texts": list(USE_ANOTHER_TEXT)}
        return {"do": "help", "why": "chooser_stuck"}

    def _auth(self, kind: Literal["email", "password"], errs: set[str], now: float) -> GeminiAction:
        if self.sub and self.sub[0] == kind:
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if kind == "email" and "bad_email" in errs:
                return fail("bad_email", FAIL_MSG["bad_email"])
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

    def _totp(self, errs: set[str], now: float) -> GeminiAction:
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

    return ("next", "далее", "continue", "продолжить")
