"""Local TOTP (RFC 6238) and HOTP (RFC 4226)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time
from urllib.parse import parse_qs, urlparse

_ALGOS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


def normalize_secret(raw: str | None) -> str:
    """Normalize a pasted base32 secret or otpauth URI without echoing its value."""
    s = (raw or "").strip()
    if s.lower().startswith("otpauth://"):
        try:
            q = parse_qs(urlparse(s).query)
        except ValueError:
            raise ValueError("секрет TOTP должен быть в формате base32 (буквы A-Z и цифры 2-7)") from None
        s = (q.get("secret") or [""])[0]
    s = re.sub(r"[\s\-]", "", s).upper().rstrip("=")
    if len(s) < 8 or not re.fullmatch(r"[A-Z2-7]+", s):
        raise ValueError("секрет TOTP должен быть в формате base32 (буквы A-Z и цифры 2-7)")
    return s


def _key(secret: str) -> bytes:
    s = secret.upper().rstrip("=")
    return base64.b32decode(s + "=" * (-len(s) % 8))


def hotp(key: bytes, counter: int, digits: int = 6, algo: str = "SHA1") -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), _ALGOS[algo]).digest()
    o = mac[-1] & 0x0F
    n = (struct.unpack(">I", mac[o : o + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(n).zfill(digits)


def totp_raw(key: bytes, at: float | None = None, step: int = 30, digits: int = 6, algo: str = "SHA1") -> str:
    t = time.time() if at is None else at
    return hotp(key, int(t // step), digits, algo)


def totp(secret_b32: str, at: float | None = None, step: int = 30, digits: int = 6, algo: str = "SHA1") -> str:
    return totp_raw(_key(normalize_secret(secret_b32)), at, step, digits, algo)


def seconds_left(at: float | None = None, step: int = 30) -> float:
    t = time.time() if at is None else at
    return step - (t % step)
