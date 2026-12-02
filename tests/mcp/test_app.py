# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assembly from settings: the right backend, policy and state directory."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import fastmcp
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider

from mindyard.auth import AllowAll, AllowAuthenticated, EmailAllowlist
from mindyard.identity import Identity
from mindyard.mcp import build_configured_server
from mindyard.mcp.app import AdmitTenantMembers, build_policy
from mindyard.settings import Settings, SettingsError
from mindyard.tenancy import (
    REGISTRY_FILE,
    NoTenantError,
    Registry,
    Tenant,
    TenantConfigError,
)
from tests.conftest import git_init, make_wiki


def _data_root(tmp_path: Path) -> Path:
    root = tmp_path / "vaults" / "notes"
    make_wiki(root)
    (root / "wiki.yaml").write_text("mindyard: 1\nlabel: Notes\n", encoding="utf-8")
    git_init(root)
    return tmp_path


def _google(tmp_path: Path, **extra: str) -> Settings:
    return Settings.from_env(
        {
            "MINDYARD_DATA_ROOT": str(tmp_path),
            "MINDYARD_AUTH": "google",
            "MINDYARD_GOOGLE_CLIENT_ID": "id.apps.googleusercontent.com",
            "MINDYARD_GOOGLE_CLIENT_SECRET": "secret",
            "MINDYARD_BASE_URL": "https://wiki.example.org",
            **extra,
        }
    )


def test_google_server_keeps_oauth_state_under_the_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fastmcp.settings, "home", fastmcp.settings.home)
    settings = _google(_data_root(tmp_path), MINDYARD_ALLOWED_EMAILS="reader@example.org")
    server = build_configured_server(settings)
    assert isinstance(server.auth, GoogleProvider)
    assert fastmcp.settings.home == tmp_path / "state"


def test_policies_by_backend(tmp_path: Path) -> None:
    base = {"MINDYARD_DATA_ROOT": str(tmp_path)}
    assert isinstance(build_policy(Settings.from_env(base)), AllowAll)
    assert isinstance(
        build_policy(Settings.from_env({**base, "MINDYARD_AUTH": "bearer"})), AllowAll
    )
    single = _google(tmp_path, MINDYARD_ALLOWED_EMAILS="reader@example.org")
    assert isinstance(build_policy(single), EmailAllowlist)
    assert isinstance(
        build_policy(_google(tmp_path, MINDYARD_TENANCY="mapped")), AllowAuthenticated
    )


class _CountingResolver:
    def __init__(self, known: Identity) -> None:
        self.known = known
        self.calls = 0

    def resolve(self, identity: Identity | None) -> Tenant:
        self.calls += 1
        if identity != self.known:
            raise NoTenantError()
        return Tenant(id="t", root=Path("/nonexistent"))


def test_callback_admits_only_policy_allowed_identities_with_a_tenant() -> None:
    member = Identity("https://accounts.google.com", "1", "ada@example.org", True)
    stranger = Identity("https://accounts.google.com", "2", "eve@example.org", True)
    resolver = _CountingResolver(member)
    admit = AdmitTenantMembers(AllowAuthenticated(), resolver)
    assert admit.allows(member)
    assert not admit.allows(stranger)
    assert not admit.allows(None)
    assert resolver.calls == 2  # the policy refused None before any lookup
    narrowed = AdmitTenantMembers(EmailAllowlist(frozenset({"eve@example.org"})), resolver)
    assert not narrowed.allows(member)


def test_registry_google_server_gates_the_callback_and_links_sign_up(tmp_path: Path) -> None:
    Registry.create(tmp_path / REGISTRY_FILE)
    settings = _google(
        tmp_path, MINDYARD_TENANCY="registry", MINDYARD_SIGNUP_URL="https://app.example.org"
    )
    server = build_configured_server(settings)
    provider: Any = server.auth
    assert provider._denied_uri == "https://app.example.org"
    unknown = AccessToken(
        token="t", client_id="c", scopes=[], claims={"sub": "9", "email_verified": True}
    )
    assert provider._admit(unknown) is False
    registry = Registry.open(tmp_path / REGISTRY_FILE)
    registry.add_tenant("ada")
    registry.add_member("ada", "https://accounts.google.com", "9")
    assert provider._admit(unknown) is True


def test_broken_vault_stops_the_build(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    (root / "vaults" / "notes" / "wiki.yaml").write_text("mindyard: 1\n", encoding="utf-8")
    with pytest.raises(TenantConfigError, match="label"):
        build_configured_server(Settings.from_env({"MINDYARD_DATA_ROOT": str(root)}))


def test_stdio_refuses_an_auth_backend(tmp_path: Path) -> None:
    settings = Settings.from_env({"MINDYARD_DATA_ROOT": str(tmp_path), "MINDYARD_AUTH": "bearer"})
    with pytest.raises(SettingsError, match="--stdio"):
        build_configured_server(settings, "stdio")


async def test_stdio_serves_the_vaults_on_a_clean_stdout(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    transport = StdioTransport(
        sys.executable,
        ["-m", "mindyard.cli", "serve", "--stdio"],
        env={**os.environ, "MINDYARD_DATA_ROOT": str(root)},
    )
    async with Client(transport) as client:
        result = await client.call_tool("list_wikis", {})
    assert "notes" in str(result.content)
