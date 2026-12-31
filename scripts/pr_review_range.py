"""A promotion's commit range, walked whole and in order, each commit read to what landed it.

This is a library module and has no command line, and it makes no call of its own. `walk` pages
through the pager `pr_review.py` hands it. `pr_review_promotion.py` reads a promotion's Dependabot
bumps off the range, and `pr_review_closing.py` the issues its changes say it closes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from pr_review_payload import Node, default_branch
from pr_review_rounds import commit_oid

DEVELOP = "develop"
type Follow = Callable[..., Iterator[Node]]


def landing(node: Node) -> Node | None:
    """The pull request that landed this commit on `develop`, None where none did."""
    commit = node.get("commit") or {}
    associated: list[Node] = (commit.get("associatedPullRequests") or {}).get("nodes") or []
    oid = commit_oid(node)
    for candidate in associated:
        merged = (candidate.get("mergeCommit") or {}).get("oid")
        if merged == oid and candidate.get("baseRefName") == DEVELOP:
            return candidate
    return None


def promotes(pr: Node) -> bool:
    """Whether the pull request is `develop` into the default branch, whatever its state."""
    return pr.get("headRefName") == DEVELOP and pr.get("baseRefName") == default_branch(pr)


def walk(
    pr: Node, follow: Follow, query: str, owner: str, repo: str, num: int
) -> tuple[list[Node], Node, str]:
    """Every commit node `query` pages for `pr`, its first page, and why the list is not whole.

    `follow` pages a connection and ends the run on a failed read. Here that costs only the walk,
    and its message is kept as the reason. A head moved since `pr` was read, and a list GitHub
    cut short, read as no list at all rather than a partial answer. So does a retarget, a changed
    `baseRefName`, on a page that carries one, as every `pr_review_closing.Q_RANGE` page does. So does a commit read
    with no parent list, or a cut one. GitHub states no order for a pull request's commits, and
    each caller reads a later commit as the newer change. So the list is put in order from its
    parent links, each commit after its parents in the list, keeping GitHub's order where it can.
    """
    commits: list[Node] = []
    first: Node = {}
    total = 0
    try:
        for page in follow(query, owner, repo, num, "commits"):
            if page.get("headRefOid") != pr.get("headRefOid"):
                return [], {}, "the head moved since the gate's read of the pull request"
            if page.get("baseRefName", pr.get("baseRefName")) != pr.get("baseRefName"):
                return [], {}, "the pull request was retargeted since the gate's read of it"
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
    ordered: list[Node] = []
    done: set[str | None] = set()
    while len(ordered) < len(commits):
        ready = (n for n in commits if (o := commit_oid(n)) not in done and ups[o] <= done)
        if (step := next(ready, None)) is None:
            return [], {}, "its commits' parent links admit no order"
        ordered.append(step)
        done.add(commit_oid(step))
    return ordered, first, ""
