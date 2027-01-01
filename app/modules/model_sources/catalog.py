from __future__ import annotations

import json
from collections.abc import Iterator
from typing import TYPE_CHECKING, Final

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_API,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
    ReasoningLevel,
    UpstreamModel,
)
from app.core.types import JsonValue
from app.core.usage.pricing import ModelPrice, UsageTokens, exact_cost_microdollars_from_usage
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.db.models import ModelSource, ModelSourceModel

if TYPE_CHECKING:
    from app.modules.model_sources.gemini_source import GeminiProjectSource

DEFAULT_SOURCE_CONTEXT_WINDOW = 128_000

# Public exact id prefix of a ``grok_subscription`` source model: model rows
# store ``grok/<slug>`` as the client-visible id, and the upstream Grok model
# id it maps to lives under ``upstream_model`` in ``raw_metadata_json``
# (mandatory, enforced by the model-source create/update validation).
GROK_MODEL_ID_PREFIX: Final[str] = "grok/"
CURSOR_MODEL_ID_PREFIX: Final[str] = "cursor/"
SUBSCRIPTION_MODEL_ID_PREFIXES: Final[tuple[str, ...]] = (GROK_MODEL_ID_PREFIX, CURSOR_MODEL_ID_PREFIX)
GROK_UPSTREAM_MODEL_METADATA_KEY: Final[str] = "upstream_model"

# ``web_search_preview`` is the legacy alias for ``web_search``; request
# validation normalizes it, but accept both here so operator opt-in covers
# payloads regardless of normalization order.
_SEARCH_TOOL_TYPES = frozenset({"web_search", "web_search_preview"})


def source_models_to_upstream_models(
    sources: list[ModelSource], *, confirmed_cursor: set[str] | None = None
) -> list[UpstreamModel]:
    """The operator picker includes configured mappings. Client discovery passes a live Cursor inventory."""
    models: list[UpstreamModel] = []
    selected_cursor: set[str] = set()
    for source in sources:
        if not source.is_enabled:
            continue
        if source.kind not in (MODEL_SOURCE_KIND_OPENAI_COMPATIBLE, MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION):
            continue
        for source_model in source.models:
            if source.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
                if not (
                    source.supports_responses
                    and source_model.supports_streaming
                    and source_model.is_enabled
                    and source_model.model.startswith(CURSOR_MODEL_ID_PREFIX)
                ):
                    continue
                if confirmed_cursor is not None:
                    # Respect the same first matching source as Responses, including an unconfirmed mapping.
                    if source_model.model in selected_cursor:
                        continue
                    selected_cursor.add(source_model.model)
                    if grok_mapping_id(source_model) not in confirmed_cursor:
                        continue
            if source.kind == MODEL_SOURCE_KIND_OPENAI_COMPATIBLE and source_model.model.startswith(
                CURSOR_MODEL_ID_PREFIX
            ):
                continue
            if not source_model.is_enabled or source_model.model.startswith(GROK_MODEL_ID_PREFIX):
                continue
            models.append(_to_upstream_model(source, source_model))
    return models


def _to_upstream_model(source: ModelSource, source_model: ModelSourceModel) -> UpstreamModel:
    raw = {} if source.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION else _raw_metadata(source_model)
    # Operator-side request override config is applied server-side at forwarding
    # time (see source_model_request_overrides); it must never reach the
    # client-visible catalog payloads built from UpstreamModel.raw.
    raw.pop("source_request_overrides", None)
    raw.pop("supports_compaction", None)
    if source.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
        raw.pop(GROK_UPSTREAM_MODEL_METADATA_KEY, None)
    return _source_catalog_model(
        name=source_model.model,
        display_name=source_model.display_name or source_model.model,
        context_window=source_model.context_window or DEFAULT_SOURCE_CONTEXT_WINDOW,
        max_output_tokens=source_model.max_output_tokens,
        streaming=source_model.supports_streaming,
        vision=source_model.supports_vision,
        tools=source_model.supports_tools,
        kind=source.kind,
        source_id=source.id,
        raw=raw,
    )


async def list_gemini_catalog_models(project: GeminiProjectSource, key_id: str) -> list[UpstreamModel]:
    """Project one approved inventory for internal Responses clients, without forwarding row metadata."""
    return [
        _source_catalog_model(
            name=entry.name,
            display_name=entry.name,
            context_window=entry.context_window or DEFAULT_SOURCE_CONTEXT_WINDOW,
            max_output_tokens=entry.max_output_tokens,
            streaming=entry.streaming,
            vision=entry.vision,
            tools=entry.tools,
            kind=MODEL_SOURCE_KIND_GEMINI_API,
            source_id=None,
            raw={
                "supports_image_generation": entry.image_generation == "verified",
                "supports_image_edit": entry.image_edit == "verified",
                "supports_partial_images": False,
            },
        )
        for entry in await project.discover(key_id)
        if entry.responses == "available"
        and (entry.context_window is None or entry.context_window > 0)
        and (entry.max_output_tokens is None or entry.max_output_tokens > 0)
    ]


def _source_catalog_model(
    *,
    name: str,
    display_name: str,
    context_window: int,
    max_output_tokens: int | None,
    streaming: bool,
    vision: bool,
    tools: bool,
    kind: str,
    source_id: str | None,
    raw: dict[str, JsonValue],
) -> UpstreamModel:
    raw.setdefault("visibility", "list")
    raw.setdefault("shell_type", "shell_command")
    raw.setdefault("max_context_window", context_window)
    raw.setdefault("truncation_policy", {"mode": "tokens", "limit": 10_000})
    raw.setdefault("include_skills_usage_instructions", False)
    raw.setdefault("supports_image_detail_original", False)
    raw.setdefault("supports_search_tool", False)
    raw.setdefault("use_responses_lite", False)
    raw.setdefault("experimental_supported_tools", [])
    if max_output_tokens is not None:
        raw["max_output_tokens"] = max_output_tokens
    raw["supports_streaming"] = streaming
    # source_kind/source_id stay on the UpstreamModel fields only: raw is
    # copied into client-visible payloads (codex models "extra"), and internal
    # source identifiers must not leak to proxy clients.
    raw["model_provider"] = "codex-lb"

    input_modalities = ("text", "image") if vision else ("text",)
    # The dashboard's single Reasoning switch is the master gate: it is the
    # only reasoning control an operator has in the UI, so a model with it off
    # must not advertise efforts it will never be allowed to use. Keeping the
    # switch authoritative is what lets the Codex catalog, /v1/models and the
    # dashboard checkbox agree; deriving levels regardless would advertise a
    # capability the chat sanitizer then strips.
    reasoning_opted_in = raw.get("supports_reasoning") is True
    reasoning_levels = _reasoning_levels_from_metadata(raw) if reasoning_opted_in else ()
    default_reasoning_level = (
        _default_reasoning_level_from_metadata(raw, reasoning_levels) if reasoning_opted_in else None
    )
    base_instructions = raw.get("base_instructions")
    return UpstreamModel(
        slug=name,
        display_name=display_name,
        description=display_name,
        base_instructions=base_instructions if isinstance(base_instructions, str) else "",
        context_window=context_window,
        input_modalities=input_modalities,
        supported_reasoning_levels=reasoning_levels,
        default_reasoning_level=default_reasoning_level,
        supports_reasoning_summaries=reasoning_opted_in and raw.get("supports_reasoning_summaries") is True,
        support_verbosity=False,
        default_verbosity=None,
        prefer_websockets=False,
        supports_parallel_tool_calls=tools,
        supported_in_api=True,
        minimal_client_version=None,
        priority=0,
        available_in_plans=frozenset(),
        source_kind=kind,
        source_id=source_id,
        raw=raw,
    )


def _reasoning_levels_from_metadata(raw: dict[str, JsonValue]) -> tuple[ReasoningLevel, ...]:
    """Reasoning efforts advertised for a source model.

    Source catalogs have no first-class reasoning schema, so operators declare
    the efforts their backend accepts under ``supported_reasoning_levels`` in
    ``raw_metadata_json``. Both shapes are accepted::

        ["low", "high", "max"]
        [{"effort": "low", "description": "Low reasoning effort"}]

    Efforts are normalized (trimmed and lowercased) and deduplicated.
    Validation is on shape, not on membership of a fixed vocabulary: backends
    disagree on which efforts exist (GLM exposes ``none``, Model Studio
    includes it, others stop at ``low``/``high``/``max``), so an enum here
    would silently drop efforts a provider really accepts. Malformed entries --
    a non-string, a mapping without a string ``effort``, an empty slug -- are
    ignored, keeping the previous no-reasoning default for models that never
    opted in.
    """
    declared = raw.get("supported_reasoning_levels")
    if not is_json_list(declared):
        return ()
    levels: list[ReasoningLevel] = []
    seen: set[str] = set()
    for item in declared:
        if isinstance(item, str):
            effort = item
            description = f"{item.strip().lower()} reasoning effort"
        elif is_json_mapping(item):
            effort_value = item.get("effort")
            if not isinstance(effort_value, str):
                continue
            effort = effort_value
            description_value = item.get("description")
            description = (
                description_value
                if isinstance(description_value, str)
                else f"{effort.strip().lower()} reasoning effort"
            )
        else:
            continue
        effort = effort.strip().lower()
        if not effort or effort in seen:
            continue
        seen.add(effort)
        levels.append(ReasoningLevel(effort=effort, description=description))
    return tuple(levels)


def _default_reasoning_level_from_metadata(
    raw: dict[str, JsonValue],
    levels: tuple[ReasoningLevel, ...],
) -> str | None:
    """Operator-declared default effort, restricted to the advertised levels."""
    declared = raw.get("default_reasoning_level")
    if not isinstance(declared, str):
        return None
    normalized = declared.strip().lower()
    if not any(level.effort == normalized for level in levels):
        return None
    return normalized


def _enabled_source_model(source: ModelSource, model: str) -> ModelSourceModel | None:
    return next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )


def source_model_reasoning_levels(source: ModelSource, model: str) -> tuple[ReasoningLevel, ...]:
    """Reasoning efforts an opted-in source model declared.

    Gated on ``supports_reasoning`` like the catalog derivation, so the
    unsupported-effort restore cannot hand a declared effort to a model whose
    operator left the Reasoning switch off.
    """
    entry = _enabled_source_model(source, model)
    if entry is None:
        return ()
    raw = _raw_metadata(entry)
    if raw.get("supports_reasoning") is not True:
        return ()
    return _reasoning_levels_from_metadata(raw)


def source_model_supports_reasoning(source: ModelSource, model: str) -> bool:
    """Whether the operator turned the model's Reasoning switch on.

    ``"supports_reasoning": true`` in ``raw_metadata_json`` is the single
    opt-in, written by the dashboard's Reasoning checkbox. Declared levels do
    not imply it: they describe *which* efforts an opted-in backend accepts,
    not *whether* reasoning is allowed at all, and the catalog derivation is
    gated on this same flag so the two can never disagree. Everything else is
    treated as non-reasoning, so client-sent reasoning toggles are stripped
    before forwarding on the chat path.
    """
    entry = _enabled_source_model(source, model)
    if entry is None:
        return False
    return _raw_metadata(entry).get("supports_reasoning") is True


def source_model_supports_compaction(source: ModelSource, model: str) -> bool:
    """Read the operator's explicit compact capability for the selected model."""
    entry = _enabled_source_model(source, model)
    return source.supports_responses and entry is not None and _raw_metadata(entry).get("supports_compaction") is True


def source_model_request_overrides(source: ModelSource, model: str) -> dict[str, JsonValue]:
    """Operator-configured request overrides for a source model.

    Overrides live under ``"source_request_overrides"`` in
    ``raw_metadata_json`` and are applied server-side when forwarding; they are
    stripped from the client-visible catalog metadata (see
    ``_to_upstream_model``).
    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None:
        return {}
    value = _raw_metadata(entry).get("source_request_overrides")
    if not is_json_mapping(value):
        return {}
    return dict(value)


def source_model_supported_tool_types(source: ModelSource, model: str) -> frozenset[str]:
    """Non-function Responses tool types the source model declares support for.

    Function tools are always forwarded to OpenAI-compatible sources; hosted
    tool types are dropped unless the model opts in via
    ``"supports_search_tool": true`` (web search) or lists the tool type in
    ``"experimental_supported_tools"`` in ``raw_metadata_json``.
    A declared ``"multi_agent_version"`` also implies support for the
    ``"namespace"`` collaboration tool.

    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None:
        return frozenset()
    raw = _raw_metadata(entry)
    supported: set[str] = set()
    if raw.get("supports_search_tool") is True:
        supported |= _SEARCH_TOOL_TYPES
    experimental = raw.get("experimental_supported_tools")
    if is_json_list(experimental):
        supported.update(item for item in experimental if isinstance(item, str))
    multi_agent_version = raw.get("multi_agent_version")
    if isinstance(multi_agent_version, str) and multi_agent_version.strip():
        supported.add("namespace")

    return frozenset(supported)


def source_model_cost_usd(
    source: ModelSource,
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int | None = 0,
    require_complete_rates: bool = False,
) -> float | None:
    """Price usage at the source's rates, inheriting the input rate for cache reads.

    Settlement permits partial rates. A complete valuation must cover each
    consumed category and cannot assume a cache split when rates differ.
    """
    entry = _enabled_source_model(source, model)
    if entry is None:
        return None
    input_rate = entry.input_per_1m
    cached_rate = entry.cached_input_per_1m if entry.cached_input_per_1m is not None else input_rate
    output_rate = entry.output_per_1m
    if input_rate is None and cached_rate is None and output_rate is None:
        return None
    if cached_input_tokens is None:
        if input_tokens > 0 and cached_rate != input_rate:
            return None
        cached_input_tokens = 0
    billable_input = max(0, input_tokens - cached_input_tokens)
    if require_complete_rates and (
        (billable_input > 0 and input_rate is None)
        or (cached_input_tokens > 0 and cached_rate is None)
        or (output_tokens > 0 and output_rate is None)
    ):
        return None
    if source.kind == MODEL_SOURCE_KIND_GEMINI_API:
        amount = exact_cost_microdollars_from_usage(
            UsageTokens(input_tokens, output_tokens, cached_input_tokens),
            ModelPrice(input_rate or 0.0, output_rate or 0.0, cached_rate),
        )
        return float(amount / 1_000_000) if amount is not None else None
    return (
        (billable_input / 1_000_000) * (input_rate or 0.0)
        + (cached_input_tokens / 1_000_000) * (cached_rate or 0.0)
        + (output_tokens / 1_000_000) * (output_rate or 0.0)
    )


def source_model_audio_cost_usd(source: ModelSource, model: str, audio_seconds: float) -> float | None:
    """Price transcribed audio against the source model's per-minute rate.

    Returns ``None`` when the model has no ``audio_per_minute`` rate so the
    caller can fall back to token pricing (or fail closed for limited keys).
    """
    entry = next(
        (candidate for candidate in source.models if candidate.model == model and candidate.is_enabled),
        None,
    )
    if entry is None or entry.audio_per_minute is None:
        return None
    if audio_seconds <= 0:
        return 0.0
    return (audio_seconds / 60.0) * entry.audio_per_minute


def _raw_metadata(source_model: ModelSourceModel) -> dict[str, JsonValue]:
    if source_model.raw_metadata_json is None:
        return {}
    parsed = json.loads(source_model.raw_metadata_json)
    return parsed if isinstance(parsed, dict) else {}


def source_model_supports_vision(source: ModelSource, model: str) -> bool:
    """Whether the enabled ``ModelSourceModel`` entry for ``model`` declares ``supports_vision`` (#2123 WP-C1)."""

    entry = _enabled_source_model(source, model)
    return entry is not None and bool(entry.supports_vision)


def grok_mapping_id(entry: ModelSourceModel) -> str | None:
    try:
        value = _raw_metadata(entry).get(GROK_UPSTREAM_MODEL_METADATA_KEY)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, str) and value.strip() else None


def grok_streaming_mappings(source: ModelSource) -> Iterator[tuple[ModelSourceModel, str]]:
    if source.kind != MODEL_SOURCE_KIND_GROK_SUBSCRIPTION or not source.is_enabled or not source.supports_responses:
        return
    for entry in source.models:
        if entry.is_enabled and entry.supports_streaming and entry.model.startswith(GROK_MODEL_ID_PREFIX):
            if upstream := grok_mapping_id(entry):
                yield entry, upstream


def grok_source_models_to_upstream_models(sources: list[ModelSource], *, confirmed: set[str]) -> list[UpstreamModel]:
    """Project public names only when the corresponding upstream ID is confirmed."""
    return [
        _to_upstream_model(source, entry)
        for source in sources
        for entry, upstream in grok_streaming_mappings(source)
        if upstream in confirmed
    ]


def grok_source_upstream_model_id(source: ModelSource, model: str) -> str | None:
    """The upstream Grok model id a public ``grok/<slug>`` source model maps to.

    Reads ``upstream_model`` from the enabled model row's raw metadata. The
    create/update validation makes the key mandatory, but a row without a
    usable string value maps to ``None`` so callers fail closed.
    """
    entry = _enabled_source_model(source, model)
    return grok_mapping_id(entry) if entry is not None else None


def cursor_source_upstream_model_id(source: ModelSource, model: str) -> str | None:
    entry = _enabled_source_model(source, model)
    if entry is None:
        return None
    return grok_mapping_id(entry)


def is_reserved_subscription_model_id(model: str) -> bool:
    return model.startswith(SUBSCRIPTION_MODEL_ID_PREFIXES)
