from __future__ import annotations

import re
from base64 import b64decode
from io import BytesIO
from threading import get_ident

import pytest
from anyio import CapacityLimiter
from PIL import Image
from pydantic import ValidationError

from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.model_sources.gemini_tools import gemini_message
from app.modules.proxy import gemini_label

pytestmark = pytest.mark.unit


def _parts(request: ResponsesRequest) -> tuple[JsonValue, str]:
    assert isinstance(request.input, list)
    [message] = request.input
    assert is_json_mapping(message) and message["role"] == "user"
    content = message["content"]
    assert isinstance(content, list)
    prompt, inline_image = content
    assert is_json_mapping(inline_image) and inline_image["type"] == "input_image"
    url = inline_image["image_url"]
    assert isinstance(url, str)
    return prompt, url


@pytest.mark.parametrize("stream", [False, True])
async def test_make_label_request(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    monkeypatch.setattr(gemini_label, "_new_label", lambda: "R7P4")
    event_loop_thread = get_ident()
    limiter = CapacityLimiter(1)
    render_label = gemini_label._render_label

    def render_on_worker(label: str) -> str:
        assert get_ident() != event_loop_thread
        assert limiter.borrowed_tokens == 1
        return render_label(label)

    monkeypatch.setattr(gemini_label, "image_worker_limiter", lambda: limiter)
    monkeypatch.setattr(gemini_label, "_render_label", render_on_worker)

    request, expected = await gemini_label.make_label_request("gemini/example", stream=stream)

    assert isinstance(request, ResponsesRequest)
    assert expected == "R7P4"
    assert request.model == "gemini/example"
    assert request.stream is stream
    assert request.store is False
    assert request.tools == []
    assert request.model_extra == {"max_output_tokens": 128}
    assert expected not in request.instructions
    prompt, image_url = _parts(request)
    assert prompt == {
        "type": "input_text",
        "text": "Read the label in the image. Return only the label, preserving case.",
    }
    header, encoded = image_url.split(",", 1)
    assert header == "data:image/png;base64"
    with Image.open(BytesIO(b64decode(encoded, validate=True))) as image:
        assert image.format == "PNG"
        assert image.mode == "RGB"
        assert image.size == (400, 128)
        assert image.info == {}
        assert image.getextrema() == ((0, 255), (0, 255), (0, 255))

    monkeypatch.setattr(gemini_label, "_new_label", lambda: "WWWWW")
    next_request, next_expected = await gemini_label.make_label_request("gemini/example", stream=stream)
    assert next_expected == "WWWWW"
    next_prompt, next_url = _parts(next_request)
    assert next_prompt == prompt and next_url != image_url
    with Image.open(BytesIO(b64decode(next_url.split(",", 1)[1]))) as image:
        bbox = image.convert("L").point(lambda value: 255 - value).getbbox()
        assert bbox is not None
        left, top, right, bottom = bbox
        assert 0 < left < right < image.width
        assert 0 < top < bottom < image.height


async def test_make_label_request_validates_model() -> None:
    with pytest.raises(ValidationError, match="model"):
        await gemini_label.make_label_request("", stream=False)


def test_new_label_is_short_uppercase_alphanumeric() -> None:
    assert re.fullmatch(r"[A-Z0-9]{4,5}", gemini_label._new_label())


@pytest.mark.parametrize("text", ["R7P4", " \tR7P4\r\n"])
def test_matches_label_accepts_exact_completed_text(text: str) -> None:
    payload: dict[str, JsonValue] = {
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": [gemini_message(text, "msg_1")],
    }
    assert gemini_label.matches_label(payload, "R7P4")


@pytest.mark.parametrize("text", ["r7p4", "R7P9", "R7 P4", "'R7P4'", "The label is R7P4."])
def test_matches_label_rejects_nonexact_text(text: str) -> None:
    assert not gemini_label.matches_label({"status": "completed", "output": [gemini_message(text, "msg_1")]}, "R7P4")


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "in_progress"},
        {"status": "incomplete"},
        {"status": "failed"},
        {"error": {"code": "upstream_error"}},
        {"incomplete_details": {"reason": "max_output_tokens"}},
        {"output": []},
        {"output": "R7P4"},
        {"output": ["R7P4"]},
        {"output": [gemini_message("R7P4", "msg_1"), {"type": "function_call"}]},
    ],
)
def test_matches_label_rejects_invalid_response(overrides: dict[str, JsonValue]) -> None:
    payload: dict[str, JsonValue] = {"status": "completed", "output": [gemini_message("R7P4", "msg_1")]}
    payload.update(overrides)
    assert not gemini_label.matches_label(payload, "R7P4")


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "function_call"},
        {"role": "user"},
        {"status": "in_progress"},
        {"status": None},
        {"content": []},
        {"content": "R7P4"},
        {"content": [{"type": "refusal", "text": "R7P4"}]},
        {"content": [{"type": "output_text", "text": 1234}]},
        {"content": [{"type": "output_text", "text": "R7P4"}, {"type": "output_text", "text": ""}]},
    ],
)
def test_matches_label_rejects_invalid_message(overrides: dict[str, JsonValue]) -> None:
    message = {**gemini_message("R7P4", "msg_1"), **overrides}
    assert not gemini_label.matches_label({"status": "completed", "output": [message]}, "R7P4")
