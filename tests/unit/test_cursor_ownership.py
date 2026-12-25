from datetime import UTC, datetime

import pytest

from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.cursor_ownership import (
    CursorConversationScope,
    CursorOwnershipError,
    CursorOwnershipIndex,
    PendingCursorCall,
    cursor_access_scope,
)


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.value, UTC)

    def monotonic(self) -> float:
        return self.value


def _scope(name: str = "key") -> CursorConversationScope:
    owner = ServingOwner("cursor", name, datetime(2026, 1, 1, tzinfo=UTC), b"generation")
    return CursorConversationScope(
        access_hash=cursor_access_scope(
            api_key_id=name,
            assigned_source_ids={"source"},
            assigned_account_ids={"account"},
            allowed_models={"cursor/model"},
            enforced_model=None,
            source_id="source",
            public_model="cursor/model",
            upstream_model="upstream-model",
            client_session="session",
        ),
        source_id="source",
        public_model="cursor/model",
        upstream_model="upstream-model",
        owner=owner,
    )


def test_three_turns_keep_one_owner_and_conversation() -> None:
    index = CursorOwnershipIndex()
    scope = _scope()
    first = index.start(scope)
    conversation = index._items[first.handle]
    upstream = conversation.upstream_uuid
    index.finish(first)
    second = index.continue_turn(first)
    index.finish(second)
    third = index.continue_turn(second)
    assert third.generation == 3
    assert index._items[third.handle].upstream_uuid == upstream
    assert index.is_current(third)


def test_identical_text_from_two_scopes_is_isolated() -> None:
    index = CursorOwnershipIndex()
    first = index.start(_scope("first"))
    second = index.start(_scope("second"))
    assert first.handle != second.handle
    assert index._items[first.handle].upstream_uuid != index._items[second.handle].upstream_uuid
    with pytest.raises(CursorOwnershipError, match="foreign or stale"):
        index.continue_turn(type(first)(first.handle, b"wrong", first.generation))


def test_pending_result_is_one_time_and_generation_checked() -> None:
    index = CursorOwnershipIndex()
    turn = index.start(_scope())
    call = PendingCursorCall("public", "upstream", "lookup", b"args")
    index.register_calls(turn, {"public": call})
    assert index.consume_result(turn, "public") == call
    with pytest.raises(CursorOwnershipError, match="duplicated or late"):
        index.consume_result(turn, "public")
    index.finish(turn)
    next_turn = index.continue_turn(turn)
    with pytest.raises(CursorOwnershipError, match="foreign or stale"):
        index.consume_result(turn, "public")
    assert next_turn.generation == 2


def test_active_conversation_cannot_be_entered_twice() -> None:
    index = CursorOwnershipIndex()
    turn = index.start(_scope())
    with pytest.raises(CursorOwnershipError, match="already active"):
        index.continue_turn(turn)
    index.abort(turn)
    assert index.continue_turn(turn).generation == 2


def test_expired_conversation_is_rejected() -> None:
    clock = _Clock()
    index = CursorOwnershipIndex(clock=clock, ttl_seconds=1.0)
    turn = index.start(_scope())
    clock.value = 2.0
    with pytest.raises(CursorOwnershipError, match="foreign or stale"):
        index.continue_turn(turn)
    assert not index.is_current(turn)


def test_access_scope_tracks_key_and_assignment_changes() -> None:
    def scope(key: str, session: str = "session") -> bytes:
        return cursor_access_scope(
            api_key_id=key,
            assigned_source_ids={"source"},
            assigned_account_ids={"account"},
            allowed_models={"cursor/model"},
            enforced_model=None,
            source_id="source",
            public_model="cursor/model",
            upstream_model="upstream",
            client_session=session,
        )

    first = scope("key-1")
    assert first == scope("key-1")
    assert first != scope("key-2")
    assert first != scope("key-1", session="other")


def test_completed_call_cannot_be_registered_again() -> None:
    index = CursorOwnershipIndex()
    turn = index.start(_scope())
    call = PendingCursorCall("public", "upstream", "lookup", b"args")
    index.register_calls(turn, {"public": call})
    index.consume_result(turn, "public")
    with pytest.raises(CursorOwnershipError, match="pending or completed"):
        index.register_calls(turn, {"public": call})


def test_capacity_error_does_not_insert_orphan_entry() -> None:
    index = CursorOwnershipIndex(capacity=1)
    first = index.start(_scope())
    with pytest.raises(CursorOwnershipError, match="capacity"):
        index.start(_scope("second"))
    assert list(index._items) == [first.handle]
    assert index._active == {first.handle}


def test_trim_evicts_inactive_instead_of_failing_with_active_entry() -> None:
    index = CursorOwnershipIndex(capacity=2)
    first = index.start(_scope("first"))
    second = index.start(_scope("second"))
    index.finish(second)
    third = index.start(_scope("third"))
    index.finish(third)
    fourth = index.start(_scope("fourth"))
    assert fourth.handle in index._items
    assert first.handle in index._items
    assert second.handle not in index._items
    assert third.handle not in index._items
