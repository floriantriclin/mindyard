# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mindyard skill: served per tenant, behind the gate, through SEP-2640."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.skills import SkillsClientExtension
from mcp.types import TextResourceContents

from mindyard.auth import AllowAll, AllowAuthenticated, EmailAllowlist, NoAuth
from mindyard.identity import Identity
from mindyard.mcp import build_server
from mindyard.mcp.skills import MAX_DESCRIPTION, describe
from mindyard.tenancy import SingleTenantResolver, load_mapped_resolver, load_tenant
from tests.conftest import git_init, make_wiki
from tests.mcp.test_server import ISSUER, FakeBackend, refused_by_the_gate

SKILL_URI = "skill://mindyard/SKILL.md"


def _vault(base: Path, wiki_id: str, label: str, description: str) -> None:
    root = base / wiki_id
    make_wiki(root)
    (root / "wiki.yaml").write_text(
        f"mindyard: 1\nlabel: {label}\ndescription: {description}\n", encoding="utf-8"
    )
    git_init(root)


def _client(server: FastMCP[Any]) -> Client[Any]:
    return Client(server, extensions=[SkillsClientExtension()])


def _single(vaults: Path, policy: Any = None) -> tuple[FastMCP[Any], FakeBackend]:
    backend = FakeBackend(Identity(ISSUER, "s", "reader@example.org", True))
    server = build_server(
        backend,
        policy or AllowAuthenticated(),
        SingleTenantResolver(load_tenant("default", vaults)),
        telemetry=False,
    )
    return server, backend


async def test_the_skill_names_the_callers_vaults(tmp_path: Path) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    _vault(tmp_path / "vaults", "reading", "Reading", "Notes on books.")
    server, _ = _single(tmp_path / "vaults")
    async with _client(server) as client:
        skills = await client.list_skills()
        assert [s.uri for s in skills] == [SKILL_URI]
        description = skills[0].frontmatter.description
        assert "Garden (Sowing and harvests); Reading (Notes on books)." in description
        assert (await client.get_skill(SKILL_URI)).uri == SKILL_URI
        contents = await client.read_resource(SKILL_URI)
    body = contents[0]
    assert isinstance(body, TextResourceContents)
    assert "## When to reach for the wikis" in body.text and "write_batch" in body.text


async def test_each_tenant_sees_only_its_own_vaults(tmp_path: Path) -> None:
    _vault(tmp_path / "tenants" / "alice", "notes", "Alice notes", "Alice's subjects")
    _vault(tmp_path / "tenants" / "bob", "notes", "Bob notes", "Bob's subjects")
    (tmp_path / "tenants.yaml").write_text(
        f"""\
tenants:
  alice: {{members: [{{issuer: "{ISSUER}", subject: a}}]}}
  bob: {{members: [{{issuer: "{ISSUER}", subject: b}}]}}
""",
        encoding="utf-8",
    )
    backend = FakeBackend()
    server = build_server(
        backend, AllowAuthenticated(), load_mapped_resolver(tmp_path), telemetry=False
    )
    for subject, mine, theirs in [("a", "Alice", "Bob"), ("b", "Bob", "Alice")]:
        backend.caller = Identity(ISSUER, subject)
        async with _client(server) as client:
            description = (await client.list_skills())[0].frontmatter.description
        assert mine in description
        assert theirs not in description


async def test_a_refused_caller_gets_no_skill(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server, _ = _single(tmp_path / "vaults", EmailAllowlist(frozenset({"other@example.org"})))
    with refused_by_the_gate(caplog):
        async with _client(server) as client:
            await client.list_skills()


async def test_a_tenant_without_vaults_gets_no_skill(tmp_path: Path) -> None:
    (tmp_path / "vaults").mkdir()
    server, _ = _single(tmp_path / "vaults")
    async with _client(server) as client:
        assert await client.list_skills() == []


async def test_a_client_without_the_extension_still_uses_the_tools(tmp_path: Path) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server, _ = _single(tmp_path / "vaults")
    async with Client(server) as client:
        assert {t.name for t in await client.list_tools()} >= {"list_wikis", "write_batch"}


def test_the_description_stays_within_the_format_limit(tmp_path: Path) -> None:
    for i in range(30):
        _vault(tmp_path / "vaults", f"v{i:02}", f"Vault {i:02}", "A long subject line " * 12)
    description = describe(load_tenant("default", tmp_path / "vaults"))
    assert description is not None
    assert len(description) <= MAX_DESCRIPTION
    assert description.startswith("The method for the user's personal Markdown wikis")
    assert "Load it before the first call" in description
    assert "Vault 00 (" in description
    assert description.endswith(" more, see list_wikis.")


def test_a_multiline_description_is_flattened(tmp_path: Path) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", '"Sowing\\n\\nand   harvests"')
    description = describe(load_tenant("default", tmp_path / "vaults"))
    assert description is not None
    assert "Garden (Sowing and harvests)." in description


async def test_telemetry_records_the_skill_exchanges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server = build_server(
        NoAuth(), AllowAll(), SingleTenantResolver(load_tenant("default", tmp_path / "vaults"))
    )
    async with _client(server) as client:
        listed = (await client.list_skills())[0]
        await client.read_resource(SKILL_URI)
        await client.call_tool("list_wikis", {})
    lines = [line for line in capsys.readouterr().err.splitlines() if "mindyard.telemetry" in line]
    records = [json.loads(line.split("mindyard.telemetry ", 1)[1]) for line in lines]
    by_method = {r.get("method", r.get("tool")): r for r in records}
    digest = listed.resources[0].digest[:19] if isinstance(listed.resources, list) else ""
    assert by_method["skills/list"]["digests"] == [f"{SKILL_URI} {digest}"]
    assert by_method["resources/read"]["uri"] == SKILL_URI
    assert "list_wikis" in by_method
    assert "Sowing" not in "".join(lines)
