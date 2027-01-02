# SPDX-License-Identifier: AGPL-3.0-or-later
"""End to end through an in-memory MCP client: tools, gate, tenants."""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, AuthProvider
from mcp.shared.exceptions import MCPError

from mindyard.auth import AllowAll, AllowAuthenticated, EmailAllowlist, NoAuth
from mindyard.identity import Identity
from mindyard.init import init_vault
from mindyard.mcp import app as app_module
from mindyard.mcp import build_server
from mindyard.mcp.middleware import ACCESS_DENIED
from mindyard.settings import Settings
from mindyard.tenancy import (
    REGISTRY_FILE,
    Registry,
    RegistryTenantResolver,
    SingleTenantResolver,
    load_mapped_resolver,
    load_tenant,
)
from tests.conftest import git_init, make_wiki

ISSUER = "https://issuer.example"


@contextmanager
def refused_by_the_gate(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """The client gets nothing, and the server log shows the gate refused.

    The gate refuses the client's very first request. What the client then
    reports is the SDK's wording, not ours (a 2026-07-28 client falls back to an
    initialize the server no longer accepts), so the proof is server side.
    """
    with caplog.at_level(logging.ERROR), pytest.raises(MCPError):
        yield
    refusals = [r for r in caplog.records if r.exc_info and ACCESS_DENIED in str(r.exc_info[1])]
    assert refusals, "the gate did not refuse the request"


@dataclass
class FakeBackend:
    """Stands in for an auth backend: the test decides who is calling."""

    caller: Identity | None = None
    name: str = "fake"

    def provider(self) -> AuthProvider | None:
        return None

    def identity(self, token: AccessToken | None) -> Identity | None:
        return self.caller


def _vault(base: Path, wiki_id: str, label: str) -> Path:
    root = base / wiki_id
    make_wiki(root)
    (root / "wiki.yaml").write_text(
        f"mindyard: 1\nlabel: {label}\ndescription: About {label}\n", encoding="utf-8"
    )
    (root / "wiki" / "owner.md").write_text(f"{label} [[x|page]]\n", encoding="utf-8")
    git_init(root)
    return root


def _data(result: Any) -> Any:
    return result.structured_content.get("result", result.structured_content)


@pytest.fixture
def single(tmp_path: Path) -> FastMCP[Any]:
    _vault(tmp_path / "vaults", "notes", "Notes")
    resolver = SingleTenantResolver(load_tenant("default", tmp_path / "vaults"))
    return build_server(NoAuth(), AllowAll(), resolver, telemetry=False)


async def test_list_wikis_exposes_labels_and_descriptions(single: FastMCP[Any]) -> None:
    async with Client(single) as client:
        result = await client.call_tool("list_wikis", {})
    assert _data(result) == [{"id": "notes", "label": "Notes", "description": "About Notes"}]


async def test_read_edit_cycle_through_the_tools(single: FastMCP[Any]) -> None:
    async with Client(single) as client:
        rendered = _data(
            await client.call_tool("read_page", {"wiki": "notes", "path": "wiki/owner.md"})
        )
        assert rendered["content"] == "Notes page\n"
        raw = _data(
            await client.call_tool(
                "read_page", {"wiki": "notes", "path": "wiki/owner.md", "raw": True}
            )
        )
        result = _data(
            await client.call_tool(
                "write_batch",
                {
                    "wiki": "notes",
                    "message": "edit",
                    "edits": [
                        {
                            "op": "replace",
                            "path": "wiki/owner.md",
                            "old": "Notes",
                            "new": "My notes",
                            "expected_version": raw["version"],
                        }
                    ],
                },
            )
        )
        assert result["applied"] == [{"op": "replace", "path": "wiki/owner.md"}]
        hits = _data(await client.call_tool("search_wiki", {"wiki": "notes", "query": "my notes"}))
        assert hits == [{"page": "wiki/owner.md", "line": 1, "text": "My notes [[x|page]]"}]


async def test_explicit_nulls_read_as_absent_fields(single: FastMCP[Any]) -> None:
    """A client may send null for a field that does not apply; the batch still runs."""
    nulls = {"old": None, "new": None, "new_path": None, "replace_all": None}
    async with Client(single) as client:
        result = _data(
            await client.call_tool(
                "write_batch",
                {
                    "wiki": "notes",
                    "message": "create",
                    "edits": [
                        {
                            "op": "create",
                            "path": "wiki/fresh.md",
                            "content": "Fresh page\n",
                            "expected_version": None,
                            **nulls,
                        }
                    ],
                },
            )
        )
        assert result["applied"] == [{"op": "create", "path": "wiki/fresh.md"}]


async def test_domain_errors_reach_the_client_as_tool_errors(single: FastMCP[Any]) -> None:
    async with Client(single) as client:
        with pytest.raises(ToolError, match=r"Unknown wiki 'other'\. Known wikis: notes"):
            await client.call_tool("read_page", {"wiki": "other", "path": "index.md"})
        with pytest.raises(ToolError, match="outside the wiki root"):
            await client.call_tool("read_page", {"wiki": "notes", "path": "../x.md"})
        with pytest.raises(ToolError, match="confined"):
            await client.call_tool(
                "write_batch",
                {
                    "wiki": "notes",
                    "message": "m",
                    "edits": [{"op": "create", "path": "wiki.yaml.bak", "content": "x"}],
                },
            )


@pytest.fixture
def mapped(tmp_path: Path) -> tuple[FastMCP[Any], FakeBackend]:
    _vault(tmp_path / "tenants" / "alice", "notes", "Alice")
    _vault(tmp_path / "tenants" / "bob", "notes", "Bob")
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
    return server, backend


@pytest.mark.parametrize(("subject", "label"), [("a", "Alice"), ("b", "Bob")])
async def test_each_caller_reads_its_own_tenant(
    mapped: tuple[FastMCP[Any], FakeBackend], subject: str, label: str
) -> None:
    server, backend = mapped
    backend.caller = Identity(ISSUER, subject)
    async with Client(server) as client:
        view = _data(
            await client.call_tool("read_page", {"wiki": "notes", "path": "wiki/owner.md"})
        )
    assert view["content"] == f"{label} page\n"


@pytest.mark.parametrize("caller", [None, Identity(ISSUER, "mallory")])
async def test_unknown_caller_cannot_even_list_tools(
    mapped: tuple[FastMCP[Any], FakeBackend],
    caller: Identity | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    server, backend = mapped
    backend.caller = caller
    with refused_by_the_gate(caplog):
        async with Client(server) as client:
            await client.list_tools()


async def test_registry_tenant_gains_a_vault_without_restart(tmp_path: Path) -> None:
    registry = Registry.create(tmp_path / REGISTRY_FILE)
    registry.add_tenant("alice")
    registry.add_member("alice", ISSUER, "a")
    backend = FakeBackend(Identity(ISSUER, "a"))
    server = build_server(
        backend, AllowAuthenticated(), RegistryTenantResolver(tmp_path), telemetry=False
    )
    async with Client(server) as client:
        assert _data(await client.call_tool("list_wikis", {})) == []
        _vault(tmp_path / "tenants" / "alice", "notes", "Alice")
        registry.touch("alice")
        wikis = _data(await client.call_tool("list_wikis", {}))
        assert [w["id"] for w in wikis] == ["notes"]
        registry.remove_member(ISSUER, "a")
        with pytest.raises(ToolError, match="Access denied"):
            await client.call_tool("list_wikis", {})


async def test_a_read_only_tenant_reads_but_cannot_write(tmp_path: Path) -> None:
    registry = Registry.create(tmp_path / REGISTRY_FILE)
    registry.add_tenant("alice")
    registry.add_member("alice", ISSUER, "a")
    root = _vault(tmp_path / "tenants" / "alice", "notes", "Alice")
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout
    registry.set_state("alice", "read_only")
    server = build_server(
        FakeBackend(Identity(ISSUER, "a")),
        AllowAuthenticated(),
        RegistryTenantResolver(tmp_path),
        telemetry=False,
    )
    edit = {
        "wiki": "notes",
        "message": "m",
        "edits": [{"op": "create", "path": "wiki/new.md", "content": "x\n"}],
    }
    async with Client(server) as client:
        view = _data(
            await client.call_tool("read_page", {"wiki": "notes", "path": "wiki/owner.md"})
        )
        assert view["content"] == "Alice page\n"
        with pytest.raises(ToolError, match="Writes are suspended"):
            await client.call_tool("write_batch", edit)
        assert not (root / "wiki" / "new.md").exists()
        registry.set_state("alice", "active")
        assert _data(await client.call_tool("write_batch", edit))["applied"]
    assert (
        subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD~1"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        == head
    )


async def test_a_tenant_storage_cap_is_enforced(tmp_path: Path) -> None:
    registry = Registry.create(tmp_path / REGISTRY_FILE)
    registry.add_tenant("alice")
    registry.add_member("alice", ISSUER, "a")
    _vault(tmp_path / "tenants" / "alice", "notes", "Alice")
    server = build_server(
        FakeBackend(Identity(ISSUER, "a")),
        AllowAuthenticated(),
        RegistryTenantResolver(tmp_path),
        telemetry=False,
    )
    usage = RegistryTenantResolver(tmp_path).resolve(Identity(ISSUER, "a")).usage()
    registry.set_quota("alice", usage + 5000, 2000)

    def batch(size: int) -> dict[str, Any]:
        return {
            "wiki": "notes",
            "message": "m",
            "edits": [{"op": "create", "path": f"wiki/p{size}.md", "content": "x" * size}],
        }

    async with Client(server) as client:
        with pytest.raises(ToolError, match=r"over the limit of 2\.0 kB per file"):
            await client.call_tool("write_batch", batch(3000))
        assert _data(await client.call_tool("write_batch", batch(1500)))["applied"]
        registry.set_quota("alice", usage + 1000, None)
        with pytest.raises(ToolError, match="Storage limit reached"):
            await client.call_tool("write_batch", batch(1600))


async def test_policy_refusal_happens_before_tenant_lookup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _vault(tmp_path / "vaults", "notes", "Notes")
    backend = FakeBackend(Identity(ISSUER, "s", "intruder@example.org", True))
    server = build_server(
        backend,
        EmailAllowlist(frozenset({"reader@example.org"})),
        SingleTenantResolver(load_tenant("default", tmp_path / "vaults")),
        telemetry=False,
    )
    with refused_by_the_gate(caplog):
        async with Client(server) as client:
            await client.call_tool("list_wikis", {})


async def test_telemetry_records_names_never_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _vault(tmp_path / "vaults", "notes", "Notes")
    server = build_server(
        NoAuth(), AllowAll(), SingleTenantResolver(load_tenant("default", tmp_path / "vaults"))
    )
    async with Client(server) as client:
        await client.call_tool("search_wiki", {"wiki": "notes", "query": "confidential-term"})
    lines = [line for line in capsys.readouterr().err.splitlines() if "mindyard.telemetry" in line]
    assert len(lines) == 1
    record = json.loads(lines[0].split("mindyard.telemetry ", 1)[1])
    assert record["tool"] == "search_wiki"
    assert record["wiki"] == "notes"
    assert record["args"] == ["query", "wiki"]
    assert "confidential-term" not in lines[0]


async def test_commits_are_authored_by_a_verified_caller(tmp_path: Path) -> None:
    root = _vault(tmp_path / "vaults", "notes", "Notes")
    backend = FakeBackend()
    server = build_server(
        backend,
        AllowAll(),
        SingleTenantResolver(load_tenant("default", tmp_path / "vaults")),
        telemetry=False,
    )
    callers = [
        Identity(ISSUER, "a", "ada@example.org", True, {"name": "Ada North"}),
        Identity(ISSUER, "b", "bo@example.org", False),
    ]
    async with Client(server) as client:
        for i, caller in enumerate(callers):
            backend.caller = caller
            edits = [{"op": "create", "path": f"wiki/p{i}.md", "content": "x\n"}]
            await client.call_tool("write_batch", {"wiki": "notes", "edits": edits, "message": "m"})
    log = subprocess.run(
        ["git", "-C", str(root), "log", "-2", "--format=%an <%ae>|%cn"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    # Newest first: the unverified caller falls back to the repository identity.
    assert log == [
        "mindyard-test <test@example.invalid>|mindyard-test",
        "Ada North <ada@example.org>|mindyard-test",
    ]


@pytest.mark.parametrize(
    ("tenancy", "explicit", "generic"),
    [
        ("single", None, False),
        ("single", "generic", True),
        ("registry", None, True),
        ("registry", "user", False),
    ],
)
async def test_the_commit_author_setting_reaches_the_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tenancy: str,
    explicit: str | None,
    generic: bool,
) -> None:
    """From the environment to git log, on a vault with an identity of its own."""
    if tenancy == "registry":
        registry = Registry.create(tmp_path / REGISTRY_FILE)
        registry.add_tenant("alice")
        registry.add_member("alice", ISSUER, "a")
        root = _vault(tmp_path / "tenants" / "alice", "notes", "Notes")
    else:
        root = _vault(tmp_path / "vaults", "notes", "Notes")
    env = {
        "MINDYARD_DATA_ROOT": str(tmp_path),
        "MINDYARD_AUTH": "bearer",
        "MINDYARD_TENANCY": tenancy,
        "MINDYARD_TELEMETRY": "0",
    }
    if explicit:
        env["MINDYARD_COMMIT_AUTHOR"] = explicit
    caller = Identity(ISSUER, "a", "ada@example.org", True, {"name": "Ada North"})
    monkeypatch.setattr(app_module, "build_backend", lambda *_: FakeBackend(caller))
    # build_configured_server moves FastMCP's home; put it back afterwards.
    monkeypatch.setattr(app_module.fastmcp.settings, "home", tmp_path / "state")
    server = app_module.build_configured_server(Settings.from_env(env))
    edits = [{"op": "create", "path": "wiki/new.md", "content": "x\n"}]
    async with Client(server) as client:
        await client.call_tool("write_batch", {"wiki": "notes", "edits": edits, "message": "m"})
    log = subprocess.run(
        ["git", "-C", str(root), "log", "-1", "--format=%an <%ae>|%cn <%ce>|%B"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    author = "mindyard <mindyard@localhost>" if generic else "Ada North <ada@example.org>"
    assert log == f"{author}|mindyard-test <test@example.invalid>|m"


async def test_lint_report_reflects_the_vault_at_the_call(
    single: FastMCP[Any], tmp_path: Path
) -> None:
    root = tmp_path / "vaults" / "notes"
    async with Client(single) as client:
        before = _data(await client.call_tool("get_lint_report", {"wiki": "notes"}))
        (root / "wiki" / "owner.md").write_text("Notes [[nowhere]]\n", encoding="utf-8")
        after = _data(await client.call_tool("get_lint_report", {"wiki": "notes"}))
        with pytest.raises(ToolError, match="notes"):
            await client.call_tool("get_lint_report", {"wiki": "elsewhere"})
    assert before.startswith("# Lint report: Notes")
    assert "nowhere" not in before
    assert "nowhere" in after  # an edit is seen at once, no report to regenerate
    assert not (root / "LINT_REPORT.md").exists()  # a read-only tool writes nothing


DEFINED = """mindyard: 1
label: Reading
description: Books I read.
entities:
  book:
    required: [title, author]
    status: [to-read, reading, read]
"""


@pytest.fixture
def blank(tmp_path: Path) -> FastMCP[Any]:
    init_vault(tmp_path / "vaults" / "reading", "Reading")
    resolver = SingleTenantResolver(load_tenant("default", tmp_path / "vaults"))
    return build_server(NoAuth(), AllowAll(), resolver, telemetry=False)


async def _config_version(client: Client[Any]) -> str:
    page = _data(
        await client.call_tool("read_page", {"wiki": "reading", "path": "wiki.yaml", "raw": True})
    )
    return str(page["version"])


async def test_a_new_vault_is_defined_once_and_takes_effect_at_once(
    blank: FastMCP[Any], tmp_path: Path
) -> None:
    book = "---\ntitle: Dune\nentity_kind: book\n---\n# Dune\n"
    async with Client(blank) as client:
        version = await _config_version(client)
        await client.call_tool(
            "write_batch",
            {
                "wiki": "reading",
                "message": "Define the vault",
                "edits": [
                    {
                        "op": "overwrite",
                        "path": "wiki.yaml",
                        "content": DEFINED,
                        "expected_version": version,
                    },
                    {"op": "create", "path": "wiki/dune.md", "content": book},
                ],
            },
        )
        wikis = _data(await client.call_tool("list_wikis", {}))
        report = _data(await client.call_tool("get_lint_report", {"wiki": "reading"}))
        with pytest.raises(ToolError, match="read-only"):
            await client.call_tool(
                "write_batch",
                {
                    "wiki": "reading",
                    "message": "Loosen the rules",
                    "edits": [
                        {
                            "op": "overwrite",
                            "path": "wiki.yaml",
                            "content": "mindyard: 1\nlabel: Reading\n",
                            "expected_version": await _config_version(client),
                        }
                    ],
                },
            )
    assert wikis == [{"id": "reading", "label": "Reading", "description": "Books I read."}]
    assert "author" in report  # the new entity kind is enforced without a restart
    on_disk = (tmp_path / "vaults" / "reading" / "wiki.yaml").read_text(encoding="utf-8")
    assert on_disk == DEFINED


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("mindyard: 1\nlabel: [unclosed\n", "not valid YAML"),
        ("mindyard: 1\nlabel: Reading\nlayout:\n  raw_dir: wiki\n", "'layout' cannot change"),
        ("mindyard: 1\nlabel: Reading\nsurprise: 1\n", "surprise"),
    ],
)
async def test_an_invalid_definition_is_refused_and_writes_nothing(
    blank: FastMCP[Any], tmp_path: Path, content: str, reason: str
) -> None:
    config = tmp_path / "vaults" / "reading" / "wiki.yaml"
    before = config.read_text(encoding="utf-8")
    async with Client(blank) as client:
        version = await _config_version(client)
        with pytest.raises(ToolError, match=reason) as excinfo:
            await client.call_tool(
                "write_batch",
                {
                    "wiki": "reading",
                    "message": "Define",
                    "edits": [
                        {
                            "op": "overwrite",
                            "path": "wiki.yaml",
                            "content": content,
                            "expected_version": version,
                        }
                    ],
                },
            )
    assert str(tmp_path) not in str(excinfo.value)  # errors never carry server paths
    assert config.read_text(encoding="utf-8") == before
