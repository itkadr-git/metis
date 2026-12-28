"""Message and function options for a normalized Gemini generateContent request."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.model_sources.forwarding import source_token_count

_LOCAL_FIELDS = frozenset({"metadata", "client_metadata", "safety_identifier", "user"})
_GENERATION_FIELDS = frozenset({"max_output_tokens", "temperature", "top_p", "stop"})


def _unsupported(param: str) -> ClientPayloadError:
    return ClientPayloadError(
        "This field cannot be represented in a Gemini request.",
        param=param,
        code="gemini_request_unsupported",
    )


@dataclass(frozen=True, slots=True, repr=False)
class GeminiFunctions:
    allowed: frozenset[str]
    mode: Literal["auto", "none", "required"]
    selected: str | None = None

    @property
    def choice(self) -> JsonValue:
        return self.mode if self.selected is None else {"type": "function", "name": self.selected}


def _function_policy(request: ResponsesRequest, names: set[str]) -> GeminiFunctions:
    choice = request.tool_choice
    if choice is None or choice == "auto":
        return GeminiFunctions(frozenset(names), "auto")
    if choice == "none":
        return GeminiFunctions(frozenset(), "none")
    if choice == "required" and names:
        return GeminiFunctions(frozenset(names), "required")
    if is_json_mapping(choice) and set(choice) == {"type", "name"} and choice["type"] == "function":
        name = choice["name"]
        if isinstance(name, str) and name in names:
            return GeminiFunctions(frozenset({name}), "required", name)
    raise _unsupported("tool_choice")


def _object_schema(value: JsonValue, param: str) -> Mapping[str, JsonValue]:
    if not is_json_mapping(value) or value.get("type") != "object":
        raise _unsupported(param)
    properties = value.get("properties", {})
    if not is_json_mapping(properties) or any(not is_json_mapping(v) for v in properties.values()):
        raise _unsupported(param)
    required = value.get("required", [])
    if not isinstance(required, list) or not all(isinstance(k, str) and k in properties for k in required):
        raise _unsupported(param)
    if len(set(required)) != len(required):
        raise _unsupported(param)
    return value


def _functions(request: ResponsesRequest, fields: dict[str, JsonValue]) -> GeminiFunctions:
    names: set[str] = set()
    declarations: list[JsonValue] = []
    for i, tool in enumerate(request.tools):
        param = f"tools[{i}]"
        if not is_json_mapping(tool) or tool.get("type") != "function":
            raise _unsupported(param)
        if set(tool) - {"type", "name", "description", "parameters", "strict"}:
            raise _unsupported(param)
        if tool.get("strict") is not None and tool["strict"] is not False:
            raise _unsupported(f"{param}.strict")
        name = tool.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", name) or name in names:
            raise _unsupported(f"{param}.name")
        names.add(name)
        description = tool.get("description")
        if description is not None and not isinstance(description, str):
            raise _unsupported(f"{param}.description")
        declaration: dict[str, JsonValue] = {"name": name, "description": description or name}
        if tool.get("parameters") is not None:
            declaration["parametersJsonSchema"] = _object_schema(tool["parameters"], f"{param}.parameters")
        declarations.append(declaration)
    policy = _function_policy(request, names)
    if declarations:
        fields["tools"] = [{"functionDeclarations": declarations}]
        if request.tool_choice is not None:
            config: dict[str, JsonValue] = {"mode": "ANY" if policy.mode == "required" else policy.mode.upper()}
            if policy.selected is not None:
                config["allowedFunctionNames"] = [policy.selected]
            fields["toolConfig"] = {"functionCallingConfig": config}
    return policy


def _generation(request: ResponsesRequest) -> dict[str, JsonValue]:
    if request.text and request.text.model_dump(exclude_none=True) not in ({}, {"format": {"type": "text"}}):
        raise _unsupported("text")
    if request.reasoning and request.reasoning.model_dump(exclude_none=True):
        raise _unsupported("reasoning")
    if request.truncation == "auto":
        raise _unsupported("truncation")
    if request.service_tier not in (None, "auto", "default"):
        raise _unsupported("service_tier")
    extra = request.model_extra or {}
    if set(extra) - _LOCAL_FIELDS - _GENERATION_FIELDS:
        raise _unsupported("request")
    config: dict[str, JsonValue] = {}
    if extra.get("max_output_tokens") is not None:
        count = source_token_count(extra["max_output_tokens"])
        if not count:
            raise _unsupported("max_output_tokens")
        config["maxOutputTokens"] = count
    for key, target, maximum in (("temperature", "temperature", 2), ("top_p", "topP", 1)):
        value = extra.get(key)
        if value is not None:
            if type(value) not in (int, float) or not 0 <= value <= maximum:
                raise _unsupported(key)
            config[target] = value
    stop = extra.get("stop")
    if stop is not None:
        sequences = [stop] if isinstance(stop, str) else stop
        if (
            not isinstance(sequences, list)
            or not 1 <= len(sequences) <= 5
            or not all(isinstance(s, str) and s for s in sequences)
        ):
            raise _unsupported("stop")
        config["stopSequences"] = [*sequences]
    return config


def message_parts(
    item: Mapping[str, JsonValue], index: int, verified_images: Mapping[str, tuple[str, str]] | None = None
) -> list[dict[str, JsonValue]]:
    param = f"input[{index}]"
    if (
        item.get("type", "message") != "message"
        or item.get("status", "completed") != "completed"
        or set(item) - {"type", "role", "content", "id", "status"}
    ):
        raise _unsupported(param)
    content = item.get("content")
    expected = "output_text" if item.get("role") == "assistant" else "input_text"
    if isinstance(content, str):
        content = [{"type": expected, "text": content}]
    if not isinstance(content, list):
        raise _unsupported(f"{param}.content")
    parts: list[dict[str, JsonValue]] = []
    nonempty = False
    for part in content:
        if not is_json_mapping(part):
            raise _unsupported(f"{param}.content")
        if part.get("type") == "input_image" and item.get("role") == "user" and verified_images is not None:
            url = part.get("image_url")
            if not isinstance(url, str) or url not in verified_images:
                raise _unsupported(f"{param}.content")
            mime, data = verified_images[url]
            parts.append({"inlineData": {"mimeType": mime, "data": data}})
            nonempty = True
        elif (
            set(part) == {"type", "text"}
            and part["type"] in (expected, "text")
            and isinstance(text := part["text"], str)
        ):
            parts.append({"text": text})
            nonempty = nonempty or bool(text.strip())
        else:
            raise _unsupported(f"{param}.content")
    if not nonempty:
        raise _unsupported(f"{param}.content")
    return parts


def gemini_request_options(
    request: ResponsesRequest, items: list[JsonValue]
) -> tuple[dict[str, JsonValue], GeminiFunctions, int]:
    instructions = [request.instructions] if request.instructions else []
    index = 0
    while index < len(items) and is_json_mapping(item := items[index]) and item.get("role") == "developer":
        for part in message_parts(item, index):
            text = part.get("text")
            if not isinstance(text, str):
                raise _unsupported(f"input[{index}].content")
            instructions.append(text)
        index += 1
    if any(request._codex_lb_hoisted_instruction_positions):
        raise _unsupported("instructions")
    if index == len(items) or not is_json_mapping(first := items[index]) or first.get("role") != "user":
        raise _unsupported("input")
    fields: dict[str, JsonValue] = {}
    if instructions:
        fields["systemInstruction"] = {"parts": [{"text": "\n".join(instructions)}]}
    functions = _functions(request, fields)
    if config := _generation(request):
        fields["generationConfig"] = config
    return fields, functions, index
