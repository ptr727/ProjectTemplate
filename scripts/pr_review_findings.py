"""A pull request's body read for the review findings it names and no issue records.

This is a library module and has no command line, and it makes no call of its own. It reads the
`body` the last whole closing-set read fetched on a promotion, and the full read's `body` otherwise.
`pr_review_promotion.verdict` prints `report`'s line and adds its hold to the exit `status` and
`wait` return. So `merge`, which reads the gate through `wait`, refuses it too.

`pr-review-conduct` outcome 4 records every finding a review leaves unfixed. The record is an issue
of its own or a line on the findings ledger, and the body links it. A line linking nothing is the leak this
closes, since nothing reads a body again once its pull request merges.

A findings heading holds `findings`, or opens with `Out of scope` or `Held for the maintainer`. One
opening with `Fixed`, `Declined`, `Resolved`, or `Disproven` is not, since those end states need no
record. Such a subheading inside a section ends that part of it. A section runs to the next heading
at its level or above. Each entry in it references an issue other than the pull request itself, in
the forms `pr_review_references.py` states. An entry is a list item at the outer list level with
what is nested in it, a paragraph, a quote, or a table row. A paragraph reading `None` is not one.
Nor is the line `\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)` alone as
the body's last non-blank line, not counting a CodeRabbit release-notes block that ends the body. An
entry is read as the reviewer adapter's CommonMark parser parses it. So a reference-style link
resolves, and code, HTML, and a rule are passed over.

A CodeRabbit release-notes block is passed over whole. So it holds no entry, and its own heading
neither opens nor ends a section. It runs from an end marker back to the nearest start marker before
it. Each marker is the exact comment alone on its line, outside any list, quote, or code. A marker
with no partner passes nothing over.

The check reads on any open head, since a body edit owes no review. An unrecorded entry holds the
verdict at `50` where it would otherwise read `0`, and a code it already holds keeps its meaning.
"""

from __future__ import annotations

import re
from typing import Any

from pr_review_copilot import BREAK, PARSER
from pr_review_references import recorded
from pr_review_rounds import is_open

HELD = 50
STATUS = "FINDINGS_UNRECORDED"
EXEMPT = re.compile(r"\W*(?:fixed|declined|resolved|disproven)\b", re.IGNORECASE)
HEADING = re.compile(r".*\bfindings\b|\W*(?:out of scope|held for the maintainer)", re.IGNORECASE)
NONE = re.compile(r"\s*none\.?\s*", re.IGNORECASE)
ATTRIBUTION = "\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)"
NOTES_START = "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->"
NOTES_END = "<!-- end of auto-generated comment: release notes by coderabbit.ai -->"
ENTRIES = frozenset(("paragraph_open", "blockquote_open"))
EXCERPT = 80


def release_notes(tokens: list[Any]) -> list[tuple[int, int]]:
    """The index in `tokens` of each release-notes block's start and end marker."""
    blocks: list[tuple[int, int]] = []
    start = None
    for index, token in enumerate(tokens):
        if token.type != "html_block" or token.level:
            continue
        marker = token.content.removesuffix("\n")
        if marker == NOTES_START:
            start = index
        elif marker == NOTES_END and start is not None:
            blocks.append((start, index))
            start = None
    return blocks


def unrecorded(body: str, own: int | None = None, repo: str = "") -> list[str]:
    """Each entry's first line under a findings heading in `body`, where it references no issue.

    `own` and `repo` name the pull request, so a reference to it is no record.
    """
    rows = BREAK.split(body)
    tokens = PARSER.parse(body)
    found: list[str] = []
    blocks = release_notes(tokens)
    aside = {index for start, end in blocks for index in range(start, end + 1)}
    filled = [row for row, line in enumerate(rows) if line.strip()]
    if blocks and tokens[blocks[-1][1]].map[0] == filled[-1]:
        notes = tokens[blocks[-1][0]].map[0]
        filled = [row for row in filled if row < notes]
    last = filled[-1] if filled else -1
    tail = [last, last + 1] if rows[last].strip() == ATTRIBUTION else None
    depth = skip = 0
    rows_open = False
    for index, token in enumerate(tokens):
        if index in aside:
            continue
        if token.type == "heading_open" and token.level == 0:
            level, title = int(token.tag[1:]), tokens[index + 1].content.strip()
            depth, skip = (0 if level <= depth else depth), (0 if level <= skip else skip)
            if EXEMPT.match(title):
                skip = skip or level
            elif not depth and HEADING.match(title):
                depth = level
            continue
        if token.type in ("tbody_open", "tbody_close"):
            rows_open = token.type == "tbody_open"
            continue
        entry = (
            (token.type in ENTRIES and token.level == 0)
            or (token.type == "list_item_open" and token.level == 1)
            or (token.type == "tr_open" and rows_open and token.level == 2)
        )
        if not depth or skip or not entry or not token.map or token.map == tail:
            continue
        text = "\n".join(rows[token.map[0] : token.map[1]])
        if not recorded(tokens, index, repo, own) and not NONE.fullmatch(text):
            found.append(" ".join(rows[token.map[0]].split())[:EXCERPT])
    return found


def report(pr: dict, code: int) -> int:
    """Print an open pull request's unrecorded entries after the verdict, and return `code` or 50."""
    repo = (pr.get("baseRepository") or {}).get("nameWithOwner") or ""
    if not is_open(pr) or not (missing := unrecorded(pr.get("body") or "", pr.get("number"), repo)):
        return code
    count = f"{len(missing)} {'entry' if len(missing) == 1 else 'entries'}"
    print(
        f"status={STATUS} {count} under a findings heading in the body reference no issue: "
        f"{'; '.join(missing)}. Record each per `pr-review-conduct` outcome 4, in an issue "
        "of its own or a line on the findings ledger, and link it from its entry. A body edit "
        "clears this on the next read, with no push"
    )
    return code or HELD
