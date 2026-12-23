from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.unit


def test_cdp_input_uses_the_focused_field_without_logging_value(monkeypatch: pytest.MonkeyPatch) -> None:
    class Handler:
        path = "/type_cdp"

        def _auth(self) -> bool:
            return True

        def _body(self) -> dict[str, str]:
            return {"text": "SECRET-CODE"}

        def _send(self, code: int, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
            return code, payload

    cdp = Mock()
    fallback = Mock()
    Handler.do_POST = fallback
    fake_rb = SimpleNamespace(H=Handler, cdp=cdp, _original_do_POST=fallback)
    monkeypatch.setitem(sys.modules, "rb", fake_rb)
    spec = importlib.util.spec_from_file_location("rb_cdp_test", "deploy/login-browser/rb_cdp.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    result = module.do_POST(Handler())

    cdp.assert_called_once_with("Input.insertText", {"text": "SECRET-CODE"})
    fallback.assert_not_called()
    assert result == (200, {"ok": True})
    assert "SECRET-CODE" not in str(result)


def _load_captcha_module(monkeypatch: pytest.MonkeyPatch, cdp: Mock, mouse_click: Mock):
    class Handler:
        path = "/captcha_click"

        def _auth(self) -> bool:
            return True

        def _body(self) -> dict[str, str]:
            return {}

        def _send(self, code: int, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
            return code, payload

    fallback = Mock()
    Handler.do_POST = fallback
    fake_rb = SimpleNamespace(
        H=Handler,
        cdp=cdp,
        mouse_click=mouse_click,
        _original_do_POST=fallback,
    )
    monkeypatch.setitem(sys.modules, "rb", fake_rb)
    spec = importlib.util.spec_from_file_location("rb_cdp_captcha_test", "deploy/login-browser/rb_cdp.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module, Handler, fallback


def test_captcha_click_finds_cloudflare_inside_closed_shadow_dom(monkeypatch: pytest.MonkeyPatch) -> None:
    cdp = Mock(
        side_effect=[
            {
                "root": {
                    "children": [
                        {
                            "nodeName": "DIV",
                            "shadowRoots": [
                                {
                                    "nodeName": "#document-fragment",
                                    "children": [
                                        {
                                            "nodeName": "IFRAME",
                                            "backendNodeId": 220,
                                            "attributes": [
                                                "src",
                                                "https://challenges.cloudflare.com/turnstile/v0/api.js",
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ]
                }
            },
            {"model": {"content": [440, 466, 824, 466, 824, 531, 440, 531]}},
        ]
    )
    mouse_click = Mock()
    module, handler, fallback = _load_captcha_module(monkeypatch, cdp, mouse_click)

    result = module.do_POST(handler())

    assert result == (200, {"ok": True})
    cdp.assert_any_call("DOM.getDocument", {"depth": -1, "pierce": True})
    cdp.assert_any_call("DOM.getBoxModel", {"backendNodeId": 220})
    mouse_click.assert_called_once_with(462, 498)
    fallback.assert_not_called()


def test_captcha_click_does_not_use_stale_coordinates_when_widget_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cdp = Mock(return_value={"root": {"children": [{"nodeName": "IFRAME", "attributes": ["src", "about:blank"]}]}})
    mouse_click = Mock()
    module, handler, fallback = _load_captcha_module(monkeypatch, cdp, mouse_click)

    result = module.do_POST(handler())

    assert result == (200, {"ok": False})
    mouse_click.assert_not_called()
    fallback.assert_not_called()
