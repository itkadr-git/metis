from __future__ import annotations

import os
import signal
import sys
import threading

import rb


def do_POST(self: rb.H) -> None:
    if self.path != "/type_cdp":
        return rb._original_do_POST(self)
    if not self._auth():
        return self._send(401, {"error": "unauthorized"})
    body = self._body()
    try:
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
