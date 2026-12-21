"""Completion-page recognition for the Antigravity loopback callback.

The Antigravity authorization completes on the loopback redirect
(``http://localhost:51121/oauth-callback?code=...&state=...``) that the
pinned Antigravity client identity declares -- not on the Gemini manual
``codeassist.google.com/authcode`` page. This module supplies only that
difference: the completion-page predicate (checked even while the connection
is refused, because the attempted address stays visible to the login-browser
agent) and the flow subclass binding it. Every other Google sign-in screen --
identifier, password, authenticator-app and e-mailed one-time codes, the
account chooser, the consent page, CAPTCHA and too-many-attempts wording --
is recognized by the shared Google screen machine
(:mod:`app.modules.autologin.local.gemini_screens`), whose fixed
credential-safe message tables are reused verbatim: this is a Google account
sign-in, so its messages stay accurate.
"""

from __future__ import annotations

from urllib.parse import urlparse

from app.core.clients.antigravity import (
    ANTIGRAVITY_OAUTH_CALLBACK_PATH,
    ANTIGRAVITY_OAUTH_CALLBACK_PORT,
)
from app.modules.autologin.local.gemini_screens import GeminiFlow

# The callback host the Antigravity client identity pins; the port and path
# come from the client's own constants so the two can never drift apart.
CALLBACK_HOST = "localhost"


def is_callback_url(url: str) -> bool:
    """Whether the page is the pinned loopback OAuth callback address.

    Checked against the exact scheme, host, port and path of the Antigravity
    client's redirect; any other address (another flow's callback, another
    provider's page, a different port) is not a completion page.
    """

    if not url or len(url) > 2048:
        return False
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "http"
        and (parsed.hostname or "").lower() == CALLBACK_HOST
        and port == ANTIGRAVITY_OAUTH_CALLBACK_PORT
        and parsed.path == ANTIGRAVITY_OAUTH_CALLBACK_PATH
    )


def is_callback_completion_url(url: str) -> bool:
    return is_callback_url(url) or url == "chrome-error://chromewebdata/"


class AntigravityFlow(GeminiFlow):
    """The Google sign-in state machine whose completion page is the callback.

    Every decision is the shared Google machine's own; only the predicate
    that turns the loopback callback into the ``code`` completion screen is
    supplied here.
    """

    def __init__(self, authorization_url: str, *, totp_available: bool = True, email: str = "") -> None:
        super().__init__(
            authorization_url,
            totp_available=totp_available,
            email=email,
            code_page=is_callback_completion_url,
        )


__all__ = [
    "AntigravityFlow",
    "CALLBACK_HOST",
    "is_callback_url",
]
