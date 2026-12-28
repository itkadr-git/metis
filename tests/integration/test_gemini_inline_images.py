import base64
import json
from datetime import datetime
from io import BytesIO

import httpx
import pytest
from aiohttp import web
from PIL import Image, ImageDraw

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.db.models import ModelSource, ModelSourceModel
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.forwarding import SourceUsageHolder
from app.modules.model_sources.gemini_projection import GeminiResponsesProjector
from app.modules.model_sources.gemini_tools import GeminiToolHistory, GeminiToolScope
from app.modules.proxy.gemini_input import prepare_gemini_request
from tests.integration.model_source_helpers import stub_source_upstreams

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_SIZE = (80, 48)


def _label(label: str) -> Image.Image:
    image = Image.new("RGB", _SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"
    draw.text((5, 5), label, fill="black", font_size=32)
    return image


def _encode(image: Image.Image, fmt: str, *, next_frame: Image.Image | None = None) -> bytes:
    with BytesIO() as data:
        if next_frame is None:
            image.save(data, fmt)
            return data.getvalue()
        image.save(data, fmt, save_all=True, append_images=[next_frame], duration=60)
        return data.getvalue()[:-12]  # Damage frame two without truncating frame zero.


def _data_url(fmt: str, data: bytes) -> str:
    return f"data:image/{fmt};base64,{base64.b64encode(data).decode('ascii')}"


@pytest.mark.parametrize("route", ["native", "v1", "v1_messages"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_gemini_inline_images_roundtrip(route: str, stream: bool) -> None:
    scope = GeminiToolScope(
        owner=ServingOwner.from_grant("gemini", "acc", datetime(2026, 1, 1), b"fixture", "project"),
        api_key_id="key",
        access_scope=b"access",
        source_id="source",
        public_model="gemini/example",
        upstream_model="example",
        session_id="local-session-marker",
    )
    mapping = ModelSourceModel(
        model=scope.public_model,
        is_enabled=True,
        supports_vision=True,
        supports_streaming=True,
        raw_metadata_json=json.dumps({"upstream_model": scope.upstream_model}),
    )
    source = ModelSource(
        id=scope.source_id, kind="gemini_subscription", is_enabled=True, supports_responses=True, models=[mapping]
    )
    with _label("R7") as r7, _label("P4") as p4:
        labels = {r7.tobytes(): "R7", p4.tobytes(): "P4"}
        pngs = {"R7": _encode(r7, "PNG"), "P4": _encode(p4, "PNG")}
        gif = _encode(r7, "GIF", next_frame=p4)

    def image_message(url: str) -> JsonValue:
        if route == "v1_messages":
            image: JsonValue = {"type": "image_url", "image_url": {"url": url, "detail": "auto"}}
            text_type = "text"
        else:
            image = {"type": "input_image", "image_url": url, "detail": "auto"}
            text_type = "input_text"
        return {
            "role": "user",
            "content": [
                {"type": text_type, "text": "Read"},
                image,
                {"type": text_type, "text": "Reply with the label"},
            ],
        }

    def normalize(*items: JsonValue) -> ResponsesRequest:
        field = "messages" if route == "v1_messages" else "input"
        payload = {"model": scope.public_model, "instructions": "", field: list(items), "stream": stream}
        if route == "native":
            return ResponsesRequest.model_validate(payload)
        return V1ResponsesRequest.model_validate(payload).to_responses_request()

    first = image_message(_data_url("png", pngs["R7"]))
    replacement = image_message(_data_url("png", pngs["P4"]))
    question = {"role": "user", "content": "What did the image say?"}
    r7_parts = ("user", [{"text": "Read"}, {"image": "R7"}, {"text": "Reply with the label"}])
    p4_parts = ("user", [{"text": "Read"}, {"image": "P4"}, {"text": "Reply with the label"}])
    follow_up = [("model", [{"text": "R7"}]), ("user", [{"text": "What did the image say?"}])]
    expected = [
        [r7_parts],
        [r7_parts, *follow_up],
        [r7_parts, *follow_up, p4_parts],
        [p4_parts, *follow_up],
        [r7_parts],
    ]
    posts = 0
    endpoint = "streamGenerateContent" if stream else "generateContent"

    async def provider(request: web.Request) -> web.Response:
        nonlocal posts
        assert request.method == "POST"
        posts += 1
        assert request.path == f"/v1/models/{scope.upstream_model}:{endpoint}"
        assert request.query.get("alt") == ("sse" if stream else None)
        native = await request.json()
        assert not native.get("tools")
        observed = []
        found = []
        for content in native["contents"]:
            parts = []
            for part in content["parts"]:
                if "inlineData" not in part:
                    parts.append(part)
                    continue
                (key,) = part
                assert key == "inlineData"
                inline = part[key]
                assert inline.keys() == {"mimeType", "data"} and inline["mimeType"] == "image/png"
                data = base64.b64decode(inline["data"], validate=True)
                with Image.open(BytesIO(data)) as decoded, decoded.convert("RGB") as rgb:
                    assert (decoded.format, decoded.size) == ("PNG", _SIZE)
                    label = labels[rgb.tobytes()]
                if posts < len(expected):
                    assert data == pngs[label]
                parts.append({"image": label})
                found.append(label)
            observed.append((content["role"], parts))
        assert observed == expected[posts - 1]
        content: dict[str, JsonValue] = {"role": "model", "parts": [{"text": ", ".join(found)}]}
        if stream:
            frames = format_sse_event({"candidates": [{"content": content}]})
            frames += format_sse_event({"candidates": [{"finishReason": "STOP"}]})
            return web.Response(text=frames, content_type="text/event-stream")
        return web.json_response({"candidates": [{"content": content, "finishReason": "STOP"}]})

    history = GeminiToolHistory()
    async with stub_source_upstreams() as start, httpx.AsyncClient(trust_env=False) as http:
        url = f"{await start(provider)}/models/{scope.upstream_model}:{endpoint}"

        async def project(request: ResponsesRequest) -> str:
            turn = await prepare_gemini_request(history, scope, request, source=source)
            projector = GeminiResponsesProjector(history, turn, SourceUsageHolder())
            if request.stream:
                async with http.stream("POST", url, json=turn.body, params={"alt": "sse"}) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line:
                            data = parse_sse_data_json(line)
                            assert data is not None
                            projector.feed(data)
            else:
                response = await http.post(url, json=turn.body)
                response.raise_for_status()
                projector.feed(response.json())
            projector.finish()
            final = projector.completion().payload
            assert final["status"] == "completed" and isinstance(final["output"], list)
            (message,) = final["output"]
            assert isinstance(message, dict) and message["type"] == "message" and message["role"] == "assistant"
            assert isinstance(message["content"], list)
            (part,) = message["content"]
            assert isinstance(part, dict) and part["type"] == "output_text" and isinstance(part["text"], str)
            return part["text"]

        label = await project(normalize(first))
        assert label == "R7"
        answer = {"role": "assistant", "content": label}
        assert await project(normalize(first, answer, question)) == "R7"
        assert await project(normalize(first, answer, question, replacement)) == "R7, P4"
        assert await project(normalize(replacement, answer, question)) == "P4"
        assert await project(normalize(image_message(_data_url("gif", gif)))) == "R7"
        assert posts == 5

        invalid = normalize(image_message(_data_url("gif", b"GIF89a\x00\x00\x00\x00")))
        with pytest.raises(ClientPayloadError):
            await project(invalid)
        assert posts == 5

        mapping.supports_vision = False
        disabled = normalize(first)
        with pytest.raises(ClientPayloadError):
            await project(disabled)
        assert posts == 5
