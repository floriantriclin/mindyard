# SPDX-License-Identifier: AGPL-3.0-or-later
"""Size limits on write_batch: per file and storage growth, checked before writing."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mindyard.core import operations
from mindyard.core.config import WikiSet
from mindyard.core.errors import FileTooLargeError, QuotaExceededError, human_size
from mindyard.core.operations import Operation, WriteLimits, content_version


def _head(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def alpha(wikis: WikiSet, git_wiki_roots: dict[str, Path]) -> operations.WikiConfig:
    return wikis.get_wiki("alpha")


def _create(path: str, size: int) -> Operation:
    return Operation(op="create", path=path, content="x" * size)


def test_a_file_over_the_limit_is_refused_and_nothing_written(alpha: operations.WikiConfig) -> None:
    head = _head(alpha.root)
    with pytest.raises(FileTooLargeError, match=r"'raw/big.md' would be 2\.0 kB"):
        operations.write_batch(
            alpha,
            [_create("wiki/small.md", 10), _create("raw/big.md", 2000)],
            "m",
            limits=WriteLimits(max_file_bytes=1000),
        )
    assert _head(alpha.root) == head
    assert not (alpha.root / "wiki" / "small.md").exists()


def test_writing_more_than_is_left_is_refused(alpha: operations.WikiConfig) -> None:
    with pytest.raises(QuotaExceededError, match="writes 600 B, only 500 B left"):
        operations.write_batch(
            alpha,
            [_create("wiki/a.md", 300), _create("wiki/b.md", 300)],
            "m",
            limits=WriteLimits(available_bytes=500),
        )
    result = operations.write_batch(
        alpha, [_create("wiki/a.md", 300)], "m", limits=WriteLimits(available_bytes=500)
    )
    assert result["applied"] == [{"op": "create", "path": "wiki/a.md"}]


def test_rewrites_count_in_full_since_git_keeps_the_old_version(
    alpha: operations.WikiConfig,
) -> None:
    operations.write_batch(alpha, [_create("wiki/a.md", 900)], "m")
    page = alpha.root / "wiki" / "a.md"
    version = content_version(page.read_text(encoding="utf-8"))
    same_size = Operation(
        op="overwrite", path="wiki/a.md", content="y" * 900, expected_version=version
    )
    with pytest.raises(QuotaExceededError, match="writes 900 B, only 500 B left"):
        operations.write_batch(alpha, [same_size], "m", limits=WriteLimits(available_bytes=500))
    swap = [
        Operation(op="delete", path="wiki/a.md", expected_version=version),
        _create("wiki/b.md", 900),
    ]
    with pytest.raises(QuotaExceededError):
        operations.write_batch(alpha, swap, "m", limits=WriteLimits(available_bytes=500))


def test_over_the_cap_only_deletions_pass(alpha: operations.WikiConfig) -> None:
    operations.write_batch(alpha, [_create("wiki/a.md", 900)], "m")
    page = alpha.root / "wiki" / "a.md"
    version = content_version(page.read_text(encoding="utf-8"))
    over = WriteLimits(available_bytes=-400)
    shrink = Operation(
        op="overwrite", path="wiki/a.md", content="short\n", expected_version=version
    )
    with pytest.raises(QuotaExceededError, match="only 0 B left"):
        operations.write_batch(alpha, [shrink], "m", limits=over)
    delete = Operation(op="delete", path="wiki/a.md", expected_version=version)
    operations.write_batch(alpha, [delete], "m", limits=over)
    assert not page.exists()


def test_human_sizes() -> None:
    assert [human_size(n) for n in (0, 999, 1000, 12_500, 3_200_000, 4_000_000_000)] == [
        "0 B",
        "999 B",
        "1.0 kB",
        "12.5 kB",
        "3.2 MB",
        "4.0 GB",
    ]
