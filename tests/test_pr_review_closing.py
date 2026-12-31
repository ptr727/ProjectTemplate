#!/usr/bin/env python3
"""Drive the promotion's closing-set reading against constructed ranges and bodies.

A wrong answer here lets a promotion merge while an issue its range fixed stays open. Or it holds
one until its body closes an issue no change claimed. So each case pins one decision.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_closing as closing
import pr_review_side
import test_pr_review as fixtures
from pr_review_payload import Node

HEAD = fixtures.HEAD


def merged(oid: str, number: int, body: str, base: str = "develop", *parents: str) -> Node:
    """One commit in the range, child of `parents`, landed by pull request `number` with `body`."""
    return {
        "commit": {
            "oid": oid,
            "message": "Squashed subject\n\nCloses on promotion: #999",
            "parents": {"nodes": [{"oid": p} for p in parents]},
            "associatedPullRequests": {
                "nodes": [
                    {
                        "number": number,
                        "baseRefName": base,
                        "body": body,
                        "mergeCommit": {"oid": oid},
                    }
                ]
            },
        }
    }


def pushed(oid: str, message: str, *parents: str) -> Node:
    """One commit in the range that no pull request landed, a direct push, child of `parents`."""
    nodes = [{"oid": p} for p in parents]
    commit = {"oid": oid, "message": message, "parents": {"nodes": nodes}}
    return {"commit": {**commit, "associatedPullRequests": {"nodes": []}}}


def refs(*numbers: int, where: str = "o/r", total: int | None = None) -> Node:
    """The body's closing references, each issue in `where`."""
    nodes = [{"number": n, "repository": {"nameWithOwner": where}} for n in numbers]
    return {"totalCount": len(nodes) if total is None else total, "nodes": nodes}


def page(
    *nodes: Node, closes: Node | None = None, head: str = HEAD, total: int | None = None
) -> Node:
    return {
        "headRefOid": head,
        "body": "",
        "closingIssuesReferences": refs() if closes is None else closes,
        "commits": {
            "totalCount": len(nodes) if total is None else total,
            "pageInfo": {"hasNextPage": False},
            "nodes": list(nodes),
        },
    }


def promotion(**change: object) -> Node:
    """An open develop -> main promotion with a clean round on its head."""
    pr = fixtures.payload([fixtures.review()])
    return {
        **pr,
        "headRefName": "develop",
        "baseRefName": "main",
        "baseRepository": {"defaultBranchRef": {"name": "main"}},
        **change,
    }


def pager(*pages: Node) -> mock.MagicMock:
    return mock.MagicMock(side_effect=lambda *_: iter(pages))


def unasked(_: Node) -> bool:
    """The history read of a head whose name or base already decides it."""
    raise AssertionError("the head's history was read")


class TestLines(unittest.TestCase):
    def read(self, text: str) -> list[tuple[str, list[int]]]:
        return list(closing.lines(text))

    def test_each_spelling_the_range_carries_names_its_issues(self) -> None:
        for text, numbers in (
            ("Closes on promotion: #12", [12]),
            ("Closes on promotion: #12, #13", [12, 13]),
            ("Closes on promotion: #12 #13", [12, 13]),
            ("Closes on promotion: #12, #13, and #14", [12, 13, 14]),
            ("  Closes on promotion:#12.", [12]),
            ("closes on promotion: #12", [12]),
        ):
            with self.subTest(text=text):
                self.assertEqual([("closes", numbers)], self.read(text))

    def test_none_names_nothing_and_a_reference_after_it_is_prose(self) -> None:
        for text in (
            "Closes on promotion: none",
            "Closes on promotion: none. Follow-up to the review of #12.",
            "Closes on promotion:",
            "Closes on promotion: see #12",
        ):
            with self.subTest(text=text):
                self.assertEqual([("closes", [])], self.read(text))

    def test_a_line_opening_with_anything_else_is_prose(self) -> None:
        for text in (
            "- Closes on promotion: #12",
            "> Closes on promotion: #12",
            "The inert `Closes on promotion: #12` line stays inert.",
            "**Closes on promotion:** #12",
        ):
            with self.subTest(text=text):
                self.assertEqual([], self.read(text))

    def test_a_line_in_a_fence_is_an_example(self) -> None:
        body = [
            "```text",
            "Closes on promotion: #12",
            "~~~",
            "Closes on promotion: #13",
            "```",
            "Closes on promotion: #14",
            "~~~~",
            "Reopens on promotion: #15",
            "~~~~",
            "Reopens on promotion: #16",
        ]
        self.assertEqual([("closes", [14]), ("reopens", [16])], self.read("\n".join(body)))

    def test_code_and_html_are_passed_over_wherever_they_sit(self) -> None:
        for name, body in (
            ("an indented block", ["Text.", "", "    Closes on promotion: #12"]),
            (
                "a fence in a list item",
                ["- An example:", "", "  ```", "  Closes on promotion: #12", "  ```"],
            ),
            ("an HTML comment", ["<!--", "Closes on promotion: #12", "-->"]),
            (
                "a fence a line with an info string does not close",
                ["```", "``` x", "Closes on promotion: #12", "```"],
            ),
        ):
            with self.subTest(name):
                self.assertEqual([], self.read("\n".join(body)))

    def test_rows_split_as_the_parser_splits_them(self) -> None:
        text = "```\r\nCloses on promotion: #12\r\n```\rCloses on promotion: #13"
        self.assertEqual([("closes", [13])], self.read(text))


class TestOwed(unittest.TestCase):
    def test_a_merged_pull_request_is_read_from_its_body_never_its_commit(self) -> None:
        owed = closing.owed([merged("1" * 40, 45, "Fixes a thing.\n\nCloses on promotion: #25")])
        self.assertEqual({25: "#45"}, owed)

    def test_a_direct_push_is_read_from_its_message(self) -> None:
        owed = closing.owed([pushed("2" * 40, "Tune a value\n\nCloses on promotion: #31, #32")])
        self.assertEqual({31: "commit 22222222", 32: "commit 22222222"}, owed)

    def test_a_pull_request_into_another_base_leaves_the_commit_a_direct_push(self) -> None:
        node = merged("3" * 40, 45, "Closes on promotion: #25", base="feature/x")
        self.assertEqual({999: "commit 33333333"}, closing.owed([node]))

    def test_a_later_reopen_takes_the_issue_back_out(self) -> None:
        owed = closing.owed(
            [
                merged("1" * 40, 45, "Closes on promotion: #25, #26"),
                pushed("2" * 40, "Revert the fix\n\nReopens on promotion: #25"),
            ]
        )
        self.assertEqual({26: "#45"}, owed)

    def test_the_latest_change_naming_an_issue_decides(self) -> None:
        owed = closing.owed(
            [
                merged("1" * 40, 45, "Closes on promotion: #25"),
                merged("2" * 40, 46, "Reopens on promotion: #25"),
                merged("3" * 40, 47, "Closes on promotion: #25"),
            ]
        )
        self.assertEqual({25: "#47"}, owed)

    def test_a_change_closing_and_reopening_one_issue_owes_nothing(self) -> None:
        body = "Reopens on promotion: #25\nCloses on promotion: #25, #26"
        self.assertEqual({26: "#45"}, closing.owed([merged("1" * 40, 45, body)]))

    def test_a_change_with_no_line_owes_nothing(self) -> None:
        self.assertEqual({}, closing.owed([merged("1" * 40, 45, "Mentions #25 and #26.")]))


class TestRead(unittest.TestCase):
    def read(self, *pages: Node) -> closing.Closing:
        pr = promotion()
        closing.attach(pr, "o", "r", 7, pager(*pages), unasked)
        found: closing.Closing = pr[closing.CLOSING_KEY]
        return found

    def test_an_issue_the_body_leaves_out_is_missing(self) -> None:
        """The defect this module exists for: two lines in the range, a body closing neither."""
        got = self.read(
            page(
                merged("1" * 40, 45, "Closes on promotion: #25"),
                merged("2" * 40, 46, "Closes on promotion: #19", "develop", "1" * 40),
                closes=refs(34),
            )
        )
        self.assertEqual(closing.Closing(((19, "#46"), (25, "#45"))), got)

    def test_a_body_closing_each_issue_misses_none(self) -> None:
        got = self.read(page(merged("1" * 40, 45, "Closes on promotion: #25"), closes=refs(25, 34)))
        self.assertEqual(closing.Closing(), got)

    def test_a_reference_into_another_repository_closes_nothing_here(self) -> None:
        got = self.read(
            page(merged("1" * 40, 45, "Closes on promotion: #25"), closes=refs(25, where="x/y"))
        )
        self.assertEqual(((25, "#45"),), got.missing)

    def test_the_repository_is_matched_whatever_its_case(self) -> None:
        got = self.read(
            page(merged("1" * 40, 45, "Closes on promotion: #25"), closes=refs(25, where="O/R"))
        )
        self.assertEqual(closing.Closing(), got)

    def test_a_range_paged_over_two_reads_is_read_whole(self) -> None:
        first = page(merged("1" * 40, 45, "Closes on promotion: #25"), total=2)
        second = page(
            merged("2" * 40, 46, "Closes on promotion: #26", "develop", "1" * 40), total=2
        )
        self.assertEqual(((25, "#45"), (26, "#46")), self.read(first, second).missing)

    def test_a_range_out_of_history_order_is_read_in_it(self) -> None:
        """A later close listed before an earlier reopen would otherwise owe nothing."""
        reopen = merged("1" * 40, 45, "Reopens on promotion: #9")
        close = merged("2" * 40, 46, "Closes on promotion: #9", "develop", "1" * 40)
        for pages in ((page(close, reopen),), (page(close, total=2), page(reopen, total=2))):
            with self.subTest(pages=len(pages)):
                self.assertEqual(closing.Closing(((9, "#46"),)), self.read(*pages))

    def test_a_cut_listed_by_date_reads_whole(self) -> None:
        """GitHub lists such a cut by date, so a commit can follow a merge it is no child of."""
        first = merged("1" * 40, 45, "Closes on promotion: #25")
        merge = pushed("2" * 40, "Merge develop into the cut", "a" * 40, "1" * 40)
        second = merged("3" * 40, 46, "Closes on promotion: #26", "develop", "1" * 40)
        again = pushed("4" * 40, "Merge develop into the cut", "2" * 40, "3" * 40)
        got = self.read(page(first, merge, second, again))
        self.assertEqual(closing.Closing(((25, "#45"), (26, "#46"))), got)

    def test_a_merge_listed_before_its_second_parent_reads_after_it(self) -> None:
        """The merge's reopen is the newer line, so a walk by first parents alone would owe #9."""
        close = merged("1" * 40, 45, "Closes on promotion: #9")
        merge = pushed("2" * 40, "Merge develop\n\nReopens on promotion: #9", "a" * 40, "1" * 40)
        self.assertEqual(closing.Closing(), self.read(page(merge, close)))

    def test_each_partial_read_is_unread_rather_than_clear(self) -> None:
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        octopus = pushed("2" * 40, "Merge three", "a" * 40, "b" * 40)
        octopus["commit"]["parents"]["totalCount"] = 3
        for pages, why in (
            ((page(line, head="f" * 40),), "the head moved"),
            ((page(line, total=251),), "cut short at 1 of 251"),
            ((page(line, closes=refs(25, total=101)),), "run past one page"),
            ((), "no page of its commits carried"),
            (({**page(line), "closingIssuesReferences": None},), "no page of its commits carried"),
            ((page({"commit": {"oid": "2" * 40}}),), "no whole parent list"),
            ((page(octopus),), "no whole parent list"),
            ((page(merged("1" * 40, 45, "", "develop", "1" * 40)),), "admit no order"),
        ):
            with self.subTest(why=why):
                got = self.read(*pages)
                self.assertEqual((), got.missing)
                self.assertIn(why, got.why)


class TestAttach(unittest.TestCase):
    def test_an_open_promotion_is_walked(self) -> None:
        pr = promotion()
        follow = pager(page(merged("1" * 40, 45, "Closes on promotion: #25")))
        self.assertIs(pr, closing.attach(pr, "o", "r", 7, follow, unasked))
        follow.assert_called_once_with(closing.Q_RANGE, "o", "r", 7, "commits")
        self.assertEqual(((25, "#45"),), pr[closing.CLOSING_KEY].missing)

    def test_nothing_but_an_open_promotion_is_walked(self) -> None:
        """Each but the first is settled off the payload, so its history is never read."""
        trunk = {"defaultBranchRef": {"name": "develop"}}
        for change, asked in (
            ({"headRefName": "feature/x"}, 1),
            ({"headRefName": "feature/x", "baseRefName": "develop"}, 0),
            ({"headRefName": "feature/x", "baseRefName": "develop", "baseRepository": trunk}, 0),
            ({"baseRefName": "develop"}, 0),
            ({"state": "MERGED"}, 0),
            ({"state": "CLOSED"}, 0),
            ({"baseRepository": {"defaultBranchRef": {"name": "trunk"}}}, 0),
            ({"headRefName": "promote/develop-to-main", "state": "CLOSED"}, 0),
        ):
            with self.subTest(change=change):
                pr = promotion(**change)
                follow, carries = pager(), mock.MagicMock(return_value=False)
                self.assertIs(pr, closing.attach(pr, "o", "r", 7, follow, carries))
                follow.assert_not_called()
                self.assertEqual(asked, carries.call_count)
                self.assertNotIn(closing.CLOSING_KEY, pr)

    def test_a_head_whose_history_was_not_read_is_unread(self) -> None:
        pr = promotion(headRefName="promote/resync-example")
        follow = pager()
        carries = mock.MagicMock(side_effect=SystemExit("the comparison did not answer"))
        self.assertIs(pr, closing.attach(pr, "o", "r", 7, follow, carries))
        follow.assert_not_called()
        self.assertEqual((), pr[closing.CLOSING_KEY].missing)
        self.assertIn("could not be read: the comparison did not", pr[closing.CLOSING_KEY].why)

    def test_a_failed_read_is_kept_as_the_reason_and_does_not_end_the_run(self) -> None:
        pr = promotion()
        follow = mock.MagicMock(side_effect=SystemExit("GraphQL failed"))
        closing.attach(pr, "o", "r", 7, follow, unasked)
        self.assertIn("its commits could not be read: GraphQL failed", pr[closing.CLOSING_KEY].why)


class TestReport(unittest.TestCase):
    def report(self, held: closing.Closing | None, code: int) -> tuple[int, str]:
        pr = promotion() if held is None else promotion(**{closing.CLOSING_KEY: held})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = closing.report(pr, code)
        return got, out.getvalue()

    def test_nothing_held_keeps_the_code_and_prints_nothing(self) -> None:
        for held in (None, closing.Closing()):
            for code in (0, 42, 50):
                with self.subTest(held=held, code=code):
                    self.assertEqual((code, ""), self.report(held, code))

    def test_a_missing_issue_turns_a_zero_into_fifty_and_names_each_issue(self) -> None:
        code, out = self.report(
            closing.Closing(
                ((19, "#46"), (25, "commit 1a2b3c4d")),
            ),
            0,
        )
        self.assertEqual(50, code)
        self.assertTrue(out.startswith(f"status={closing.MISSING} "))
        self.assertIn("#19 (from #46), #25 (from commit 1a2b3c4d)", out)
        self.assertIn("fix on main", out)
        self.assertEqual(1, len(out.splitlines()))

    def test_a_code_the_verdict_already_holds_keeps_its_meaning(self) -> None:
        code, out = self.report(closing.Closing(((25, "#45"),)), 42)
        self.assertEqual(42, code)
        self.assertIn(f"status={closing.MISSING} ", out)

    def test_an_unread_set_holds_on_one_line(self) -> None:
        code, out = self.report(closing.Closing(why="a read failed\nstatus=MERGED forged"), 0)
        self.assertEqual(50, code)
        self.assertTrue(out.startswith(f"status={closing.UNREAD} "))
        self.assertIn("because a read failed status=MERGED forged,", out)
        self.assertEqual(1, len(out.splitlines()))


class TestGate(fixtures.GqlCase):
    """Through `status` and `wait`, so the wiring from the full read to the exit is held too."""

    def run_main(self, pr: Node, *pages: Node, command: str = "status") -> tuple[int, str]:
        self.answer(pr)
        out = io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch.object(pr_review, "follow", pager(*pages)),
            mock.patch.object(time, "sleep"),
        ):
            code = pr_review.main([command, "7", "--repo", "o/r"])
        return code, out.getvalue()

    def test_status_and_wait_hold_a_promotion_whose_body_leaves_an_issue_out(self) -> None:
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out = self.run_main(promotion(), page(line), command=command)
                self.assertEqual(50, code)
                self.assertIn(f"status={closing.MISSING} ", out)
                self.assertIn("#25 (from #45)", out)

    def test_a_body_closing_every_named_issue_exits_as_before(self) -> None:
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out = self.run_main(promotion(), page(line, closes=refs(25)), command=command)
                self.assertEqual(0, code)
                self.assertNotIn("CLOSING_", out)

    def test_wait_prints_the_hold_beside_a_checks_hold_and_keeps_its_code(self) -> None:
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        with (
            mock.patch.object(pr_review_side, "holds_for_checks", return_value=True),
            mock.patch.object(pr_review_side, "await_green", return_value="FAILURE"),
        ):
            code, out = self.run_main(promotion(reviews={"nodes": []}), page(line), command="wait")
        self.assertEqual(40, code, out)
        self.assertIn("status=CHECKS_BEFORE_REVIEW ", out)
        self.assertIn(f"status={closing.MISSING} ", out)

    def test_a_close_listed_before_an_older_reopen_still_holds(self) -> None:
        reopen = merged("1" * 40, 45, "Reopens on promotion: #9")
        close = merged("2" * 40, 46, "Closes on promotion: #9", "develop", "1" * 40)
        code, out = self.run_main(promotion(), page(close, reopen))
        self.assertEqual(50, code)
        self.assertIn(f"status={closing.MISSING} ", out)
        self.assertIn("#9 (from #46)", out)

    def history(
        self, shared: str | None, held: str = "", refs: str | None = '["refs/heads/develop"]'
    ) -> list[str]:
        """Answer the history reads, None as a failed one, and return each path as it is asked.

        `shared` is the head's merge base with `develop`, "" for a comparison GitHub answers as
        absent. `held` is how the default branch compares to it, and `refs` the branches named
        `develop...`. Each read answers only for its exact path and filter, so one naming another
        commit than the head or that merge base reads as failed.
        """
        asked: list[str] = []
        compared = f"repos/o/r/compare/develop...{HEAD}?per_page=1"
        answers = {
            (compared, "[.merge_base_commit.sha]"): json.dumps([shared]) if shared else None,
            ("repos/o/r/git/matching-refs/heads/develop", "[.[].ref]"): refs,
            (f"repos/o/r/compare/{shared}...main", ".status"): held or None,
        }

        def rest(path: str, jq: str = "", *_: object) -> subprocess.CompletedProcess[str]:
            asked.append(path)
            answer = answers.get((path, jq))
            if answer is not None:
                return subprocess.CompletedProcess([], 0, answer, "")
            absent = shared == "" and path == compared
            said = "gh: Not Found (HTTP 404)" if absent else "gh: Bad Gateway (HTTP 502)"
            return subprocess.CompletedProcess([], 1, "", said)

        self.enterContext(mock.patch.object(pr_review, "gh_rest", side_effect=rest))
        return asked

    def test_status_and_wait_hold_a_cut_under_any_branch_name(self) -> None:
        """Its merge base with `develop` is a commit `main` lacks, whatever the branch is called."""
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        self.history("e" * 40, "diverged")
        for branch in ("promote/resync-example", "promote/develop-to-main"):
            for command in ("status", "wait"):
                with self.subTest(branch=branch, command=command):
                    cut = promotion(headRefName=branch)
                    code, out = self.run_main(cut, page(line), command=command)
                    self.assertEqual(50, code, out)
                    self.assertIn(f"status={closing.MISSING} ", out)
                    self.assertIn("#25 (from #45)", out)

    def test_a_cut_closing_every_named_issue_holds_nothing(self) -> None:
        line = merged("1" * 40, 45, "Closes on promotion: #25")
        self.history("e" * 40, "behind")
        cut = promotion(headRefName="promote/resync-example")
        code, out = self.run_main(cut, page(line, closes=refs(25)))
        self.assertEqual(0, code, out)
        self.assertNotIn("CLOSING_", out)

    def test_a_branch_cut_from_the_default_branch_owes_nothing(self) -> None:
        bump = promotion(headRefName="dependabot/uv/example-1.2.3")
        for shared, held, listed in (
            ("d" * 40, "ahead", None),
            ("d" * 40, "identical", None),
            ("", "", "[]"),
            ("", "", '["refs/heads/develop-old"]'),
        ):
            for command in ("status", "wait"):
                with self.subTest(shared=shared, held=held, listed=listed, command=command):
                    self.history(shared, held, listed)
                    code, out = self.run_main(bump, command=command)
                    self.assertEqual(0, code, out)
                    self.assertNotIn("CLOSING_", out)

    def test_a_head_whose_history_does_not_answer_holds_as_unread(self) -> None:
        """A failed read never says that no closing set is owed, whichever read failed."""
        cut = promotion(headRefName="promote/resync-example")
        branch = '["refs/heads/develop"]'
        for shared, held, listed in (
            (None, "ahead", branch),
            (None, "ahead", None),
            ("e" * 40, "", branch),
            ("", "ahead", branch),
            ("", "ahead", None),
            ("", "ahead", "{}"),
        ):
            for command in ("status", "wait"):
                with self.subTest(shared=shared, held=held, listed=listed, command=command):
                    self.history(shared, held, listed)
                    code, out = self.run_main(cut, command=command)
                    self.assertEqual(50, code, out)
                    self.assertIn(f"status={closing.UNREAD} ", out)

    def test_a_pull_request_into_develop_costs_no_history_read(self) -> None:
        asked = self.history("e" * 40, "diverged")
        feature = promotion(headRefName="feature/x", baseRefName="develop")
        for command in ("status", "wait"):
            with self.subTest(command=command):
                self.assertNotIn("CLOSING_", self.run_main(feature, command=command)[1])
        self.assertEqual([], [path for path in asked if "compare" in path or "refs" in path])

    def test_a_feature_pull_request_is_never_read(self) -> None:
        code, out = self.run_main(fixtures.payload([fixtures.review()]))
        self.assertEqual(0, code)
        self.assertNotIn("CLOSING_", out)


if __name__ == "__main__":
    unittest.main()
