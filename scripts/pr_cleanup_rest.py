"""The REST reads `pr_cleanup.py` makes, and the promotion shape it reads with them.

This is a library module and has no command line. Every read here is a GET through `pr_review`'s
REST helpers. A read that does not answer raises `CleanupUnread`, which `cleanup` reports at
exit 2 rather than at its refusal code.
"""

from __future__ import annotations

import re
import sys

import pr_review as core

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


def promotion_refusal(owner: str, repo: str, pr: dict) -> str | None:
    """Why a pull request merged into the default branch is no promotion, or None where it is one.

    The documented promotion that `develop`'s rules cannot resolve is a branch cut from the
    default branch that merges `develop`, landed by a merge commit. So its merged head is in the
    default branch's history. A commit on that head's first-parent chain is a merge that brings in
    `develop`. Its second parent is in `develop`'s history and not in the default branch's as it
    stood before this merge. The default branch can be merged in after it. The walk stops at
    either branch's own history.
    The default branch's holds earlier promotions, and `develop`'s holds merges of its own.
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
    before, at = commit_parents(owner, repo, landed)[0], head
    for _ in range(WALK_LIMIT):
        if in_history(owner, repo, before, at):
            return f"no merge of develop is on its merged head {head}'s own first-parent chain"
        if in_history(owner, repo, "develop", at):
            return f"its merged head {head}'s first-parent chain enters develop's history at {at}"
        parents = commit_parents(owner, repo, at)
        merged = parents[1] if len(parents) == 2 else None
        if (
            merged
            and in_history(owner, repo, "develop", merged)
            and not in_history(owner, repo, before, merged)
        ):
            return None
        at = parents[0]
    return f"no merge of develop is in the first {WALK_LIMIT} commits of its merged head {head}"
