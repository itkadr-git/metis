from __future__ import annotations

import os
import signal
import sys
import threading
from urllib.parse import urlparse

import rb


def _attributes(node: dict) -> dict[str, str]:
    values = node.get("attributes") or []
    return {values[i]: values[i + 1] for i in range(0, len(values) - 1, 2)}


def _turnstile_node(node: dict):
    attributes = _attributes(node)
    if node.get("nodeName") == "IFRAME" and urlparse(attributes.get("src", "")).hostname == "challenges.cloudflare.com":
        return node.get("backendNodeId")
    for key in ("children", "shadowRoots", "contentDocument"):
        children = node.get(key)
        if isinstance(children, dict):
            children = [children]
        for child in children or []:
            found = _turnstile_node(child)
            if found is not None:
                return found
    return None


def _captcha_click() -> bool:
    document = rb.cdp("DOM.getDocument", {"depth": -1, "pierce": True})
    backend_node_id = _turnstile_node(document.get("root") or {})
    if backend_node_id is None:
        return False
    try:
        model = rb.cdp("DOM.getBoxModel", {"backendNodeId": backend_node_id})
    except RuntimeError:
        return False
    content = (model.get("model") or {}).get("content") or []
    if len(content) != 8:
        return False
    left, top, right, bottom = content[0], content[1], content[4], content[5]
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return False
    rb.mouse_click(round(left + min(22, width / 4)), round(top + height / 2))
    return True


def do_POST(self: rb.H) -> None:
    if self.path not in ("/type_cdp", "/captcha_click"):
        return rb._original_do_POST(self)
    if not self._auth():
        return self._send(401, {"error": "unauthorized"})
    body = self._body()
    try:
        if self.path == "/captcha_click":
            return self._send(200, {"ok": _captcha_click()})
        text = str(body.get("text", ""))[:2000]
        if text:
            rb.cdp("Input.insertText", {"text": text})
    except Exception as exc:
        return self._send(400, {"error": str(exc)[:120]})
    return self._send(200, {"ok": True})


rb._original_do_POST = rb.H.do_POST
rb.H.do_POST = do_POST


def main() -> None:
    signal.signal(signal.SIGTERM, rb.shutdown)
    signal.signal(signal.SIGINT, rb.shutdown)
    if not rb.TOKEN:
        sys.exit("LOGIN_TOKEN is required")
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            os.remove("/profile/" + name)
        except OSError:
            pass
    rb.start_chrome()
    threading.Thread(target=rb.watcher, daemon=True).start()
    rb.ThreadingHTTPServer(("0.0.0.0", 7900), rb.H).serve_forever()


if __name__ == "__main__":
    main()
