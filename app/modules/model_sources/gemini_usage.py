"""Translate one generateContent usageMetadata snapshot, independent of transport."""

from __future__ import annotations

from collections.abc import Mapping

from app.core.types import JsonValue
from app.modules.model_sources.forwarding import source_token_count


def gemini_responses_usage(metadata: Mapping[str, JsonValue] | None) -> dict[str, JsonValue] | None:
    if metadata is None:
        return None
    prompt = source_token_count(metadata.get("promptTokenCount"))
    candidates = source_token_count(metadata.get("candidatesTokenCount"))
    tools = source_token_count(metadata.get("toolUsePromptTokenCount", 0))
    thoughts = source_token_count(metadata.get("thoughtsTokenCount", 0))
    if prompt is None or candidates is None or tools is None or thoughts is None:
        return None

    input_tokens = prompt + tools
    output_tokens = candidates + thoughts
    total = input_tokens + output_tokens
    if source_token_count(metadata.get("totalTokenCount", total)) != total:
        return None
    usage: dict[str, JsonValue] = {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": total}
    # The cache is a subset of the original prompt, excluding extra tool-use prompts.
    cached = source_token_count(metadata.get("cachedContentTokenCount"))
    if cached is not None and cached <= prompt:
        usage["input_tokens_details"] = {"cached_tokens": cached}
    if "thoughtsTokenCount" in metadata:
        usage["output_tokens_details"] = {"reasoning_tokens": thoughts}
    return usage
