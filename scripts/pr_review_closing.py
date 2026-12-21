"""A develop -> main promotion's body read against the issues its range's changes say it closes.

This is a library module and has no command line, and it makes no call of its own. `attach` reads
through the pager `pr_review.py` hands it, and `walk` is that paging, shared with the Dependabot
reading. `pr_review_promotion.py` wires it into the full read and into the exit `status` and
`wait` return, so a promotion meets it whoever assembled its body. A promotion is `develop`, or
the conflicted-promotion cut `branching-and-release-model` names, into the default branch.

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
from typing import NamedTuple

from pr_review_copilot import BREAK, PARSER
from pr_review_payload import default_branch
from pr_review_rounds import commit_oid, is_open

CLOSING_KEY = "_closingSet"
DEVELOP = "develop"
CUT = "promote/develop-to-main"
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
    """Each on-promotion line in `text` outside code and HTML, as its lower-cased verb and issues.

    Lines are split as the parser splits them, so its line map indexes the same rows.
    """
    skipped = {
        row
        for token in PARSER.parse(text)
        if token.type in CODE and token.map
        for row in range(*token.map)
    }
    for row, line in enumerate(BREAK.split(text)):
        if row in skipped or not (found := LINE.match(line)):
            continue
        lead = LEAD.match(found[2])
        yield found[1].lower(), [int(n) for n in re.findall(r"#(\d+)", lead[0] if lead else "")]


def owed(commits: list[dict]) -> dict[int, str]:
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


def promotes(pr: dict) -> bool:
    """Whether the pull request is `develop` into the default branch, whatever its state."""
    return pr.get("headRefName") == DEVELOP and pr.get("baseRefName") == default_branch(pr)


def eligible(pr: dict) -> bool:
    """Whether this is an open promotion, `develop` or its conflicted cut into the default branch."""
    cut = pr.get("headRefName") == CUT and pr.get("baseRefName") == default_branch(pr)
    return is_open(pr) and (promotes(pr) or cut)


def walk(
    pr: dict, follow: Callable[..., Iterator[dict]], query: str, owner: str, repo: str, num: int
) -> tuple[list[dict], dict, str]:
    """Every commit node `query` pages for `pr`, its first page, and why the list is not whole.

    `follow` pages a connection and ends the run on a failed read. Here that costs only the walk,
    and its message is kept as the reason. A head moved while the list was paged, and a list
    GitHub cut short, read as no list at all rather than a partial answer. So does a base that
    moved, where `query` selects one, since the range is the one into the base `pr` was read
    for. `Q_RANGE` selects it, and GitHub's schema never leaves it null. So does a commit read
    with no parent list, or a cut one. GitHub states no order for a pull request's commits, and
    each caller reads a later commit as the newer change. So the list is put in order from its
    parent links, each commit after its parents in the list, keeping GitHub's order where it can.
    """
    commits: list[dict] = []
    first: dict = {}
    total = 0
    try:
        for page in follow(query, owner, repo, num, "commits"):
            if page.get("headRefOid") != pr.get("headRefOid"):
                return [], {}, "the head moved while its commits were paged"
            if page.get("baseRefName", pr.get("baseRefName")) != pr.get("baseRefName"):
                return [], {}, "the base moved while its commits were paged"
            first = first or page
            commits.extend(page["commits"]["nodes"])
            total = page["commits"].get("totalCount") or 0
    except SystemExit as exc:
        return [], {}, f"its commits could not be read: {exc}"
    if total != len(commits):
        return [], {}, f"its commit list is cut short at {len(commits)} of {total}"
    inside = {commit_oid(n) for n in commits}
    ups: dict[str | None, set[str | None]] = {}
    for node in commits:
        links = (node.get("commit") or {}).get("parents") or {}
        parents, count = links.get("nodes"), links.get("totalCount") or 0
        if not (oid := commit_oid(node)) or not isinstance(parents, list) or count > len(parents):
            return [], {}, f"commit {(oid or '')[:8]} was read with no whole parent list"
        ups[oid] = {p.get("oid") for p in parents} & inside
    ordered: list[dict] = []
    done: set[str | None] = set()
    while len(ordered) < len(commits):
        ready = (n for n in commits if (o := commit_oid(n)) not in done and ups[o] <= done)
        if (step := next(ready, None)) is None:
            return [], {}, "its commits' parent links admit no order"
        ordered.append(step)
        done.add(commit_oid(step))
    return ordered, first, ""


def read(commits: list[dict], first: dict, owner: str, repo: str) -> Closing:
    """The closing set a whole commit list and its first page show."""
    if (refs := first.get("closingIssuesReferences")) is None:
        return Closing(why="no page of its commits carried the body's closing references")
    if (stated := closed(refs, owner, repo)) is None:
        return Closing(why="the body's closing references run past one page")
    return Closing(tuple(sorted((n, s) for n, s in owed(commits).items() if n not in stated)))


def attach(
    pr: dict, owner: str, repo: str, num: int, follow: Callable[..., Iterator[dict]]
) -> dict:
    """Attach an open promotion's closing set under `CLOSING_KEY`, and return `pr`.

    A whole read also puts the body its first page carries in place of `pr`'s. That page carries
    the closing references the set is read from. So every hold the verdict reads off the body
    reads the body that set was read against, however long ago `pr` was read.
    """
    if not eligible(pr):
        return pr
    commits, first, why = walk(pr, follow, Q_RANGE, owner, repo, num)
    if why:
        pr[CLOSING_KEY] = Closing(why=why)
        return pr
    pr["body"] = first.get("body", pr.get("body"))
    pr[CLOSING_KEY] = read(commits, first, owner, repo)
    return pr


def report(pr: dict, code: int) -> int:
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
            f"status={UNREAD} the issues this promotion's range names on its `Closes on "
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
