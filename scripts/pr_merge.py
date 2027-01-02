"""Squash-merge a feature pull request into `develop` once the Merge Gate's readable items are met.

Usage: pr_review.py merge NUMBER --repo OWNER/NAME [--expect-head SHA [--merge-past CHECK]...]
                             [--cleanup [--checkout DIR]]
       pr_review.py merge NUMBER --repo OWNER/NAME --open-promotions

`pr_review.py merge` forwards here, since the installer's allow rule names `pr_review.py` and
approves any arguments, so every check lives here. Whether the merge is authorized stays with the
skill that runs it. `scripts/README.md` "`pr_merge.py`" states each refusal, `--expect-head`'s
included. The items no code here reads stay the driver's per `pr-review-conduct`.

After a `status=MERGED` line the exit is `cleanup`'s own under `--cleanup`. Otherwise: exit 0 =
merged and confirmed. Exit 1 = this run merged nothing. That is a refusal, a merge `gh` refused that
reads back open, or a pull request another hand already merged, which still owes cleanup. Exit 2 =
a read did not answer, or a usage error. It is also a merge call that timed out, never ran, or reads
back unsettled, which may have happened on the server. Exit 64 = the owner check. Any other code is
the gate's, nothing merged.

`--open-promotions` merges nothing. It names each open promotion the merge would move or leave
stale, exit 0, or exits 2 where a read did not answer. `pr_merge_promotions.py` holds that read.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
from collections.abc import Collection
from datetime import UTC, datetime
from typing import TextIO

import pr_cleanup
import pr_merge_promotions
import pr_merge_send
import pr_review as core
import pr_review_answers as answers
import pr_review_routes as routes
from pr_cleanup_rest import CleanupUnread
from pr_review_checks import CHECK_GRACE, CHECK_STALL, UNFINISHED, check_nodes, checks_settling
from pr_review_payload import Node

GATE_TIMEOUT = 60


class Tee(io.TextIOBase):
    """Standard output passed through as written, with its text kept for the route."""

    def __init__(self, out: TextIO) -> None:
        self.out, self.text = out, io.StringIO()

    def write(self, s: str) -> int:
        self.text.write(s)
        return self.out.write(s)

    def flush(self) -> None:
        self.out.flush()


def ready(owner: str, repo: str, num: int) -> Node | None:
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
    a.check_grace, a.check_stall, a.ignore_quota_signal = CHECK_GRACE, CHECK_STALL, False
    return core.run_wait(owner, repo, a, may_request=False)


def unmet_items(
    owner: str, repo: str, num: int, past: Collection[str] = ()
) -> tuple[str, list[tuple[str, str]]]:
    """The head one fresh read shows, and each gate item `wait`'s 0 leaves undecided that it fails.

    `pr_review_answers.unmet` decides the items off the fields the digest builds, so a refusal
    names what the driver was shown. A hosted review still running is read off the payload itself.
    The threads are walked to the end, since the digest reads one page. Each failed check `past`
    lifts is printed rather than refused.
    """
    pr = core.full_read(owner, repo, num)
    built: list[tuple[str, object]] = []
    core.digest(owner, repo, num, pr=pr, fields_out=built)
    for name in answers.failed_checks(pr, past)[1]:
        print(f"note: {name!r} failed on the head, and --merge-past names it")
    opened = core.open_on_head(owner, repo, num, pr)
    return pr["headRefOid"], answers.unmet(pr, dict(built), opened, past)


def pending(owner: str, repo: str, num: int) -> str:
    """`pending=` and each check on the head that has neither passed nor failed, from a fresh read."""
    try:
        nodes = check_nodes(core.gql(core.Q_HELD, owner, repo, num))
    except SystemExit as exc:
        return f"pending=UNREAD the checks read did not answer: {exc}"
    now = datetime.now(UTC)
    found = checks_settling(nodes, now, CHECK_GRACE, CHECK_STALL, UNFINISHED)
    return answers.one_line(
        f"pending={', '.join(n.get('name') or 'unnamed' for n in found) or 'none'}"
    )


def merge(owner: str, repo: str, a: argparse.Namespace) -> int:
    """`gated_merge` inside the write scope, then one `next=<route>` line, and its exit.

    A refusal routed to `redrive` or the maintainer prints `pending=` first, naming what still runs.
    A line `gated_merge` hands back in `decided` is the route's alone, whatever the gate printed.
    """
    tee, decided = Tee(sys.stdout), list[str]()
    with contextlib.redirect_stdout(tee):
        refused = pr_cleanup.cleanup_scope(owner, repo, "merged")
        code = gated_merge(owner, repo, a, decided) if refused is None else refused
    text = tee.text.getvalue()
    route = routes.route(code, a.cleanup, decided[0] if decided else text)
    merged = any(ln.startswith("status=MERGED ") for ln in text.splitlines())
    if refused is None and route in ("redrive", "maintainer") and not merged:
        print(pending(owner, repo, a.number))
    print(f"next={route}")
    return code


def expected_still(
    owner: str, repo: str, num: int, expect: str, code: int, decided: list[str]
) -> int:
    """`code` where the head still reads `expect` after the gate refused, else the deciding line's.

    A head pushed while the gate read fails the gate on a head no go-ahead named. So a moved head is
    the maintainer's, whatever the gate printed. A read that does not answer shows no head, so it is
    unread rather than unmoved. The line deciding the route goes into `decided`.
    """
    try:
        now = pr_cleanup.pr_target(owner, repo, num)["headRefOid"]
    except (SystemExit, CleanupUnread) as exc:
        code, why = 2, f"reading the head after the gate refused did not answer: {exc}"
    else:
        if now == expect:
            return code
        code, why = 1, f"#{num} on {owner}/{repo} is at {now}, not {expect}, after the gate refused"
    line = f"status={'UNREAD' if code == 2 else 'HEAD_NOT_EXPECTED'} nothing was merged: {why}"
    decided.append(answers.one_line(line))
    print(decided[-1])
    return code


def gated_merge(owner: str, repo: str, a: argparse.Namespace, decided: list[str]) -> int:
    """Gate, merge, and confirm pull request `a.number`, then clean it up where `a.cleanup` asks.

    The gate's short `GATE_TIMEOUT` absorbs a merge state still settling where `wait` polls checks,
    on a head an attested local pass covers. A failed read inside
    the gate ends `wait` with a message, which reads as unread here rather than refused.
    """
    target = f"{owner}/{repo}"
    num: int = a.number
    expect: str | None = a.expect_head
    try:
        if a.cleanup and a.checkout is not None:
            pr_cleanup.cleanup_primary(a.checkout, target)
        pr = ready(owner, repo, num)
    except pr_cleanup.CleanupRefused as exc:
        print(f"status={exc.status} nothing was merged: {exc}")
        return 1
    except CleanupUnread as exc:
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
        read_head, unmet = (
            unmet_items(owner, repo, num, a.merge_past) if after is not None else (head, [])
        )
    except (SystemExit, CleanupUnread) as exc:
        print(f"status=UNREAD nothing was merged: a read for the gate did not answer: {exc}")
        return 2
    if code != 0:
        print(f"note: nothing was merged, since the Merge Gate read above exited {code}")
        return code if expect is None else expected_still(owner, repo, num, expect, code, decided)
    if after is None:
        return 1
    if (now := after["headRefOid"] if after["headRefOid"] != head else read_head) != head:
        print(
            f"{moved} nothing was merged: #{num} on {target} is at {now}, and the gate "
            f"read began at {head}"
        )
        return 1
    for status, why in unmet:
        print(answers.one_line(f"status={status} nothing was merged into {target} #{num}: {why}"))
    if unmet:
        return 1
    return pr_merge_send.send(owner, repo, a, head, moved)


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
    past_help = "--expect-head: merge though CHECK failed, if the maintainer named it, repeatable"
    ap.add_argument("--merge-past", metavar="CHECK", action="append", default=[], help=past_help)
    ap.add_argument("--open-promotions", action="store_true", help="name them, merging nothing")
    a = ap.parse_args(argv)
    if a.open_promotions and (a.cleanup or a.merge_past or a.expect_head is not None):
        ap.error("--open-promotions merges nothing, so it takes none of merge's own flags")
    if a.merge_past and a.expect_head is None:
        ap.error("--merge-past needs --expect-head, the full SHA its go-ahead was given for")
    if a.checkout is not None and not a.cleanup:
        ap.error("--checkout belongs to --cleanup, which this command line does not pass")
    target: str = a.repo
    owner, _, repo = target.partition("/")
    if not owner or not repo or "/" in repo:
        ap.error(f"--repo takes OWNER/NAME, not {target!r}")
    if a.open_promotions:
        return pr_merge_promotions.report(owner, repo, a.number)
    return merge(owner, repo, a)
