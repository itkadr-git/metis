from __future__ import annotations

from base64 import b64encode
from io import BytesIO
from secrets import choice

from anyio import to_thread
from PIL import Image, ImageDraw, ImageFont

from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.proxy.inline_images import image_worker_limiter

_ALPHABET = "ACDEFHJKMNPQRTUVWXY3479"
_PROMPT = "Read the label in the image. Return only the label, preserving case."


def _new_label() -> str:
    return "".join(choice(_ALPHABET) for _ in range(5))


def _render_label(label: str) -> str:
    with Image.new("RGB", (400, 128), "white") as image, BytesIO() as buffer:
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=72)
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
        position = ((image.width - left - right) // 2, (image.height - top - bottom) // 2)
        draw.text(position, label, fill="black", font=font)
        image.save(buffer, format="PNG")
        return "data:image/png;base64," + b64encode(buffer.getbuffer()).decode("ascii")


async def make_label_request(model: str, *, stream: bool) -> tuple[ResponsesRequest, str]:
    label = _new_label()
    image_url = await to_thread.run_sync(_render_label, label, limiter=image_worker_limiter())
    request = ResponsesRequest.model_validate(
        {
            "model": model,
            "instructions": "",
            "input": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": _PROMPT},
                        {"type": "input_image", "image_url": image_url},
                    ],
                }
            ],
            "stream": stream,
            "max_output_tokens": 128,
        }
    )
    return request, label


def matches_label(payload: dict[str, JsonValue], expected: str) -> bool:
    if payload.get("status") != "completed" or any(
        payload.get(key) is not None for key in ("error", "incomplete_details")
    ):
        return False
    output = payload.get("output")
    if not isinstance(output, list) or len(output) != 1 or not is_json_mapping(message := output[0]):
        return False
    if message.get("type") != "message" or message.get("role") != "assistant" or message.get("status") != "completed":
        return False
    content = message.get("content")
    if not isinstance(content, list) or len(content) != 1 or not is_json_mapping(part := content[0]):
        return False
    text = part.get("text")
    return part.get("type") == "output_text" and isinstance(text, str) and text.strip() == expected
