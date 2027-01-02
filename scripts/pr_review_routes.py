"""Where a `merge` run sends its driver next, decided off the status lines it printed.

This is a library module and has no command line, and nothing here makes a call. `pr_merge.py`
imports it. `merge` prints one `next=` route its status lines decide, off the table here, so a skill
follows that field rather than listing every state.
"""

from __future__ import annotations

import re

from pr_review_findings import STATUS as FINDINGS_HELD
from pr_review_title import STATUS as TITLE_HELD

# Each `merge` status line's `next=` route, `wait`'s too, so a skill follows the field, not a list.
ROUTES = ("readback", "cleanup", "redrive", "retry", "maintainer")
NEXT = {
    "MERGE_NOT_CONFIRMED": "readback",
    "PEER_MERGED": "cleanup",
    **dict.fromkeys(("UNREAD", "MERGE_REFUSED"), "retry"),
    **dict.fromkeys(
        (
            *("HEAD_MOVED", "THREADS_UNRESOLVED", "UNPLACED_PARTS_UNACKNOWLEDGED"),
            *("REVIEW_PENDING", "UNTHREADED_FINDINGS", "OUTPUT_NOTED", "MERGE_NOT_CLEAN"),
            *("VERDICT_NAMES_UNCOUNTED_FINDINGS", "AWAITING_LOCAL_PASS", "PENDING"),
            *("CHECKS_PENDING", "CHECKS_NOT_MERGEABLE", "CHECKS_MISSING", "BAD_CHECKOUT"),
            "CHECKS_FAILED",
            *("COPILOT_ERROR_TRANSIENT", "CHECKS_BEFORE_REVIEW", TITLE_HELD, FINDINGS_HELD),
        ),
        "redrive",
    ),
}
# A refusal naming only that the pull request already merged owes the cleanup a merge would have run.
MERGED_ELSEWHERE = re.compile(
    r"^status=REFUSED nothing was merged into \S+ #\d+: it reads MERGED, not OPEN$"
)
STATUS = re.compile(r"^status=([A-Z_]+)")


def route(code: int, cleanup: bool, text: str) -> str:
    """The `next=` route for a run that exited `code` having printed `text`.

    A confirmed merge is `done` once `cleanup` ran clean, else `cleanup`, and the maintainer's
    where `cleanup` stopped. A run printing no status line goes to the maintainer.
    """
    lines = [ln for ln in text.splitlines() if STATUS.match(ln)]
    if any(ln.startswith("status=MERGED ") for ln in lines):
        return "maintainer" if code else "done" if cleanup else "cleanup"
    named = {
        "cleanup" if MERGED_ELSEWHERE.match(ln) else NEXT.get(ln[7:].split()[0], "maintainer")
        for ln in lines
    }
    return next((r for r in ROUTES if r in named), "maintainer")
