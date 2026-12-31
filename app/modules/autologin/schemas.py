from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.modules.shared.schemas import DashboardModel


class AutologinState(DashboardModel):
    state: str = "idle"
    step: str | None = None
    failures: int = 0
    halt: bool = False
    last_attempt: float | None = None
    window: bool = False
    attempt_active: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    error: str | None = None


class AutologinQueuePosition(DashboardModel):
    pos: int
    total: int


class AutologinAccount(DashboardModel):
    n: int
    label: str = ""
    provider: str = "openai"
    email_recovery_account_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    state: str
    state_ru: str | None = None
    error: str | None = None
    email: str | None = None
    auto: AutologinState = Field(default_factory=AutologinState)
    queue: AutologinQueuePosition | None = None
    verification_url: str | None = None
    user_code: str | None = None
    expires_at: float | None = None
    limited_until: int | None = None
    last_ok: float | None = None


class AutologinListAccount(AutologinAccount):
    pool_status: str | None = Field(default=None, exclude_if=lambda value: value is None)
    stop_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)


class AutologinAccountsResponse(DashboardModel):
    accounts: list[AutologinListAccount] = Field(default_factory=list)
    pool_reauth_count: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)


class AutologinImportRequest(DashboardModel):
    text: str = Field(min_length=1, max_length=64 * 1024)
    provider: str = Field(default="openai", pattern=r"^(openai|grok)$")
    record_separator: str | None = Field(default=None, max_length=32)
    email_password_separator: str | None = Field(default=None, max_length=32)
    password_totp_separator: str | None = Field(default=None, max_length=32)
    keep_profiles: bool = False
    sms_links: str | None = Field(default=None, max_length=64 * 1024)


class AutologinImportIssue(DashboardModel):
    line: int
    reason: str


class AutologinImportItem(DashboardModel):
    line: int
    n: int
    result: str
    saved: bool | None = None
    reason: str | None = None


class AutologinImportResponse(DashboardModel):
    linked_active: int = 0
    queued_login: int = 0
    created: int = 0
    errors: list[AutologinImportIssue] = Field(default_factory=list)
    skipped: list[AutologinImportItem] = Field(default_factory=list)
    items: list[AutologinImportItem] = Field(default_factory=list)
    sms_links_added: int = 0
    queue: dict[str, Any] = Field(default_factory=dict)


class AutologinPhoneRequest(DashboardModel):
    phone: str = Field(min_length=6, max_length=64)
    country: str | None = Field(default=None, min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")


class AutologinSmsRequest(DashboardModel):
    code: str = Field(pattern=r"^\d{4,10}$")


class AutologinCountry(DashboardModel):
    iso: str
    name_ru: str
    dial: str


class AutologinPhoneResponse(DashboardModel):
    ok: bool
    country: AutologinCountry | None = None


class AutologinOkResponse(DashboardModel):
    ok: bool = True


class AutologinSmsLinksRequest(DashboardModel):
    text: str = Field(min_length=1, max_length=64 * 1024)


class AutologinSmsLinksResponse(DashboardModel):
    added: int
    found: int


class AutologinSmsControlRequest(DashboardModel):
    action: str = Field(pattern=r"^(refresh|next_link|retry)$")


class AutologinSmsControlResponse(DashboardModel):
    accepted: bool
    id: str
    n: int
    action: str


class AutologinSmsSettingsResponse(DashboardModel):
    provider: str
    onlinesim_key_set: bool
    onlinesim_country: str
    yescaptcha_key_set: bool = False
    links: dict[str, int] = Field(default_factory=dict)


class AutologinSmsSettingsUpdateRequest(DashboardModel):
    provider: str | None = Field(default=None, pattern=r"^(manual|cdkfast|onlinesim)$")
    onlinesim_key: str | None = Field(default=None, max_length=200)
    onlinesim_country: str | None = Field(default=None, pattern=r"^\d{1,4}$")
    yescaptcha_key: str | None = Field(default=None, max_length=200)


class AutologinClickInput(DashboardModel):
    kind: Literal["click"]
    x: int = Field(ge=0)
    y: int = Field(ge=0)


class AutologinScreen(DashboardModel):
    jpeg_b64: str
    w: int
    screen_w: int
    screen_h: int
    state: str | None = None
    step: str | None = None
    url_host: str = ""
    ts: float
