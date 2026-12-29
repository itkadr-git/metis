from __future__ import annotations

from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import cast

import pytest

from app.core.types import JsonValue
from app.modules.model_sources.gemini_pricing import GeminiImageRates, parse_image_rates

pytestmark = pytest.mark.unit

_CARD = {"input_per_1m": 0.5, "text_output_per_1m": 3, "image_output_per_1m": 60}
_USAGE: dict[str, JsonValue] = {
    "promptTokenCount": 21,
    "cachedContentTokenCount": 9,
    "candidatesTokenCount": 1122,
    "thoughtsTokenCount": 5,
    "totalTokenCount": 1148,
    "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1120}, {"modality": "TEXT", "tokenCount": 2}],
}


def test_rate_card_is_hashable_frozen_and_round_trips() -> None:
    rates = parse_image_rates(MappingProxyType(_CARD))
    assert rates == GeminiImageRates(0.5, 3, 60)
    assert rates is not None
    assert {rates: "selected"}[GeminiImageRates(0.5, 3, 60)] == "selected"
    assert not hasattr(rates, "__dict__")
    with pytest.raises(FrozenInstanceError):
        setattr(rates, "input_per_1m", 0)
    assert rates.metadata() == _CARD
    with_cache = GeminiImageRates(0, 0.000001, 999_999.999999, 1_000_000)
    assert with_cache.metadata() == {
        "input_per_1m": 0,
        "text_output_per_1m": 0.000001,
        "image_output_per_1m": 999_999.999999,
        "cached_input_per_1m": 1_000_000,
    }
    assert parse_image_rates(with_cache.metadata()) == with_cache


@pytest.mark.parametrize("field", [*_CARD, "cached_input_per_1m"])
@pytest.mark.parametrize(
    "bad",
    [True, False, -1, 1_000_001, 10**400, 0.0000001, 0.1234567, float("nan"), float("inf"), "1", [], {}],
)
def test_rate_card_rejects_bad_values(field: str, bad: JsonValue) -> None:
    assert parse_image_rates({**_CARD, field: bad}) is None
    args = cast(dict[str, float], {**_CARD, field: bad})
    with pytest.raises(ValueError):
        GeminiImageRates(**args)


@pytest.mark.parametrize("value", [None, [], "rates", 0, {}, {**_CARD, "private": 1}])
def test_rate_card_requires_exact_keys(value: JsonValue) -> None:
    assert parse_image_rates(value) is None


@pytest.mark.parametrize("field", [*_CARD, "cached_input_per_1m"])
def test_rate_card_rejects_explicit_null(field: str) -> None:
    assert parse_image_rates({**_CARD, field: None}) is None
    if field in _CARD:
        args = cast(dict[str, float], {**_CARD, field: None})
        with pytest.raises(ValueError):
            GeminiImageRates(**args)


def test_reservation_uses_maxima_and_rounds_once() -> None:
    assert GeminiImageRates(0.1, 0.3, 0.2, 0.4).reserve_microdollars(1, 1) == 1
    assert GeminiImageRates(0.4, 0.2, 0.3, 0).reserve_microdollars(2, 4) == 2
    assert GeminiImageRates(1, 0, 2).reserve_microdollars(2, 3) == 8
    assert GeminiImageRates(1, 2, 3).reserve_microdollars(0, 0) == 0


@pytest.mark.parametrize("bad", [-1, True, 1.0, "1"])
def test_reservation_rejects_invalid_budgets(bad: JsonValue) -> None:
    rates = GeminiImageRates(1, 2, 3)
    with pytest.raises(ValueError):
        rates.reserve_microdollars(cast(int, bad), 1)
    with pytest.raises(ValueError):
        rates.reserve_microdollars(1, cast(int, bad))


def test_cost_prices_cache_and_thinking_exactly_once() -> None:
    rates = GeminiImageRates(0.5, 3, 60, 0.1)
    assert rates.cost_microdollars(_USAGE) == Decimal("67227.9")
    assert rates.cost_microdollars({**_USAGE, "toolUsePromptTokenCount": 0}) == Decimal("67227.9")
    image_only: dict[str, JsonValue] = {
        "promptTokenCount": 0,
        "cachedContentTokenCount": 0,
        "candidatesTokenCount": 1,
        "candidatesTokensDetails": [{"modality": "IMAGE", "tokenCount": 1}],
    }
    assert rates.cost_microdollars(image_only) == 60


def test_arithmetic_remains_exact_at_maximum_usage_and_low_decimal_precision() -> None:
    maximum = 2_147_483_647
    rates = GeminiImageRates(0.000001, 999_999.999999, 999_999.999999)
    usage: dict[str, JsonValue] = {"promptTokenCount": 1, "candidatesTokenCount": maximum - 1}
    with localcontext(prec=2):
        assert rates.cost_microdollars(usage) == Decimal("2147483645997852.516355")
        assert rates.reserve_microdollars(1, maximum - 1) == 2_147_483_645_997_853
    assert rates.cost_microdollars({**usage, "promptTokenCount": 2}) is None


def test_omitted_breakdowns_are_allowed_only_when_irrelevant() -> None:
    usage: dict[str, JsonValue] = {"promptTokenCount": 2, "candidatesTokenCount": 3, "thoughtsTokenCount": 1}
    assert GeminiImageRates(0.5, 1, 1).cost_microdollars(usage) == 5
    assert GeminiImageRates(0.5, 1, 1, 0.5).cost_microdollars(usage) == 5
    assert GeminiImageRates(0.5, 1, 1, 0).cost_microdollars(usage) is None
    assert GeminiImageRates(0.5, 1, 2).cost_microdollars(usage) is None
    assert GeminiImageRates(0, 0, 0).cost_microdollars(usage) == 0


@pytest.mark.parametrize(
    "patch",
    [
        {"promptTokenCount": None},
        {"promptTokenCount": -1},
        {"promptTokenCount": 2**31},
        {"candidatesTokenCount": True},
        {"candidatesTokenCount": 1122.0},
        {"thoughtsTokenCount": "5"},
        {"thoughtsTokenCount": None},
        {"totalTokenCount": 1149},
        {"totalTokenCount": None},
        {"toolUsePromptTokenCount": 1, "totalTokenCount": 1149},
        {"toolUsePromptTokenCount": None},
        {"toolUsePromptTokenCount": False},
        {"cachedContentTokenCount": 22},
        {"cachedContentTokenCount": True},
        {"cachedContentTokenCount": None},
    ],
)
def test_cost_rejects_bad_main_counters_even_with_equal_rates(patch: dict[str, JsonValue]) -> None:
    assert GeminiImageRates(0.5, 1, 1).cost_microdollars(_USAGE | patch) is None


@pytest.mark.parametrize(
    "details",
    [
        None,
        {},
        [],
        [{"modality": "IMAGE", "tokenCount": 1120}],
        [{"modality": "TEXT", "tokenCount": 1122}],
        [{"modality": "TEXT", "tokenCount": 1122}, {"modality": "IMAGE", "tokenCount": 0}],
        [{"modality": "IMAGE", "tokenCount": 1121}, {"modality": "IMAGE", "tokenCount": 1}],
        [{"modality": "IMAGE", "tokenCount": 1122}, {"modality": "AUDIO", "tokenCount": 0}],
        [{"modality": "IMAGE", "tokenCount": 1122, "extra": 0}],
        [{"modality": "IMAGE"}],
        [{"modality": "IMAGE", "tokenCount": True}],
        [{"modality": "IMAGE", "tokenCount": 1122.0}],
        [{"modality": "IMAGE", "tokenCount": -1}],
        [{"modality": "IMAGE", "tokenCount": 2**31}],
    ],
)
def test_cost_rejects_inconsistent_candidate_details(details: JsonValue) -> None:
    usage = _USAGE | {"candidatesTokensDetails": details}
    assert GeminiImageRates(0.5, 3, 60).cost_microdollars(usage) is None
    assert GeminiImageRates(0.5, 1, 1).cost_microdollars(usage) is None


def test_cost_validates_consistent_prompt_and_cache_details() -> None:
    usage: dict[str, JsonValue] = _USAGE | {
        "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 12}, {"modality": "IMAGE", "tokenCount": 9}],
        "cacheTokensDetails": [{"modality": "IMAGE", "tokenCount": 9}],
    }
    assert GeminiImageRates(0.5, 3, 60, 0.1).cost_microdollars(usage) == Decimal("67227.9")
    del usage["cachedContentTokenCount"]
    assert GeminiImageRates(0.5, 3, 60, 0.1).cost_microdollars(usage) is None
    assert GeminiImageRates(0.5, 3, 60).cost_microdollars(usage) == Decimal("67231.5")


@pytest.mark.parametrize(
    "patch",
    [
        {"promptTokensDetails": None},
        {"promptTokensDetails": [{"modality": "TEXT", "tokenCount": 20}]},
        {"promptTokensDetails": [{"modality": "TEXT", "tokenCount": 21}]},
        {"cacheTokensDetails": None},
        {"cacheTokensDetails": [{"modality": "IMAGE", "tokenCount": 8}]},
        {"cacheTokensDetails": [{"modality": "AUDIO", "tokenCount": 9}]},
        {"cacheTokensDetails": [{"modality": "IMAGE", "tokenCount": 10}], "cachedContentTokenCount": 10},
    ],
)
def test_cost_rejects_inconsistent_prompt_or_cache_details(patch: dict[str, JsonValue]) -> None:
    usage: dict[str, JsonValue] = _USAGE | {
        "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 12}, {"modality": "IMAGE", "tokenCount": 9}],
        "cacheTokensDetails": [{"modality": "IMAGE", "tokenCount": 9}],
    }
    assert GeminiImageRates(0.5, 3, 60).cost_microdollars(usage | patch) is None
