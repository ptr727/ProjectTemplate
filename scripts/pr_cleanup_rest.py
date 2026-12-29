"""The REST reads `pr_cleanup.py` makes, and the promotion shape it reads with them.

This is a library module and has no command line. Every read here is a GET through `pr_review`'s
REST helpers. A read that does not answer raises `CleanupUnread`, which `cleanup` reports at
exit 2 rather than at its refusal code.
"""

from __future__ import annotations

import re
import sys

import pr_review as core
from pr_review_payload import Node

COMMIT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
WALK_LIMIT = 50


class CleanupUnread(Exception):
    """A read `cleanup` needed did not produce an answer, reported at exit 2."""


def cleanup_rest(path: str, what: str, jq: str = ".") -> object:
    """One REST read for `cleanup`, retried, raising with its stderr where nothing parsed."""
    proc = core.reread(path, jq)
    data = core.parsed_json(proc)
    if data is None:
        sys.stderr.write(proc.stderr)
        raise CleanupUnread(f"the {what} read failed rc={proc.returncode} or printed no JSON")
    return data


def in_history(owner: str, repo: str, branch: str, oid: str) -> bool:
    """Whether commit `oid` is in `branch`'s history, by `pr_review.commit_state`'s comparison.

    An absent commit or branch is unread rather than False, since `promotion_refusal` accepts on
    some False answers.
    """
    if not core.safe_ref(branch):
        raise CleanupUnread(f"the branch {branch!r} holds a character that changes a REST path")
    state = core.commit_state(owner, repo, oid, branch)
    if state == core.UNREAD or state.endswith("carries no such commit"):
        raise CleanupUnread(f"the comparison of {oid} with {branch} did not answer or found none")
    return not state


def commit_parents(owner: str, repo: str, oid: str) -> list[str]:
    """The parent ids of commit `oid`, first parent first, at least one."""
    parents = cleanup_rest(f"repos/{owner}/{repo}/commits/{oid}", "commit", "[.parents[].sha]")
    if (
        not isinstance(parents, list)
        or not parents
        or not all(isinstance(p, str) and COMMIT_ID.fullmatch(p) for p in parents)
    ):
        raise CleanupUnread(f"the read of commit {oid} returned no parent list: {parents!r}"[:400])
    return parents


def promotion_refusal(owner: str, repo: str, pr: Node) -> str | None:
    """Why a pull request merged into the default branch is no promotion, or None where it is one.

    The documented promotion that `develop`'s rules cannot resolve is a branch cut from the
    default branch that merges `develop`, landed by a merge commit. So its merged head is in the
    default branch's history. A commit on that head's first-parent chain is a merge that brings in
    `develop`. Its second parent is in `develop`'s history and not in the default branch's as it
    stood before this merge. The default branch can be merged in after it. The walk goes on
    past that merge to where the branch was cut. It accepts only on reaching the default branch's
    prior history. It refuses on entering `develop`'s, which holds promoted commits both share.
    Each fact is read from GitHub, never inferred from the head's name, which any branch can take.
    """
    head, default = pr["headRefOid"], pr["defaultBranch"]
    if not in_history(owner, repo, default, head):
        return (
            f"its merged head {head} is not in {default!r}'s history, so no merge commit landed it"
        )
    landed = (pr.get("mergeCommit") or {}).get("oid")
    if not landed:
        raise CleanupUnread("the pull request read named no merge commit")
    before, at, merged = commit_parents(owner, repo, landed)[0], head, False
    for _ in range(WALK_LIMIT):
        if in_history(owner, repo, "develop", at):
            return f"its merged head {head}'s first-parent chain enters develop's history at {at}"
        if in_history(owner, repo, before, at):
            if merged:
                return None
            return f"no merge of develop is on its merged head {head}'s own first-parent chain"
        parents = commit_parents(owner, repo, at)
        merged = merged or (
            len(parents) == 2
            and in_history(owner, repo, "develop", parents[1])
            and not in_history(owner, repo, before, parents[1])
        )
        at = parents[0]
    return f"its merged head {head}'s first {WALK_LIMIT} commits never reach {default!r}'s history"
