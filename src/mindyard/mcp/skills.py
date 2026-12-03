# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mindyard skill, served with the tools through the MCP Skills extension.

The editorial method lives in one file, ``mindyard/skill/SKILL.md``: installed by
hand in a client without the extension (SEP-2640), served by this module to a
client that has it.

It is served verbatim, the same for every caller. A description naming the
caller's wikis was tried and dropped: hosts list skills once, when the connector
connects (claude.ai ignores ``ttlMs``), and SEP-2640 defines no change
notification. Every new or renamed wiki then changed the skill's digest, so each
new conversation began with a failed load until the user reconnected.

The catalog is still loaded inside the tenant gate: a refused caller reaches
nothing. FastMCP also loads it outside any request (no tenant bound); it then
gets an empty one.
"""

from __future__ import annotations

import functools
from importlib.resources import files

from fastmcp.skills import Skill
from fastmcp.skills.provider import SkillCatalogProvider

from mindyard.tenancy import TenantNotBoundError, current_tenant


@functools.cache
def packaged_skill() -> Skill:
    """The skill as shipped in the package."""
    text = files("mindyard").joinpath("skill/SKILL.md").read_text(encoding="utf-8")
    return Skill.from_files({"SKILL.md": text})


class WikiSkillProvider(SkillCatalogProvider):
    """Serves the mindyard skill to any caller the gate let in."""

    async def load_skills(self) -> list[Skill]:
        try:
            current_tenant()
        except TenantNotBoundError:
            return []
        return [packaged_skill()]
