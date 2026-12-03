# SPDX-License-Identifier: AGPL-3.0-or-later
"""The OAuth proxy delivers codes only to allowed redirect URIs."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import fastmcp
import pytest
from fastmcp import FastMCP
from starlette.testclient import TestClient

from mindyard.auth import EmailAllowlist
from mindyard.auth.backends import DEFAULT_REDIRECT_URIS, GoogleAuth

BASE = "https://testserver"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / "state")


def _client(redirect_uris: Sequence[str] | None = DEFAULT_REDIRECT_URIS) -> Iterator[TestClient]:
    auth = GoogleAuth(
        "id.apps.googleusercontent.com",
        "secret",
        BASE,
        policy=EmailAllowlist(frozenset({"ada@example.org"})),
        redirect_uris=redirect_uris,
    )
    app = FastMCP("t", auth=auth.provider()).http_app(path="/mcp")
    with TestClient(app, base_url=BASE) as client:
        yield client


def _register(client: TestClient, redirect_uri: str) -> int:
    response = client.post(
        "/register",
        json={
            "redirect_uris": [redirect_uri],
            "client_name": "test",
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    return response.status_code


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
        "http://localhost:53682/callback",
        "http://127.0.0.1:33418/",
        "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback",
        "https://insiders.vscode.dev/redirect",
    ],
)
def test_a_known_client_may_register(redirect_uri: str) -> None:
    for client in _client():
        assert _register(client, redirect_uri) == 201


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "https://evil.example/callback",
        "https://claude.ai.evil.example/api/mcp/auth_callback",
        "https://claude.ai/elsewhere",
        "https://callback.mistral.ai.evil.example/v1/cb",
        "https://global.consent.azure-apim.net/redirect/some-connector",
    ],
)
def test_a_foreign_redirect_uri_is_refused(redirect_uri: str) -> None:
    for client in _client():
        assert _register(client, redirect_uri) == 400


def test_opting_out_accepts_any_redirect_uri() -> None:
    for client in _client(redirect_uris=None):
        assert _register(client, "https://evil.example/callback") == 201
