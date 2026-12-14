"""Whether a pull request's target branch moved past the commit its head's checks ran against.

This is a library module and has no command line, and nothing here makes a call. It reads two
fields off the payload `pr_review.py` already fetched, and `status` prints the one line it builds.

GitHub keeps a pull request's `baseRefOid` at the target branch's head as of the head's last push.
That is neither the merge base nor the target's head now. A `pull_request` workflow runs on the
head merged into the target as it stood at that push, and a re-run reuses that same merge. So
where the target's head now differs from `baseRefOid` on an open pull request, something reached
the target after the head's checks ran. No check has run this change beside it. Two pull requests
can each meet the Merge Gate and touch different files. Both can merge and still leave the target
failing, with no conflict to warn of it. The merge state reads clean throughout, since the
fleet's rulesets do not require a branch to be up to date with its target.

The line is an advisory. It decides no exit code and holds no merge. What answers it is the
driving skills' rule that merges into one branch go one at a time. The next pull request's
`status` is read again after each merge, which puts the line in front of whoever merges next. A
push to the head clears it, since the push moves `baseRefOid` to the target's head at that time.
"""

from __future__ import annotations

from pr_review_rounds import is_open

MOVED = "BASE_MOVED"
SHORT = 12


def moved(pr: dict) -> tuple[str, str] | None:
    """The target's head the checks ran against and its head now, where an open pull request's differ.

    None on a pull request no longer open, and where the payload carries either commit unread,
    such as a target branch deleted since.
    """
    if not is_open(pr):
        return None
    ran = pr.get("baseRefOid")
    now = ((pr.get("baseRef") or {}).get("target") or {}).get("oid")
    if not (isinstance(ran, str) and isinstance(now, str) and ran and now) or ran == now:
        return None
    return ran, now


def moved_line(pr: dict) -> str:
    """The advisory line where the target moved since the head's checks ran, or empty."""
    if (pair := moved(pr)) is None:
        return ""
    ran, now = (oid[:SHORT] for oid in pair)
    branch = pr.get("baseRefName") or "the target branch"
    return (
        f"note: {MOVED} {branch} moved from {ran} to {now} after this head's checks ran, so no "
        "check ran this change beside what merged in between, and a change there can break it "
        f"with no file conflict. `git log --oneline {ran}..{now}` lists what merged. Merge into "
        "one branch one pull request at a time, reading the next one's `status` again after each "
        "merge. This note decides no exit code"
    )


def report_moved(pr: dict, code: int) -> int:
    """Print the advisory line where the target moved, and return `code` as it is."""
    if line := moved_line(pr):
        print(line)
    return code
