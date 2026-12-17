"""The issue references an entry of a pull request body makes, read from its parsed content.

This is a library module and has no command line. `pr_review_findings.py` hands it each entry's
tokens as the reviewer adapter's CommonMark parser produced them. It reads the text of the entry's
inline content and each link's resolved target. So a reference-style link counts as the link it
resolves to. A code span, inline HTML, and a nested code or HTML block are not text, so a reference
inside them records nothing.

The short forms, `#N` and `owner/repo#N`, count in the text only, never in a link target. So a link
to `docs/a.md` with an anchor is no record. An issues URL counts in the text, where the parser does
not linkify a bare one, and in a target. A number ends at a boundary, so `/issues/12abc` is no
reference and `/issues/12#issuecomment-3` is one. An owner holds letters, digits, and hyphens. A
bare `docs/a.md#N` in prose reads as GitHub's own cross-repository form and counts as one.

A reference to the pull request itself records nothing. Repository and number are compared
together, ignoring case, and a bare `#N` names the pull request's own repository. A payload naming
no repository compares the number alone, so a hold clears on a body edit and nothing passes wrongly.
"""

from __future__ import annotations

import re
from typing import Any

OWNER = r"[A-Za-z0-9-]+"
SHORT = re.compile(rf"(?<![\w&#/.-])({OWNER}/[\w.-]+)?#(\d+)\b")
URL = re.compile(rf"https?://github\.com/({OWNER}/[\w.-]+)/issues/(\d+)(?!\w)", re.IGNORECASE)
SPACED = frozenset(("softbreak", "hardbreak", "code_inline", "html_inline", "image"))


def parsed(tokens: list[Any]) -> tuple[str, list[str]]:
    """The entry's text, a space standing for each code span, inline HTML, and block end, and its targets."""
    text: list[str] = []
    targets: list[str] = []
    for token in tokens:
        for child in token.children or () if token.type == "inline" else ():
            if child.type == "link_open":
                targets.append(str(child.attrGet("href") or ""))
            text.append(" " if child.type in SPACED else child.content)
        text.append(" ")
    return "".join(text), targets


def recorded(tokens: list[Any], first: int, repo: str, own: int | None) -> bool:
    """Whether the entry opened at `tokens[first]` references an issue other than pull request `own`.

    The entry runs to the first later token at its level that nests back out. `repo` is the pull
    request's `owner/name`, empty where its payload names none.
    """
    level = tokens[first].level
    last = next(
        i
        for i in range(first + 1, len(tokens))
        if tokens[i].nesting < 0 and tokens[i].level == level
    )
    text, targets = parsed(tokens[first:last])
    found = [(m[1] or repo, m[2]) for m in SHORT.finditer(text)]
    found += [(m[1], m[2]) for m in URL.finditer(" ".join([text, *targets]))]
    return any(
        int(number) != own or bool(repo and where and where.lower() != repo.lower())
        for where, number in found
    )
