# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mindyard skill: served behind the gate, through SEP-2640, the same for all."""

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
from mindyard.mcp.skills import packaged_skill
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


async def test_the_packaged_skill_is_served_verbatim(tmp_path: Path) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server, _ = _single(tmp_path / "vaults")
    async with _client(server) as client:
        skills = await client.list_skills()
        assert [s.uri for s in skills] == [SKILL_URI]
        assert skills[0].frontmatter.description == packaged_skill().description
        assert "Garden" not in skills[0].frontmatter.description
        assert (await client.get_skill(SKILL_URI)).uri == SKILL_URI
        contents = await client.read_resource(SKILL_URI)
    body = contents[0]
    assert isinstance(body, TextResourceContents)
    assert "## When to reach for the wikis" in body.text and "write_batch" in body.text


async def test_the_skill_does_not_change_with_tenants_or_wikis(tmp_path: Path) -> None:
    # Hosts list skills once per connection: a digest that moved with the
    # caller's wikis made every new conversation start with a failed load.
    _vault(tmp_path / "tenants" / "alice", "notes", "Alice notes", "Alice's subjects")
    (tmp_path / "tenants" / "bob").mkdir(parents=True)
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
    entries = []
    for subject in ["a", "b"]:
        backend.caller = Identity(ISSUER, subject)
        async with _client(server) as client:
            entries.append((await client.list_skills())[0].model_dump())
    _vault(tmp_path / "tenants" / "alice", "more", "More notes", "Other subjects")
    backend.caller = Identity(ISSUER, "a")
    async with _client(server) as client:
        entries.append((await client.list_skills())[0].model_dump())
    assert entries[0] == entries[1] == entries[2]


async def test_a_refused_caller_gets_no_skill(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server, _ = _single(tmp_path / "vaults", EmailAllowlist(frozenset({"other@example.org"})))
    with refused_by_the_gate(caplog):
        async with _client(server) as client:
            await client.list_skills()


async def test_a_tenant_without_vaults_still_gets_the_skill(tmp_path: Path) -> None:
    (tmp_path / "vaults").mkdir()
    server, _ = _single(tmp_path / "vaults")
    async with _client(server) as client:
        assert [s.uri for s in await client.list_skills()] == [SKILL_URI]


async def test_a_client_without_the_extension_still_uses_the_tools(tmp_path: Path) -> None:
    _vault(tmp_path / "vaults", "garden", "Garden", "Sowing and harvests")
    server, _ = _single(tmp_path / "vaults")
    async with Client(server) as client:
        assert {t.name for t in await client.list_tools()} >= {"list_wikis", "write_batch"}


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
