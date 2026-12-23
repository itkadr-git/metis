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
