from dataclasses import dataclass, field
from datetime import timedelta
from typing import Final

from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.db.models import ModelSource

GROK_MANAGED_SOURCE_ID: Final = "src_grok_subscription"
GROK_RENEWAL_RETRY_DELAY: Final = timedelta(minutes=5)
GROK_CACHE_FIELDS: Final = frozenset({"prompt_cache_key", "promptCacheKey"})
GROK_PROTECTED_FIELDS: Final = GROK_CACHE_FIELDS | frozenset(
    {
        "client_metadata",
        "input",
        "instructions",
        "messages",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "conversation",
        "previous_response_id",
    }
)


@dataclass(frozen=True, slots=True)
class GrokSession:
    """Independent provider cache and worker-local lookup identities."""

    cache_key: str = field(repr=False)
    routing_key: bytes = field(repr=False)
    preference_age_seconds: int | None


def validate_grok_function_history(items: JsonValue) -> None:
    """Match results within this stateless input without reordering parallel calls."""
    if not isinstance(items, list):
        return
    seen: set[str] = set()
    pending: dict[str, int] = {}
    for index, item in enumerate(items):
        if not is_json_mapping(item):
            continue
        kind = item.get("type")
        if kind not in ("function_call", "function_call_output"):
            continue
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise _history_error(index, "Function calls and their results require a nonblank call_id.")
        if kind == "function_call":
            if call_id in seen:
                raise _history_error(index, "Each function call in the supplied history must have a unique call_id.")
            seen.add(call_id)
            pending[call_id] = index
        elif pending.pop(call_id, None) is None:
            raise _history_error(index, "Each function result must match one earlier unresolved call by call_id.")
    if pending:
        raise _history_error(next(iter(pending.values())), "Include a result for each function call in the history.")


def _history_error(index: int, message: str) -> ClientPayloadError:
    return ClientPayloadError(message, param=f"input[{index}].call_id", code="invalid_tool_call_history")


def is_managed_grok_source(source: ModelSource) -> bool:
    return source.id == GROK_MANAGED_SOURCE_ID or source.bound_provider == "grok"


def grok_source_allowed(source: ModelSource, assigned_ids: set[str] | None) -> bool:
    if assigned_ids is None:
        return not is_managed_grok_source(source)
    return source.id in assigned_ids
