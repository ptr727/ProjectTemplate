"""A pull request title read against the fleet's title contract, for `status`, `wait`, and `merge`.

This is a library module and has no command line, and nothing here makes a call. It reads the
title off a payload `pr_review.py` already fetched. `pr_review.py` imports it. So do
`pr_review_answers.py`, which holds the gate's exit and `merge`'s refusal, and
`pr_review_digest.py`, which prints the field and the fixes. `pr_review_routes.py` imports it to
route its status line. Its one printer, `exit_holds`, prints the title's, closing set's, and
findings holds on a `wait` exit no verdict reached.

The contract is `comment-and-doc-style` "PR titles and commit messages". A squash merge into
`develop` takes the title as the commit subject, so the title becomes history at the merge. This
reads only what a pattern decides, which is these:

- The title is 72 characters or fewer, a promotion title included.
- It has no trailing period.
- No bind word is capitalized inside the title.

The casing of a lower-case word stays with review. A pattern cannot tell a name that
keeps its own casing from a word that needs a capital. Imperative mood, a vague title, and a
release-bump magnitude stay with review too. Dependabot's titles are exempt, as the contract says.

A bind word is read only as a whole word. The first and last word of the title, such as `Over`
in `Hand It Over`, are never held. Nor is a word opening a subtitle after a colon. Nor is a word
inside a code span or joined to one. Nor is any part of a hyphenated word such as `Opt-In`. Nor is
a single letter, since `Plan A` names one, or a word ending in a colon, such as the `From:` of a
header field. A trailing period, comma, semicolon, exclamation mark, or question mark is not part
of a word. A name written with a capitalized bind word, such as `The Things Network`, goes in a
code span. No pattern tells it from a word needing lower case.
"""

from __future__ import annotations

import re

from pr_review_payload import Node
from pr_review_promotion import DEPENDABOT, verdict
from pr_review_rounds import is_open

MAX_LENGTH = 72
BIND_WORDS = frozenset(
    ("a", "an", "the", "and", "but", "or", "of", "in", "on", "at", "to", "by", "for", "from")
    + ("with", "as", "via", "into", "over", "per")
)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
SPAN = "\0"
TRAIL = ".,;!?"
OK, HELD, EXEMPT = "ok", "HELD", "exempt"
STATUS = "TITLE_NOT_CONVENTIONAL"


def capitalized_bind_word(word: str) -> bool:
    """Whether `word` is a bind word written with a capital and nothing else raised."""
    core = word.rstrip(TRAIL)
    return len(core) > 1 and core.lower() in BIND_WORDS and core == core.capitalize()


def problems(title: str) -> list[str]:
    """Each mechanical rule `title` breaks, phrased as the fix that clears it, else empty."""
    found = []
    if len(title) > MAX_LENGTH:
        found.append(f"shorten it from {len(title)} to {MAX_LENGTH} characters or fewer")
    if title.rstrip().endswith("."):
        found.append("drop the trailing period")
    words = CODE_SPAN.sub(SPAN, title).split()
    for i, word in enumerate(words[1:-1], 1):
        if words[i - 1].endswith(":") or not capitalized_bind_word(word):
            continue
        core = word.rstrip(TRAIL)
        found.append(f"write `{core}` as `{core.lower()}`, since a bind word stays lower case")
    return found


def exempt(pr: Node) -> bool:
    """Whether the pull request is Dependabot's, whose own titles the contract takes as they are."""
    return ((pr.get("author") or {}).get("login") or "") == DEPENDABOT


def title_hold(pr: Node) -> list[str] | None:
    """The fixes the title owes, or None where nothing is read.

    Nothing is read on a Dependabot pull request, or one no longer open, whose title a retitle no
    longer reaches. Nor is it on a payload that never asked for the title. Every query `status`,
    `wait`, and `merge` read carries it, so that is a payload built by hand.
    """
    if "title" not in pr or exempt(pr) or not is_open(pr):
        return None
    return problems(pr.get("title") or "")


def title_field(pr: Node) -> str | None:
    """The digest's `title=` value, or None to leave the field out where nothing is read."""
    if "title" in pr and exempt(pr) and is_open(pr):
        return EXEMPT
    hold = title_hold(pr)
    return None if hold is None else HELD if hold else OK


def title_lines(pr: Node) -> list[str]:
    """The digest's block naming each fix a held title owes, else nothing."""
    if not (hold := title_hold(pr)):
        return []
    head = (
        "  TITLE NOT CONVENTIONAL: the merge records the title in history, and it breaks the "
        "mechanical part of the title contract, so retitle the pull request as each line below says"
    )
    return [
        head,
        f"    title: {' '.join((pr.get('title') or '').split())}",
        *(f"    {fix}" for fix in hold),
    ]


def title_status(pr: Node) -> str:
    """The status line a held title prints, or empty where it holds nothing."""
    if not (hold := title_hold(pr)):
        return ""
    fixes = ". ".join(fix[0].upper() + fix[1:] for fix in hold)
    return (
        f"status={STATUS} the title breaks the mechanical part of the title contract, so retitle "
        f"the pull request, which clears this on the next read with no push. {fixes}"
    )


def exit_holds(pr: Node, code: int) -> int:
    """`verdict`'s code with a held title's line printed first, for a `wait` exit no verdict reached."""
    if titled := title_status(pr):
        print(titled)
    return verdict(pr, code)
