"""Replica-local evidence for individual image operations on one authorized Gemini mapping."""

from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from app.core.clock import REAL_CLOCK, Clock
from app.db.models import ModelSourceModel
from app.modules.model_sources.gemini_mapping import GeminiImageOperation
from app.modules.model_sources.gemini_pricing import GeminiImageRates
from app.modules.model_sources.gemini_tools import GeminiToolScope

type ProbeState = Literal["check_required", "checking", "verified", "pricing_unavailable"]
type ImageAvailability = Literal["unsupported"] | ProbeState
type ImageInputAvailability = Literal["disabled"] | ProbeState


@dataclass(frozen=True, slots=True)
class GeminiCatalogEntry:
    name: str
    streaming: bool
    tools: bool
    image_input: ImageInputAvailability
    image_generation: ImageAvailability = "unsupported"
    image_edit: ImageAvailability = "unsupported"
    partial_images: Literal["unsupported"] = "unsupported"
    responses: Literal["available", "pricing_unavailable"] = "available"
    context_window: int | None = None
    max_output_tokens: int | None = None

    @property
    def vision(self) -> bool:
        return self.image_input == "verified"

    def unavailable_reason(
        self, action: Literal["responses", "image_input", "image_generation", "image_edit", "partial_images"]
    ) -> str | None:
        if action == "partial_images":
            return "Gemini возвращает только готовое изображение, без промежуточных кадров."
        state = {
            "responses": self.responses,
            "image_input": self.image_input,
            "image_generation": self.image_generation,
            "image_edit": self.image_edit,
        }[action]
        if state in ("verified", "available"):
            return None
        if state == "pricing_unavailable":
            if action in ("responses", "image_input"):
                return "Для ключа с денежным лимитом укажите тарифы на входные и выходные токены модели."
            return "Для ключа с денежным лимитом укажите тарифы на работу с изображениями."
        if state == "disabled":
            return "Распознавание изображений отключено в настройках модели."
        if state == "unsupported":
            return "Для этой модели операция не включена."
        if state == "checking":
            return "Проверка уже идёт. Дождитесь результата."
        return "Сначала запустите проверку этой операции для выбранной модели и ключа."


@dataclass(frozen=True, slots=True, repr=False)
class GeminiVisionKey:
    scope: GeminiToolScope
    catalog_at: datetime
    mapping_id: int
    mapping_updated_at: datetime
    operation: GeminiImageOperation | None = None
    image_rates: GeminiImageRates | None = None

    @classmethod
    def for_mapping(
        cls,
        scope: GeminiToolScope,
        row: ModelSourceModel,
        catalog_at: datetime,
        operation: GeminiImageOperation | None = None,
        image_rates: GeminiImageRates | None = None,
    ) -> GeminiVisionKey:
        return cls(replace(scope, session_id=""), catalog_at, row.id, row.updated_at, operation, image_rates)


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class GeminiVisionCheck:
    key: GeminiVisionKey
    expires: float
    verified: bool = False


class GeminiVisionIndex:
    def __init__(self, *, clock: Clock = REAL_CLOCK, ttl_seconds: float = 1800, capacity: int = 2048) -> None:
        if capacity <= 0 or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("Gemini vision checks require positive bounds")
        self._clock = clock
        self._ttl_seconds = ttl_seconds
        self._capacity = capacity
        self._checks: OrderedDict[GeminiVisionKey, GeminiVisionCheck] = OrderedDict()

    def begin(self, key: GeminiVisionKey) -> GeminiVisionCheck | None:
        current = self.current(key)
        if current is not None and not current.verified:
            return None
        attempt = GeminiVisionCheck(key, self._clock.monotonic() + self._ttl_seconds)
        self._checks[key] = attempt
        self._checks.move_to_end(key)
        if len(self._checks) > self._capacity:
            self._checks.popitem(last=False)
        return attempt

    def current(self, key: GeminiVisionKey) -> GeminiVisionCheck | None:
        check = self._checks.get(key)
        if check is not None and self._clock.monotonic() >= check.expires:
            del self._checks[key]
            return None
        return check

    def state(self, key: GeminiVisionKey) -> Literal["check_required", "checking", "verified"]:
        check = self.current(key)
        if check is None:
            return "check_required"
        return "verified" if check.verified else "checking"

    def verified(self, key: GeminiVisionKey) -> GeminiVisionCheck | None:
        check = self.current(key)
        return check if check is not None and check.verified else None

    def discard(self, attempt: GeminiVisionCheck) -> None:
        if self._checks.get(attempt.key) is attempt:
            del self._checks[attempt.key]

    def confirm(self, attempt: GeminiVisionCheck) -> bool:
        if attempt.verified or self.current(attempt.key) is not attempt:
            return False
        self._checks[attempt.key] = replace(attempt, verified=True)
        return True


GEMINI_VISION = GeminiVisionIndex()
