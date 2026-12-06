# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the OAuth proxy delivers codes, and the consent screen in front of it.

By default any assistant may connect: any https callback on a public host, and
loopback in clear http. The consent screen names the client and its callback
before the user signs in. An operator's list still restricts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import fastmcp
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth.cimd import CIMDDocument, CIMDFetcher
from fastmcp.server.auth.oauth_proxy.models import ProxyDCRClient
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError
from pydantic import AnyUrl
from starlette.testclient import TestClient

from mindyard.auth import EmailAllowlist
from mindyard.auth.backends import DEFAULT_REDIRECT_URIS, GoogleAuth
from mindyard.auth.redirects import is_public_https

BASE = "https://testserver"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
CIMD_ID = "https://client.example.net/oauth/metadata.json"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / "state")


def _auth(redirect_uris: Sequence[str] | None = DEFAULT_REDIRECT_URIS) -> GoogleAuth:
    return GoogleAuth(
        "id.apps.googleusercontent.com",
        "secret",
        BASE,
        policy=EmailAllowlist(frozenset({"ada@example.org"})),
        redirect_uris=redirect_uris,
    )


def _client(redirect_uris: Sequence[str] | None = DEFAULT_REDIRECT_URIS) -> Iterator[TestClient]:
    app = FastMCP("t", auth=_auth(redirect_uris).provider()).http_app(path="/mcp")
    with TestClient(app, base_url=BASE) as client:
        yield client


def _register(client: TestClient, redirect_uri: str, name: str = "test") -> Any:
    return client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "client_name": name,
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )


def _authorize(client: TestClient, client_id: str, redirect_uri: str) -> Any:
    return client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": "s",
            "scope": "openid",
        },
        follow_redirects=False,
    )


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://example.org/callback",
        "https://claude.ai/api/mcp/auth_callback",
        "https://chatgpt.com/connector/oauth/abc",
        "https://global.consent.azure-apim.net/redirect/some-connector",
        "https://app.example.org:8443/oauth/cb?tenant=a",
        "http://localhost:53682/callback",
        "http://127.0.0.1:33418/",
    ],
)
def test_any_assistant_may_register(redirect_uri: str) -> None:
    for client in _client():
        assert _register(client, redirect_uri).status_code == 201


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://example.org/callback",
        "https://user@example.org/cb",
        "https://user:pass@example.org/cb",
        "https://example.org/cb#fragment",
        "javascript:alert(1)",
        "data:text/html,hi",
        "cursor://anysphere.cursor-retrieval/oauth/callback",
        "https://203.0.113.7/cb",
        "https://[2001:db8::1]/cb",
        "https://intranet/cb",
        "https://localhost/cb",
        "https://app.localhost/cb",
        "ftp://example.org/cb",
    ],
)
def test_a_non_public_or_unsafe_redirect_uri_is_refused(redirect_uri: str) -> None:
    for client in _client():
        assert _register(client, redirect_uri).status_code == 400


def test_a_public_https_client_reaches_the_consent_screen() -> None:
    """Registration and authorization both accept it; consent names it in clear."""
    for client in _client():
        reg = _register(client, "https://example.org/callback", name="Some Assistant")
        assert reg.status_code == 201, reg.text
        auth = _authorize(client, reg.json()["client_id"], "https://example.org/callback")
        assert auth.status_code == 302, auth.text
        location = auth.headers["location"]
        assert location.startswith(f"{BASE}/consent")
        page = client.get(location)
        assert page.status_code == 200
        assert "Some Assistant" in page.text
        assert "Credentials will be sent to:" in page.text
        assert "https://example.org/callback" in page.text


def test_authorization_refuses_a_uri_the_rule_refuses() -> None:
    """Covers what registration never saw: CIMD clients, records from an earlier policy."""
    provider: Any = _auth().provider()
    client = ProxyDCRClient(
        client_id="old",
        redirect_uris=[AnyUrl("cursor://x/cb")],
        token_endpoint_auth_method="none",
    )
    params = AuthorizationParams(
        state="s",
        scopes=["openid"],
        code_challenge=CHALLENGE,
        redirect_uri=AnyUrl("cursor://x/cb"),
        redirect_uri_provided_explicitly=True,
    )
    with pytest.raises(AuthorizeError):
        asyncio.run(provider.authorize(client, params))


def _serve_cimd(monkeypatch: pytest.MonkeyPatch, redirect_uris: list[str]) -> None:
    async def fetch(self: CIMDFetcher, url: str) -> CIMDDocument:
        return CIMDDocument(
            client_id=url,
            client_name="Metadata Client",
            redirect_uris=redirect_uris,
            token_endpoint_auth_method="none",
        )

    monkeypatch.setattr(CIMDFetcher, "fetch", fetch)


def test_a_cimd_client_reaches_consent_with_its_verified_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve_cimd(monkeypatch, ["https://client.example.net/callback"])
    for client in _client():
        meta = client.get("/.well-known/oauth-authorization-server").json()
        assert meta["client_id_metadata_document_supported"] is True
        auth = _authorize(client, CIMD_ID, "https://client.example.net/callback")
        assert auth.status_code == 302, auth.text
        page = client.get(auth.headers["location"])
        assert "Metadata Client" in page.text
        assert "Verified domain: <strong>client.example.net</strong>" in page.text


def test_a_cimd_client_gets_no_code_outside_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve_cimd(monkeypatch, ["cursor://x/cb"])
    for client in _client():
        auth = _authorize(client, CIMD_ID, "cursor://x/cb")
        location = auth.headers.get("location", "")
        assert "/consent" not in location
        assert auth.status_code == 400 or "error=invalid_request" in location


def test_an_operator_list_still_restricts() -> None:
    for client in _client(redirect_uris=("https://claude.ai/api/mcp/auth_callback",)):
        assert _register(client, "https://claude.ai/api/mcp/auth_callback").status_code == 201
        assert _register(client, "https://example.org/callback").status_code == 400
        assert _register(client, "http://localhost:53682/callback").status_code == 400


def test_an_operator_list_may_extend_the_open_default() -> None:
    patterns = (*DEFAULT_REDIRECT_URIS, "cursor://anysphere.cursor-retrieval/*")
    for client in _client(redirect_uris=patterns):
        assert _register(client, "https://example.org/callback").status_code == 201
        assert _register(client, "cursor://anysphere.cursor-retrieval/cb").status_code == 201
        assert _register(client, "cursor://elsewhere/cb").status_code == 400


def test_opting_out_accepts_any_redirect_uri() -> None:
    for client in _client(redirect_uris=None):
        assert _register(client, "http://evil.example/callback").status_code == 400
        assert _register(client, "cursor://x/cb").status_code == 201


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("https://example.org/cb", True),
        ("https://EXAMPLE.org./cb?x=1", True),
        ("https://example.org\\@evil.example/cb", False),
        ("https://example.org/a/../cb", False),
        ("https://example.org/%2e%2e/cb", False),
        ("not a uri", False),
    ],
)
def test_public_https(uri: str, expected: bool) -> None:
    assert is_public_https(uri) is expected
