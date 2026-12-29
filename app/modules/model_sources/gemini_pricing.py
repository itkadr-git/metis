from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from app.core.types import JsonValue
from app.db.models import ModelSourceModel
from app.modules.model_sources.forwarding import source_token_count
from app.modules.model_sources.gemini_usage import gemini_responses_usage

_RATE_SCALE = 1_000_000
_REQUIRED_RATES = frozenset({"input_per_1m", "text_output_per_1m", "image_output_per_1m"})
_CACHED_RATE = "cached_input_per_1m"
_MODALITIES = frozenset({"TEXT", "IMAGE"})


def _rate_units(value: float) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1_000_000:
        raise ValueError("Gemini image rates must be finite numbers between 0 and 1,000,000")
    numerator, denominator = Decimal(str(value)).as_integer_ratio()
    units, remainder = divmod(numerator * _RATE_SCALE, denominator)
    if remainder:
        raise ValueError("Gemini image rates must have at most six decimal places")
    return units


@dataclass(frozen=True, slots=True)
class GeminiImageRates:
    input_per_1m: float
    text_output_per_1m: float
    image_output_per_1m: float
    cached_input_per_1m: float | None = None

    def __post_init__(self) -> None:
        for rate in self.metadata().values():
            _rate_units(rate)

    def metadata(self) -> dict[str, int | float]:
        rates: dict[str, int | float] = {
            "input_per_1m": self.input_per_1m,
            "text_output_per_1m": self.text_output_per_1m,
            "image_output_per_1m": self.image_output_per_1m,
        }
        if self.cached_input_per_1m is not None:
            rates[_CACHED_RATE] = self.cached_input_per_1m
        return rates

    def reserve_microdollars(self, input_tokens: int, output_tokens: int) -> int:
        for count in (input_tokens, output_tokens):
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError("Gemini image reservation budgets must be nonnegative integers")
        max_input_rate = max(self.input_per_1m, self._cached_rate)
        max_output_rate = max(self.text_output_per_1m, self.image_output_per_1m)
        units = input_tokens * _rate_units(max_input_rate) + output_tokens * _rate_units(max_output_rate)
        return (units + _RATE_SCALE - 1) // _RATE_SCALE

    def cost_microdollars(self, metadata: Mapping[str, JsonValue]) -> Decimal | None:
        if (
            gemini_responses_usage(metadata) is None
            or source_token_count(metadata.get("toolUsePromptTokenCount", 0)) != 0
        ):
            return None
        prompt = source_token_count(metadata.get("promptTokenCount"))
        candidates = source_token_count(metadata.get("candidatesTokenCount"))
        thoughts = source_token_count(metadata.get("thoughtsTokenCount", 0))
        if prompt is None or candidates is None or thoughts is None or candidates == 0:
            return None

        cached = _cached_tokens(metadata, prompt, required=self.input_per_1m != self._cached_rate)
        image = _image_tokens(metadata, candidates, required=self.text_output_per_1m != self.image_output_per_1m)
        if cached is None or image is None:
            return None

        units = (
            (prompt - cached) * _rate_units(self.input_per_1m)
            + cached * _rate_units(self._cached_rate)
            + (candidates - image + thoughts) * _rate_units(self.text_output_per_1m)
            + image * _rate_units(self.image_output_per_1m)
        )
        # USD per million tokens is numerically microUSD per token; keep six places through the sum.
        whole, fraction = divmod(units, _RATE_SCALE)
        return Decimal(f"{whole}.{fraction:06d}")

    @property
    def _cached_rate(self) -> float:
        return self.input_per_1m if self.cached_input_per_1m is None else self.cached_input_per_1m


def gemini_text_priced(row: ModelSourceModel) -> bool:
    rates = (row.input_per_1m, row.output_per_1m, row.cached_input_per_1m or 0)
    return all(rate is not None and math.isfinite(rate) and rate >= 0 for rate in rates)


def parse_image_rates(value: JsonValue) -> GeminiImageRates | None:
    if not isinstance(value, Mapping) or not _REQUIRED_RATES <= value.keys() <= _REQUIRED_RATES | {_CACHED_RATE}:
        return None
    if _CACHED_RATE in value and value[_CACHED_RATE] is None:
        return None
    try:
        # The constructor validates the raw values without coercing them.
        return GeminiImageRates(
            input_per_1m=cast(float, value["input_per_1m"]),
            text_output_per_1m=cast(float, value["text_output_per_1m"]),
            image_output_per_1m=cast(float, value["image_output_per_1m"]),
            cached_input_per_1m=cast(float | None, value.get(_CACHED_RATE)),
        )
    except ValueError:
        return None


def _modality_counts(value: JsonValue) -> dict[str, int] | None:
    if not isinstance(value, list):
        return None
    counts: dict[str, int] = {}
    for item in value:
        if not isinstance(item, Mapping) or item.keys() != {"modality", "tokenCount"}:
            return None
        modality = item["modality"]
        count = source_token_count(item["tokenCount"])
        if not isinstance(modality, str) or modality not in _MODALITIES or modality in counts or count is None:
            return None
        counts[modality] = count
    return counts


def _cached_tokens(metadata: Mapping[str, JsonValue], prompt: int, *, required: bool) -> int | None:
    cached: int | None = None
    if "cachedContentTokenCount" in metadata:
        cached = source_token_count(metadata["cachedContentTokenCount"])
        if cached is None or cached > prompt:
            return None
    elif required:
        return None

    prompt_details: dict[str, int] | None = None
    if "promptTokensDetails" in metadata:
        prompt_details = _modality_counts(metadata["promptTokensDetails"])
        if prompt_details is None or sum(prompt_details.values()) != prompt:
            return None
    if "cacheTokensDetails" in metadata:
        cache_details = _modality_counts(metadata["cacheTokensDetails"])
        if cache_details is None:
            return None
        cache_total = sum(cache_details.values())
        if cache_total > prompt or (cached is not None and cache_total != cached):
            return None
        if prompt_details is not None and any(
            count > prompt_details.get(modality, 0) for modality, count in cache_details.items()
        ):
            return None
    return cached if cached is not None else 0


def _image_tokens(metadata: Mapping[str, JsonValue], candidates: int, *, required: bool) -> int | None:
    if "candidatesTokensDetails" not in metadata:
        return None if required else 0
    details = _modality_counts(metadata["candidatesTokensDetails"])
    if details is None or sum(details.values()) != candidates:
        return None
    return details.get("IMAGE") or None
