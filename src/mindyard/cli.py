# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``mindyard`` command line: init, serve, lint, export, token, tenant."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import warnings
from collections.abc import Sequence
from pathlib import Path

from mindyard import __version__


def _cmd_init(args: argparse.Namespace) -> int:
    from mindyard.init import InitError, init_vault

    target = Path(args.directory)
    label = args.label or target.name.replace("-", " ").capitalize()
    try:
        init_vault(target, label, "demo" if args.demo else "blank")
    except InitError as exc:
        print(f"mindyard init: {exc}", file=sys.stderr)
        return 2
    print(f"Vault created in {target}. Edit wiki.yaml and schema.md to make it yours.")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from mindyard.mcp import run
    from mindyard.settings import Settings, SettingsError
    from mindyard.tenancy import RegistryError, TenantConfigError

    env = dict(os.environ)
    for flag, name in (
        ("data_root", "MINDYARD_DATA_ROOT"),
        ("host", "MINDYARD_HOST"),
        ("port", "MINDYARD_PORT"),
    ):
        value = getattr(args, flag)
        if value is not None:
            env[name] = str(value)
    try:
        run(Settings.from_env(env), "stdio" if args.stdio else "http")
    except (SettingsError, TenantConfigError, RegistryError) as exc:
        print(f"mindyard serve: {exc}", file=sys.stderr)
        return 2
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    from mindyard.core.config import CONFIG_FILE
    from mindyard.lint import fix_table_pipes, lint_wiki, write_report
    from mindyard.schema import ManifestError, Wiki, load_manifest

    root = Path(args.vault).resolve()
    if not (root / CONFIG_FILE).is_file():
        print(f"mindyard lint: no {CONFIG_FILE} in {root}", file=sys.stderr)
        return 2
    try:
        manifest = load_manifest(root)
    except ManifestError as exc:
        print(f"mindyard lint: {exc}", file=sys.stderr)
        return 2
    wiki = Wiki(manifest.to_config(root.name, root), manifest)
    if args.fix:
        for page, count in fix_table_pipes(wiki):
            print(f"fixed {count} table pipe(s) in {page}")
    findings = lint_wiki(wiki)
    report = write_report(wiki, findings)
    print(f"{findings.total} issue(s), {len(findings.items) - findings.total} notice(s): {report}")
    return 1 if findings.total else 0


def _cmd_export(args: argparse.Namespace) -> int:
    from mindyard.core.errors import GitError
    from mindyard.core.git import export_bundle, is_repo

    root = Path(args.vault)
    if not is_repo(root):
        print(f"mindyard export: {root} is not a vault (no git repository)", file=sys.stderr)
        return 2
    try:
        target = export_bundle(root, Path(args.output))
    except GitError as exc:
        print(f"mindyard export: {exc}", file=sys.stderr)
        return 2
    print(target)
    print(f"Restore with: git clone {target} <directory>", file=sys.stderr)
    return 0


def _cmd_token(args: argparse.Namespace) -> int:
    from mindyard.auth import TokenStoreError, add_token

    data_root = args.data_root or os.environ.get("MINDYARD_DATA_ROOT")
    if not data_root:
        print("mindyard token: set MINDYARD_DATA_ROOT or pass --data-root", file=sys.stderr)
        return 2
    try:
        token = add_token(Path(data_root) / "tokens.yaml", args.name)
    except TokenStoreError as exc:
        print(f"mindyard token: {exc}", file=sys.stderr)
        return 2
    print(token)
    print(
        "Shown once: only its digest is stored. Restart the server to load it.",
        file=sys.stderr,
    )
    return 0


def _cmd_tenant(args: argparse.Namespace) -> int:
    from mindyard.tenancy import REGISTRY_FILE, Registry, RegistryError

    data_root = args.data_root or os.environ.get("MINDYARD_DATA_ROOT")
    if not data_root:
        print("mindyard tenant: set MINDYARD_DATA_ROOT or pass --data-root", file=sys.stderr)
        return 2
    path = Path(data_root) / REGISTRY_FILE
    try:
        if args.action == "init":
            Registry.create(path)
            print(f"Registry created: {path}")
            return 0
        registry = Registry.open(path)
        if args.action == "list":
            for record in registry.tenants():
                print(
                    f"{record.id}\t{record.state}\tgeneration {record.generation}"
                    f"\tmax {record.max_bytes or '-'} B, {record.max_file_bytes or '-'} B/file"
                    f"\tcreated {record.created_at}"
                )
                for issuer, subject in record.members:
                    print(f"  {issuer} {subject}")
        elif args.action == "add":
            registry.add_tenant(args.tenant, existing_vaults=args.existing_vaults)
        elif args.action == "remove":
            registry.remove_tenant(args.tenant)
            print(f"Vaults under tenants/{args.tenant}/ were left on disk.", file=sys.stderr)
        elif args.action == "member-add":
            registry.add_member(args.tenant, args.issuer, args.subject)
        elif args.action == "member-remove":
            registry.remove_member(args.issuer, args.subject)
        elif args.action == "touch":
            registry.touch(args.tenant)
        elif args.action == "state":
            registry.set_state(args.tenant, args.state)
        elif args.action == "quota":
            registry.set_quota(args.tenant, args.max_bytes, args.max_file_bytes)
    except RegistryError as exc:
        print(f"mindyard tenant: {exc}", file=sys.stderr)
        return 2
    return 0


def _size(text: str) -> int:
    """A byte count, with an optional K, M or G suffix (powers of 1000)."""
    units = {"K": 1000, "M": 1000**2, "G": 1000**3}
    text = text.strip().upper().removesuffix("B")
    factor = units.get(text[-1:], 1)
    digits = text[:-1] if text[-1:] in units else text
    try:
        value = int(digits) * factor
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a size: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("a size must be positive")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mindyard", description=__doc__)
    parser.add_argument("--version", action="version", version=f"mindyard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a vault")
    p.add_argument("directory")
    p.add_argument("--label", help="display name (default: from the directory name)")
    p.add_argument("--demo", action="store_true", help="start from the demo garden vault")
    p.set_defaults(func=_cmd_init)

    p = sub.add_parser("serve", help="run the MCP server (configured by MINDYARD_* variables)")
    p.add_argument("--data-root")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument(
        "--stdio",
        action="store_true",
        help="serve over stdin/stdout for a local client (no auth, ignores host and port)",
    )
    p.set_defaults(func=_cmd_serve)

    p = sub.add_parser("lint", help="lint one vault and write its LINT_REPORT.md")
    p.add_argument("vault")
    p.add_argument("--fix", action="store_true", help="escape table-cell wikilink pipes first")
    p.set_defaults(func=_cmd_lint)

    p = sub.add_parser("export", help="write a vault and its whole history to a git bundle")
    p.add_argument("vault")
    p.add_argument("output", help="file to create, e.g. notes.bundle")
    p.set_defaults(func=_cmd_export)

    p = sub.add_parser("token", help="mint a bearer token")
    p.add_argument("action", choices=["new"])
    p.add_argument("name", help="principal name, e.g. laptop")
    p.add_argument("--data-root")
    p.set_defaults(func=_cmd_token)

    p = sub.add_parser("tenant", help="manage the tenant registry (MINDYARD_TENANCY=registry)")
    p.add_argument("--data-root")
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("init", help="create an empty registry")
    actions.add_parser("list", help="list tenants and their members")
    a = actions.add_parser("add", help="add a tenant")
    a.add_argument("tenant")
    a.add_argument(
        "--existing-vaults",
        action="store_true",
        help="its directory already exists and belongs to it (a rebuilt registry)",
    )
    for name, text in (
        ("remove", "remove a tenant and its members (its vaults stay on disk)"),
        ("touch", "make the running server reload a tenant's vaults"),
    ):
        a = actions.add_parser(name, help=text)
        a.add_argument("tenant")
    a = actions.add_parser("state", help="suspend writes (read_only) or restore them (active)")
    a.add_argument("tenant")
    a.add_argument("state", choices=["active", "read_only"])
    a = actions.add_parser("quota", help="cap storage and file size (omit a cap to lift it)")
    a.add_argument("tenant")
    a.add_argument("--max-bytes", type=_size, help="all vaults with history, e.g. 200M")
    a.add_argument("--max-file-bytes", type=_size, help="any single file, e.g. 2M")
    a = actions.add_parser("member-add", help="map an identity (issuer, subject) to a tenant")
    a.add_argument("tenant")
    a.add_argument("issuer")
    a.add_argument("subject")
    a = actions.add_parser("member-remove", help="unmap an identity")
    a.add_argument("issuer")
    a.add_argument("subject")
    p.set_defaults(func=_cmd_tenant)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # A dependency of FastMCP's OAuth support announces a future change on import;
    # it says nothing about mindyard and alarms people reading the server log.
    # authlib installs an "always" filter when loaded, so load it first.
    with contextlib.suppress(ImportError):
        import authlib.deprecate  # type: ignore[import-untyped]  # noqa: F401
    warnings.filterwarnings("ignore", message="The httpx module is deprecated")
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
