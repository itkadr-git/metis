from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import cast

import pytest

from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)
from app.db.models import ModelSource
from app.modules.model_sources.catalog import source_models_to_upstream_models
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.model_sources.schemas import ModelSourceCreateRequest, ModelSourceModelInput, ModelSourceUpdateRequest
from app.modules.model_sources.service import ModelSourcesService, ModelSourceValidationError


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


@pytest.mark.asyncio
async def test_create_source_validates_absolute_http_url() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="absolute HTTP"):
        await service.create_source(
            ModelSourceCreateRequest(
                name="Local",
                base_url="localhost:8000/v1",
                models=[ModelSourceModelInput(model="local-coder")],
            )
        )


@pytest.mark.asyncio
async def test_create_source_rejects_duplicate_models() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="Duplicate"):
        await service.create_source(
            ModelSourceCreateRequest(
                name="Local",
                base_url="http://localhost:8000/v1",
                models=[
                    ModelSourceModelInput(model="local-coder"),
                    ModelSourceModelInput(model="local-coder"),
                ],
            )
        )


@pytest.mark.asyncio
async def test_create_source_encrypts_api_key_without_account_row() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    created = await service.create_source(
        ModelSourceCreateRequest(
            name="Local",
            base_url="http://localhost:8000/v1/",
            api_key="secret",
            models=[ModelSourceModelInput(model="local-coder")],
        )
    )

    assert repo.created is not None
    assert repo.created.api_key_encrypted == b"encrypted:secret"
    assert repo.created.base_url == "http://localhost:8000/v1"
    assert repo.created.supports_audio_transcriptions is False
    assert repo.created.models[0].model == "local-coder"
    assert created.id.startswith("src_")


@pytest.mark.asyncio
async def test_create_source_persists_audio_transcription_capability() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    created = await service.create_source(
        ModelSourceCreateRequest(
            name="ASR",
            base_url="http://localhost:8000/v1/",
            supports_audio_transcriptions=True,
            models=[ModelSourceModelInput(model="whisper-large-v3")],
        )
    )

    assert repo.created is not None
    assert repo.created.supports_audio_transcriptions is True
    assert created.supports_audio_transcriptions is True


@pytest.mark.asyncio
async def test_update_source_clears_nullable_fields_when_null_is_sent() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(
        ModelSourceCreateRequest(
            name="Local",
            base_url="http://localhost:8000/v1/",
            api_key="secret",
            timeout_seconds=30,
            max_concurrency=2,
            models=[ModelSourceModelInput(model="local-coder")],
        )
    )

    updated = await service.update_source(
        created.id,
        ModelSourceUpdateRequest(api_key=None, timeout_seconds=None, max_concurrency=None),
    )

    assert repo.created is not None
    assert repo.created.api_key_encrypted is None
    assert repo.created.timeout_seconds is None
    assert repo.created.max_concurrency is None
    assert updated.timeout_seconds is None
    assert updated.max_concurrency is None


def _grok_model_input(
    model: str = "grok/grok-code-fast-1",
    raw_metadata_json: str | None = '{"upstream_model": "grok-code-fast-1"}',
) -> ModelSourceModelInput:
    return ModelSourceModelInput(
        model=model,
        display_name="Grok Code Fast",
        raw_metadata_json=raw_metadata_json,
    )


def _grok_create_request(**overrides) -> ModelSourceCreateRequest:
    fields: dict = {
        "name": "Grok subscription",
        "kind": MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
        "base_url": "https://cli-chat-proxy.grok.com/v1",
        "supports_responses": True,
        "models": [_grok_model_input()],
    }
    fields.update(overrides)
    return ModelSourceCreateRequest(**fields)


@pytest.mark.asyncio
async def test_create_source_defaults_to_openai_compatible_kind() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    created = await service.create_source(
        ModelSourceCreateRequest(
            name="Local",
            base_url="http://localhost:8000/v1",
            models=[ModelSourceModelInput(model="local-coder")],
        )
    )

    assert repo.created is not None
    assert repo.created.kind == MODEL_SOURCE_KIND_OPENAI_COMPATIBLE
    assert created.kind == MODEL_SOURCE_KIND_OPENAI_COMPATIBLE


@pytest.mark.asyncio
async def test_create_grok_subscription_source_persists_kind_and_config() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    created = await service.create_source(_grok_create_request())

    assert repo.created is not None
    assert repo.created.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
    assert repo.created.base_url == "https://cli-chat-proxy.grok.com/v1"
    assert repo.created.api_key_encrypted is None
    assert repo.created.supports_responses is True
    assert repo.created.supports_chat_completions is False
    assert repo.created.supports_audio_transcriptions is False
    assert repo.created.supports_embeddings is False
    assert repo.created.supports_decisions is False
    assert repo.created.supports_systemone is False
    assert repo.created.models[0].model == "grok/grok-code-fast-1"
    assert json.loads(repo.created.models[0].raw_metadata_json or "{}") == {"upstream_model": "grok-code-fast-1"}
    assert created.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
    assert created.models[0].model == "grok/grok-code-fast-1"


@pytest.mark.asyncio
async def test_create_grok_subscription_source_normalizes_fixed_endpoint_trailing_slash() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    await service.create_source(_grok_create_request(base_url="https://cli-chat-proxy.grok.com/v1/"))

    assert repo.created is not None
    assert repo.created.base_url == "https://cli-chat-proxy.grok.com/v1"


@pytest.mark.asyncio
async def test_create_grok_subscription_rejects_unknown_kind() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="Unsupported model source kind"):
        await service.create_source(
            ModelSourceCreateRequest(
                name="Mystery",
                kind="subscription",
                base_url="http://localhost:8000/v1",
                models=[ModelSourceModelInput(model="gpt-x")],
            )
        )


@pytest.mark.asyncio
async def test_create_grok_subscription_rejects_other_base_url() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="fixed public endpoint"):
        await service.create_source(_grok_create_request(base_url="https://api.x.ai/v1"))


@pytest.mark.asyncio
async def test_create_grok_subscription_rejects_source_api_key() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="source API key"):
        await service.create_source(_grok_create_request(api_key="xai-secret"))


@pytest.mark.asyncio
async def test_create_grok_subscription_rejects_responses_disabled() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="Responses only"):
        await service.create_source(_grok_create_request(supports_responses=False))


@pytest.mark.asyncio
async def test_create_grok_subscription_omitted_capabilities_take_kind_defaults() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())

    await service.create_source(_grok_create_request())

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
async def test_create_grok_subscription_rejects_non_responses_capabilities(capability: str) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="do not support"):
        await service.create_source(_grok_create_request(**{capability: True}))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "grok-4",
        "grok/",
        "openai/grok-4",
        "grok/grok-4/extra",
        "grok/-leading",
        "grok/trailing-",
        "grok/has space",
        "GROK/grok-4",
    ],
)
async def test_create_grok_subscription_rejects_non_grok_model_ids(model: str) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError, match="public exact id"):
        await service.create_source(_grok_create_request(models=[_grok_model_input(model=model)]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_metadata_json",
    [
        None,
        "{}",
        '{"upstream_model": ""}',
        '{"upstream_model": "   "}',
        '{"upstream_model": 4}',
        '{"model": "grok-code-fast-1"}',
        "not-json",
    ],
)
async def test_create_grok_subscription_requires_upstream_model_mapping(raw_metadata_json: str | None) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())

    with pytest.raises(ModelSourceValidationError):
        await service.create_source(
            _grok_create_request(
                models=[
                    _grok_model_input(
                        raw_metadata_json=raw_metadata_json,
                    )
                ]
            )
        )


@pytest.mark.asyncio
async def test_update_grok_subscription_source_replaces_models() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(_grok_create_request())

    updated = await service.update_source(
        created.id,
        ModelSourceUpdateRequest(
            models=[
                _grok_model_input(),
                _grok_model_input(
                    model="grok/grok-4",
                    raw_metadata_json='{"upstream_model": "grok-4"}',
                ),
            ],
        ),
    )

    assert [entry.model for entry in updated.models] == ["grok/grok-code-fast-1", "grok/grok-4"]
    assert updated.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION


@pytest.mark.asyncio
async def test_update_grok_subscription_source_rejects_kind_change() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    created = await service.create_source(_grok_create_request())

    with pytest.raises(ModelSourceValidationError, match="immutable"):
        await service.update_source(
            created.id,
            ModelSourceUpdateRequest(kind=MODEL_SOURCE_KIND_OPENAI_COMPATIBLE),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("api_key", "xai-secret"),
        ("base_url", "https://api.x.ai/v1"),
        ("supports_chat_completions", True),
        ("supports_responses", False),
    ],
)
async def test_update_grok_subscription_source_rejects_contract_violations(field: str, value) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    created = await service.create_source(_grok_create_request())

    with pytest.raises(ModelSourceValidationError):
        await service.update_source(created.id, ModelSourceUpdateRequest(**{field: value}))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [MODEL_SOURCE_KIND_GROK_SUBSCRIPTION, "subscription"],
)
async def test_update_openai_source_rejects_kind_change(kind: str) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    created = await service.create_source(
        ModelSourceCreateRequest(
            name="Local",
            base_url="http://localhost:8000/v1",
            models=[ModelSourceModelInput(model="local-coder")],
        )
    )

    with pytest.raises(ModelSourceValidationError, match="immutable"):
        await service.update_source(created.id, ModelSourceUpdateRequest(kind=kind))


@pytest.mark.asyncio
async def test_update_grok_subscription_source_rejects_invalid_model_rows() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    created = await service.create_source(_grok_create_request())

    with pytest.raises(ModelSourceValidationError, match="public exact id"):
        await service.update_source(
            created.id,
            ModelSourceUpdateRequest(models=[_grok_model_input(model="grok-4")]),
        )

    with pytest.raises(ModelSourceValidationError, match="upstream_model"):
        await service.update_source(
            created.id,
            ModelSourceUpdateRequest(models=[_grok_model_input(raw_metadata_json="{}")]),
        )


def _cursor_create_request(**overrides) -> ModelSourceCreateRequest:
    fields: dict = {
        "name": "Cursor subscription",
        "kind": MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
        "base_url": "https://api2.cursor.sh",
        "supports_responses": True,
        "models": [
            ModelSourceModelInput(
                model="cursor/code",
                supports_streaming=True,
                supports_tools=True,
                raw_metadata_json='{"upstream_model":"cursor-agent"}',
            )
        ],
    }
    fields.update(overrides)
    return ModelSourceCreateRequest(**fields)


@pytest.mark.asyncio
async def test_create_cursor_subscription_source_persists_responses_only_contract() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(_cursor_create_request())
    assert repo.created is not None
    assert created.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
    assert created.supports_responses is True
    assert created.supports_chat_completions is False
    assert created.supports_audio_transcriptions is False
    assert created.supports_embeddings is False
    assert created.supports_decisions is False
    assert created.supports_systemone is False
    assert repo.created.api_key_encrypted is None
    assert created.models[0].model == "cursor/code"
    assert created.models[0].raw_metadata_json is not None
    assert json.loads(created.models[0].raw_metadata_json)["upstream_model"] == "cursor-agent"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"base_url": "https://example.invalid"},
        {"api_key": "secret"},
        {"supports_responses": False},
        {"supports_chat_completions": True},
        {"models": [ModelSourceModelInput(model="cursor/code")]},
        {"models": [ModelSourceModelInput(model="other/code", raw_metadata_json='{"upstream_model":"agent"}')]},
    ],
)
async def test_cursor_subscription_rejects_invalid_create_contract(overrides: dict) -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    with pytest.raises(ModelSourceValidationError):
        await service.create_source(_cursor_create_request(**overrides))


@pytest.mark.asyncio
async def test_cursor_subscription_update_cannot_add_credentials_or_disable_responses() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(_cursor_create_request())
    with pytest.raises(ModelSourceValidationError, match="do not store"):
        await service.update_source(created.id, ModelSourceUpdateRequest(api_key="secret"))
    with pytest.raises(ModelSourceValidationError, match="Responses only"):
        await service.update_source(created.id, ModelSourceUpdateRequest(supports_responses=False))


@pytest.mark.asyncio
async def test_openai_compatible_source_cannot_claim_cursor_namespace() -> None:
    service = ModelSourcesService(_as_repository(_FakeRepository()), encryptor=_fake_encryptor())
    with pytest.raises(ModelSourceValidationError, match="reserved public id space"):
        await service.create_source(
            ModelSourceCreateRequest(
                name="Compatible",
                base_url="http://localhost:8000/v1",
                models=[ModelSourceModelInput(model="cursor/code")],
            )
        )


@pytest.mark.asyncio
async def test_cursor_streaming_disabled_model_is_hidden_from_source_catalog() -> None:
    repo = _FakeRepository()
    service = ModelSourcesService(_as_repository(repo), encryptor=_fake_encryptor())
    created = await service.create_source(_cursor_create_request())
    assert repo.created is not None
    repo.created.models[0].supports_streaming = False
    assert source_models_to_upstream_models([repo.created]) == []
    assert created.models[0].supports_streaming is True
