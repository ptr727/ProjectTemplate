"""A develop -> main promotion's body read against the issues its range's changes say it closes.

This is a library module and has no command line, and it makes no call of its own. `attach` reads
through the pager `pr_review.py` hands it, by `pr_review_range.walk`. `pr_review_promotion.py` wires it into the full read and into the exit `status` and
`wait` return, so a promotion meets it whoever assembled its body. A promotion is `develop`, or a
conflicted-promotion cut under any branch name, into the default branch. A cut is a head holding a
`develop` commit the default branch lacks, which the `carries` read the gate hands in answers.

A change reaching `develop` names the issues it fixes in one `Closes on promotion: #N, #M` line.
The promotion body then carries one closing keyword per issue those lines name, per
`branching-and-release-model`. A change undoing a fix not yet on `main` names that fix's issues
in a `Reopens on promotion:` line instead. The latest change naming an issue on either line
decides whether the body owes it a keyword. A merged pull request's line is read from its body,
never from its commits. A commit no pull request landed on `develop` is a direct push, read from
its own message. That is how `backlog-burndown` "Assembling the Promotion Body" reads the range.

A line reads only where it opens with those words, and only for the `#N` references leading it.
So `Closes on promotion: none. Follow-up to #N` names nothing. A line inside a code block or an
HTML block is an example rather than a claim, and is passed over. CommonMark decides which lines
those are, through the parser the reviewer adapter already holds. Within one change, a `Reopens` line
outranks a `Closes` line naming the same issue. The hold must never demand a closure a change
took back.

An owed issue the body's `closingIssuesReferences` lacks holds the gate, since the merge would
leave it open with its fix on `main`. So does a range that cannot be read whole, since a failed
read is not a range that closes nothing. The other direction, a keyword the body or a commit
message states for an issue no line names, stays with `merge-and-release` step 2's scan.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, NamedTuple

from pr_review_copilot import BREAK, PARSER
from pr_review_payload import Node, default_branch
from pr_review_range import DEVELOP, Follow, landing, promotes, walk
from pr_review_rounds import commit_oid, is_open

if TYPE_CHECKING:
    from markdown_it.token import Token

CLOSING_KEY = "_closingSet"
HELD = 50
MISSING, UNREAD = "CLOSING_KEYWORDS_MISSING", "CLOSING_SET_UNREAD"
LINE = re.compile(r"[ \t]*(closes|reopens) on promotion:(.*)", re.IGNORECASE)
LEAD = re.compile(r"(?:[ \t,]*(?:and[ \t]+)?#\d+\b)+", re.IGNORECASE)
CODE = frozenset(("fence", "code_block", "html_block"))

Q_RANGE = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid baseRefName body
    closingIssuesReferences(first:100){ totalCount nodes{ number repository{ nameWithOwner } } }
    commits(first:50, after:$after){ totalCount pageInfo{ hasNextPage endCursor } nodes{ commit{
      oid message parents(first:2){ totalCount nodes{ oid } }
      associatedPullRequests(first:5){ nodes{ number baseRefName body mergeCommit{ oid } } }
    }}}
  }}}
"""


class Closing(NamedTuple):
    """Each issue the body owes a keyword and lacks, with the change naming it, or why none read."""

    missing: tuple[tuple[int, str], ...] = ()
    why: str = ""


def lines(text: str) -> Iterator[tuple[str, list[int]]]:
    """Each on-promotion line in `text` outside code and HTML, as its lower-cased verb and issues.

    Lines are split as the parser splits them, so its line map indexes the same rows.
    """
    tokens: list[Token] = PARSER.parse(text)
    skipped = {
        row for token in tokens if token.type in CODE and token.map for row in range(*token.map)
    }
    for row, line in enumerate(BREAK.split(text)):
        if row in skipped or not (found := LINE.match(line)):
            continue
        lead = LEAD.match(found[2])
        numbers: list[str] = re.findall(r"#(\d+)", lead[0] if lead else "")
        yield found[1].lower(), [int(n) for n in numbers]


def owed(commits: list[Node]) -> dict[int, str]:
    """Each issue the range leaves owed a closing keyword, with the change that last named it.

    `commits` runs oldest first, as `walk` orders them from their parent links, so a later
    change's line overrides an earlier one's.
    """
    named: dict[int, str] = {}
    for node in commits:
        landed = landing(node)
        if landed is not None:
            text, source = landed.get("body") or "", f"#{landed.get('number')}"
        else:
            text = (node.get("commit") or {}).get("message") or ""
            source = f"commit {(commit_oid(node) or '')[:8]}"
        found = list(lines(text))
        for verb in ("closes", "reopens"):
            for number in (n for v, numbers in found if v == verb for n in numbers):
                named[number] = source if verb == "closes" else ""
    return {n: source for n, source in named.items() if source}


def closed(refs: Node, owner: str, repo: str) -> frozenset[int] | None:
    """The issues in this repository the body's closing references name, None where they run on."""
    nodes = refs.get("nodes") or []
    if (refs.get("totalCount") or 0) > len(nodes):
        return None
    here = f"{owner}/{repo}".lower()
    return frozenset(
        n["number"]
        for n in nodes
        if ((n.get("repository") or {}).get("nameWithOwner") or "").lower() == here
    )


def read(commits: list[Node], first: Node, owner: str, repo: str) -> Closing:
    """The closing set a whole commit list and its first page show."""
    if (refs := first.get("closingIssuesReferences")) is None:
        return Closing(why="no page of its commits carried the body's closing references")
    if (stated := closed(refs, owner, repo)) is None:
        return Closing(why="the body's closing references run past one page")
    return Closing(tuple(sorted((n, s) for n, s in owed(commits).items() if n not in stated)))


def attach(
    pr: Node, owner: str, repo: str, num: int, follow: Follow, carries: Callable[[Node], bool]
) -> Node:
    """`fill` an open promotion, and return `pr`, as it was where it is none.

    `carries` is asked only of a head other than `develop` into a default branch other than it. It
    ends the run on a failed read, as `follow` does. That failure is kept here as an unread set,
    since a head not shown to be no cut can owe one.
    """
    into = default_branch(pr)
    if not is_open(pr) or pr.get("baseRefName") != into:
        return pr
    try:
        if not promotes(pr) and (into == DEVELOP or not carries(pr)):
            return pr
    except SystemExit as exc:
        pr[CLOSING_KEY] = Closing(why=f"whether its head is a promotion could not be read: {exc}")
        return pr
    return fill(pr, owner, repo, num, follow)


def fill(pr: Node, owner: str, repo: str, num: int, follow: Follow) -> Node:
    """Read a promotion's closing set into `CLOSING_KEY`, and return `pr`.

    A set read whole also puts the body its first page carries in place of `pr`'s. That page
    carries the closing references the set is read from. So every hold the verdict reads off the
    body reads the body that set was read against, however long ago `pr` was read.
    """
    commits, first, why = walk(pr, follow, Q_RANGE, owner, repo, num)
    pr[CLOSING_KEY] = Closing(why=why) if why else read(commits, first, owner, repo)
    if not pr[CLOSING_KEY].why:
        pr["body"] = first["body"]
    return pr


def report(pr: Node, code: int) -> int:
    """Print a held closing set's status line, and return `code`, 50 in place of a 0.

    Printed after the verdict's own lines, so a code that verdict already holds keeps its meaning.
    `wait` returns a non-zero verdict before it reads the checks, so a 50 here comes first there.
    The hold reads on any head, since a body edit owes no review. An unread set's reason is
    collapsed onto its one line. A break in it would open a line a reader takes as a status.
    """
    closing = pr.get(CLOSING_KEY)
    if closing is None or not (closing.missing or closing.why):
        return code
    if closing.why:
        print(
            f"status={UNREAD} the issues this pull request's range names on its `Closes on "
            f"promotion:` lines could not be checked against its body, because "
            f"{' '.join(closing.why.split())}, and a range left unread is not a range that closes "
            "nothing. Run `status` again. Where this persists, it is the maintainer's call"
        )
    else:
        names = ", ".join(f"#{n} (from {source})" for n, source in closing.missing)
        print(
            f"status={MISSING} the body states no closing keyword for {names}, each of which a "
            "`Closes on promotion:` line in the range names, net of `Reopens on promotion:`, so "
            f"the merge would leave each open with its fix on {pr.get('baseRefName')}. Add a "
            "closing keyword per issue to the body, which clears this on the next read with no "
            "push. Where the body states one and GitHub links no such issue, as for a number "
            "naming no issue in this repository, it is the maintainer's call"
        )
    return code or HELD
