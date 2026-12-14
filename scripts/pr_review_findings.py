"""A pull request's body read for the review findings it names and no issue records.

This is a library module and has no command line, and it makes no call of its own. It reads the
`body` the gate's full read fetched. `pr_review.py` prints `report`'s line beside the verdict
`status` and `wait` return, so `merge`, which reads the gate through `wait`, refuses it too.

`pr-review-conduct` "Every finding ends in a listed outcome" outcome 4 records every finding a
review leaves unfixed. The record is an issue of its own, or a line on the repository's findings
ledger, which is itself an issue. The body names each such finding under a findings heading and links its
record. A line linking nothing is the leak this closes, since nothing reads a body again once its
pull request merges.

A findings heading is one whose text holds the word `findings`, or opens with `Out of scope` or
`Held for the maintainer`, at any level. One opening with `Fixed`, `Declined`, `Resolved`, or
`Disproven` is not, since those end states need no record. Its section runs to the next heading at its level or
above, so a subheading inside it is read as part of it. Each entry in the section has to reference
an issue, as `#N`, as `owner/repo#N`, or by an issues URL. The pull request's own number is no
record, since a ledger line's `From #<PR>.` copied into the body names it. An entry is a list item at the
section's outer list level, with whatever is nested in it. A paragraph, a quote, and a table row
are entries too. A code block, an HTML block, and a rule are examples or layout rather than entries, and are passed
over. CommonMark decides which is which, through the parser the reviewer adapter already holds.

The check reads on any open head, since a body edit owes no review. An unrecorded entry holds the
verdict at `50` where it would otherwise read `0`. A code the verdict already holds keeps its
meaning beside the line.
"""

from __future__ import annotations

import re

from pr_review_copilot import PARSER
from pr_review_rounds import is_open

HELD = 50
STATUS = "FINDINGS_UNRECORDED"
HEADING = re.compile(
    r"(?!\W*(?:fixed|declined|resolved|disproven)\b).*\bfindings\b"
    r"|\W*(?:out of scope|held for the maintainer)",
    re.IGNORECASE,
)
REFERENCE = re.compile(
    r"(?<![\w&#/.-])([\w.-]+/[\w.-]+)?#(\d+)\b|https?://github\.com/[^/\s]+/[^/\s]+/issues/(\d+)"
)
ENTRIES = frozenset(("paragraph_open", "blockquote_open"))
BREAK = re.compile(r"\r\n?|\n")
EXCERPT = 80


def recorded(text: str, own: int | None) -> bool:
    """Whether `text` references an issue other than the pull request's own number `own`."""
    for found in REFERENCE.finditer(text):
        if found[1] or int(found[2] or found[3]) != own:
            return True
    return False


def unrecorded(body: str, own: int | None = None) -> list[str]:
    """The first line of each entry under a findings heading in `body` that references no issue.

    Lines are split as the parser splits them, so its line map indexes the same rows.
    """
    rows = BREAK.split(body)
    tokens = PARSER.parse(body)
    found: list[str] = []
    depth = 0
    rows_open = False
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0:
            level = int(token.tag[1:])
            if depth and level <= depth:
                depth = 0
            if not depth and HEADING.match(tokens[index + 1].content.strip()):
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
        if not depth or not entry or not token.map:
            continue
        text = "\n".join(rows[token.map[0] : token.map[1]])
        if not recorded(text, own):
            found.append(" ".join(rows[token.map[0]].split())[:EXCERPT])
    return found


def report(pr: dict, code: int) -> int:
    """Print the status line for an open pull request's unrecorded entries, and return the code.

    The code is `code`, with 50 in place of a 0. Printed after the verdict's own lines, so a code
    that verdict already holds keeps its meaning.
    """
    if not is_open(pr) or not (missing := unrecorded(pr.get("body") or "", pr.get("number"))):
        return code
    count = f"{len(missing)} {'entry' if len(missing) == 1 else 'entries'}"
    print(
        f"status={STATUS} {count} under a findings heading in the body reference no issue: "
        f"{'; '.join(missing)}. Record each per `pr-review-conduct` outcome 4, in an issue "
        "of its own or a line on the findings ledger, and link it from its entry. A body edit "
        "clears this on the next read, with no push"
    )
    return code or HELD
