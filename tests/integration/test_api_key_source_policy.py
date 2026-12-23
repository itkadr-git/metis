from __future__ import annotations

import asyncio
from typing import Any

import pytest
from httpx import AsyncClient

from tests.integration.model_source_helpers import _create_model_source, _enable_api_key_auth

pytestmark = pytest.mark.integration


async def _source(client: AsyncClient, name: str) -> str:
    return await _create_model_source(client, name=name, model=name, base_url="http://127.0.0.1:9/v1")


async def _key(client: AsyncClient, sources: list[str], **settings: Any) -> dict[str, Any]:
    response = await client.post("/api/api-keys/", json={"name": "reviewed", "assignedSourceIds": sources, **settings})
    assert response.status_code == 200
    return response.json()


def _policy(key: dict[str, Any]) -> dict[str, Any]:
    return {
        field: key[field]
        for field in ("sourceAssignmentScopeEnabled", "assignedSourceIds", "allowedModels", "enforcedModel", "isActive")
    }


async def _read_key(client: AsyncClient, key_id: str) -> dict[str, Any]:
    response = await client.get("/api/api-keys/")
    assert response.status_code == 200
    return next(row for row in response.json() if row["id"] == key_id)


@pytest.mark.asyncio
async def test_stale_assignment_patch_is_rejected_atomically(async_client: AsyncClient):
    first = await _source(async_client, "first")
    second = await _source(async_client, "second")
    key = await _key(async_client, [first], allowedModels=["first", "second"])
    path = f"/api/api-keys/{key['id']}"
    current = await async_client.patch(path, json={"assignedSourceIds": [second]})
    assert current.status_code == 200
    stale = await async_client.patch(
        path,
        json={
            "name": "stale",
            "assignedSourceIds": [first, second],
            "expectedSourcePolicy": _policy(key),
            "allowedModels": None,
            "isActive": False,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "source_policy_changed"
    assert key["key"] not in stale.text
    saved = await _read_key(async_client, key["id"])
    assert saved["name"] == "reviewed"
    assert _policy(saved) == _policy(current.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"isActive": False}, {"allowedModels": ["first"]}, {"enforcedModel": "first"}])
async def test_change_to_key_policy_invalidates_assignment_preview(async_client: AsyncClient, change: dict[str, Any]):
    first = await _source(async_client, "first")
    key = await _key(async_client, [])
    path = f"/api/api-keys/{key['id']}"
    current = await async_client.patch(path, json=change)
    assert current.status_code == 200
    response = await async_client.patch(path, json={"assignedSourceIds": [first], "expectedSourcePolicy": _policy(key)})
    assert response.status_code == 409 and response.json()["error"]["code"] == "source_policy_changed"
    assert _policy(await _read_key(async_client, key["id"])) == _policy(current.json())


@pytest.mark.asyncio
async def test_deleted_last_source_differs_from_unrestricted_and_requires_fresh_review(async_client: AsyncClient):
    first = await _source(async_client, "first")
    second = await _source(async_client, "second")
    key = await _key(async_client, [first])
    path = f"/api/api-keys/{key['id']}"
    assert (await async_client.delete(f"/api/model-sources/{first}")).status_code == 204
    stale = await async_client.patch(
        path, json={"assignedSourceIds": [first, second], "expectedSourcePolicy": _policy(key)}
    )
    assert stale.status_code == 409
    denied = await _read_key(async_client, key["id"])
    assert denied["sourceAssignmentScopeEnabled"] and denied["assignedSourceIds"] == []
    wrong = {**_policy(denied), "sourceAssignmentScopeEnabled": False}
    response = await async_client.patch(path, json={"assignedSourceIds": [second], "expectedSourcePolicy": wrong})
    assert response.status_code == 409
    assert _policy(await _read_key(async_client, key["id"])) == _policy(denied)
    cleared = await async_client.patch(path, json={"assignedSourceIds": [], "expectedSourcePolicy": _policy(denied)})
    assert cleared.status_code == 200 and not cleared.json()["sourceAssignmentScopeEnabled"]


@pytest.mark.asyncio
async def test_concurrent_assignment_edits_have_one_winner(async_client: AsyncClient):
    first = await _source(async_client, "first")
    second = await _source(async_client, "second")
    third = await _source(async_client, "third")
    key = await _key(async_client, [first])
    path = f"/api/api-keys/{key['id']}"
    results = await asyncio.gather(
        *(
            async_client.patch(path, json={"assignedSourceIds": [first, extra], "expectedSourcePolicy": _policy(key)})
            for extra in (second, third)
        )
    )
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    saved = await _read_key(async_client, key["id"])
    assert set(saved["assignedSourceIds"]) == set(winner["assignedSourceIds"])
    assert first in saved["assignedSourceIds"] and len(saved["assignedSourceIds"]) == 2


@pytest.mark.asyncio
async def test_source_only_edit_preserves_policy_and_invalidates_warm_cache(async_client: AsyncClient):
    await _enable_api_key_auth(async_client)
    first = await _source(async_client, "first")
    second = await _source(async_client, "second")
    third = await _source(async_client, "third")
    key = await _key(async_client, [first, second], allowedModels=["first", "third"], weeklyTokenLimit=100000)
    path = f"/api/api-keys/{key['id']}"
    headers = {"Authorization": f"Bearer {key['key']}"}
    assert (await async_client.get("/v1/models/third", headers=headers)).status_code == 404
    expected = {**_policy(key), "assignedSourceIds": [second, first], "allowedModels": ["third", "first"]}
    response = await async_client.patch(
        path, json={"assignedSourceIds": [first, second, third], "expectedSourcePolicy": expected}
    )
    assert response.status_code == 200
    saved = response.json()
    assert set(saved["assignedSourceIds"]) == {first, second, third}
    assert saved["allowedModels"] == key["allowedModels"] and saved["limits"] == key["limits"]
    assert (await async_client.get("/v1/models/third", headers=headers)).status_code == 200
    assert (await async_client.get("/v1/models/second", headers=headers)).status_code == 404
    assert (await async_client.patch(path, json={"name": "rename"})).status_code == 200
    assert (
        await async_client.patch(
            path, json={"assignedSourceIds": [first, second], "expectedSourcePolicy": _policy(saved)}
        )
    ).status_code == 200
    assert (await async_client.get("/v1/models/third", headers=headers)).status_code == 404
    assert (await _read_key(async_client, key["id"]))["name"] == "rename"


@pytest.mark.asyncio
async def test_invalid_assignment_preview_cannot_clear_restrictions(async_client: AsyncClient):
    first = await _source(async_client, "first")
    key = await _key(async_client, [first])
    path = f"/api/api-keys/{key['id']}"
    expected = _policy(key)
    for payload in (
        {"expectedSourcePolicy": expected},
        {"assignedSourceIds": None, "expectedSourcePolicy": expected},
        {"assignedSourceIds": ["  "], "expectedSourcePolicy": expected},
        {"assignedSourceIds": [], "expectedSourcePolicy": {}},
        {"assignedSourceIds": [], "expectedSourcePolicy": None},
        {"assignedSourceIds": [], "expectedSourcePolicy": {**expected, "isActive": "true"}},
    ):
        response = await async_client.patch(path, json=payload)
        assert response.status_code == 422
    assert _policy(await _read_key(async_client, key["id"])) == expected
