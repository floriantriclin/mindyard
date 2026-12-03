# SPDX-License-Identifier: AGPL-3.0-or-later
"""Display rendering and write normalisation (deterministic, no model calls).

Obsidian **wikilinks** (`[[target]]`, `[[target|alias]]`) are only meaningful in
the local Obsidian vault; over MCP they are noise, a client renders them as raw
`[[brackets]]`. ``read_page`` strips them by default so the LLM never shows a
wikilink. The raw bytes stay reachable via ``raw=True`` for the edit/lint path,
which must preserve ``[[...]]`` verbatim when writing back.

Rules:
- ``[[target|alias]]`` -> keep ``alias`` (it is real prose in the sentence).
- ``[[target]]``       -> the page's name: the last path segment of the target,
  without heading anchor or ``.md``. In an index line (``- [[page]]: what it
  is``) the link *is* the subject; dropping it left ``-: what it is``.
- ``([[target]])``     -> removed with its parentheses: a citation, noise in
  display; stray whitespace is tidied.

The write path has one normalisation of its own, :func:`escape_table_pipes`: an
aliased wikilink in a Markdown table cell must escape its pipe (``[[a\\|b]]``),
or the bare ``|`` is read as a column separator and breaks *both* the table and
the link. Models forget this constantly, so it is applied on write and the
mistake becomes impossible rather than merely caught by the linter afterwards.
Rejecting the batch instead would be worse: an atomic batch carrying a whole page
would have to be regenerated over a missing backslash.

This is pure string work (regex), not reasoning: it stays inside the
"no LLM server-side" invariant. The rewrite is semantically inert (same target,
same alias) and idempotent, which is what makes it safe to apply silently, the
count is still reported back to the caller in ``write_batch``'s result.
"""

from __future__ import annotations

import re

# Inside of a wikilink: the shortest run of same-line characters that does not
# contain the closing "]]", and, for the target/alias halves of an aliased
# link, no pipe either (the pipe is the separator). Excluding *every* bracket
# (the previous rule) left any link whose target carries one unrendered, and a
# raw/ attachment legitimately does ("[[raw/notes/[important] Note…]]"), so
# read_page leaked raw "[[...]]" to the client on the pages citing it.
_INNER = r"(?:(?!\]\])[^\n])+?"
_INNER_NO_PIPE = r"(?:(?!\]\])[^\n|])+?"

# Aliased link: capture the alias (text after the pipe). Optional leading '!'
# for Obsidian embeds (![[...]]).
_ALIASED = re.compile(rf"!?\[\[{_INNER_NO_PIPE}\|({_INNER_NO_PIPE})\]\]")

# Bare link wrapped in its own parentheses, e.g. " ([[2026-03-14-reading-group]])":
# remove the whole parenthesised reference, including the leading space.
_BARE_IN_PARENS = re.compile(rf"[ \t]*\(\s*!?\[\[{_INNER}\]\]\s*\)")

# Any remaining bare link, capturing its target.
_BARE = re.compile(rf"!?\[\[({_INNER})\]\]")


def _page_name(match: re.Match[str]) -> str:
    target = match.group(1).split("#", 1)[0].strip().rstrip("/")
    name = target.rsplit("/", 1)[-1]
    return name.removesuffix(".md") or target or match.group(1)


# Tidy passes, applied only where a link was removed: a placeholder marks the
# spot. Tidying the whole text instead also ate the author's own spacing, such
# as the space French typography puts before ":", ";", "!" and "?".
_GAP = "\x00"
_GAP_RUN = re.compile(rf"{_GAP}(?:[ \t]*{_GAP})+")
_GAP_BEFORE_PUNCT = re.compile(rf"[ \t]*{_GAP}[ \t]*(?=[,.;:!?)])")
_GAP_BETWEEN = re.compile(rf"([ \t]*){_GAP}([ \t]*)")


def _close_gap(match: re.Match[str]) -> str:
    before, after = match.group(1), match.group(2)
    return " " if before and after else before + after


def strip_wikilinks(text: str) -> str:
    """Return ``text`` with Obsidian wikilinks removed for display.

    Aliased links collapse to their alias, bare links to the page's name, and a
    bare link in its own parentheses (a citation) is dropped. The result is
    plain prose with no ``[[...]]`` and no dangling empty parentheses.
    """
    # Order matters: resolve aliased links first so "[[a|b]]" becomes "b" and is
    # not caught by the bare patterns below.
    text = _ALIASED.sub(lambda m: m.group(1), text)
    if _GAP in text:  # never in Markdown; kept out so that the markers stay unambiguous
        text = text.replace(_GAP, "")
    text = _BARE_IN_PARENS.sub(_GAP, text)
    text = _BARE.sub(_page_name, text)
    # Clean up the whitespace left by the removals, and only there.
    text = _GAP_RUN.sub(_GAP, text)
    text = _GAP_BEFORE_PUNCT.sub("", text)
    return _GAP_BETWEEN.sub(_close_gap, text)


# Any wikilink, capturing its inside, used to rewrite the alias pipe on write.
_WIKILINK = re.compile(rf"!?\[\[({_INNER})\]\]")

# A pipe with no backslash in front of it: an *unescaped* alias separator.
_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


def escape_table_pipes(text: str) -> tuple[str, int]:
    """Escape unescaped alias pipes in wikilinks that sit in a table cell.

    On a table row (a line whose stripped form starts with ``|``), an unescaped
    ``|`` inside ``[[...]]`` is rewritten to ``\\|``, so it is no longer read as
    a column separator. Pipes already escaped, links outside a table, and the
    cell separators themselves are left alone.

    Deterministic, idempotent (a second pass changes nothing) and semantically
    inert: same target, same alias, only the escaping changes. Line endings are
    preserved.

    Returns ``(new_text, n_fixed)``, ``n_fixed`` counting the wikilinks rewritten.
    """
    n_fixed = 0

    def _escape(match: re.Match[str]) -> str:
        nonlocal n_fixed
        inner = match.group(1)
        if not _UNESCAPED_PIPE.search(inner):
            return match.group(0)
        n_fixed += 1
        return f"[[{_UNESCAPED_PIPE.sub(r'\\|', inner)}]]"

    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("|"):
            line = _WIKILINK.sub(_escape, line)
        out.append(line)
    return "".join(out), n_fixed
