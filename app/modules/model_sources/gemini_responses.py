"""Gemini Code Assist <-> Responses translation adapter (pure, network-free).

Serving-side translation between the OpenAI Responses wire this proxy accepts
and the Cloud Code ``v1internal`` Code Assist protocol the official Gemini CLI
speaks. Nothing here selects accounts, resolves egress, settles health or
touches the network: the parent serving opener (the Gemini twin of
:mod:`app.modules.model_sources.cursor_serving`) owns the account lease, the
route and the transport (:mod:`app.core.clients.gemini_code_assist`), and this
module is the stateless conversion layer between that transport and the
``SourceResponsesStream`` / ``SourceDispatch`` contract.

Pinned official sources:

- Envelope and response wrap: ``gemini-cli`` ``code_assist/converter.ts`` --
  requests are ``{model, project, user_prompt_id, request: {contents,
  systemInstruction?, tools?, toolConfig?, generationConfig?, session_id?}}``
  and responses are wrapped ``{response: {candidates, promptFeedback?,
  usageMetadata?, modelVersion?}, traceId?}``.
- Request field mappings: the CLIProxyAPI ``openai-responses -> gemini``
  request translator (the proven working translation of this exact protocol):
  ``instructions``/leading ``developer`` items become ``systemInstruction``,
  roles map ``assistant -> "model"``, ``function_call`` /
  ``function_call_output`` items become native ``functionCall`` /
  ``functionResponse`` parts with the ``call_id`` association preserved on
  ``functionCall.id`` / ``functionResponse.id``, replayed function calls carry
  the ``skip_thought_signature_validator`` signature sentinel that proxy
  translation uses for histories that cannot carry real thought signatures,
  ``reasoning.effort`` maps onto ``generationConfig.thinkingConfig`` and
  ``text.format`` JSON modes onto ``responseMimeType`` /
  ``responseJsonSchema``.
- Streaming projection: the canonical Responses SSE vocabulary the proxy's own
  pipeline already consumes (``forwarding.classify_responses_frame``,
  ``SourceStreamUsageParser``) -- ``response.created``, per-item
  ``response.output_item.added`` / ``done`` with
  ``response.content_part.*`` / ``response.output_text.*`` for message items,
  ``response.reasoning_summary_*`` for Gemini thought parts,
  ``response.function_call_arguments.*`` for native function calls, and a
  ``response.completed`` / ``response.incomplete`` terminal carrying the
  last ``usageMetadata`` snapshot.

Capability boundary, enforced before any account is acquired
(:func:`gemini_source_payload_refusal`): the served slice is string or
structured ``user``/``assistant``/``developer`` history with text parts,
inline base64 data-URL images, function tools and native function calls.
Remote image/file URLs, file ids, ``previous_response_id`` / ``conversation``
continuity references, hosted tools and any other input item or part type are
refused with a typed 400 :class:`ModelSourceForwardingError` -- never silently
flattened -- and the refusal is re-checked inside
:func:`build_code_assist_request` so no account is ever spent on a doomed
dispatch.

Malformed upstream frames are failures, not empty successes: a wrapped frame
that is not a mapping, a candidate list that is not a list, an output part
this source cannot project, or a stream that closes before the Code Assist
terminal result all raise the fixed ``invalid_upstream_response`` error -- a
truncated stream is never answered as complete, and usage is never invented
(no ``usageMetadata`` snapshot means no usage on the projected response).
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import time
import uuid
from collections.abc import Mapping
from typing import Final

from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.core.utils.sse import format_sse_event
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceUsage,
)

# Fixed client-facing error classes. Request-shape refusals are the client's
# own mistake (400 ``invalid_request_error``); upstream-shape failures are the
# source's (502 ``upstream_error``). Messages are fixed constants: request
# bodies and upstream payloads are never echoed into them.
_ERROR_TYPE_REQUEST: Final[str] = "invalid_request_error"
_ERROR_TYPE_UPSTREAM: Final[str] = "upstream_error"

_HISTORY_UNSUPPORTED_CODE: Final[str] = "model_source_history_unsupported"
_TOOLS_UNSUPPORTED_CODE: Final[str] = "model_source_tools_unsupported"
_CONTINUITY_UNSUPPORTED_CODE: Final[str] = "model_source_continuity_unsupported"
_INVALID_REQUEST_CODE: Final[str] = "model_source_invalid_request"
_INVALID_UPSTREAM_RESPONSE_CODE: Final[str] = "invalid_upstream_response"

_HISTORY_UNSUPPORTED_MESSAGE: Final[str] = (
    "The Gemini subscription source cannot represent this input item; send user, assistant and "
    "developer text messages, inline base64 images and function calls only"
)
_TOOLS_UNSUPPORTED_MESSAGE: Final[str] = (
    "The Gemini subscription source serves function tools only; hosted tools are not supported"
)
_CONTINUITY_UNSUPPORTED_MESSAGE: Final[str] = (
    "The Gemini subscription source is served statelessly: remote conversation references are not supported"
)
_INVALID_REQUEST_MESSAGE: Final[str] = "The Gemini subscription source cannot serve this request shape"
_MALFORMED_UPSTREAM_MESSAGE: Final[str] = "Gemini Code Assist upstream sent a response this source cannot decode"
_TRUNCATED_BEFORE_RESPONSE_MESSAGE: Final[str] = "Gemini upstream closed the stream before any Code Assist response"
_TRUNCATED_WITHOUT_TERMINAL_MESSAGE: Final[str] = (
    "Gemini upstream closed the stream without a terminal Code Assist result"
)

# The thought-signature sentinel CLIProxyAPI attaches to replayed function
# calls: the Responses wire carries no thought signatures, and the strict
# Gemini 3 replay validator accepts this marker for translated histories.
GEMINI_REPLAY_THOUGHT_SIGNATURE: Final[str] = "skip_thought_signature_validator"

# Code Assist roles (``converter.ts`` ``Content.role``).
_GEMINI_ROLE_USER: Final[str] = "user"
_GEMINI_ROLE_MODEL: Final[str] = "model"

# Responses reasoning efforts with a proven Code Assist mapping
# (CLIProxyAPI: the effort string becomes ``thinkingConfig.thinkingLevel``;
# ``"auto"`` becomes the dynamic ``thinkingConfig.thinkingBudget`` of -1).
_THINKING_LEVEL_EFFORTS: Final[frozenset[str]] = frozenset({"minimal", "low", "medium", "high"})
_DYNAMIC_THINKING_BUDGET: Final[int] = -1

# ``finishReason`` -> Responses terminal state, the proven CLIProxyAPI table:
# ``MAX_TOKENS`` is the length cap, the safety family is the content filter,
# everything else (``STOP`` included) completes.
_FINISH_MAX_TOKENS: Final[str] = "MAX_TOKENS"
_CONTENT_FILTER_FINISH_REASONS: Final[frozenset[str]] = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "MALFORMED_RESPONSE",
        "MALFORMED_FUNCTION_CALL",
    }
)
_MAX_OUTPUT_TOKENS_INCOMPLETE_REASON: Final[str] = "max_output_tokens"
_CONTENT_FILTER_INCOMPLETE_REASON: Final[str] = "content_filter"

# Gemini thought parts project as Responses reasoning summaries; one summary
# part per reasoning item, exactly one item per continuous thought run.
_REASONING_SUMMARY_INDEX: Final[int] = 0
_MESSAGE_CONTENT_INDEX: Final[int] = 0

# Text part types the Responses wire uses for user/assistant/tool text; the
# repository's normalization already maps them onto these spellings.
_TEXT_PART_TYPES: Final[frozenset[str]] = frozenset({"input_text", "output_text", "text"})
# Message roles this adapter accepts in structured history. ``assistant`` and
# ``model`` are synonyms (CLIProxyAPI maps both onto the Code Assist model
# role); ``system`` items are instruction text exactly like ``developer``.
_INSTRUCTION_ROLES: Final[frozenset[str]] = frozenset({"developer", "system"})

# The mid-conversation instruction demotion wrapper: non-leading developer /
# system items have no native Code Assist representation, so the proven
# translation renders them as user-role ``<system-reminder>`` text.
_SYSTEM_REMINDER_START: Final[str] = "<system-reminder>"
_SYSTEM_REMINDER_END: Final[str] = "</system-reminder>"


def _forwarding_error(
    status_code: int,
    code: str,
    message: str,
    *,
    error_type: str = _ERROR_TYPE_UPSTREAM,
) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=status_code,
        payload={"error": {"message": message, "type": error_type, "code": code}},
    )


def _invalid_request(message: str) -> ModelSourceForwardingError:
    return _forwarding_error(400, _INVALID_REQUEST_CODE, message, error_type=_ERROR_TYPE_REQUEST)


def _history_unsupported(message: str) -> ModelSourceForwardingError:
    return _forwarding_error(400, _HISTORY_UNSUPPORTED_CODE, message, error_type=_ERROR_TYPE_REQUEST)


def _tools_unsupported() -> ModelSourceForwardingError:
    return _forwarding_error(400, _TOOLS_UNSUPPORTED_CODE, _TOOLS_UNSUPPORTED_MESSAGE, error_type=_ERROR_TYPE_REQUEST)


def _continuity_unsupported() -> ModelSourceForwardingError:
    return _forwarding_error(
        400, _CONTINUITY_UNSUPPORTED_CODE, _CONTINUITY_UNSUPPORTED_MESSAGE, error_type=_ERROR_TYPE_REQUEST
    )


def _malformed_upstream() -> ModelSourceForwardingError:
    return _forwarding_error(502, _INVALID_UPSTREAM_RESPONSE_CODE, _MALFORMED_UPSTREAM_MESSAGE)


# ---------------------------------------------------------------- request side


def _finite_number(value: JsonValue | None) -> float | None:
    """A JSON number that is neither a boolean nor non-finite, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return float(value)


def _nonnegative_token_count(value: JsonValue | None) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def gemini_source_payload_refusal(payload: Mapping[str, JsonValue]) -> ModelSourceForwardingError | None:
    """The typed refusal for a payload this adapter cannot translate, or ``None``.

    Runs the exact request translation :func:`build_code_assist_request` runs
    and returns its request-shape rejection (400) instead of raising it, so a
    route can answer the typed refusal before any account is acquired.
    """
    try:
        _translate_request_body(payload)
    except ModelSourceForwardingError as exc:
        if exc.status_code == 400:
            return exc
        raise
    return None


def build_code_assist_request(
    payload: Mapping[str, JsonValue],
    *,
    model: str,
    user_prompt_id: str,
    project: str | None = None,
    session_id: str | None = None,
) -> dict[str, JsonValue]:
    """The Code Assist ``generateContent`` envelope for one Responses request.

    The outer shape is the official ``converter.ts`` ``CAGenerateContentRequest``:
    ``model`` is the source's upstream model mapping (the public
    ``gemini/<slug>`` id never reaches the wire), ``project`` / ``session_id``
    are the operator-resolved Cloud Code project and conversation session and
    are omitted when unknown, and ``user_prompt_id`` is the per-request
    prompt id the official client generates. The inner ``request`` body keeps
    only the fields the translation produced: an absent ``systemInstruction``,
    ``tools``, ``toolConfig`` or ``generationConfig`` is omitted, never sent
    empty. Unsupported input raises its typed refusal -- this is the same
    check :func:`gemini_source_payload_refusal` exposes, re-run here so a
    direct caller cannot skip it.
    """
    request_body = _translate_request_body(payload)
    envelope: dict[str, JsonValue] = {
        "model": model,
        "user_prompt_id": user_prompt_id,
        "request": request_body,
    }
    if project is not None:
        envelope["project"] = project
    if session_id is not None:
        request_body["session_id"] = session_id
    return envelope


def _translate_request_body(payload: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The inner ``request`` body: contents, instruction, tools and options."""
    if payload.get("previous_response_id") or payload.get("conversation"):
        raise _continuity_unsupported()

    contents: list[JsonValue] = []
    system_parts: list[JsonValue] = []
    instructions = payload.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        system_parts.append({"text": instructions})

    call_names: dict[str, str] = {}
    input_value = payload.get("input")
    if isinstance(input_value, str):
        if input_value.strip():
            contents.append({"role": _GEMINI_ROLE_USER, "parts": [{"text": input_value}]})
    elif is_json_list(input_value):
        conversation_started = False
        for item in input_value:
            if not is_json_mapping(item):
                raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
            conversation_started = _append_input_item(
                item,
                contents=contents,
                system_parts=system_parts,
                call_names=call_names,
                conversation_started=conversation_started,
            )
    else:
        raise _invalid_request("The Gemini subscription source requires 'input' text or a list of input items")
    if not contents:
        raise _invalid_request("The Gemini subscription source requires non-empty 'input' text")

    request_body: dict[str, JsonValue] = {"contents": _coalesce_same_role_contents(contents)}
    system_instruction = _system_instruction(system_parts)
    if system_instruction is not None:
        request_body["systemInstruction"] = system_instruction
    tools = _function_declarations(payload.get("tools"))
    if tools is not None:
        request_body["tools"] = tools
    tool_config = _tool_config(payload.get("tool_choice"), tools is not None)
    if tool_config is not None:
        request_body["toolConfig"] = tool_config
    generation_config = _generation_config(payload)
    if generation_config is not None:
        request_body["generationConfig"] = generation_config
    return request_body


def _system_instruction(parts: list[JsonValue]) -> dict[str, JsonValue] | None:
    """The ``systemInstruction`` Content, ``None`` when there is no instruction."""
    if not parts:
        return None
    return {"parts": parts}


def _append_input_item(
    item: Mapping[str, JsonValue],
    *,
    contents: list[JsonValue],
    system_parts: list[JsonValue],
    call_names: dict[str, str],
    conversation_started: bool,
) -> bool:
    """One history item in order; returns whether real conversation has started.

    ``system`` / ``developer`` message items are instruction text: leading
    items join ``systemInstruction``, items after the conversation started are
    demoted to a user-role ``<system-reminder>`` turn (no silent loss).
    ``user`` / ``assistant`` messages map onto the Code Assist user / model
    roles, ``function_call`` items onto model-role ``functionCall`` parts and
    ``function_call_output`` items onto user-role ``functionResponse`` parts.
    Anything else raises its typed refusal.
    """
    item_type = item.get("type")
    if item_type is not None and not isinstance(item_type, str):
        raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
    role = item.get("role")
    if item_type in (None, "message") or (item_type == "" and role is not None):
        if "tool_calls" in item:
            # Chat-format tool history has no Responses representation and
            # this adapter has no proven mapping for it.
            raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
        if role in _INSTRUCTION_ROLES:
            texts = _instruction_texts(item.get("content"))
            if not texts:
                return conversation_started
            if conversation_started:
                joined = "\n".join(texts)
                wrapped = f"{_SYSTEM_REMINDER_START}\n{joined}\n{_SYSTEM_REMINDER_END}"
                contents.append({"role": _GEMINI_ROLE_USER, "parts": [{"text": wrapped}]})
            else:
                system_parts.extend({"text": text} for text in texts)
            return conversation_started
        if role == "assistant" or role == "model":
            parts = _message_parts(item.get("content"))
            if parts:
                contents.append({"role": _GEMINI_ROLE_MODEL, "parts": parts})
            return True
        if role == "user":
            parts = _message_parts(item.get("content"))
            if parts:
                contents.append({"role": _GEMINI_ROLE_USER, "parts": parts})
            return True
        raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
    if item_type == "function_call":
        contents.append(_function_call_content(item, call_names))
        return True
    if item_type == "function_call_output":
        contents.append(_function_call_output_content(item, call_names))
        return True
    raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)


def _instruction_texts(content: JsonValue | None) -> list[str]:
    """The text of a developer/system instruction item's content."""
    if isinstance(content, str):
        return [content] if content.strip() else []
    if not is_json_list(content):
        raise _invalid_request("The Gemini subscription source requires 'content' text or a list of content parts")
    texts: list[str] = []
    for part in content:
        if isinstance(part, str):
            if part.strip():
                texts.append(part)
            continue
        if not is_json_mapping(part):
            raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
        part_type = part.get("type")
        text = part.get("text")
        if (part_type in _TEXT_PART_TYPES or part_type is None) and isinstance(text, str):
            if text.strip():
                texts.append(text)
            continue
        raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
    return texts


def _message_parts(content: JsonValue | None) -> list[JsonValue]:
    """The Code Assist parts of one user/assistant message item's content."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"text": content}] if content else []
    if not is_json_list(content):
        raise _invalid_request("The Gemini subscription source requires 'content' text or a list of content parts")
    parts: list[JsonValue] = []
    for part in content:
        if not is_json_mapping(part):
            raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
        part_type = part.get("type")
        text = part.get("text")
        if (isinstance(part_type, str) and part_type in _TEXT_PART_TYPES) and isinstance(text, str):
            if text:
                parts.append({"text": text})
            continue
        if part_type == "refusal" and isinstance(part.get("refusal"), str):
            parts.append({"text": part["refusal"]})
            continue
        if part_type == "input_image":
            parts.append(_inline_image_part(part))
            continue
        raise _history_unsupported(_HISTORY_UNSUPPORTED_MESSAGE)
    return parts


def _inline_image_part(part: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """One ``input_image`` part as native ``inlineData`` (proto JSON camelCase).

    Only inline base64 data URLs are representable: remote ``http(s)``/``gs``
    references would need a fetch this adapter (network-free by contract)
    cannot make, and ``file_id`` / ``sediment://`` references name uploads
    this source has no way to resolve -- both are typed refusals, never
    silent omissions.
    """
    url = part.get("image_url")
    if is_json_mapping(url):
        url = url.get("url")
    if not isinstance(url, str) or not url.strip():
        raise _invalid_request("The Gemini subscription source requires an 'image_url' on input_image parts")
    mime_type, data = _parse_image_data_url(url)
    return {"inlineData": {"mimeType": mime_type, "data": data}}


def _parse_image_data_url(url: str) -> tuple[str, str]:
    """The ``(mime_type, base64 data)`` of an inline image data URL."""
    trimmed = url.strip()
    if not trimmed.lower().startswith("data:"):
        raise _history_unsupported(
            "The Gemini subscription source serves inline base64 data-URL images only; "
            "remote image and file references are not supported"
        )
    metadata, separator, payload = trimmed[5:].partition(",")
    if not separator or not payload.strip():
        raise _invalid_request("The Gemini subscription source requires a base64 data-URL image")
    fields = metadata.split(";")
    mime_type = fields[0].strip()
    if not mime_type.lower().startswith("image/"):
        raise _invalid_request("The Gemini subscription source serves image data-URLs only")
    if not any(field.strip().lower() == "base64" for field in fields[1:]):
        raise _invalid_request("The Gemini subscription source serves base64 data-URL images only")
    payload = payload.strip()
    try:
        base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        try:
            base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
        except (binascii.Error, ValueError):
            raise _invalid_request("The Gemini subscription source received an undecodable base64 image") from None
    return mime_type, payload


def _function_call_content(item: Mapping[str, JsonValue], call_names: dict[str, str]) -> dict[str, JsonValue]:
    """One ``function_call`` item as a model-role native ``functionCall`` part.

    The Responses ``call_id`` travels on ``functionCall.id`` and is recorded
    so the matching ``function_call_output`` can name the same function --
    the call_id<->name association the Code Assist protocol requires on
    ``functionResponse.name``. ``arguments`` that parse as a JSON object
    become ``args``; anything else keeps the raw string under ``arguments``
    (the proven CLIProxyAPI fallback). The replay thought-signature sentinel
    marks the part as translated history, not native model output.
    """
    call_id = item.get("call_id")
    name = item.get("name")
    if not isinstance(call_id, str) or not call_id:
        raise _invalid_request("The Gemini subscription source requires 'call_id' on function_call items")
    if not isinstance(name, str) or not name:
        raise _invalid_request("The Gemini subscription source requires 'name' on function_call items")
    call_names[call_id] = name
    function_call: dict[str, JsonValue] = {"name": name, "id": call_id, "args": _function_args(item.get("arguments"))}
    part: dict[str, JsonValue] = {
        "functionCall": function_call,
        "thoughtSignature": GEMINI_REPLAY_THOUGHT_SIGNATURE,
    }
    return {"role": _GEMINI_ROLE_MODEL, "parts": [part]}


def _function_args(arguments: JsonValue | None) -> dict[str, JsonValue]:
    if not isinstance(arguments, str) or not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return {"arguments": arguments}
    if isinstance(parsed, dict):
        return parsed
    return {"arguments": arguments}


def _function_call_output_content(item: Mapping[str, JsonValue], call_names: Mapping[str, str]) -> dict[str, JsonValue]:
    """One ``function_call_output`` item as a user-role ``functionResponse`` part.

    The output string rides in ``response.result`` verbatim (the proven
    translation keeps it a string -- parsing JSON outputs triggers upstream
    400s on tool results that are JSON text, not JSON objects). A call id
    with no recorded function call still carries its id; the name falls back
    to ``"unknown"`` exactly as the proven translation does.
    """
    call_id = item.get("call_id")
    if not isinstance(call_id, str) or not call_id:
        raise _invalid_request("The Gemini subscription source requires 'call_id' on function_call_output items")
    output = item.get("output")
    if output is None:
        output = ""
    elif not isinstance(output, str):
        output = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
    name = call_names.get(call_id, "unknown")
    function_response: dict[str, JsonValue] = {
        "name": name,
        "id": call_id,
        "response": {"result": output},
    }
    return {"role": _GEMINI_ROLE_USER, "parts": [{"functionResponse": function_response}]}


def _coalesce_same_role_contents(contents: list[JsonValue]) -> list[JsonValue]:
    """Merge adjacent same-role contents; the protocol prefers role runs."""
    merged: list[JsonValue] = []
    for content in contents:
        if not is_json_mapping(content):
            continue
        content_parts = content.get("parts")
        previous = merged[-1] if merged else None
        if (
            is_json_mapping(previous)
            and previous.get("role") == content.get("role")
            and is_json_list(previous_parts := previous.get("parts"))
            and is_json_list(content_parts)
        ):
            previous_parts.extend(content_parts)
            continue
        merged.append(content)
    return merged


def _function_declarations(tools: JsonValue | None) -> list[JsonValue] | None:
    """Responses function tools as native ``functionDeclarations``.

    Only ``type: "function"`` tools are representable; every hosted tool type
    is a typed refusal. ``strict`` has no Code Assist field and is dropped
    (the schema itself travels in ``parameters``).
    """
    if tools is None:
        return None
    if not is_json_list(tools):
        raise _invalid_request("The Gemini subscription source requires 'tools' to be a list")
    declarations: list[JsonValue] = []
    for tool in tools:
        if not is_json_mapping(tool):
            raise _invalid_request("The Gemini subscription source requires 'tools' entries to be objects")
        tool_type = tool.get("type", "function")
        if tool_type != "function":
            raise _tools_unsupported()
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise _invalid_request("The Gemini subscription source requires 'name' on function tools")
        declaration: dict[str, JsonValue] = {"name": name}
        description = tool.get("description")
        if isinstance(description, str) and description:
            declaration["description"] = description
        parameters = tool.get("parameters")
        if parameters is not None:
            if not is_json_mapping(parameters):
                raise _invalid_request(
                    "The Gemini subscription source requires 'parameters' to be a JSON schema object"
                )
            declaration["parameters"] = dict(parameters)
        declarations.append(declaration)
    return declarations or None


def _tool_config(tool_choice: JsonValue | None, has_declarations: bool) -> dict[str, JsonValue] | None:
    """``tool_choice`` as native ``toolConfig.functionCallingConfig``.

    ``auto`` / ``none`` / ``required`` map onto the protocol's ``AUTO`` /
    ``NONE`` / ``ANY`` modes; a specific ``{"type": "function", "name": ...}``
    choice forces ``ANY`` with the function allow-listed. A choice without
    any declared tool is a no-op and omits the config (a specific function
    named without declarations is a client error, not a silent no-op); hosted
    tool choices are typed refusals.
    """
    if tool_choice is None:
        return None
    mode: str | None = None
    allowed_names: list[JsonValue] | None = None
    if isinstance(tool_choice, str):
        mode = _tool_choice_mode(tool_choice.strip().lower())
        if mode is None:
            raise _invalid_request("The Gemini subscription source does not support this 'tool_choice' value")
    elif is_json_mapping(tool_choice):
        choice_type = tool_choice.get("type")
        if isinstance(choice_type, str):
            lowered = choice_type.strip().lower()
            if lowered == "function":
                name = tool_choice.get("name")
                if not isinstance(name, str) or not name:
                    raise _invalid_request("The Gemini subscription source requires 'name' on a function 'tool_choice'")
                if not has_declarations:
                    raise _invalid_request(
                        "The Gemini subscription source received a specific 'tool_choice' without matching tools"
                    )
                mode = "ANY"
                allowed_names = [name]
            else:
                mode = _tool_choice_mode(lowered)
                if mode is None:
                    raise _tools_unsupported()
        else:
            raise _invalid_request("The Gemini subscription source does not support this 'tool_choice' value")
    else:
        raise _invalid_request("The Gemini subscription source does not support this 'tool_choice' value")
    if mode is None or not has_declarations:
        # ``auto`` / ``none`` / ``required`` without declared tools: no Code
        # Assist field would change anything, so none is fabricated. A
        # specific function named without declarations was already refused.
        return None
    calling_config: dict[str, JsonValue] = {"mode": mode}
    if allowed_names is not None:
        calling_config["allowedFunctionNames"] = allowed_names
    return {"functionCallingConfig": calling_config}


def _tool_choice_mode(lowered: str) -> str | None:
    if lowered == "auto":
        return "AUTO"
    if lowered == "none":
        return "NONE"
    if lowered in ("required", "any"):
        return "ANY"
    return None


def _generation_config(payload: Mapping[str, JsonValue]) -> dict[str, JsonValue] | None:
    """The Responses generation options with a proven Code Assist mapping.

    ``max_output_tokens``, ``temperature``, ``top_p`` and ``stop`` map onto
    ``generationConfig`` verbatim (camelCase), ``reasoning.effort`` onto
    ``thinkingConfig`` and ``text.format`` JSON modes onto
    ``responseMimeType`` / ``responseJsonSchema`` -- nothing else is emitted,
    so no protocol field is ever fabricated.
    """
    config: dict[str, JsonValue] = {}
    max_output_tokens = payload.get("max_output_tokens")
    if max_output_tokens is not None:
        count = _nonnegative_token_count(max_output_tokens)
        if count is None or count < 1:
            raise _invalid_request("The Gemini subscription source requires a positive integer 'max_output_tokens'")
        config["maxOutputTokens"] = count
    temperature = _finite_number(payload.get("temperature"))
    if payload.get("temperature") is not None and temperature is None:
        raise _invalid_request("The Gemini subscription source requires a number 'temperature'")
    if temperature is not None:
        config["temperature"] = temperature
    top_p = _finite_number(payload.get("top_p"))
    if payload.get("top_p") is not None and top_p is None:
        raise _invalid_request("The Gemini subscription source requires a number 'top_p'")
    if top_p is not None:
        config["topP"] = top_p
    stop_sequences = _stop_sequences(payload.get("stop"))
    if stop_sequences:
        config["stopSequences"] = stop_sequences

    reasoning = payload.get("reasoning")
    if reasoning is not None:
        if not is_json_mapping(reasoning):
            raise _invalid_request("The Gemini subscription source requires 'reasoning' to be an object")
        effort = reasoning.get("effort")
        if effort is not None:
            if not isinstance(effort, str):
                raise _invalid_request("The Gemini subscription source requires a string 'reasoning.effort'")
            lowered = effort.strip().lower()
            thinking_config: dict[str, JsonValue]
            if lowered == "auto":
                thinking_config = {"thinkingBudget": _DYNAMIC_THINKING_BUDGET}
            elif lowered in _THINKING_LEVEL_EFFORTS:
                thinking_config = {"thinkingLevel": lowered}
            else:
                raise _invalid_request(
                    "The Gemini subscription source has no Code Assist mapping for this 'reasoning.effort' value"
                )
            config["thinkingConfig"] = thinking_config

    text_controls = payload.get("text")
    if text_controls is not None:
        if not is_json_mapping(text_controls):
            raise _invalid_request("The Gemini subscription source requires 'text' to be an object")
        text_format = text_controls.get("format")
        if text_format is not None:
            if not is_json_mapping(text_format):
                raise _invalid_request("The Gemini subscription source requires 'text.format' to be an object")
            format_type = text_format.get("type")
            if format_type is not None:
                if not isinstance(format_type, str):
                    raise _invalid_request("The Gemini subscription source requires a string 'text.format.type'")
                lowered_format = format_type.strip().lower()
                if lowered_format == "json_object":
                    config["responseMimeType"] = "application/json"
                elif lowered_format == "json_schema":
                    config["responseMimeType"] = "application/json"
                    schema = text_format.get("schema")
                    if is_json_mapping(schema):
                        config["responseJsonSchema"] = dict(schema)
                elif lowered_format != "text":
                    raise _invalid_request("The Gemini subscription source does not support this 'text.format.type'")
    return config or None


def _stop_sequences(stop: JsonValue | None) -> list[JsonValue]:
    if stop is None:
        return []
    if isinstance(stop, str):
        return [stop] if stop else []
    if is_json_list(stop):
        sequences: list[JsonValue] = []
        for sequence in stop:
            if not isinstance(sequence, str) or not sequence:
                raise _invalid_request("The Gemini subscription source requires string 'stop' sequences")
            sequences.append(sequence)
        return sequences
    raise _invalid_request("The Gemini subscription source requires 'stop' to be a string or a list of strings")


# --------------------------------------------------------------- response side


_USAGE_COUNT_KEYS: Final[frozenset[str]] = frozenset(
    {"promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount", "cachedContentTokenCount", "totalTokenCount"}
)


def _has_usage_counts(metadata: Mapping[str, JsonValue]) -> bool:
    """Whether the mapping carries at least one recognized ``usageMetadata`` count."""
    return any(key in metadata for key in _USAGE_COUNT_KEYS)


def usage_from_code_assist_usage_metadata(metadata: Mapping[str, JsonValue] | None) -> SourceUsage | None:
    """The :class:`SourceUsage` of one ``usageMetadata`` snapshot, ``None`` if absent.

    ``promptTokenCount`` / ``candidatesTokenCount`` / ``thoughtsTokenCount`` /
    ``cachedContentTokenCount`` map onto the Responses usage fields exactly as
    the proven translation does; absent counts are zero. An absent snapshot
    means no usage is reported -- none is invented.
    """
    if not is_json_mapping(metadata) or not _has_usage_counts(metadata):
        return None
    prompt = _snapshot_count(metadata, "promptTokenCount")
    candidates = _snapshot_count(metadata, "candidatesTokenCount")
    thoughts = _snapshot_count(metadata, "thoughtsTokenCount")
    cached = _snapshot_count(metadata, "cachedContentTokenCount")
    input_tokens = prompt
    reasoning_tokens = thoughts
    output_tokens = candidates + reasoning_tokens
    return SourceUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
        reasoning_tokens=reasoning_tokens,
    )


def _snapshot_count(metadata: Mapping[str, JsonValue], key: str) -> int:
    """One non-negative ``usageMetadata`` count; the proven reading of an absent count is zero."""
    count = _nonnegative_token_count(metadata.get(key))
    return count if count is not None else 0


def _responses_usage_payload(metadata: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The Responses usage object of one ``usageMetadata`` snapshot.

    The shape the pipeline's ``SourceStreamUsageParser`` reads, with the
    official ``converter.ts`` total: the snapshot's ``totalTokenCount`` when
    present, otherwise the component sum -- never a fabricated count.
    """
    prompt = _snapshot_count(metadata, "promptTokenCount")
    candidates = _snapshot_count(metadata, "candidatesTokenCount")
    thoughts = _snapshot_count(metadata, "thoughtsTokenCount")
    cached = _snapshot_count(metadata, "cachedContentTokenCount")
    total = _nonnegative_token_count(metadata.get("totalTokenCount"))
    input_tokens = prompt
    output_tokens = candidates + thoughts
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "input_tokens_details": {"cached_tokens": cached},
        "output_tokens_details": {"reasoning_tokens": thoughts},
        "total_tokens": total if total is not None else input_tokens + output_tokens,
    }


def _wrapped_response(wrapped: Mapping[str, JsonValue]) -> Mapping[str, JsonValue] | None:
    """The inner ``response`` of one wrapped Code Assist frame, ``None`` if absent."""
    if not is_json_mapping(wrapped):
        raise _malformed_upstream_error()
    response = wrapped.get("response")
    if response is None:
        return None
    if not is_json_mapping(response):
        raise _malformed_upstream()
    return response


def _malformed_upstream_error() -> ModelSourceForwardingError:
    return _malformed_upstream()


def _primary_candidate(response: Mapping[str, JsonValue]) -> Mapping[str, JsonValue] | None:
    """The primary (index 0) candidate of one ``response``, ``None`` if absent."""
    candidates = response.get("candidates")
    if candidates is None:
        return None
    if not is_json_list(candidates):
        raise _malformed_upstream_error()
    for candidate in candidates:
        if not is_json_mapping(candidate):
            raise _malformed_upstream_error()
        index = candidate.get("index", 0)
        if index == 0:
            return candidate
    return None


def _candidate_parts(candidate: Mapping[str, JsonValue]) -> list[JsonValue] | None:
    """The ``parts`` of one candidate's ``content``, ``None`` if absent."""
    content = candidate.get("content")
    if content is None:
        return None
    if not is_json_mapping(content):
        raise _malformed_upstream_error()
    parts = content.get("parts")
    if parts is None:
        return None
    if not is_json_list(parts):
        raise _malformed_upstream_error()
    return parts


def _candidate_finish_reason(candidate: Mapping[str, JsonValue] | None) -> str | None:
    if candidate is None:
        return None
    finish_reason = candidate.get("finishReason")
    return finish_reason if isinstance(finish_reason, str) and finish_reason else None


def _blocked_reason(response: Mapping[str, JsonValue]) -> str | None:
    """The ``promptFeedback.blockReason`` of one response, ``None`` if unblocked."""
    prompt_feedback = response.get("promptFeedback")
    if not is_json_mapping(prompt_feedback):
        return None
    block_reason = prompt_feedback.get("blockReason")
    return block_reason if isinstance(block_reason, str) and block_reason else None


def _terminal_state(finish_reason: str | None, blocked_reason: str | None) -> tuple[str, str, str | None]:
    """``(terminal event type, status, incomplete reason)`` for one outcome."""
    if blocked_reason or (finish_reason and finish_reason.upper() in _CONTENT_FILTER_FINISH_REASONS):
        return "response.incomplete", "incomplete", _CONTENT_FILTER_INCOMPLETE_REASON
    if finish_reason and finish_reason.upper() == _FINISH_MAX_TOKENS:
        return "response.incomplete", "incomplete", _MAX_OUTPUT_TOKENS_INCOMPLETE_REASON
    return "response.completed", "completed", None


def _serialized_function_args(args: Mapping[str, JsonValue]) -> str:
    return json.dumps(dict(args), ensure_ascii=False, separators=(",", ":"))


def _mint_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def project_code_assist_completion(
    wrapped: Mapping[str, JsonValue],
    *,
    public_model: str,
    upstream_status_code: int,
    response_id: str | None = None,
    created_at: int | None = None,
) -> SourceResponsesCompletion:
    """One wrapped non-streaming Code Assist response as a complete Responses object.

    ``public_model`` is the public ``gemini/<slug>`` id the client addressed;
    it is what the projected response reports (the upstream ``modelVersion``
    never leaks). ``upstream_status_code`` is the transport's HTTP status for
    the request-log row. A wrapped frame without a decodable ``response``, a
    candidate shape this adapter cannot read or an output part it cannot
    project raises the fixed ``invalid_upstream_response`` error -- never a
    synthesized empty success.
    """
    response = _wrapped_response(wrapped)
    if response is None:
        raise _malformed_upstream_error()
    candidate = _primary_candidate(response)
    parts = _candidate_parts(candidate) if candidate is not None else None
    blocked_reason = _blocked_reason(response)
    if parts is None and blocked_reason is None:
        raise _malformed_upstream_error()
    items = _completion_output_items(parts or [])
    usage_metadata = response.get("usageMetadata")
    has_usage = is_json_mapping(usage_metadata) and _has_usage_counts(usage_metadata)
    usage = usage_from_code_assist_usage_metadata(usage_metadata if has_usage else None)
    finish_reason = _candidate_finish_reason(candidate)
    terminal_type, status, incomplete_reason = _terminal_state(finish_reason, blocked_reason)
    payload = _responses_payload(
        response_id=response_id or _mint_id("resp"),
        created_at=created_at if created_at is not None else int(time.time()),
        status=status,
        public_model=public_model,
        items=items,
        usage=_responses_usage_payload(usage_metadata) if has_usage else None,
        incomplete_reason=incomplete_reason,
    )
    return SourceResponsesCompletion(
        payload=payload,
        usage=usage,
        timings=None,
        upstream_status_code=upstream_status_code,
    )


def _completion_output_items(parts: list[JsonValue]) -> list[JsonValue]:
    """The closed Responses output items of one candidate's parts, in order."""
    items: list[JsonValue] = []
    open_kind: str | None = None
    open_texts: list[str] = []
    open_id = ""
    for part in parts:
        if not is_json_mapping(part):
            raise _malformed_upstream_error()
        kind = _output_part_kind(part)
        if kind == "thought":
            text = part.get("text")
            if not isinstance(text, str) or not text:
                continue
            if open_kind not in (None, "reasoning"):
                items.append(_closed_item(open_kind, open_id, open_texts))
                open_kind, open_texts, open_id = None, [], ""
            if open_kind is None:
                open_kind, open_texts, open_id = "reasoning", [], _mint_id("rs")
            open_texts.append(text)
            continue
        if open_kind is not None:
            items.append(_closed_item(open_kind, open_id, open_texts))
            open_kind, open_texts, open_id = None, [], ""
        if kind == "function":
            items.append(_function_call_item(part))
            continue
        if kind != "text":
            raise _malformed_upstream_error()
        text = part.get("text")
        if not isinstance(text, str) or not text:
            continue
        if open_kind is None:
            open_kind, open_texts, open_id = "message", [], _mint_id("msg")
        open_texts.append(text)
    if open_kind is not None:
        items.append(_closed_item(open_kind, open_id, open_texts))
    return items


def _output_part_kind(part: Mapping[str, JsonValue]) -> str:
    """``"thought"`` / ``"text"`` / ``"function"`` for a decodable part, else ``"unsupported"``."""
    if part.get("thought") is True:
        return "thought"
    if is_json_mapping(part.get("functionCall")):
        return "function"
    if isinstance(part.get("text"), str):
        return "text"
    return "unsupported"


def _closed_item(kind: str, item_id: str, texts: list[str]) -> dict[str, JsonValue]:
    """The closed message or reasoning output item of one continuous run."""
    if kind == "message":
        return {
            "type": "message",
            "id": item_id,
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "".join(texts), "annotations": []}],
        }
    return {
        "type": "reasoning",
        "id": item_id,
        "summary": [{"type": "summary_text", "text": "".join(texts)}],
    }


def _function_call_item(part: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The closed ``function_call`` output item of one native ``functionCall`` part."""
    function_call = part["functionCall"]
    if not is_json_mapping(function_call):
        raise _malformed_upstream_error()
    name = function_call.get("name")
    if not isinstance(name, str) or not name:
        raise _malformed_upstream_error()
    call_id = function_call.get("id")
    if not isinstance(call_id, str) or not call_id:
        call_id = _mint_id("call")
    args = function_call.get("args")
    arguments = _serialized_function_args(args) if is_json_mapping(args) else "{}"
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        "status": "completed",
    }


def _responses_payload(
    *,
    response_id: str,
    created_at: int,
    status: str,
    public_model: str,
    items: list[JsonValue],
    usage: dict[str, JsonValue] | None,
    incomplete_reason: str | None,
) -> dict[str, JsonValue]:
    """The Responses object of one projected outcome; the public model is preserved."""
    output_text_parts: list[str] = []
    for item in items:
        if not is_json_mapping(item) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not is_json_list(content):
            continue
        for part in content:
            if not is_json_mapping(part) or part.get("type") != "output_text":
                continue
            part_text = part.get("text")
            if isinstance(part_text, str):
                output_text_parts.append(part_text)
    payload: dict[str, JsonValue] = {
        "id": response_id,
        "object": "response",
        "created_at": created_at,
        "status": status,
        "model": public_model,
        "output": items,
        "output_text": "".join(output_text_parts),
    }
    if incomplete_reason is not None:
        payload["incomplete_details"] = {"reason": incomplete_reason}
    if usage is not None:
        payload["usage"] = usage
    return payload


class GeminiResponsesStreamProjector:
    """Wrapped Code Assist SSE frames in, canonical Responses SSE frames out.

    The pure core of the serving seam: the parent opener feeds every wrapped
    ``{response, traceId}`` frame the transport parsed and yields the
    returned frames to the client (each through
    ``SourceStreamUsageParser.feed`` before it is handed over, exactly like
    the Cursor adapter), then calls :meth:`finish` at upstream EOF and wraps
    the whole loop in a ``SourceStreamTransport`` latch. Every event list is
    complete and ordered -- a frame's events are built before any is
    returned -- so a mid-frame failure leaves the client with nothing.

    Projection discipline: ``response.created`` precedes everything; one
    message item per continuous text run, one reasoning item per continuous
    thought run and one self-contained ``function_call`` item per native
    ``functionCall`` part; ``output_index`` increments across items in
    emission order, ``content_index`` / ``summary_index`` are per-item; item
    ids are minted once and reused across every event of that item; the
    public model is preserved on every response object; the last
    ``usageMetadata`` snapshot wins (Gemini usage frames are cumulative).
    """

    __slots__ = (
        "_blocked_reason",
        "_closed_items",
        "_created_at",
        "_finish_reason",
        "_open_id",
        "_open_index",
        "_open_kind",
        "_open_texts",
        "_public_model",
        "_response_id",
        "_response_started",
        "_saw_response",
        "_usage_metadata",
    )

    def __init__(
        self,
        *,
        public_model: str,
        response_id: str | None = None,
        created_at: int | None = None,
    ) -> None:
        self._public_model = public_model
        self._response_id = response_id or _mint_id("resp")
        self._created_at = created_at if created_at is not None else int(time.time())
        self._response_started = False
        self._saw_response = False
        self._finish_reason: str | None = None
        self._blocked_reason: str | None = None
        self._usage_metadata: dict[str, JsonValue] | None = None
        self._open_kind: str | None = None
        self._open_index = 0
        self._open_id = ""
        self._open_texts: list[str] = []
        self._closed_items: list[JsonValue] = []

    @property
    def usage(self) -> SourceUsage | None:
        """The last ``usageMetadata`` snapshot, decoded; ``None`` before any arrives."""
        return usage_from_code_assist_usage_metadata(self._usage_metadata)

    def feed(self, wrapped: Mapping[str, JsonValue]) -> list[str]:
        """The canonical Responses SSE frames of one wrapped upstream frame.

        Raises the fixed ``invalid_upstream_response`` error for a frame this
        adapter cannot decode; a frame without a ``response`` mapping is
        tolerated as bookkeeping (nothing is projected from it).
        """
        response = _wrapped_response(wrapped)
        if response is None:
            return []
        events: list[str] = [self._created_event()] if not self._response_started else []
        self._response_started = True
        self._saw_response = True

        usage_metadata = response.get("usageMetadata")
        if is_json_mapping(usage_metadata) and _has_usage_counts(usage_metadata):
            self._usage_metadata = dict(usage_metadata)
        blocked_reason = _blocked_reason(response)
        if blocked_reason is not None:
            self._blocked_reason = blocked_reason

        candidate = _primary_candidate(response)
        finish_reason = _candidate_finish_reason(candidate)
        if finish_reason is not None:
            self._finish_reason = finish_reason
        parts = _candidate_parts(candidate) if candidate is not None else None
        for part in parts or []:
            if not is_json_mapping(part):
                raise _malformed_upstream_error()
            events.extend(self._project_part(part))
        return events

    def finish(self) -> list[str]:
        """The terminal frames at upstream EOF, or the truncation refusal.

        A stream that never produced a Code Assist response, or produced
        content without ever receiving a terminal result (a truncation),
        raises the fixed ``invalid_upstream_response`` error instead of a
        synthesized success. Idempotent: a finished projector yields nothing.
        """
        if not self._response_started:
            return []
        if not self._saw_response:
            raise _forwarding_error(502, _INVALID_UPSTREAM_RESPONSE_CODE, _TRUNCATED_BEFORE_RESPONSE_MESSAGE)
        if self._finish_reason is None and self._blocked_reason is None:
            raise _forwarding_error(502, _INVALID_UPSTREAM_RESPONSE_CODE, _TRUNCATED_WITHOUT_TERMINAL_MESSAGE)
        events = self._close_open_item()
        terminal_type, status, incomplete_reason = _terminal_state(self._finish_reason, self._blocked_reason)
        payload = _responses_payload(
            response_id=self._response_id,
            created_at=self._created_at,
            status=status,
            public_model=self._public_model,
            items=self._closed_items,
            usage=_responses_usage_payload(self._usage_metadata) if self._usage_metadata is not None else None,
            incomplete_reason=incomplete_reason,
        )
        events.append(format_sse_event({"type": terminal_type, "response": payload}))
        self._response_started = False
        return events

    # -- projection internals --------------------------------------------------

    def _created_event(self) -> str:
        response: dict[str, JsonValue] = {
            "id": self._response_id,
            "object": "response",
            "created_at": self._created_at,
            "status": "in_progress",
            "model": self._public_model,
            "output": [],
        }
        return format_sse_event({"type": "response.created", "response": response})

    def _project_part(self, part: Mapping[str, JsonValue]) -> list[str]:
        kind = _output_part_kind(part)
        if kind == "unsupported":
            raise _malformed_upstream_error()
        events: list[str] = []
        if kind == "thought":
            text = part.get("text")
            if not isinstance(text, str) or not text:
                return []
            if self._open_kind != "reasoning":
                events.extend(self._close_open_item())
                self._open_kind = "reasoning"
                self._open_index = len(self._closed_items)
                self._open_id = _mint_id("rs")
                self._open_texts = []
                events.append(
                    format_sse_event(
                        {
                            "type": "response.output_item.added",
                            "output_index": self._open_index,
                            "item": {"id": self._open_id, "type": "reasoning", "summary": []},
                        }
                    )
                )
                events.append(
                    format_sse_event(
                        {
                            "type": "response.reasoning_summary_part.added",
                            "item_id": self._open_id,
                            "output_index": self._open_index,
                            "summary_index": _REASONING_SUMMARY_INDEX,
                            "part": {"type": "summary_text", "text": ""},
                        }
                    )
                )
            self._open_texts.append(text)
            events.append(
                format_sse_event(
                    {
                        "type": "response.reasoning_summary_text.delta",
                        "item_id": self._open_id,
                        "output_index": self._open_index,
                        "summary_index": _REASONING_SUMMARY_INDEX,
                        "delta": text,
                    }
                )
            )
            return events
        if kind == "function":
            events.extend(self._close_open_item())
            events.extend(self._function_call_events(part))
            return events
        text = part.get("text")
        if not isinstance(text, str) or not text:
            return []
        if self._open_kind != "message":
            events.extend(self._close_open_item())
            self._open_kind = "message"
            self._open_index = len(self._closed_items)
            self._open_id = _mint_id("msg")
            self._open_texts = []
            events.append(
                format_sse_event(
                    {
                        "type": "response.output_item.added",
                        "output_index": self._open_index,
                        "item": {
                            "id": self._open_id,
                            "type": "message",
                            "role": "assistant",
                            "status": "in_progress",
                            "content": [],
                        },
                    }
                )
            )
            events.append(
                format_sse_event(
                    {
                        "type": "response.content_part.added",
                        "item_id": self._open_id,
                        "output_index": self._open_index,
                        "content_index": _MESSAGE_CONTENT_INDEX,
                        "part": {"type": "output_text", "text": "", "annotations": []},
                    }
                )
            )
        self._open_texts.append(text)
        events.append(
            format_sse_event(
                {
                    "type": "response.output_text.delta",
                    "item_id": self._open_id,
                    "output_index": self._open_index,
                    "content_index": _MESSAGE_CONTENT_INDEX,
                    "delta": text,
                }
            )
        )
        return events

    def _function_call_events(self, part: Mapping[str, JsonValue]) -> list[str]:
        """Added / arguments delta+done / item done for one complete native call.

        The official client only knows complete ``args`` objects (no streamed
        argument fragments), so each ``functionCall`` part is one finished
        item; the arguments string rides as a single delta when non-empty.
        """
        item = _function_call_item(part)
        call_id = item["call_id"]
        item_id = item["id"]
        arguments = item["arguments"]
        events = [
            format_sse_event(
                {
                    "type": "response.output_item.added",
                    "output_index": len(self._closed_items),
                    "item": {
                        "id": item_id,
                        "type": "function_call",
                        "call_id": call_id,
                        "name": item["name"],
                        "arguments": "",
                        "status": "in_progress",
                    },
                }
            )
        ]
        if arguments not in ("", "{}"):
            events.append(
                format_sse_event(
                    {
                        "type": "response.function_call_arguments.delta",
                        "item_id": item_id,
                        "output_index": len(self._closed_items),
                        "delta": arguments,
                    }
                )
            )
        events.append(
            format_sse_event(
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": item_id,
                    "output_index": len(self._closed_items),
                    "arguments": arguments,
                }
            )
        )
        events.append(
            format_sse_event(
                {"type": "response.output_item.done", "output_index": len(self._closed_items), "item": item}
            )
        )
        self._closed_items.append(item)
        return events

    def _close_open_item(self) -> list[str]:
        """The closing frames of the in-flight message or reasoning item, if any."""
        if self._open_kind is None:
            return []
        kind, item_id, texts, index = self._open_kind, self._open_id, self._open_texts, self._open_index
        self._open_kind, self._open_id, self._open_texts = None, "", []
        item = _closed_item(kind, item_id, texts)
        events: list[str] = []
        if kind == "message":
            events.append(
                format_sse_event(
                    {
                        "type": "response.output_text.done",
                        "item_id": item_id,
                        "output_index": index,
                        "content_index": _MESSAGE_CONTENT_INDEX,
                        "text": "".join(texts),
                    }
                )
            )
            events.append(
                format_sse_event(
                    {
                        "type": "response.content_part.done",
                        "item_id": item_id,
                        "output_index": index,
                        "content_index": _MESSAGE_CONTENT_INDEX,
                        "part": {"type": "output_text", "text": "".join(texts), "annotations": []},
                    }
                )
            )
        else:
            events.append(
                format_sse_event(
                    {
                        "type": "response.reasoning_summary_text.done",
                        "item_id": item_id,
                        "output_index": index,
                        "summary_index": _REASONING_SUMMARY_INDEX,
                        "text": "".join(texts),
                    }
                )
            )
            events.append(
                format_sse_event(
                    {
                        "type": "response.reasoning_summary_part.done",
                        "item_id": item_id,
                        "output_index": index,
                        "summary_index": _REASONING_SUMMARY_INDEX,
                        "part": {"type": "summary_text", "text": "".join(texts)},
                    }
                )
            )
        events.append(format_sse_event({"type": "response.output_item.done", "output_index": index, "item": item}))
        self._closed_items.append(item)
        return events
