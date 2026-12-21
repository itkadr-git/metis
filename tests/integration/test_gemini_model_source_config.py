"""Dashboard API and ownership contract for the ``gemini_subscription`` kind.

Covers the real create/update/list surface of ``/api/model-sources`` for a
valid Gemini subscription source, the fail-closed rejections, the
repository's shared Responses query and its dedicated ownership probe, the
enabled/disabled/unassigned ownership semantics, kind isolation against the
existing Cursor, Grok and OpenAI-compatible kinds, and the catalog
projection built from persisted rows.
"""

from __future__ import annotations

import json

import pytest

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)
from app.db.session import SessionLocal
from app.modules.model_sources.catalog import gemini_source_models_to_upstream_models
from app.modules.model_sources.repository import ModelSourcesRepository
from app.modules.model_sources.selection import find_gemini_subscription_claim, gemini_model_is_claimed

pytestmark = pytest.mark.integration

GEMINI_SOURCE_BASE_URL = "https://cloudcode-pa.googleapis.com"
GEMINI_MODEL = "gemini/flash-latest"
GEMINI_UPSTREAM_MODEL = "gemini-3-flash-preview"


def _gemini_model(
    model: str = GEMINI_MODEL,
    upstream_model: str | None = GEMINI_UPSTREAM_MODEL,
) -> dict[str, object]:
    entry: dict[str, object] = {
        "model": model,
        "displayName": "Gemini Flash",
        "supportsStreaming": True,
    }
    if upstream_model is not None:
        entry["rawMetadataJson"] = json.dumps({"upstream_model": upstream_model})
    return entry


def _gemini_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": "Gemini subscription",
        "kind": MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
        "baseUrl": GEMINI_SOURCE_BASE_URL,
        "supportsResponses": True,
        "models": [_gemini_model()],
    }
    payload.update(overrides)
    return payload


async def _create_gemini_source(async_client, **overrides: object) -> dict:
    response = await async_client.post("/api/model-sources/", json=_gemini_payload(**overrides))
    assert response.status_code == 200, response.text
    return response.json()


def _assert_rejected(response) -> None:
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_model_source_payload"


# -- dashboard API contract ----------------------------------------------------------------------


async def test_create_gemini_subscription_source_via_api(async_client) -> None:
    created = await _create_gemini_source(async_client)

    assert created["kind"] == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert created["baseUrl"] == GEMINI_SOURCE_BASE_URL
    assert created["supportsResponses"] is True
    assert created["supportsChatCompletions"] is False
    assert created["supportsAudioTranscriptions"] is False
    assert created["supportsEmbeddings"] is False
    assert created["supportsDecisions"] is False
    assert created["supportsSystemone"] is False
    assert "apiKey" not in created
    assert len(created["models"]) == 1
    model = created["models"][0]
    assert model["model"] == GEMINI_MODEL
    assert json.loads(model["rawMetadataJson"]) == {"upstream_model": GEMINI_UPSTREAM_MODEL}


async def test_list_sources_reports_gemini_subscription_kind(async_client) -> None:
    created = await _create_gemini_source(async_client)

    response = await async_client.get("/api/model-sources/")

    assert response.status_code == 200
    sources = {source["id"]: source for source in response.json()["sources"]}
    assert sources[created["id"]]["kind"] == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert sources[created["id"]]["baseUrl"] == GEMINI_SOURCE_BASE_URL
    assert sources[created["id"]]["models"][0]["model"] == GEMINI_MODEL


async def test_update_gemini_subscription_source_models_via_api(async_client) -> None:
    created = await _create_gemini_source(async_client)

    response = await async_client.patch(
        f"/api/model-sources/{created['id']}",
        json={
            "models": [
                _gemini_model(),
                _gemini_model(model="gemini/pro-latest", upstream_model="gemini-3-pro-preview"),
            ],
        },
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    # The source-model rows are bulk-replaced without a stable order; the
    # API has never promised one, so assert the set.
    assert {model["model"] for model in updated["models"]} == {GEMINI_MODEL, "gemini/pro-latest"}
    assert updated["kind"] == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION


async def test_update_gemini_mapping_keeps_unrelated_metadata_and_public_id(async_client) -> None:
    """Retargeting the upstream model keeps the public id and other metadata."""
    raw = json.dumps(
        {
            "upstream_model": GEMINI_UPSTREAM_MODEL,
            "supports_reasoning": True,
            "supported_reasoning_levels": ["low", "high"],
        }
    )
    created = await _create_gemini_source(
        async_client,
        models=[
            {
                "model": GEMINI_MODEL,
                "displayName": "Gemini Flash",
                "supportsStreaming": True,
                "rawMetadataJson": raw,
            }
        ],
    )

    response = await async_client.patch(
        f"/api/model-sources/{created['id']}",
        json={
            "models": [
                {
                    "model": GEMINI_MODEL,
                    "displayName": "Gemini Flash",
                    "supportsStreaming": True,
                    "rawMetadataJson": json.dumps(
                        {
                            "upstream_model": "gemini-3-flash-002",
                            "supports_reasoning": True,
                            "supported_reasoning_levels": ["low", "high"],
                        }
                    ),
                }
            ],
        },
    )

    assert response.status_code == 200, response.text
    model = response.json()["models"][0]
    assert model["model"] == GEMINI_MODEL
    raw_after = json.loads(model["rawMetadataJson"])
    assert raw_after["upstream_model"] == "gemini-3-flash-002"
    assert raw_after["supports_reasoning"] is True
    assert raw_after["supported_reasoning_levels"] == ["low", "high"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", MODEL_SOURCE_KIND_OPENAI_COMPATIBLE),
        ("kind", MODEL_SOURCE_KIND_GROK_SUBSCRIPTION),
        ("kind", MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION),
        ("apiKey", "google-secret"),
        ("baseUrl", "https://generativelanguage.googleapis.com"),
        ("supportsChatCompletions", True),
        ("supportsResponses", False),
        ("models", [_gemini_model(model="gemini-3-pro")]),
        ("models", [_gemini_model(upstream_model=None)]),
        ("models", [_gemini_model(upstream_model="   ")]),
    ],
)
async def test_update_gemini_subscription_source_rejects_contract_violations(
    async_client,
    field: str,
    value: object,
) -> None:
    created = await _create_gemini_source(async_client)

    response = await async_client.patch(f"/api/model-sources/{created['id']}", json={field: value})

    _assert_rejected(response)


async def test_update_gemini_subscription_source_accepts_restaten_pinned_endpoint(async_client) -> None:
    created = await _create_gemini_source(async_client)

    response = await async_client.patch(
        f"/api/model-sources/{created['id']}",
        json={"baseUrl": GEMINI_SOURCE_BASE_URL},
    )

    assert response.status_code == 200, response.text
    assert response.json()["baseUrl"] == GEMINI_SOURCE_BASE_URL


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "vertex_ai"),
        ("baseUrl", "https://generativelanguage.googleapis.com"),
        ("apiKey", "google-secret"),
        ("supportsEmbeddings", True),
        ("supportsResponses", False),
        ("models", [_gemini_model(model="gemini-3-pro")]),
        ("models", [_gemini_model(upstream_model=None)]),
        ("models", [_gemini_model(model="cursor/flash-latest")]),
    ],
)
async def test_create_gemini_subscription_rejects_invalid_payloads(
    async_client,
    field: str,
    value: object,
) -> None:
    response = await async_client.post("/api/model-sources/", json=_gemini_payload(**{field: value}))

    _assert_rejected(response)


async def test_create_gemini_subscription_rejects_invalid_raw_metadata(async_client) -> None:
    response = await async_client.post(
        "/api/model-sources/",
        json=_gemini_payload(
            models=[{**_gemini_model(), "rawMetadataJson": "not-json"}],
        ),
    )

    _assert_rejected(response)


async def test_openai_compatible_default_kind_regression_via_api(async_client) -> None:
    payload = {
        "name": "Local vLLM",
        "baseUrl": "http://127.0.0.1:8000/v1",
        "apiKey": "local-secret",
        "supportsChatCompletions": True,
        "models": [
            {
                "model": "local-coder",
                "displayName": "Local Coder",
                "supportsStreaming": True,
            }
        ],
    }

    response = await async_client.post("/api/model-sources/", json=payload)

    assert response.status_code == 200, response.text
    created = response.json()
    assert created["kind"] == MODEL_SOURCE_KIND_OPENAI_COMPATIBLE


# -- repository: shared Responses query ----------------------------------------------------------


async def test_find_responses_source_serves_the_gemini_kind(async_client) -> None:
    await _create_gemini_source(async_client)

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        source = await repo.find_responses_source_for_model(GEMINI_MODEL)
        streaming = await repo.find_responses_source_for_model(GEMINI_MODEL, require_streaming=True)
        unknown = await repo.find_responses_source_for_model("gemini/never-configured")

    assert source is not None
    assert source.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert streaming is not None
    assert unknown is None


async def test_find_responses_source_keeps_existing_kinds_working(async_client) -> None:
    """The shared query still resolves the OpenAI-compatible, Grok and Cursor kinds."""
    openai_model = "local-coder-regression"
    openai_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Local vLLM",
            "baseUrl": "http://127.0.0.1:8000/v1",
            "apiKey": "local-secret",
            "supportsResponses": True,
            "models": [{"model": openai_model, "supportsStreaming": True}],
        },
    )
    assert openai_response.status_code == 200, openai_response.text
    grok_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Grok subscription",
            "kind": MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
            "baseUrl": "https://cli-chat-proxy.grok.com/v1",
            "supportsResponses": True,
            "models": [
                {
                    "model": "grok/grok-code-fast-1",
                    "rawMetadataJson": json.dumps({"upstream_model": "grok-code-fast-1"}),
                }
            ],
        },
    )
    assert grok_response.status_code == 200, grok_response.text
    cursor_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Cursor subscription",
            "kind": MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
            "baseUrl": "https://api.cursor.com/v1",
            "supportsResponses": True,
            "models": [
                {
                    "model": "cursor/composer-1",
                    "rawMetadataJson": json.dumps({"upstream_model": "composer-1"}),
                }
            ],
        },
    )
    assert cursor_response.status_code == 200, cursor_response.text
    await _create_gemini_source(async_client)

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        assert (await repo.find_responses_source_for_model(openai_model)) is not None
        assert (await repo.find_responses_source_for_model("grok/grok-code-fast-1")) is not None
        assert (await repo.find_responses_source_for_model("cursor/composer-1")) is not None
        assert (await repo.find_responses_source_for_model(GEMINI_MODEL)) is not None


# -- ownership probes: enabled, disabled, unassigned ---------------------------------------------


async def test_gemini_claim_probe_ignores_enablement(async_client) -> None:
    created = await _create_gemini_source(async_client)

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        enabled_claim = await repo.find_gemini_subscription_claim_for_model(GEMINI_MODEL)
    assert enabled_claim is not None

    response = await async_client.patch(
        f"/api/model-sources/{created['id']}",
        json={"isEnabled": False},
    )
    assert response.status_code == 200, response.text

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        disabled_claim = await repo.find_gemini_subscription_claim_for_model(GEMINI_MODEL)
        routable = await repo.find_responses_source_for_model(GEMINI_MODEL)
        only_disabled = await repo.find_responses_source_for_model(GEMINI_MODEL, only_disabled=True)

    assert disabled_claim is not None
    assert disabled_claim.id == created["id"]
    assert routable is None
    assert only_disabled is not None


async def test_gemini_claim_probe_ignores_api_key_assignment(async_client) -> None:
    created = await _create_gemini_source(async_client)

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        unassigned = await repo.find_responses_source_for_model(GEMINI_MODEL, allowed_source_ids={"src_unrelated"})
        assigned = await repo.find_responses_source_for_model(GEMINI_MODEL, allowed_source_ids={created["id"]})
        empty_scope = await repo.find_responses_source_for_model(GEMINI_MODEL, allowed_source_ids=set())

    assert unassigned is None
    assert assigned is not None
    assert empty_scope is None


async def test_gemini_claim_helpers_bridge_the_session_boundary(async_client) -> None:
    await _create_gemini_source(async_client)

    claim = await find_gemini_subscription_claim(GEMINI_MODEL)
    assert claim is not None
    assert claim.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert [model.model for model in claim.models] == [GEMINI_MODEL]
    assert await gemini_model_is_claimed(GEMINI_MODEL) is True
    assert await gemini_model_is_claimed("gemini/never-configured") is False


# -- kind isolation ------------------------------------------------------------------------------


async def test_gemini_claim_is_isolated_from_other_kinds(async_client) -> None:
    """The probe answers only for rows of the ``gemini_subscription`` kind."""
    openai_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Local vLLM",
            "baseUrl": "http://127.0.0.1:8000/v1",
            "apiKey": "local-secret",
            "models": [{"model": GEMINI_MODEL, "supportsStreaming": True}],
        },
    )
    assert openai_response.status_code == 200, openai_response.text
    cursor_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Cursor subscription",
            "kind": MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
            "baseUrl": "https://api.cursor.com/v1",
            "supportsResponses": True,
            "models": [
                {
                    "model": "cursor/flash-latest",
                    "rawMetadataJson": json.dumps({"upstream_model": "gemini-3-flash-preview"}),
                }
            ],
        },
    )
    assert cursor_response.status_code == 200, cursor_response.text
    grok_response = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "Grok subscription",
            "kind": MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
            "baseUrl": "https://cli-chat-proxy.grok.com/v1",
            "supportsResponses": True,
            "models": [
                {
                    "model": "grok/flash-latest",
                    "rawMetadataJson": json.dumps({"upstream_model": GEMINI_UPSTREAM_MODEL}),
                }
            ],
        },
    )
    assert grok_response.status_code == 200, grok_response.text

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        # No ``gemini_subscription`` row exists yet: the Gemini probe answers
        # None even though an OpenAI-compatible source serves the same id.
        assert await repo.find_gemini_subscription_claim_for_model(GEMINI_MODEL) is None
        assert await repo.find_cursor_subscription_claim_for_model(GEMINI_MODEL) is None
        assert await repo.find_grok_subscription_claim_for_model(GEMINI_MODEL) is None
        assert await gemini_model_is_claimed(GEMINI_MODEL) is False

    await _create_gemini_source(async_client)

    async with SessionLocal() as session:
        repo = ModelSourcesRepository(session)
        claim = await repo.find_gemini_subscription_claim_for_model(GEMINI_MODEL)
        assert claim is not None
        assert claim.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
        # The other kinds' probes stay untouched by the new kind's rows.
        assert await repo.find_cursor_subscription_claim_for_model(GEMINI_MODEL) is None
        assert await repo.find_grok_subscription_claim_for_model(GEMINI_MODEL) is None
        assert await repo.find_gemini_subscription_claim_for_model("cursor/flash-latest") is None
        assert await repo.find_gemini_subscription_claim_for_model("grok/flash-latest") is None


# -- catalog projection from persisted rows ------------------------------------------------------


async def test_gemini_catalog_projection_from_enabled_sources(async_client) -> None:
    await _create_gemini_source(async_client)
    disabled = await _create_gemini_source(
        async_client,
        name="Gemini disabled",
        models=[_gemini_model(model="gemini/pro-latest", upstream_model="gemini-3-pro-preview")],
    )
    response = await async_client.patch(
        f"/api/model-sources/{disabled['id']}",
        json={"isEnabled": False},
    )
    assert response.status_code == 200, response.text

    async with SessionLocal() as session:
        sources = await ModelSourcesRepository(session).list_enabled_sources()
        for source in sources:
            session.expunge(source)

    models = gemini_source_models_to_upstream_models(sources)

    assert [model.slug for model in models] == [GEMINI_MODEL]
    assert models[0].source_kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION
    assert models[0].raw["upstream_model"] == GEMINI_UPSTREAM_MODEL
