# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mindyard skill, served with the tools and described from the caller's wikis.

The editorial method lives in one file, ``mindyard/skill/SKILL.md``: installed by
hand in a client without the MCP Skills extension (SEP-2640), served by this
module to a client that has it. Served, the skill keeps its body and gains a
description that names the caller's wikis and their subjects, so the client
knows to reach for them when a conversation touches one.

The catalog is computed per request, inside the tenant gate: a refused caller
reaches nothing, and each tenant sees only its own wikis. FastMCP also loads the
catalog outside any request (no tenant bound); it then gets an empty one. A
tenant with no wiki gets none either: there is nothing to point at.
"""

from __future__ import annotations

import functools
from importlib.resources import files

import yaml
from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider

from mindyard.tenancy import Tenant, TenantNotBoundError, current_tenant

# The Agent Skills format caps a description at 1024 characters.
MAX_DESCRIPTION = 1024
MAX_LABEL = 60
MAX_SUMMARY = 160

TRIGGER = (
    " Reach for the wikis whenever a request touches one of their subjects, before "
    "answering from general knowledge. The user's wikis: "
)


@functools.cache
def _skill_file() -> tuple[dict[str, str], str]:
    """The packaged skill: its frontmatter and its body."""
    text = files("mindyard").joinpath("skill/SKILL.md").read_text(encoding="utf-8")
    _, frontmatter, body = text.split("---\n", 2)
    meta = yaml.safe_load(frontmatter)
    return {"name": str(meta["name"]), "description": str(meta["description"])}, body.lstrip()


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _more(count: int) -> str:
    return f"; and {count} more, see list_wikis."


def describe(tenant: Tenant) -> str | None:
    """The served description for ``tenant``, or ``None`` without any wiki."""
    entries = []
    for _wid, wiki in sorted(tenant.wikis.items()):
        label = _one_line(wiki.config.label, MAX_LABEL)
        summary = _one_line(wiki.config.description, MAX_SUMMARY).rstrip(".")
        entries.append(f"{label} ({summary})" if summary else label)
    if not entries:
        return None

    lead = _skill_file()[0]["description"] + TRIGGER
    kept: list[str] = []
    for entry in entries:
        rest = len(entries) - len(kept) - 1
        tail = _more(rest) if rest else "."
        if len(lead + "; ".join([*kept, entry]) + tail) > MAX_DESCRIPTION:
            return lead + "; ".join(kept) + _more(len(entries) - len(kept))
        kept.append(entry)
    return lead + "; ".join(kept) + "."


class WikiSkillProvider(SkillCatalogProvider):
    """Serves the mindyard skill, described from the caller's tenant."""

    async def load_skills(self) -> list[Skill]:
        try:
            tenant = current_tenant()
        except TenantNotBoundError:
            return []
        description = describe(tenant)
        if description is None:
            return []
        meta, body = _skill_file()
        return [Skill(name=meta["name"], description=description, instructions=body)]
