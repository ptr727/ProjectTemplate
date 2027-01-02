"""The text reading the fidelity tools share, so each one splits a document at the same boundaries.

Fences, headings, and links come from markdown-it-py. So every tool that imports this module runs
under `uv run --no-project --script`, or imports it only on the path that reads a document.
"""

import functools
import importlib.util
import pathlib
import re
from collections.abc import Callable, Iterable
from types import ModuleType
from typing import TYPE_CHECKING, Any, NamedTuple

import markdown_it
from markdown_it.common.utils import normalizeReference
from markdown_it.helpers import parseLinkDestination
from markdown_it.rules_block import StateBlock, reference
from markdown_it.token import Token

if TYPE_CHECKING:
    from markdown_it.helpers.parse_link_destination import _Result

# A `uses: <action>@<40-hex sha>` pin plus an optional version-shaped comment, which Dependabot bumps per repo.
_ACTION_PIN = re.compile(r"(\buses:[ \t]*[^\s@]+)@[0-9a-fA-F]{40}(?:[ \t]+#[ \t]*v?[0-9][\w.\-]*)?")
# A job's `needs:` list, inline, scalar, or block, which a repo prunes to the targets it vendors.
_JOB_NEEDS = re.compile(
    r"(^[ \t]*)needs:[ \t]*"
    r"(?:\[[^\]\n]*\]"
    r"|[A-Za-z0-9_.\-]+[ \t]*(?=\n|$)"
    r"|(?:\n[ \t]+-[ \t]*[A-Za-z0-9_.\-]+[ \t]*)+)",
    re.MULTILINE,
)

# Block rules only, since a region boundary is a block fact, and skipping the inline pass keeps a parse per file cheap.
# Tables are on because GitHub renders them, and a table changes where a block ends.
_BLOCKS: markdown_it.MarkdownIt = (
    markdown_it.MarkdownIt("commonmark", {"inline_definitions": True})
    .enable("table")
    .disable("inline")
)

_LINKS: markdown_it.MarkdownIt = markdown_it.MarkdownIt("commonmark").enable("table")

_TOC_CORE = (
    pathlib.Path(__file__).resolve().parents[1]
    / ".github"
    / "actions"
    / "prose-gate"
    / "markdown_toc.py"
)


def _reference(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    """The parser's definition rule, which also keeps on the token the lines it read.

    Only the parser knows whether a `>` opening a line is a quote marker or text. So each line is
    kept from where the parser starts reading it.
    """
    found: bool = reference(state, start_line, end_line, silent)
    if found and not silent:
        state.tokens[-1].meta["source"] = "\n".join(
            state.src[state.bMarks[i] + state.tShift[i] : state.eMarks[i]]
            for i in range(start_line, state.line)
        )
    return found


_BLOCKS.block.ruler.at("reference", _reference)


@functools.lru_cache(maxsize=16)
def _tokens(text: str) -> list[Token]:
    """The block tokens of `text`, held because one caller reads a document's headings and its code blocks both."""
    tokens: list[Token] = _BLOCKS.parse(text)
    return tokens


class Heading(NamedTuple):
    """An ATX heading: its zero-based line, its level, and its parsed text."""

    line: int
    level: int
    text: str


class CodeBlock(NamedTuple):
    """A fenced or indented code block as the `[start, end)` lines it spans."""

    start: int
    end: int
    fenced: bool
    closed: bool


class LinkDefinition(NamedTuple):
    """A reference definition: its label and destination as written, its zero-based line, and the line after its last."""

    label: str
    url: str
    line: int
    end: int


def normalize_line_endings(text: str) -> str:
    """`text` with CRLF and bare CR line endings turned into LF, and nothing else changed."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize(text: str) -> str:
    """`text` with line endings, action pins, and job `needs:` lists neutralized, the drift governed elsewhere.

    This is not placeholder masking, see spec/fidelity-model.md "Normalization".
    """
    text = normalize_line_endings(text)
    text = _ACTION_PIN.sub(r"\1@<pin>", text)
    return _JOB_NEEDS.sub(r"\1needs: <needs>", text)


def headings(text: str) -> list[Heading]:
    """Every ATX heading at the top level of `text`, in order.

    A setext heading is left out, since every region this reads is opened by a `#` line. A heading
    inside a code block is content, which is why a parser reads this at all. So is one quoted in a
    blockquote or nested in a list item, since neither opens a section of the document.
    """
    tokens = _tokens(text)
    return [
        Heading(t.map[0], int(t.tag[1]), tokens[i + 1].content.strip())
        for i, t in enumerate(tokens)
        if t.type == "heading_open" and t.markup.startswith("#") and t.map and t.level == 0
    ]


def code_blocks(text: str) -> list[CodeBlock]:
    """Every fenced and indented code block in `text`, in order, at any nesting depth.

    A fence the parser ends with its container, or with the document, rather than at a closing line,
    reads as not `closed`. Copied elsewhere, such a fence can run on into whatever follows it.
    """
    out: list[CodeBlock] = []
    for t in _tokens(text):
        if t.type not in ("fence", "code_block") or not t.map:
            continue
        start, end = t.map
        fenced = t.type == "fence"
        # A closed fence spans its opener, its content, and its closer, so one line is left over.
        # A final content line with no newline after it still counts as a line.
        content = t.content.count("\n") + (1 if t.content and not t.content.endswith("\n") else 0)
        closed = not fenced or end - start - 1 - content == 1
        out.append(CodeBlock(start, end, fenced, closed))
    return out


def code_lines(text: str, fenced_only: bool = False) -> frozenset[int]:
    """The zero-based lines of `text` that sit inside a code block, where a marker is content.

    `fenced_only` leaves an indented block's lines out, for a reader that treats only a fenced
    sample as shown rather than used.
    """
    return frozenset(
        line
        for block in code_blocks(text)
        if block.fenced or not fenced_only
        for line in range(block.start, block.end)
    )


def reference_key(label: str) -> str:
    """`label` folded the way the parser matches a reference to its definition, so `[Docs]` finds `[docs]`."""
    key: str = normalizeReference(label)
    return key


def link_definitions(text: str) -> list[LinkDefinition]:
    """The reference definitions `text` renders, in document order, one per folded label.

    The parser decides which lines are definitions. So one inside a code block is content, and so is
    one that would interrupt a paragraph. Of two whose labels fold together the first wins, as it
    does when GitHub renders the document. The parser keeps each label as written. Its destination
    is stored normalized. So its own destination reader runs again here on the line that holds the
    destination, to say where that ends. The destination comes back as written, without the `<>`
    around it, and a space outside ASCII stays in it. `text` is expected with its line endings
    normalized, so a definition's line indexes `text.split("\\n")`.
    """
    found: list[LinkDefinition] = []
    seen: set[str] = set()
    for t in _tokens(text):
        if t.type != "definition" or t.meta["id"] in seen:
            continue
        seen.add(t.meta["id"])
        label: str = t.meta["label"]
        assert t.map is not None, f"the parser placed the definition {label!r} on no line"
        start, end = t.map
        source: str = t.meta["source"]
        line = source.removeprefix(f"[{label}]:").lstrip(" \t\n").split("\n", 1)[0]
        read: _Result = parseLinkDestination(line, 0, len(line))
        assert read.ok, f"the parser took the definition {label!r} and refused its destination"
        url = line[: read.pos]
        if url.startswith("<"):
            url = url[1:-1]
        found.append(LinkDefinition(label, url, start, end))
    return found


def link_targets(text: str) -> list[str]:
    """Each distinct destination `text` links to.

    That is every link and image the parser reads, autolinks included, in the order they appear.
    After them comes every reference definition in its own order, used or not, and so does each
    duplicate the parser resolves nothing to. A carried definition carries its destination either
    way. Markup in a code span or a code block is content rather than a link. Every destination is
    read back from the parser's form decoded, so a link and its definition compare as one target.
    """
    targets: list[str] = []
    env: dict[str, Any] = {}
    stack: list[Token] = list(reversed(_LINKS.parse(text, env)))
    while stack:
        token = stack.pop()
        attr = {"link_open": "href", "image": "src"}.get(token.type)
        if attr:
            targets.append(_LINKS.normalizeLinkText(str(token.attrs[attr])))
        stack.extend(reversed(token.children or []))
    refs: list[dict[str, Any]] = [
        *env.get("references", {}).values(),
        *env.get("duplicate_refs", []),
    ]
    refs.sort(key=lambda r: r["map"][0])
    targets += [_LINKS.normalizeLinkText(r["href"]) for r in refs]
    return list(dict.fromkeys(targets))


def sections(text: str) -> list[tuple[Heading, int | None]]:
    """`(heading, end)` for each level-two region of `text`, in order, the one place a level-two region's extent is decided.

    The heading line is inside the region and the next level-two heading ends it. `end` is that
    heading's line, or None for a region that runs to the end of the document, so `lines[h.line:end]`
    slices the region either way.
    """
    starts = [h for h in headings(text) if h.level == 2]
    return [(h, starts[i + 1].line if i + 1 < len(starts) else None) for i, h in enumerate(starts)]


def section_key(name: str) -> str:
    """The lookup key for a section name: stripped, then lowercased.

    `lower()` rather than `casefold()` is intended, since fleet headings are ASCII and the two agree
    there.
    """
    return name.strip().lower()


def section_span(text: str, heading: str) -> tuple[int, int | None] | None:
    """The `[start, end)` lines of the first `## <heading>` region, or None when `text` has none.

    `end` is None for a region that runs to the end of the document. The match is on the parsed
    heading text, case-folded, so a re-cased heading is found rather than read as absent.
    """
    want = section_key(heading)
    return next(((h.line, end) for h, end in sections(text) if section_key(h.text) == want), None)


def extract_section(text: str, heading: str) -> str | None:
    """The normalized `## <heading>` region, heading line included, up to the next H2, or None.

    The heading is found by its folded text. Its exact bytes are part of the region, so a re-cased
    heading is found and still reads as drift.
    """
    base = normalize(text)
    span = section_span(base, heading)
    if span is None:
        return None
    return "\n".join(base.split("\n")[span[0] : span[1]])


@functools.cache
def toc_core() -> ModuleType:
    """The action-owned Table of Contents module, which ships to downstream repositories beside the gate.

    It also holds the slug rule a generated list links by, and the audit reads it through this loader.
    """
    spec = importlib.util.spec_from_file_location("markdown_toc_core", _TOC_CORE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_TOC_CORE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def heading_slug(text: str) -> str:
    """The anchor GitHub derives from a heading's text, read as the Table of Contents tooling reads it.

    The markup is reduced to its plain text first, so an anchor read here is the anchor a generated list links to.
    Markup that resolves against the document's reference definitions, such as a reference link or image, is the exception.
    """
    core = toc_core()
    reduced: tuple[str, str] = core.reduce_heading(text, {})
    slug: str = core.slug_base(reduced[1])
    return slug


def heading_regions(
    text: str, key: Callable[[str], str], want: str
) -> list[tuple[Heading, int | None]]:
    """`(heading, end)` for each heading at any level whose `key(text)` is `want`, in order.

    The heading line is inside the region and the next heading at its level or above ends it, level
    one included. `end` is that heading's line, or None for a region that runs to the end of the
    document, so `lines[h.line:end]` slices the region either way. A level-two region a manifest
    names ends only at the next H2, which `sections` decides instead. The caller picks the duplicate
    policy, since one caller takes the first match and another refuses two.
    """
    found = headings(text)
    return [
        (h, next((n.line for n in found[i + 1 :] if n.level <= h.level), None))
        for i, h in enumerate(found)
        if key(h.text) == want
    ]


def extract_anchored(text: str, anchor: str) -> str | None:
    """The normalized region of the first heading at any level whose slug is `anchor`, or None.

    The region runs from that heading line up to the next heading at its level or above. A
    duplicate heading's `-1` suffix is not modeled, so `anchor` names the first heading it slugs to.
    """
    base = normalize(text)
    found = heading_regions(base, heading_slug, anchor)
    if not found:
        return None
    h, end = found[0]
    return "\n".join(base.split("\n")[h.line : end])


def strip_sections(text: str, names: Iterable[str], keep_pins: bool = False) -> str:
    """`text` with each named `## <heading>` region removed by position, normalized unless `keep_pins`.

    Positional, so an identical passage elsewhere in the document survives.
    """
    want = {section_key(n) for n in names}
    base = normalize_line_endings(text) if keep_pins else normalize(text)
    lines = base.split("\n")
    dropped: set[int] = set()
    for h, end in sections(base):
        if section_key(h.text) in want:
            dropped.update(range(h.line, len(lines) if end is None else end))
    return "\n".join(ln for i, ln in enumerate(lines) if i not in dropped)
