"""Generate and check the Table of Contents of a Markdown file, as the VS Code extension writes it.

The fleet's READMEs keep their Table of Contents with the Markdown All in One extension, which
regenerates it on save. An agent never saves in VS Code, so a list goes stale or stays empty.
This module produces the same list, so a later save in the editor changes nothing.

Standard library only, since it ships inside the prose-gate composite action beside `prose_lint.py`.

The rules:

- The TOC heading is the first ATX heading reading "Table of Contents", HTML comments aside.
- A heading carries `<!-- omit from toc -->` at its end to stay out of the list.
- Every H1 and every heading above the TOC heading, itself included, carries the marker.
- A heading after the TOC heading at an included level carries none.
- The list holds each unmarked heading after the TOC heading within the included levels.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple

DEFAULT_LEVELS = (2, 3)
TOC_TITLE = "table of contents"
OMIT = "<!-- omit from toc -->"
BOM = b"\xef\xbb\xbf"
WORKSPACE_KEY = "markdown.extension.toc.levels"
RECOMMENDED_EXTENSION = "yzhang.markdown-all-in-one"

ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
CLOSING_HASHES = re.compile(r"(?:^|[ \t]+)#+$")
COMMENT = re.compile(r"<!--.*?-->")
OMIT_AT_END = re.compile(r"<!--\s*omit\s+(from|in)\s+toc\s*-->\s*$", re.IGNORECASE)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
LINK = re.compile(r"!?\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])")
TAG = re.compile(r"</?[A-Za-z][^<>]*>")
LEVELS = re.compile(r"^\s*([1-6])\s*\.\.\s*([1-6])\s*$")


class Heading(NamedTuple):
    """One ATX heading outside a fence, its line 1-based."""

    line: int
    level: int
    raw: str
    omitted: bool
    legacy_marker: bool


class Finding(NamedTuple):
    """A problem and the 1-based line it is reported on."""

    line: int
    message: str


def fence_state(line: str, open_fence: tuple[str, int] | None) -> tuple[str, int] | None:
    """The fence still open after `line`, given the one open before it."""
    m = FENCE.match(line)
    if m is None:
        return open_fence
    marks, rest = m.group(1), m.group(2)
    if open_fence is None:
        # A backtick fence cannot carry a backtick in its info string.
        return None if marks[0] == "`" and "`" in rest else (marks[0], len(marks))
    closes = marks[0] == open_fence[0] and len(marks) >= open_fence[1] and not rest.strip()
    return None if closes else open_fence


def headings(lines: list[str]) -> list[Heading]:
    """Every ATX heading in `lines` that is not inside a fenced code block."""
    out: list[Heading] = []
    open_fence: tuple[str, int] | None = None
    for number, line in enumerate(lines, 1):
        was_open = open_fence is not None
        open_fence = fence_state(line, open_fence)
        if was_open or open_fence is not None:
            continue
        m = ATX.match(line)
        if m is None:
            continue
        body = CLOSING_HASHES.sub("", m.group(2) or "").rstrip()
        marker = OMIT_AT_END.search(body)
        out.append(
            Heading(
                number,
                len(m.group(1)),
                body,
                marker is not None,
                marker is not None and marker.group(1).lower() == "in",
            )
        )
    return out


def entry_text(heading: Heading) -> str:
    """The heading text the list shows, without comments, and with each link reduced to its text."""
    return LINK.sub(r"\1", COMMENT.sub("", heading.raw)).strip()


def slug_base(heading: Heading) -> str:
    """The GitHub anchor of a heading before any duplicate suffix."""
    text = TAG.sub("", entry_text(heading))
    text = text.replace("`", "").replace("*", "")
    text = re.sub(r"(?<!\w)_+(.+?)_+(?!\w)", r"\1", text).lower()
    kept = [
        c
        for c in text
        if c in "- _" or unicodedata.category(c)[0] in "LMN" or unicodedata.category(c) == "Pc"
    ]
    return "".join(kept).replace(" ", "-")


def slugs(found: list[Heading]) -> list[str]:
    """The anchor of each heading in document order, a repeat taking `-1`, `-2`, and so on."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for heading in found:
        base = slug_base(heading)
        candidate, count = base, seen.get(base, 0)
        while candidate in seen:
            count += 1
            candidate = f"{base}-{count}"
        seen[base] = count
        seen[candidate] = 0
        out.append(candidate)
    return out


def toc_index(found: list[Heading]) -> int | None:
    """The index of the first heading reading "Table of Contents", or None."""
    for i, heading in enumerate(found):
        if entry_text(heading).lower() == TOC_TITLE:
            return i
    return None


def expected_entries(found: list[Heading], index: int, levels: tuple[int, int]) -> list[str]:
    """The list lines owed after the TOC heading at `index`."""
    anchors = slugs(found)
    low, high = levels
    return [
        f"{'  ' * (h.level - low)}- [{entry_text(h)}](#{anchors[i]})"
        for i, h in enumerate(found)
        if i > index and low <= h.level <= high and not h.omitted
    ]


def region(lines: list[str], found: list[Heading], index: int) -> tuple[int, int]:
    """The 0-based slice of `lines` after the TOC heading and before the next heading."""
    start = found[index].line
    end = found[index + 1].line - 1 if index + 1 < len(found) else len(lines)
    return start, end


def check_lines(
    lines: list[str],
    levels: tuple[int, int] = DEFAULT_LEVELS,
    require: bool = False,
) -> list[Finding]:
    """Every finding for a file's lines, which carry no line ending.

    `require` makes a missing TOC heading a finding, for a repository's root README.
    """
    found = headings(lines)
    index = toc_index(found)
    if index is None:
        return [Finding(1, "README.md carries no Table of Contents heading")] if require else []
    out: list[Finding] = []
    low, high = levels
    for i, h in enumerate(found):
        if h.legacy_marker:
            out.append(
                Finding(h.line, "use <!-- omit from toc --> rather than <!-- omit in toc -->")
            )
        if h.level == 1 and not h.omitted:
            out.append(Finding(h.line, f"H1 heading must end with {OMIT}"))
        elif i <= index and not h.omitted:
            out.append(
                Finding(h.line, f"heading at or above the Table of Contents must end with {OMIT}")
            )
        elif i > index and h.level > 1 and low <= h.level <= high and h.omitted:
            out.append(Finding(h.line, f"heading at an included level must not carry {OMIT}"))
    start, end = region(lines, found, index)
    want = want_region(expected_entries(found, index, levels), end == len(lines))
    if lines[start:end] != want:
        out.append(
            Finding(found[index].line, "Table of Contents is stale, run markdown_toc.py --fix")
        )
    return out


def want_region(entries: list[str], at_end: bool) -> list[str]:
    """The lines owed between the TOC heading and the next heading, or the end of the file."""
    if not entries:
        return [] if at_end else [""]
    return ["", *entries] if at_end else ["", *entries, ""]


def check(
    data: bytes, levels: tuple[int, int] = DEFAULT_LEVELS, require: bool = False
) -> list[Finding]:
    """The findings for a file's bytes."""
    lines, _ = split(data)
    return check_lines(lines, levels, require)


def split(data: bytes) -> tuple[list[str], str]:
    """The lines of `data` without endings, and the ending the file uses."""
    text = data.removeprefix(BOM).decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines], eol


def fix_markers(lines: list[str], levels: tuple[int, int]) -> list[str]:
    """`lines` with each omit marker added, respelled, or removed where the rules say.

    Only the heading lines change, so the line numbers of every heading stay as they were.
    """
    found = headings(lines)
    index = toc_index(found)
    if index is None:
        return lines
    low, high = levels
    out = list(lines)
    for i, h in enumerate(found):
        hashes = "#" * h.level
        if h.level == 1 or i <= index:
            if not h.omitted:
                out[h.line - 1] = f"{hashes} {h.raw} {OMIT}".replace("#  ", "# ", 1).rstrip()
            elif h.legacy_marker:
                out[h.line - 1] = f"{hashes} {OMIT_AT_END.sub(OMIT, h.raw)}"
        elif low <= h.level <= high and h.omitted:
            out[h.line - 1] = f"{hashes} {OMIT_AT_END.sub('', h.raw).rstrip()}".rstrip()
    return out


def fix(data: bytes, levels: tuple[int, int] = DEFAULT_LEVELS) -> bytes:
    """The file's bytes with markers and list rewritten, line endings and byte order mark kept.

    A file with no TOC heading comes back unchanged.
    """
    lines, eol = split(data)
    lines = fix_markers(lines, levels)
    found = headings(lines)
    index = toc_index(found)
    if index is None:
        return data
    start, end = region(lines, found, index)
    new = want_region(expected_entries(found, index, levels), end == len(lines))
    out = [*lines[:start], *new, *lines[end:]]
    if out == split(data)[0]:
        return data
    final = data.endswith(b"\n")
    body = eol.join(out) + (eol if final else "")
    return (BOM if data.startswith(BOM) else b"") + body.encode("utf-8")


def strip_jsonc(text: str) -> str:
    """`text` without comments and trailing commas, leaving string contents alone."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def workspace_settings(text: str) -> dict[str, object] | None:
    """The parsed workspace document of a `.code-workspace` file, or None when it does not parse."""
    try:
        doc = json.loads(strip_jsonc(text))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def levels_from_workspace(text: str | None) -> tuple[int, int]:
    """The TOC levels a workspace file sets, or the default where it sets none that read."""
    doc = workspace_settings(text) if text is not None else None
    settings = doc.get("settings") if doc else None
    value = settings.get(WORKSPACE_KEY) if isinstance(settings, dict) else None
    m = LEVELS.match(value) if isinstance(value, str) else None
    if m is None or int(m.group(1)) > int(m.group(2)):
        return DEFAULT_LEVELS
    return int(m.group(1)), int(m.group(2))


def workspace_findings(text: str) -> list[str]:
    """What a workspace file lacks of the TOC settings the fleet pins."""
    doc = workspace_settings(text)
    if doc is None:
        return ["the workspace file does not parse as JSON with comments"]
    settings = doc.get("settings")
    extensions = doc.get("extensions")
    out: list[str] = []
    value = settings.get(WORKSPACE_KEY) if isinstance(settings, dict) else None
    if value != "2..3":
        out.append(f'settings["{WORKSPACE_KEY}"] must be "2..3"')
    recommended = extensions.get("recommendations") if isinstance(extensions, dict) else None
    names = (
        [r.lower() for r in recommended if isinstance(r, str)]
        if isinstance(recommended, list)
        else []
    )
    if RECOMMENDED_EXTENSION not in names:
        out.append(f"extensions.recommendations must list {RECOMMENDED_EXTENSION}")
    return out


def repo_levels(root: Path) -> tuple[int, int]:
    """The TOC levels set by the first `*.code-workspace` file at `root`, else the default."""
    for path in sorted(root.glob("*.code-workspace")):
        try:
            return levels_from_workspace(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return DEFAULT_LEVELS
    return DEFAULT_LEVELS
