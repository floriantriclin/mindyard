# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tenant registry in SQLite, editable while the server runs.

``tenants.yaml`` suits a handful of tenants set up by hand and read once at
startup. A hosted service adds tenants, members and vaults all the time: the
registry is a database another process (an operator's command, a sign-up
portal) writes to, and the server reads on every request without restarting.

The server only ever opens the file read-only. Writers go through
:class:`Registry`, whose methods give a tenant a new ``generation`` whenever
what the server loaded for it may be stale: the server reloads a tenant when
its generation moves. Generations come from one counter for the whole
registry, so a tenant deleted and created again never reuses a generation the
server may still hold in cache. A writer that edits the tables by other means
must call :meth:`Registry.touch` too, or the server keeps serving the old state.

Layout under the data root: ``registry.sqlite`` and ``tenants/<tenant>/<wiki>/``,
the same vault layout as ``mapped`` mode.
"""

from __future__ import annotations

import re
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, get_args

from mindyard.identity import Identity

from .resolver import NoTenantError
from .tenant import Tenant, TenantConfigError, load_tenant

REGISTRY_FILE = "registry.sqlite"
TENANTS_DIR = "tenants"
SCHEMA_VERSION = 1

State = Literal["active", "read_only"]
STATES: tuple[State, ...] = get_args(State)

TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")

_SCHEMA = """\
CREATE TABLE tenants (
    id         TEXT PRIMARY KEY,
    generation INTEGER NOT NULL DEFAULT 0,
    state      TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'read_only')),
    max_bytes      INTEGER CHECK (max_bytes IS NULL OR max_bytes > 0),
    max_file_bytes INTEGER CHECK (max_file_bytes IS NULL OR max_file_bytes > 0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) STRICT;
CREATE TABLE members (
    issuer    TEXT NOT NULL,
    subject   TEXT NOT NULL,
    tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    PRIMARY KEY (issuer, subject)
) STRICT;
CREATE INDEX members_by_tenant ON members(tenant_id);
CREATE TABLE counter (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    value INTEGER NOT NULL
) STRICT;
INSERT INTO counter VALUES (1, 0);
"""


class RegistryError(ValueError):
    """A registry that cannot be opened or a change it refuses; operator-facing."""


@dataclass(frozen=True)
class TenantRecord:
    id: str
    generation: int
    state: State
    created_at: str
    members: tuple[tuple[str, str], ...]
    max_bytes: int | None = None
    max_file_bytes: int | None = None


def _connect(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    else:
        conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _check_version(conn: sqlite3.Connection, path: Path) -> None:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version != SCHEMA_VERSION:
        raise RegistryError(
            f"{path}: registry schema version {version}, this mindyard reads {SCHEMA_VERSION}"
        )


def _next_generation(conn: sqlite3.Connection) -> int:
    (value,) = conn.execute("UPDATE counter SET value = value + 1 RETURNING value").fetchone()
    return int(value)


def _check_id(tenant_id: str) -> None:
    if not TENANT_ID_RE.match(tenant_id):
        raise RegistryError(
            f"invalid tenant id {tenant_id!r}: lowercase letters, digits, '-' and '_', "
            "starting with a letter or digit, at most 63 characters"
        )


class Registry:
    """Read and write access to the registry, for operators and portals."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tenants_dir = path.parent / TENANTS_DIR

    @classmethod
    def create(cls, path: Path) -> Registry:
        """Create an empty registry; an existing file is never overwritten."""
        if path.exists():
            raise RegistryError(f"{path}: already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect(path, read_only=False)) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            with conn:
                conn.executescript(_SCHEMA)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return cls(path)

    @classmethod
    def open(cls, path: Path) -> Registry:
        if not path.is_file():
            raise RegistryError(f"{path}: no registry (create it with 'mindyard tenant init')")
        with closing(_connect(path, read_only=True)) as conn:
            _check_version(conn, path)
        return cls(path)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(_connect(self.path, read_only=False)) as conn, conn:
            yield conn

    def add_tenant(self, tenant_id: str, *, existing_vaults: bool = False) -> None:
        """Add a tenant. Its directory must not exist, unless ``existing_vaults``.

        ``remove_tenant`` leaves vaults on disk: without this check, an id given
        again to someone else would hand them the previous owner's vaults.
        ``existing_vaults`` is for an operator re-registering a tenant on purpose
        (a registry restored or rebuilt).
        """
        _check_id(tenant_id)
        if (self.tenants_dir / tenant_id).exists() and not existing_vaults:
            raise RegistryError(
                f"tenants/{tenant_id}/ already exists on disk: it may hold someone else's "
                "vaults. Move it away, or confirm it belongs to this tenant."
            )
        try:
            with self._write() as conn:
                conn.execute(
                    "INSERT INTO tenants (id, generation) VALUES (?, ?)",
                    (tenant_id, _next_generation(conn)),
                )
        except sqlite3.IntegrityError:
            raise RegistryError(f"tenant {tenant_id!r} already exists") from None

    def remove_tenant(self, tenant_id: str) -> None:
        """Drop the tenant and its members. Its vaults on disk are left alone."""
        with self._write() as conn:
            if conn.execute("DELETE FROM tenants WHERE id = ?", (tenant_id,)).rowcount == 0:
                raise RegistryError(f"no tenant {tenant_id!r}")

    def add_member(self, tenant_id: str, issuer: str, subject: str) -> None:
        """Map an identity to a tenant. One identity belongs to one tenant only."""
        if not issuer or not subject:
            raise RegistryError("a member needs an issuer and a subject")
        try:
            with self._write() as conn:
                conn.execute(
                    "INSERT INTO members (issuer, subject, tenant_id) VALUES (?, ?, ?)",
                    (issuer, subject, tenant_id),
                )
        except sqlite3.IntegrityError:
            owner = self.tenant_of(issuer, subject)
            if owner is not None:
                raise RegistryError(
                    f"subject {subject!r} of {issuer!r} already belongs to tenant {owner!r}"
                ) from None
            raise RegistryError(f"no tenant {tenant_id!r}") from None

    def remove_member(self, issuer: str, subject: str) -> None:
        with self._write() as conn:
            deleted = conn.execute(
                "DELETE FROM members WHERE issuer = ? AND subject = ?", (issuer, subject)
            ).rowcount
        if deleted == 0:
            raise RegistryError(f"no member {subject!r} of {issuer!r}")

    def touch(self, tenant_id: str) -> None:
        """Tell the server to reload this tenant (after a vault was added or removed)."""
        with self._write() as conn:
            updated = conn.execute(
                "UPDATE tenants SET generation = ? WHERE id = ?",
                (_next_generation(conn), tenant_id),
            ).rowcount
        if updated == 0:
            raise RegistryError(f"no tenant {tenant_id!r}")

    def set_state(self, tenant_id: str, state: str) -> None:
        """``read_only`` suspends writes (an unpaid or ended plan); reads go on."""
        if state not in STATES:
            raise RegistryError(f"invalid state {state!r}: expected one of {', '.join(STATES)}")
        with self._write() as conn:
            updated = conn.execute(
                "UPDATE tenants SET state = ?, generation = ? WHERE id = ?",
                (state, _next_generation(conn), tenant_id),
            ).rowcount
        if updated == 0:
            raise RegistryError(f"no tenant {tenant_id!r}")

    def set_quota(self, tenant_id: str, max_bytes: int | None, max_file_bytes: int | None) -> None:
        """Cap a tenant's storage (all its vaults, history included) and file size.

        ``None`` lifts a cap. A cap below current usage blocks growth, never
        deletes: the owner can still remove pages to get back under it.
        """
        for name, value in (("max_bytes", max_bytes), ("max_file_bytes", max_file_bytes)):
            if value is not None and value <= 0:
                raise RegistryError(f"{name} must be positive, or None for no limit")
        with self._write() as conn:
            updated = conn.execute(
                "UPDATE tenants SET max_bytes = ?, max_file_bytes = ?, generation = ? WHERE id = ?",
                (max_bytes, max_file_bytes, _next_generation(conn), tenant_id),
            ).rowcount
        if updated == 0:
            raise RegistryError(f"no tenant {tenant_id!r}")

    def tenant_of(self, issuer: str, subject: str) -> str | None:
        with closing(_connect(self.path, read_only=True)) as conn:
            row = conn.execute(
                "SELECT tenant_id FROM members WHERE issuer = ? AND subject = ?",
                (issuer, subject),
            ).fetchone()
        return None if row is None else str(row[0])

    def tenants(self) -> list[TenantRecord]:
        with closing(_connect(self.path, read_only=True)) as conn:
            rows = conn.execute(
                "SELECT id, generation, state, created_at, max_bytes, max_file_bytes "
                "FROM tenants ORDER BY id"
            ).fetchall()
            members: dict[str, list[tuple[str, str]]] = {}
            for issuer, subject, tenant_id in conn.execute(
                "SELECT issuer, subject, tenant_id FROM members ORDER BY issuer, subject"
            ):
                members.setdefault(tenant_id, []).append((issuer, subject))
        return [
            TenantRecord(tid, generation, state, created, tuple(members.get(tid, ())), max_b, max_f)
            for tid, generation, state, created, max_b, max_f in rows
        ]


class RegistryTenantResolver:
    """Resolve callers through the registry, reloading a tenant when it changes.

    Each request costs one indexed lookup. A tenant's vaults are discovered on
    its first request and again whenever its generation moves; a tenant without
    a directory yet has no wikis. A tenant that fails to load (a broken vault,
    a vault symlinked outside its root) is refused, not served in part, and the
    reason goes to the operator's log, never to the client.
    """

    def __init__(self, data_root: Path) -> None:
        self._path = data_root / REGISTRY_FILE
        self._tenants_dir = data_root / TENANTS_DIR
        Registry.open(self._path)
        self._cache: dict[str, tuple[int, Tenant]] = {}
        self._lock = threading.Lock()

    def resolve(self, identity: Identity | None) -> Tenant:
        if identity is None:
            raise NoTenantError()
        with closing(_connect(self._path, read_only=True)) as conn:
            row = conn.execute(
                "SELECT t.id, t.generation, t.state, t.max_bytes, t.max_file_bytes "
                "FROM members m JOIN tenants t ON t.id = m.tenant_id "
                "WHERE m.issuer = ? AND m.subject = ?",
                identity.key,
            ).fetchone()
        if row is None:
            print(
                f"[mindyard] no tenant for issuer={identity.issuer!r} subject={identity.subject!r}",
                file=sys.stderr,
            )
            raise NoTenantError()
        tenant_id, generation, read_only = str(row[0]), int(row[1]), row[2] == "read_only"
        with self._lock:
            cached = self._cache.get(tenant_id)
            if cached is not None and cached[0] == generation:
                return cached[1]
            try:
                tenant = self._load(tenant_id)
            except TenantConfigError as exc:
                self._cache.pop(tenant_id, None)
                print(f"[mindyard] tenant {tenant_id!r} unavailable: {exc}", file=sys.stderr)
                raise NoTenantError() from None
            tenant = replace(tenant, read_only=read_only, max_bytes=row[3], max_file_bytes=row[4])
            self._cache[tenant_id] = (generation, tenant)
            return tenant

    def _load(self, tenant_id: str) -> Tenant:
        if not TENANT_ID_RE.match(tenant_id):
            raise TenantConfigError(f"invalid tenant id {tenant_id!r}")
        root = self._tenants_dir / tenant_id
        if not root.exists():
            return Tenant(id=tenant_id, root=root.resolve())
        return load_tenant(tenant_id, root)
