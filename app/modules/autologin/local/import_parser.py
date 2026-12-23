"""Pure bulk account import parsing and e-mail matching."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Literal, TypedDict, overload

from app.modules.autologin.local import totp

MAX_LINES = 200
MAX_TEXT = 64 * 1024
SEPS = (";", "\t", "|", ":")
EMAIL_RE = re.compile(r"[^@\s;:|]+@[^@\s;:|]+\.[^@\s;:|]+")
CDK_RE = re.compile(r"https?://phone\.cdkfast\.com/cdk/([A-Za-z0-9]+)", re.I)
_B32_RUN = re.compile(r"[A-Za-z2-7]{16,}")
_LABEL = re.compile(r"[^\s:;|@]+(?:\s+[^\s:;|@]+)*:")
_START = re.compile(r"([^@\s;:|]+@[^@\s;:|]+\.[^@\s;:|]+)([;:|\t])")


class ImportRecord(TypedDict):
    line: int
    email: str
    password: str
    totp_secret: str


class ImportError(TypedDict):
    line: int
    reason: str


type ParseResult = tuple[list[ImportRecord], list[ImportError]]
type ParseResultWithLinks = tuple[list[ImportRecord], list[ImportError], list[str]]


def _validated_secret(raw: str) -> str:
    secret = totp.normalize_secret(raw)
    totp.totp(secret)
    return secret


_TWO_FIELDS_HINT = "ожидается «почта;пароль[;секрет 2FA]»"
_THREE_FIELDS_HINT = "ожидается три поля: почта, пароль, секрет 2FA"
_BASE32_HINT = "секрет 2FA должен быть в формате base32 (буквы A-Z, цифры 2-7)"


def parse_line(line: str, provider: str = "openai") -> tuple[str, str, str]:
    """Return e-mail, password and secret, or raise a value-free error.

    The OpenAI format always carries the 2FA secret; a Grok record may omit it
    (its 2FA code is then asked from the owner during the sign-in), so for
    ``provider="grok"`` the secret field is optional and empty means absent.
    """
    s = line.strip("\r\n")
    cut = [i for i in (s.find(c) for c in SEPS) if i >= 0]
    if not cut:
        raise ValueError(_TWO_FIELDS_HINT if provider == "grok" else "ожидается «почта;пароль;секрет 2FA»")
    sep = s[min(cut)]
    parts = s.split(sep)
    if provider != "grok" and len(parts) < 3:
        raise ValueError(_THREE_FIELDS_HINT)
    if len(parts) < 2:
        raise ValueError(_TWO_FIELDS_HINT)
    email = parts[0].strip()
    password = (sep.join(parts[1:-1]) if len(parts) > 2 else parts[1]).strip()
    if not EMAIL_RE.fullmatch(email):
        raise ValueError("первое поле не похоже на почту")
    if not password:
        raise ValueError("пустой пароль")
    secret = ""
    if len(parts) >= 3:
        try:
            secret = _validated_secret(parts[-1])
        except ValueError:
            raise ValueError(_BASE32_HINT) from None
    return email, password, secret


def extract_sms_links(text: str | None) -> tuple[list[str], str]:
    """Return unique uppercase codes in encounter order and text without link URLs."""
    codes = list(dict.fromkeys(m.group(1).upper() for m in CDK_RE.finditer(text or "")))
    return codes, CDK_RE.sub("", text or "")


def _is_service_line(raw: str) -> bool:
    s = raw.strip()
    if not s:
        return True
    if "@" in s or _B32_RUN.search(s):
        return False
    return bool(_LABEL.fullmatch(s)) or not s.isascii()


def _push(
    recs: list[ImportRecord], errs: list[ImportError], seen: dict[str, int], ln: int, e: str, p: str, sec: str
) -> None:
    k = e.lower()
    if k in seen:
        errs.append({"line": ln, "reason": f"почта уже есть в списке (строка {seen[k]})"})
        return
    seen[k] = ln
    recs.append({"line": ln, "email": e, "password": p, "totp_secret": sec})


def parse_custom(
    text: str,
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResult | None:
    """Parse one explicitly configured batch format."""
    if record_separator is None and email_password_separator is None and password_totp_separator is None:
        return None
    if record_separator == "":
        raise ValueError("разделитель записей не должен быть пустым")
    email_sep = email_password_separator or password_totp_separator
    secret_sep = password_totp_separator or email_password_separator
    if not email_sep or not secret_sep:
        raise ValueError("разделители полей не должны быть пустыми")
    rows = text.split(record_separator) if record_separator is not None else text.splitlines()
    recs: list[ImportRecord] = []
    errs: list[ImportError] = []
    seen: dict[str, int] = {}
    for ln, raw in enumerate(rows, 1):
        if not raw.strip() or raw.lstrip().startswith("#") or _is_service_line(raw):
            continue
        if len(recs) + len(errs) >= MAX_LINES:
            errs.append({"line": ln, "reason": f"принято не больше {MAX_LINES} записей"})
            break
        try:
            if email_sep not in raw or (provider != "grok" and secret_sep not in raw.split(email_sep, 1)[1]):
                raise ValueError("запись не соответствует заданным разделителям")
            email, rest = raw.split(email_sep, 1)
            if secret_sep in rest:
                password, secret = rest.rsplit(secret_sep, 1)
            elif provider == "grok":
                # A Grok record may omit the optional 2FA secret entirely.
                password, secret = rest, ""
            else:
                raise ValueError("запись не соответствует заданным разделителям")
            email, password = email.strip(), password.strip()
            if not EMAIL_RE.fullmatch(email):
                raise ValueError("первое поле не похоже на почту")
            if not password:
                raise ValueError("пустой пароль")
            secret = _validated_secret(secret) if secret.strip() else ""
            _push(recs, errs, seen, ln, email, password, secret)
        except ValueError as ex:
            errs.append({"line": ln, "reason": str(ex)[:150]})
    return recs, errs


@overload
def parse(
    text: str | None = None,
    items: Sequence[object] | None = None,
    with_links: Literal[False] = False,
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResult: ...


@overload
def parse(
    text: str | None,
    items: Sequence[object] | None,
    with_links: Literal[True],
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResultWithLinks: ...


@overload
def parse(
    text: str | None = None,
    items: Sequence[object] | None = None,
    *,
    with_links: Literal[True],
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResultWithLinks: ...


@overload
def parse(
    text: str | None = None,
    items: Sequence[object] | None = None,
    with_links: bool = False,
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResult | ParseResultWithLinks: ...


def parse(
    text: str | None = None,
    items: Sequence[object] | None = None,
    with_links: bool = False,
    record_separator: str | None = None,
    email_password_separator: str | None = None,
    password_totp_separator: str | None = None,
    provider: str = "openai",
) -> ParseResult | ParseResultWithLinks:
    """Return records, errors and optionally the unique SMS link codes."""
    if with_links:
        codes = extract_sms_links(text)[0]
        recs, errs = parse(
            text, items, False, record_separator, email_password_separator, password_totp_separator, provider
        )
        return recs, errs, codes
    recs: list[ImportRecord] = []
    errs: list[ImportError] = []
    seen: dict[str, int] = {}
    if items is not None:
        for ln, it in enumerate(items[:MAX_LINES], 1):
            try:
                if not isinstance(it, dict):
                    raise ValueError("запись должна быть объектом")
                e = str(it.get("email") or "").strip()
                if not EMAIL_RE.fullmatch(e):
                    raise ValueError("первое поле не похоже на почту")
                p = str(it.get("password") or "")
                if not p:
                    raise ValueError("пустой пароль")
                raw_secret = str(it.get("totp") or it.get("totp_secret") or "")
                if raw_secret.strip() or provider != "grok":
                    sec = _validated_secret(raw_secret)
                else:
                    sec = ""
                _push(recs, errs, seen, ln, e, p, sec)
            except ValueError as ex:
                reason = str(ex)[:150] if "base32" not in str(ex) else "секрет 2FA должен быть в формате base32"
                errs.append({"line": ln, "reason": reason})
        if len(items) > MAX_LINES:
            errs.append({"line": MAX_LINES + 1, "reason": f"принято не больше {MAX_LINES} записей"})
        return recs, errs
    text = CDK_RE.sub("", text or "")
    custom = parse_custom(text, record_separator, email_password_separator, password_totp_separator, provider)
    if custom is not None:
        return custom
    # Keep original line numbers, including service lines that may be an invalid secret.
    rows = [
        (ln, raw)
        for ln, raw in enumerate(text.splitlines()[: MAX_LINES * 3], 1)
        if raw.strip() and not raw.lstrip().startswith("#")
    ]
    k = 0
    while k < len(rows):
        if len(recs) + len(errs) >= MAX_LINES:
            errs.append({"line": rows[k][0], "reason": f"принято не больше {MAX_LINES} записей"})
            break
        ln, raw = rows[k]
        k += 1
        if _is_service_line(raw):
            continue
        nxt = rows[k] if k < len(rows) else None
        m = _START.match(raw.lstrip())
        try:
            if m and m.group(2) == ":":
                if nxt is not None and not _START.match(nxt[1].lstrip()):
                    password = raw.lstrip()[m.end() :].rstrip("\r\n")
                    if not password:
                        k += 1
                        raise ValueError("пустой пароль")
                    k += 1
                    try:
                        sec = _validated_secret(nxt[1])
                    except ValueError:
                        if provider != "grok":
                            errs.append(
                                {
                                    "line": nxt[0],
                                    "reason": "вторая строка (секрет 2FA) не похожа на base32: буквы A-Z и цифры 2-7",
                                }
                            )
                            continue
                        # grok: the second line is not a secret -- the record is
                        # complete without one and the line stays for the next pass.
                        k -= 1
                        sec = ""
                    _push(recs, errs, seen, ln, m.group(1), password, sec)
                    continue
                try:
                    e, p, sec = parse_line(raw, provider)
                except ValueError:
                    if provider != "grok":
                        raise ValueError("после строки «почта:пароль» нет строки с секретом 2FA") from None
                    raise
            else:
                e, p, sec = parse_line(raw, provider)
            _push(recs, errs, seen, ln, e, p, sec)
        except ValueError as ex:
            errs.append({"line": ln, "reason": str(ex)})
    return recs, errs


def find_account[T](
    email: str,
    accounts: Sequence[tuple[T, str]],
    token_email: Callable[[T], str | None],
    creds_email: Callable[[T], str | None],
) -> T | None:
    """Match case-insensitively: token e-mail, sign-in e-mail, then label."""
    e = email.strip().lower()
    for source in (token_email, creds_email):
        for n, _ in accounts:
            v = source(n)
            if v and str(v).strip().lower() == e:
                return n
    for n, label in accounts:
        if label and str(label).strip().lower() == e:
            return n
    return None
