"""A held promotion's closing set read again before its hold stands, since GitHub fills it late.

This is a library module and has no command line, and it makes no call of its own. `settle` reads
through the pager `pr_review.py` hands it and waits through the `pause` it hands in, so a test
drives it with no clock. `pr_review.py` runs it on the full read, after `pr_review_promotion.py`
attached the closing set.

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

from collections.abc import Callable, Iterator

from pr_review_closing import CLOSING_KEY, Closing, attach

DELAYS = (30,) * 5


def settle(
    pr: dict,
    owner: str,
    repo: str,
    num: int,
    follow: Callable[..., Iterator[dict]],
    pause: Callable[[float], object],
) -> dict:
    """Re-read a closing set with an issue missing until two reads agree, and return `pr`.

    Each re-read walks the range again, as `pr_review_closing.attach` does. So a head that moved
    or a read that failed meanwhile is kept as its reason, and the set reads unread. Reads that
    never agree leave it unread too, since neither read is the set GitHub settled on.
    """
    last = pr.get(CLOSING_KEY)
    if last is None or not last.missing:
        return pr
    for delay in DELAYS:
        pause(delay)
        now = attach(pr, owner, repo, num, follow)[CLOSING_KEY]
        if now.why or not now.missing or now.missing == last.missing:
            return pr
        last = now
    pr[CLOSING_KEY] = Closing(
        why=f"no two reads in a row of its closing references agreed over {len(DELAYS)} more "
        f"reads {DELAYS[-1]} seconds apart"
    )
    return pr
