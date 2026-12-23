from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock

import pytest

import app.modules.model_sources.grok_onboarding as onboarding
from app.modules.model_sources.grok_onboarding import GrokStartupReconciler

pytestmark = pytest.mark.unit


class _Leader:
    async def run_if_leader(self, fn: Callable[[], Awaitable[object]]) -> object:
        return await fn()


@pytest.mark.asyncio
async def test_startup_reconciler_has_one_owned_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    reconcile = AsyncMock(return_value={"configured": 1})
    monkeypatch.setattr(onboarding, "reconcile_stored_grok_accounts", reconcile)
    monkeypatch.setattr(onboarding, "_get_leader_election", lambda: _Leader())
    reconciler = GrokStartupReconciler()

    await reconciler.start()
    task = reconciler._task
    await reconciler.start()
    assert reconciler._task is task
    assert task is not None
    await task
    await reconciler.stop()

    reconcile.assert_awaited_once_with()
    assert reconciler._task is None


@pytest.mark.asyncio
async def test_startup_reconciler_does_not_fail_listener_on_discovery_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reconcile = AsyncMock(side_effect=RuntimeError("private detail"))
    monkeypatch.setattr(onboarding, "reconcile_stored_grok_accounts", reconcile)
    monkeypatch.setattr(onboarding, "_get_leader_election", lambda: _Leader())
    reconciler = GrokStartupReconciler()

    await reconciler.start()
    assert reconciler._task is not None
    await reconciler._task
    await reconciler.stop()

    reconcile.assert_awaited_once_with()
