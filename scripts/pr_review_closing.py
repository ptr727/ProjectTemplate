"""A develop -> main promotion's body read against the issues its range's changes say it closes.

This is a library module and has no command line, and nothing here makes a call. `attach` takes
the pager `pr_review.py` already holds. `pr_review_promotion.py` wires it into the full read and
into the exit `status` and `wait` return, so a promotion meets it whoever assembled its body.

A change reaching `develop` names the issues it fixes in one `Closes on promotion: #N, #M` line.
The promotion body then carries one closing keyword per issue those lines name, per
`branching-and-release-model`. A change undoing a fix not yet on `main` names that fix's issues
in a `Reopens on promotion:` line instead. The latest change naming an issue on either line
decides whether the body owes it a keyword. A merged pull request's line is read from its body,
never from its commits. A commit no pull request landed on `develop` is a direct push, read from
its own message. That is how `backlog-burndown` "Assembling the Promotion Body" reads the range.

A line reads only where it opens with those words, and only for the `#N` references leading it.
So `Closes on promotion: none. Follow-up to #N` names nothing. A line inside a fenced code block
is an example rather than a claim, and is passed over. Within one change, a `Reopens` line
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
from typing import NamedTuple

from pr_review_payload import default_branch
from pr_review_rounds import commit_oid, is_open

CLOSING_KEY = "_closingSet"
DEVELOP = "develop"
HELD = 50
MISSING, UNREAD = "CLOSING_KEYWORDS_MISSING", "CLOSING_SET_UNREAD"
LINE = re.compile(r"[ \t]*(closes|reopens) on promotion:(.*)", re.IGNORECASE)
LEAD = re.compile(r"(?:[ \t,]*(?:and[ \t]+)?#\d+\b)+", re.IGNORECASE)
FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})")

Q_RANGE = """
query($o:String!,$r:String!,$n:Int!,$after:String){
  repository(owner:$o,name:$r){ pullRequest(number:$n){ headRefOid
    closingIssuesReferences(first:100){ totalCount nodes{ number repository{ nameWithOwner } } }
    commits(first:50, after:$after){ totalCount pageInfo{ hasNextPage endCursor } nodes{ commit{
      oid message
      associatedPullRequests(first:5){ nodes{ number baseRefName body mergeCommit{ oid } } }
    }}}
  }}}
"""


class Closing(NamedTuple):
    """Each issue the body owes a keyword and lacks, with the change naming it, or why none read."""

    missing: tuple[tuple[int, str], ...] = ()
    why: str = ""


def landing(node: dict) -> dict | None:
    """The pull request that landed this commit on `develop`, None where none did."""
    commit = node.get("commit") or {}
    associated = (commit.get("associatedPullRequests") or {}).get("nodes") or []
    oid = commit_oid(node)
    for candidate in associated:
        merged = (candidate.get("mergeCommit") or {}).get("oid")
        if merged == oid and candidate.get("baseRefName") == DEVELOP:
            return candidate
    return None


def lines(text: str) -> Iterator[tuple[str, list[int]]]:
    """Each on-promotion line in `text` outside a fence, as its lower-cased verb and its issues."""
    fence = ""
    for line in text.splitlines():
        if opened := FENCE.match(line):
            mark = opened[1]
            if not fence:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = ""
            continue
        if fence or not (found := LINE.match(line)):
            continue
        lead = LEAD.match(found[2])
        yield found[1].lower(), [int(n) for n in re.findall(r"#(\d+)", lead[0] if lead else "")]


def owed(commits: list[dict]) -> dict[int, str]:
    """Each issue the range leaves owed a closing keyword, with the change that last named it.

    `commits` runs oldest first, as a pull request lists them, so a later change's line overrides
    an earlier one's.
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


def closed(refs: dict, owner: str, repo: str) -> frozenset[int] | None:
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


def eligible(pr: dict) -> bool:
    """Whether this is an open promotion, `develop` into the default branch."""
    return (
        is_open(pr)
        and pr.get("headRefName") == DEVELOP
        and pr.get("baseRefName") == default_branch(pr)
    )


def read(pr: dict, owner: str, repo: str, pages: Iterator[dict]) -> Closing:
    """The closing set `pages` show for `pr`, or why it cannot be read whole."""
    commits: list[dict] = []
    total, refs = 0, None
    for page in pages:
        if page.get("headRefOid") != pr.get("headRefOid"):
            return Closing(why="the head moved while its commits were paged")
        commits.extend(page["commits"]["nodes"])
        total = page["commits"].get("totalCount") or 0
        refs = page.get("closingIssuesReferences") if refs is None else refs
    if refs is None:
        return Closing(why="no page of its commits carried the body's closing references")
    if total != len(commits):
        return Closing(why=f"its commit list is cut short at {len(commits)} of {total}")
    if (stated := closed(refs, owner, repo)) is None:
        return Closing(why="the body's closing references run past one page")
    return Closing(tuple(sorted((n, s) for n, s in owed(commits).items() if n not in stated)))


def attach(
    pr: dict, owner: str, repo: str, num: int, follow: Callable[..., Iterator[dict]]
) -> dict:
    """Attach an open promotion's closing set under `CLOSING_KEY`, and return `pr`.

    `follow` pages a connection and ends the run on a failed read. Here that costs only this
    reading, and its message is kept as the reason the set is unread.
    """
    if not eligible(pr):
        return pr
    try:
        pr[CLOSING_KEY] = read(pr, owner, repo, follow(Q_RANGE, owner, repo, num, "commits"))
    except SystemExit as exc:
        pr[CLOSING_KEY] = Closing(why=f"its commits could not be read: {exc}")
    return pr


def report(pr: dict, code: int) -> int:
    """Print a held closing set's status line, and return `code`, 50 in place of a 0.

    Printed after the verdict's own lines, so a code that verdict already holds keeps its meaning.
    The hold reads on any head, since a body edit owes no review. An unread set's reason is
    collapsed onto its one line. A break in it would open a line a reader takes as a status.
    """
    closing = pr.get(CLOSING_KEY)
    if closing is None or not (closing.missing or closing.why):
        return code
    if closing.why:
        print(
            f"status={UNREAD} the issues this promotion's range names on its `Closes on "
            f"promotion:` lines could not be checked against its body, because "
            f"{' '.join(closing.why.split())}, and a failed read is not a range that closes "
            "nothing. Run `status` again. Where this persists, it is the maintainer's call"
        )
    else:
        names = ", ".join(f"#{n} (from {source})" for n, source in closing.missing)
        print(
            f"status={MISSING} the range's `Closes on promotion:` lines name {names}, net of "
            "`Reopens on promotion:`, and the body states a closing keyword for none of them, so "
            f"the merge would leave each open with its fix on {pr.get('baseRefName')}. Add a "
            "closing keyword per issue to the body, which clears this on the next read with no "
            "push. Where the body states one and GitHub links no such issue, as for a number "
            "naming no issue in this repository, it is the maintainer's call"
        )
    return code or HELD
