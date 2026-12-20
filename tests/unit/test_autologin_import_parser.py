from __future__ import annotations

import base64
import json

import pytest

from app.modules.autologin.local import import_parser, totp

pytestmark = pytest.mark.unit

S = "JBSWY3DPEHPK3PXP"
K1 = b"12345678901234567890"
K256 = b"12345678901234567890123456789012"
K512 = b"1234567890123456789012345678901234567890123456789012345678901234"


def test_formats() -> None:
    text = "\n".join(
        [
            "# comment",
            "",
            "a@x.org;pass1;JBSW Y3DP EHPK 3PXP",
            "b@x.org : pass2 : jbswy3dpehpk3pxp",
            f"c@x.org\tpass3\t{S}",
            f" d@x.org | pass4 | {S} ",
            f"e@x.org;pa;ss:w|rd;{S}",
            "F@X.ORG;p;otpauth-not-base32!",
        ]
    )
    recs, errs = import_parser.parse(text=text)
    assert [r["email"] for r in recs] == ["a@x.org", "b@x.org", "c@x.org", "d@x.org", "e@x.org"]
    assert [r["totp_secret"] for r in recs] == [S] * 5
    assert [r["password"] for r in recs] == ["pass1", "pass2", "pass3", "pass4", "pa;ss:w|rd"]
    assert [e["line"] for e in errs] == [8]
    assert recs[0]["line"] == 3


def test_two_line_format() -> None:
    text = (
        "user.one+x1@example.org:&Ab9!x^Z2\nABCDEFGHIJKLMNOPQRSTUVWXYZ234567\n\n"
        "second_user.4a+q@example.org:pa:ss!!w0\nmnopqrstuvwxyz234567abcdefghijkl\n"
        f"x@y.org:#hash ^&\n{S}\n"
    )
    recs, errs = import_parser.parse(text=text)
    assert errs == []
    assert [r["email"] for r in recs] == ["user.one+x1@example.org", "second_user.4a+q@example.org", "x@y.org"]
    assert [r["password"] for r in recs] == ["&Ab9!x^Z2", "pa:ss!!w0", "#hash ^&"]
    assert recs[1]["totp_secret"] == "MNOPQRSTUVWXYZ234567ABCDEFGHIJKL"
    assert [r["line"] for r in recs] == [1, 4, 6]


@pytest.mark.parametrize(
    ("text", "lines", "emails"),
    [
        (f"a@x.org:pw1\n{S}\nb@x.org:pw2", [3], ["a@x.org"]),
        (f"a@x.org:SECRETPW\nnot base32 at all!\nc@x.org:p\n{S}", [2], ["c@x.org"]),
        (f"a@x.org:pw\nb@x.org:pw2\n{S}", [1], ["b@x.org"]),
        (f"{S}\na@x.org:p\n{S}", [1], ["a@x.org"]),
        (f"a@x.org:\n{S}\nb@x.org:pw2\n{S}", [1], ["b@x.org"]),
    ],
)
def test_two_line_errors(text: str, lines: list[int], emails: list[str]) -> None:
    recs, errs = import_parser.parse(text=text)
    assert [e["line"] for e in errs] == lines
    assert [r["email"] for r in recs] == emails
    blob = json.dumps(errs)
    for value in ("pw2", "SECRETPW", "base32 at all", S, "a@x.org"):
        assert value not in blob


def test_one_line_with_colons() -> None:
    recs, errs = import_parser.parse(text=f"a@x.org:pw:{S}\nb@x.org;p;{S}")
    assert errs == []
    assert [r["password"] for r in recs] == ["pw", "p"]


def test_parse_line() -> None:
    assert import_parser.parse_line(f"a@x.org;pa;ss;{S}\r\n") == ("a@x.org", "pa;ss", S)
    assert import_parser.parse_line(f"a@x.org;pw;otpauth://totp/test?secret={S}") == ("a@x.org", "pw", S)


def test_errors_by_line_without_secrets() -> None:
    bad = [
        "nodelims",
        "a@x.org;onlytwo",
        f"notmail;pw;{S}",
        f"a@x.org;;{S}",
        "z@x.org;SECRETPW;NOT_BASE32!!",
        f"d@x.org;p;{S}",
        f"D@x.org;p;{S}",
    ]
    recs, errs = import_parser.parse(text="\n".join(bad))
    assert [r["line"] for r in recs] == [6]
    assert [e["line"] for e in errs] == [1, 2, 3, 4, 5, 7]
    blob = json.dumps(errs, ensure_ascii=False)
    for value in ("SECRETPW", "NOT_BASE32", S, "onlytwo", "z@x.org"):
        assert value not in blob
    assert "строка 6" in errs[-1]["reason"]


def test_seller_message_service_lines_skipped() -> None:
    text = (
        f"✅ Заказ #3051 выполнен!\n\nТвой товар:\nuser1@example.org:Pass@@\n{S}\n"
        "Account: https://phone.cdkfast.com/cdk/TestCode1\n\nСпасибо за покупку 🔥\n"
    )
    recs, errs, codes = import_parser.parse(text=text, with_links=True)
    assert errs == []
    assert recs == [{"email": "user1@example.org", "password": "Pass@@", "line": 4, "totp_secret": S}]
    assert codes == ["TESTCODE1"]


def test_extract_sms_links() -> None:
    text = "Account: https://phone.cdkfast.com/cdk/test1\nHTTP://PHONE.CDKFAST.COM/cdk/TEST1\nhttp://phone.cdkfast.com/cdk/test2"
    assert import_parser.extract_sms_links(text) == (["TEST1", "TEST2"], "Account: \n\n")
    assert import_parser.extract_sms_links(None) == ([], "")


def test_items_form() -> None:
    recs, errs, codes = import_parser.parse(
        text="https://phone.cdkfast.com/cdk/test1",
        with_links=True,
        items=[
            {"email": "a@x.org", "password": "p", "totp": "jbsw y3dp ehpk 3pxp"},
            {"email": "bad"},
            {"email": "b@x.org", "password": " q ", "totp_secret": S},
            "invalid item",
        ],
    )
    assert recs == [
        {"line": 1, "email": "a@x.org", "password": "p", "totp_secret": S},
        {"line": 3, "email": "b@x.org", "password": " q ", "totp_secret": S},
    ]
    assert [e["line"] for e in errs] == [2, 4]
    assert codes == ["TEST1"]


@pytest.mark.parametrize(
    ("text", "record_sep", "email_sep", "secret_sep", "passwords"),
    [
        (f"a@x.org@@pa:ss1@@{S}~~b@x.org@@pa:ss2@@{S}", "~~", "@@", "@@", ["pa:ss1", "pa:ss2"]),
        (f"a@x.org => pw#1 :: {S}||b@x.org => pw#2 :: {S}", "||", "=>", "::", ["pw#1", "pw#2"]),
    ],
)
def test_custom_separators(text: str, record_sep: str, email_sep: str, secret_sep: str, passwords: list[str]) -> None:
    recs, errs = import_parser.parse(
        text=text, record_separator=record_sep, email_password_separator=email_sep, password_totp_separator=secret_sep
    )
    assert errs == []
    assert [r["email"] for r in recs] == ["a@x.org", "b@x.org"]
    assert [r["password"] for r in recs] == passwords


def test_custom_separator_errors() -> None:
    assert import_parser.parse_custom("") is None
    with pytest.raises(ValueError, match="разделитель записей не должен быть пустым"):
        import_parser.parse_custom("", record_separator="")
    with pytest.raises(ValueError, match="разделители полей не должны быть пустыми"):
        import_parser.parse_custom("", record_separator="~~")


@pytest.mark.parametrize("mode", ["text", "items", "custom"])
def test_limit(mode: str) -> None:
    if mode == "items":
        recs, errs = import_parser.parse(
            items=[{"email": f"u{i}@x.org", "password": "p", "totp": S} for i in range(250)]
        )
    elif mode == "custom":
        recs, errs = import_parser.parse(
            text="~~".join(f"u{i}@x.org;p;{S}" for i in range(250)), record_separator="~~", email_password_separator=";"
        )
    else:
        recs, errs = import_parser.parse(text="\n".join(f"u{i}@x.org;p;{S}" for i in range(250)))
    assert len(recs) == import_parser.MAX_LINES == 200
    assert errs == [{"line": 201, "reason": "принято не больше 200 записей"}]


@pytest.mark.parametrize(
    ("email", "expected"), [("tok@x.org", 1), ("CR@x.org", 2), ("label@X.ORG", 3), ("none@x.org", None)]
)
def test_find_by_token_creds_label_case_insensitive(email: str, expected: int | None) -> None:
    accounts = [(1, "lbl"), (2, "l2"), (3, "Label@x.org")]
    tokens = {1: "Tok@X.org"}
    creds = {2: "cr@x.org"}
    assert import_parser.find_account(email, accounts, tokens.get, creds.get) == expected


def test_token_wins_over_label_and_creds() -> None:
    accounts = [(1, "same@x.org"), (2, "zzz"), (3, "other")]
    tokens = {3: "same@x.org"}
    creds = {2: "same@x.org"}
    assert import_parser.find_account(" same@x.org ", accounts, tokens.get, creds.get) == 3
    assert import_parser.find_account("same@x.org", accounts, {}.get, creds.get) == 2


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_sha1_vectors(at: int, expected: str) -> None:
    assert totp.totp_raw(K1, at, digits=8) == expected


def test_sha256_sha512_vectors() -> None:
    assert totp.totp_raw(K256, 59, digits=8, algo="SHA256") == "46119246"
    assert totp.totp_raw(K512, 59, digits=8, algo="SHA512") == "90693936"
    assert totp.totp_raw(K256, 1111111109, digits=8, algo="SHA256") == "68084774"


def test_six_digits_from_base32() -> None:
    b32 = base64.b32encode(K1).decode()
    assert totp.totp(b32, 59) == "287082"
    assert totp.totp(b32.lower() + "  ", 59) == "287082"


def test_secret_formats() -> None:
    b32 = base64.b32encode(K1).decode()
    spaced = "- ".join(b32[i : i + 4] for i in range(0, len(b32), 4))
    assert totp.normalize_secret(spaced) == b32.rstrip("=")
    assert totp.normalize_secret(f"otpauth://totp/OpenAI:me@x.org?secret={b32}&issuer=OpenAI") == b32.rstrip("=")


@pytest.mark.parametrize("raw", ["not base32 !!1", "otpauth://[test-invalid-secret"])
def test_bad_secret_message_has_no_value(raw: str) -> None:
    with pytest.raises(ValueError) as exc:
        totp.normalize_secret(raw)
    assert raw not in str(exc.value)
    assert "base32" in str(exc.value)


def test_seconds_left() -> None:
    assert totp.seconds_left(60) == 30
    assert totp.seconds_left(89) == 1
