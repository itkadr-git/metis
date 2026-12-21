"""Unit tests for the ``gemini_subscription`` model-source configuration contract.

Mirrors the Cursor and Grok service/catalog suites: the fail-closed create
and update contract (pinned Cloud Code endpoint, no source API key,
Responses-only capabilities, public ``gemini/<slug>`` ids, the mandatory
``upstream_model`` mapping), the immutable kind, unrelated metadata
surviving an edit, and the Gemini catalog projections.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import cast

import pytest

from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)
from app.db.models import ModelSource, ModelSourceModel
from app.modules.model_sources.catalog import (
    gemini_source_models_to_upstream_models,
    gemini_source_upstream_model_id,
    source_models_to_upstream_models,
)
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.model_sources.schemas import ModelSourceCreateRequest, ModelSourceModelInput, ModelSourceUpdateRequest
from app.modules.model_sources.selection import gemini_owned_model_candidates
from app.modules.model_sources.service import ModelSourcesService, ModelSourceValidationError

pytestmark = pytest.mark.unit

GEMINI_SOURCE_BASE_URL = "https://cloudcode-pa.googleapis.com"


class _FakeEncryptor:
    def encrypt(self, token: str) -> bytes:
        return f"encrypted:{token}".encode()


class _FakeRepository:
    def __init__(self) -> None:
        self.created: ModelSource | None = None
        self.committed = False
        self.rolled_back = False

    async def create(self, row: ModelSource, *, commit: bool = True) -> ModelSource:
        _stamp_source(row)
        self.created = row
        return row

    async def get_by_id(self, source_id: str) -> ModelSource | None:
        if self.created is None or self.created.id != source_id:
            return None
        return self.created

    async def replace_models(self, source: ModelSource, models, *, commit: bool = True) -> None:
        source.models = models
        _stamp_source(source)

    async def refresh_models(self, source: ModelSource) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


def _stamp_source(row: ModelSource) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    row.created_at = row.created_at or now
    row.updated_at = now
    for index, model in enumerate(row.models, start=1):
        model.id = model.id or index
        model.source_id = row.id
        model.created_at = model.created_at or now
        model.updated_at = now


def _as_repository(repository: _FakeRepository) -> ModelSourcesRepository:
    return cast(ModelSourcesRepository, repository)


def _fake_encryptor() -> TokenEncryptor:
    return cast(TokenEncryptor, _FakeEncryptor())


def _service() -> ModelSourcesService:
    return ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())


def _gemini_model_input(
    model: str = "gemini/flash-latest",
    raw_metadata_json: str | None = '{"upstream_model": "gemini-3-flash-preview"}',
) -> ModelSourceModelInput:
    return ModelSourceModelInput(
        model=model,
        display_name="Gemini Flash",
        raw_metadata_json=raw_metadata_json,
    )


def _gemini_create_request(**overrides) -> ModelSourceCreateRequest:
    fields: dict = {
        "name": "Gemini subscription",
        "kind": MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
        "base_url": GEMINI_SOURCE_BASE_URL,
        "supports_responses": True,
        "models": [_gemini_model_input()],
    }
    fields.update(overrides)
    return ModelSourceCreateRequest(**fields)


# -- create contract ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_gemini_subscription_source_persists_kind_and_config() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    created = await service.create_source(_gemini_create_request())

    assert repo.created is not None
    assert repo.created.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert repo.created.base_url == GEMINI_SOURCE_BASE_URL
    assert repo.created.api_key_encrypted is None
    assert repo.created.supports_responses is True
    assert repo.created.supports_chat_completions is False
    assert repo.created.supports_audio_transcriptions is False
    assert repo.created.supports_embeddings is False
    assert repo.created.supports_decisions is False
    assert repo.created.supports_systemone is False
    assert repo.created.models[0].model == "gemini/flash-latest"
    assert json.loads(repo.created.models[0].raw_metadata_json or "{}") == {"upstream_model": "gemini-3-flash-preview"}
    assert created.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert created.base_url == GEMINI_SOURCE_BASE_URL


@pytest.mark.asyncio
async def test_create_gemini_subscription_source_normalizes_pinned_endpoint_trailing_slash() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    await service.create_source(_gemini_create_request(base_url=GEMINI_SOURCE_BASE_URL + "/"))

    assert repo.created is not None
    assert repo.created.base_url == GEMINI_SOURCE_BASE_URL


@pytest.mark.asyncio
async def test_create_gemini_subscription_rejects_other_base_url() -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError, match="pinned endpoint"):
        await service.create_source(_gemini_create_request(base_url="https://generativelanguage.googleapis.com"))


@pytest.mark.asyncio
async def test_create_gemini_subscription_rejects_source_api_key() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="source API key"):
        await service.create_source(_gemini_create_request(api_key="google-secret"))

    assert repo.created is None


@pytest.mark.asyncio
async def test_create_gemini_subscription_rejects_responses_disabled() -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError, match="Responses only"):
        await service.create_source(_gemini_create_request(supports_responses=False))


@pytest.mark.asyncio
async def test_create_gemini_subscription_omitted_capabilities_take_kind_defaults() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    await service.create_source(
        ModelSourceCreateRequest(
            name="Gemini subscription",
            kind=MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
            base_url=GEMINI_SOURCE_BASE_URL,
            models=[_gemini_model_input()],
        )
    )

    assert repo.created is not None
    assert repo.created.supports_responses is True
    assert repo.created.supports_chat_completions is False
    assert repo.created.supports_audio_transcriptions is False
    assert repo.created.supports_embeddings is False
    assert repo.created.supports_decisions is False
    assert repo.created.supports_systemone is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capability",
    [
        "supports_chat_completions",
        "supports_audio_transcriptions",
        "supports_embeddings",
        "supports_decisions",
        "supports_systemone",
    ],
)
async def test_create_gemini_subscription_rejects_non_responses_capabilities(capability: str) -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError, match="do not support"):
        await service.create_source(_gemini_create_request(**{capability: True}))


@pytest.mark.asyncio
async def test_create_gemini_subscription_rejects_unknown_kind_still() -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError, match="Unsupported model source kind"):
        await service.create_source(
            ModelSourceCreateRequest(
                name="Mystery",
                kind="vertex_ai",
                base_url=GEMINI_SOURCE_BASE_URL,
                models=[ModelSourceModelInput(model="gemini-3-pro")],
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "gemini-3-pro",
        "gemini/",
        "cursor/flash-latest",
        "grok/grok-code-fast-1",
        "gemini/flash/extra",
        "gemini/-leading",
        "gemini/trailing-",
        "gemini/has space",
        "GEMINI/flash-latest",
    ],
)
async def test_create_gemini_subscription_rejects_non_gemini_model_ids(model: str) -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError, match="public exact id"):
        await service.create_source(_gemini_create_request(models=[_gemini_model_input(model=model)]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_metadata_json",
    [
        None,
        "{}",
        '{"upstream_model": ""}',
        '{"upstream_model": "   "}',
        '{"upstream_model": 4}',
        '{"model": "gemini-3-flash-preview"}',
        "not-json",
    ],
)
async def test_create_gemini_subscription_requires_upstream_model_mapping(raw_metadata_json: str | None) -> None:
    service = _service()

    with pytest.raises(ModelSourceValidationError):
        await service.create_source(
            _gemini_create_request(
                models=[_gemini_model_input(raw_metadata_json=raw_metadata_json)],
            )
        )


# -- update contract -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_gemini_subscription_source_replaces_models() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(_gemini_create_request())

    updated = await service.update_source(
        created.id,
        ModelSourceUpdateRequest(
            models=[
                _gemini_model_input(),
                _gemini_model_input(
                    model="gemini/pro-latest",
                    raw_metadata_json='{"upstream_model": "gemini-3-pro-preview"}',
                ),
            ],
        ),
    )

    assert {entry.model for entry in updated.models} == {"gemini/flash-latest", "gemini/pro-latest"}
    assert updated.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION


@pytest.mark.asyncio
async def test_update_gemini_subscription_source_rejects_kind_change() -> None:
    service = _service()
    created = await service.create_source(_gemini_create_request())

    for kind in (
        MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
        MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
        MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
        MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
    ):
        if kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION:
            continue
        with pytest.raises(ModelSourceValidationError, match="immutable"):
            await service.update_source(created.id, ModelSourceUpdateRequest(kind=kind))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("api_key", "google-secret"),
        ("base_url", "https://generativelanguage.googleapis.com"),
        ("supports_chat_completions", True),
        ("supports_responses", False),
    ],
)
async def test_update_gemini_subscription_source_rejects_contract_violations(field: str, value) -> None:
    service = _service()
    created = await service.create_source(_gemini_create_request())

    with pytest.raises(ModelSourceValidationError):
        await service.update_source(created.id, ModelSourceUpdateRequest(**{field: value}))


@pytest.mark.asyncio
async def test_update_gemini_subscription_source_accepts_restaten_pinned_endpoint() -> None:
    service = _service()
    created = await service.create_source(_gemini_create_request())

    updated = await service.update_source(created.id, ModelSourceUpdateRequest(base_url=GEMINI_SOURCE_BASE_URL + "/"))

    assert updated.base_url == GEMINI_SOURCE_BASE_URL


@pytest.mark.asyncio
async def test_update_gemini_subscription_source_rejects_invalid_model_rows() -> None:
    service = _service()
    created = await service.create_source(_gemini_create_request())

    with pytest.raises(ModelSourceValidationError, match="public exact id"):
        await service.update_source(
            created.id,
            ModelSourceUpdateRequest(models=[_gemini_model_input(model="gemini-3-pro")]),
        )

    with pytest.raises(ModelSourceValidationError, match="upstream_model"):
        await service.update_source(
            created.id,
            ModelSourceUpdateRequest(models=[_gemini_model_input(raw_metadata_json="{}")]),
        )


@pytest.mark.asyncio
async def test_update_gemini_mapping_keeps_unrelated_model_metadata_and_public_id() -> None:
    """The operator retargets ``gemini/<slug>``; other metadata and the id survive."""
    service = _service()
    raw = json.dumps(
        {
            "upstream_model": "gemini-3-flash-preview",
            "supports_reasoning": True,
            "supported_reasoning_levels": ["low", "high"],
            "source_request_overrides": {"options": {"temperature": 0.2}},
        }
    )
    created = await service.create_source(_gemini_create_request(models=[_gemini_model_input(raw_metadata_json=raw)]))

    updated = await service.update_source(
        created.id,
        ModelSourceUpdateRequest(
            models=[
                _gemini_model_input(
                    raw_metadata_json=json.dumps(
                        {
                            "upstream_model": "gemini-3-flash-002",
                            "supports_reasoning": True,
                            "supported_reasoning_levels": ["low", "high"],
                            "source_request_overrides": {"options": {"temperature": 0.2}},
                        }
                    )
                )
            ],
        ),
    )

    stored = updated.models[0]
    assert stored.model == "gemini/flash-latest"
    raw_after = json.loads(stored.raw_metadata_json or "{}")
    assert raw_after["upstream_model"] == "gemini-3-flash-002"
    assert raw_after["supports_reasoning"] is True
    assert raw_after["supported_reasoning_levels"] == ["low", "high"]
    assert raw_after["source_request_overrides"] == {"options": {"temperature": 0.2}}


@pytest.mark.asyncio
async def test_update_name_only_leaves_gemini_models_untouched() -> None:
    service = _service()
    created = await service.create_source(_gemini_create_request())

    updated = await service.update_source(created.id, ModelSourceUpdateRequest(name="Gemini renamed"))

    assert updated.name == "Gemini renamed"
    assert [entry.model for entry in updated.models] == ["gemini/flash-latest"]
    assert json.loads(updated.models[0].raw_metadata_json or "{}") == {"upstream_model": "gemini-3-flash-preview"}


# -- catalog projections -------------------------------------------------------------------------


def _gemini_source(
    *,
    is_enabled: bool = True,
    model_enabled: bool = True,
    raw_metadata_json: str | None = None,
    model: str = "gemini/flash-latest",
    kind: str = MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
) -> ModelSource:
    return ModelSource(
        id="src_gemini",
        name="Gemini subscription",
        kind=kind,
        base_url=GEMINI_SOURCE_BASE_URL,
        is_enabled=is_enabled,
        supports_chat_completions=False,
        supports_responses=True,
        models=[
            ModelSourceModel(
                model=model,
                display_name="Gemini Flash",
                supports_streaming=True,
                raw_metadata_json=(
                    raw_metadata_json
                    if raw_metadata_json is not None
                    else '{"upstream_model": "gemini-3-flash-preview"}'
                ),
                is_enabled=model_enabled,
            )
        ],
    )


def test_gemini_source_models_to_upstream_models_maps_public_ids() -> None:
    models = gemini_source_models_to_upstream_models([_gemini_source()])

    assert len(models) == 1
    model = models[0]
    assert model.slug == "gemini/flash-latest"
    assert model.source_kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert model.source_id == "src_gemini"
    assert model.raw["upstream_model"] == "gemini-3-flash-preview"
    assert model.raw["supports_streaming"] is True


def test_gemini_source_models_to_upstream_models_strips_request_overrides() -> None:
    source = _gemini_source(
        raw_metadata_json=json.dumps(
            {
                "upstream_model": "gemini-3-flash-preview",
                "source_request_overrides": {"options": {"temperature": 0.2}},
            }
        )
    )

    models = gemini_source_models_to_upstream_models([source])

    assert len(models) == 1
    assert "source_request_overrides" not in models[0].raw
    assert models[0].raw["upstream_model"] == "gemini-3-flash-preview"


def test_gemini_source_models_to_upstream_models_skips_disabled() -> None:
    disabled_source = _gemini_source(is_enabled=False)
    source_with_disabled_model = _gemini_source(model_enabled=False)

    assert gemini_source_models_to_upstream_models([disabled_source]) == []
    assert gemini_source_models_to_upstream_models([source_with_disabled_model]) == []


@pytest.mark.parametrize(
    "kind",
    [
        MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
        MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
        MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    ],
)
def test_other_kind_catalog_projections_exclude_gemini_rows(kind: str) -> None:
    """A mislabeled row of another kind never reaches the Gemini projection."""
    assert gemini_source_models_to_upstream_models([_gemini_source(kind=kind)]) == []


def test_openai_and_gemini_projections_stay_isolated() -> None:
    assert source_models_to_upstream_models([_gemini_source()]) == []


def test_gemini_source_upstream_model_id_maps_the_public_id() -> None:
    assert gemini_source_upstream_model_id(_gemini_source(), "gemini/flash-latest") == "gemini-3-flash-preview"


def test_gemini_source_upstream_model_id_fails_closed_without_mapping() -> None:
    unmapped = _gemini_source(raw_metadata_json="{}")
    blank = _gemini_source(raw_metadata_json='{"upstream_model": "  "}')
    non_string = _gemini_source(raw_metadata_json='{"upstream_model": 4}')
    disabled_model = _gemini_source(model_enabled=False)

    assert gemini_source_upstream_model_id(unmapped, "gemini/flash-latest") is None
    assert gemini_source_upstream_model_id(blank, "gemini/flash-latest") is None
    assert gemini_source_upstream_model_id(non_string, "gemini/flash-latest") is None
    assert gemini_source_upstream_model_id(disabled_model, "gemini/flash-latest") is None
    assert gemini_source_upstream_model_id(_gemini_source(), "gemini/pro-latest") is None


# -- reserved id space helpers -------------------------------------------------------------------


def test_gemini_owned_model_candidates_keeps_only_gemini_prefixed_ids() -> None:
    assert gemini_owned_model_candidates("gemini/flash-latest") == ["gemini/flash-latest"]
    assert gemini_owned_model_candidates("gpt-5.6", raw_model="gemini/pro-latest") == ["gemini/pro-latest"]
    assert gemini_owned_model_candidates("gemini/a", raw_model="gemini/b") == ["gemini/b", "gemini/a"]
    assert gemini_owned_model_candidates("gemini-pro", raw_model="cursor/flash") == []
    assert gemini_owned_model_candidates(None) == []
    assert gemini_owned_model_candidates(None, raw_model=None) == []
