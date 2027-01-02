# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings refuse every combination that would expose the vaults."""

from __future__ import annotations

import pytest

from mindyard.auth.backends import DEFAULT_REDIRECT_URIS
from mindyard.settings import Settings, SettingsError

BASE = {"MINDYARD_DATA_ROOT": "/data"}
GOOGLE = {
    **BASE,
    "MINDYARD_AUTH": "google",
    "MINDYARD_GOOGLE_CLIENT_ID": "id",
    "MINDYARD_GOOGLE_CLIENT_SECRET": "secret",
    "MINDYARD_BASE_URL": "https://wiki.example.org/",
}


def test_defaults_are_local_and_unauthenticated() -> None:
    s = Settings.from_env(BASE)
    assert (s.auth, s.tenancy, s.host, s.port, s.path) == (
        "none",
        "single",
        "127.0.0.1",
        8787,
        "/mcp",
    )
    assert str(s.vaults_dir) == "/data/vaults"


@pytest.mark.parametrize(
    ("env", "fragment"),
    [
        ({}, "MINDYARD_DATA_ROOT"),
        ({**BASE, "MINDYARD_HOST": "0.0.0.0"}, "loopback"),
        ({**BASE, "MINDYARD_TENANCY": "mapped"}, "needs an auth backend"),
        ({**BASE, "MINDYARD_TENANCY": "registry"}, "needs an auth backend"),
        ({**BASE, "MINDYARD_AUTH": "ldap"}, "expected one of"),
        ({**BASE, "MINDYARD_COMMIT_AUTHOR": "nobody"}, "MINDYARD_COMMIT_AUTHOR"),
        ({**BASE, "MINDYARD_PORT": "http"}, "not a port"),
        ({**GOOGLE, "MINDYARD_GOOGLE_CLIENT_SECRET": ""}, "MINDYARD_GOOGLE_CLIENT_SECRET"),
        ({**GOOGLE, "MINDYARD_BASE_URL": " "}, "MINDYARD_BASE_URL"),
        (GOOGLE, "MINDYARD_ALLOWED_EMAILS"),
        ({**BASE, "MINDYARD_SIGNUP_URL": "http://app.example.org"}, "https URL"),
        ({**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "http://evil.example/cb"}, "in clear"),
        ({**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "localhost:8080"}, "in clear"),
        ({**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "http://*"}, "in clear"),
        ({**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": " , "}, "no client could sign in"),
    ],
)
def test_unsafe_or_broken_combinations_are_refused(env: dict[str, str], fragment: str) -> None:
    with pytest.raises(SettingsError, match=fragment):
        Settings.from_env(env)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_no_auth_on_loopback_is_allowed(host: str) -> None:
    assert Settings.from_env({**BASE, "MINDYARD_HOST": host}).host == host


def test_google_with_allowlist() -> None:
    s = Settings.from_env({**GOOGLE, "MINDYARD_ALLOWED_EMAILS": "A@example.org, b@example.org"})
    assert s.allowed_emails == frozenset({"a@example.org", "b@example.org"})
    assert s.base_url == "https://wiki.example.org"


@pytest.mark.parametrize("tenancy", ["mapped", "registry"])
def test_google_with_tenants_needs_no_allowlist(tenancy: str) -> None:
    assert Settings.from_env({**GOOGLE, "MINDYARD_TENANCY": tenancy}).tenancy == tenancy


def test_bearer_may_listen_publicly() -> None:
    assert (
        Settings.from_env({**BASE, "MINDYARD_AUTH": "bearer", "MINDYARD_HOST": "0.0.0.0"}).auth
        == "bearer"
    )


def test_redirect_uris_default_to_any_public_https_and_loopback() -> None:
    assert Settings.from_env(BASE).redirect_uris == DEFAULT_REDIRECT_URIS
    assert DEFAULT_REDIRECT_URIS == ("https://*", "http://localhost:*", "http://127.0.0.1:*")


def test_redirect_uris_can_be_replaced_or_opened() -> None:
    env = {**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "https://a.example/cb, cursor://x/cb"}
    assert Settings.from_env(env).redirect_uris == ("https://a.example/cb", "cursor://x/cb")
    assert Settings.from_env({**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "*"}).redirect_uris is None
    env = {**BASE, "MINDYARD_ALLOWED_REDIRECT_URIS": "https://*, cursor://x/cb"}
    assert Settings.from_env(env).redirect_uris == ("https://*", "cursor://x/cb")


@pytest.mark.parametrize(
    ("tenancy", "default"), [("single", "user"), ("mapped", "user"), ("registry", "generic")]
)
def test_commit_author_defaults_to_the_tenancy_and_can_be_set(tenancy: str, default: str) -> None:
    env = {**GOOGLE, "MINDYARD_ALLOWED_EMAILS": "a@example.org", "MINDYARD_TENANCY": tenancy}
    assert Settings.from_env(env).effective_commit_author == default
    assert Settings.from_env({**env, "MINDYARD_COMMIT_AUTHOR": " "}).effective_commit_author == (
        default
    )
    for explicit in ("user", "generic"):
        s = Settings.from_env({**env, "MINDYARD_COMMIT_AUTHOR": explicit})
        assert s.effective_commit_author == explicit
