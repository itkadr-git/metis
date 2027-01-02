"""Translate signed Gemini function steps at the normalized Responses boundary."""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from app.core.clock import REAL_CLOCK, Clock
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest, validate_passthrough_depth
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.time import to_utc_naive, utcnow
from app.db.models import ModelSource
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.serving import ServingOwner
from app.modules.api_keys.service import ApiKeyData
from app.modules.model_sources.gemini_mapping import (
    GeminiImageOperation,
    GeminiMapping,
    matches_gemini_project,
    stored_gemini_mapping,
)
from app.modules.model_sources.gemini_pricing import GeminiImageRates
from app.modules.model_sources.gemini_request import GeminiFunctions, gemini_request_options, message_parts
from app.modules.model_sources.grok_policy import validate_grok_function_history

GEMINI_MAX_PARTS = 4096
_MAX_OUTPUT_ITEMS = 128
_MAX_STEP_BYTES = 1024 * 1024
_MAX_HISTORY_BYTES = 16 * _MAX_STEP_BYTES


class GeminiProjectionError(ValueError):
    def __init__(self) -> None:
        super().__init__("Gemini did not return a complete, supported function step.")


def _invalid(param: str = "input") -> ClientPayloadError:
    return ClientPayloadError(
        "The Gemini tool history is incomplete, unsupported or unavailable for this conversation.",
        code="invalid_tool_call_history",
        param=param,
    )


def _encoded(value: JsonValue) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


@dataclass(frozen=True, slots=True, repr=False)
class GeminiToolScope:
    owner: ServingOwner
    api_key_id: str
    access_scope: bytes
    source_id: str
    public_model: str
    upstream_model: str
    session_id: str

    def conversation_ref(self) -> str:
        fields = (
            self.session_id,
            self.api_key_id,
            self.access_scope.hex(),
            self.source_id,
            self.public_model,
            self.upstream_model,
        )
        identity = json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return "gemini_" + sha256(b"metis:gemini:conversation:v1\0" + identity).hexdigest()

    @staticmethod
    def permits_model(key: ApiKeyData, owner: ServingOwner, public_model: str) -> bool:
        return (
            key.is_active
            and (key.expires_at is None or to_utc_naive(key.expires_at) > utcnow())
            and (not key.allowed_models or public_model in key.allowed_models)
            and (not key.enforced_model or key.enforced_model == public_model)
            and (not key.account_assignment_scope_enabled or owner.account_key in key.assigned_account_ids)
        )

    @classmethod
    def permits(cls, key: ApiKeyData, owner: ServingOwner, source_id: str, public_model: str) -> bool:
        return (
            key.source_assignment_scope_enabled
            and source_id in key.assigned_source_ids
            and cls.permits_model(key, owner, public_model)
        )

    @classmethod
    def for_key(
        cls,
        key: ApiKeyData,
        *,
        owner: ServingOwner,
        key_generation: bytes,
        source_id: str,
        public_model: str,
        upstream_model: str,
        session_id: str,
    ) -> GeminiToolScope:
        if not key_generation or not cls.permits(key, owner, source_id, public_model):
            raise _invalid("model")
        assignments = (
            key_generation.hex(),
            sorted(set(key.assigned_source_ids)),
            sorted(set(key.assigned_account_ids)) if key.account_assignment_scope_enabled else None,
            sorted(set(key.allowed_models or [])),
            key.enforced_model,
        )
        access = json.dumps(assignments, separators=(",", ":")).encode("ascii")
        return cls(owner, key.id, sha256(access).digest(), source_id, public_model, upstream_model, session_id)

    def require_mapping(
        self,
        source: ModelSource,
        *,
        stream: bool,
        vision: bool,
        tools: bool,
        image_operation: GeminiImageOperation | None = None,
    ) -> GeminiMapping:
        rows = [entry for entry in source.models if entry.model == self.public_model]
        mapping = stored_gemini_mapping(rows[0]) if len(rows) == 1 and rows[0].is_enabled else None
        if (
            self.owner.provider_key != ProviderKey.GEMINI.value
            or not self.owner.provider_project_id
            or source.id != self.source_id
            or not matches_gemini_project(source, self.owner.provider_project_id)
            or not source.is_enabled
            or mapping is None
            or mapping.upstream != self.upstream_model
            or (stream and not mapping.public.streaming)
            or (tools and not mapping.public.tools)
            or (vision and not mapping.public.vision)
            or (image_operation is not None and not mapping.public.permits_image(image_operation))
        ):
            raise ClientPayloadError(
                "The selected Gemini model is unavailable for this input.",
                param="model",
                code="gemini_image_unsupported"
                if image_operation
                else ("gemini_vision_unsupported" if vision else "gemini_model_unavailable"),
            )
        return mapping


@dataclass(frozen=True, slots=True, repr=False)
class GeminiToolTurn:
    scope: GeminiToolScope
    _issuer: object
    _parents: frozenset[str]
    _body: bytes
    prefix: bytes
    functions: GeminiFunctions
    parallel: bool
    stream: bool
    vision: bool
    requires_tools: bool
    image_operation: GeminiImageOperation | None = None
    image_rates: GeminiImageRates | None = None

    @property
    def json_bytes(self) -> bytes:
        return self._body

    @property
    def body(self) -> dict[str, JsonValue]:
        return json.loads(self._body)

    @property
    def contents(self) -> list[dict[str, JsonValue]]:
        return json.loads(self._body)["contents"]


@dataclass(frozen=True, slots=True, repr=False)
class _Binding:
    scope: GeminiToolScope
    prefix: bytes
    native: bytes
    public: bytes
    expires: float

    @property
    def size(self) -> int:
        return len(self.native) + len(self.public)


@dataclass(slots=True, repr=False)
class GeminiToolStep:
    _issuer: object
    _parents: frozenset[str]
    _first_call: str
    _binding: _Binding
    _consumed: bool = False

    @property
    def output(self) -> list[dict[str, JsonValue]]:
        return json.loads(self._binding.public)


def gemini_message(text: str, item_id: str) -> dict[str, JsonValue]:
    return {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "id": item_id,
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _project(
    turn: GeminiToolTurn, data: Mapping[str, JsonValue], first_message_id: str | None
) -> tuple[str, bytes, bytes]:
    candidates = data.get("candidates")
    feedback = data.get("promptFeedback")
    if "error" in data or (is_json_mapping(feedback) and feedback.get("blockReason")):
        raise GeminiProjectionError()
    if not isinstance(candidates, list) or len(candidates) != 1 or not is_json_mapping(candidate := candidates[0]):
        raise GeminiProjectionError()
    content = candidate.get("content")
    if candidate.get("finishReason") != "STOP" or not is_json_mapping(content) or content.get("role") != "model":
        raise GeminiProjectionError()
    parts = content.get("parts")
    if set(content) != {"role", "parts"} or not isinstance(parts, list) or len(parts) > GEMINI_MAX_PARTS:
        raise GeminiProjectionError()
    validate_passthrough_depth(parts)
    native = _encoded(content)
    if len(native) > _MAX_STEP_BYTES:
        raise GeminiProjectionError()
    output: list[JsonValue] = []
    seen: set[str] = set()
    first_call = None
    texts: list[str] = []

    def flush_text() -> None:
        if texts:
            if len(output) >= _MAX_OUTPUT_ITEMS:
                raise GeminiProjectionError()
            item_id = first_message_id if not output and first_message_id else f"msg_{uuid4().hex}"
            output.append(gemini_message("".join(texts), item_id))
            texts.clear()

    for part in parts:
        if not is_json_mapping(part):
            raise GeminiProjectionError()
        sig = part.get("thoughtSignature")
        if "thoughtSignature" in part and (not isinstance(sig, str) or not sig.strip()):
            raise GeminiProjectionError()
        fields = set(part) - {"thoughtSignature"}
        if fields in ({"text"}, {"text", "thought"}) and isinstance(text := part["text"], str):
            if part.get("thought", False) is not False:
                raise GeminiProjectionError()
            if text:
                texts.append(text)
            continue
        flush_text()
        if len(output) >= _MAX_OUTPUT_ITEMS:
            raise GeminiProjectionError()
        if fields != {"functionCall"} or not is_json_mapping(call := part["functionCall"]):
            raise GeminiProjectionError()
        if (first_call is None and sig is None) or (first_call is not None and not turn.parallel):
            raise GeminiProjectionError()
        name, args = call.get("name"), call.get("args", {})
        if (
            set(call) - {"name", "args", "id"}
            or not isinstance(name, str)
            or name not in turn.functions.allowed
            or not is_json_mapping(args)
        ):
            raise GeminiProjectionError()
        if "id" in call:
            native_id = call["id"]
            if not isinstance(native_id, str) or not native_id.strip() or native_id in seen:
                raise GeminiProjectionError()
            seen.add(native_id)
        call_id = f"call_{uuid4().hex}"
        first_call = first_call or call_id
        output.append(
            {
                "type": "function_call",
                "id": f"fc_{uuid4().hex}",
                "call_id": call_id,
                "name": name,
                "arguments": _encoded(args).decode(),
                "status": "completed",
            }
        )
    if first_call is None:
        raise GeminiProjectionError()
    flush_text()
    return first_call, native, _encoded(output)


def _matches(item: JsonValue, expected: Mapping[str, JsonValue]) -> bool:
    if not is_json_mapping(item):
        return False
    if item.get("id", expected["id"]) != expected["id"] or item.get("status", "completed") != "completed":
        return False
    if expected["type"] == "message":
        content = item.get("content")
        if not isinstance(content, list) or len(content) != 1 or not is_json_mapping(part := content[0]):
            return False
        item = {"type": "message", **item, "content": [{"annotations": [], **part}]}
    return {"status": "completed", "id": expected["id"], **item} == expected


def _result_text(output: JsonValue, index: int) -> str:
    if isinstance(output, str):
        return output
    if not isinstance(output, list) or len(output) > GEMINI_MAX_PARTS:
        raise _invalid(f"input[{index}].output")
    texts: list[str] = []
    for position, part in enumerate(output):
        if (
            not is_json_mapping(part)
            or part.keys() != {"type", "text"}
            or part["type"] != "input_text"
            or not isinstance(text := part["text"], str)
        ):
            raise _invalid(f"input[{index}].output[{position}]")
        texts.append(text)
    return "".join(texts)


def _replay(
    binding: _Binding, items: list[JsonValue], index: int
) -> tuple[dict[str, JsonValue], dict[str, JsonValue], int]:
    expected: list[dict[str, JsonValue]] = json.loads(binding.public)
    model: dict[str, JsonValue] = json.loads(binding.native)
    parts = model["parts"]
    assert isinstance(parts, list)
    public_ids: list[str] = []
    for item in expected:
        if index >= len(items) or not _matches(items[index], item):
            raise _invalid(f"input[{index}]")
        if item["type"] == "function_call":
            assert isinstance(item["call_id"], str)
            public_ids.append(item["call_id"])
        index += 1
    native_calls = [part["functionCall"] for part in parts if is_json_mapping(part) and "functionCall" in part]
    calls: dict[str, Mapping[str, JsonValue]] = {}
    for call_id, function in zip(public_ids, native_calls, strict=True):
        assert is_json_mapping(function)
        calls[call_id] = function
    results: dict[str, str] = {}
    for _ in calls:
        result = items[index] if index < len(items) else None
        if (
            not is_json_mapping(result)
            or result.get("type") != "function_call_output"
            or set(result) - {"type", "call_id", "output", "status", "id"}
            or result.get("status", "completed") != "completed"
            or not isinstance(call_id := result.get("call_id"), str)
            or call_id not in calls
            or call_id in results
        ):
            raise _invalid(f"input[{index}]")
        results[call_id] = _result_text(result.get("output"), index)
        index += 1
    responses: list[JsonValue] = []
    for call_id, call in calls.items():
        response: dict[str, JsonValue] = {"name": call["name"], "response": {"result": results[call_id]}}
        if "id" in call:
            response["id"] = call["id"]
        responses.append({"functionResponse": response})
    return model, {"role": "user", "parts": responses}, index


def _history_bytes(value: JsonValue) -> bytes:
    try:
        return _encoded(value)
    except (TypeError, ValueError, RecursionError):
        raise _invalid() from None


class GeminiToolHistory:
    def __init__(
        self,
        *,
        clock: Clock = REAL_CLOCK,
        capacity: int = 4096,
        ttl_seconds: float = 1800,
        max_bytes: int = 32 * 1024 * 1024,
    ) -> None:
        if capacity <= 0 or max_bytes <= 0 or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("Gemini tool history requires positive bounds")
        self._clock = clock
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._max_bytes = max_bytes
        self._entries: OrderedDict[str, _Binding] = OrderedDict()
        self.clear()

    def clear(self) -> None:
        self._issuer = object()
        self._entries.clear()
        self._bytes = 0

    def _purge(self) -> None:
        now = self._clock.monotonic()
        # Expiry starts at projection; settlement may commit concurrent steps out of order.
        for call_id in [key for key, entry in self._entries.items() if entry.expires <= now]:
            self._bytes -= self._entries.pop(call_id).size

    def _require_live(self, issuer: object, parents: frozenset[str]) -> None:
        self._purge()
        if issuer is not self._issuer or not parents.issubset(self._entries):
            raise _invalid()

    def require_current(self, turn: GeminiToolTurn) -> None:
        self._require_live(turn._issuer, turn._parents)

    def prepare(
        self,
        scope: GeminiToolScope,
        request: ResponsesRequest,
        *,
        verified_images: Mapping[str, tuple[str, str]] | None = None,
        image_operation: GeminiImageOperation | None = None,
    ) -> GeminiToolTurn:
        owner = scope.owner
        labels = (
            scope.api_key_id,
            scope.session_id,
            scope.source_id,
            scope.upstream_model,
            scope.public_model,
            owner.account_key,
            owner.provider_project_id,
        )
        if (
            owner.provider_key != ProviderKey.GEMINI.value
            or not scope.access_scope
            or not owner.generation
            or any(not value or not value.strip() or len(value) > 1024 for value in labels)
            or request.model != scope.public_model
            or request.previous_response_id is not None
            or request.conversation is not None
        ):
            raise _invalid()
        items = request.replay_safety_input()
        if not isinstance(items, list) or not items:
            raise _invalid()
        validate_grok_function_history(items)
        fields, functions, index = gemini_request_options(request, items)
        self._purge()
        prefix = sha256(_history_bytes([fields.get("systemInstruction"), fields.get("tools")]))
        contents: list[JsonValue] = []
        parents: set[str] = set()
        size = 0
        while index < len(items):
            item = items[index]
            if not is_json_mapping(item):
                raise _invalid(f"input[{index}]")
            role = item.get("role")
            following = items[index + 1] if index + 1 < len(items) else None
            # Signed steps can start with one projected text message before the first call.
            leads_call = role == "assistant" and is_json_mapping(following) and following.get("type") == "function_call"
            if role in ("user", "assistant") and not leads_call:
                if role == "assistant" and following is None:
                    raise _invalid(f"input[{index}]")
                parts = message_parts(item, index, verified_images)
                message: dict[str, JsonValue] = {"role": "model" if role == "assistant" else "user", "parts": [*parts]}
                chunk = (message,)
                index += 1
            else:
                call = following if leads_call else item
                if not is_json_mapping(call) or call.get("type") != "function_call":
                    raise _invalid(f"input[{index}]")
                call_id = call.get("call_id")
                if not isinstance(call_id, str):
                    raise _invalid(f"input[{index}]")
                binding = self._entries.get(call_id)
                if binding is None or binding.scope != scope or binding.prefix != prefix.digest():
                    raise _invalid(f"input[{index}]")
                parents.add(call_id)
                model, result, index = _replay(binding, items, index)
                prefix.update(binding.public)
                chunk = (model, result)
            for message in chunk:
                raw = _history_bytes(message)
                size += len(raw) + 1
                if size >= _MAX_HISTORY_BYTES:
                    raise _invalid()
                contents.append(message)
                prefix.update(raw)
        if image_operation is not None:
            if (
                image_operation not in ("generation", "edit")
                or len(contents) != 1
                or fields
                or request.tools
                or parents
                or len(verified_images or {}) != int(image_operation == "edit")
            ):
                raise _invalid()
            fields["generationConfig"] = {"responseModalities": ["IMAGE"]}
        fields["contents"] = contents
        body = _history_bytes(fields)
        if len(body) > _MAX_HISTORY_BYTES:
            raise _invalid()
        return GeminiToolTurn(
            scope=scope,
            _issuer=self._issuer,
            _parents=frozenset(parents),
            _body=body,
            prefix=prefix.digest(),
            functions=functions,
            parallel=request.parallel_tool_calls is not False,
            stream=request.stream is True,
            vision=bool(verified_images) and image_operation is None,
            requires_tools=bool(request.tools or parents),
            image_operation=image_operation,
        )

    def stage(
        self, turn: GeminiToolTurn, data: Mapping[str, JsonValue], *, first_message_id: str | None = None
    ) -> GeminiToolStep:
        self._require_live(turn._issuer, turn._parents)
        try:
            first_call, native, public = _project(turn, data, first_message_id)
        except (ValueError, TypeError, RecursionError):
            raise GeminiProjectionError() from None
        binding = _Binding(turn.scope, turn.prefix, native, public, self._clock.monotonic() + self._ttl_seconds)
        required_bytes = binding.size + sum(self._entries[key].size for key in turn._parents)
        if len(turn._parents) >= self._capacity or required_bytes > self._max_bytes:
            raise GeminiProjectionError()
        return GeminiToolStep(self._issuer, turn._parents, first_call, binding)

    def commit(self, scope: GeminiToolScope, step: GeminiToolStep) -> None:
        binding = step._binding
        if step._consumed:
            raise _invalid()
        step._consumed = True
        self._require_live(step._issuer, step._parents)
        if scope != binding.scope or binding.expires <= self._clock.monotonic() or step._first_call in self._entries:
            raise _invalid()
        for parent in step._parents:
            self._entries.move_to_end(parent)
        while len(self._entries) >= self._capacity or self._bytes + binding.size > self._max_bytes:
            _, removed = self._entries.popitem(last=False)
            self._bytes -= removed.size
        self._entries[step._first_call] = binding
        self._bytes += binding.size
