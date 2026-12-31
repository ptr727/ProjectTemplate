"""The squash merge `pr_merge.py` sends once its gate is met, and the read back that decides it.

This is a library module and has no command line. `pr_merge.py` holds the gate and the exit codes,
and calls `send` only on a head that gate read. The merge is pinned to that head, and its outcome
is what reading the pull request back shows, never what `gh` answered alone.
"""

from __future__ import annotations

import argparse

import pr_cleanup
import pr_review as core
from pr_cleanup_rest import CleanupUnread

MERGE_TIMEOUT = 120
UNRUN = "gh could not be run or did not finish"


def merge_call(target: str, num: int, head: str) -> int | None:
    """Send the squash merge pinned to `head`, print what `gh` answered, and return its exit.

    None is a call that timed out or never ran, since only a `gh` that answered can refuse.
    """
    argv = ["gh", "pr", "merge", str(num), "--squash", "--match-head-commit", head]
    argv += ["--repo", target]
    print(f"merging: #{num} into develop on {target} at {head}")
    proc = core._run(argv, MERGE_TIMEOUT, UNRUN, text=True, encoding="utf-8")
    unrun = proc.stderr == UNRUN
    print("  gh pr merge did not finish" if unrun else f"  gh pr merge exited {proc.returncode}")
    for stream in (proc.stdout, proc.stderr):
        for line in (stream or "").splitlines():
            print(f"  {line}")
    return None if unrun else proc.returncode


def send(owner: str, repo: str, a: argparse.Namespace, head: str, moved: str) -> int:
    """Merge `a.number` at `head`, then read it back, and clean it up where `a.cleanup` asks.

    `moved` is the status a head other than `head` prints. A merge that landed can read OPEN for a
    moment, so the read back is retried on `cleanup`'s delays.
    """
    target = f"{owner}/{repo}"
    num: int = a.number
    answered = merge_call(target, num, head)
    try:
        landed = core.backoff(
            pr_cleanup.pr_target(owner, repo, num),
            lambda: pr_cleanup.pr_target(owner, repo, num),
            lambda polled: polled.get("state") != "MERGED",
            delays=pr_cleanup.DELETE_SETTLE_DELAYS,
        )
    except CleanupUnread as exc:
        print(
            f"status=MERGE_NOT_CONFIRMED the merge of #{num} on {target} was sent, and reading "
            f"it back did not answer, so the merge may have happened on the server: {exc}"
        )
        return 2
    state = landed.get("state")
    if state == "MERGED":
        commit = (landed.get("mergeCommit") or {}).get("oid") or "unknown"
        if (merged := landed["headRefOid"]) != head:
            print(
                f"status=PEER_MERGED this run merged nothing: #{num} merged at {merged}, a "
                f"head this gate never read, since it read {head}"
            )
            return 1
        print(f"status=MERGED pr={num} head={head} merge_commit={commit}, confirmed on read back")
        return pr_cleanup.cleanup(owner, repo, num, a.checkout) if a.cleanup else 0
    if state == "CLOSED" or (answered not in (None, 0) and state == "OPEN"):
        status = "status=MERGE_REFUSED" if (now := landed.get("headRefOid")) == head else moved
        status = "status=REFUSED" if state == "CLOSED" else status
        print(
            f"{status} #{num} on {target} reads {state} at {now} after gh pr merge "
            f"answered {'nothing' if answered is None else answered}, so nothing was merged"
        )
        return 1
    print(
        f"status=MERGE_NOT_CONFIRMED #{num} on {target} reads {state} after the merge call, so "
        "this read cannot confirm a merge that may still land on the server"
    )
    return 2
