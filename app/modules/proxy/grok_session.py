"""Resolve explicit and transcript-based Grok locality independently of account selection."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID

from app.core.config.settings_cache import get_settings_cache
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.modules.api_keys.service import ApiKeyData
from app.modules.model_sources.grok_ownership import GROK_STATE_INDEX, GrokStateTurn, InvalidGrokState
from app.modules.model_sources.grok_policy import GrokSession
from app.modules.model_sources.grok_serving import grok_lookup_unavailable
from app.modules.model_sources.grok_tools import GrokToolObservation
from app.modules.proxy.affinity import (
    DERIVATION_OUTCOME_ANCHOR_HIT,
    DERIVATION_OUTCOME_ANCHOR_RESET,
    _codex_backend_identity,
    _prompt_cache_key_from_request_model,
)
from app.modules.proxy.replay_safety import _contains_account_scoped_input_state, _contains_account_scoped_tool_state
from app.modules.proxy.thread_anchors import ThreadAnchorIndex, ThreadWindow, build_thread_window, thread_anchor_domain

if TYPE_CHECKING:
    from app.modules.proxy.source_dispatch import SourceDispatch

logger = logging.getLogger(__name__)
GROK_HISTORY_INDEX = ThreadAnchorIndex()


def _explicit_session(headers: Mapping[str, str], payload: Mapping[str, JsonValue]) -> tuple[str, ...] | None:
    identity = _codex_backend_identity(headers)
    if identity.thread_id is not None:
        return ("thread", identity.process_session or "", identity.thread_id)
    if identity.process_session is not None:
        return ("session", identity.process_session)
    for name in ("prompt_cache_key", "promptCacheKey"):
        key = payload.get(name)
        if isinstance(key, str) and key.strip():
            return ("cache", key.strip())
    conversation = headers.get("x-grok-conv-id", "").strip()
    return ("grok", conversation) if conversation else None


def grok_requires_remote_state(payload: ResponsesRequest) -> bool:
    """Only top-level reasoning blocks have a supported owner lookup."""
    if payload.previous_response_id is not None or payload.conversation is not None:
        return True
    if (payload.model_extra or {}).get("prompt") is not None:
        return True
    if any(_contains_account_scoped_tool_state(tool) for tool in payload.tools):
        return True
    if _contains_account_scoped_tool_state(payload.tool_choice):
        return True
    if isinstance(payload.input, list):
        for item in payload.input:
            if isinstance(item, dict) and item.get("type") == "reasoning" and "encrypted_content" in item:
                item = {key: value for key, value in item.items() if key != "encrypted_content"}
            if _contains_account_scoped_input_state(item):
                return True
    return False


def _access_scope(
    key: ApiKeyData, source_id: str, model: str, upstream_model: str
) -> tuple[str | list[str] | None, ...]:
    return (
        key.id,
        sorted(set(key.assigned_source_ids)) if key.source_assignment_scope_enabled else None,
        sorted(set(key.assigned_account_ids)) if key.account_assignment_scope_enabled else None,
        sorted(set(key.allowed_models)) if key.allowed_models else None,
        key.enforced_model,
        source_id,
        model,
        upstream_model,
    )


def prepare_grok_state(
    headers: Mapping[str, str],
    payload: ResponsesRequest,
    *,
    key: ApiKeyData | None,
    source_id: str,
    upstream_model: str | None,
) -> GrokStateTurn | None:
    if key is None or not key.id or not upstream_model:
        if isinstance(payload.input, list) and any(
            isinstance(item, dict) and item.get("encrypted_content") is not None for item in payload.input
        ):
            raise InvalidGrokState()
        return None
    session = _explicit_session(headers, {"prompt_cache_key": _prompt_cache_key_from_request_model(payload)})
    scope = (*_access_scope(key, source_id, payload.model, upstream_model), session)
    encoded = json.dumps(scope, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    namespace = sha256(b"metis:grok:owner:v1\0" + encoded).digest()
    return GrokStateTurn.prepare(GROK_STATE_INDEX, namespace, payload.input)


def _history_window(payload: Mapping[str, JsonValue], *, namespace: str) -> ThreadWindow | None:
    items = payload.get("input")
    if not isinstance(items, list) or len(items) < 2:
        return None
    instructions = payload.get("instructions")
    domain = thread_anchor_domain(
        owner_row_id=namespace,
        model_class="metis:grok:history:v1",
        instructions=instructions if isinstance(instructions, str) else "",
    )
    window = build_thread_window(items, domain=domain)
    if window is None:
        return None
    retained = items[-window.item_count :]
    prior_output = False
    for item in retained:
        if not isinstance(item, dict):
            continue
        if item.get("role") == "assistant" or item.get("type") in ("reasoning", "function_call"):
            prior_output = True
        elif prior_output and (item.get("role") == "user" or item.get("type") == "function_call_output"):
            return window
    return None


async def resolve_grok_session(
    owner: SourceDispatch, payload: Mapping[str, JsonValue], *, upstream_model: str
) -> GrokSession | None:
    key = owner.api_key
    if key is None or not key.id:
        return None
    session = _explicit_session(owner.request.headers, payload)
    scope = _access_scope(key, owner.source.id, owner.model, upstream_model)
    window = None
    if session is None:
        namespace = json.dumps(scope, separators=(",", ":"), ensure_ascii=True)
        window = _history_window(payload, namespace=namespace)
        if window is None:
            return None
    try:
        settings = await get_settings_cache().get()
    except Exception:
        raise grok_lookup_unavailable() from None
    max_age = settings.openai_cache_affinity_max_age_seconds
    if window is not None:
        pending = GROK_HISTORY_INDEX.stage_unique(window, ttl_seconds=max_age)
        owner.pending_thread_anchor = pending
        session = ("history", pending.key)
        outcome = DERIVATION_OUTCOME_ANCHOR_HIT if pending.matched else DERIVATION_OUTCOME_ANCHOR_RESET
        logger.info("grok_history outcome=%s", outcome)
    encoded = json.dumps((*scope, session), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    cache = sha256(b"metis:grok:prompt-cache:v1\0" + encoded).digest()
    routing_key = sha256(b"metis:grok:preference:v1\0" + encoded).digest()
    owner.tool_observation = GrokToolObservation.prepare(payload, key=routing_key, clock=owner.clock, ttl=max_age)
    return GrokSession(
        cache_key=str(UUID(bytes=cache[:16], version=4)),
        routing_key=routing_key,
        preference_age_seconds=max_age if settings.sticky_threads_enabled else None,
    )
