"""Dashboard API contract for the operator-configurable ``grok_subscription`` kind.

Covers the real create/update/list surface of ``/api/model-sources`` for a
valid Grok subscription source, the fail-closed rejections (kind, endpoint,
source API key, capabilities, public ``grok/<slug>`` ids, the mandatory
``upstream_model`` mapping), the unchanged ``openai_compatible`` default, and
the routing-inactivity fact that Grok models stay out of the dashboard model
list while selection remains gated on ``openai_compatible``.
"""

from __future__ import annotations

import json

import pytest

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)

pytestmark = pytest.mark.integration

GROK_SOURCE_BASE_URL = "https://cli-chat-proxy.grok.com/v1"


def _grok_model(
    model: str = "grok/grok-code-fast-1",
    upstream_model: str | None = "grok-code-fast-1",
) -> dict[str, object]:
    entry: dict[str, object] = {
        "model": model,
        "displayName": "Grok Code Fast",
        "supportsStreaming": True,
    }
    if upstream_model is not None:
        entry["rawMetadataJson"] = json.dumps({"upstream_model": upstream_model})
    return entry


def _grok_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": "Grok subscription",
        "kind": MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
        "baseUrl": GROK_SOURCE_BASE_URL,
        "supportsResponses": True,
        "models": [_grok_model()],
    }
    payload.update(overrides)
    return payload


async def _create_grok_source(async_client, **overrides: object) -> dict:
    response = await async_client.post("/api/model-sources/", json=_grok_payload(**overrides))
    assert response.status_code == 200, response.text
    return response.json()


def _assert_rejected(response) -> None:
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_model_source_payload"


async def test_create_grok_subscription_source_via_api(async_client) -> None:
    created = await _create_grok_source(async_client)

    assert created["kind"] == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
    assert created["baseUrl"] == GROK_SOURCE_BASE_URL
    assert created["supportsResponses"] is True
    assert created["supportsChatCompletions"] is False
    assert created["supportsAudioTranscriptions"] is False
    assert created["supportsEmbeddings"] is False
    assert created["supportsDecisions"] is False
    assert created["supportsSystemone"] is False
    assert "apiKey" not in created
    assert len(created["models"]) == 1
    model = created["models"][0]
    assert model["model"] == "grok/grok-code-fast-1"
    assert json.loads(model["rawMetadataJson"]) == {"upstream_model": "grok-code-fast-1"}


async def test_list_sources_reports_grok_subscription_kind(async_client) -> None:
    created = await _create_grok_source(async_client)

    response = await async_client.get("/api/model-sources/")

    assert response.status_code == 200
    sources = {source["id"]: source for source in response.json()["sources"]}
    assert sources[created["id"]]["kind"] == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
    assert sources[created["id"]]["baseUrl"] == GROK_SOURCE_BASE_URL


async def test_update_grok_subscription_source_models_via_api(async_client) -> None:
    created = await _create_grok_source(async_client)

    response = await async_client.patch(
        f"/api/model-sources/{created['id']}",
        json={
            "models": [
                _grok_model(),
                _grok_model(model="grok/grok-4", upstream_model="grok-4"),
            ],
        },
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    # The source-model rows are bulk-replaced without a stable order; the
    # API has never promised one, so assert the set.
    assert {model["model"] for model in updated["models"]} == {"grok/grok-code-fast-1", "grok/grok-4"}
    assert updated["kind"] == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", MODEL_SOURCE_KIND_OPENAI_COMPATIBLE),
        ("kind", None),
        ("apiKey", "xai-secret"),
        ("baseUrl", "https://api.x.ai/v1"),
        ("supportsChatCompletions", True),
        ("supportsResponses", False),
        ("models", [_grok_model(model="grok-4")]),
        ("models", [_grok_model(upstream_model=None)]),
        ("models", [_grok_model(upstream_model="   ")]),
    ],
)
async def test_update_grok_subscription_source_rejects_contract_violations(
    async_client,
    field: str,
    value: object,
) -> None:
    created = await _create_grok_source(async_client)

    response = await async_client.patch(f"/api/model-sources/{created['id']}", json={field: value})

    _assert_rejected(response)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "subscription"),
        ("baseUrl", "https://api.x.ai/v1"),
        ("apiKey", "xai-secret"),
        ("supportsEmbeddings", True),
        ("supportsResponses", False),
        ("models", [_grok_model(model="grok-4")]),
        ("models", [_grok_model(upstream_model=None)]),
    ],
)
async def test_create_grok_subscription_rejects_invalid_payloads(
    async_client,
    field: str,
    value: object,
) -> None:
    response = await async_client.post("/api/model-sources/", json=_grok_payload(**{field: value}))

    _assert_rejected(response)


async def test_create_grok_subscription_rejects_invalid_raw_metadata(async_client) -> None:
    response = await async_client.post(
        "/api/model-sources/",
        json=_grok_payload(
            models=[{**_grok_model(), "rawMetadataJson": "not-json"}],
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


async def test_grok_models_stay_out_of_dashboard_model_list(async_client) -> None:
    # Routing stays unactivated: the enabled Grok source persists, but the
    # dashboard model listing (and the selection behind it) remains gated on
    # the openai_compatible kind.
    await _create_grok_source(async_client)

    response = await async_client.get("/api/models")

    assert response.status_code == 200
    model_ids = [model["id"] for model in response.json()["models"]]
    assert "grok/grok-code-fast-1" not in model_ids
