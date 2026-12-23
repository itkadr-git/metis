"""Pure sign-in recognition and attempt-local decisions for an async browser worker."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from math import floor, isfinite
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class InputSnapshot:
    type: str = "text"
    name: str = ""
    id: str = ""
    ac: str = ""
    im: str = ""
    ph: str = ""
    aria: str = ""
    disabled: bool = False
    filled: bool = False


@dataclass(frozen=True, slots=True)
class SwitchSnapshot:
    label: str
    checked: bool = False
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class FrameBounds:
    left: float
    top: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class FrameSnapshot:
    src: str
    # Supply bounds only for visible frames, in native viewport pixels.
    bounds: FrameBounds | None = None


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    url: str = ""
    title: str = ""
    text: str = ""
    inputs: Sequence[InputSnapshot] = ()
    switches: Sequence[SwitchSnapshot] = ()
    frames: Sequence[FrameSnapshot] = ()
    buttons: Sequence[str] = ()
    has_prompt: bool = False
    combos: int = 0
    busy: bool = False
    ready: str | None = None


class Action(TypedDict):
    do: Literal[
        "goto",
        "fill",
        "click",
        "switch",
        "wait",
        "need",
        "help",
        "fail",
        "await_token",
        "choose_account",
        "scroll",
        "captcha",
    ]
    url: NotRequired[str]
    kind: NotRequired[Literal["email", "password", "code"]]
    secret: NotRequired[Literal["email", "password", "totp", "device_code"]]
    submit: NotRequired[bool]
    fresh_window: NotRequired[bool]
    texts: NotRequired[list[str]]
    match: NotRequired[str]
    s: NotRequired[float]
    what: NotRequired[Literal["phone", "sms_code"]]
    bad: NotRequired[bool]
    why: NotRequired[str]
    code: NotRequired[str]
    msg: NotRequired[str]
    dy: NotRequired[int]
    x: NotRequired[int]
    y: NotRequired[int]
    reload: NotRequired[bool]
    step: NotRequired[str]


type AuthScreen = Literal["email", "password", "totp", "sms", "phone"]
type Screen = (
    AuthScreen
    | Literal[
        "captcha",
        "cloudflare",
        "server_error",
        "loading",
        "error_page",
        "session_ended",
        "landing",
        "logged_in",
        "choose_workspace",
        "choose_account",
        "device_code",
        "device_done",
        "device_switch_off",
        "device_consent",
        "email_code",
        "google_identifier",
        "code_unknown",
        "unknown",
    ]
)

DEVICE_PATH = "/codex/device"
DEVICE_CALLBACK_PATH = "/deviceauth/callback"
DEVICE_URL = "https://auth.openai.com/codex/device"
SUBMIT_MIN = 2.5
SUBMIT_WAIT = 12
UNKNOWN_GRACE = 45
LOADING_MAX = 45
SETTINGS_URL = "https://chatgpt.com/#settings/Security"
CHATGPT_LOGIN_URL = "https://chatgpt.com/auth/login"
LOGIN_URL = "https://auth.openai.com/log-in"
COOKIE_REJECT = ("reject non-essential", "reject all", "decline", "отклонить")

CAPTCHA_FRAMES = ("recaptcha", "hcaptcha", "turnstile", "challenges.cloudflare", "arkoselabs", "funcaptcha", "captcha")
CAPTCHA_TEXT = (
    "verify you are human",
    "verifying you are human",
    "are you a robot",
    "подтвердите, что вы человек",
    "проверка безопасности",
    "security check",
    "complete the captcha",
)
AUTHENTICATOR = (
    "authenticator",
    "аутентификатор",
    "authentication app",
    "приложени",
    "двухфакторн",
    "two-factor",
    "2fa",
    "multi-factor",
)
SMS = (
    "sms",
    "text message",
    "смс",
    "сообщение на",
    "sent to your phone",
    "phone number ending",
    "на ваш телефон",
    "на номер",
)
EMAIL_CODE = ("check your inbox", "email", "почт", "e-mail")
BAD_PASSWORD = (
    "incorrect password",
    "wrong password",
    "password is incorrect",
    "incorrect email address or password",
    "неверный пароль",
    "неправильный пароль",
    "неверный адрес электронной почты или пароль",
)
BAD_CODE = (
    "incorrect code",
    "invalid code",
    "wrong code",
    "code is incorrect",
    "code you entered",
    "code is invalid",
    "неверный код",
    "недействительный код",
    "неправильный код",
    "код неверен",
    "expired code",
    "code has expired",
)
ERROR_PAGE = (
    "oops, an error occurred",
    "route error",
    "invalid content type",
    "something went wrong",
    "произошла ошибка",
)
ERROR_RETRIES = 2
# ("Страница недоступна ... HTTP ERROR 500"); the address of such a page may be chrome-error://chromewebdata/
SERVER_ERROR_TEXT = (
    "this page isn't working",
    "this page isn\u2019t working",
    "страница недоступна",
    "не может обработать этот запрос",
    "can't currently handle this request",
    "can\u2019t currently handle this request",
)
SERVER_ERROR_RE = re.compile(r"http error 5\d\d")
SERVER_ERROR_RESTARTS = 3
SESSION_ENDED_TEXT = (
    "your session has ended",
    "ваш сеанс завершен",
    "ваш сеанс завершён",
    "сеанс завершен",
    "сеанс завершён",
)
FATAL_TEXT = {
    "too_many": (
        "too many requests",
        "too many attempts",
        "too many login attempts",
        "too many tries",
        "you've made too many",
        "you have made too many",
        "rate limit exceeded",
        "rate-limited",
        "слишком много попыток",
        "слишком много запросов",
    ),
    "account_blocked": (
        "has been deactivated",
        "account is suspended",
        "account has been disabled",
        "deleted or deactivated",
        "аккаунт заблокирован",
        "аккаунт деактивирован",
    ),
}
PHONE_TEXT = ("phone number", "your phone", "номер телефона", "verify your phone", "add a phone")
BAD_PHONE = ("invalid phone", "enter a valid phone", "неверный номер", "некорректный номер")
SUCCESS_TEXT = (
    "you can close",
    "device connected",
    "successfully",
    "signed in",
    "success",
    "успешно",
    "можете закрыть",
    "можно закрыть",
)
CONSENT_BUTTONS = ("authorize", "allow", "continue", "approve", "разреш", "продолж", "подтверд")
LANDING_BUTTONS = ("log in", "login", "sign in", "войти")
SWITCH_OFF_TEXT = ("enable device code sign-in", "enable device code authorization", "включите вход по коду устройства")
SIGNUP_BUTTONS = ("sign up", "зарегистр")
DISABLED_GRACE = 12
SWITCH_SCROLL_DY = 900
SWITCH_CONFIRM = 6  # seconds to see the switch on after a click
SWITCH_TRIES = 3
CAPTCHA_GRACE = 60
CAPTCHA_TRIES = 3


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


def _is_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _is_cloudflare_frame(frame: FrameSnapshot) -> bool:
    return _host_path(frame.src)[0] == "challenges.cloudflare.com"


def _is_cloudflare(page: PageSnapshot, host: str, path: str) -> bool:
    if not any(_is_domain(host, domain) for domain in ("openai.com", "chatgpt.com")):
        return False
    if any(_is_cloudflare_frame(frame) for frame in page.frames):
        return True
    if path.startswith("/cdn-cgi/challenge-platform/"):
        return True
    # Cloudflare footer text alone does not identify an embedded challenge.
    if any(_has(frame.src.lower(), CAPTCHA_FRAMES) for frame in page.frames):
        return False
    text = page.text.lower()
    return "cloudflare" in text and _has(text, CAPTCHA_TEXT)


def _cloudflare_point(page: PageSnapshot) -> tuple[int, int]:
    for frame in page.frames:
        bounds = frame.bounds
        if bounds is None or not _is_cloudflare_frame(frame):
            continue
        left, top, width, height = bounds.left, bounds.top, bounds.width, bounds.height
        if not all(isfinite(n) for n in (left, top, width, height)) or width <= 0 or height <= 0:
            continue
        x = left + min(22, width / 4) + 0.5
        y = top + height / 2 + 0.5
        if 0 <= x < 1280 and 0 <= y < 800:
            point = floor(x), floor(y)
            if left <= point[0] < left + width and top <= point[1] < top + height:
                return point
    return 213, 336


def classify(p: PageSnapshot) -> Screen:
    """Classify a snapshot without mutating it or performing browser I/O."""
    text = p.text.lower()

    inputs = [i for i in p.inputs if not i.disabled and i.type.lower() not in ("file", "hidden")]
    host, path = _host_path(p.url)
    if host == "accounts.google.com" and path == "/v3/signin/identifier":
        return "google_identifier"
    if _is_cloudflare(p, host, path):
        return "cloudflare"
    frames = " ".join(frame.src.lower() for frame in p.frames)
    if _has(frames, CAPTCHA_FRAMES) or _has(text, CAPTCHA_TEXT) or "/cdn-cgi/challenge" in path:
        return "captcha"

    # Needs no form fields; checked before "loading" because such a page has little text and must not wait 45 s
    if not inputs and (
        p.url.lower().startswith("chrome-error:")
        or (
            any(_is_domain(host, domain) for domain in ("openai.com", "chatgpt.com"))
            and (SERVER_ERROR_RE.search(text) or _has(text, SERVER_ERROR_TEXT))
        )
    ):
        return "server_error"
    if (
        p.title.lower().startswith("just a moment")
        or (not text.strip() and not inputs and not p.buttons and not p.has_prompt and not p.switches)
        or (p.ready not in (None, "complete"))
    ):
        return "loading"
    if _has(text, ERROR_PAGE) or _has(p.title.lower(), ("oops", "error occurred")):
        if not any(i.type in ("password", "email") for i in inputs):
            return "error_page"

    if not inputs and _has(text, SESSION_ENDED_TEXT):
        return "session_ended"

    buttons = [b.lower() for b in p.buttons]

    if (
        _is_domain(host, "chatgpt.com")
        and any(_has(b, LANDING_BUTTONS) for b in buttons)
        and any(_has(b, SIGNUP_BUTTONS) for b in buttons)
    ):
        return "landing"
    if _is_domain(host, "chatgpt.com") and (path.startswith("/settings") or "#settings" in p.url.lower()):
        return "logged_in"

    if path.startswith("/workspace") or _has(text, ("choose a workspace", "выберите рабочее пространство")):
        if not inputs:
            return "choose_workspace"

    if "choose-an-account" in path or _has(text, ("choose an account", "выберите аккаунт", "выберите учетную запись")):
        if not inputs:
            return "choose_account"
    if any(i.type == "password" for i in inputs):
        return "password"
    if path.startswith(DEVICE_PATH) or path.startswith(DEVICE_CALLBACK_PATH) or "device" in path and "codex" in path:
        if inputs:
            return "device_code"
        if _has(text, SUCCESS_TEXT):
            return "device_done"
        if _has(text, SWITCH_OFF_TEXT):
            return "device_switch_off"  # the consent page of a switched-off account also has a Continue button
        if any(_has(b, CONSENT_BUTTONS) for b in buttons):
            return "device_consent"

    # one box per character (name character_1..character_9)
    if inputs and (
        "deviceauth" in path
        or _has(text, ("device code", "character code"))
        or sum(1 for i in inputs if "character_" in i.name.lower()) >= 6
    ):
        return "device_code"
    if inputs:
        if any(
            i.type == "tel" or "phone" in _attr(i) or "tel" == i.ac.lower() or "номер" in i.ph.lower() for i in inputs
        ):
            return "phone"
        codey = any(i.ac.lower() == "one-time-code" or "code" in _attr(i) or i.im == "numeric" for i in inputs)
        if codey or (
            _has(text, ("enter the code", "verification code", "код подтверждения", "введите код"))
            and not any(i.type == "email" for i in inputs)
        ):
            if _has(text, AUTHENTICATOR):
                return "totp"
            if _has(text, SMS):
                return "sms"
            if _has(text, EMAIL_CODE):
                return "email_code"
            return "code_unknown"
        if _has(text, PHONE_TEXT) and p.combos > 0:
            return "phone"  # phone page by its country selector + the words, when the input has no telling attributes
        if any(i.type == "email" or "email" in _attr(i) or "username" in _attr(i) for i in inputs):
            return "email"
        if len(inputs) == 1 and inputs[0].type in ("text", "") and _has(text, ("email", "почт")):
            return "email"
        return "unknown"

    if _has(text, SWITCH_OFF_TEXT):
        return "device_switch_off"
    if "consent" in path or (
        _has(text, ("codex", "device")) and any(_has(b, CONSENT_BUTTONS) for b in buttons) and host == "auth.openai.com"
    ):
        return "device_consent"
    if _is_domain(host, "chatgpt.com"):
        if any(_has(b, LANDING_BUTTONS) for b in buttons) and not p.has_prompt:
            return "landing"
        if p.has_prompt or "/auth/" not in path:
            return "logged_in"
    return "unknown"


def detect_errors(p: PageSnapshot) -> set[str]:
    text = p.text.lower()
    e = set()
    if _has(text, BAD_PASSWORD):
        e.add("bad_password")
    if _has(text, BAD_CODE):
        e.add("bad_code")
    if _has(text, BAD_PHONE):
        e.add("bad_phone")
    for k, ph in FATAL_TEXT.items():
        if _has(text, ph):
            e.add(k)
    return e


def find_device_switch(p: PageSnapshot) -> SwitchSnapshot | None:
    for s in p.switches:
        lab = s.label.lower()
        if ("device" in lab and "code" in lab) or "codex" in lab or ("код" in lab and "устройств" in lab):
            return s
    return None


def wait(s: float = 2) -> Action:
    return {"do": "wait", "s": s}


def fail(code: str, msg: str) -> Action:
    return {"do": "fail", "code": code, "msg": msg}


FAIL_MSG = {
    "bad_password": (
        "Неверный пароль. Проверьте данные входа (повторные попытки остановлены, чтобы не заблокировать аккаунт)."
    ),
    "bad_totp": "Код 2FA не принят дважды: проверьте секрет TOTP (и время на сервере).",
    "bad_email": "Почта не принята OpenAI: проверьте данные входа.",
    "too_many": "OpenAI просит подождать (слишком много попыток). Повторите позже.",
    "account_blocked": "Аккаунт ChatGPT заблокирован или отключён.",
    "device_disabled": (
        "Не удаётся включить вход по коду. Включите «Вход по коду устройства для Codex» в Settings → Security "
        "(для рабочих пространств Team/Enterprise — в настройках рабочего пространства)."
    ),
    "device_rejected": (
        "Код устройства отклонён. Включите вход по коду в Settings → Security (для рабочих пространств — в "
        "настройках рабочего пространства) и повторите."
    ),
}
HELP_RU = {
    "page_error": (
        "OpenAI показал страницу ошибки («Oops, an error occurred») даже после двух нажатий «Try again». "
        "Нажмите «Try again» или обновите страницу в окне и повторите шаг."
    ),
    "captcha": "OpenAI просит пройти проверку (капча). Пройдите её в окне: вход продолжится сам.",
    "unknown_screen": (
        "Экран входа не распознан. Сделайте нужный шаг в окне: вход продолжится сам, когда страница станет понятной."
    ),
    "unknown_code_screen": "OpenAI просит код, но неясно какой. Введите его в окне.",
    "country_not_set": (
        "Не удалось выбрать страну {c} на странице OpenAI (или не видно, что выбрано). Выберите страну и "
        "введите номер в окне."
    ),
    "email_code": "OpenAI просит код из письма. Введите его в окне (код придёт на почту аккаунта).",
    "federated_sign_in": "OpenAI снова перенаправил вход в Google. Завершите вход через Google в окне.",
    "sms_channel_not_set": (
        "Не удалось выбрать отправку кода по SMS (OpenAI предлагает WhatsApp). Выберите «Text Message» в окне "
        "и нажмите Continue."
    ),
    "phone_page_not_reached": (
        "Не удалось вернуться на страницу ввода номера (OpenAI не показал её за 15 секунд). Нажмите «Назад» "
        "или откройте страницу ввода номера в окне и введите новый номер."
    ),
    "server_error": (
        "OpenAI три раза подряд показал страницу ошибки сервера (HTTP 500), автоматический перезапуск входа "
        "не помог. Отмените вход и запустите его заново позже или пройдите вход в окне вручную."
    ),
    "session_ended": (
        "OpenAI пишет «Your session has ended», а кнопка «Log in» не срабатывает. Нажмите «Log in» в окне: "
        "вход продолжится сам."
    ),
    "choose_account_stuck": (
        "OpenAI просит выбрать аккаунт, а выбор не срабатывает. Выберите аккаунт в окне: вход продолжится сам."
    ),
}
PERMANENT = ("bad_password", "bad_totp", "bad_email", "account_blocked", "device_disabled")


class Flow:
    """One instance per attempt. Pass monotonic seconds to decide() and mark().

    Fill actions contain credential names only. Execute each action once, then
    take a fresh snapshot. Help leaves the browser open for operator input.
    """

    def __init__(self, device_url: str = DEVICE_URL, start_url: str = CHATGPT_LOGIN_URL) -> None:
        self.device_url, self.start_url = device_url, start_url
        self.phase = "login"  # login -> settings -> device
        self.sub: tuple[str, float] | None = None  # (kind, time) of the last submit
        self.same = 0
        self.totp_retries = 0
        self.unknown_since: float | None = None
        self.settings_nav: float | None = None
        self.settings_clicked: float | None = None
        self.settings_step = 0  # 0 = scroll next, 1 = click next, 2 = waiting for the switch to turn on
        self.settings_tries = 0
        self.settings_polls = 0
        self.notes: list[str] = []
        self.gotos = 0
        self.last_goto = float("-inf")
        self.landing_clicks = 0
        self.workspace_clicks = 0
        self.error_retries = 0
        self.error_click: float | None = None
        self.last_fill: AuthScreen | None = None
        self.loading_since: float | None = None
        self.login_redirects = 0
        self.google_recovery_used = False
        self.cookie_clicks = 0
        self.last_cookie = float("-inf")
        self.rejections = 0
        self.settings_done = False
        self.switch_off_seen = 0
        self.choose_clicks = 0
        self.disabled_since: float | None = None
        self.server_errors = 0  # restarts after a server error page; kept by _restart, new for each autologin attempt
        self.session_clicks = 0
        self.captcha_since: float | None = None
        self.captcha_click_at: float | None = None
        self.captcha_clicks = 0

    def _restart(self) -> None:
        """Reset sign-in state without replenishing the attempt's recovery limits."""
        n = self.server_errors
        google_recovery_used = self.google_recovery_used
        self.__init__(self.device_url, self.start_url)
        self.server_errors = n
        self.google_recovery_used = google_recovery_used

    # called by the driver after it has typed / provided a value
    def mark(self, kind: Literal["phone", "sms"], now: float) -> None:
        self.sub = (kind, now)

    def _goto(self, url: str, now: float) -> Action:
        self.gotos += 1
        self.last_goto = now
        return {"do": "goto", "url": url}

    def decide(self, p: PageSnapshot, now: float) -> Action:
        kind = classify(p)
        errs = detect_errors(p)
        if self.gotos == 0 and p.url in {"about:blank", "chrome://newtab/", "https://start.duckduckgo.com/"}:
            return self._goto(self.start_url, now)
        if kind == "google_identifier":
            if self.google_recovery_used:
                return {"do": "help", "why": "federated_sign_in"}
            self.google_recovery_used = True
            self.sub = None
            self.last_fill = None
            self.unknown_since = None
            self.phase = "login"
            return self._goto(LOGIN_URL, now)
        for k in ("too_many", "account_blocked"):
            if k in errs and kind != "logged_in":
                return fail(k, FAIL_MSG[k])
        if kind in ("cloudflare", "captcha"):
            return self._captcha(p, kind, now)
        self.captcha_since = None
        self.captcha_click_at = None
        self.captcha_clicks = 0
        # cookie banner: reject (or close) it, it must not hide the form or confuse recognition
        if (
            self.cookie_clicks < 3
            and now - self.last_cookie > 8
            and kind != "loading"
            and any(_has(b.lower(), COOKIE_REJECT) for b in p.buttons)
        ):
            self.cookie_clicks += 1
            self.last_cookie = now
            return {"do": "click", "texts": list(COOKIE_REJECT)}
        # Wait for spinners, blank pages and pending redirects.
        if kind == "loading" or p.busy:
            if self.loading_since is None:
                self.loading_since = now
            if now - self.loading_since < LOADING_MAX:
                return wait(1.5)
            host, _ = _host_path(p.url)
            if p.title.lower().startswith("just a moment"):
                return {"do": "help", "why": "captcha"}
            if _is_domain(host, "chatgpt.com") and self.login_redirects < 2:
                self.loading_since = None
                self.login_redirects += 1  # chatgpt.com hangs: sign in on auth.openai.com instead and repeat the step
                self.sub = None
                self.last_fill = None
                self.phase = "login"
                return self._goto(LOGIN_URL, now)
            return {"do": "help", "why": "page_stuck"}
        self.loading_since = None
        if kind == "server_error":
            self.unknown_since = None
            if self.server_errors >= SERVER_ERROR_RESTARTS:
                return {"do": "help", "why": "server_error"}
            self._restart()
            self.server_errors += 1
            act = self._goto(self.start_url, now)
            act["step"] = "server_error_restart"
            return act
        if kind == "session_ended":
            self.unknown_since = None
            self.session_clicks += 1
            if self.session_clicks > 4:
                return {"do": "help", "why": "session_ended"}
            self.sub = None  # signed out: the whole sign-in is repeated
            self.last_fill = None
            self.phase = "login"
            self.settings_nav = None
            return {"do": "click", "texts": list(LANDING_BUTTONS)}
        if kind == "error_page":
            self.unknown_since = None
            if self.error_click is not None and now - self.error_click < 6:
                return wait(2)  # "Try again" was just pressed: let the page reload
            if self.error_retries >= ERROR_RETRIES:
                return {"do": "help", "why": "page_error"}
            self.error_retries += 1
            self.error_click = now
            self.sub = None  # repeat the step the error interrupted

            if not any("try again" in b.lower() or "повтор" in b.lower() for b in p.buttons):
                return self._goto(self.device_url, now)
            return {"do": "click", "texts": ["try again", "повторить", "попробовать снова"], "reload": True}
        if kind in ("unknown", "code_unknown", "email_code"):
            if self.unknown_since is None:
                self.unknown_since = now
            if now - self.unknown_since >= UNKNOWN_GRACE:
                return {
                    "do": "help",
                    "why": {
                        "unknown": "unknown_screen",
                        "code_unknown": "unknown_code_screen",
                        "email_code": "email_code",
                    }[kind],
                }
            return wait(2)
        self.unknown_since = None

        if kind == "choose_account":
            self.sub = None
            self.choose_clicks += 1
            if self.choose_clicks > 4:
                return {"do": "help", "why": "choose_account_stuck"}
            return {"do": "choose_account"}
        if kind == "choose_workspace":
            self.workspace_clicks += 1
            if self.workspace_clicks > 4:
                return {"do": "help", "why": "workspace_stuck"}
            ws = [
                b
                for b in p.buttons
                if b and not _has(b.lower(), ("personal", "личн", "terms", "privacy", "условия", "конфиденц"))
            ]
            if not ws:
                return {"do": "help", "why": "workspace_unknown"}
            return {"do": "click", "texts": [ws[0]]}
        if kind in ("email", "password", "totp", "sms", "phone"):
            return self._auth(kind, errs, now)
        if kind == "landing":
            if self.phase == "settings":
                self.settings_nav = None  # logged out on the way to settings: sign in, then open settings again
                self.settings_polls = 0
            self.landing_clicks += 1
            if self.landing_clicks > 4:
                return {"do": "help", "why": "landing_stuck"}

            # the login page itself always opens the form - go there directly, click only as the first try elsewhere
            if _is_domain(_host_path(p.url)[0], "chatgpt.com") or self.landing_clicks > 1:
                return self._goto(CHATGPT_LOGIN_URL, now)
            return {"do": "click", "texts": list(LANDING_BUTTONS)}
        if kind == "logged_in":
            self.sub = None
            if self.phase == "login":
                # signed in: first make sure "device code authorization for Codex" is on (Settings -> Security),
                # then the device-code page; without the switch the code is refused
                if self.settings_done:
                    self.phase = "device"
                else:
                    self.phase = "settings"
                    self.settings_nav = None
            if self.phase == "settings":
                return self._settings(p, now)
            if self.gotos >= 8:
                return {"do": "help", "why": "navigation_loop"}
            if now - self.last_goto > 15:
                return self._goto(self.device_url, now)
            return wait(2)
        # device pages (reached with a signed-in session)
        if self.phase == "settings":
            return wait(2)  # navigating to chatgpt.com settings: the old page is still shown
        if self.phase != "device":
            self.phase = "device"
        if kind == "device_code":
            if not self.settings_done:
                self.sub = None
                self.phase = "settings"
                self.settings_nav = None
                return self._settings(p, now)
            if self.sub and self.sub[0] == "device_code":
                age = now - self.sub[1]
                if age < SUBMIT_MIN:
                    return wait(1)
                if not errs and age < SUBMIT_WAIT:
                    return wait(2)
                # refused (error text, or silently: the page did not move): the device-code switch in ChatGPT settings
                # is the usual reason - check / enable it ONCE, then come back; a second refusal is final
                self.rejections += 1
                self.sub = None
                if self.rejections >= 2:
                    return fail("device_rejected", FAIL_MSG["device_rejected"])
            self.sub = ("device_code", now)
            return {"do": "fill", "kind": "code", "secret": "device_code", "submit": True}
        if kind == "device_switch_off":
            # A second refusal after confirming the switch is on is final.
            self.sub = None
            self.switch_off_seen += 1
            if self.switch_off_seen > 2 or (
                self.settings_done and "settings_unverified" not in self.notes and self.switch_off_seen > 1
            ):
                return fail("device_disabled", FAIL_MSG["device_disabled"])
            self.settings_done = False
            self.settings_clicked = None
            self.settings_step = 0
            self.settings_tries = 0
            self.disabled_since = None
            self.settings_polls = 0
            if "settings_unverified" in self.notes:
                self.notes.remove("settings_unverified")
            self.phase = "settings"
            self.settings_nav = None
            return self._settings(p, now)
        if kind == "device_consent":
            self.sub = None
            return {"do": "click", "texts": list(CONSENT_BUTTONS)}
        if kind == "device_done":
            return {"do": "await_token"}
        return wait(2)

    def _captcha(self, p: PageSnapshot, kind: Literal["cloudflare", "captcha"], now: float) -> Action:
        if self.captcha_since is None:
            self.captcha_since = now
        if now - self.captcha_since < CAPTCHA_GRACE:
            return wait(3)
        if kind == "cloudflare":
            if self.captcha_click_at is not None and now - self.captcha_click_at < CAPTCHA_GRACE:
                return wait(3)
            if self.captcha_clicks < CAPTCHA_TRIES:
                self.captcha_clicks += 1
                self.captcha_click_at = now
                x, y = _cloudflare_point(p)
                return {"do": "captcha", "x": x, "y": y}
        return {"do": "help", "why": "captcha"}

    def _fresh(self, kind: AuthScreen) -> None:
        if kind != self.last_fill:
            self.last_fill = kind
            self.error_retries = 0

    def _auth(self, kind: AuthScreen, errs: set[str], now: float) -> Action:
        if self.sub and self.sub[0] == kind:
            age = now - self.sub[1]
            if age < SUBMIT_MIN:
                return wait(1)
            if errs:
                if kind == "password" and "bad_password" in errs:
                    return fail("bad_password", FAIL_MSG["bad_password"])
                if kind == "email":
                    return fail("bad_email", FAIL_MSG["bad_email"])
                if kind == "totp" and "bad_code" in errs:
                    if self.totp_retries >= 1:
                        return fail("bad_totp", FAIL_MSG["bad_totp"])
                    self.totp_retries += 1
                    self.sub = ("totp", now)
                    return {"do": "fill", "kind": "code", "secret": "totp", "submit": True, "fresh_window": True}
                if kind == "sms" and "bad_code" in errs:
                    self.sub = None
                    return {"do": "need", "what": "sms_code", "bad": True}
                if kind == "phone" and "bad_phone" in errs:
                    self.sub = None
                    return {"do": "need", "what": "phone", "bad": True}
            if age < SUBMIT_WAIT and not errs:
                return wait(2)
            self.same += 1
            if self.same >= 3:
                if kind != "phone":
                    return {"do": "help", "why": "stuck_on_" + kind}
                # SMS autopilot replaces the number; need_help would make it release the account instead.
                self.same = 0
            self.sub = None
        if kind == "email":
            self._fresh("email")
            self.sub = ("email", now)
            return {"do": "fill", "kind": "email", "secret": "email", "submit": True}
        if kind == "password":
            self._fresh("password")
            self.sub = ("password", now)
            return {"do": "fill", "kind": "password", "secret": "password", "submit": True}
        if kind == "totp":
            self._fresh("totp")
            self.sub = ("totp", now)
            return {"do": "fill", "kind": "code", "secret": "totp", "submit": True, "fresh_window": True}
        if kind == "phone":
            return {"do": "need", "what": "phone"}
        return {"do": "need", "what": "sms_code"}

    def _settings(self, p: PageSnapshot, now: float) -> Action:
        if self.settings_nav is None:
            self.settings_nav = now
            return self._goto(SETTINGS_URL, now)
        sw = find_device_switch(p)
        if sw:
            if sw.checked:
                self.phase = "device"
                self.settings_done = True
                return self._goto(self.device_url, now)
            if sw.disabled:
                # when it stays disabled
                if self.disabled_since is None:
                    self.disabled_since = now
                if now - self.disabled_since < DISABLED_GRACE:
                    return wait(2)
                return fail("device_disabled", FAIL_MSG["device_disabled"])
            self.disabled_since = None
            if (
                self.settings_clicked is not None
                and self.settings_step == 2
                and now - self.settings_clicked > SWITCH_CONFIRM
            ):
                if self.settings_tries >= SWITCH_TRIES:
                    return {"do": "help", "why": "settings_toggle"}
                self.settings_step = 0  # still off: scroll again, click again
            if self.settings_step == 0:
                self.settings_step = 1
                return {"do": "scroll", "dy": SWITCH_SCROLL_DY}
            if self.settings_step == 1:
                self.settings_step = 2
                self.settings_tries += 1
                self.settings_clicked = now
                return {"do": "switch", "match": "device code" if "device" in sw.label.lower() else "codex"}
            return wait(2)
        self.settings_polls += 1
        if self.settings_polls < 6:
            return wait(2)
        # toggle not found: do not block on a page layout we cannot see; the device page tells if the code is refused
        self.notes.append("settings_unverified")
        self.phase = "device"
        self.settings_done = True
        return self._goto(self.device_url, now)
