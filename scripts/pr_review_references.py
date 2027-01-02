"""The issue references that an entry in a pull request body makes, read from its parsed content.

This is a library module and has no command line. `pr_review_findings.py` hands it each entry's
tokens as the reviewer adapter's CommonMark parser produced them. It reads the text of the entry's
inline content and each link's resolved target. So a reference-style link counts as the link it
resolves to. A code span, inline HTML, and a nested code or HTML block are not text, so a reference
inside them records nothing.

The short forms, `#N` and `owner/repo#N`, count in the text only, never in a link target. So a link
to `docs/a.md` with an anchor is no record. An issues URL counts in the text, where the parser does
not linkify a bare one, and in a target. A number ends at a boundary, so `/issues/12abc` is no
reference and `/issues/12#issuecomment-3` is one. An owner holds letters, digits, hyphens, and
underscores. A bare `docs/a.md#N` in prose reads as GitHub's own cross-repository form and counts.

A reference to the pull request itself records nothing. Repository and number are compared
together, ignoring case, and a bare `#N` names the pull request's own repository. A payload naming
no repository compares the number alone, so a hold clears on a body edit and nothing passes wrongly.

`pr_review.py claims` reads its commits and `uses:` refs off the whole raw body, through `body_references`.
"""

from __future__ import annotations

import re
from typing import Any

OWNER = r"[A-Za-z0-9_-]+"
SHORT = re.compile(rf"(?<![\w&#/.-])({OWNER}/[\w.-]+)?#(\d+)\b")
URL = re.compile(rf"https?://github\.com/({OWNER}/[\w.-]+)/issues/(\d+)(?!\w)", re.IGNORECASE)
WORDS = frozenset(("text", "text_special"))
# A `uses:` reference quoted in a description, in the spelling a workflow writes it.
BODY_USES = re.compile(r'uses:\s*(?P<ref>[A-Za-z0-9_.\-]+/[^\s`"\']+@[^\s`"\']+(?<![.,;:!?)\]}*]))')
GAP = r"(?:[ \t\r*_]|\n(?=[ \t]*(?-i:[a-z])))+"
# A commit the description claims this branch carries, being a verb plus a SHA rather than a SHA.
# A bare SHA scan flagged only correct prose, so the verb is what makes it a claim about this branch.
BODY_CLAIM = re.compile(
    r"(?P<denied>(?<![^\W_])"
    rf"(?:not|never|nor|cannot|without|no{GAP}longer|[^\W_]+n['\u2019]t"
    rf"|(?-i:Nothing|None|Neither){GAP}(?:was|were|is|are|has|have)){GAP}"
    rf"(?:(?:be|been|being|ever|yet|actually){GAP}){{0,3}})?"
    r"\b(?:fixed|landed|shipped|added|introduced|corrected|resolved|carried|amended)"
    r"\s+(?:in|by|as)\s+`?(?P<sha>[0-9a-f]{7,40})`?"
    rf"(?P<partly>{GAP}(?:alone|beyond|besides|except)(?![^\W_]))?",
    re.IGNORECASE,
)


def parsed(tokens: list[Any]) -> tuple[str, list[str]]:
    """The entry's text, spacing in place of markup, code spans, and block ends, and its link targets."""
    text: list[str] = []
    targets: list[str] = []
    for token in tokens:
        for child in token.children or () if token.type == "inline" else ():
            if child.type == "link_open":
                targets.append(str(child.attrGet("href") or ""))
            text.append(child.content if child.type in WORDS else " ")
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


def body_references(body: str) -> tuple[list[str], list[str]]:
    """The `uses:` refs and the claimed commits a description quotes, de-duplicated and sorted.

    A commit counts only where a verb claims this branch carries it, since a SHA otherwise mentions
    history, another repository, or quoted output. Prose claims stay out, as judging them needs a
    similarity heuristic. A claimed SHA must still carry a digit, so an all-hex English word such
    as `accede` is never read as a commit. A denied claim, as in "not yet fixed in", is none. One
    denied in part is a claim, as in "not fully fixed in", or where `alone`, `beyond`, `besides`, or
    `except` directly follows the SHA. Any other limit after the SHA is not read, so that denial
    stands. A verb the pattern misses costs a detection, and a denial it misses is read as a claim.
    A denial ending a line also denies a claim the next line opens in lowercase. A ref drops closing
    punctuation. Emphasis on the verb, the SHA, or a limit word that opens a line can hide a claim.
    """
    uses = sorted({m.group("ref") for m in BODY_USES.finditer(body)})
    claims = (m for m in BODY_CLAIM.finditer(body) if m["partly"] or not m["denied"])
    shas = sorted({m["sha"] for m in claims if any(c.isdigit() for c in m["sha"])})
    return uses, shas
