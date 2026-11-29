"""Generate and check the Table of Contents of a Markdown file, as the VS Code extension writes it.

The fleet's READMEs keep their Table of Contents with the Markdown All in One extension, which
regenerates it on save. An agent never saves in VS Code, so a list goes stale or stays empty.
This module produces the same list, so a later save in the editor changes nothing.

It reads headings with markdown-it-py, the parser `prose_lint.py` declares beside it.

The rules:

- The TOC heading is the first heading reading "Table of Contents", HTML comments aside.
- A heading carries `<!-- omit from toc -->` at its end, or alone on the line above it, to stay out.
- Every H1 and every heading above the TOC heading, itself included, carries the marker.
- A heading after the TOC heading at an included level carries none.
- The list holds each unmarked heading after the TOC heading within the included levels.
- The first list of in-page links under the TOC heading is rewritten, a later one removed, and other content there stays.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, NamedTuple

from markdown_it import MarkdownIt

DEFAULT_LEVELS = (2, 3)
TOC_TITLE = "table of contents"
OMIT = "<!-- omit from toc -->"
BOM = b"\xef\xbb\xbf"
WORKSPACE_KEY = "markdown.extension.toc.levels"
RECOMMENDED_EXTENSION = "yzhang.markdown-all-in-one"

# Escapes and entities stay their own tokens, so an entry can be written as the source has them.
MARKDOWN = MarkdownIt("commonmark").disable("text_join")
OMIT_AT_END = re.compile(r"<!--[ \t]*omit[ \t]+(from|in)[ \t]+toc[ \t]*-->[ \t]*$", re.IGNORECASE)
OMIT_ALONE = re.compile(r"<!--[ \t]*omit[ \t]+(from|in)[ \t]+toc[ \t]*-->", re.IGNORECASE)
ANCHOR_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)]) \[.*\]\(#[^)\s]*\)\s*$")
LEVELS = re.compile(r"^\s*([1-6])\s*\.\.\s*([1-6])\s*$")
LIST_OPENERS = frozenset({"bullet_list_open", "ordered_list_open"})
# What github-slugger keeps, besides a hyphen and a space.
SLUG_CATEGORIES = frozenset({"Nd", "Nl", "Pc"})


class Heading(NamedTuple):
    """One top-level heading, its line 1-based and the rest 0-based line indexes."""

    line: int
    level: int
    raw: str
    plain: str
    omitted: bool
    legacy: bool
    inline: bool
    atx: bool
    entry: str
    edit_line: int
    above_line: int | None
    above_legacy: bool


class Parsed(NamedTuple):
    """The headings of a file, where its TOC heading ends, and its list's lines if it has one."""

    headings: list[Heading]
    toc_at: int | None
    head_end: int
    list_spans: list[tuple[int, int]]


class Finding(NamedTuple):
    """A problem and the 1-based line it is reported on."""

    line: int
    message: str


def plain_text(children: list[Any]) -> str:
    """The rendered text of inline tokens, as a browser shows it, and without raw HTML."""
    out: list[str] = []
    for child in children:
        if child.type in ("text", "text_special", "code_inline"):
            out.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            out.append(" ")
        elif child.type == "image":
            out.append(plain_text(child.children or []))
    return "".join(out).strip()


def parse(lines: list[str]) -> Parsed:
    """Every top-level heading of `lines`, setext ones included, and the TOC list after its heading."""
    source = list(lines)
    if source and source[0] == "---":
        # Front matter reads as a setext heading to the parser, so its lines are blanked.
        for j in range(1, len(source)):
            if source[j] in ("---", "..."):
                source[: j + 1] = [""] * (j + 1)
                break
    tokens = MARKDOWN.parse("\n".join(source))
    alone: dict[int, tuple[int, bool]] = {}
    found: list[Heading] = []
    opens: list[int] = []
    for i, token in enumerate(tokens):
        if token.level != 0 or token.map is None:
            continue
        if token.type == "html_block":
            m = OMIT_ALONE.fullmatch(token.content.strip())
            if m:
                alone[token.map[1]] = (token.map[0], m.group(1).lower() == "in")
        elif token.type == "heading_open":
            inline = tokens[i + 1]
            raw = inline.content.replace("\n", " ").strip()
            # The marker is one comment on the heading's last line, never one split across lines.
            marker = OMIT_AT_END.search(inline.content.split("\n")[-1].strip())
            above = alone.get(token.map[0])
            atx = token.markup.startswith("#")
            found.append(
                Heading(
                    token.map[0] + 1,
                    int(token.tag[1]),
                    raw,
                    plain_text(inline.children or []),
                    marker is not None or above is not None,
                    (marker is not None and marker.group(1).lower() == "in")
                    or (above is not None and above[1]),
                    marker is not None,
                    atx,
                    entry_source(inline.content, inline.children or []),
                    token.map[0] if atx else token.map[1] - 2,
                    above[0] if above else None,
                    above is not None and above[1],
                )
            )
            opens.append(i)
    index = toc_index(found)
    if index is None:
        return Parsed(found, None, 0, [])
    head = opens[index]
    spans: list[tuple[int, int]] = []
    n = head + 3
    while n < len(tokens) and not (tokens[n].type == "heading_open" and tokens[n].level == 0):
        token = tokens[n]
        if token.level == 0 and token.type in LIST_OPENERS and token.map is not None:
            close = next(
                k
                for k in range(n + 1, len(tokens))
                if tokens[k].level == 0 and tokens[k].type == token.type.replace("_open", "_close")
            )
            start, end = token.map
            while end > start and not lines[end - 1].strip():
                end -= 1
            if is_anchor_list(lines[start:end]):
                spans.append((start, end))
            n = close
        n += 1
    head_map = tokens[head].map
    return Parsed(found, index, head_map[1] if head_map else 0, spans)


def is_anchor_list(lines: list[str]) -> bool:
    """Whether every line of a list, nested items included, is one item reading `[...](#anchor)`.

    The shape is read from the source so that whatever entry text `expected_entries` writes is
    recognized as the list on the next run.
    """
    shown = [line for line in lines if line.strip()]
    return bool(shown) and all(ANCHOR_ITEM.match(line) for line in shown)


def headings(lines: list[str]) -> list[Heading]:
    """Every top-level heading in `lines`."""
    return parse(lines).headings


def entry_source(content: str, children: list[Any]) -> str:
    """The heading as written, without comments and with each link reduced to its text.

    The parser decides what is a link, so inline, reference, shortcut, and autolinks all reduce.
    Code spans and escapes keep their source spelling.
    """
    out: list[str] = []
    pos = 0
    for tok in children:
        if tok.type == "html_inline":
            if not tok.content.startswith("<!--"):
                # A tag can span lines, and an entry is one line.
                out.append(tok.content.replace("\n", " "))
        elif tok.type == "code_inline":
            # The parser trims a code span's padding, so the span is taken from the source as written.
            fence = re.escape(tok.markup)
            span = re.compile(f"{fence} ?{re.escape(tok.content)} ?{fence}").search(content, pos)
            out.append(span.group(0) if span else tok.markup + tok.content + tok.markup)
            pos = span.end() if span else pos
        elif tok.type in ("softbreak", "hardbreak"):
            out.append(" ")
        elif tok.type == "image":
            out.append(entry_source(content, tok.children or []))
        elif tok.type in ("link_open", "link_close"):
            continue
        elif tok.type == "text_special" or tok.type.endswith(("_open", "_close")):
            out.append(tok.markup)
        else:
            out.append(tok.content)
    return "".join(out).strip()


def slug_base(heading: Heading) -> str:
    """The GitHub anchor of a heading before any duplicate suffix."""
    kept = [
        c
        for c in heading.plain.lower()
        if c in "- "
        or unicodedata.category(c)[0] in "LM"
        or unicodedata.category(c) in SLUG_CATEGORIES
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
        if heading.entry.lower() == TOC_TITLE:
            return i
    return None


def expected_entries(found: list[Heading], index: int, levels: tuple[int, int]) -> list[str]:
    """The list lines owed after the TOC heading at `index`.

    Indentation counts from the shallowest level listed, so a document with no H2 starts flush.
    """
    anchors = slugs(found)
    low, high = levels
    listed = [
        i for i, h in enumerate(found) if i > index and low <= h.level <= high and not h.omitted
    ]
    base = max([low, min((found[i].level for i in listed), default=low)])
    indents = [2 * (found[i].level - base) for i in listed]
    # Four spaces on the first line after a blank line make a code block, so only that case starts flush.
    if indents and indents[0] >= 4:
        indents[0] = 0
    return [f"{' ' * n}- [{found[i].entry}](#{anchors[i]})" for n, i in zip(indents, listed)]


LIST_START = re.compile(r"^\s*(?:[-*+]|\d+[.)])(?:\s|$)")


def splice(lines: list[str], start: int, end: int, new: list[str]) -> list[str]:
    """`lines` with `[start, end)` replaced, one of two blank lines dropped where a removal joins them."""
    joins = (
        0 < start and end < len(lines) and not lines[start - 1].strip() and not lines[end].strip()
    )
    if not new and joins:
        end += 1
    return [*lines[:start], *new, *lines[end:]]


def laid_out(
    lines: list[str], parsed: Parsed, levels: tuple[int, int]
) -> tuple[list[str], Finding | None]:
    """`lines` with the TOC list replaced where it is, or inserted after the heading when absent.

    A second list of in-page links is removed. The second result is a finding where the list cannot
    be inserted, since the line after the heading would join it.
    """
    if parsed.toc_at is None:
        return lines, None
    entries = expected_entries(parsed.headings, parsed.toc_at, levels)
    spans = parsed.list_spans
    if spans:
        out = list(lines)
        for n, (start, end) in reversed(list(enumerate(spans))):
            new = entries if n == 0 else []
            if n == 0 and entries:
                # Blank lines alone around the list collapse to one, other neighbors stay as written.
                if all(not line.strip() for line in lines[parsed.head_end : start]):
                    start, new = parsed.head_end, ["", *new]
                tail = end
                while tail < len(lines) and not lines[tail].strip():
                    tail += 1
                if tail < len(lines) and tail > end:
                    end, new = tail, [*new, ""]
            out = splice(out, start, end, new)
        return out, None
    if not entries:
        return lines, None
    end = parsed.head_end
    first = end
    while first < len(lines) and not lines[first].strip():
        first += 1
    rest = lines[first:]
    if rest and (rest[0][:1] in (" ", "\t") or LIST_START.match(rest[0])):
        message = "the Table of Contents list cannot be inserted, since this line would join it"
        return lines, Finding(first + 1, message)
    out = [*lines[:end], "", *entries]
    return (out + ["", *rest] if rest else out), None


def check_lines(
    lines: list[str],
    levels: tuple[int, int] = DEFAULT_LEVELS,
    require: bool = False,
) -> list[Finding]:
    """Every finding for a file's lines, which carry no line ending.

    `require` makes a missing TOC heading a finding, for a repository's root README.
    """
    parsed = parse(lines)
    found, index = parsed.headings, parsed.toc_at
    if index is None:
        return [Finding(1, "README.md carries no Table of Contents heading")] if require else []
    out: list[Finding] = []
    low, high = levels
    for i, h in enumerate(found):
        if h.legacy:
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
    laid, refusal = laid_out(lines, parsed, levels)
    if refusal is not None:
        out.append(refusal)
    elif laid != lines:
        out.append(Finding(found[index].line, "Table of Contents is stale, run toc_lint.py --fix"))
    return out


def check_text(
    text: str, levels: tuple[int, int] = DEFAULT_LEVELS, require: bool = False
) -> list[Finding]:
    """The findings for a file's text, the one entry point the CLI, the gate, and the audit share."""
    return check_lines(split_text(text.removeprefix(BOM.decode("utf-8")))[0], levels, require)


def check(
    data: bytes, levels: tuple[int, int] = DEFAULT_LEVELS, require: bool = False
) -> list[Finding]:
    """The findings for a file's bytes."""
    return check_text(data.decode("utf-8"), levels, require)


def split_text(text: str) -> tuple[list[str], str]:
    """The lines of `text` without endings, and the ending the file uses."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines], eol


def split(data: bytes) -> tuple[list[str], str]:
    """The lines of `data` without endings, and the ending the file uses."""
    return split_text(data.removeprefix(BOM).decode("utf-8"))


def fix_markers(lines: list[str], levels: tuple[int, int]) -> list[str]:
    """`lines` with each omit marker added, respelled, or removed where the rules say."""
    parsed = parse(lines)
    index = parsed.toc_at
    if index is None:
        return lines
    low, high = levels
    edits: dict[int, str | None] = {}
    for i, h in enumerate(parsed.headings):
        hashes = "#" * h.level
        text = lines[h.edit_line]
        if h.level == 1 or i <= index:
            if h.above_line is not None and h.above_legacy:
                edits[h.above_line] = OMIT
            if not h.omitted:
                edits[h.edit_line] = (
                    " ".join(p for p in (hashes, h.raw, OMIT) if p)
                    if h.atx
                    else f"{text.rstrip()} {OMIT}"
                )
            elif h.inline and h.legacy:
                edits[h.edit_line] = (
                    " ".join(p for p in (hashes, OMIT_AT_END.sub(OMIT, h.raw)) if p)
                    if h.atx
                    else OMIT_AT_END.sub(OMIT, text.rstrip())
                )
        elif low <= h.level <= high and h.omitted:
            if h.above_line is not None:
                edits[h.above_line] = None
            if h.inline:
                cut = OMIT_AT_END.sub("", h.raw).rstrip()
                edits[h.edit_line] = (
                    " ".join(p for p in (hashes, cut) if p)
                    if h.atx
                    else OMIT_AT_END.sub("", text).rstrip()
                )
        elif h.omitted:
            # Outside the listed levels the marker stays, and only its legacy spelling is respelled.
            if h.above_line is not None and h.above_legacy:
                edits[h.above_line] = OMIT
            if h.inline and h.legacy:
                edits[h.edit_line] = (
                    " ".join(p for p in (hashes, OMIT_AT_END.sub(OMIT, h.raw)) if p)
                    if h.atx
                    else OMIT_AT_END.sub(OMIT, text.rstrip())
                )
    return [edits.get(n, line) for n, line in enumerate(lines) if edits.get(n, line) is not None]  # type: ignore[misc]


def fix(data: bytes, levels: tuple[int, int] = DEFAULT_LEVELS) -> bytes:
    """The file's bytes with markers and list rewritten, line endings and byte order mark kept.

    A file with no TOC heading comes back unchanged.
    """
    lines, eol = split(data)
    marked = fix_markers(lines, levels)
    out, refusal = laid_out(marked, parse(marked), levels)
    if refusal is not None:
        out = marked
    if out == lines:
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
