#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2"]
# ///
"""Read one reviewer's body into the small typed result the gate in `pr_review.py` decides on.

The reviewer's wording and layout change without notice and with no programmatic API, so every
spelling this reads lives in `reviewers/<name>.json` rather than here. A changed spelling is a
data edit plus one fixture. A part of a body this cannot place is a one-line note. One that can
hold a finding also carries its own text as an unplaced part. `read` never raises. A body it
trips on reads as no refusal, `unknown` coverage and verdict, and the whole body unplaced. A new
shape reaches the gate as text, never a crash.

The body is parsed with markdown-it-py. A code span, a fence, or an indented block is therefore a token
of its own and never reads as markup. Only Copilot's current overview format, the one carrying the
`ccr-overview-v2` marker, is read. A Copilot body in any other layout reads as one unplaced part.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, NamedTuple

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.html_inline import html_inline
from markdown_it.token import Token
from pr_review_payload import Node

VOCABULARY = Path(__file__).resolve().parent / "reviewers"
REVIEWERS = ("copilot", "coderabbit", "qodo")
COVERAGE = ("full", "partial", "none", "unknown")
REFUSALS = ("none", "quota", "file_count", "excluded", "error", "unknown")
VERDICTS = ("clean", "flagging", "unknown")
KINDS = ("open", "suppressed", "previously_missed")
# Every key a vocabulary file carries, and the shape each value takes.
# A test holds each file to this, so a key the reader uses cannot be missing from one.
KEYS = {
    "login": str,
    "vetted": bool,
    "format_marker": str,
    "comment_heading": str,
    "refusal_openings": list,
    "refusal_kinds": dict,
    "coverage_prose": list,
    "rate_limit_service": str,
    "rate_limit": list,
    "verdicts": dict,
    "headings": list,
    "sections": dict,
    "closed_badges": list,
    "skipped_files": list,
    "skipped_entry": str,
    "labels": list,
    "finding_lists": list,
    "severity_line": list,
    "effort": str,
    "table_header": str,
    "table_findings": str,
    "table_finding_marker": str,
    "table_unread_note": str,
    "discussion_link": str,
}

FLEET_REVIEW = re.compile(
    r"<!--\s*fleet-review:\s*reviewed=(\d+)\s+changed=(\d+)\s*-->", re.IGNORECASE
)
TAG = re.compile(r"<(/?)(details|summary)(?=[\s/>])[^>]*>", re.IGNORECASE)
ANY_TAG = re.compile(r"<[^<>]*>")
# A severity badge is a `picture` whose only text is its `img` alt, kept so a printed finding says it.
BADGE = re.compile(
    r"<picture\b(?:(?!</?picture\b).)*?\salt=(?:\"([^\"]*)\"|'([^']*)')(?:(?!</?picture\b).)*?"
    r"</picture>",
    re.DOTALL | re.IGNORECASE,
)
QUOTED = re.compile(r"^\s*(?:>\s?)+")
WRAPPER = re.compile(r"<(/?)(?:dl|dd)\s*>", re.IGNORECASE)
COUNT_ONLY = re.compile(r"(?:&nbsp;|\s)*(?P<n>[1-9]\d*)")
SPOT = re.compile(r"(?P<path>.+):L?(?P<start>\d+)(?:\s*[-\u2013]\s*L?(?P<end>\d+))?")
EXCUSED = ("ADDED", "MODIFIED", "RENAMED", "DELETED")
# A count longer than this is an identifier rather than anything a review states.
COUNT_DIGITS = 4
FINGERPRINT_HEX = 12
CARRIED_SHARE = 2 / 3
CARRIED_MIN = 2
CARRIED_WORD = re.compile(r"[a-z0-9]{5,}")
EXCERPT_LINES = 12
EXCERPT_WIDTH = 160
NOTE_WIDTH = 80

PARSER: MarkdownIt = MarkdownIt("commonmark").enable("table")
BREAK = re.compile(r"\r\n?|\n")
CUT_SHORT = "a skipped-files list naming "


def spanned(rule: Callable[[StateInline, bool], bool]) -> Callable[[StateInline, bool], bool]:
    """An inline rule, recording on the token it adds where its inline source starts and ends.

    A wrapped code span or tag leaves no break token, so only that offset places a later tag.
    """

    def run(state: StateInline, silent: bool) -> bool:
        at = state.pos
        found = rule(state, silent)
        if found and not silent:
            state.tokens[-1].meta.update(at=at, end=state.pos)
        return found

    return run


PARSER.inline.ruler.at("html_inline", spanned(html_inline))


class Section(NamedTuple):
    """One counted section: its kind, the count its label states, its title, and its text.

    `findings` is None where the label states a count this reader cannot believe. A headed section's
    leaves out each finding a thread carries.
    """

    kind: str
    findings: int | None
    title: str
    text: str


class Unplaced(NamedTuple):
    """One part of a body the reader cannot place: the note naming it, and the part's own text.

    No part shares its note with another part or note of one body, since an acknowledgment keys on
    it. Where it would, each part's or label's note sharing it names its source line. It also names
    its place on that line where another sharing it opens there too.
    """

    note: str
    text: str


class Item(NamedTuple):
    """One findings-list item: its text on one line, and each `path:line` range its code spans name.

    `paths` is each code span that names no line, a path this reads only where the item has no range.
    """

    text: str
    spans: tuple[tuple[str, int, int], ...]
    paths: tuple[str, ...] = ()


class Reading(NamedTuple):
    """What one body says, in the fields the gate reads.

    `open` is the count of open findings the body states, None where it states none or one this
    reader cannot believe. `listed` is the larger of the items its findings lists hold and the
    file table's findings, since both name the same findings. A `Findings` cell counts each finding
    marker it carries, and once where it carries none, so the table alone can still undercount. A
    notes cell counts its markers alone, so a filler row counts as nothing, and lists one item each.
    A marker quoted in a code span is no marker.
    `listed_items` is each findings-list item, or each notes cell where those name more. Each
    prints with a mark wherever the digest prints its findings with no thread.
    `unthreaded` is how many findings it names that no thread on the pull request carries.
    `table` is the paths the body's file table names, None where it carries no table. `table_unread`
    is each of those in a row noted as possibly not reviewed, or whose note cannot be read. `unplaced`
    is each part the reader cannot place, with its text, the subset of `notes` that can hold a
    finding.
    """

    coverage: str = "unknown"
    coverage_line: str = ""
    refusal: str = "unknown"
    verdict: str = "unknown"
    verdict_heading: str = ""
    headline: str = ""
    effort: str = "unknown"
    effort_source: str = "unknown"
    open: int | None = None
    entries: int = 0
    listed: int = 0
    listed_items: tuple[Item, ...] = ()
    unthreaded: int = 0
    sections: tuple[Section, ...] = ()
    table: tuple[str, ...] | None = None
    table_unread: tuple[str, ...] = ()
    rate_limited: str | None = None
    marked: bool = False
    notes: tuple[str, ...] = ()
    unplaced: tuple[Unplaced, ...] = ()

    def held(self, kind: str) -> int | None:
        """The findings in sections of `kind`, by their stated counts, None where one is unbelievable."""
        return total(s.findings for s in self.sections if s.kind == kind)

    @property
    def counts(self) -> dict[str, int | None]:
        """The findings by section: threaded, suppressed, and previously missed."""
        return {
            "threaded": self.open or 0,
            "suppressed": self.held("suppressed"),
            "previously_missed": self.held("previously_missed"),
        }


def load(name: str) -> dict[str, Any]:
    """The vocabulary in `reviewers/<name>.json`."""
    text = (VOCABULARY / f"{name}.json").read_text(encoding="utf-8")
    vocabulary: dict[str, Any] = json.loads(text)
    return vocabulary


def compiled(vocabulary: dict[str, Any]) -> dict[str, Any]:
    """The vocabulary with every pattern compiled, case-insensitively, so a typo fails at import."""

    def each(patterns: list[str]) -> list[re.Pattern[str]]:
        return [re.compile(p, re.IGNORECASE) for p in patterns]

    return {
        **vocabulary,
        "refusal_openings": each(vocabulary["refusal_openings"]),
        "refusal_kinds": {k: each(v) for k, v in vocabulary["refusal_kinds"].items()},
        "rate_limit": each(vocabulary["rate_limit"]),
        "coverage_prose": each(vocabulary["coverage_prose"]),
        "verdicts": {k: each(v) for k, v in vocabulary["verdicts"].items()},
        "headings": each(vocabulary["headings"]),
        "sections": {k: each(v) for k, v in vocabulary["sections"].items()},
        "closed_badges": each(vocabulary["closed_badges"]),
        "skipped_files": each(vocabulary["skipped_files"]),
        "skipped_entry": re.compile(vocabulary["skipped_entry"] or r"(?!)", re.IGNORECASE),
        "labels": each([re.escape(x) for x in vocabulary["labels"]]),
        "finding_lists": each([re.escape(x) for x in vocabulary["finding_lists"]]),
        "severity_line": each([re.escape(x) for x in vocabulary["severity_line"]]),
        "comment_heading": re.compile(vocabulary["comment_heading"] or r"(?!)", re.IGNORECASE),
        "effort": re.compile(vocabulary["effort"] or r"(?!)", re.IGNORECASE),
        "discussion_link": re.compile(vocabulary["discussion_link"] or r"(?!)"),
        "table_findings": re.compile(vocabulary["table_findings"] or r"(?!)", re.IGNORECASE),
        "table_finding_marker": re.compile(vocabulary["table_finding_marker"] or r"(?!)"),
        "table_unread_note": re.compile(vocabulary["table_unread_note"] or r"(?!)", re.IGNORECASE),
    }


VOCABULARIES = {name: compiled(load(name)) for name in REVIEWERS}
LOGINS = {v["login"]: name for name, v in VOCABULARIES.items()}


def label(text: str) -> str:
    """Text as the vocabulary matches it: tags, emphasis, and non-ASCII dropped, lower case."""
    text = ANY_TAG.sub(" ", text)
    text = "".join(c for c in text if c.isascii())
    text = re.sub(r"[*_`]", "", text)
    return " ".join(text.split()).lower()


def plain(text: str) -> str:
    """Raw source as a person reads it, badges reduced to their alt text and other tags dropped."""
    text = BADGE.sub(lambda m: f"[{m.group(1) or m.group(2)}]", text)
    text = ANY_TAG.sub("", text)
    return text


def matched(patterns: list[re.Pattern[str]], text: str) -> re.Match[str] | None:
    """The first pattern that matches the whole of `text`."""
    return next((m for p in patterns if (m := p.fullmatch(text))), None)


def spelled(vocab: dict[str, Any], name: str) -> tuple[str, re.Match[str]] | None:
    """The section kind a label is spelled as, with the spelling's match, or None."""
    return next(((k, m) for k, ps in vocab["sections"].items() if (m := matched(ps, name))), None)


def finding_ids(vocab: dict[str, Any], text: str) -> set[str]:
    """The id of each finding `text` links or carries, by the vocabulary's `discussion_link`.

    One thread can carry several findings, so ids are matched rather than threads counted.
    """
    return {m["id"] for m in vocab["discussion_link"].finditer(text)}


def badged(vocab: dict[str, Any], summary: str) -> tuple[str, re.Match[str]] | None:
    """The section kind a `<details>` summary is spelled as, its badges dropped or else read.

    A summary no spelling matches with its badges dropped is matched again with each badge read
    as its alt text in brackets. So a group told apart only by its badge, such as
    `[additional comments] 3`, can be spelled.
    """
    return spelled(vocab, label(summary)) or spelled(vocab, label(plain(summary)))


def skips_vetted(vocab: dict[str, Any], block: str) -> tuple[int, int] | None:
    """How many files a section of skipped files lists, and how many its cut leaves out.

    None is a section, as raw source, holding anything but files the reviewer skipped for a vetted
    reason. The spelling covers the whole section. A list cut short closes on a line such as
    `_And 36 more._`. The count the section states has to be the entries it lists plus that line's
    count. So a file skipped for another reason, or any other text, leaves the section unplaced. A
    file the cut leaves out names no reason, so the caller notes how many there are.
    """
    match = matched(vocab["skipped_files"], block.strip())
    if match is None:
        return None
    more = match.groupdict().get("more")
    unlisted = believed(more) if more else 0
    entries = len(vocab["skipped_entry"].findall(block))
    if unlisted is None or stated(match) != entries + unlisted:
        return None
    return entries, unlisted


def advice(notes: list[str], hub: str, ack: str) -> str:
    """What the digest asks of its reader for `notes`, each read as `round <oid>: <note>`.

    A note on a cut-short skipped-files list asks for the files the list leaves out. It also asks
    for an acknowledgment through `ack`, since no spelling places a file the body never names.
    That is `declined` where the read finds nothing. Every other note asks for the body itself and
    a spelling on `hub`.
    """
    cut = sum(n.split(": ", 1)[-1].startswith(CUT_SHORT) for n in notes)
    said = (
        "the reader placed part of what the reviewer sent nowhere, so read the body itself "
        "before closing the review loop. A spelling to add belongs in `scripts/reviewers/` "
        f"on {hub}, which hosts this script"
        if cut < len(notes)
        else ""
    )
    if cut:
        said += (". A" if said else "a") + (
            " skipped-files list names only some of the files the reviewer skipped, and no "
            "reason for the rest reaches this reader. Find them among the pull request's "
            "changed files the list does not name, and read any that needed review. Give "
            "anything the read finds its outcome under `pr-review-conduct`, and answer the "
            "note's key with that outcome. Where the read finds nothing, answer it as "
            f"`declined`, naming the files read. Post each answer with {ack}"
        )
    return said


def unquoted(lines: list[str]) -> str:
    """Source lines as a person reads them, quote markers and blank lines dropped."""
    return "\n".join(ln.rstrip() for raw in lines if (ln := plain(QUOTED.sub("", raw))).strip())


def total(counts: Iterable[int | None]) -> int | None:
    """The sum of `counts`, or None where any of them is a count the reader cannot believe."""
    found = list(counts)
    return None if None in found else sum(c or 0 for c in found)


def believed(digits: str) -> int | None:
    """`digits` as a count, or None where it is longer than COUNT_DIGITS."""
    return int(digits) if len(digits) <= COUNT_DIGITS else None


def count_state(got: str, of: str) -> str:
    """A reviewed-of-changed count as `full`, `partial`, or `unknown` where either is too long or `got` exceeds `of`."""
    reviewed, changed = believed(got), believed(of)
    if reviewed is None or changed is None or reviewed > changed:
        return "unknown"
    return "full" if reviewed == changed else "partial"


def stated(match: re.Match[str]) -> int | None:
    """The count a matched label states: its `n` group, zero for a spelled none, one without one.

    A count longer than COUNT_DIGITS is None, since reading it as zero would report a clean round.
    """
    value = match.groupdict().get("n")
    if value is None:
        return 1
    return believed(value) if value.isdigit() else 0


class _Details:
    """One `<details>` element as the token stream places it, in source lines."""

    def __init__(self, parent: _Details | None, start: int) -> None:
        self.parent = parent
        self.start = start
        self.summary: str | None = None
        self.body = start + 1
        self.end: int | None = None


def details(tokens: list[Token]) -> list[_Details]:
    """Every `<details>` element in the body, outermost first, with its summary and line range.

    A tag is read only from HTML tokens, so one quoted in a code span or a fence is text. A tag in
    an inline token is placed by its block's first line plus the newlines before it in that token's
    source. That count holds the newline a wrapped code span or tag hides.
    """
    stack: list[_Details] = []
    found: list[_Details] = []
    collecting: list[str] | None = None

    def feed(raw: str, line0: int) -> None:
        nonlocal collecting
        pos = 0
        for m in TAG.finditer(raw):
            line = line0 + raw.count("\n", 0, m.start())
            if collecting is not None:
                collecting.append(raw[pos : m.start()])
            closing, name = m.group(1), m.group(2).lower()
            if name == "details" and not closing:
                node = _Details(stack[-1] if stack else None, line)
                stack.append(node)
                found.append(node)
            elif name == "details":
                if stack:
                    stack.pop().end = line
            elif not closing:
                collecting = []
            else:
                if collecting is not None and stack and stack[-1].summary is None:
                    stack[-1].summary = "".join(collecting)
                    stack[-1].body = line + 1
                collecting = None
            pos = m.end()
        if collecting is not None:
            collecting.append(raw[pos:])

    for token in tokens:
        line0 = (token.map or [0])[0]
        if token.type == "html_block":
            feed(token.content, line0)
        elif token.type == "inline":
            for child in token.children or []:
                if child.type == "html_inline":
                    feed(child.content, line0 + token.content.count("\n", 0, child.meta["at"]))
                elif collecting is not None:
                    collecting.append(child.content or " ")
    return found


def inline_text(token: Token, code: bool = True, mask: bool = False) -> str:
    """The text an inline token renders, markup dropped, code spans kept unless `code` is False.

    Where `mask`, each character of a code span but a space reads as `x`. So a marker quoted there
    matches nothing, and every offset still lines up with the unmasked text.
    """
    kept = ("text", "code_inline") if code else ("text",)
    parts = []
    for child in token.children or []:
        if child.type == "code_inline" and code and mask:
            parts.append(re.sub(r"\S", "x", child.content))
        elif child.type in kept:
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts)


def bare(raw: str) -> str:
    """Text with its format characters, such as a zero-width space, dropped and its ends stripped."""
    return "".join(c for c in raw if unicodedata.category(c) != "Cf").strip()


def quoted(name: str, text: str) -> str:
    """What a note quotes for an item: its label where that holds a letter or digit, else its own text.

    The fallback drops format characters and backticks, so a non-ASCII item still quotes its words.
    """
    shown = (
        name if any(c.isalnum() for c in name) else " ".join(bare(text).replace("`", "").split())
    )
    return shown[:NOTE_WIDTH]


def paths(token: Token) -> list[str]:
    """The paths a file table cell names: its code spans, or its whole text where it has none."""
    spans = [c.content for c in token.children or [] if c.type == "code_inline"]
    named = spans or [inline_text(token)]
    return [cleaned for raw in named if (cleaned := bare(raw))]


def read(
    body: str,
    reviewer: str = "copilot",
    threads: tuple[str, ...] | None = None,
    thread_texts: tuple[tuple[str, str], ...] = (),
    known: frozenset[str] | None = None,
) -> Reading:
    """The reading of one body by `reviewer`'s vocabulary, never raising.

    `threads` is the database id of each thread's first comment on the pull request, which an
    open entry's link names. None counts every linked entry as threaded. `thread_texts` is the
    path and opening text of each thread `reviewer` opened, which an item naming no line is
    matched against. A headed finding is matched against it by id, so without it every headed
    finding counts. `known` is `known_paths` over the pull request, and a listed item's span on any
    other path is dropped before that match. None, where those paths are not all read, drops none.
    """
    try:
        return _read(body or "", reviewer, threads, thread_texts, known)
    except Exception as exc:  # noqa: BLE001
        failed = f"the reader failed on this body ({type(exc).__name__})"
        part = Unplaced(failed, (body or "").replace("\r\n", "\n").strip())
        return Reading(refusal="none", coverage_line=failed, notes=(failed,), unplaced=(part,))


@functools.lru_cache(maxsize=512)
def _read(
    body: str,
    reviewer: str,
    threads: tuple[str, ...] | None,
    thread_texts: tuple[tuple[str, str], ...],
    known: frozenset[str] | None,
) -> Reading:
    vocab = VOCABULARIES[reviewer]
    text = body.replace("\r\n", "\n")
    lines = text.split("\n")
    tokens: list[Token] = PARSER.parse(text)
    notes: list[str] = []
    unplaced: list[Unplaced] = []
    reported: list[tuple[int, int]] = []
    owned: list[tuple[int, int, int | None]] = []

    def noted(note: str, line: int, part: int | None = None) -> None:
        """Add a note owned by a source line, keeping its index, the line, and its part's index."""
        owned.append((len(notes), line, part))
        notes.append(note)

    def unread(note: str, start: int, end: int) -> None:
        reported.append((start, end))
        noted(note, start, len(unplaced))
        unplaced.append(Unplaced(note, "\n".join(lines[start:end]).strip()))

    def count_of(match: re.Match[str], name: str, line: int) -> int | None:
        if (count := stated(match)) is None:
            noted(f"a finding count this reader cannot believe: `{name}`", line)
        return count

    html = [t.content for t in tokens if t.type == "html_block"] + [
        c.content
        for t in tokens
        if t.type == "inline"
        for c in t.children or []
        if c.type == "html_inline"
    ]
    marked = bool(vocab["format_marker"]) and any(
        re.search(rf"<!--\s*{re.escape(vocab['format_marker'])}\s*-->", h) for h in html
    )
    rate_limited = next(
        (
            m.groupdict().get("service") or vocab["rate_limit_service"]
            for p in vocab["rate_limit"]
            if (m := p.search(text))
        ),
        None,
    )

    refusal = "none"
    first = next((t for t in tokens if t.type == "inline"), None)
    if first is not None and any(
        p.search(inline_text(first, code=False)) for p in vocab["refusal_openings"]
    ):
        refusal = next(
            (k for k, ps in vocab["refusal_kinds"].items() if any(p.search(text) for p in ps)),
            "unknown",
        )
        return Reading(refusal=refusal, coverage="none", marked=marked)

    coverage, coverage_line = "none", ""
    # Partial ranks worst, being the reading that blocks, so nothing beside it can hide it.
    rank = {"full": 0, "unknown": 1, "partial": 2}
    for h in html:
        for m in FLEET_REVIEW.finditer(h):
            state = count_state(m.group(1), m.group(2))
            if coverage == "none" or rank[state] > rank[coverage]:
                coverage, coverage_line = state, m.group(0)
    # A body in another layout is one note, rather than one note per part of it.
    vet = vocab["vetted"] and (marked or not vocab["format_marker"])
    if vocab["vetted"] and vocab["format_marker"]:
        if not text.strip():
            notes.append("the body is empty")
        elif not marked:
            unread(
                f"the body carries no `<!-- {vocab['format_marker']} -->` marker, the one format "
                "this reader reads",
                0,
                len(lines),
            )

    found = details(tokens)
    sections: list[Section] = []
    claimed: list[tuple[int, int]] = []
    opaque: list[tuple[int, int]] = []
    counted: list[tuple[int, int]] = []
    opens: list[int | None] = []
    entries = linked = 0
    opened = finding_ids(vocab, "\n".join(said for _, said in thread_texts))
    for head in [] if vet else headed(tokens, found, vocab, lines):
        claimed.append((head.start, head.end))
        counted.append((head.start, head.end))
        content = unquoted(lines[head.body : head.end])
        findings = count_of(head.match, label(head.title), head.start)
        ids = finding_ids(vocab, "\n".join(lines[head.body : head.end]))
        if findings is not None and (threaded := ids & opened):
            findings = max(findings, len(ids)) - len(threaded)
            if not findings:
                continue
        sections.append(Section(head.kind, findings, head.title, content))
    for node in found:
        end = node.end if node.end is not None else len(lines)
        if any(a <= node.start < b for a, b in claimed):
            continue
        summary = node.summary or ""
        name = label(summary)
        kind, match = badged(vocab, summary) or ("", None)
        skipped = None if match else skips_vetted(vocab, "\n".join(lines[node.start : end + 1]))
        if skipped is not None:
            claimed.append((node.start, end + 1))
            if cut := skipped[1]:
                noted(
                    f"{CUT_SHORT}{skipped[0]} of {skipped[0] + cut} files, the other {cut} "
                    "skipped for reasons this reader cannot read",
                    node.start,
                )
            continue
        if match is None:
            if vet and node.parent is None:
                opaque.append((node.start, end + 1))
                shown = quoted(name, plain(summary))
                unread(
                    f"a collapsed section this reader has no spelling for: `{shown}`",
                    node.start,
                    end + 1,
                )
            continue
        claimed.append((node.start, end + 1))
        # A section counting its entries, resolved ones included, holds findings rather than a statement.
        if kind != "vetted" or match.groupdict().get("n") is not None:
            counted.append((node.start, end + 1))
        if kind == "vetted" or any(p.search(summary) for p in vocab["closed_badges"]):
            continue
        count = count_of(match, name, node.start)
        content = unquoted(lines[node.body : end])
        sections.append(Section(kind, count, " ".join(plain(summary).split()), content))
        if kind == "open":
            opens.append(count)
            got, links = entries_in(tokens, node.body, end, found, vocab)
            entries += got
            linked += sum(
                1 for ids in links if ids and (threads is None or set(ids) & set(threads))
            )

    verdict, verdict_heading, headline = "unknown", "", ""
    headline_line = verdict_line = first_line = -1
    effort, effort_source = "unknown", "unknown"
    table: list[str] | None = None
    table_unread: list[str] = []
    listed = tabled = 0
    listed_items: list[Item] = []
    table_items: list[Item] = []

    def inside(token: Token, ranges: list[tuple[int, int]] = claimed) -> bool:
        return any(a <= (token.map or [0])[0] < b for a, b in ranges)

    def placed(n: int, t: Token) -> bool:
        if t.type == "heading_open":
            return True
        if t.level:
            return False
        if t.type == "table_open":
            return bool(vocab["table_header"]) and (
                table_cells(tokens, n, vocab["table_header"]) is not None
            )
        if t.type == "html_block":
            return bool(FLEET_REVIEW.search(t.content))
        if t.type != "paragraph_open":
            return False
        said = " ".join(inline_text(tokens[n + 1]).split())
        return (
            is_label(tokens[n + 1])
            or bool(vocab["effort"].fullmatch(label(said)))
            or any(p.match(said) for p in vocab["coverage_prose"])
            or spelled(vocab, label(said)) is not None
        )

    stops = sorted(
        {a for a, _ in claimed + opaque}
        | {(t.map or [0])[0] for n, t in enumerate(tokens) if placed(n, t)}
    )
    breaks = sorted(
        set(stops)
        | {
            (t.map or [0])[0]
            for n, t in enumerate(tokens)
            if t.type == "paragraph_open"
            and not t.level
            and any(c.isalnum() for c in inline_text(tokens[n + 1]))
        }
    )

    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.type == "heading_open" and not inside(token) and not inside(token, opaque):
            name = label(tokens[i + 1].content)
            kind = next((k for k, ps in vocab["verdicts"].items() if matched(ps, name)), "")
            if kind and verdict == "unknown":
                verdict, verdict_heading = kind, name
                verdict_line = (token.map or [0])[0]
                if i + 3 < len(tokens) and tokens[i + 3].type == "paragraph_open":
                    first_line = (tokens[i + 3].map or [-1])[0]
                headline, headline_line = headline_after(
                    tokens, i + 3, lines, vocab["coverage_prose"]
                )
            elif not kind and vet and not matched(vocab["headings"], name):
                shown = quoted(name, inline_text(tokens[i + 1]))
                unread(
                    f"a heading this reader has no spelling for: `{shown}`", *span(tokens, i, stops)
                )
        elif token.type == "paragraph_open":
            inline = tokens[i + 1]
            name = label(inline_text(inline))
            effort_match = vocab["effort"].fullmatch(name)
            if effort_match:
                level = effort_match.group("default") or effort_match.group("level")
                effort = level.lower()
                effort_source = "default" if effort_match.group("default") else "explicit"
            elif not inside(token) and (found_kind := spelled(vocab, name)):
                if found_kind[0] == "open":
                    opens.append(count_of(found_kind[1], name, (token.map or [0])[0]))
            elif (listing := matched(vocab["finding_lists"], name)) and (
                items := items_after(tokens, i + 3, lines)
            ):
                listed += len(items)
                listed_items += items
            elif (
                vet
                and is_label(inline)
                and (listing or not matched(vocab["labels"], name))
                and not inside(token, opaque)
            ):
                shown = quoted(name, inline_text(inline))
                note = (
                    f"a findings list label with no list this reader reads: `{shown}`"
                    if listing
                    else f"a label this reader has no spelling for: `{shown}`"
                )
                if token.level or inside(token):
                    noted(note, (token.map or [0])[0])
                else:
                    unread(note, *span(tokens, i, stops))
            elif (
                vet
                and not token.level
                and verdict_line >= 0
                and (token.map or [0])[0] > verdict_line
                and (token.map or [0])[0] != headline_line
                and (token.map or [0])[0] != first_line
                and any(c.isalnum() for c in inline_text(inline))
                and not placed(i, token)
                and not inside(token)
                and not inside(token, opaque)
                and not inside(token, reported)
            ):
                shown = quoted(name, inline_text(inline))
                unread(
                    f"a paragraph this reader has no place for, which may be a finding: `{shown}`",
                    *span(tokens, i, breaks),
                )
        elif (
            token.type == "table_open"
            and vocab["table_header"]
            and not token.level
            and not any(a <= (token.map or [0])[0] < b for a, b in counted)
            and (cells := table_cells(tokens, i, vocab["table_header"])) is not None
        ):
            heads, rows = cells
            table = (table or []) + [p for row in rows if row for p in paths(row[0])]
            table_unread += [
                p for row in rows if row and unread_row(vocab, row) for p in paths(row[0])
            ]
            column, column_head = next(
                (
                    (n, m)
                    for n, head in enumerate(heads)
                    if (m := vocab["table_findings"].fullmatch(head))
                ),
                (0, None),
            )
            marker = vocab["table_finding_marker"]
            by_marker = column_head is not None and column_head.groupdict().get("notes") is not None
            for row in rows if column_head is not None else []:
                cell = row[column] if len(row) > column else None
                text = " ".join(inline_text(cell).split()) if cell is not None else ""
                masked = " ".join(inline_text(cell, mask=True).split()) if cell is not None else ""
                starts = [m.start() for m in marker.finditer(masked)]
                marks = len(starts)
                if by_marker and marks:
                    tabled += marks
                    named_paths = tuple(paths(row[0]))
                    starts = [0, *starts[1:]]
                    table_items += [
                        Item(f"`{', '.join(named_paths)}`: {text[a:b].strip()}", (), named_paths)
                        for a, b in zip(starts, [*starts[1:], len(text)], strict=True)
                    ]
                elif not by_marker and any(c.isalnum() for c in text):
                    tabled += max(1, marks)
        i += 1

    # A count stated in a top-level paragraph opening on it, never a list item, outside counted sections.
    # A sentence opening on the wording reads as a count too, and that false partial is the loud failure.
    for n, token in enumerate(tokens[1:], start=1):
        line = (token.map or [0])[0]
        opener = tokens[n - 1]
        if token.type != "inline" or opener.type != "paragraph_open" or opener.level:
            continue
        if any(a <= line < b for a, b in counted):
            continue
        said = " ".join(inline_text(token, code=False).split())
        m = next((m for p in vocab["coverage_prose"] if (m := p.match(said))), None)
        if m is None:
            continue
        state = count_state(m.group("got"), m.group("of"))
        if state == "unknown":
            noted(f"a coverage count this reader cannot believe: `{said}`", line)
        if coverage == "none" or rank[state] > rank[coverage]:
            coverage, coverage_line = state, said

    shared = Counter(notes)
    on_line = Counter((notes[at], line) for at, line, _ in owned)
    numbered: Counter[tuple[str, int]] = Counter()
    for at, line, part in owned:
        if shared[note := notes[at]] > 1:
            where = f"line {line + 1}"
            if on_line[note, line] > 1:
                numbered[note, line] += 1
                where += f", part {numbered[note, line]}"
            notes[at] = f"{note} ({where})"
            if part is not None:
                unplaced[part] = unplaced[part]._replace(note=notes[at])

    open_count = total(opens) if opens else None
    if tabled > listed and table_items:
        listed_items = table_items
    listed = max(listed, tabled)
    named = max(open_count or 0, listed)
    matched_items = listed_items if known is None else on_known(listed_items, known)
    linked = max(linked, len(carried(matched_items, thread_texts)))
    return Reading(
        coverage=coverage,
        coverage_line=coverage_line,
        refusal=refusal,
        verdict=verdict,
        verdict_heading=verdict_heading,
        headline=headline,
        effort=effort,
        effort_source=effort_source,
        open=open_count,
        entries=entries,
        listed=listed,
        listed_items=tuple(listed_items),
        unthreaded=max(named - linked, 0),
        sections=tuple(sections),
        table=tuple(table) if table is not None else None,
        table_unread=tuple(table_unread),
        rate_limited=rate_limited,
        marked=marked,
        notes=tuple(dict.fromkeys(notes)),
        unplaced=tuple(dict.fromkeys(unplaced)),
    )


class Headed(NamedTuple):
    """One section a paragraph or heading heads: its kind, matched spelling, title, and lines.

    `start` to `end` is the lines it claims, and `body` the first of them its text holds.
    """

    kind: str
    match: re.Match[str]
    title: str
    start: int
    end: int
    body: int


def headed(
    tokens: list[Token], found: list[_Details], vocab: dict[str, Any], lines: list[str]
) -> list[Headed]:
    """Each section a paragraph or heading of its own heads, with the `<details>` run following it.

    A paragraph spelled as an `open` section is left to the paragraph pass, which counts it, and one
    spelled as `vetted` heads nothing. Any other kind heads the `<details>` siblings following it
    as its findings. Only blank lines at the paragraph's own quote depth may separate them. A line
    holding only the `<dl>` and `<dd>` tags a layout wraps its run in reads as blank. The run ends
    where the wrapper it opened in closes. It also ends at any other line, which a closing quote
    is, or at a sibling spelled as a section of its own. A spelling stating no count heads one section per sibling instead, each with its own text.
    A sibling there whose summary states nothing but a nonzero count groups that many findings,
    and any other holds one. One heading no sibling follows is one section. A reader vetting its layout
    does not call this, so an unknown `<details>` stays a note rather than a finding.
    """
    out: list[Headed] = []
    for n, token in enumerate(tokens[:-1]):
        if token.type not in ("paragraph_open", "heading_open") or token.map is None:
            continue
        title = " ".join(inline_text(tokens[n + 1]).split())
        heading = spelled(vocab, label(title))
        if heading is None or heading[0] in ("open", "vetted"):
            continue
        start, end = token.map
        depth = depth_of(lines[start])
        outer = next((d for d in reversed(found) if d.start < start <= (d.end or start)), None)
        counts = "n" in heading[1].groupdict()
        run: list[tuple[int, int, re.Match[str]]] = []
        wrapped, opened, closed = 0, False, False
        for node in (d for d in found if d.parent is outer and d.start >= end):
            gap = lines[end : node.start + 1]
            between = [QUOTED.sub("", ln) for ln in lines[end : node.start]]
            if any(depth_of(ln) != depth for ln in gap) or any(
                WRAPPER.sub("", ln).strip() for ln in between
            ):
                break
            for tag in WRAPPER.finditer("\n".join(between)):
                wrapped += -1 if tag[1] else 1
                closed = closed or (opened and wrapped <= 0)
                opened = opened or wrapped > 0
            if closed:
                break
            name = label(node.summary or "")
            if spelled(vocab, name) is not None:
                break
            end = node.end + 1 if node.end is not None else len(lines)
            run.append((node.start, end, COUNT_ONLY.fullmatch(name) or heading[1]))
        if run and not counts:
            out += [Headed(heading[0], m, title, a, b, a) for a, b, m in run]
        else:
            out.append(Headed(*heading, title, start, end, start + 1))
    return out


def depth_of(line: str) -> int:
    """How many quote markers open a source line."""
    m = QUOTED.match(line)
    return m.group(0).count(">") if m else 0


def span(tokens: list[Token], start: int, stops: list[int]) -> tuple[int, int]:
    """The lines from the block opening at `start` to the next stop, the part a note names.

    A paragraph's stops include the next top-level paragraph with text, which has a part of its own.
    A heading's or a label's do not, so its part holds the paragraphs under it.
    """
    first = (tokens[start].map or [0])[0]
    return first, next((s for s in stops if s > first), sys.maxsize)


def fingerprint(parts: list[Unplaced]) -> str:
    """A short stable name for a set of unplaced parts, over their text in sorted order."""
    digest = hashlib.sha256()
    for text in sorted({p.text for p in parts}):
        digest.update(text.encode("utf-8") + b"\0")
    return digest.hexdigest()[:FINGERPRINT_HEX]


def excerpt(text: str) -> list[str]:
    """The first lines of a part, indented and cut to a width, with a closing line for the rest."""
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    shown = [ln if len(ln) <= EXCERPT_WIDTH else ln[:EXCERPT_WIDTH] + "..." for ln in kept]
    cut = len(kept) - EXCERPT_LINES
    more = [f"... {cut} more lines in the body"] if cut > 0 else []
    return [f"      {ln}" for ln in shown[:EXCERPT_LINES] + more]


def entries_in(
    tokens: list[Token], start: int, end: int, found: list[_Details], vocab: dict[str, Any]
) -> tuple[int, list[list[str]]]:
    """The entries at a section's margin and the thread ids each one links.

    An entry is a list item at the shallowest level in the section, outside any `<details>`
    nested in it. A back-reference inside an entry or a collapsed list is therefore not one.
    """
    nested = [(d.start, d.end or end) for d in found if start <= d.start < end]
    items = [
        (n, t)
        for n, t in enumerate(tokens)
        if t.type == "list_item_open"
        and t.map
        and start <= t.map[0] < end
        and not any(a <= t.map[0] <= b for a, b in nested)
    ]
    if not items:
        return 0, []
    margin = min(t.level for _, t in items)
    links = []
    for n, t in items:
        if t.level != margin:
            continue
        ids = []
        for inner in tokens[n + 1 :]:
            if inner.type == "list_item_close" and inner.level == margin:
                break
            for child in inner.children or []:
                href = str(child.attrs.get("href", "")) if child.type == "link_open" else ""
                if m := vocab["discussion_link"].search(href):
                    ids.append(m.group("id"))
        links.append(ids)
    return len(links), links


def headline_after(
    tokens: list[Token], start: int, lines: list[str], counts: list[re.Pattern[str]]
) -> tuple[str, int]:
    """The first prose paragraph under a verdict heading and its first line, or `("", -1)`.

    A coverage count before it is passed over.

    A label or a bold line ends the search, since what follows it is no headline.
    """
    while start < len(tokens) and tokens[start].type == "paragraph_open":
        inline = tokens[start + 1]
        if is_label(inline) or (inline.children and inline.children[0].type == "strong_open"):
            if not any(p.match(" ".join(inline_text(inline).split())) for p in counts):
                return "", -1
        elif not any(p.match(" ".join(inline_text(inline).split())) for p in counts):
            a, b = tokens[start].map or (0, 0)
            return " ".join(" ".join(lines[a:b]).split()), a
        start += 3
    return "", -1


def is_label(inline: Token) -> bool:
    """Whether a paragraph is a label line, a short text ending on a colon."""
    text = inline_text(inline).strip()
    return text.endswith(":") and len(text.split()) <= 5


def items_after(tokens: list[Token], start: int, lines: list[str]) -> list[Item]:
    """Each item of the bullet or numbered list opening at `start`, at its own margin.

    An item's text is its source on one line, quote and list markers dropped. Its spans are read
    from its code spans, so a path holding a space or a bracket still reads whole.
    """
    if start >= len(tokens) or tokens[start].type not in ("bullet_list_open", "ordered_list_open"):
        return []
    level = tokens[start].level + 1
    items: list[Item] = []
    spans: list[tuple[str, int, int]] = []
    for token in tokens[start + 1 :]:
        if token.type.endswith("_list_close") and token.level == level - 1:
            break
        if token.type == "list_item_open" and token.level == level:
            a, b = token.map or (0, 0)
            said = " ".join(plain(QUOTED.sub("", ln)) for ln in lines[a:b])
            text = re.sub(r"^(?:[-*+]|\d+[.)])\s*", "", " ".join(said.split()))
            spans = []
            items.append(Item(text, ()))
        for child in token.children or []:
            if child.type != "code_inline":
                continue
            if m := SPOT.fullmatch(bare(child.content)):
                first = int(m.group("start"))
                spans.append((m.group("path"), first, max(first, int(m.group("end") or first))))
                items[-1] = items[-1]._replace(spans=tuple(spans))
            else:
                items[-1] = items[-1]._replace(paths=(*items[-1].paths, bare(child.content)))
    return items


def first_comment(thread: Node) -> Node:
    """The thread's opening comment, which is the finding itself."""
    opening: Node = ((thread.get("comments") or {}).get("nodes") or [{}])[0]
    return opening


def thread_author(t: Node) -> str:
    """The login on a thread's opening comment, or `""` where there is none to read."""
    return (first_comment(t).get("author") or {}).get("login") or ""


def raised(threads: list[Node], login: str) -> list[Node]:
    """The threads `login` opened, the only ones that can carry a finding of that reviewer's.

    Anyone can open a thread on a public pull request, repeat a finding's words or id in it, and
    resolve it. So another account's thread answers nothing.
    """
    return [t for t in threads if thread_author(t) == login]


def carriers(threads: list[Node], login: str) -> tuple[tuple[str, str], ...]:
    """The path and opening text of each thread `login` opened, which `read` matches findings against."""
    firsts = [first_comment(t) for t in raised(threads, login)]
    return tuple((c.get("path") or "", c.get("body") or "") for c in firsts)


def known_paths(threads: list[Node], changed: Iterable[str]) -> frozenset[str]:
    """The paths a listed item's code span can name a line on: each changed file's and thread's."""
    threaded = (first_comment(t).get("path") for t in threads)
    return frozenset(p for p in (*changed, *threaded) if p)


def span_paths(pr: Node) -> frozenset[str] | None:
    """`known_paths` over `pr`, None where its changed files or threads are not read whole.

    None drops no span, since a span's path can be among those unread.
    """
    files, threads = pr.get("files") or {}, pr.get("reviewThreads") or {}
    nodes = files.get("nodes") or []
    if not nodes or any((c.get("pageInfo") or {}).get("hasNextPage") for c in (files, threads)):
        return None
    return known_paths(threads.get("nodes") or [], (n.get("path") or "" for n in nodes))


def on_known(items: Iterable[Item], known: frozenset[str]) -> tuple[Item, ...]:
    """Each item with its spans on a path outside `known` dropped, so `node:20` is no line."""
    return tuple(i._replace(spans=tuple(s for s in i.spans if s[0] in known)) for i in items)


def carried(items: Iterable[Item], texts: tuple[tuple[str, str], ...]) -> set[int]:
    """The positions of the items naming no line that a thread carries, one thread to an item.

    A thread carries an item where it sits on a path the item names and repeats `CARRIED_SHARE` of
    the item's longer words. It repeats at least `CARRIED_MIN` of them too. A short word says nothing about
    which finding it is. A path alone is no match, since one file can hold two findings. Falling
    short leaves the item counted, and answering it costs less than a finding nothing shows.
    """

    def words(text: str) -> set[str]:
        return set(CARRIED_WORD.findall(text.lower()))

    free, found = list(texts), set[int]()
    for n, item in enumerate(items):
        wanted = words(item.text) - words(" ".join(item.paths))
        for pair in free if wanted and not item.spans else []:
            shared = len(wanted & words(pair[1]))
            if pair[0] in item.paths and shared >= max(CARRIED_MIN, CARRIED_SHARE * len(wanted)):
                free.remove(pair)
                found.add(n)
                break
    return found


def listed_lines(
    items: tuple[Item, ...], threads: list[Node], files: list[Node], cut: bool, whole: bool = True
) -> tuple[int, list[str]]:
    """How many items naming a line or path that counts match no read Copilot thread.

    Each item is returned marked. A path is known per `known_paths`. Where `whole`, a span on any other is dropped per `on_known`,
    so it hides no path beside it. Pass False where `span_paths` reads None.
    A mark is a pointer rather than a match, since a thread on the same line can hold another
    finding. An outdated thread's lines predate the head, so one on an item's path says only
    that. Where `cut`, the thread page was cut, so an item matching no read thread is unknown. An
    item left naming no line is marked by `carried`, and otherwise counts where it names a known path,
    or where not `whole` any path. Only a thread Copilot opened marks an item, while any thread's
    path is known.
    """
    login: str = VOCABULARIES["copilot"]["login"]
    known = known_paths(threads, (n.get("path") or "" for n in files))
    items = on_known(items, known) if whole else items
    threads = raised(threads, login)
    firsts = [first_comment(t) for t in threads]
    spots = {
        (c["path"], c.get("startLine") or c["line"], c["line"])
        for t, c in zip(threads, firsts, strict=True)
        if c.get("path") and isinstance(c.get("line"), int) and not t.get("isOutdated")
    }
    outdated = {
        c["path"]
        for t, c in zip(threads, firsts, strict=True)
        if c.get("path") and t.get("isOutdated")
    }
    held = carried(items, carriers(threads, login))
    out = []
    unmatched = 0
    for n, item in enumerate(items):
        if n in held:
            mark = "thread on its path"
        elif not item.spans and (known.intersection(item.paths) if whole else item.paths):
            mark = "thread page cut, unknown" if cut else "no Copilot thread matches it"
            unmatched += 1
        elif not item.spans:
            mark = "no path:line code span"
        elif any(p == q and a <= d and c <= b for p, a, b in item.spans for q, c, d in spots):
            mark = "thread at its line"
        elif any(p in outdated for p, _, _ in item.spans):
            mark = "outdated thread on its path"
        else:
            mark = "thread page cut, unknown" if cut else "no Copilot thread at its line"
            unmatched += 1
        out.append(f"    [{mark}] {item.text}")
    return unmatched, out


def row_names(entry: str, path: str) -> bool:
    """Whether a file table row names `path`, exactly or by a glob.

    A glob matches one segment at a time, `*` and `?` never crossing a `/`, and every other
    character is literal. A row of `src/*` therefore names `src/a.py` and not `src/sub/b.py`.
    """
    if entry == path:
        return True
    want, have = entry.split("/"), path.split("/")
    return len(want) == len(have) and all(
        re.fullmatch(re.escape(w).replace(r"\*", "[^/]*").replace(r"\?", "[^/]"), h)
        for w, h in zip(want, have, strict=True)
    )


def rows_left(named: tuple[str, ...], changed: list[str], gone: frozenset[str]) -> tuple[str, ...]:
    """The rows of `named` still to match, a row naming only a path in `gone` having left."""

    def names(row: str, paths: Iterable[str]) -> bool:
        return any(row_names(row, p) for p in paths)

    return tuple(e for e in named if names(e, changed) or not names(e, gone))


def left_out(named: tuple[str, ...], files: list[Node]) -> set[str]:
    """The changed files a file table may leave out: each one GitHub counts no changed line in.

    Such a file is added, modified, renamed, or deleted with no added and no deleted line, a binary
    file among them. An empty file, a mode-only change, and a text file `.gitattributes` marks
    binary read the same. So does a rename that also changes a binary, since the file list holds
    nothing telling them apart. A copy is never one, and nor is a file missing a count. None is left
    out unless a file with an added or deleted line remains to be named.
    """
    lineless = {
        n["path"]
        for n in files
        if n.get("path")
        and n.get("changeType") in EXCUSED
        and n.get("additions") == 0
        and n.get("deletions") == 0
    }
    if not any((n.get("additions") or 0) + (n.get("deletions") or 0) > 0 for n in files):
        return set()
    return {p for p in lineless if not any(row_names(e, p) for e in named)}


def unread_row(vocab: dict[str, Any], row: list[Token]) -> bool:
    """Whether a file table row is no record of its file being read.

    It is one where a cell carries the reviewer's note saying so. It is also one where no cell
    after the path holds a letter or digit, since such a row says nothing about the file.
    """
    said = [" ".join(bare(inline_text(cell)).split()) for cell in row]
    return any(vocab["table_unread_note"].search(s) for s in said) or not any(
        c.isalnum() for s in said[1:] for c in s
    )


def table_cells(
    tokens: list[Token], start: int, header: str
) -> tuple[list[str], list[list[Token]]] | None:
    """The header labels and each body row's cells of the table opening at `start`.

    None where its first header is not `header`, since only the file table is read.
    """
    heads: list[str] = []
    rows: list[list[Token]] = []
    head = True
    for token in tokens[start + 1 :]:
        if token.type == "table_close":
            break
        if token.type == "tbody_open":
            head = False
        elif token.type == "tr_open" and not head:
            rows.append([])
        elif token.type == "inline" and head:
            heads.append(label(inline_text(token)))
        elif token.type == "inline" and rows:
            rows[-1].append(token)
    return (heads, rows) if heads and heads[0] == header else None


def html_lines(body: str) -> list[str]:
    """Each line of raw HTML in the body, stripped, so a line quoted in code is never one."""
    tokens: list[Token] = PARSER.parse((body or "").replace("\r\n", "\n"))
    return [
        line.strip()
        for token in tokens
        if token.type == "html_block"
        for line in token.content.splitlines()
    ]


def has_prose(body: str) -> bool:
    """Whether the body carries written text outside code and raw HTML, such as a marker line."""
    tokens: list[Token] = PARSER.parse((body or "").replace("\r\n", "\n"))
    return any(
        token.type == "inline" and inline_text(token, code=False).strip() for token in tokens
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pr_review_copilot.py",
        description="Print the reading of the review body on standard input.",
    )
    ap.add_argument("reviewer", nargs="?", default="copilot", choices=REVIEWERS)
    a = ap.parse_args(argv)
    # Read as bytes and decoded as UTF-8, since a Windows console's code page cannot decode a body.
    body = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    print(json.dumps(read(body, a.reviewer)._asdict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
