from __future__ import annotations

import pytest

from app.modules.autologin.local import countries

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "iso", "dial", "national"),
    [
        ("+7 (900) 123-45-67", "RU", "7", "9001234567"),
        ("+7 701 123 45 67", "KZ", "7", "7011234567"),
        ("+1 202-555-0100", "US", "1", "2025550100"),
        ("+44 20 7946 0958", "GB", "44", "2079460958"),
        ("+380 44 123 45 67", "UA", "380", "441234567"),
        ("0049 30 123456", "DE", "49", "30123456"),
        ("+998 90 123 45 67", "UZ", "998", "901234567"),
        ("+267 71 234 567", "BW", "267", "71234567"),
    ],
)
def test_phone_country_follows_the_number(raw, iso, dial, national) -> None:
    result = countries.parse_phone(raw)
    assert (result["iso"], result["dial"], result["national"]) == (iso, dial, national)
    assert result["e164"] == f"+{dial}{national}"


def test_explicit_country_overrides_shared_code_and_accepts_national() -> None:
    assert countries.parse_phone("+1 604 555 0100", "CA")["iso"] == "CA"
    assert countries.parse_phone("900 123 45 67", "RU")["e164"] == "+79001234567"
    with pytest.raises(ValueError):
        countries.parse_phone("+44 20 7946 0958", "RU")
    with pytest.raises(ValueError):
        countries.parse_phone("900 123 45 67")


@pytest.mark.parametrize("raw", ["abc", "+999 654 3217 8", "98", "+7 912"])
def test_invalid_phone_errors_do_not_echo_input(raw) -> None:
    with pytest.raises(ValueError) as error:
        countries.parse_phone(raw)
    assert raw not in str(error.value)


def test_country_search_and_table() -> None:
    assert countries.search("герм")[0]["iso"] == "DE"
    assert countries.search("+380")[0]["iso"] == "UA"
    assert countries.search("zzzzq") == []
    isos = [country[0] for country in countries.COUNTRIES]
    assert len(isos) == len(set(isos))
    assert len(isos) > 170
