"""Squash-merge a feature pull request into `develop` once the Merge Gate's readable items are met.

Usage: pr_review.py merge NUMBER --repo OWNER/NAME [--expect-head SHA] [--cleanup [--checkout DIR]]

`pr_review.py merge` forwards here, since the installer's allow rule names `pr_review.py` and
approves any arguments, so every check lives here. Whether the merge is authorized stays with the
skill that runs it. `scripts/README.md` "`pr_merge.py`" states each refusal. In short, it merges
only an open, non-draft pull request into `develop`, headed in its own repository on a branch that
is not permanent. It does so once `wait`'s gate exits 0 and a fresh read meets each readable item
that 0 leaves undecided. The merge is pinned with `--match-head-commit` and confirmed by reading
the pull request back. `--expect-head` refuses any head but the one SHA it names. The items no code
here reads stay the driver's per `pr-review-conduct`.

After a `status=MERGED` line the exit is `cleanup`'s own under `--cleanup`. Otherwise:
exit 0 = merged and confirmed. Exit 1 = this run merged nothing. That is a refusal, a merge `gh`
refused that reads back open, or a pull request another hand already merged, which still owes
cleanup. Exit 2 = a read did not
answer, or a usage error. It is also a merge call that timed out, never ran, or reads back
unsettled, which may have happened on the server. Exit 64 = the owner check. Any other code is
the gate's, nothing merged.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
from datetime import UTC, datetime
from typing import TextIO

import pr_cleanup
import pr_review as core
import pr_review_answers as answers
from pr_review_checks import UNFINISHED, check_nodes, checks_settling
from pr_review_digest import one_line

GATE_TIMEOUT = 60
MERGE_TIMEOUT = 120
UNRUN = "gh could not be run or did not finish"
FULL_SHA = re.compile(r"[0-9a-f]{40}")


class Tee(io.TextIOBase):
    """Standard output passed through as written, with its text kept for the route."""

    def __init__(self, out: TextIO) -> None:
        self.out, self.text = out, io.StringIO()

    def write(self, s: str) -> int:
        self.text.write(s)
        return self.out.write(s)

    def flush(self) -> None:
        self.out.flush()


def ready(owner: str, repo: str, num: int) -> dict | None:
    """The pull request where this merges it, else None once the refusal is printed."""
    pr = pr_cleanup.pr_target(owner, repo, num)
    branch, base, refusals = pr["headRefName"], pr.get("baseRefName"), []
    if pr.get("state") != "OPEN":
        refusals.append(f"it reads {pr.get('state')}, not OPEN")
    if pr.get("isDraft") is not False:
        refusals.append("it is a draft")
    if base == "main":
        refusals.append(
            "its base is 'main', and a promotion merge belongs to the `merge-and-release` "
            "skill with the maintainer's go-ahead"
        )
    elif base != "develop":
        refusals.append(f"its base is {base!r}, not 'develop'")
    if not pr_cleanup.in_repository(pr, owner, repo):
        head_repo = (pr.get("headRepository") or {}).get("nameWithOwner")
        refusals.append(f"its head lives in {head_repo or 'no repository'}, not {owner}/{repo}")
    if pr_cleanup.permanent_branch(branch, pr["defaultBranch"]):
        refusals.append(f"its head branch {branch!r} is a permanent branch")
    if why := ", and ".join(refusals):
        print(f"status=REFUSED nothing was merged into {owner}/{repo} #{num}: {why}")
        return None
    return pr


def gate(owner: str, repo: str, num: int) -> int:
    """`wait`'s exit on the pull request, reading the gate as it stands and requesting nothing."""
    a = argparse.Namespace(number=num, timeout=GATE_TIMEOUT, min_rounds=0, request=False)
    a.check_grace, a.check_stall, a.ignore_quota_signal = core.CHECK_GRACE, core.CHECK_STALL, False
    return core.run_wait(owner, repo, a, may_request=False)


def unmet_items(owner: str, repo: str, num: int) -> tuple[str, list[tuple[str, str]]]:
    """The head one fresh read shows, and each gate item `wait`'s 0 leaves undecided that it fails.

    `pr_review_answers.unmet` decides the items off the fields the digest builds, so a refusal
    names what the driver was shown. A hosted review still running is read off the payload itself.
    The threads are walked to the end, since the digest reads one page.
    """
    pr = core.full_read(owner, repo, num)
    built: list[tuple[str, object]] = []
    core.digest(owner, repo, num, pr=pr, fields_out=built)
    return pr["headRefOid"], answers.unmet(pr, dict(built), core.open_on_head(owner, repo, num, pr))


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


def pending(owner: str, repo: str, num: int) -> str:
    """`pending=` and each check on the head that has neither passed nor failed, from a fresh read."""
    try:
        nodes = check_nodes(core.gql(core.Q_HELD, owner, repo, num))
    except SystemExit as exc:
        return f"pending=UNREAD the checks read did not answer: {exc}"
    now = datetime.now(UTC)
    found = checks_settling(nodes, now, core.CHECK_GRACE, core.CHECK_STALL, UNFINISHED)
    return one_line(f"pending={', '.join(n.get('name') or 'unnamed' for n in found) or 'none'}")


def merge(
    owner: str, repo: str, num: int, cleanup: bool, checkout: str | None, expect: str | None = None
) -> int:
    """`gated_merge` inside the write scope, then one `next=<route>` line, and its exit.

    A refusal routed to `redrive` or the maintainer prints `pending=` first, naming what still runs.
    """
    tee = Tee(sys.stdout)
    with contextlib.redirect_stdout(tee):
        refused = pr_cleanup.cleanup_scope(owner, repo, "merged")
        code = (
            gated_merge(owner, repo, num, cleanup, checkout, expect) if refused is None else refused
        )
    text = tee.text.getvalue()
    route = answers.route(code, cleanup, text)
    merged = any(ln.startswith("status=MERGED ") for ln in text.splitlines())
    if refused is None and route in ("redrive", "maintainer") and not merged:
        print(pending(owner, repo, num))
    print(f"next={route}")
    return code


def gated_merge(
    owner: str, repo: str, num: int, cleanup: bool, checkout: str | None, expect: str | None = None
) -> int:
    """Gate, merge, and confirm pull request `num`, then clean it up where asked.

    Under `expect`, the head this run gates and pins has to be that SHA, and a head compared against
    it refuses as `HEAD_NOT_EXPECTED`. A head pushed while the gate reads can fail the gate instead.

    The gate's short `GATE_TIMEOUT` absorbs a merge state still settling where `wait` polls checks,
    on a head an attested local pass covers. A failed read inside
    the gate ends `wait` with a message, which reads as unread here rather than refused. A merge
    that landed can read OPEN for a moment, so the read back is retried on `cleanup`'s delays.
    """
    target = f"{owner}/{repo}"
    try:
        if cleanup and checkout is not None:
            pr_cleanup.cleanup_primary(checkout, target)
        pr = ready(owner, repo, num)
    except pr_cleanup.CleanupRefused as exc:
        print(f"status={exc.status} nothing was merged: {exc}")
        return 1
    except pr_cleanup.CleanupUnread as exc:
        print(f"status=UNREAD nothing was merged: {exc}")
        return 2
    if pr is None:
        return 1
    head = pr["headRefOid"]
    moved = "status=HEAD_MOVED" if expect is None else "status=HEAD_NOT_EXPECTED"
    if expect is not None and head != expect:
        print(f"{moved} nothing was merged: #{num} on {target} is at {head}, not {expect}")
        return 1
    try:
        code = gate(owner, repo, num)
        after = ready(owner, repo, num) if code == 0 else None
        read_head, unmet = unmet_items(owner, repo, num) if after is not None else (head, [])
    except (SystemExit, pr_cleanup.CleanupUnread) as exc:
        print(f"status=UNREAD nothing was merged: a read for the gate did not answer: {exc}")
        return 2
    if code != 0:
        print(f"note: nothing was merged, since the Merge Gate read above exited {code}")
        return code
    if after is None:
        return 1
    if (now := after["headRefOid"] if after["headRefOid"] != head else read_head) != head:
        print(
            f"{moved} nothing was merged: #{num} on {target} is at {now}, and the gate "
            f"read began at {head}"
        )
        return 1
    for status, why in unmet:
        print(one_line(f"status={status} nothing was merged into {target} #{num}: {why}"))
    if unmet:
        return 1
    answered = merge_call(target, num, head)
    try:
        landed = core.backoff(
            pr_cleanup.pr_target(owner, repo, num),
            lambda: pr_cleanup.pr_target(owner, repo, num),
            lambda polled: polled.get("state") != "MERGED",
            delays=pr_cleanup.DELETE_SETTLE_DELAYS,
        )
    except pr_cleanup.CleanupUnread as exc:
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
        return pr_cleanup.cleanup(owner, repo, num, checkout) if cleanup else 0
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


def main(argv: list[str] | None = None) -> int:
    core.utf8_console()
    ap = argparse.ArgumentParser(
        prog="pr_review.py merge",
        description="Squash-merge into develop once the Merge Gate's readable items read met.",
    )
    ap.add_argument("number", type=int)
    ap.add_argument("--repo", required=True, metavar="OWNER/NAME")
    ap.add_argument("--cleanup", action="store_true", help="run `cleanup` once merge confirms")
    ap.add_argument("--checkout", metavar="DIR", help="--cleanup: the primary clone it cleans")
    ap.add_argument("--expect-head", metavar="SHA", help="refuse unless the head is this full SHA")
    a = ap.parse_args(argv)
    if a.checkout is not None and not a.cleanup:
        ap.error("--checkout belongs to --cleanup, which this command line does not pass")
    owner, _, repo = a.repo.partition("/")
    if not owner or not repo or "/" in repo:
        ap.error(f"--repo takes OWNER/NAME, not {a.repo!r}")
    if a.expect_head is not None and not FULL_SHA.fullmatch(a.expect_head):
        ap.error(f"--expect-head takes a full 40-character lowercase SHA, not {a.expect_head!r}")
    return merge(owner, repo, a.number, a.cleanup, a.checkout, a.expect_head)
