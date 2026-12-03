# SPDX-License-Identifier: AGPL-3.0-or-later
"""Path confinement: the critical multi-wiki security boundary.

Every user-supplied path is resolved against its wiki root and must stay under
that root. A confinement bug here would let one wiki's operation reach another
wiki's files, so this module is deliberately small, pure (no network I/O) and
unit-tested in isolation.

Cross-platform note: mindyard may run on Windows or POSIX, and
``Path.is_absolute`` is flavour-dependent: ``/etc/passwd`` is *not*
absolute to ``PureWindowsPath`` (no drive), and ``C:\\x`` is not absolute to
``PurePosixPath``. We therefore test both flavours so neither environment lets
an absolute path slip through.

Git metadata is a second boundary: each wiki is a git repository, and its
``.git/`` (whose ``config`` may carry a remote URL with credentials) and the
files that steer git (``.gitignore``, ``.gitattributes``, ``.gitmodules``) are
refused at any depth, whatever their case. ``.gitkeep`` is inert and allowed.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from .errors import GitMetadataError, PathEscapeError

# Lower case, compared after stripping the trailing dots and spaces Windows ignores.
_GIT_NAMES = frozenset({".git", ".gitignore", ".gitattributes", ".gitmodules"})


def _has_anchor(user_path: str) -> bool:
    """True if ``user_path`` is absolute or drive-qualified in any OS flavour.

    Catches POSIX-absolute (``/etc/...``), Windows-absolute (``C:\\...``),
    UNC (``\\\\server\\share``) and drive-relative (``C:foo``) forms.
    """
    win = PureWindowsPath(user_path)
    return (
        PurePosixPath(user_path).is_absolute()
        or win.is_absolute()
        or bool(win.drive)
        or bool(win.root)
    )


def _is_git_name(part: str) -> bool:
    return part.rstrip(". ").lower() in _GIT_NAMES


def resolve_within(root: Path, user_path: str) -> Path:
    """Resolve ``user_path`` under ``root`` and confirm it stays inside.

    Returns the resolved absolute path on success. Raises ``PathEscapeError``
    for empty input, any absolute/drive-qualified path, or any path that
    escapes ``root`` after normalisation (e.g. via ``..``). Raises
    ``GitMetadataError`` for a path through git metadata, as written or once
    resolved.
    """
    if not user_path or not user_path.strip():
        raise PathEscapeError(user_path)

    if _has_anchor(user_path):
        raise PathEscapeError(user_path)

    candidate = (root / user_path).resolve()
    root_resolved = root.resolve()

    if not candidate.is_relative_to(root_resolved):
        raise PathEscapeError(user_path)

    written = PurePosixPath(user_path.replace("\\", "/")).parts
    resolved = candidate.relative_to(root_resolved).parts
    if any(_is_git_name(part) for part in (*written, *resolved)):
        raise GitMetadataError(user_path)

    return candidate
