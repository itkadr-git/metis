from __future__ import annotations

import pytest

from app.modules.proxy.thread_anchors import ThreadAnchorIndex, ThreadWindow, build_thread_window
from tests.unit.test_account_provider_serving import _FakeClock

pytestmark = pytest.mark.unit


def _window(*items: int) -> ThreadWindow:
    window = build_thread_window([str(item) for item in items], domain=b"test-history")
    assert window is not None
    return window


def test_history_publication_expires_even_while_an_answer_is_in_flight() -> None:
    clock = _FakeClock()
    index = ThreadAnchorIndex(clock=clock)
    original = index.stage_unique(_window(1, 2, 3, 4), ttl_seconds=30)
    assert not original.matched and original.commit()
    clock.advance(29)
    next_turn = index.stage_unique(_window(1, 2, 3, 4, 5), ttl_seconds=30)
    assert next_turn.matched and next_turn.key == original.key
    clock.advance(1)
    assert not next_turn.commit()
    assert not index.stage_unique(_window(1, 2, 3, 4, 5), ttl_seconds=30).matched


def test_pending_history_does_not_resurrect_an_evicted_binding() -> None:
    index = ThreadAnchorIndex(max_anchors=1)
    root = _window(1, 2, 3, 4)
    index.register("first", root)
    pending = index.stage_unique(_window(1, 2, 3, 4, 5), ttl_seconds=30)
    index.register("second", _window(6, 7, 8, 9))
    assert not pending.commit()
    assert index.lookup(root, ttl_seconds=30) is None
    assert len(index) == 1


def test_short_overlap_and_an_identical_replay_have_distinct_rules() -> None:
    index = ThreadAnchorIndex()
    root = _window(1, 2, 3)
    index.register("first", root)
    assert index.stage_unique(root, ttl_seconds=30).key == "first"
    assert not index.stage_unique(_window(1, 2, 3, 4), ttl_seconds=30).matched
    assert not index.stage_unique(_window(2, 3, 4, 5), ttl_seconds=30).matched


def test_one_candidate_limit_cannot_hide_ambiguity_from_a_staged_lookup() -> None:
    index = ThreadAnchorIndex(max_candidates_per_digest=1)
    index.register("first", _window(1, 2, 3, 4, 5))
    index.register("second", _window(6, 2, 3, 4, 5))
    overlap = _window(2, 3, 4, 5, 7)
    assert index.lookup(overlap, ttl_seconds=30) == "second"
    assert not index.stage_unique(overlap, ttl_seconds=30).matched


def test_successful_parallel_misses_do_not_create_duplicate_identical_anchors() -> None:
    index = ThreadAnchorIndex()
    root = _window(1, 2, 3, 4)
    one = index.stage_unique(root, ttl_seconds=30)
    two = index.stage_unique(root, ttl_seconds=30)
    assert not one.matched and not two.matched and one.key != two.key
    assert two.commit() and not one.commit()
    assert index.stage_unique(_window(1, 2, 3, 4, 5), ttl_seconds=30).key == two.key
    assert len(index) == 1
