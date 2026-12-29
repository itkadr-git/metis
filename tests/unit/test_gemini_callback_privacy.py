from __future__ import annotations

import pytest
from starlette.types import Scope

from app.core.middleware.path_rewrite import BackendApiCodexV1AliasMiddleware
from app.core.runtime_logging import redact_rendered_log_text
from app.core.tracing.otel import _filter_aiohttp_trace_url, _redact_live_server_span

pytestmark = pytest.mark.unit
_CALLBACK = "/api/provider-accounts/gemini/auth/callback"
_QUERY = "c%6Fde=private-code&state=private-state&error_description=private-text"


@pytest.mark.parametrize("suffix", ["", "/"])
async def test_callback_query_is_routed_but_not_logged_or_traced(suffix):
    path = _CALLBACK + suffix
    url = f"https://metis.example.org{path}?{_QUERY}"
    for keyed in (True, False):
        line = redact_rendered_log_text(f"GET {url} HTTP/1.1 200", keyed_secrets=keyed)
        assert path in line and "private-" not in line and "HTTP/1.1 200" in line
    scope: Scope = {"type": "http", "path": path, "scheme": "https", "query_string": _QUERY.encode()}
    seen = []

    async def downstream(routing, receive, send):
        seen.append(routing["query_string"])
        assert scope["query_string"] == b""

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pytest.fail("unexpected send")

    class Span:
        def set_attribute(self, key: str, value: str) -> None:
            attributes[key] = value

    attributes: dict[str, str] = {"url.query": _QUERY, "http.url": url, "url.full": url, "http.target": url}
    _redact_live_server_span(Span(), scope)
    assert attributes["url.query"] == "" and "private-" not in repr(attributes)
    assert _filter_aiohttp_trace_url(url) == url.split("?")[0]
    await BackendApiCodexV1AliasMiddleware(downstream)(scope, receive, send)
    assert seen == [_QUERY.encode()] and scope["query_string"] == b""
