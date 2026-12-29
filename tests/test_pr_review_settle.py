#!/usr/bin/env python3
"""Drive the closing set's re-read against constructed reads that fill in, agree, or never settle.

A wrong answer here holds a promotion on a set GitHub had not finished filling, asking for a body
edit the body does not need. Or it clears one on a read that never settled. So each case pins one
decision, and none sleeps, since the pause is handed in.
"""

from __future__ import annotations

import contextlib
import io
import re
import sys
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_closing as closing
import pr_review_findings as findings
import pr_review_settle as settle
import test_pr_review as fixtures
import test_pr_review_closing as base
from pr_review_payload import Node

LINES = (
    base.merged("1" * 40, 45, "Closes on promotion: #25"),
    base.merged("2" * 40, 46, "Closes on promotion: #26", "develop", "1" * 40),
)


UNRECORDED = (
    "Closes #25 and #26.\n\n## Recorded findings\n\n- scripts/x.py: a crash. Not yet filed.\n"
)


def read(*numbers: int, head: str = base.HEAD, into: str = "main", body: str = "") -> Node:
    """The range's one page into `into`, its body `body`, its closing references `numbers`."""
    page = base.page(*LINES, closes=base.refs(*numbers), head=head)
    return {**page, "baseRefName": into, "body": body}


def reads(*pages: Node | BaseException) -> mock.MagicMock:
    """A pager answering each walk with the next of `pages` in turn, an exception raised."""

    def walk(*_: object) -> object:
        nxt = next(answers)
        if isinstance(nxt, BaseException):
            raise nxt
        return iter((nxt,))

    answers = iter(pages)
    return mock.MagicMock(side_effect=walk)


def schedule(slept: list[float]) -> Callable[..., settle.Pair]:
    """A `backoff` with no clock, recording each delay it would sleep."""

    def poll(
        value: settle.Pair,
        read: Callable[[], settle.Pair],
        keep: Callable[[settle.Pair], bool],
        delays: tuple[float, ...],
    ) -> settle.Pair:
        for delay in delays:
            if not keep(value):
                break
            slept.append(delay)
            value = read()
        return value

    return poll


class TestSettle(unittest.TestCase):
    def settle(
        self, first: Node, *later: Node | BaseException, left: float = float("inf")
    ) -> tuple[Node, mock.MagicMock, list[float]]:
        """The promotion after its first read, `first`, the re-reads `later`, and `left` seconds."""
        pr = base.promotion()
        follow = reads(first, *later)
        closing.fill(pr, "o", "r", 7, follow)
        slept: list[float] = []
        settle.settle(pr, "o", "r", 7, follow, schedule(slept), lambda: left - sum(slept))
        return pr, follow, slept

    def test_a_set_filling_in_after_a_short_read_holds_nothing(self) -> None:
        """The defect this exists for: a short first read, the full set 30 seconds later."""
        pr, follow, slept = self.settle(read(25), read(25, 26))
        self.assertEqual(closing.Closing(), pr[closing.CLOSING_KEY])
        self.assertEqual([30], slept)
        self.assertEqual(2, follow.call_count)
        follow.assert_called_with(closing.Q_RANGE, "o", "r", 7, "commits")

    def test_two_reads_in_a_row_missing_the_same_issue_hold(self) -> None:
        pr, _, slept = self.settle(read(25), read(25))
        self.assertEqual(closing.Closing(((26, "#46"),)), pr[closing.CLOSING_KEY])
        self.assertEqual([30], slept)

    def test_reads_agree_on_the_pair_in_a_row_not_on_the_first(self) -> None:
        pr, _, slept = self.settle(read(), read(25), read(25))
        self.assertEqual(closing.Closing(((26, "#46"),)), pr[closing.CLOSING_KEY])
        self.assertEqual([30, 30], slept)

    def test_reads_still_disagreeing_after_five_more_are_unread_rather_than_cleared(self) -> None:
        pr, follow, slept = self.settle(read(), read(25), read(26), read(25), read(26), read(25))
        held = pr[closing.CLOSING_KEY]
        self.assertEqual(closing.Closing(why=settle.APART), held)
        self.assertEqual([30] * 5, slept)
        self.assertEqual(6, follow.call_count)

    def test_a_bound_with_no_room_for_a_full_delay_reads_unread_and_says_so(self) -> None:
        """A pair of reads closer than a full delay never counts as agreeing, however it reads."""
        for left, slept_then, calls in ((2, [], 1), (59, [30], 2)):
            with self.subTest(left=left):
                pr, follow, slept = self.settle(read(), read(25), read(25), left=left)
                self.assertEqual(closing.Closing(why=settle.CUT), pr[closing.CLOSING_KEY])
                self.assertEqual(slept_then, slept)
                self.assertEqual(calls, follow.call_count)

    def test_a_failed_or_moved_re_read_is_unread_and_ends_it(self) -> None:
        """A retarget with the head unchanged is bound too, though its range would close both."""
        for later, why in (
            (SystemExit("GraphQL failed"), "its commits could not be read: GraphQL failed"),
            (read(25, head="f" * 40), "the head moved"),
            (read(25, 26, into="release"), "retargeted"),
        ):
            with self.subTest(why=why):
                pr, follow, slept = self.settle(read(25), later)
                self.assertIn(why, pr[closing.CLOSING_KEY].why)
                self.assertEqual([30], slept)
                self.assertEqual(2, follow.call_count)

    def test_the_body_kept_is_the_one_the_kept_set_was_read_against(self) -> None:
        """A body edit adding a closing keyword can add a findings entry in the same edit."""
        pr, _, _ = self.settle(read(25, body="Closes #25."), read(25, 26, body=UNRECORDED))
        self.assertEqual(closing.Closing(), pr[closing.CLOSING_KEY])
        self.assertEqual(UNRECORDED, pr["body"])

    def test_a_failed_re_read_keeps_the_body_it_last_read_whole(self) -> None:
        pr, _, _ = self.settle(read(25, body="Closes #25."), SystemExit("GraphQL failed"))
        self.assertTrue(pr[closing.CLOSING_KEY].why)
        self.assertEqual("Closes #25.", pr["body"])

    def test_the_range_query_reads_the_base_and_the_body_beside_the_closing_set(self) -> None:
        """The pull request's own fields, not the ones each landing pull request carries."""
        own = re.search(
            r"pullRequest\(number:\$n\)\{([^{]*)closingIssuesReferences", closing.Q_RANGE
        )
        fields = set(own[1].split()) if own else set()
        self.assertLessEqual({"headRefOid", "baseRefName", "body"}, fields)

    def test_nothing_missing_or_already_unread_is_never_read_again(self) -> None:
        for first in (read(25, 26), base.page(*LINES, total=3)):
            with self.subTest(first=first["commits"]["totalCount"]):
                pr, follow, slept = self.settle(first)
                follow.assert_called_once()
                self.assertEqual([], slept)
                self.assertFalse(pr[closing.CLOSING_KEY].missing)

    def test_a_pull_request_with_no_closing_set_is_returned_as_is(self) -> None:
        pr = base.promotion(headRefName="feature/x")
        follow = mock.MagicMock()
        poll = mock.MagicMock()
        self.assertIs(pr, settle.settle(pr, "o", "r", 7, follow, poll))
        follow.assert_not_called()
        poll.assert_not_called()


class Clock:
    """A monotonic clock that only a sleep moves, so a case can read how long a run waited."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestGate(fixtures.GqlCase):
    """Through `main`, so each command's wiring, and the clock it waits on, are held too."""

    def run_main(self, follow: mock.MagicMock, *argv: str) -> tuple[int, str, Clock]:
        self.answer(base.promotion())
        clock, out = Clock(), io.StringIO()
        with (
            mock.patch.object(pr_review, "follow", follow),
            mock.patch.object(time, "monotonic", clock.monotonic),
            mock.patch.object(time, "sleep", clock.sleep),
            contextlib.redirect_stdout(out),
        ):
            code = pr_review.main([argv[0], "7", "--repo", "o/r", *argv[1:]])
        return code, out.getvalue(), clock

    def test_status_and_wait_clear_a_short_first_read(self) -> None:
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out, clock = self.run_main(reads(read(25), read(25, 26)), command)
                self.assertEqual(0, code, out)
                self.assertNotIn("CLOSING_", out)
                self.assertEqual([30], clock.slept)

    def test_a_wait_deadline_cuts_the_re_reads_and_the_set_reads_unread(self) -> None:
        """No sleep runs past `--timeout` or short of a full delay, and a cut set is unread.

        With 2 seconds left, the second read would agree with the first, and still holds nothing.
        """
        for timeout, slept in (("45", [30]), ("2", [])):
            with self.subTest(timeout=timeout):
                follow = reads(read(), read(25), read(25), read(25))
                code, out, clock = self.run_main(follow, "wait", "--timeout", timeout)
                self.assertEqual(50, code, out)
                self.assertIn(f"status={closing.UNREAD} ", out)
                self.assertIn(settle.CUT, out)
                self.assertNotIn(f"status={closing.MISSING} ", out)
                self.assertEqual(slept, clock.slept)

    def test_status_and_wait_read_the_body_the_settled_set_was_read_against(self) -> None:
        """The first read's body records nothing to hold, the settled one does."""
        for command in ("status", "wait"):
            with self.subTest(command=command):
                follow = reads(read(25, body="Closes #25."), read(25, 26, body=UNRECORDED))
                code, out, clock = self.run_main(follow, command)
                self.assertEqual(50, code, out)
                self.assertIn(f"status={findings.STATUS} ", out)
                self.assertNotIn("CLOSING_", out)
                self.assertEqual([30], clock.slept)

    def test_status_and_wait_hold_a_set_re_read_after_a_retarget(self) -> None:
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out, clock = self.run_main(
                    reads(read(25), read(25, 26, into="release")), command
                )
                self.assertEqual(50, code, out)
                self.assertIn(f"status={closing.UNREAD} ", out)
                self.assertIn("retargeted", out)
                self.assertEqual([30], clock.slept)

    def test_an_acknowledgment_read_never_waits_on_a_held_set(self) -> None:
        argv = ("comment", "--ack", "0" * 12 + "=declined", "--body", "Declined, as stated.")
        code, out, clock = self.run_main(reads(read(25), read(25, 26)), *argv)
        self.assertEqual(69, code, out)
        self.assertEqual([], clock.slept)


if __name__ == "__main__":
    unittest.main()
