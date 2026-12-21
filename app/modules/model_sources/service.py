from __future__ import annotations

import json
import re
import uuid
from typing import Final
from urllib.parse import urlparse

from app.core.clients.gemini_code_assist import GEMINI_CODE_ASSIST_ENDPOINT
from app.core.clients.grok import GROK_CLI_CHAT_PROXY_BASE_URL
from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
)
from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources.catalog import (
    CURSOR_MODEL_ID_PREFIX,
    GEMINI_MODEL_ID_PREFIX,
    GROK_MODEL_ID_PREFIX,
    GROK_UPSTREAM_MODEL_METADATA_KEY,
)
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.model_sources.schemas import (
    ModelSourceCreateRequest,
    ModelSourceModelInput,
    ModelSourceModelResponse,
    ModelSourceResponse,
    ModelSourceUpdateRequest,
)

MODEL_SOURCE_KIND_OPENAI_COMPATIBLE = "openai_compatible"
MODEL_SOURCE_HEALTH_UNKNOWN = "unknown"
# The fixed public Grok subscription endpoint (the subscription free-usage
# quota lives on the CLI chat-proxy host): an operator configures the kind,
# never an endpoint or a source API key -- Grok credentials live in
# ProviderAccount rows, and the relay client owns the URL.
GROK_SUBSCRIPTION_SOURCE_BASE_URL: Final[str] = GROK_CLI_CHAT_PROXY_BASE_URL
# The pinned Cloud Code host of the Gemini subscription kind: like Grok, an
# operator configures the kind, never an endpoint or a source API key --
# Gemini credentials live in Gemini provider accounts, and the Code Assist
# transport owns the same host. Unlike the Cursor kind there is no stored
# base_url override.
GEMINI_SUBSCRIPTION_SOURCE_BASE_URL: Final[str] = GEMINI_CODE_ASSIST_ENDPOINT
# ``grok/<slug>`` public ids forbid a second slash and require an
# alphanumeric slug that neither starts nor ends with a separator.
_GROK_MODEL_ID_RE = re.compile(r"grok/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# ``cursor/<slug>`` public ids: the same slug grammar as the Grok kind.
_CURSOR_MODEL_ID_RE = re.compile(r"cursor/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# ``gemini/<slug>`` public ids: the same slug grammar as the Cursor kind.
_GEMINI_MODEL_ID_RE = re.compile(r"gemini/[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# Route-shape capabilities a grok_subscription source must never declare.
_GROK_UNSUPPORTED_CAPABILITY_FIELDS: Final[tuple[str, ...]] = (
    "supports_chat_completions",
    "supports_audio_transcriptions",
    "supports_embeddings",
    "supports_decisions",
    "supports_systemone",
)


_CURSOR_UNSUPPORTED_CAPABILITY_FIELDS: Final[tuple[str, ...]] = _GROK_UNSUPPORTED_CAPABILITY_FIELDS

_GEMINI_UNSUPPORTED_CAPABILITY_FIELDS: Final[tuple[str, ...]] = _GROK_UNSUPPORTED_CAPABILITY_FIELDS


def _cursor_subscription_capability_values() -> dict[str, bool]:
    """The fixed Responses-only capability set of the ``cursor_subscription`` kind.

    The same shape as the Grok kind: one stored row always supports
    Responses (streaming and synthesized non-streaming) and never the
    unsupported route shapes; the create validator rejects explicitly
    contradictory values instead of coercing them.
    """
    values = dict.fromkeys(_CURSOR_UNSUPPORTED_CAPABILITY_FIELDS, False)
    values["supports_responses"] = True
    return values


def _grok_subscription_capability_values() -> dict[str, bool]:
    """The fixed Responses-only capability set of the ``grok_subscription`` kind.

    Applied on create: omitted fields take these kind defaults instead of the
    OpenAI-compatible schema defaults, and the create validator rejects
    explicitly contradictory values, so the stored row always supports
    Responses and never the unsupported route shapes.
    """
    values = dict.fromkeys(_GROK_UNSUPPORTED_CAPABILITY_FIELDS, False)
    values["supports_responses"] = True
    return values


def _gemini_subscription_capability_values() -> dict[str, bool]:
    """The fixed Responses-only capability set of the ``gemini_subscription`` kind.

    The same shape as the Cursor and Grok kinds: one stored row always
    supports Responses (streaming and synthesized non-streaming) and never
    the unsupported route shapes; the create validator rejects explicitly
    contradictory values instead of coercing them.
    """
    values = dict.fromkeys(_GEMINI_UNSUPPORTED_CAPABILITY_FIELDS, False)
    values["supports_responses"] = True
    return values


class ModelSourceNotFoundError(ValueError):
    pass


class ModelSourceValidationError(ValueError):
    pass


class ModelSourcesService:
    def __init__(
        self,
        repository: ModelSourcesRepository,
        *,
        encryptor: TokenEncryptor | None = None,
    ) -> None:
        self._repository = repository
        self._encryptor = encryptor or TokenEncryptor()

    async def list_sources(self) -> list[ModelSourceResponse]:
        rows = await self._repository.list_sources()
        return [_to_response(row) for row in rows]

    async def list_enabled_sources(self) -> list[ModelSource]:
        return await self._repository.list_enabled_sources()

    async def create_source(self, payload: ModelSourceCreateRequest) -> ModelSourceResponse:
        if payload.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION:
            _validate_grok_subscription_create(payload)
        elif payload.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
            _validate_cursor_subscription_create(payload)
        elif payload.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION:
            _validate_gemini_subscription_create(payload)
        elif payload.kind != MODEL_SOURCE_KIND_OPENAI_COMPATIBLE:
            raise ModelSourceValidationError(f"Unsupported model source kind: {payload.kind}")
        model_rows = _model_inputs_to_rows(payload.models, kind=payload.kind)
        if payload.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION:
            capabilities: dict[str, bool] = _grok_subscription_capability_values()
        elif payload.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
            capabilities = _cursor_subscription_capability_values()
        elif payload.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION:
            capabilities = _gemini_subscription_capability_values()
        else:
            capabilities = {
                "supports_chat_completions": payload.supports_chat_completions,
                "supports_responses": payload.supports_responses,
                "supports_audio_transcriptions": payload.supports_audio_transcriptions,
                "supports_embeddings": payload.supports_embeddings,
                "supports_decisions": payload.supports_decisions,
                "supports_systemone": payload.supports_systemone,
            }
        row = ModelSource(
            id=f"src_{uuid.uuid4().hex}",
            name=_normalize_name(payload.name),
            kind=payload.kind,
            base_url=_normalize_base_url(payload.base_url),
            api_key_encrypted=_encrypt_optional(self._encryptor, payload.api_key),
            is_enabled=True,
            health_status=MODEL_SOURCE_HEALTH_UNKNOWN,
            supports_chat_completions=capabilities["supports_chat_completions"],
            supports_responses=capabilities["supports_responses"],
            supports_audio_transcriptions=capabilities["supports_audio_transcriptions"],
            supports_embeddings=capabilities["supports_embeddings"],
            supports_decisions=capabilities["supports_decisions"],
            supports_systemone=capabilities["supports_systemone"],
            timeout_seconds=payload.timeout_seconds,
            max_concurrency=payload.max_concurrency,
            models=model_rows,
        )
        try:
            created = await self._repository.create(row, commit=True)
        except Exception:
            await self._repository.rollback()
            raise
        return _to_response(created)

    async def update_source(self, source_id: str, payload: ModelSourceUpdateRequest) -> ModelSourceResponse:
        row = await self._repository.get_by_id(source_id)
        if row is None:
            raise ModelSourceNotFoundError(f"Model source not found: {source_id}")

        fields = payload.model_fields_set
        if "kind" in fields and payload.kind != row.kind:
            raise ModelSourceValidationError(f"Model source kind is immutable (stored: {row.kind})")
        if row.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION:
            _validate_grok_subscription_update(payload)
        elif row.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
            _validate_cursor_subscription_update(payload)
        elif row.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION:
            _validate_gemini_subscription_update(payload)
        if "name" in fields and payload.name is not None:
            row.name = _normalize_name(payload.name)
        if "base_url" in fields and payload.base_url is not None:
            row.base_url = _normalize_base_url(payload.base_url)
        if "api_key" in fields:
            row.api_key_encrypted = _encrypt_optional(self._encryptor, payload.api_key)
        if "is_enabled" in fields and payload.is_enabled is not None:
            row.is_enabled = payload.is_enabled
        if "supports_chat_completions" in fields and payload.supports_chat_completions is not None:
            row.supports_chat_completions = payload.supports_chat_completions
        if "supports_responses" in fields and payload.supports_responses is not None:
            row.supports_responses = payload.supports_responses
        if "supports_audio_transcriptions" in fields and payload.supports_audio_transcriptions is not None:
            row.supports_audio_transcriptions = payload.supports_audio_transcriptions
        if "supports_embeddings" in fields and payload.supports_embeddings is not None:
            row.supports_embeddings = payload.supports_embeddings
        if "supports_decisions" in fields and payload.supports_decisions is not None:
            row.supports_decisions = payload.supports_decisions
        if "supports_systemone" in fields and payload.supports_systemone is not None:
            row.supports_systemone = payload.supports_systemone
        if "timeout_seconds" in fields:
            row.timeout_seconds = payload.timeout_seconds
        if "max_concurrency" in fields:
            row.max_concurrency = payload.max_concurrency

        models_replaced = False
        try:
            if "models" in fields and payload.models is not None:
                await self._repository.replace_models(
                    row, _model_inputs_to_rows(payload.models, kind=row.kind), commit=False
                )
                models_replaced = True
            await self._repository.commit()
        except Exception:
            await self._repository.rollback()
            raise

        if models_replaced:
            # ``replace_models`` bulk-deletes and re-inserts child rows without
            # touching the identity-mapped parent's already-loaded ``models``
            # collection, so the post-commit read would return the stale
            # pre-update list without an explicit refresh.
            await self._repository.refresh_models(row)
        refreshed = await self._repository.get_by_id(source_id)
        if refreshed is None:
            raise ModelSourceNotFoundError(f"Model source not found: {source_id}")
        return _to_response(refreshed)

    async def delete_source(self, source_id: str) -> None:
        deleted = await self._repository.delete(source_id)
        if not deleted:
            raise ModelSourceNotFoundError(f"Model source not found: {source_id}")


def _normalize_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ModelSourceValidationError("Model source name is required")
    return name


def _normalize_base_url(value: str) -> str:
    url = value.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ModelSourceValidationError("Model source base_url must be an absolute HTTP(S) URL")
    return url


def _validate_grok_subscription_create(payload: ModelSourceCreateRequest) -> None:
    """Fail-closed create contract for the ``grok_subscription`` kind.

    Fixed public endpoint, no source API key (Grok credentials live in
    ProviderAccount rows), Responses streaming only, and every model row
    carrying its public exact ``grok/<slug>`` id plus the mandatory
    ``upstream_model`` mapping; anything else is rejected, never coerced.
    """
    if _normalize_base_url(payload.base_url) != GROK_SUBSCRIPTION_SOURCE_BASE_URL:
        raise ModelSourceValidationError(
            f"Grok subscription sources use the fixed public endpoint {GROK_SUBSCRIPTION_SOURCE_BASE_URL}"
        )
    if payload.api_key is not None:
        raise ModelSourceValidationError(
            "Grok subscription sources do not store a source API key: credentials live in provider accounts"
        )
    fields = payload.model_fields_set
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Grok subscription sources support Responses streaming only: supports_responses must be true"
        )
    unsupported = [
        name for name in _GROK_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Grok subscription sources do not support: {', '.join(unsupported)}")


def _validate_grok_subscription_update(payload: ModelSourceUpdateRequest) -> None:
    """Same fail-closed contract on update, restricted to the fields present."""
    fields = payload.model_fields_set
    if "base_url" in fields and payload.base_url is not None:
        if _normalize_base_url(payload.base_url) != GROK_SUBSCRIPTION_SOURCE_BASE_URL:
            raise ModelSourceValidationError(
                f"Grok subscription sources use the fixed public endpoint {GROK_SUBSCRIPTION_SOURCE_BASE_URL}"
            )
    if "api_key" in fields:
        raise ModelSourceValidationError(
            "Grok subscription sources do not store a source API key: credentials live in provider accounts"
        )
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Grok subscription sources support Responses streaming only: supports_responses must be true"
        )
    unsupported = [
        name for name in _GROK_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Grok subscription sources do not support: {', '.join(unsupported)}")


def _validate_cursor_subscription_create(payload: ModelSourceCreateRequest) -> None:
    """Fail-closed create contract for the ``cursor_subscription`` kind.

    No source API key (Cursor credentials live in ProviderAccount rows as the
    durable user API key plus its exchanged access token), Responses support
    is mandatory (streaming and synthesized non-streaming), the unsupported
    route shapes stay off, and every model row carries its public exact
    ``cursor/<slug>`` id plus the mandatory ``upstream_model`` mapping.
    Unlike the Grok kind there is no pinned public endpoint: the transport
    owns the Cursor API host and accepts an optional override through the
    stored ``base_url``.
    """
    if payload.api_key is not None:
        raise ModelSourceValidationError(
            "Cursor subscription sources do not store a source API key: credentials live in provider accounts"
        )
    fields = payload.model_fields_set
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Cursor subscription sources serve Responses only: supports_responses must be true"
        )
    unsupported = [
        name for name in _CURSOR_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Cursor subscription sources do not support: {', '.join(unsupported)}")


def _validate_cursor_subscription_update(payload: ModelSourceUpdateRequest) -> None:
    """Same fail-closed contract on update, restricted to the fields present."""
    fields = payload.model_fields_set
    if "api_key" in fields:
        raise ModelSourceValidationError(
            "Cursor subscription sources do not store a source API key: credentials live in provider accounts"
        )
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Cursor subscription sources serve Responses only: supports_responses must be true"
        )
    unsupported = [
        name for name in _CURSOR_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Cursor subscription sources do not support: {', '.join(unsupported)}")


def _validate_cursor_model_input(model: str, item: ModelSourceModelInput) -> None:
    """Public exact ``cursor/<slug>`` id and a mandatory upstream mapping.

    ``raw_metadata_json`` must carry ``upstream_model`` -- the upstream Cursor
    model id the public id maps to when a request is dispatched. The catalog
    helper
    (:func:`app.modules.model_sources.catalog.cursor_source_upstream_model_id`)
    reads the same key.
    """
    if _CURSOR_MODEL_ID_RE.fullmatch(model) is None:
        raise ModelSourceValidationError(
            f"Cursor subscription models use the public exact id {CURSOR_MODEL_ID_PREFIX}<slug>, got: {model!r}"
        )
    canonical = _validate_raw_metadata_json(item.raw_metadata_json)
    raw = json.loads(canonical) if canonical is not None else {}
    upstream = raw.get(GROK_UPSTREAM_MODEL_METADATA_KEY)
    if not isinstance(upstream, str) or not upstream.strip():
        raise ModelSourceValidationError(
            f"Cursor subscription model {model!r} requires a non-empty upstream_model in raw_metadata_json"
        )


def _validate_gemini_subscription_create(payload: ModelSourceCreateRequest) -> None:
    """Fail-closed create contract for the ``gemini_subscription`` kind.

    The pinned Cloud Code endpoint (the transport owns the host, so the
    stored ``base_url`` never varies), no source API key (Gemini credentials
    live in Gemini provider accounts), Responses support is mandatory
    (streaming and synthesized non-streaming), the unsupported route shapes
    stay off, and every model row carries its public exact ``gemini/<slug>``
    id plus the mandatory ``upstream_model`` mapping.
    """
    if _normalize_base_url(payload.base_url) != GEMINI_SUBSCRIPTION_SOURCE_BASE_URL:
        raise ModelSourceValidationError(
            f"Gemini subscription sources use the pinned endpoint {GEMINI_SUBSCRIPTION_SOURCE_BASE_URL}"
        )
    if payload.api_key is not None:
        raise ModelSourceValidationError(
            "Gemini subscription sources do not store a source API key: credentials live in provider accounts"
        )
    fields = payload.model_fields_set
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Gemini subscription sources serve Responses only: supports_responses must be true"
        )
    unsupported = [
        name for name in _GEMINI_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Gemini subscription sources do not support: {', '.join(unsupported)}")


def _validate_gemini_subscription_update(payload: ModelSourceUpdateRequest) -> None:
    """Same fail-closed contract on update, with the endpoint kept pinned.

    Unlike the Cursor kind the stored ``base_url`` may not be overridden:
    every explicit update must restate the pinned Cloud Code endpoint, and a
    source API key is rejected whether or not one is stored.
    """
    fields = payload.model_fields_set
    if "base_url" in fields and payload.base_url is not None:
        if _normalize_base_url(payload.base_url) != GEMINI_SUBSCRIPTION_SOURCE_BASE_URL:
            raise ModelSourceValidationError(
                f"Gemini subscription sources use the pinned endpoint {GEMINI_SUBSCRIPTION_SOURCE_BASE_URL}"
            )
    if "api_key" in fields:
        raise ModelSourceValidationError(
            "Gemini subscription sources do not store a source API key: credentials live in provider accounts"
        )
    if "supports_responses" in fields and payload.supports_responses is not True:
        raise ModelSourceValidationError(
            "Gemini subscription sources serve Responses only: supports_responses must be true"
        )
    unsupported = [
        name for name in _GEMINI_UNSUPPORTED_CAPABILITY_FIELDS if name in fields and getattr(payload, name) is True
    ]
    if unsupported:
        raise ModelSourceValidationError(f"Gemini subscription sources do not support: {', '.join(unsupported)}")


def _validate_gemini_model_input(model: str, item: ModelSourceModelInput) -> None:
    """Public exact ``gemini/<slug>`` id and a mandatory upstream mapping.

    ``raw_metadata_json`` must carry ``upstream_model`` -- the upstream Cloud
    Code model id the public id maps to when a request is dispatched. The
    catalog helper
    (:func:`app.modules.model_sources.catalog.gemini_source_upstream_model_id`)
    reads the same key.
    """
    if _GEMINI_MODEL_ID_RE.fullmatch(model) is None:
        raise ModelSourceValidationError(
            f"Gemini subscription models use the public exact id {GEMINI_MODEL_ID_PREFIX}<slug>, got: {model!r}"
        )
    canonical = _validate_raw_metadata_json(item.raw_metadata_json)
    raw = json.loads(canonical) if canonical is not None else {}
    upstream = raw.get(GROK_UPSTREAM_MODEL_METADATA_KEY)
    if not isinstance(upstream, str) or not upstream.strip():
        raise ModelSourceValidationError(
            f"Gemini subscription model {model!r} requires a non-empty upstream_model in raw_metadata_json"
        )


def _validate_grok_model_input(model: str, item: ModelSourceModelInput) -> None:
    """Public exact ``grok/<slug>`` id and a mandatory upstream mapping.

    ``raw_metadata_json`` must carry ``upstream_model`` -- the upstream Grok
    model id the public id maps to when a later change activates request
    forwarding. The catalog helper
    (:func:`app.modules.model_sources.catalog.grok_source_upstream_model_id`)
    reads the same key.
    """
    if _GROK_MODEL_ID_RE.fullmatch(model) is None:
        raise ModelSourceValidationError(
            f"Grok subscription models use the public exact id {GROK_MODEL_ID_PREFIX}<slug>, got: {model!r}"
        )
    canonical = _validate_raw_metadata_json(item.raw_metadata_json)
    raw = json.loads(canonical) if canonical is not None else {}
    upstream = raw.get(GROK_UPSTREAM_MODEL_METADATA_KEY)
    if not isinstance(upstream, str) or not upstream.strip():
        raise ModelSourceValidationError(
            f"Grok subscription model {model!r} requires a non-empty upstream_model in raw_metadata_json"
        )


def _normalize_model_slug(value: str) -> str:
    model = value.strip()
    if not model:
        raise ModelSourceValidationError("Model source model name is required")
    return model


def _validate_raw_metadata_json(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ModelSourceValidationError("raw_metadata_json must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ModelSourceValidationError("raw_metadata_json must be a JSON object")
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _model_inputs_to_rows(
    models: list[ModelSourceModelInput],
    *,
    kind: str = MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
) -> list[ModelSourceModel]:
    seen: set[str] = set()
    rows: list[ModelSourceModel] = []
    for item in models:
        model = _normalize_model_slug(item.model)
        if model in seen:
            raise ModelSourceValidationError(f"Duplicate model source model: {model}")
        seen.add(model)
        if kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION:
            _validate_grok_model_input(model, item)
        elif kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION:
            _validate_cursor_model_input(model, item)
        elif kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION:
            _validate_gemini_model_input(model, item)
        rows.append(
            ModelSourceModel(
                model=model,
                display_name=item.display_name.strip() if item.display_name else None,
                context_window=item.context_window,
                max_output_tokens=item.max_output_tokens,
                supports_streaming=item.supports_streaming,
                supports_tools=item.supports_tools,
                supports_vision=item.supports_vision,
                input_per_1m=item.input_per_1m,
                cached_input_per_1m=item.cached_input_per_1m,
                output_per_1m=item.output_per_1m,
                audio_per_minute=item.audio_per_minute,
                raw_metadata_json=_validate_raw_metadata_json(item.raw_metadata_json),
                is_enabled=item.is_enabled,
            )
        )
    return rows


def _encrypt_optional(encryptor: TokenEncryptor, value: str | None) -> bytes | None:
    if value is None:
        return None
    secret = value.strip()
    if not secret:
        return None
    return encryptor.encrypt(secret)


def _to_model_response(row: ModelSourceModel) -> ModelSourceModelResponse:
    return ModelSourceModelResponse(
        id=row.id,
        source_id=row.source_id,
        model=row.model,
        display_name=row.display_name,
        context_window=row.context_window,
        max_output_tokens=row.max_output_tokens,
        supports_streaming=row.supports_streaming,
        supports_tools=row.supports_tools,
        supports_vision=row.supports_vision,
        input_per_1m=row.input_per_1m,
        cached_input_per_1m=row.cached_input_per_1m,
        output_per_1m=row.output_per_1m,
        audio_per_minute=row.audio_per_minute,
        raw_metadata_json=row.raw_metadata_json,
        is_enabled=row.is_enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_response(row: ModelSource) -> ModelSourceResponse:
    return ModelSourceResponse(
        id=row.id,
        name=row.name,
        kind=row.kind,
        base_url=row.base_url,
        is_enabled=row.is_enabled,
        health_status=row.health_status,
        supports_chat_completions=row.supports_chat_completions,
        supports_responses=row.supports_responses,
        supports_audio_transcriptions=row.supports_audio_transcriptions,
        supports_embeddings=row.supports_embeddings,
        supports_decisions=row.supports_decisions,
        supports_systemone=row.supports_systemone,
        timeout_seconds=row.timeout_seconds,
        max_concurrency=row.max_concurrency,
        created_at=row.created_at,
        updated_at=row.updated_at,
        models=[_to_model_response(model) for model in row.models],
    )
