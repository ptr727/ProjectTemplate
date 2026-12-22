"""A pull request body's CodeRabbit release-notes blocks, set aside from what its author wrote.

This is a library module and has no command line, and it makes no call of its own.
`pr_review_findings.py` reads a body through it, so nothing in a block counts as a finding.

A block runs from an end marker back to the nearest start marker before it. Each marker is the exact
comment alone on its line, outside any list, quote, or code. A marker with no partner sets nothing
aside, so a malformed block hides no entry.
"""

from __future__ import annotations

from typing import Any

START = "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->"
END = "<!-- end of auto-generated comment: release notes by coderabbit.ai -->"


def set_aside(rows: list[str], tokens: list[Any]) -> list[Any]:
    """`tokens` without those of each release-notes block, whose lines in `rows` are blanked."""
    kept: list[Any] = []
    start = None
    for token in tokens:
        kept.append(token)
        if token.type != "html_block" or token.level:
            continue
        marker = token.content.removesuffix("\n")
        if marker == START:
            start = len(kept) - 1
        elif marker == END and start is not None:
            first, end = kept[start].map[0], token.map[1]
            rows[first:end] = [""] * (end - first)
            del kept[start:]
            start = None
    return kept
