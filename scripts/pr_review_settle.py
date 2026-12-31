"""A held promotion's closing set read again before its hold stands, since GitHub fills it late.

This is a library module and has no command line, and it makes no call of its own. `settle` reads
through the pager `pr_review.py` hands it, and waits through the `poll` it hands in, its `backoff`.
So a `wait` deadline cuts these sleeps as it cuts every other poll, and a test drives it with no
clock. `pr_review.py` runs it where the closing set is printed or gated on. That is `status` and
`wait`, each after `pr_review_promotion.py` attached the set.
A read only for an acknowledgment never waits.

GitHub fills a pull request's `closingIssuesReferences` over the first moments after it opens or
its body changes. A read in that window can come back short with a `totalCount` that matches it.
So an issue a body does close can read as missing, and the hold would ask for an edit the body
does not need. `branching-and-release-model`'s closing-set check reads such a set again 30 seconds
apart until two reads in a row agree, at most five more times. Reads still disagreeing are reported
rather than cleared. This applies that check to a held set, and only to one with an issue
missing, since only a short read can fake one. A read missing none ends it too, since a set
still filling lacks references rather than inventing them.
"""

from __future__ import annotations

from collections.abc import Callable

import pr_review_closing as closing
from pr_review_closing import CLOSING_KEY, Closing
from pr_review_payload import Node
from pr_review_range import Follow

DELAYS = (30,) * 5
CUT = f"the wait's bound left no time for a full re-read {DELAYS[0]} seconds after the last read"
APART = f"{len(DELAYS)} re-reads {DELAYS[0]} seconds apart each differed from the read before it"

type Pair = tuple[Closing | None, Closing]


def unsettled(pair: Pair) -> bool:
    """Whether the newer read still has an issue missing and differs from the read before it."""
    before, now = pair
    return not now.why and bool(now.missing) and (before is None or now.missing != before.missing)


def settle(
    pr: Node,
    owner: str,
    repo: str,
    num: int,
    follow: Follow,
    poll: Callable[..., Pair],
    left: Callable[[], float] = lambda: float("inf"),
) -> Node:
    """Re-read a closing set with an issue missing until two reads agree, and return `pr`.

    `poll` takes `backoff`'s value, read, and keep-going test, with `DELAYS` as its schedule.
    `left` is the seconds a wait's bound leaves. A re-read runs only where a full delay fits, so
    no pair of reads closer than `DELAYS[0]` counts as agreeing. Each re-read walks the range
    again through `pr_review_closing.fill`. So a moved head, a retarget, or a failed read
    meanwhile is kept as its reason, and the set reads unread. So does a set the bound or
    the schedule ends before two reads agree, with that cause as its reason. A whole re-read also
    puts its own body in `pr`, so the verdict reads the body the set it keeps was read against.
    """
    held = pr.get(CLOSING_KEY)
    if held is None or not held.missing:
        return pr
    last = [held]

    def read() -> Pair:
        last.append(closing.fill(pr, owner, repo, num, follow)[CLOSING_KEY])
        return last[-2], last[-1]

    def keep(pair: Pair) -> bool:
        return unsettled(pair) and left() >= DELAYS[0]

    if unsettled(poll((None, held), read, keep, delays=DELAYS)):
        pr[CLOSING_KEY] = Closing(why=APART if len(last) > len(DELAYS) else CUT)
    else:
        pr[CLOSING_KEY] = last[-1]
    return pr
