from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest

from app.core.clients.gemini_code_assist import (
    GEMINI_CODE_ASSIST_API_VERSION,
    GEMINI_CODE_ASSIST_ENDPOINT,
    GeminiCodeAssistStreamEvent,
    code_assist_stream_url,
)
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.db.session import SessionLocal
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import GEMINI_PROVIDER
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources import gemini as gemini_bridge
from app.modules.model_sources import gemini_serving
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_gemini_subscription_responses import (
    PUBLIC_MODEL,
    UPSTREAM_MODEL,
    _create_key,
    _create_source,
)

pytestmark = pytest.mark.integration


async def _seed_gemini_account() -> None:
    async with SessionLocal() as session:
        await ProviderAccountRepository(session, TokenEncryptor()).upsert(
            ProviderAccountSnapshot(
                provider=GEMINI_PROVIDER,
                account_key="gemini-review-account",
                state=ProviderAccountState.ACTIVE,
            ),
            access_token="gemini-review-access",
            refresh_token="gemini-review-refresh",
            provider_project_id="managed-review-project",
        )


@pytest.mark.asyncio
async def test_real_gemini_route_uses_the_versioned_transport_default(
    async_client: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _enable_api_key_auth(async_client)
    await _seed_gemini_account()
    source_id = await _create_source(async_client)
    key, _key_id = await _create_key(async_client, source_ids=[source_id])
    pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    monkeypatch.setattr(gemini_serving, "_pool", pool)
    calls: list[dict[str, Any]] = []

    def fake_stream(payload: dict[str, Any], **kwargs: Any) -> AsyncGenerator[GeminiCodeAssistStreamEvent, None]:
        calls.append({"payload": payload, **kwargs})

        async def events() -> AsyncGenerator[GeminiCodeAssistStreamEvent, None]:
            response: dict[str, JsonValue] = {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "review-ok"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": 5},
            }
            yield GeminiCodeAssistStreamEvent(
                payload={"response": response, "traceId": "trace-review"},
                response=response,
                usage=None,
                trace_id="trace-review",
            )

        return events()

    monkeypatch.setattr(gemini_bridge, "stream_generate_content", fake_stream)

    response = await async_client.post(
        "/v1/responses",
        json={"model": PUBLIC_MODEL, "input": "verify endpoint", "stream": True},
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 200, response.text
    assert "review-ok" in response.text
    assert len(calls) == 1
    call = calls[0]
    assert call["base_url"] is None
    assert call["allow_direct_egress"] is True
    assert call["payload"]["model"] == UPSTREAM_MODEL
    assert call["payload"]["project"] == "managed-review-project"
    assert PUBLIC_MODEL not in str(call["payload"])
    assert code_assist_stream_url(call["base_url"]) == (
        f"{GEMINI_CODE_ASSIST_ENDPOINT}/{GEMINI_CODE_ASSIST_API_VERSION}:streamGenerateContent?alt=sse"
    )


@pytest.mark.asyncio
async def test_unknown_gemini_compact_is_not_sent_to_chatgpt(async_client: Any) -> None:
    await _enable_api_key_auth(async_client)
    key, _key_id = await _create_key(async_client, source_ids=None)

    response = await async_client.post(
        "/v1/responses/compact",
        json={"model": "gemini/unknown", "input": []},
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "model_not_found"


@pytest.mark.asyncio
async def test_unassigned_gemini_compact_is_not_sent_to_chatgpt(async_client: Any) -> None:
    await _enable_api_key_auth(async_client)
    await _create_source(async_client)
    other = await async_client.post(
        "/api/model-sources/",
        json={
            "name": "other",
            "baseUrl": "https://source.invalid/v1",
            "supportsResponses": True,
            "models": [{"model": "other-model"}],
        },
    )
    assert other.status_code == 200, other.text
    key, _key_id = await _create_key(async_client, source_ids=[other.json()["id"]])

    response = await async_client.post(
        "/v1/responses/compact",
        json={"model": PUBLIC_MODEL, "input": []},
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "model_source_not_assigned"


@pytest.mark.asyncio
async def test_assigned_gemini_compact_is_refused_before_serving(async_client: Any) -> None:
    await _enable_api_key_auth(async_client)
    source_id = await _create_source(async_client)
    key, _key_id = await _create_key(async_client, source_ids=[source_id])

    response = await async_client.post(
        "/v1/responses/compact",
        json={"model": PUBLIC_MODEL, "input": []},
        headers={"authorization": f"Bearer {key}"},
    )

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "compaction_unsupported"
