from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlparse

import rb  # ty: ignore[import-not-found]


def _attributes(node: dict) -> dict[str, str]:
    values = node.get("attributes") or []
    return {values[i]: values[i + 1] for i in range(0, len(values) - 1, 2)}


def _nodes(node: dict):
    yield node
    for key in ("children", "shadowRoots", "contentDocument"):
        children = node.get(key)
        if isinstance(children, dict):
            children = [children]
        for child in children or []:
            yield from _nodes(child)


def _turnstile() -> tuple[object, object, str]:
    document = rb.cdp("DOM.getDocument", {"depth": -1, "pierce": True})
    iframe_id = None
    response_id = None
    site_key = ""
    for node in _nodes(document.get("root") or {}):
        attributes = _attributes(node)
        source = attributes.get("src", "")
        if node.get("nodeName") == "IFRAME" and urlparse(source).hostname == "challenges.cloudflare.com":
            iframe_id = node.get("backendNodeId")
            site_key = (parse_qs(urlparse(source).query).get("sitekey") or [""])[0]
        if node.get("nodeName") == "INPUT" and "cf-turnstile-response" in (
            attributes.get("name", ""),
            attributes.get("id", ""),
        ):
            response_id = node.get("backendNodeId")
    return iframe_id, response_id, site_key


def _captcha_click() -> bool:
    backend_node_id, _, _ = _turnstile()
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


def _captcha_key() -> str:
    return (os.environ.get("YESCAPTCHA_CLIENT_KEY") or os.environ.get("YESCAPTCHA_API_KEY") or "").strip()


def _captcha_api(path: str, payload: dict) -> dict:
    request = urllib.request.Request(
        "https://api.yescaptcha.com/" + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read(65537)
    if len(body) > 65536:
        raise ValueError("Captcha response is too large")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("Invalid captcha response")
    return result


def _turnstile_token(site_key: str, website_url: str) -> str:
    created = _captcha_api(
        "createTask",
        {
            "clientKey": _captcha_key(),
            "task": {"type": "TurnstileTaskProxyless", "websiteURL": website_url, "websiteKey": site_key},
        },
    )
    if created.get("errorId") != 0:
        return ""
    task_id = str(created.get("taskId") or "").strip()
    if not task_id:
        return ""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        time.sleep(5)
        result = _captcha_api("getTaskResult", {"clientKey": _captcha_key(), "taskId": task_id})
        if result.get("errorId") != 0:
            return ""
        if result.get("status") == "ready":
            return str((result.get("solution") or {}).get("token") or "").strip()
    return ""


def _captcha_solve() -> bool:
    _, response_id, site_key = _turnstile()
    if response_id is None or not site_key:
        return False
    origin = rb.evaluate("location.origin")
    if origin not in ("https://accounts.x.ai", "https://auth.openai.com", "https://chatgpt.com"):
        return False
    token = _turnstile_token(site_key, origin)
    if not token:
        return False
    resolved = rb.cdp("DOM.resolveNode", {"backendNodeId": response_id})
    object_id = (resolved.get("object") or {}).get("objectId")
    if not object_id:
        return False
    result = rb.cdp(
        "Runtime.callFunctionOn",
        {
            "objectId": object_id,
            "functionDeclaration": (
                "function(token){this.value=token;"
                "this.dispatchEvent(new Event('input',{bubbles:true}));"
                "this.dispatchEvent(new Event('change',{bubbles:true}));}"
            ),
            "arguments": [{"value": token}],
            "returnByValue": True,
        },
    )
    if result.get("exceptionDetails"):
        return False
    return bool(rb.do_click_text(["log in", "sign in", "continue", "войти", "продолжить"]))


def _captcha_action() -> bool:
    if not _captcha_key():
        return _captcha_click()
    try:
        return _captcha_solve()
    except Exception:
        return False


def do_POST(self: rb.H) -> None:
    if self.path not in ("/type_cdp", "/captcha_click"):
        return rb._original_do_POST(self)
    if not self._auth():
        return self._send(401, {"error": "unauthorized"})
    body = self._body()
    try:
        if self.path == "/captcha_click":
            return self._send(200, {"ok": _captcha_action()})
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
