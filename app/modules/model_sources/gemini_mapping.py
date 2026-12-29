"""Identity and exact mapping checks shared by Gemini setup and dispatch."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_API
from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources.gemini_pricing import GeminiImageRates, parse_image_rates
from app.modules.model_sources.gemini_wire import GeminiWireError, parse_gemini_object

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_PREFIX = "gemini/"
_SOURCE_PREFIX = "src_gemini_api_"
_MODEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,126}[A-Za-z0-9])?")
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")


def valid_gemini_slug(slug: str) -> bool:
    return _MODEL.fullmatch(slug) is not None and ".." not in slug


def valid_gemini_name(name: str) -> bool:
    return name.startswith(GEMINI_PREFIX) and valid_gemini_slug(name.removeprefix(GEMINI_PREFIX))


def valid_gemini_project(project: str) -> bool:
    return _PROJECT.fullmatch(project) is not None


def gemini_source_id(project: str) -> str:
    if not valid_gemini_project(project):
        raise ValueError("Invalid Gemini project.")
    return _SOURCE_PREFIX + sha256(project.encode("ascii")).hexdigest()


def valid_gemini_source_id(value: str) -> bool:
    return re.fullmatch(_SOURCE_PREFIX + r"[0-9a-f]{64}", value) is not None


def matches_gemini_project(source: ModelSource, project: str) -> bool:
    return bool(
        valid_gemini_project(project)
        and source.id == gemini_source_id(project)
        and source.kind == MODEL_SOURCE_KIND_GEMINI_API
        and source.base_url == GEMINI_API_BASE
        and source.api_key_encrypted is None
        and source.supports_responses
        and not source.supports_chat_completions
        and not source.supports_audio_transcriptions
        and not source.supports_embeddings
        and not source.supports_decisions
        and not source.supports_systemone
    )


type GeminiImageOperation = Literal["generation", "edit"]


@dataclass(frozen=True, slots=True)
class GeminiModel:
    name: str
    streaming: bool = True
    tools: bool = False
    vision: bool = False
    image_generation: bool = False
    image_edit: bool = False

    def permits_image(self, operation: GeminiImageOperation) -> bool:
        return (operation == "generation" and self.image_generation) or (operation == "edit" and self.image_edit)


@dataclass(frozen=True, slots=True, repr=False)
class GeminiMapping:
    public: GeminiModel
    upstream: str
    image_rates: GeminiImageRates | None = None


def stored_gemini_mapping(row: ModelSourceModel) -> GeminiMapping | None:
    raw = row.raw_metadata_json
    if not valid_gemini_name(row.model) or not raw or len(raw) > 1024:
        return None
    try:
        data = parse_gemini_object(raw)
    except GeminiWireError:
        return None
    upstream = data.get("upstream_model")
    generation = data.get("image_generation", False)
    edit = data.get("image_edit", False)
    rates = parse_image_rates(data.get("image_rates"))
    if (
        data.keys() - {"upstream_model", "image_generation", "image_edit", "image_rates"}
        or ("image_rates" in data and (rates is None or not (generation or edit)))
        or not isinstance(upstream, str)
        or not valid_gemini_slug(upstream)
        or not isinstance(generation, bool)
        or not isinstance(edit, bool)
    ):
        return None
    return GeminiMapping(
        GeminiModel(row.model, row.supports_streaming, row.supports_tools, row.supports_vision, generation, edit),
        upstream,
        image_rates=rates,
    )
