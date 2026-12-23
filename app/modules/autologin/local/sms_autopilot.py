from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Protocol

import aiohttp

from app.modules.autologin.local.countries import parse_phone
from app.modules.autologin.local.store import LocalAutologinStore

CDK = "https://phone.cdkfast.com/cdk"
OS_API = "https://onlinesim.io/api"
CDK_CARRIERS = (None, "VINAPHONE", "VIETTEL", "MOBIFONE", "VIETNAMOBILE")
TICK = 10
CLAIM_TRIES = 5
CLAIM_PAUSE = 60
MAX_LINKS = 3
MAX_NUMBERS = 3
PHONE_WAIT = 120
SETTLE = 20
RUNNING_MAX = 90
CODE_WAIT = 240
OS_CODE_WAIT = 300
OS_CLOSE_MIN = 120
OS_PAUSE = 300
LEASE_POLL = 20
LEASE_MAX = 600
LEASE_HOLD = 600
COOLDOWN = 180
MAX_ATTEMPT_AGE = 3600
_MAX_RESPONSE = 1024 * 1024
_NEED = {"need_phone", "need_sms_code"}
_RECOVERY = {"stuck_on_phone", "sms_channel_not_set", "phone", "sms_code"}


class HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"SMS provider HTTP {status}")
        self.status = status


class OsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__("OnlineSim rejected request")
        self.code = code


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HttpError(0)
    return value


def _decode(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise HttpError(0) from None


async def _request(session: aiohttp.ClientSession, method: str, url: str, **kwargs: Any) -> bytes:
    # The optional global aiohttp tracing hook would otherwise export redeem URLs.
    try:
        suppress = import_module("opentelemetry.instrumentation.utils").suppress_http_instrumentation
    except (ImportError, AttributeError):
        suppress = nullcontext
    try:
        with suppress():
            async with session.request(method, url, allow_redirects=False, **kwargs) as response:
                if not 200 <= response.status < 300:
                    raise HttpError(response.status)
                try:
                    await response.content.readexactly(_MAX_RESPONSE + 1)
                except asyncio.IncompleteReadError as exc:
                    return exc.partial
                raise HttpError(0)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise HttpError(0) from None


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), trust_env=False)


class Cdk:
    UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

    @staticmethod
    def _url(code: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9]{1,128}", code):
            raise HttpError(0)
        return f"{CDK}/{code}"

    async def status(self, code: str) -> dict[str, Any]:
        async with _session() as session:
            raw = await _request(
                session,
                "GET",
                self._url(code) + "/status",
                headers={"Accept": "application/json", "User-Agent": self.UA},
            )
        return _mapping(_decode(raw))

    async def claim(self, code: str, carrier: str | None) -> dict[str, Any]:
        url = self._url(code)
        async with _session() as session:
            page = await _request(session, "GET", url, headers={"User-Agent": self.UA})
            csrf = re.search(r'<meta name="csrf-token" content="([^"\r\n]{1,512})"', page.decode("utf-8", "replace"))
            if csrf is None:
                raise HttpError(0)
            raw = await _request(
                session,
                "POST",
                url + "/claim",
                json={"carrier": carrier, "service_id": None},
                headers={
                    "Accept": "application/json",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-CSRF-TOKEN": csrf[1],
                    "Referer": url,
                    "Origin": "https://phone.cdkfast.com",
                    "User-Agent": self.UA,
                },
            )
        return _mapping(_decode(raw)) if raw.strip() else {}


class OnlineSim:
    def __init__(self, key: str, country: str) -> None:
        self._key = key
        self._country = country
        self._slug: str | None = None

    async def _get(self, method: str, **params: str) -> Any:
        async with _session() as session:
            raw = await _request(
                session,
                "GET",
                f"{OS_API}/{method}.php",
                params=params,
                headers={"Authorization": "Bearer " + self._key, "Accept": "application/json"},
            )
        data = _decode(raw)
        response = data.get("response") if isinstance(data, dict) else None
        if isinstance(response, str) and response.isupper() and not response.startswith("TZ_"):
            raise OsError(response if response == "NO_NUMBER" else "REJECTED")
        return data

    async def service_slug(self) -> str:
        if self._slug is not None:
            return self._slug
        services = _mapping(await self._get("getTariffs", country=self._country, lang="en")).get("services")
        if isinstance(services, dict):
            items = services.items()
        elif isinstance(services, list):
            items = enumerate(services)
        else:
            raise OsError("NO_SERVICE")
        for k, item in items:
            if isinstance(item, dict):
                text = f"{k} {item.get('service')} {item.get('slug')}".lower()
                if "openai" in text or "chatgpt" in text:
                    self._slug = str(item.get("slug") or item.get("service") or k)
                    return self._slug
        raise OsError("NO_SERVICE")

    async def get_num(self) -> tuple[str, str]:
        row = _mapping(
            await self._get("getNum", service=await self.service_slug(), country=self._country, number="true")
        )
        tzid, phone = str(row.get("tzid") or ""), _digits(row.get("number"))
        if not tzid or not phone:
            raise OsError("NO_NUMBER")
        return tzid, "+" + phone

    async def state(self, tzid: str) -> dict[str, Any]:
        data = await self._get("getState", tzid=tzid, message_to_code="1")
        row = data[0] if isinstance(data, list) and data else data
        if not isinstance(row, dict):
            return {}
        match = re.search(r"(?<!\d)\d{4,8}(?!\d)", str(row.get("msg") or ""))
        return {"code": match[0] if match else None, "over": str(row.get("response") or "").startswith("TZ_OVER")}

    async def ok(self, tzid: str) -> None:
        await self._get("setOperationOk", tzid=tzid)


class CdkPort(Protocol):
    async def status(self, code: str) -> dict[str, Any]: ...
    async def claim(self, code: str, carrier: str | None) -> dict[str, Any]: ...


class OnlineSimPort(Protocol):
    async def get_num(self) -> tuple[str, str]: ...
    async def state(self, tzid: str) -> dict[str, Any]: ...
    async def ok(self, tzid: str) -> None: ...


@dataclass(frozen=True)
class SmsAccount:
    n: int
    attempt_id: str
    state: str
    step: str | None = None


class AccountPort(Protocol):
    """Only return a live owned browser attempt. Input methods must recheck its ID
    and expected state at dispatch, returning False if input cannot be accepted.
    Replacement handles the old SMS page or phone recovery within the same browser.
    """

    def current_account(self) -> SmsAccount | None: ...
    async def submit_phone(self, account: SmsAccount, phone: str, country: str, *, replace: bool) -> bool: ...
    async def submit_code(self, account: SmsAccount, code: str) -> bool: ...


@dataclass(frozen=True)
class SmsSettings:
    provider: str
    key: str = field(default="", repr=False)
    country: str = "27"


class SmsStore(Protocol):
    def load_sms_state(self) -> dict[str, Any]: ...
    def save_sms_state(self, state: dict[str, Any]) -> None: ...
    def take_sms_commands(self) -> list[dict[str, Any]]: ...
    def settings(self) -> SmsSettings: ...
    def links(self) -> list[dict[str, Any]]: ...
    def mark_link(self, code: str, **fields: Any) -> None: ...


class LocalSmsStore:
    """Internal-only adapter around the existing store's shared lock and paths.
    Phone history stays in the encrypted SMS state, never in the links file.
    """

    def __init__(self, store: LocalAutologinStore) -> None:
        self._store = store

    def load_sms_state(self) -> dict[str, Any]:
        return self._store.load_sms_state()

    def save_sms_state(self, state: dict[str, Any]) -> None:
        self._store.save_sms_state(state)

    def take_sms_commands(self) -> list[dict[str, Any]]:
        return self._store.take_sms_commands()

    def settings(self) -> SmsSettings:
        settings = self._store._sms_settings()
        provider = settings.get("provider")
        if provider not in {"manual", "cdkfast", "onlinesim"}:
            provider = "cdkfast" if any(link.get("status", "free") == "free" for link in self.links()) else "manual"
        return SmsSettings(
            provider, settings.get("onlinesim_key") or "", str(settings.get("onlinesim_country") or "27")
        )

    def links(self) -> list[dict[str, Any]]:
        return self._store._read_json(self._store._sms_path("links")).get("links", [])

    def mark_link(self, code: str, **fields: Any) -> None:
        with self._store._locked():
            path = self._store._sms_path("links")
            data = self._store._read_json(path)
            for link in data.get("links", []):
                if link.get("code") == code:
                    link.update(fields)
                    self._store._write_json(path, data)
                    break


class LocalAccountPort:
    def __init__(self, store: LocalAutologinStore) -> None:
        self._store = store

    def _owns(self, account: SmsAccount) -> bool:
        return self._store.supported_provider(self._store.get_account(account.n)) is not None and (
            self._store.current_attempt() == {"n": account.n, "attempt_id": account.attempt_id}
        )

    def current_account(self) -> SmsAccount | None:
        current = self._store.current_attempt()
        if current is None or self._store.supported_provider(self._store.get_account(current["n"])) is None:
            return None
        state = self._store.load_state(current["n"])
        return SmsAccount(current["n"], current["attempt_id"], str(state.get("state") or "idle"), state.get("step"))

    async def submit_phone(self, account: SmsAccount, phone: str, country: str, *, replace: bool) -> bool:
        if not self._owns(account):
            return False
        state = str(self._store.load_state(account.n).get("state") or "")
        allowed = {"need_phone", "need_sms_code", "need_help", "waiting_owner"} if replace else {"need_phone"}
        if state not in allowed:
            return False
        self._store.put_inbox(account.n, "phone_replace" if replace else "phone", phone)
        self._store.put_inbox(account.n, "country", country)
        return True

    async def submit_code(self, account: SmsAccount, code: str) -> bool:
        if not self._owns(account) or self._store.load_state(account.n).get("state") != "need_sms_code":
            return False
        self._store.put_inbox(account.n, "sms_code", code)
        return True


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _status_phone(row: dict[str, Any]) -> str:
    if row.get("phone_local"):
        return "84" + _digits(row["phone_local"]).lstrip("0")
    return _digits(row.get("phone"))


def _needs_phone(account: SmsAccount) -> bool:
    return account.state in _NEED or (account.state in {"need_help", "waiting_owner"} and account.step in _RECOVERY)


class Autopilot:
    """One serialized tick, called by the local supervisor every TICK seconds."""

    def __init__(
        self,
        accounts: AccountPort,
        store: SmsStore,
        *,
        cdk: CdkPort | None = None,
        os_factory: Callable[[str, str], OnlineSimPort] = OnlineSim,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.accounts = accounts
        self.store = store
        self.cdk = cdk if cdk is not None else Cdk()
        self._os_factory = os_factory
        self.now = now
        self._lock = asyncio.Lock()
        self._os_config: tuple[str, str] | None = None
        self._osc: OnlineSimPort | None = None

    def _os(self, key: str, country: str) -> OnlineSimPort:
        if self._osc is None or self._os_config != (key, country):
            self._osc = self._os_factory(key, country)
            self._os_config = (key, country)
        return self._osc

    async def tick(self) -> None:
        async with self._lock:
            st = self.store.load_sms_state()
            now = self.now()
            cfg = self.store.settings()
            account = self.accounts.current_account()
            try:
                att = st["attempt"]
                if att and (
                    account is None
                    or (att["n"], att.get("attempt_id")) != (account.n, account.attempt_id)
                    or att["prov"] != cfg.provider
                    or (
                        cfg.provider == "onlinesim"
                        and (att.get("os_key"), att.get("os_country")) != (cfg.key, cfg.country)
                    )
                ):
                    self._release(st, att, now)
                self._commands(st, now)
                await self._close_pending(st, now)
                account = self.accounts.current_account()
                if st["attempt"] and (
                    account is None
                    or (st["attempt"]["n"], st["attempt"]["attempt_id"]) != (account.n, account.attempt_id)
                ):
                    self._release(st, st["attempt"], now)
                if cfg.provider == "manual" or (cfg.provider == "onlinesim" and not cfg.key):
                    return
                if account is None:
                    return
                for name in ("gave_up", "cooldown"):
                    st[name] = {n: until for n, until in st[name].items() if until > now}
                att = st["attempt"]
                if att is None:
                    if (
                        not _needs_phone(account)
                        or st["pause_until"] > now
                        or any(str(account.n) in st[name] for name in ("gave_up", "cooldown"))
                    ):
                        return
                    att = self._pick(account, cfg, now)
                    if att is None:
                        return
                    st["attempt"] = att
                    self.store.save_sms_state(st)
                if now - att["started"] >= MAX_ATTEMPT_AGE:
                    self._give_up(st, att, now)
                elif _needs_phone(account) or account.state == "running":
                    # No new purchase while the browser is in an unrelated running step.
                    if att["stage"] == "claim" and account.state == "running":
                        return
                    await self._step(st, att, account, now)
                else:
                    self._release(st, att, now)
            finally:
                self.store.save_sms_state(st)

    def _free_links(self, now: float, tried: list[str]) -> list[dict[str, Any]]:
        return [
            link
            for link in self.store.links()
            if link.get("status", "free") == "free" and link["code"] not in tried and link.get("hold_until", 0) <= now
        ]

    def _pick(self, account: SmsAccount, cfg: SmsSettings, now: float) -> dict[str, Any] | None:
        links = self._free_links(now, []) if cfg.provider == "cdkfast" else []
        if cfg.provider == "cdkfast" and not links:
            return None
        att = dict(
            n=account.n,
            attempt_id=account.attempt_id,
            prov=cfg.provider,
            started=now,
            stage="claim",
            tries=0,
            numbers=0,
            tried=[],
            wait_until=0,
            carrier_index=0,
            rate_limits=0,
        )
        if cfg.provider == "cdkfast":
            att["code"] = links[0]["code"]
        else:
            att.update(os_key=cfg.key, os_country=cfg.country)
        return att

    def _commands(self, st: dict[str, Any], now: float) -> None:
        for command in self.store.take_sms_commands():
            n, action = command["n"], command["action"]
            if action == "retry":
                st["gave_up"].pop(str(n), None)
                st["cooldown"].pop(str(n), None)
                st["pause_until"] = 0
                continue
            att = st["attempt"]
            if not att or att["n"] != n:
                continue
            if att["prov"] == "cdkfast" and action in {"refresh", "next_link"}:
                if action == "next_link" or att.get("phone") or att["stage"] == "poll_phone":
                    self._next_link(st, att, now)
                else:
                    att.update(wait_until=0)
            elif action == "refresh" and att["prov"] == "onlinesim":
                self._number_failed(st, att, now)
        self.store.save_sms_state(st)

    def _close_later(self, st: dict[str, Any], att: dict[str, Any], now: float, *, success: bool = False) -> None:
        tzid = att.pop("tzid", None)
        if tzid is not None:
            st["os_close"].append(
                dict(
                    tzid=tzid,
                    key=att["os_key"],
                    country=att["os_country"],
                    tries=0,
                    after=now if success else max(now, att["got_at"] + OS_CLOSE_MIN),
                )
            )

    async def _close_pending(self, st: dict[str, Any], now: float) -> None:
        for item in st["os_close"]:
            if item["after"] > now:
                continue
            try:
                await self._os(item["key"], item["country"]).ok(item["tzid"])
            except (HttpError, OsError):
                item["tries"] += 1
                item["after"] = now + CLAIM_PAUSE
                if item["tries"] < CLAIM_TRIES:
                    break
            st["os_close"].remove(item)
            break

    def _hold(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        phone = _digits(att.pop("phone", None))
        if phone:
            history = st.setdefault("bad_phones", {}).setdefault(att["code"], [])
            if phone not in history:
                history.append(phone)
        if phone or att["stage"] == "poll_phone":
            self.store.mark_link(att["code"], hold_until=now + LEASE_HOLD)

    def _release(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        if att["prov"] == "onlinesim":
            self._close_later(st, att, now)
        else:
            self._hold(st, att, now)
        st["attempt"] = None

    def _give_up(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        st["gave_up"][str(att["n"])] = now + OS_PAUSE
        self._release(st, att, now)

    def _next_link(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        self._hold(st, att, now)
        att["tried"].append(att["code"])
        links = self._free_links(now, att["tried"]) if len(att["tried"]) < MAX_LINKS else []
        if not links:
            self._give_up(st, att, now)
            return
        att.update(
            code=links[0]["code"], stage="claim", tries=0, wait_until=0, rate_limits=0, numbers=0, carrier_rotations=0
        )
        att.pop("lease_since", None)

    def _number_failed(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        att["numbers"] += 1
        if att["prov"] == "cdkfast":
            att["carrier_index"] = (att["carrier_index"] + 1) % len(CDK_CARRIERS)
            self._next_link(st, att, now)
        else:
            self._close_later(st, att, now)
            att.pop("phone", None)
            if att["numbers"] >= MAX_NUMBERS:
                self._give_up(st, att, now)
            else:
                att.update(stage="claim", tries=0, wait_until=0)

    async def _step(self, st: dict[str, Any], att: dict[str, Any], account: SmsAccount, now: float) -> None:
        stage = att["stage"]
        if stage == "claim" and att["wait_until"] <= now:
            if att["prov"] == "cdkfast":
                await self._claim_cdk(st, att, now)
            else:
                await self._claim_os(st, att, now)
        elif stage == "poll_phone":
            await self._poll_phone(st, att, now)
        elif stage == "enter":
            if _needs_phone(account):
                try:
                    country = parse_phone(att["phone"])["iso"]
                except ValueError:
                    self._number_failed(st, att, now)
                    return
                if await self.accounts.submit_phone(
                    account, att["phone"], country, replace=account.state != "need_phone"
                ):
                    att.update(stage="verify", phone_set_at=now)
                    return
            if now - att["got_at"] >= PHONE_WAIT:
                self._number_failed(st, att, now)
        elif stage == "verify":
            if account.state == "need_sms_code":
                att.update(stage="wait_code", code_since=now)
            elif now - att["phone_set_at"] >= (RUNNING_MAX if account.state == "running" else SETTLE):
                self._number_failed(st, att, now)
        elif stage == "wait_code":
            await self._wait_code(st, att, account, now)

    async def _claim_os(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        if att["tries"] >= CLAIM_TRIES:
            st["pause_until"] = now + OS_PAUSE
            self._give_up(st, att, now)
            return
        att["tries"] += 1
        att["wait_until"] = now + CLAIM_PAUSE
        self.store.save_sms_state(st)
        try:
            tzid, phone = await self._os(att["os_key"], att["os_country"]).get_num()
        except (HttpError, OsError) as exc:
            if att["tries"] >= CLAIM_TRIES or isinstance(exc, OsError) and exc.code != "NO_NUMBER":
                st["pause_until"] = now + OS_PAUSE
                self._give_up(st, att, now)
            else:
                att["wait_until"] = now + CLAIM_PAUSE
            return
        att.update(tzid=tzid, phone=phone, got_at=now, stage="enter")

    async def _claim_cdk(self, st: dict[str, Any], att: dict[str, Any], now: float) -> None:
        code = att["code"]
        try:
            row = await self.cdk.status(code)
        except HttpError:
            row = {}
        if row.get("status") in {"used", "revoked"}:
            self.store.mark_link(code, status=row["status"])
            self._next_link(st, att, now)
            return
        bad = st.setdefault("bad_phones", {}).get(code, [])
        phone = _status_phone(row)
        expired = row.get("expired_before") or row.get("status") == "unused"
        if bad and not (expired or phone and phone not in bad):
            since = att.setdefault("lease_since", now)
            if now - since >= LEASE_MAX:
                self.store.mark_link(code, hold_until=now + LEASE_HOLD)
                self._next_link(st, att, now)
            else:
                att["wait_until"] = now + LEASE_POLL
            return
        att.pop("lease_since", None)
        if not expired and phone and row.get("status") in {"waiting", "processing"}:
            att.update(phone="+" + phone, got_at=now, stage="enter")
            return
        if att["tries"] >= CLAIM_TRIES:
            self._next_link(st, att, now)
            return
        att["tries"] += 1
        att["wait_until"] = now + CLAIM_PAUSE
        self.store.save_sms_state(st)
        try:
            row = await self.cdk.claim(code, CDK_CARRIERS[att["carrier_index"]])
        except HttpError as exc:
            if exc.status == 429:
                att["tries"] -= 1
                att["rate_limits"] += 1
                if att["rate_limits"] >= 2:
                    self._next_link(st, att, now)
                    return
            else:
                att["rate_limits"] = 0
                if exc.status == 422 and att["tries"] >= 2:
                    att["carrier_index"] = (att["carrier_index"] + 1) % len(CDK_CARRIERS)
                    att["carrier_rotations"] = att.get("carrier_rotations", 0) + 1
                    if att["carrier_rotations"] >= len(CDK_CARRIERS):
                        self._next_link(st, att, now)
                        return
                    att["tries"] = 0
                elif att["tries"] >= CLAIM_TRIES:
                    self._next_link(st, att, now)
                    return
            att["wait_until"] = now + CLAIM_PAUSE
            return
        att.update(stage="poll_phone", claimed_at=now, rate_limits=0)
        await self._poll_phone(st, att, now, row)

    async def _poll_phone(
        self, st: dict[str, Any], att: dict[str, Any], now: float, row: dict[str, Any] | None = None
    ) -> None:
        if row is None:
            try:
                row = await self.cdk.status(att["code"])
            except HttpError:
                row = {}
        phone = _status_phone(row)
        if phone and not row.get("expired_before"):
            if phone in st.setdefault("bad_phones", {}).get(att["code"], []):
                self._next_link(st, att, now)
            else:
                att.update(phone="+" + phone, stage="enter", got_at=now)
        elif now - att["claimed_at"] >= PHONE_WAIT:
            if att["tries"] >= CLAIM_TRIES:
                self._next_link(st, att, now)
            else:
                att.update(stage="claim", wait_until=now + CLAIM_PAUSE)

    async def _wait_code(self, st: dict[str, Any], att: dict[str, Any], account: SmsAccount, now: float) -> None:
        if account.state != "need_sms_code" and account.state != "running":
            self._number_failed(st, att, now)
            return
        online = att["prov"] == "onlinesim"
        try:
            if online:
                row = await self._os(att["os_key"], att["os_country"]).state(att["tzid"])
                otp, expired = row.get("code"), row.get("over")
            else:
                row = await self.cdk.status(att["code"])
                phone = _status_phone(row)
                if phone and phone != _digits(att["phone"]):
                    self._number_failed(st, att, now)
                    return
                otp, expired = (
                    row.get("otp_code"),
                    row.get("expired_before") or row.get("status") in {"unused", "revoked"},
                )
        except (HttpError, OsError):
            otp, expired = None, False
        if otp and re.fullmatch(r"\d{4,10}", str(otp)) and account.state == "need_sms_code":
            if await self.accounts.submit_code(account, str(otp)):
                if online:
                    self._close_later(st, att, now, success=True)
                else:
                    self.store.mark_link(att["code"], status="used", used_n=att["n"], used_at=now)
                    st.setdefault("bad_phones", {}).pop(att["code"], None)
                st["cooldown"][str(att["n"])] = now + COOLDOWN
                st["attempt"] = None
                return
        if expired or now - att["code_since"] >= (OS_CODE_WAIT if online else CODE_WAIT):
            self._number_failed(st, att, now)
