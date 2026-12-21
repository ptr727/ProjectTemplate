#!/usr/bin/env python3
"""Drive the closing set's re-read against constructed reads that fill in, agree, or never settle.

A wrong answer here holds a promotion on a set GitHub had not finished filling, asking for a body
edit the body does not need. Or it clears one on a read that never settled. So each case pins one
decision, and none sleeps, since the pause is handed in.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_closing as closing
import pr_review_settle as settle
import test_pr_review_closing as base

LINES = (
    base.merged("1" * 40, 45, "Closes on promotion: #25"),
    base.merged("2" * 40, 46, "Closes on promotion: #26", "develop", "1" * 40),
)


def read(*numbers: int, head: str = base.HEAD) -> dict:
    """The range's one page, its body closing `numbers`."""
    return base.page(*LINES, closes=base.refs(*numbers), head=head)


def reads(*pages: dict | BaseException) -> mock.MagicMock:
    """A pager answering each walk with the next of `pages` in turn, an exception raised."""

    def walk(*_: object) -> object:
        nxt = next(answers)
        if isinstance(nxt, BaseException):
            raise nxt
        return iter((nxt,))

    answers = iter(pages)
    return mock.MagicMock(side_effect=walk)


class TestSettle(unittest.TestCase):
    def settle(
        self, first: dict, *later: dict | BaseException
    ) -> tuple[dict, mock.MagicMock, list]:
        """The promotion after its first read, `first`, and the re-reads `later`."""
        pr = base.promotion()
        follow = reads(first, *later)
        closing.attach(pr, "o", "r", 7, follow)
        slept: list[float] = []
        settle.settle(pr, "o", "r", 7, follow, slept.append)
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
        self.assertEqual((), held.missing)
        self.assertIn("no two reads in a row", held.why)
        self.assertEqual([30] * 5, slept)
        self.assertEqual(6, follow.call_count)

    def test_a_failed_or_moved_re_read_is_unread_and_ends_it(self) -> None:
        for later, why in (
            (SystemExit("GraphQL failed"), "its commits could not be read: GraphQL failed"),
            (read(25, head="f" * 40), "the head moved"),
        ):
            with self.subTest(why=why):
                pr, follow, slept = self.settle(read(25), later)
                self.assertIn(why, pr[closing.CLOSING_KEY].why)
                self.assertEqual([30], slept)
                self.assertEqual(2, follow.call_count)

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
        pause = mock.MagicMock()
        self.assertIs(pr, settle.settle(pr, "o", "r", 7, follow, pause))
        follow.assert_not_called()
        pause.assert_not_called()


class TestGate(base.fixtures.GqlCase):
    """Through `status`, so the full read's wiring and its injected sleep are held too."""

    def test_status_clears_a_short_first_read_and_sleeps_the_schedule(self) -> None:
        self.answer(base.promotion())
        with (
            mock.patch.object(pr_review, "follow", reads(read(25), read(25, 26))),
            mock.patch.object(pr_review.time, "sleep") as sleep,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = pr_review.main(["status", "7", "--repo", "o/r"])
        self.assertEqual(0, code)
        sleep.assert_called_once_with(30)


if __name__ == "__main__":
    unittest.main()
