from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local import sms_autopilot as sa
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.unit


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


class Account:
    def __init__(self, n: int) -> None:
        self.current: sa.SmsAccount | None = sa.SmsAccount(n, "attempt-one", "need_phone")
        self.phones: list[tuple[str, str, bool]] = []
        self.codes: list[str] = []

    def current_account(self) -> sa.SmsAccount | None:
        return self.current

    def set_state(self, state: str, step: str | None = None) -> None:
        assert self.current is not None
        self.current = replace(self.current, state=state, step=step)

    async def submit_phone(self, account: sa.SmsAccount, phone: str, country: str, *, replace: bool) -> bool:
        if self.current != account:
            return False
        self.phones.append((phone, country, replace))
        self.set_state("running")
        return True

    async def submit_code(self, account: sa.SmsAccount, code: str) -> bool:
        if self.current != account:
            return False
        self.codes.append(code)
        self.set_state("running")
        return True


class Cdk:
    def __init__(self) -> None:
        self.claims: list[tuple[str, str | None]] = []
        self.responses: list[dict[str, Any] | Exception] = []
        self.statuses: dict[str, dict[str, Any]] = {}

    async def claim(self, code: str, carrier: str | None) -> dict[str, Any]:
        self.claims.append((code, carrier))
        result = self.responses.pop(0) if self.responses else {"status": "waiting", "phone_local": "836058972"}
        if isinstance(result, Exception):
            raise result
        self.statuses[code] = result
        return result

    async def status(self, code: str) -> dict[str, Any]:
        return self.statuses.get(code, {"status": "unused"})


class OnlineSim:
    def __init__(self) -> None:
        self.closed: list[str] = []
        self.numbers = 0
        self.code: str | None = None
        self.error: Exception | None = None

    async def get_num(self) -> tuple[str, str]:
        self.numbers += 1
        if self.error is not None:
            raise self.error
        return f"T{self.numbers}", f"+2677112345{self.numbers}"

    async def state(self, tzid: str) -> dict[str, Any]:
        return {"code": self.code, "over": False}

    async def ok(self, tzid: str) -> None:
        self.closed.append(tzid)


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.raw = LocalAutologinStore(tmp_path, TokenEncryptor(key=Fernet.generate_key()))
        self.n = self.raw.create_account("fixture")
        self.store = sa.LocalSmsStore(self.raw)
        self.account = Account(self.n)
        self.clock = Clock()
        self.cdk = Cdk()
        self.os = OnlineSim()
        self.pilot = self.restart()

    def restart(self) -> sa.Autopilot:
        return sa.Autopilot(
            self.account, self.store, cdk=self.cdk, os_factory=lambda key, country: self.os, now=self.clock
        )

    def links(self, *codes: str) -> None:
        self.raw.add_sms_links("\n".join(f"https://phone.cdkfast.com/cdk/{code}" for code in codes))

    def attempt(self) -> dict[str, Any]:
        return self.store.load_sms_state()["attempt"]

    async def tick(self, elapsed: float = 0) -> None:
        self.clock.t += elapsed
        await self.pilot.tick()


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


async def test_cdk_success_survives_restart_and_marks_link_used(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    h.links("LINK1")
    await h.tick()
    assert h.attempt()["stage"] == "enter"
    # The only free link is in use; the implicit provider must stay cdkfast.
    h.pilot = h.restart()
    await h.tick()
    assert h.account.phones == [("+84836058972", "VN", False)]
    assert len(h.cdk.claims) == 1
    h.account.set_state("need_sms_code")
    await h.tick(sa.SETTLE)
    h.cdk.statuses["LINK1"] = {"status": "used", "phone_local": "836058972", "otp_code": "123456"}
    await h.tick()
    assert h.account.codes == ["123456"]
    assert h.attempt() is None
    assert h.raw.sms_link_counts()["used"] == 1
    assert h.store.links()[0]["used_n"] == h.n
    assert "123456" not in caplog.text and "836058972" not in caplog.text


async def test_rotation_and_rate_limit_are_bounded(h: Harness) -> None:
    h.links("LINK1", "LINK2")
    h.cdk.responses = [sa.HttpError(429), sa.HttpError(422), sa.HttpError(422)] + [
        sa.HttpError(422) for _ in range(2 * (len(sa.CDK_CARRIERS) - 1))
    ]
    await h.tick()
    assert h.attempt()["tries"] == 0
    await h.tick(30)
    assert len(h.cdk.claims) == 1
    await h.tick(30)
    await h.tick(sa.CLAIM_PAUSE)
    assert h.attempt()["carrier_index"] == 1
    for _ in range(2 * (len(sa.CDK_CARRIERS) - 1)):
        await h.tick(sa.CLAIM_PAUSE)
    assert h.attempt()["code"] == "LINK2"
    assert h.attempt()["attempt_id"] == "attempt-one"
    assert not h.account.phones
    assert [carrier for _, carrier in h.cdk.claims] == [None] + [c for c in sa.CDK_CARRIERS for _ in range(2)]


async def test_two_rate_limits_advance_link(h: Harness) -> None:
    h.links("LINK1", "LINK2")
    h.cdk.responses = [sa.HttpError(429), sa.HttpError(429)]
    await h.tick()
    await h.tick(sa.CLAIM_PAUSE)
    assert h.attempt()["code"] == "LINK2"
    assert h.attempt()["tries"] == 0


async def test_rejected_phone_holds_link_and_rotates(h: Harness) -> None:
    h.links("LINK1", "LINK2")
    await h.tick()
    await h.tick()
    h.account.set_state("need_phone")
    await h.tick(sa.SETTLE)
    assert h.attempt()["code"] == "LINK2"
    assert h.attempt()["carrier_index"] == 1
    assert h.store.links()[0]["hold_until"] > h.clock.t
    assert "836058972" not in (h.raw.root / "sms" / "links.json").read_text()
    assert b"836058972" not in (h.raw.root / "sms" / "state.enc").read_bytes()
    await h.tick()
    assert h.cdk.claims[-1] == ("LINK2", "VINAPHONE")


async def test_old_lease_waits_until_expired(h: Harness) -> None:
    h.links("LINK1")
    await h.tick()
    await h.tick()
    h.account.set_state("need_phone")
    await h.tick(sa.SETTLE)
    assert h.attempt() is None
    await h.tick(sa.LEASE_HOLD)
    assert h.attempt()["lease_since"] == h.clock.t
    await h.tick(sa.LEASE_POLL - 1)
    assert len(h.cdk.claims) == 1
    h.cdk.statuses["LINK1"] = {"status": "unused", "expired_before": True}
    h.cdk.responses = [{"status": "waiting", "phone_local": "811111111"}]
    await h.tick(1)
    await h.tick()
    assert h.account.phones[-1] == ("+84811111111", "VN", False)
    assert len(h.cdk.claims) == 2


async def test_lease_deadline_moves_holding_link(h: Harness) -> None:
    h.links("LINK1")
    await h.tick()
    await h.tick()
    h.account.set_state("need_phone")
    await h.tick(sa.SETTLE)
    await h.tick(sa.LEASE_HOLD)
    h.links("LINK2")
    await h.tick(sa.LEASE_MAX)
    assert h.attempt()["code"] == "LINK2"
    assert len(h.cdk.claims) == 1
    assert h.store.links()[0]["status"] == "free"


async def test_commands_survive_restart_and_target_current_attempt(h: Harness) -> None:
    h.links("LINK1", "LINK2", "LINK3")
    await h.tick()
    h.raw.request_sms_control(h.n, "refresh")
    h.pilot = h.restart()
    await h.tick()
    assert h.attempt()["code"] == "LINK2"
    h.raw.request_sms_control(h.n, "next_link")
    await h.tick()
    assert h.attempt()["code"] == "LINK3"
    h.raw.request_sms_control(h.n, "next_link")
    await h.tick()
    assert h.attempt() is None
    assert str(h.n) in h.store.load_sms_state()["gave_up"]
    h.raw.request_sms_control(h.n, "retry")
    await h.tick()
    assert str(h.n) not in h.store.load_sms_state()["gave_up"]


async def test_replaced_browser_does_not_receive_old_number(h: Harness) -> None:
    h.links("LINK1", "LINK2")
    await h.tick()
    h.account.current = sa.SmsAccount(h.n, "attempt-two", "need_phone")
    await h.tick()
    assert not h.account.phones
    assert h.attempt()["attempt_id"] == "attempt-two"
    assert h.attempt()["code"] == "LINK2"


async def test_manual_and_unrelated_help_do_not_claim(h: Harness) -> None:
    h.links("LINK1")
    h.raw.update_sms_settings(provider="manual")
    await h.tick()
    h.raw.update_sms_settings(provider="cdkfast")
    h.account.set_state("need_help", "unknown_screen")
    await h.tick()
    assert not h.cdk.claims
    h.account.set_state("need_help", "sms_channel_not_set")
    await h.tick()
    await h.tick()
    assert h.account.phones[-1][2]


async def test_online_sim_issued_country_and_delayed_close(h: Harness) -> None:
    h.raw.update_sms_settings(provider="onlinesim", onlinesim_key="fixture-key", onlinesim_country="27")
    await h.tick()
    await h.tick()
    assert h.account.phones == [("+26771123451", "BW", False)]
    h.account.set_state("need_phone")
    await h.tick(sa.SETTLE)
    await h.tick()
    assert not h.os.closed
    await h.tick(sa.OS_CLOSE_MIN)
    assert h.os.closed == ["T1"]
    h.account.set_state("need_sms_code")
    await h.tick(sa.SETTLE)
    h.os.code = "654321"
    await h.tick()
    assert h.account.codes == ["654321"]
    # Closing uses the original key, even after switching provider.
    h.raw.update_sms_settings(provider="manual")
    await h.tick()
    assert h.os.closed == ["T1", "T2"]


async def test_online_sim_transport_errors_are_bounded(h: Harness) -> None:
    h.raw.update_sms_settings(provider="onlinesim", onlinesim_key="fixture-key")
    h.os.error = sa.HttpError(0)
    await h.tick()
    for _ in range(sa.CLAIM_TRIES - 1):
        await h.tick(sa.CLAIM_PAUSE)
    assert h.attempt() is None
    assert h.store.load_sms_state()["pause_until"] > h.clock.t
    assert h.os.numbers == sa.CLAIM_TRIES
    await h.tick()
    assert h.os.numbers == sa.CLAIM_TRIES


async def test_provider_clients_construct_expected_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    request = AsyncMock(
        side_effect=[
            b'<meta name="csrf-token" content="fixture-token">',
            b'{"status":"waiting"}',
            b'{"services":{"2":{"service":"OpenAI","slug":"openai-chatgpt"}}}',
            b'{"tzid":7,"number":"+267 71123456"}',
            b'[{"response":"TZ_NUM_ANSWER","msg":"Code: 123456"}]',
            b'{"response":1}',
        ]
    )
    monkeypatch.setattr(sa, "_request", request)
    assert await sa.Cdk().claim("LINK1", "VIETTEL") == {"status": "waiting"}
    get_call, claim_call = request.await_args_list[:2]
    assert get_call.args[0] is claim_call.args[0]
    assert claim_call.kwargs["json"] == {"carrier": "VIETTEL", "service_id": None}
    assert claim_call.kwargs["headers"]["X-CSRF-TOKEN"] == "fixture-token"
    online = sa.OnlineSim("fixture-key", "27")
    assert await online.get_num() == ("7", "+26771123456")
    assert await online.state("7") == {"code": "123456", "over": False}
    await online.ok("7")
    assert request.await_args_list[3].kwargs["params"]["service"] == "openai-chatgpt"
    assert request.await_args_list[3].kwargs["headers"]["Authorization"] == "Bearer fixture-key"


async def test_cdk_code_wait_has_deadline_even_when_input_is_not_accepted(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.links("LINK1", "LINK2")
    await h.tick()
    await h.tick()
    h.account.set_state("need_sms_code")
    await h.tick(sa.SETTLE)
    h.cdk.statuses["LINK1"]["otp_code"] = "123456"
    monkeypatch.setattr(h.account, "submit_code", AsyncMock(return_value=False))
    await h.tick(sa.CODE_WAIT)
    assert h.attempt()["code"] == "LINK2"
    assert h.store.links()[0]["status"] == "free"


async def test_bounded_provider_response_and_sanitized_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from unittest.mock import MagicMock

    monkeypatch.setattr(sa, "_MAX_RESPONSE", 8)
    session = MagicMock()
    response = session.request.return_value.__aenter__.return_value
    response.status = 200
    response.content.readexactly = AsyncMock(side_effect=asyncio.IncompleteReadError(b"{}", 9))
    assert await sa._request(session, "GET", "https://example.invalid/fixture") == b"{}"
    response.content.readexactly.assert_awaited_once_with(9)
    assert session.request.call_args.kwargs["allow_redirects"] is False
    response.content.readexactly = AsyncMock(return_value=b"012345678")
    with pytest.raises(sa.HttpError) as error:
        await sa._request(session, "GET", "https://example.invalid/fixture")
    assert error.value.status == 0
    response.status = 429
    with pytest.raises(sa.HttpError) as error:
        await sa._request(session, "GET", "https://example.invalid/fixture")
    assert error.value.status == 429
    assert "fixture" not in str(error.value)


async def test_local_account_port_rechecks_attempt_and_uses_encrypted_inbox(h: Harness) -> None:
    h.raw.save_credentials(h.n, email="first@example.org", password="password", totp_secret="JBSWY3DPEHPK3PXP")
    attempt_id = h.raw.claim_attempt(h.n, manual=True)["attempt_id"]
    h.raw.save_state(h.n, state="need_phone", step="phone")
    port = sa.LocalAccountPort(h.raw)
    current = port.current_account()
    assert current is not None
    assert await port.submit_phone(current, "+26771234567", "BW", replace=False)
    assert h.raw.take_inbox(h.n, "phone") == "+26771234567"
    assert h.raw.take_inbox(h.n, "country") == "BW"

    stale = replace(current, attempt_id="stale-attempt")
    assert not await port.submit_phone(stale, "+26771234567", "BW", replace=False)
    h.raw.save_state(h.n, state="need_sms_code", step="sms_code")
    assert await port.submit_code(current, "123456")
    assert h.raw.take_inbox(h.n, "sms_code") == "123456"
    assert h.raw.finish_attempt(h.n, attempt_id, status="done")
    assert port.current_account() is None
