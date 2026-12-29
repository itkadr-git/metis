from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from app.db.models import ModelSourceModel
from app.modules.model_sources.gemini_vision import GeminiVisionIndex, GeminiVisionKey
from tests.simulation.virtual_time import VirtualClock
from tests.unit.test_gemini_tools import _SCOPE

pytestmark = pytest.mark.unit


def _key(scope=_SCOPE):
    row = ModelSourceModel(id=2, updated_at=datetime(2026, 12, 21))
    return GeminiVisionKey.for_mapping(scope, row, datetime(2026, 12, 22))


def test_verification_follows_grant_key_mapping_and_observation_across_sessions():
    key = _key()
    index = GeminiVisionIndex()
    attempt = index.begin(key)
    assert attempt is not None and index.verified(key) is None
    assert index.confirm(attempt) and not index.confirm(attempt)
    assert index.verified(_key(replace(_SCOPE, session_id="second"))) is not None
    for other in (
        replace(key, catalog_at=datetime(2026, 12, 23)),
        replace(key, mapping_id=3),
        replace(key, mapping_updated_at=datetime(2026, 12, 23)),
        _key(replace(_SCOPE, owner=replace(_SCOPE.owner, generation=b"new"))),
        _key(replace(_SCOPE, owner=replace(_SCOPE.owner, provider_project_id="second-project"))),
        _key(replace(_SCOPE, owner=replace(_SCOPE.owner, account_key="other"))),
        _key(replace(_SCOPE, api_key_id="second")),
        _key(replace(_SCOPE, access_scope=b"narrower")),
        _key(replace(_SCOPE, source_id="other")),
        _key(replace(_SCOPE, public_model="gemini/second")),
        _key(replace(_SCOPE, upstream_model="native-2")),
    ):
        assert index.verified(other) is None


def test_expiry_eviction_duplicate_and_stale_completion():
    clock = VirtualClock()
    index = GeminiVisionIndex(clock=clock, ttl_seconds=10, capacity=1)
    key = _key()
    first = index.begin(key)
    assert first is not None and index.begin(key) is None
    second = index.begin(replace(key, mapping_id=4))
    assert second is not None and not index.confirm(first)
    attempt = index.begin(key)
    assert attempt is not None and not index.confirm(second)
    index.discard(first)
    assert index.confirm(attempt)
    assert index.verified(key) is not None
    clock.advance(10)
    assert index.verified(key) is None
    stale = index.begin(key)
    clock.advance(10)
    assert stale is not None and not index.confirm(stale)
    current = index.begin(key)
    assert current is not None and index.confirm(current)
    check = index.begin(key)
    assert check is not None and index.verified(key) is None
    index.discard(check)
    assert index.current(key) is None


@pytest.mark.parametrize("ttl", [0, -1, float("nan"), float("inf")])
def test_bounds(ttl):
    with pytest.raises(ValueError):
        GeminiVisionIndex(ttl_seconds=ttl)
    with pytest.raises(ValueError):
        GeminiVisionIndex(capacity=0)
