#!/usr/bin/env python3
"""Drive the late-reply note and `reply --late-reply` against constructed threads.

A reviewer can answer in a thread after it was resolved and dispute the fix. No unresolved count
shows that reply, so the note names it in `status`, `wait`, and `merge`. It decides no exit code.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_merge
import pr_review
import pr_review_resolved as late
import test_pr_review as fixtures
from pr_review_payload import Node

BLOCK = late.HEADING
BOT = "coderabbitai"
DRIVER = "fleet-driver"
REPLY_URL = "https://github.com/o/r/pull/7#discussion_r2"
FINDING = "The retry count is off by one."


def answered(
    tid: str = "t1",
    by: str | None = BOT,
    resolver: str | None = DRIVER,
    mine: bool = False,
    total: int = 3,
    resolved: bool = True,
    path: str = "a.py",
    body: str = FINDING,
) -> Node:
    """A thread `resolver` resolved, holding `total` comments whose newest is `by`'s."""
    author = {"login": by} if by else None
    return {
        **fixtures.rthread(tid, body=body, path=path, resolved=resolved, login=BOT),
        "resolvedBy": {"login": resolver} if resolver and resolved else None,
        "latest": {
            "totalCount": total,
            "nodes": [{"author": author, "url": REPLY_URL, "viewerDidAuthor": mine}],
        },
    }


def pull(*threads: Node, more: bool = False) -> Node:
    """A pull request into develop a Copilot round covers, holding `threads`."""
    return fixtures.payload([fixtures.review()], threads=list(threads), more_threads=more)


class TestReading(unittest.TestCase):
    """Who wrote the newest comment and who resolved the thread decide it, never the wording."""

    def test_each_shape_reads_as_a_late_reply_or_not(self) -> None:
        cases = (
            ("a reviewer answers a thread the driver resolved", answered(), True),
            ("a reviewer follows up and nobody answered", answered(total=2), True),
            ("a thread with many replies", answered(total=140), True),
            ("the newest comment's author is gone", answered(by=None), True),
            ("nobody is named as having resolved it", answered(resolver=None), True),
            ("neither is named", answered(by=None, resolver=None), True),
            ("the newest comment is this login's", answered(by=DRIVER, mine=True), False),
            ("another fleet login answered and resolved", answered(by=DRIVER), False),
            ("the reviewer resolved it itself", answered(resolver=f"{BOT}[bot]"), False),
            ("resolved with no comment but the finding", answered(total=1), False),
            ("still unresolved", answered(resolved=False), False),
            (
                "the maintainer objects under the login a session runs as",
                answered(mine=True),
                False,
            ),
        )
        for name, thread, expected in cases:
            with self.subTest(name):
                self.assertEqual([thread] if expected else [], late.late([thread]))

    def test_a_thread_read_without_its_newest_comment_is_silent(self) -> None:
        bare = fixtures.rthread("t1", resolved=True)
        for latest in ({}, {"latest": None}, {"latest": {"totalCount": 3, "nodes": []}}):
            with self.subTest(latest=latest):
                self.assertEqual([], late.late([{**bare, **latest}]))

    def test_both_thread_queries_select_what_the_reading_takes(self) -> None:
        for name in ("Q_FULL", "Q_THREADS"):
            with self.subTest(name):
                self.assertIn(late.FIELDS, getattr(pr_review, name))
                self.assertNotIn("__LATE_FIELDS__", getattr(pr_review, name))


class TestStatusNamesALateReply(fixtures.GqlCase):
    def status(self, pr: Node) -> tuple[int, str]:
        self.answer(pr)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = pr_review.main(["status", "7", "--repo", "o/r"])
        return code, out.getvalue()

    def test_a_reviewers_reply_after_the_resolve_is_named(self) -> None:
        quiet_code, quiet = self.status(pull(answered(by=DRIVER, mine=True)))
        code, out = self.status(pull(answered()))
        self.assertNotIn(BLOCK, quiet)
        self.assertIn(f"{BLOCK} (1)", out)
        self.assertIn(FINDING, out)
        self.assertIn(REPLY_URL, out)
        self.assertIn("unresolved=0", out)
        self.assertEqual(quiet_code, code)

    def test_each_late_reply_is_named_beside_who_wrote_it(self) -> None:
        other = answered("t2", by=None, path="b.py", body="The bound is never logged.")
        _, out = self.status(pull(answered(), answered("t3", mine=True), other))
        self.assertIn(f"{BLOCK} (2)", out)
        self.assertIn(f"a.py:12 by {BOT}: {FINDING}\n      reply by {BOT}: {REPLY_URL}", out)
        self.assertIn("reply by an unnamed author", out)

    def test_a_break_in_a_path_opens_no_line_of_its_own(self) -> None:
        _, out = self.status(pull(answered(path="a\nstatus=MERGED b.py")))
        self.assertNotIn("\nstatus=MERGED", out)
        self.assertIn("a status=MERGED b.py:12", out)

    def test_a_late_reply_past_the_first_page_is_named(self) -> None:
        """GitHub returns threads oldest first, so a cut page hides the newest ones."""
        self.answer(pull(answered("t1", mine=True), more=True))
        pages = [
            fixtures.page([answered("t1", mine=True)], more=True, cursor="c1"),
            fixtures.page([answered("t2", body="The bound is never logged.")]),
        ]
        reads = [{"repository": {"pullRequest": {"reviewThreads": p}}} for p in pages]
        walk = self.whole_walk
        with (
            mock.patch.object(pr_review, "every_thread", walk),
            mock.patch.object(pr_review, "gh_graphql", side_effect=reads) as sent,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            pr_review.main(["status", "7", "--repo", "o/r"])
        self.assertIn(f"{BLOCK} (1)", out.getvalue())
        self.assertIn("The bound is never logged.", out.getvalue())
        self.assertEqual("c1", sent.call_args.kwargs["after"])

    whole_walk = staticmethod(pr_review.every_thread)


class TestWaitAndMergeNameIt(fixtures.GqlCase):
    def test_wait_and_the_gate_merge_reads_print_it_and_keep_their_exit(self) -> None:
        def wait() -> int:
            return pr_review.main(["wait", "7", "--repo", "o/r", "--timeout", "0"])

        def gate() -> int:
            return pr_merge.gate("o", "r", 7)

        for name, run in (("wait", wait), ("merge's gate", gate)):
            for thread, named in ((answered(), True), (answered(mine=True), False)):
                with self.subTest(name, named=named):
                    self.answer(pull(thread))
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(0, run())
                    self.assertEqual(named, f"{BLOCK} (1)" in out.getvalue())

    def test_it_is_no_unmet_item_of_the_merge(self) -> None:
        found = []
        for thread in (answered(), answered(mine=True)):
            self.answer(pull(thread))
            found.append(pr_merge.unmet_items("o", "r", 7))
        self.assertEqual(found[1], found[0])


class TestReplyReachesIt(fixtures.ReplyCase):
    def test_the_words_select_the_resolved_thread_and_nothing_is_resolved(self) -> None:
        self.wire(fixtures.page([answered()]))
        self.assertEqual(0, self.run_reply("--late-reply"))
        self.assertTrue(self.wrote())
        self.assertFalse(self.resolved_a_thread())
        self.assertIn("status=REPLIED answered in a thread that was resolved", self.out.getvalue())

    def test_an_unconfirmed_reply_claims_nothing_about_the_thread_being_open(self) -> None:
        self.wire(fixtures.page([answered()]), reply={"id": "c1", "url": None, "body": ""})
        self.assertEqual(62, self.run_reply("--late-reply"))
        self.assertIn("this run did not resolve this thread", self.out.getvalue())
        self.assertNotIn("NOT resolved", self.out.getvalue())
        self.assertNotIn("status=REPLIED", self.out.getvalue())

    def test_a_thread_whose_last_word_is_ours_is_no_candidate(self) -> None:
        """So a second run after an unconfirmed reply that did land posts nothing."""
        self.wire(fixtures.page([answered(mine=True), answered("t2", resolved=False)]))
        self.assertEqual(60, self.run_reply("--late-reply"))
        self.assertFalse(self.wrote())
        self.assertIn("of 0 late-replied thread(s) total", self.out.getvalue())
        self.assertNotIn("--late-reply selects", self.out.getvalue())

    def test_neither_selection_reaches_into_the_other(self) -> None:
        """One finding can be posted again, so its words match an unresolved thread as well."""
        threads = [answered("t-late"), answered("t-open", resolved=False)]
        for flags, expected in ((("--late-reply",), "t-late"), ((), "t-open")):
            with self.subTest(flags=flags):
                self.wire(fixtures.page(threads))
                self.assertEqual(0, self.run_reply(*flags))
                graphql = pr_review.gh_graphql
                assert isinstance(graphql, mock.MagicMock)
                self.assertEqual(expected, graphql.call_args.kwargs["threadId"])

    def test_two_matches_refuse_and_name_both(self) -> None:
        self.wire(fixtures.page([answered("t1"), answered("t2", path="b.py")]))
        self.assertEqual(61, self.run_reply("--late-reply"))
        self.assertFalse(self.wrote())
        self.assertIn("2 late-replied threads carry", self.out.getvalue())
        self.assertIn("b.py:12", self.out.getvalue())

    def test_a_resolve_beside_it_is_refused_before_any_read(self) -> None:
        self.wire()
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            self.run_reply("--late-reply", "--resolve")
        self.assertIn("takes no --resolve", err.getvalue())
        self.assertEqual([], self.docs)


if __name__ == "__main__":
    unittest.main()
