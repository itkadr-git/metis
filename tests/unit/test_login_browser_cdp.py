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
    setattr(Handler, "do_POST", fallback)
    fake_rb = SimpleNamespace(H=Handler, cdp=cdp, _original_do_POST=fallback)
    monkeypatch.setitem(sys.modules, "rb", fake_rb)
    spec = importlib.util.spec_from_file_location("rb_cdp_test", "deploy/login-browser/rb_cdp.py")
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    result = module.do_POST(Handler())

    cdp.assert_called_once_with("Input.insertText", {"text": "SECRET-CODE"})
    fallback.assert_not_called()
    assert result == (200, {"ok": True})
    assert "SECRET-CODE" not in str(result)


def _load_captcha_module(monkeypatch: pytest.MonkeyPatch, cdp: Mock, mouse_click: Mock):
    monkeypatch.delenv("YESCAPTCHA_CLIENT_KEY", raising=False)
    monkeypatch.delenv("YESCAPTCHA_API_KEY", raising=False)

    class Handler:
        path = "/captcha_click"

        def _auth(self) -> bool:
            return True

        def _body(self) -> dict[str, str]:
            return {}

        def _send(self, code: int, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
            return code, payload

    fallback = Mock()
    setattr(Handler, "do_POST", fallback)
    fake_rb = SimpleNamespace(
        H=Handler,
        cdp=cdp,
        mouse_click=mouse_click,
        do_click_text=Mock(return_value=True),
        evaluate=Mock(return_value="https://accounts.x.ai"),
        _original_do_POST=fallback,
    )
    monkeypatch.setitem(sys.modules, "rb", fake_rb)
    spec = importlib.util.spec_from_file_location("rb_cdp_captcha_test", "deploy/login-browser/rb_cdp.py")
    assert spec is not None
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


def _solver_document():
    return {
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
                                        "https://challenges.cloudflare.com/turnstile/v0/api.js?sitekey=test-site-key",
                                    ],
                                }
                            ],
                        }
                    ],
                },
                {
                    "nodeName": "INPUT",
                    "backendNodeId": 221,
                    "attributes": ["name", "cf-turnstile-response"],
                },
            ]
        }
    }


def test_yescaptcha_token_is_injected_before_login(monkeypatch: pytest.MonkeyPatch) -> None:
    def cdp_call(method, params):
        if method == "DOM.getDocument":
            return _solver_document()
        if method == "DOM.resolveNode":
            assert params == {"backendNodeId": 221}
            return {"object": {"objectId": "response-input"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"type": "undefined"}}
        raise AssertionError(method)

    cdp = Mock(side_effect=cdp_call)
    mouse_click = Mock()
    module, handler, fallback = _load_captcha_module(monkeypatch, cdp, mouse_click)
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "test-client-key")
    api = Mock(
        side_effect=[
            {"errorId": 0, "taskId": "task-1"},
            {"errorId": 0, "status": "ready", "solution": {"token": "solver-token"}},
        ]
    )
    monkeypatch.setattr(module, "_captcha_api", api)
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=Mock(), monotonic=Mock(return_value=0)))

    result = module.do_POST(handler())

    assert result == (200, {"ok": True})
    create = api.call_args_list[0].args
    assert create[0] == "createTask"
    assert create[1]["task"] == {
        "type": "TurnstileTaskProxyless",
        "websiteURL": "https://accounts.x.ai",
        "websiteKey": "test-site-key",
    }
    injection = cdp.call_args_list[-1].args[1]
    assert injection["arguments"] == [{"value": "solver-token"}]
    module.rb.do_click_text.assert_called_once_with(["log in", "sign in", "continue", "войти", "продолжить"])
    mouse_click.assert_not_called()
    fallback.assert_not_called()
    assert "solver-token" not in str(result)


def test_yescaptcha_failure_does_not_click_or_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    cdp = Mock(return_value=_solver_document())
    mouse_click = Mock()
    module, handler, _ = _load_captcha_module(monkeypatch, cdp, mouse_click)
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "test-client-key")
    api = Mock(return_value={"errorId": 1, "errorDescription": "synthetic failure"})
    monkeypatch.setattr(module, "_captcha_api", api)

    result = module.do_POST(handler())

    assert result == (200, {"ok": False})
    mouse_click.assert_not_called()
    module.rb.do_click_text.assert_not_called()
    assert "synthetic failure" not in str(result)


def test_yescaptcha_polling_stops_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    cdp = Mock(return_value=_solver_document())
    mouse_click = Mock()
    module, handler, _ = _load_captcha_module(monkeypatch, cdp, mouse_click)
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "test-client-key")
    api = Mock(
        side_effect=[
            {"errorId": 0, "taskId": "task-1"},
            {"errorId": 0, "status": "processing"},
        ]
    )
    monkeypatch.setattr(module, "_captcha_api", api)
    monkeypatch.setattr(
        module,
        "time",
        SimpleNamespace(sleep=Mock(), monotonic=Mock(side_effect=[0, 89, 90])),
    )

    result = module.do_POST(handler())

    assert result == (200, {"ok": False})
    assert api.call_count == 2
    module.rb.do_click_text.assert_not_called()
    mouse_click.assert_not_called()


def test_yescaptcha_uses_openai_signin_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    def cdp_call(method, params):
        if method == "DOM.getDocument":
            return _solver_document()
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "response-input"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"type": "undefined"}}
        raise AssertionError(method)

    cdp = Mock(side_effect=cdp_call)
    mouse_click = Mock()
    module, handler, _ = _load_captcha_module(monkeypatch, cdp, mouse_click)
    module.rb.evaluate.return_value = "https://auth.openai.com"
    monkeypatch.setenv("YESCAPTCHA_CLIENT_KEY", "test-client-key")
    api = Mock(
        side_effect=[
            {"errorId": 0, "taskId": "task-openai"},
            {"errorId": 0, "status": "ready", "solution": {"token": "solver-token"}},
        ]
    )
    monkeypatch.setattr(module, "_captcha_api", api)
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=Mock(), monotonic=Mock(return_value=0)))

    result = module.do_POST(handler())

    assert result == (200, {"ok": True})
    create = api.call_args_list[0].args
    assert create[1]["task"]["websiteURL"] == "https://auth.openai.com"
    assert create[1]["task"]["websiteKey"] == "test-site-key"
    module.rb.do_click_text.assert_called_once()
    mouse_click.assert_not_called()
