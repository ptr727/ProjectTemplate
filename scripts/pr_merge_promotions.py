"""The open promotions a merge into `develop` touches, read for `pr_merge.py --open-promotions`.

This is a library module and has no command line. Every read here is a GET or a GraphQL query, and
nothing here merges. A promotion is an open pull request into the default branch from `--repo`
itself, headed on `develop` or on a conflicted-promotion cut. A merge into `develop` moves the
first one's head. It leaves a cut's head where it is, without the change, so that one goes stale.
`pr_review.py` tells a cut from an ordinary branch by `carries_develop` too, for the closing set.
"""

from __future__ import annotations

import pr_cleanup
from pr_cleanup_rest import CleanupUnread, cleanup_rest, in_history
from pr_review_answers import one_line

PAGE = 100
ROWS = "[.[] | {number, ref: .head.ref, sha: .head.sha, home: .head.repo.full_name}]"


def has_develop(owner: str, repo: str) -> bool:
    """Whether the repository holds a `develop` branch, off a list, so absence is an answer read."""
    path = f"repos/{owner}/{repo}/git/matching-refs/heads/develop"
    refs = cleanup_rest(path, "develop branch", "[.[].ref]")
    if not isinstance(refs, list):
        raise CleanupUnread("the read of the develop branch returned no list")
    return "refs/heads/develop" in refs


def carries_develop(owner: str, repo: str, default: str, sha: str) -> bool:
    """Whether commit `sha` holds a `develop` commit that the default branch lacks.

    Decided by history, as `cleanup` decides a cut, since cuts carry many branch names. A branch
    cut from the default branch shares with `develop` only what that branch already holds. A
    repository with no `develop` answers the comparison as a failure, and holds no such commit.
    """
    path = f"repos/{owner}/{repo}/compare/develop...{sha}?per_page=1"
    try:
        shared = cleanup_rest(path, "comparison with develop", "[.merge_base_commit.sha]")
    except CleanupUnread:
        if has_develop(owner, repo):
            raise
        return False
    if not isinstance(shared, list) or not all(isinstance(s, str) for s in shared) or not shared:
        raise CleanupUnread(f"the comparison of {sha} with develop named no merge base")
    return not in_history(owner, repo, default, shared[0])


def touched(owner: str, repo: str, num: int) -> list[str]:
    """One line per open promotion, raising `CleanupUnread` where any read did not answer."""
    default = pr_cleanup.pr_target(owner, repo, num)["defaultBranch"]
    path = f"repos/{owner}/{repo}/pulls?state=open&base={default}&per_page={PAGE}"
    rows = cleanup_rest(path, "open pull request", ROWS)
    if not isinstance(rows, list) or len(rows) >= PAGE:
        raise CleanupUnread(f"the open pull requests into {default!r} did not read as one page")
    found = []
    for row in rows:
        if not pr_cleanup.in_repository(
            {"headRepository": {"nameWithOwner": row["home"]}}, owner, repo
        ):
            continue
        named = f"promotion=#{row['number']} head={row['ref']}"
        if row["ref"] == "develop":
            found.append(f"{named}, whose head the merge moves")
        elif carries_develop(owner, repo, default, row["sha"]):
            found.append(f"{named}, a cut the merge leaves stale")
    return found


def report(owner: str, repo: str, num: int) -> int:
    """Print each open promotion merging `num` touches, or `promotion=none`, and return the exit.

    A failed read prints no `promotion=` line at all and returns 2, so it never reads as none open.
    """
    try:
        found = touched(owner, repo, num)
    except CleanupUnread as exc:
        print(one_line(f"status=UNREAD the open promotions were not read: {exc}"))
        return 2
    for line in found or ["promotion=none"]:
        print(one_line(line))
    return 0
