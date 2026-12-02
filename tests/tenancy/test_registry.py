# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registry tenancy: SQLite-backed tenants, changed while the server runs."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from mindyard.cli import main
from mindyard.core import operations
from mindyard.core.errors import PathEscapeError, UnknownWikiError
from mindyard.identity import Identity
from mindyard.tenancy import (
    REGISTRY_FILE,
    NoTenantError,
    Registry,
    RegistryError,
    RegistryTenantResolver,
)
from tests.conftest import git_init, make_wiki

ISSUER = "https://issuer.example"
ALICE = Identity(ISSUER, "sub-alice", "alice@example.org", True)
BOB = Identity(ISSUER, "sub-bob", "bob@example.org", True)


def _vault(tenant_dir: Path, wiki_id: str, label: str) -> Path:
    root = tenant_dir / wiki_id
    make_wiki(root)
    (root / "wiki.yaml").write_text(f"mindyard: 1\nlabel: {label}\n", encoding="utf-8")
    (root / "wiki" / "owner.md").write_text(f"{label}\n", encoding="utf-8")
    git_init(root)
    return root


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    registry = Registry.create(tmp_path / REGISTRY_FILE)
    for tenant, identity in (("alice", ALICE), ("bob", BOB)):
        registry.add_tenant(tenant)
        registry.add_member(tenant, identity.issuer, identity.subject)
    _vault(tmp_path / "tenants" / "alice", "notes", "Alice notes")
    _vault(tmp_path / "tenants" / "bob", "notes", "Bob notes")
    return tmp_path


def _registry(data_root: Path) -> Registry:
    return Registry.open(data_root / REGISTRY_FILE)


def test_each_identity_reads_its_own_tenant(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    for identity, expected in ((ALICE, "Alice notes\n"), (BOB, "Bob notes\n")):
        wikis = resolver.resolve(identity).wiki_set()
        assert operations.read_page(wikis.get_wiki("notes"), "wiki/owner.md")["content"] == (
            expected
        )


def test_unknown_missing_or_email_only_identity_is_refused(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    for caller in (
        None,
        Identity(ISSUER, "sub-mallory", "alice@example.org", True),
        Identity("https://other.example", "sub-alice"),
    ):
        with pytest.raises(NoTenantError):
            resolver.resolve(caller)


def test_relative_path_cannot_reach_a_sibling_tenant(data_root: Path) -> None:
    notes = RegistryTenantResolver(data_root).resolve(ALICE).wiki_set().get_wiki("notes")
    with pytest.raises(PathEscapeError):
        operations.read_page(notes, "../../bob/notes/wiki/owner.md")


def test_a_new_member_is_served_without_restart(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    carol = Identity(ISSUER, "sub-carol")
    with pytest.raises(NoTenantError):
        resolver.resolve(carol)
    _registry(data_root).add_member("alice", ISSUER, "sub-carol")
    assert resolver.resolve(carol).id == "alice"


def test_a_removed_member_or_tenant_is_refused_at_once(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    assert resolver.resolve(ALICE).id == "alice"
    assert resolver.resolve(BOB).id == "bob"
    _registry(data_root).remove_member(ISSUER, "sub-alice")
    _registry(data_root).remove_tenant("bob")
    for caller in (ALICE, BOB):
        with pytest.raises(NoTenantError):
            resolver.resolve(caller)
    assert (data_root / "tenants" / "bob" / "notes" / "wiki" / "owner.md").exists()


def test_a_new_vault_appears_once_the_tenant_is_touched(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    first = resolver.resolve(ALICE)
    assert sorted(first.wikis) == ["notes"]
    _vault(data_root / "tenants" / "alice", "garden", "Alice garden")
    assert resolver.resolve(ALICE) is first  # cached until told otherwise
    _registry(data_root).touch("alice")
    assert sorted(resolver.resolve(ALICE).wikis) == ["garden", "notes"]
    assert resolver.resolve(BOB).wiki_set().get_wiki("notes")
    with pytest.raises(UnknownWikiError):
        resolver.resolve(BOB).wiki_set().get_wiki("garden")


def test_a_tenant_without_a_directory_has_no_wikis(data_root: Path) -> None:
    registry = _registry(data_root)
    registry.add_tenant("dana")
    registry.add_member("dana", ISSUER, "sub-dana")
    tenant = RegistryTenantResolver(data_root).resolve(Identity(ISSUER, "sub-dana"))
    assert tenant.wikis == {}
    assert not (data_root / "tenants" / "dana").exists()


def test_a_broken_tenant_is_refused_and_others_still_served(
    data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (data_root / "tenants" / "bob" / "notes" / "wiki.yaml").write_text(
        "mindyard: 1\n", encoding="utf-8"
    )
    resolver = RegistryTenantResolver(data_root)
    with pytest.raises(NoTenantError) as info:
        resolver.resolve(BOB)
    assert "label" not in str(info.value)
    assert "tenant 'bob' unavailable" in capsys.readouterr().err
    assert resolver.resolve(ALICE).id == "alice"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_symlinked_vault_into_another_tenant_is_refused(data_root: Path) -> None:
    (data_root / "tenants" / "alice" / "stolen").symlink_to(data_root / "tenants" / "bob" / "notes")
    with pytest.raises(NoTenantError):
        RegistryTenantResolver(data_root).resolve(ALICE)


def test_state_changes_reach_the_running_server(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    assert resolver.resolve(ALICE).read_only is False
    _registry(data_root).set_state("alice", "read_only")
    assert resolver.resolve(ALICE).read_only is True
    assert resolver.resolve(BOB).read_only is False
    _registry(data_root).set_state("alice", "active")
    assert resolver.resolve(ALICE).read_only is False


def test_quotas_reach_the_running_server(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    assert resolver.resolve(ALICE).max_bytes is None
    _registry(data_root).set_quota("alice", 5_000_000, 100_000)
    alice = resolver.resolve(ALICE)
    assert (alice.max_bytes, alice.max_file_bytes) == (5_000_000, 100_000)
    assert 0 < alice.usage() < 5_000_000
    assert resolver.resolve(BOB).max_bytes is None
    with pytest.raises(RegistryError, match="positive"):
        _registry(data_root).set_quota("alice", 0, None)


def test_unknown_state_or_tenant_is_refused(data_root: Path) -> None:
    with pytest.raises(RegistryError, match="invalid state"):
        _registry(data_root).set_state("alice", "deleted")
    with pytest.raises(RegistryError, match="no tenant"):
        _registry(data_root).set_state("zoe", "active")


def test_a_recreated_tenant_never_reuses_a_cached_generation(data_root: Path) -> None:
    resolver = RegistryTenantResolver(data_root)
    registry = _registry(data_root)
    registry.add_tenant("dana")
    registry.add_member("dana", ISSUER, "sub-dana")
    dana = Identity(ISSUER, "sub-dana")
    assert resolver.resolve(dana).read_only is False
    registry.remove_tenant("dana")
    registry.add_tenant("dana")
    registry.add_member("dana", ISSUER, "sub-dana")
    registry.set_state("dana", "read_only")
    assert resolver.resolve(dana).read_only is True
    generations = [r.generation for r in registry.tenants()]
    assert len(set(generations)) == len(generations)


def test_an_id_whose_directory_exists_is_not_handed_out_again(data_root: Path) -> None:
    registry = _registry(data_root)
    registry.remove_tenant("bob")
    with pytest.raises(RegistryError, match="already exists on disk"):
        registry.add_tenant("bob")
    registry.add_tenant("bob", existing_vaults=True)
    registry.add_member("bob", ISSUER, "sub-bob")
    assert sorted(RegistryTenantResolver(data_root).resolve(BOB).wikis) == ["notes"]


def test_one_identity_belongs_to_one_tenant(data_root: Path) -> None:
    with pytest.raises(RegistryError, match="already belongs to tenant 'alice'"):
        _registry(data_root).add_member("bob", ISSUER, "sub-alice")
    with pytest.raises(RegistryError, match="no tenant 'zoe'"):
        _registry(data_root).add_member("zoe", ISSUER, "sub-zoe")


@pytest.mark.parametrize("tenant_id", ["", "Alice", "../bob", "a/b", "-x", "a" * 64])
def test_tenant_ids_are_safe_directory_names(data_root: Path, tenant_id: str) -> None:
    with pytest.raises(RegistryError, match="invalid tenant id"):
        _registry(data_root).add_tenant(tenant_id)


def test_registry_is_never_overwritten_and_must_exist(tmp_path: Path) -> None:
    Registry.create(tmp_path / REGISTRY_FILE)
    with pytest.raises(RegistryError, match="already exists"):
        Registry.create(tmp_path / REGISTRY_FILE)
    with pytest.raises(RegistryError, match="tenant init"):
        RegistryTenantResolver(tmp_path / "elsewhere")


def test_unknown_schema_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / REGISTRY_FILE
    Registry.create(path)
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(RegistryError, match="version 99"):
        Registry.open(path)


def test_the_server_never_writes_the_registry(data_root: Path) -> None:
    path = data_root / REGISTRY_FILE
    resolver = RegistryTenantResolver(data_root)
    path.chmod(0o444)
    try:
        assert resolver.resolve(ALICE).id == "alice"
    finally:
        path.chmod(0o644)


def test_tenant_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--data-root", str(tmp_path)]
    assert main(["tenant", *root, "list"]) == 2
    assert main(["tenant", *root, "init"]) == 0
    assert main(["tenant", *root, "add", "alice"]) == 0
    assert main(["tenant", *root, "member-add", "alice", ISSUER, "sub-alice"]) == 0
    assert main(["tenant", *root, "member-add", "alice", ISSUER, "sub-alice"]) == 2
    assert main(["tenant", *root, "touch", "alice"]) == 0
    capsys.readouterr()
    assert main(["tenant", *root, "list"]) == 0
    out = capsys.readouterr().out
    assert "alice\tactive\tgeneration 2" in out
    assert f"  {ISSUER} sub-alice" in out
    assert main(["tenant", *root, "quota", "alice", "--max-bytes", "200M"]) == 0
    record = _registry(tmp_path).tenants()[0]
    assert (record.max_bytes, record.max_file_bytes) == (200_000_000, None)
    with pytest.raises(SystemExit):
        main(["tenant", *root, "quota", "alice", "--max-bytes", "lots"])
    assert main(["tenant", *root, "state", "alice", "read_only"]) == 0
    assert _registry(tmp_path).tenants()[0].state == "read_only"
    assert main(["tenant", *root, "member-remove", ISSUER, "sub-alice"]) == 0
    assert main(["tenant", *root, "remove", "alice"]) == 0
    assert main(["tenant", *root, "remove", "alice"]) == 2
