# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the OAuth proxy may deliver an authorization code.

MCP is an open protocol: any assistant that takes a remote MCP connector with an
OAuth sign-in may connect, so the default accepts any https callback on a public
host, plus loopback in clear http for clients that receive the code on the
user's machine. What keeps a rogue client from collecting a user's code is
FastMCP's consent screen, shown before Google: it names the client and prints
the callback address in full, and the user approves or not. That is the defence
the MCP specification asks of an OAuth proxy that accepts dynamic registration
(the "confused deputy" of its security best practices).

FastMCP's patterns cannot say "any host": its host wildcard is ``*.domain``
only. A pattern list holding :data:`PUBLIC_HTTPS` is therefore enforced here:
FastMCP gets no list, which keeps its unconditional guards (unsafe schemes,
``application_type``, a registered or CIMD-declared URI at authorization), and
this module checks every redirect URI at registration and again at
authorization. The second check covers what registration never sees: CIMD
clients, whose URIs come from their metadata document, and client records
stored under an earlier policy. The public https test itself runs FastMCP's own
matcher on a pattern naming the URI's host, so its guards (userinfo, a
backslash in the authority, dot segments, a fragment) apply unchanged.

A list without :data:`PUBLIC_HTTPS` is handed to FastMCP as is and restricts on
its own; ``None`` (``MINDYARD_ALLOWED_REDIRECT_URIS=*``) accepts any URI FastMCP
does not refuse.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from fastmcp.server.auth.redirect_validation import (
    is_loopback_host,
    matches_allowed_pattern,
    validate_redirect_uri,
)
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl, ValidationError

#: In a pattern list: any https URI on a public host (a DNS name, not an IP
#: literal, not loopback), on any port and path. mindyard's own notation;
#: FastMCP never sees it.
PUBLIC_HTTPS = "https://*"

RedirectRule = Callable[[str], bool]


def is_public_https(uri: str) -> bool:
    """True for an https URI on a public DNS name that passes FastMCP's guards."""
    try:
        parts = urlsplit(str(AnyUrl(uri)))
    except (ValidationError, ValueError):
        return False
    host = parts.hostname
    if parts.scheme != "https" or not host:
        return False
    if "." not in host.strip(".") or is_loopback_host(host):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    return matches_allowed_pattern(uri, f"https://{host}:*/*")


def split_patterns(patterns: Sequence[str] | None) -> tuple[list[str] | None, RedirectRule | None]:
    """The list to hand FastMCP, and the rule mindyard enforces on top, if any."""
    if patterns is None:
        return None, None
    if PUBLIC_HTTPS not in patterns:
        return list(patterns), None
    others = [p for p in patterns if p != PUBLIC_HTTPS]

    def rule(uri: str) -> bool:
        return is_public_https(uri) or validate_redirect_uri(uri, others)

    return None, rule


class RedirectRuleMixin:
    """Mix into an ``OAuthProxy`` subclass, before it in the bases.

    Without a rule (``redirect_rule=None``) it changes nothing.
    """

    def __init__(
        self, *args: Any, redirect_rule: RedirectRule | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._redirect_rule = redirect_rule

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        rule = self._redirect_rule
        for uri in client_info.redirect_uris or ():
            if rule is not None and not rule(str(uri)):
                raise RegistrationError(
                    "invalid_redirect_uri", f"Redirect URI '{uri}' is not allowed."
                )
        await super().register_client(client_info)  # type: ignore[misc]

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        rule = self._redirect_rule
        if rule is not None and not rule(str(params.redirect_uri)):
            raise AuthorizeError(
                error="invalid_request",
                error_description=f"Redirect URI '{params.redirect_uri}' is not allowed.",
            )
        result: str = await super().authorize(client, params)  # type: ignore[misc]
        return result
