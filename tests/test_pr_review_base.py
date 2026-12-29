#!/usr/bin/env python3
"""Drive the target-moved advisory against constructed payloads, and through `status`.

Two pull requests can each meet the Merge Gate and still leave their target failing once both
merge. That happens where the second one's checks ran before the first one landed. Each case pins
one reading. The moved case prints, every other case stays silent, and no case changes an exit code.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_base as base
import test_pr_review as fixtures
from pr_review_payload import Node

RAN = "b" * 40
NOW = "c" * 40


def targeted(ran: str | None, now: str | None, state: str = "OPEN") -> Node:
    """A pull request payload whose checks ran against `ran` while the target's head is `now`."""
    pr = {**fixtures.payload([fixtures.review()]), "state": state}
    if ran is not None:
        pr["baseRefOid"] = ran
    if now is not None:
        pr["baseRef"] = {"target": {"oid": now}}
    return pr


def printed(pr: Node, code: int) -> tuple[int, str]:
    """What `report_moved` returns for `code`, and what it printed."""
    with contextlib.redirect_stdout(io.StringIO()) as out:
        returned = base.report_moved(pr, code)
    return returned, out.getvalue()


class TestMoved(unittest.TestCase):
    """The advisory reads the two commits and nothing else."""

    def test_a_target_that_moved_names_both_commits_and_the_range(self) -> None:
        line = base.moved_line(targeted(RAN, NOW))
        self.assertTrue(line.startswith(f"note: {base.MOVED} develop moved from "), line)
        self.assertIn(f"from {RAN[:12]} to {NOW[:12]}", line)
        self.assertIn(f"`git log --oneline {RAN[:12]}..{NOW[:12]}`", line)
        self.assertIn("decides no exit code and holds no merge", line)

    def test_a_target_that_did_not_move_prints_nothing(self) -> None:
        self.assertIsNone(base.moved(targeted(RAN, RAN)))
        self.assertEqual("", base.moved_line(targeted(RAN, RAN)))

    def test_a_pull_request_no_longer_open_prints_nothing(self) -> None:
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                self.assertIsNone(base.moved(targeted(RAN, NOW, state)))

    def test_a_commit_the_payload_does_not_carry_prints_nothing(self) -> None:
        deleted = {**targeted(RAN, None), "baseRef": None}
        for pr in (targeted(None, NOW), targeted(RAN, None), targeted("", NOW), deleted):
            with self.subTest(pr={k: pr.get(k) for k in ("baseRefOid", "baseRef")}):
                self.assertIsNone(base.moved(pr))

    def test_an_unnamed_target_branch_still_reads(self) -> None:
        pr = {**targeted(RAN, NOW), "baseRefName": None}
        self.assertIn("the target branch moved from", base.moved_line(pr))


class TestReportKeepsTheCode(unittest.TestCase):
    """The line is an advisory, so every code passes through as it came."""

    def test_the_code_is_returned_as_it_came_whether_or_not_it_prints(self) -> None:
        for pr, prints in ((targeted(RAN, NOW), True), (targeted(RAN, RAN), False)):
            for code in (0, 42, 50):
                with self.subTest(prints=prints, code=code):
                    returned, out = printed(pr, code)
                    self.assertEqual(code, returned)
                    self.assertEqual(prints, base.MOVED in out)


class TestStatus(fixtures.GqlCase):
    """`status` reads the two commits on its own query and prints the line after the digest."""

    def status(self, pr: Node) -> tuple[int, str]:
        self.answer(pr)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = pr_review.main(["status", "7", "--repo", "o/r"])
        return code, out.getvalue()

    def test_the_full_read_asks_for_both_commits(self) -> None:
        query = " ".join(pr_review.Q_FULL.split())
        self.assertIn("baseRefOid", query)
        self.assertIn("baseRef{ target{ oid } }", query)

    def test_status_prints_the_advisory_after_the_digest_with_the_same_exit(self) -> None:
        still_code, still_out = self.status(targeted(RAN, RAN))
        moved_code, moved_out = self.status(targeted(RAN, NOW))
        self.assertEqual(still_code, moved_code)
        self.assertNotIn(base.MOVED, still_out)
        self.assertIn(f"note: {base.MOVED} develop moved", moved_out)
        self.assertLess(moved_out.index("pr=7"), moved_out.index(base.MOVED))


if __name__ == "__main__":
    unittest.main()
