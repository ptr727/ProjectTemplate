#!/usr/bin/env python3
"""Drive pr_merge's gate-then-merge against crafted reads, so no case reaches GitHub or merges.

Every GraphQL read is answered from a queue, and the gate is `wait`'s own exit stubbed per case.
The merge call is recorded rather than run. `pr_review.py merge` forwards here, and the cases
calling `pr_review.main` hold that forward.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import gh_graphql as shared
import handoff
import pr_cleanup
import pr_merge
import pr_merge_send
import pr_review
import pr_review_answers as answers
import pr_review_payload
import pr_review_policy
import pr_review_rounds
import pr_review_routes as routes
import test_pr_review as fixtures
from pr_review_payload import Node

_POLICY_PATCH = mock.patch.object(
    pr_review_policy, "policy_for", return_value=pr_review_policy.load_default()
)


def setUpModule() -> None:
    """Have every case read the hub default policy unless it patches its own.

    So no case reaches for a contents API read it never staged. The default states the behavior
    the gate had before policies.
    """
    _POLICY_PATCH.start()


def tearDownModule() -> None:
    _POLICY_PATCH.stop()


HEAD = fixtures.HEAD
MOVED = "b" * 40
SQUASH = "c" * 40
REAL_GATE = pr_merge.gate
REAL_UNMET = pr_merge.unmet_items
REAL_PENDING = pr_merge.pending


def target(**overrides: object) -> Node:
    """An open pull request into `develop` from a head in example/repo, every field overridable."""
    pr: dict[str, object] = {
        "state": "OPEN",
        "isDraft": False,
        "baseRefName": "develop",
        "headRefName": "feature/example",
        "headRefOid": HEAD,
        "mergeCommit": None,
        "headRepository": {"nameWithOwner": "example/repo"},
    }
    pr.update(overrides)
    return pr


MERGED = target(state="MERGED", mergeCommit={"oid": SQUASH})


class MergeCase(unittest.TestCase):
    """Run `merge` with each read, the gate, the merge call, and the cleanup answered here."""

    def setUp(self) -> None:
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(mock.patch.object(pr_review, "origin_owner", return_value="example"))
        cleanup = pr_cleanup
        self.registry = self.enterContext(
            mock.patch.object(handoff, "registry", return_value=("example", {"repo"}))
        )
        self.enterContext(mock.patch.object(cleanup, "DELETE_SETTLE_DELAYS", ()))
        self.rules = self.enterContext(mock.patch.object(cleanup, "branch_rules", return_value=[]))
        self.reads: list[object] = []
        self.calls: list[list[str]] = []
        self.default = "main"
        self.gate = self.enterContext(mock.patch.object(pr_merge, "gate", return_value=0))
        self.unmet = self.enterContext(
            mock.patch.object(pr_merge, "unmet_items", return_value=(HEAD, []))
        )
        self.pending = self.enterContext(
            mock.patch.object(pr_merge, "pending", return_value="pending=none")
        )
        self.cleanup = self.enterContext(mock.patch.object(pr_cleanup, "cleanup", return_value=0))
        self.enterContext(mock.patch.object(pr_cleanup, "cleanup_primary", return_value="/primary"))
        self.merge_rc = 0
        self.merge_err = "merge answer"

        def fake_read(query: str, variables: Node, **_: object) -> shared.Response:
            self.assertIs(pr_cleanup.Q_CLEANUP_TARGET, query)
            answer = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
            if isinstance(answer, Exception):
                raise answer
            repository = {"defaultBranchRef": {"name": self.default}, "pullRequest": answer}
            return shared.Response({"repository": repository}, [])

        def fake_run(argv: list[str], *_: object, **__: object) -> subprocess.CompletedProcess[str]:
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, self.merge_rc, "", self.merge_err)

        self.request = self.enterContext(
            mock.patch.object(shared, "request", side_effect=fake_read)
        )
        self.enterContext(mock.patch.object(pr_review, "_run", side_effect=fake_run))

    def run_merge(self, *reads: object, extra: tuple[str, ...] = ()) -> int:
        self.reads = list(reads)
        return pr_review.main(["merge", "123", "--repo", "example/repo", *extra])

    def assert_not_merged(self) -> None:
        self.assertEqual([], self.calls)
        self.cleanup.assert_not_called()


class TestMergeCallHost(unittest.TestCase):
    def test_the_merge_runs_on_github_com_whatever_host_was_exported(self) -> None:
        """`--repo OWNER/REPO` names no host, so `gh` would take GH_HOST's for the write."""
        hosts: list[str] = []

        def run(
            argv: list[str], timeout: float, **options: Any
        ) -> subprocess.CompletedProcess[str]:
            hosts.append(options["env"]["GH_HOST"])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with (
            mock.patch.dict(os.environ, {"GH_HOST": "ghe.example.invalid"}),
            mock.patch.object(pr_review, "run_with_deadline", run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(pr_merge_send.merge_call("example/repo", 123, HEAD), 0)
        self.assertEqual(hosts, ["github.com"])


class TestRefusals(MergeCase):
    def test_a_main_base_is_refused_and_named_as_the_promotion_skill(self) -> None:
        self.assertEqual(1, self.run_merge(target(baseRefName="main")))
        self.assertIn("status=REFUSED", self.out.getvalue())
        self.assertIn("`merge-and-release`", self.out.getvalue())
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_an_unusable_checkout_is_refused_before_any_merge(self) -> None:
        refused = pr_cleanup.CleanupRefused("BAD_CHECKOUT", "not a git checkout")
        with mock.patch.object(pr_cleanup, "cleanup_primary", side_effect=refused):
            code = self.run_merge(target(), extra=("--cleanup", "--checkout", "/nowhere"))
        self.assertEqual(1, code)
        self.assertIn("status=BAD_CHECKOUT nothing was merged", self.out.getvalue())
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_head_other_than_the_expected_one_is_refused_before_the_gate(self) -> None:
        """A head pushed after the go-ahead's read is one nobody approved, so nothing gates it."""
        code = self.run_merge(target(headRefOid=MOVED), extra=("--expect-head", HEAD))
        self.assertEqual(1, code)
        self.assertIn(
            f"status=HEAD_NOT_EXPECTED nothing was merged: #123 on example/repo is at {MOVED}, "
            f"not {HEAD}",
            self.out.getvalue(),
        )
        self.assertEqual("next=maintainer", self.out.getvalue().splitlines()[-1])
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_another_base_is_refused(self) -> None:
        self.assertEqual(1, self.run_merge(target(baseRefName="release")))
        self.assertIn("its base is 'release', not 'develop'", self.out.getvalue())
        self.assert_not_merged()

    def test_a_head_in_a_fork_is_refused(self) -> None:
        fork = target(headRepository={"nameWithOwner": "someone/repo"})
        self.assertEqual(1, self.run_merge(fork))
        self.assertIn("its head lives in someone/repo", self.out.getvalue())
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_deleted_head_repository_is_refused(self) -> None:
        self.assertEqual(1, self.run_merge(target(headRepository=None)))
        self.assertIn("its head lives in no repository", self.out.getvalue())
        self.assert_not_merged()

    def test_a_draft_is_refused(self) -> None:
        self.assertEqual(1, self.run_merge(target(isDraft=True)))
        self.assertIn("it is a draft", self.out.getvalue())
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_closed_pull_request_is_refused(self) -> None:
        self.assertEqual(1, self.run_merge(target(state="CLOSED")))
        self.assertIn("it reads CLOSED, not OPEN", self.out.getvalue())
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_foreign_owner_is_refused_before_any_read(self) -> None:
        with mock.patch.object(pr_review, "origin_owner", return_value="acme"):
            self.assertEqual(64, self.run_merge(target()))
        self.assertIn("status=OUT_OF_SCOPE nothing was merged", self.out.getvalue())
        self.request.assert_not_called()
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_repository_outside_the_registry_owner_is_refused_before_any_read(self) -> None:
        """The scope `cleanup` checks, so a `--cleanup` after a landed merge cannot refuse on it."""
        self.registry.return_value = ("someone", {"repo"})
        self.assertEqual(1, self.run_merge(target(), extra=("--cleanup",)))
        self.assertIn(
            "status=REFUSED nothing was merged, refused by handoff.py", self.out.getvalue()
        )
        self.request.assert_not_called()
        self.assert_not_merged()

    def test_an_unreadable_registry_is_unread_before_any_read(self) -> None:
        self.registry.side_effect = handoff.Execution("no registry")
        self.assertEqual(2, self.run_merge(target()))
        self.assertIn("status=UNREAD nothing was merged: no registry", self.out.getvalue())
        self.request.assert_not_called()
        self.assert_not_merged()

    def test_a_permanent_head_branch_is_refused(self) -> None:
        """A `main -> develop` pull request is a sync, never a squash into develop."""
        self.default = "trunk"
        for branch in ("main", "develop", "trunk"):
            with self.subTest(branch=branch):
                self.assertEqual(1, self.run_merge(target(headRefName=branch)))
                self.assertIn(
                    f"its head branch {branch!r} is a permanent branch", self.out.getvalue()
                )
                self.gate.assert_not_called()
                self.assert_not_merged()

    def test_no_branch_rule_is_read_before_the_merge(self) -> None:
        """The fleet's rulesets cover only the permanent branches, which are refused by name."""
        self.assertEqual(0, self.run_merge(target(), target(), MERGED))
        self.rules.assert_not_called()

    def test_an_unanswered_first_read_is_unread_rather_than_refused(self) -> None:
        unread = shared.GraphQLError("gh graphql failed rc=1")
        self.assertEqual(2, self.run_merge(unread))
        self.assertIn("status=UNREAD nothing was merged", self.out.getvalue())
        self.assert_not_merged()


class TestGate(MergeCase):
    def test_a_gate_not_met_returns_its_code_and_never_merges(self) -> None:
        for code in (30, 41, 46, 49, 50):
            with self.subTest(code=code):
                self.gate.return_value = code
                self.assertEqual(code, self.run_merge(target()))
                self.assertIn(f"Merge Gate read above exited {code}", self.out.getvalue())
                self.assertIn("pending=none\nnext=", self.out.getvalue())
                self.assert_not_merged()

    def test_a_gate_read_that_ends_the_run_is_unread(self) -> None:
        self.gate.side_effect = SystemExit("gh graphql failed rc=1")
        self.assertEqual(2, self.run_merge(target()))
        self.assertIn("a read for the gate did not answer", self.out.getvalue())
        self.assert_not_merged()

    def test_a_head_moved_while_the_gate_read_refuses(self) -> None:
        self.assertEqual(1, self.run_merge(target(), target(headRefOid=MOVED)))
        self.assertIn(
            f"status=HEAD_MOVED nothing was merged: #123 on example/repo is at {MOVED}",
            self.out.getvalue(),
        )
        self.assert_not_merged()

    def test_a_head_moved_off_the_expected_one_while_the_gate_read_refuses_for_the_maintainer(
        self,
    ) -> None:
        code = self.run_merge(target(), target(headRefOid=MOVED), extra=("--expect-head", HEAD))
        self.assertEqual(1, code)
        self.assertIn(
            f"status=HEAD_NOT_EXPECTED nothing was merged: #123 on example/repo is at {MOVED}",
            self.out.getvalue(),
        )
        self.assertNotIn("HEAD_MOVED", self.out.getvalue())
        self.assertEqual("next=maintainer", self.out.getvalue().splitlines()[-1])
        self.assert_not_merged()

    def refuse_awaiting_a_pass(self, *_: object) -> int:
        """A gate refusal whose own line routes to `redrive`, as `wait` prints on a pushed head."""
        print(f"status=AWAITING_LOCAL_PASS no local pass attests the head {MOVED}")
        return 46

    def test_a_head_pushed_while_an_expected_head_s_gate_refuses_is_the_maintainer_s(self) -> None:
        """The gate fails on a head no go-ahead named, so its redrive would review that head."""
        self.gate.side_effect = self.refuse_awaiting_a_pass
        code = self.run_merge(target(), target(headRefOid=MOVED), extra=("--expect-head", HEAD))
        self.assertEqual(1, code)
        out = self.out.getvalue()
        self.assertIn("status=AWAITING_LOCAL_PASS", out)
        self.assertIn(
            f"status=HEAD_NOT_EXPECTED nothing was merged: #123 on example/repo is at {MOVED}, "
            f"not {HEAD}, after the gate refused",
            out,
        )
        self.assertEqual("next=maintainer", out.splitlines()[-1])
        self.assert_not_merged()

    def test_an_expected_head_still_in_place_keeps_the_gate_s_code_and_route(self) -> None:
        self.gate.side_effect = self.refuse_awaiting_a_pass
        self.assertEqual(46, self.run_merge(target(), extra=("--expect-head", HEAD)))
        self.assertNotIn("HEAD_NOT_EXPECTED", self.out.getvalue())
        self.assertEqual("next=redrive", self.out.getvalue().splitlines()[-1])
        self.assertEqual(2, self.request.call_count)
        self.assert_not_merged()

    def test_an_unanswered_head_read_after_the_gate_refused_is_unread_not_unmoved(self) -> None:
        self.gate.side_effect = self.refuse_awaiting_a_pass
        unread = shared.GraphQLError("gh graphql failed rc=1")
        self.assertEqual(2, self.run_merge(target(), unread, extra=("--expect-head", HEAD)))
        out = self.out.getvalue()
        self.assertIn("status=UNREAD nothing was merged: reading the head after the gate", out)
        self.assertEqual("next=retry", out.splitlines()[-1])
        self.assert_not_merged()

    def test_a_gate_refusal_with_no_expected_head_reads_no_head_again(self) -> None:
        self.gate.side_effect = self.refuse_awaiting_a_pass
        self.assertEqual(46, self.run_merge(target(), target(headRefOid=MOVED)))
        self.assertEqual("next=redrive", self.out.getvalue().splitlines()[-1])
        self.assertEqual(1, self.request.call_count)
        self.assert_not_merged()

    def test_a_pull_request_merged_while_the_gate_read_refuses(self) -> None:
        """`wait` exits as `status` does on a merged pull request, so a 0 there is no gate met."""
        self.assertEqual(1, self.run_merge(target(), MERGED))
        self.assertIn("it reads MERGED, not OPEN", self.out.getvalue())
        self.assert_not_merged()

    def test_a_merged_pull_request_is_named_before_any_unmet_item(self) -> None:
        """A peer merge during the gate reads as merged rather than as items a dead head lacks."""
        self.unmet.return_value = (HEAD, [("MERGE_NOT_CLEAN", "the merge state reads UNKNOWN")])
        self.assertEqual(1, self.run_merge(target(), MERGED))
        self.assertIn("it reads MERGED, not OPEN", self.out.getvalue())
        self.assertNotIn("MERGE_NOT_CLEAN", self.out.getvalue())
        self.unmet.assert_not_called()
        self.assert_not_merged()

    def test_the_gate_is_waits_own_and_requests_nothing(self) -> None:
        seen: list[tuple[argparse.Namespace, bool]] = []

        def fake_wait(
            owner: str, repo: str, a: argparse.Namespace, may_request: bool = True
        ) -> int:
            seen.append((a, may_request))
            return 0

        with mock.patch.object(pr_review, "run_wait", fake_wait):
            self.assertEqual(0, REAL_GATE("example", "repo", 123))
        ((a, may_request),) = seen
        self.assertFalse(may_request)
        self.assertFalse(a.request)
        self.assertEqual(pr_merge.GATE_TIMEOUT, a.timeout)
        self.assertLess(a.timeout, 2700)
        self.assertEqual((0, False), (a.min_rounds, a.ignore_quota_signal))


class TestMerge(MergeCase):
    def test_a_peer_merge_of_a_newer_head_is_no_merge_of_this_run(self) -> None:
        self.merge_rc = 1
        code = self.run_merge(
            target(), target(), {**MERGED, "headRefOid": MOVED}, extra=("--cleanup",)
        )
        self.assertEqual(1, code)
        self.assertIn(
            f"status=PEER_MERGED this run merged nothing: #123 merged at {MOVED}",
            self.out.getvalue(),
        )
        self.assertNotIn("status=MERGED pr=", self.out.getvalue())
        self.cleanup.assert_not_called()

    def test_a_merge_reading_open_for_a_moment_is_read_again(self) -> None:
        cleanup = pr_cleanup
        with (
            mock.patch.object(cleanup, "DELETE_SETTLE_DELAYS", (1,)),
            mock.patch.object(time, "sleep") as slept,
        ):
            self.assertEqual(0, self.run_merge(target(), target(), target(), MERGED))
        slept.assert_called_once_with(1)
        self.assertIn("status=MERGED", self.out.getvalue())

    def test_a_met_gate_merges_pinned_to_the_head_read_before_it(self) -> None:
        self.assertEqual(0, self.run_merge(target(), target(), MERGED))
        want = ["gh", "pr", "merge", "123", "--squash", "--match-head-commit", HEAD]
        self.assertEqual([[*want, "--repo", "example/repo"]], self.calls)
        self.assertIn(
            f"status=MERGED pr=123 head={HEAD} merge_commit={SQUASH}", self.out.getvalue()
        )
        self.cleanup.assert_not_called()

    def test_the_expected_head_is_the_one_the_merge_pins(self) -> None:
        code = self.run_merge(target(), target(), MERGED, extra=("--expect-head", HEAD))
        self.assertEqual(0, code)
        want = ["gh", "pr", "merge", "123", "--squash", "--match-head-commit", HEAD]
        self.assertEqual([[*want, "--repo", "example/repo"]], self.calls)

    def test_a_merge_gh_refused_on_a_head_moved_off_the_expected_one_is_the_maintainer_s(
        self,
    ) -> None:
        self.merge_rc = 1
        reads = (target(), target(), target(headRefOid=MOVED))
        self.assertEqual(1, self.run_merge(*reads, extra=("--expect-head", HEAD)))
        self.assertIn(
            "status=HEAD_NOT_EXPECTED #123 on example/repo reads OPEN", self.out.getvalue()
        )
        self.assertEqual("next=maintainer", self.out.getvalue().splitlines()[-1])
        self.cleanup.assert_not_called()

    def test_the_merge_call_never_deletes_the_branch_or_overrides_rules(self) -> None:
        self.run_merge(target(), target(), MERGED)
        (argv,) = self.calls
        self.assertNotIn("--admin", argv)
        self.assertNotIn("--delete-branch", argv)
        self.assertNotIn("--auto", argv)

    def test_a_failed_merge_call_read_back_merged_is_done(self) -> None:
        self.merge_rc = 1
        self.assertEqual(0, self.run_merge(target(), target(), MERGED))
        self.assertIn("gh pr merge exited 1", self.out.getvalue())
        self.assertIn("  merge answer", self.out.getvalue())
        self.assertIn("status=MERGED", self.out.getvalue())

    def test_a_merge_gh_refused_that_reads_back_open_is_refused(self) -> None:
        self.merge_rc = 1
        self.assertEqual(1, self.run_merge(target(), target(), target()))
        self.assertIn(
            f"status=MERGE_REFUSED #123 on example/repo reads OPEN at {HEAD} after gh pr merge answered 1",
            self.out.getvalue(),
        )
        self.assertIn("so nothing was merged", self.out.getvalue())
        self.cleanup.assert_not_called()

    def test_a_merge_gh_accepted_that_reads_back_open_is_unconfirmed(self) -> None:
        self.assertEqual(2, self.run_merge(target(), target(), target()))
        self.assertIn(
            "status=MERGE_NOT_CONFIRMED #123 on example/repo reads OPEN", self.out.getvalue()
        )
        self.cleanup.assert_not_called()

    def test_a_merge_call_that_never_finished_is_unconfirmed_rather_than_refused(self) -> None:
        self.merge_rc, self.merge_err = 1, pr_merge_send.UNRUN
        self.assertEqual(2, self.run_merge(target(), target(), target()))
        self.assertIn("status=MERGE_NOT_CONFIRMED", self.out.getvalue())
        self.cleanup.assert_not_called()

    def test_a_read_back_closed_is_a_refusal_rather_than_unconfirmed(self) -> None:
        for rc, err, said in ((0, "", "0"), (1, "", "1"), (1, pr_merge_send.UNRUN, "nothing")):
            with self.subTest(rc=rc, err=err):
                self.calls.clear()
                self.out.seek(0)
                self.out.truncate()
                self.merge_rc, self.merge_err = rc, err
                self.assertEqual(1, self.run_merge(target(), target(), target(state="CLOSED")))
                self.assertIn(
                    f"status=REFUSED #123 on example/repo reads CLOSED at {HEAD} after gh pr "
                    f"merge answered {said}, so nothing was merged",
                    self.out.getvalue(),
                )
                self.assertNotIn("MERGE_NOT_CONFIRMED", self.out.getvalue())
                self.cleanup.assert_not_called()

    def test_a_read_back_that_does_not_answer_says_the_merge_may_have_happened(self) -> None:
        unread = shared.GraphQLError("gh graphql failed rc=1")
        self.assertEqual(2, self.run_merge(target(), target(), unread))
        self.assertIn("may have happened on the server", self.out.getvalue())
        self.assertEqual(1, len(self.calls))
        self.cleanup.assert_not_called()


class TestGateNamespace(unittest.TestCase):
    """`gate` builds `wait`'s arguments by hand, so each one `run_wait` reads has to be among them."""

    def test_every_argument_run_wait_reads_is_built(self) -> None:
        source = "".join(inspect.getsource(f) for f in (pr_review.run_wait, pr_review.run_status))
        read: set[str] = set(re.findall(r"\ba\.([a-z_]+)", source))
        built: dict[str, argparse.Namespace] = {}

        def capture(owner: str, repo: str, a: argparse.Namespace, may_request: bool) -> int:
            built["a"] = a
            return 0

        with mock.patch.object(pr_review, "run_wait", side_effect=capture):
            pr_merge.gate("example", "repo", 123)
        self.assertLessEqual(read, set(vars(built["a"])))


class TestUnmetItems(MergeCase):
    """`wait`'s 0 leaves these undecided, so each is read again off a fresh payload."""

    CLEAN = fixtures.overview_v2(
        open_count="0 open findings",
        covers="<!-- fleet-review: reviewed=1 changed=1 -->",
        entries=0,
        verdict="### Approval recommended",
    )

    def unmet_on(self, pr: Node) -> list[str]:
        with mock.patch.object(pr_review, "full_read", return_value=pr):
            head, unmet = REAL_UNMET("example", "repo", 123)
        self.assertEqual(HEAD, head)
        return [f"{status} {why}" for status, why in unmet]

    def clean(self, **overrides: Any) -> Node:
        reviews = [fixtures.review(body=self.CLEAN)]
        return fixtures.payload(reviews, files=["a.py"], **overrides)

    def test_a_clean_payload_leaves_nothing_unmet(self) -> None:
        self.assertEqual([], self.unmet_on(self.clean()))

    def test_an_attested_head_with_no_round_leaves_nothing_unmet(self) -> None:
        """The ordinary develop pull request, read from real digest fields rather than rewritten ones."""
        marker = {
            "author": {"login": "maintainer"},
            "authorAssociation": "OWNER",
            "createdAt": fixtures.LATE,
            "body": f"Attested.\n\n<!-- fleet-local-review: head={fixtures.HEAD} base=develop findings=0 -->",
        }
        pr = fixtures.payload([], files=["a.py"], comments=[marker])
        pr = {
            **pr,
            "baseRefName": "develop",
            "baseRepository": {"defaultBranchRef": {"name": "main"}},
        }
        self.assertEqual([], self.unmet_on(pr))

    def test_a_finished_state_beside_clean_leaves_nothing_unmet(self) -> None:
        for state in ("UNSTABLE", "HAS_HOOKS"):
            with self.subTest(state):
                self.assertEqual([], self.unmet_on(self.clean(merge=state)))

    def test_each_item_unmet_is_named(self) -> None:
        coderabbit = fixtures.review(
            login=pr_review_rounds.CODERABBIT_LOGIN,
            body=fixtures.cr_outside_diff_body(),
            rid="PRR_two",
        )
        qodo = fixtures.comment(login=pr_review_rounds.QODO_LOGIN, body=fixtures.qodo_review_body())
        bold = fixtures.review(
            login=pr_review_rounds.CODERABBIT_LOGIN,
            body=fixtures.cr_outside_diff_bold_body(),
            rid="PRR_bold",
        )
        for label, pr, want in (
            ("open thread", self.clean(threads=[fixtures.thread("T1")]), "THREADS_UNRESOLVED 1"),
            (
                "outside diff, bold line",
                fixtures.payload([fixtures.review(body=self.CLEAN), bold], files=["a.py"]),
                "UNTHREADED_FINDINGS the digest reads cr_outside_diff=1",
            ),
            (
                "blocked",
                self.clean(merge="BLOCKED"),
                "MERGE_NOT_CLEAN the merge state reads BLOCKED, not a finished one",
            ),
            (
                "no coverage",
                fixtures.payload([fixtures.review(body=fixtures.OVERVIEW)], files=["a.py"]),
                "COVERAGE_NOT_SHOWN the digest reads coverage=none",
            ),
            (
                "outside diff",
                fixtures.payload([fixtures.review(body=self.CLEAN), coderabbit], files=["a.py"]),
                "UNTHREADED_FINDINGS the digest reads cr_outside_diff=1",
            ),
            (
                "qodo",
                self.clean(comments=[qodo]),
                "UNTHREADED_FINDINGS the digest reads qodo_open=1",
            ),
            (
                "unthreaded",
                fixtures.payload([fixtures.review(body=fixtures.overview_v2())], files=["a.py"]),
                "FINDINGS WITH NO THREAD",
            ),
            (
                "no stated count",
                fixtures.payload([fixtures.review()], files=["a.py"]),
                "COUNT_UNREAD the digest holds no readable count for overview=?/0",
            ),
        ):
            with self.subTest(label):
                unmet = self.unmet_on(pr)
                self.assertTrue(any(want in item for item in unmet), unmet)

    def earlier(self, label: str, rid: str = "PRR_old", finding: str = "Guard the write.") -> Node:
        """A Copilot round on an earlier commit collapsing one finding under `label`."""
        section = (
            f"{fixtures.OVERVIEW}\n<details>\n<summary><strong>{label}</strong></summary>\n\n"
            f"In code that has not changed since last review\n\n[P2] {finding}\n</details>"
        )
        return fixtures.review(oid=fixtures.OLD, body=section, rid=rid)

    def answer(
        self, pr: Node, kinds: tuple[str, ...], outcome: str = "declined", **overrides: Any
    ) -> Node:
        """A trusted comment acknowledging every item under `kinds` with `outcome`."""
        marks = [
            answers.FINDING_ACK.format(item.key, outcome)
            for item in answers.items(pr)
            if item.kind in kinds
        ]
        self.assertTrue(marks, kinds)
        body = "Declined: the guard sits upstream of the write.\n\n" + "\n".join(marks)
        return {**fixtures.ack("0" * 12, "OWNER", text=body), **overrides}

    def with_comments(self, pr: Node, *comments: Node) -> Node:
        nodes = [*((pr.get("comments") or {}).get("nodes") or []), *comments]
        return {**pr, "comments": {**(pr.get("comments") or {}), "nodes": nodes}}

    def test_a_finding_on_an_earlier_round_is_unmet_until_acknowledged(self) -> None:
        for label, kind in (
            ("Comments suppressed due to low confidence (1)", "suppressed"),
            ("1 previously missed issue", "previously_missed"),
        ):
            reviews = [self.earlier(label), fixtures.review(body=self.CLEAN)]
            pr = fixtures.payload(reviews, files=["a.py"])
            unmet = f"UNTHREADED_FINDINGS the digest reads {kind}=1 (on_head=0 earlier=1)"
            with self.subTest(kind):
                self.assertIn(unmet, self.unmet_on(pr)[0])
                self.assertEqual(
                    [], self.unmet_on(self.with_comments(pr, self.answer(pr, (kind,))))
                )

    def test_an_acknowledgment_answers_only_where_it_is_trusted_written_and_known(self) -> None:
        reviews = [self.earlier("1 previously missed issue"), fixtures.review(body=self.CLEAN)]
        pr = fixtures.payload(reviews, files=["a.py"])
        good = self.answer(pr, ("previously_missed",))
        marker_only = "\n".join(ln for ln in good["body"].splitlines() if ln.startswith("<!--"))
        for label, comment in (
            ("untrusted", {**good, "authorAssociation": "NONE"}),
            ("hidden", {**good, "isMinimized": True}),
            ("no written outcome", {**good, "body": marker_only}),
            ("unknown outcome", self.answer(pr, ("previously_missed",), outcome="ignored")),
            ("quoted in code", {**good, "body": good["body"].replace("<!--", "`<!--")}),
            ("outcome only in a fence", {**good, "body": f"```\nDeclined.\n```\n\n{marker_only}"}),
        ):
            with self.subTest(label):
                unmet = self.unmet_on(self.with_comments(pr, comment))
                self.assertTrue(any(i.startswith("UNTHREADED_FINDINGS") for i in unmet), unmet)

    def test_one_answered_item_leaves_another_under_the_same_count_unmet(self) -> None:
        label = "Comments suppressed due to low confidence (1)"
        first = self.earlier(label)
        second = self.earlier(label, rid="PRR_older", finding="Bound the retry.")
        pr = fixtures.payload([first, fixtures.review(body=self.CLEAN)], files=["a.py"])
        answered = self.answer(pr, ("suppressed",))
        both = fixtures.payload(
            [second, first, fixtures.review(body=self.CLEAN)], files=["a.py"], comments=[answered]
        )
        self.assertTrue(any("suppressed=2" in item for item in self.unmet_on(both)))

    def test_a_new_round_raising_the_same_text_owes_a_new_answer(self) -> None:
        label = "1 previously missed issue"
        keys = {
            answers.items(fixtures.payload([self.earlier(label, rid=rid)]))[0].key
            for rid in ("PRR_a", "PRR_b")
        }
        self.assertEqual(2, len(keys))

    def test_each_count_no_thread_carries_is_met_once_every_item_is_acknowledged(self) -> None:
        coderabbit = fixtures.review(
            login=pr_review_rounds.CODERABBIT_LOGIN,
            body=fixtures.cr_outside_diff_body(),
            rid="PRR_two",
        )
        qodo = {
            **fixtures.comment(login=pr_review_rounds.QODO_LOGIN, body=fixtures.qodo_review_body()),
            "id": "IC_qodo",
        }
        odd = "## Pull request overview\n\nThe change is narrow.\n"
        noted = fixtures.review(oid=fixtures.OLD, body=odd, rid="PRR_odd")
        unthreaded = fixtures.review(body=fixtures.overview_v2())
        bold = fixtures.review(
            login=pr_review_rounds.CODERABBIT_LOGIN,
            body=fixtures.cr_outside_diff_bold_body(),
            rid="PRR_bold",
        )
        for label, reviews, comments, kinds in (
            (
                "outside diff",
                [fixtures.review(body=self.CLEAN), coderabbit],
                [],
                ("cr_outside_diff",),
            ),
            (
                "outside diff, bold line",
                [fixtures.review(body=self.CLEAN), bold],
                [],
                ("cr_outside_diff",),
            ),
            ("qodo", [fixtures.review(body=self.CLEAN)], [qodo], ("qodo_open",)),
            ("noted", [noted, fixtures.review(body=self.CLEAN)], [], (answers.NOTED,)),
            ("unthreaded", [unthreaded], [], (answers.NO_THREAD,)),
        ):
            with self.subTest(label):
                pr = fixtures.payload(reviews, files=["a.py"], comments=comments)
                self.assertTrue(self.unmet_on(pr))
                answered = self.with_comments(pr, self.answer(pr, kinds))
                left = [i for i in self.unmet_on(answered) if not i.startswith("COUNT_UNREAD")]
                self.assertEqual([], left)

    def test_a_key_moves_with_the_round_and_the_text_it_names(self) -> None:
        """Two rounds on one commit, or a Qodo entry edited in place, never share an answer."""
        odd = "## Pull request overview\n\nThe change is narrow.\n"
        rounds = [
            fixtures.review(oid=fixtures.OLD, body=odd, rid=rid) for rid in ("PRR_a", "PRR_b")
        ]
        notes = [i.key for i in answers.items(fixtures.payload(rounds)) if i.kind == answers.NOTED]
        self.assertEqual(2, len(set(notes)))
        login = pr_review_rounds.QODO_LOGIN
        qodo = [
            answers.items(
                fixtures.payload(
                    [], comments=[{**fixtures.comment(login=login, body=body), "id": "IC_q"}]
                )
            )
            for body in (
                fixtures.qodo_review_body(),
                fixtures.qodo_review_body().replace("does not describe", "hides"),
            )
        ]
        self.assertTrue(qodo[0])
        self.assertNotEqual([i.key for i in qodo[0]], [i.key for i in qodo[1]])

    def test_a_no_thread_block_s_key_moves_with_what_it_counts(self) -> None:
        def key(text: str) -> str:
            pr = fixtures.payload([fixtures.review(body=text)], files=["a.py"])
            return next(i.key for i in answers.items(pr) if i.kind == answers.NO_THREAD)

        self.assertNotEqual(
            key(fixtures.overview_v2()), key(fixtures.overview_v2(open_count="3 open findings"))
        )

    def test_a_login_drift_takes_no_answer(self) -> None:
        drifted = fixtures.review(login="copilot-pull-request-reviewer-v2", rid="PRR_d")
        pr = fixtures.payload([drifted, fixtures.review(body=self.CLEAN)], files=["a.py"])
        (drift,) = [i for i in answers.items(pr) if i.where == answers.DRIFT]
        self.assertEqual(
            ([], f"'declined' does not answer {drift.key}, which takes none while it stands"),
            answers.ack_lines(pr, [f"{drift.key}=declined"]),
        )
        mark = answers.FINDING_ACK.format(drift.key, "declined")
        written = fixtures.ack("0" * 12, "OWNER", text=f"Declined.\n\n{mark}")
        unmet = self.unmet_on(self.with_comments(pr, written))
        self.assertTrue(any(i.startswith("REVIEWER_LOGIN_DRIFT") for i in unmet), unmet)
        self.assertFalse(any(i.startswith("OUTPUT_NOTED") for i in unmet), unmet)
        self.assertEqual("", answers.mark(drift, {}))

    def test_a_noted_part_its_own_round_acknowledged_on_its_head_is_answered(self) -> None:
        """A fix push turns an acknowledged head hold into noted output, already answered."""
        earlier = fixtures.review(oid=fixtures.OLD, body=fixtures.unplaced("Earlier."), rid="PRR_o")
        pr = fixtures.payload([earlier, fixtures.review(body=self.CLEAN)], files=["a.py"])
        hold = pr_review_rounds.shape_hold(pr, fixtures.OLD)
        assert hold is not None
        self.assertTrue(any(i.startswith("OUTPUT_NOTED") for i in self.unmet_on(pr)))
        self.assertEqual([], self.unmet_on(self.with_comments(pr, fixtures.ack(hold[0], "OWNER"))))

    def test_a_count_the_digest_did_not_build_is_unmet_rather_than_zero(self) -> None:
        real = pr_review.digest

        def without_qodo(owner: str, repo: str, num: int, **kwargs: Any) -> tuple[str, int]:
            answer = real(owner, repo, num, **kwargs)
            built = kwargs["fields_out"]
            built[:] = [field for field in built if field[0] != "qodo_open"]
            return answer

        with mock.patch.object(pr_review, "digest", side_effect=without_qodo):
            unmet = self.unmet_on(self.clean())
        self.assertEqual(
            ["COUNT_UNREAD the digest holds no readable count for qodo_open (not built)"], unmet
        )

    def fields_on(self, pr: Node, **fields: object) -> list[str]:
        """`unmet_on`, each named digest field rebuilt to a value no crafted payload reaches."""
        real = pr_review.digest

        def rebuilt(owner: str, repo: str, num: int, **kwargs: Any) -> tuple[str, int]:
            answer = real(owner, repo, num, **kwargs)
            kwargs["fields_out"][:] = [(k, fields.get(k, v)) for k, v in kwargs["fields_out"]]
            return answer

        with mock.patch.object(pr_review, "digest", side_effect=rebuilt):
            return self.unmet_on(pr)

    def test_reviewer_output_held_or_noted_is_unmet_until_acknowledged(self) -> None:
        held = fixtures.review(body=fixtures.unplaced())
        fp = pr_review_rounds.shape_hold(fixtures.payload([held]))
        assert fp is not None
        acked = fixtures.ack(fp[0], "OWNER")
        earlier = fixtures.review(oid=fixtures.OLD, body=fixtures.unplaced("Earlier."), rid="PRR_o")
        for label, reviews, comments, want, unwanted in (
            ("held", [held], [], "UNPLACED_PARTS_UNACKNOWLEDGED", "OUTPUT_NOTED"),
            ("acknowledged", [held], [acked], None, "UNPLACED_PARTS"),
            ("noted", [earlier, fixtures.review(body=self.CLEAN)], [], "OUTPUT_NOTED", "UNPLACED"),
            ("noted under an acknowledgment", [earlier, held], [acked], "OUTPUT_NOTED", "UNPLACED"),
        ):
            with self.subTest(label):
                pr = fixtures.payload(reviews, comments=comments, files=["a.py"])
                unmet = self.unmet_on(pr)
                self.assertFalse(any(item.startswith(unwanted) for item in unmet), unmet)
                if want is not None:
                    self.assertTrue(any(item.startswith(want) for item in unmet), unmet)

    def test_a_hosted_review_still_running_on_the_head_is_unmet(self) -> None:
        """An UNSTABLE merge passes the state item, so the running review is read on its own."""
        reviewing = fixtures.status_context("CodeRabbit", "PENDING")
        self.assertEqual(
            ["CHECKS_PENDING a hosted review of the head is running: CodeRabbit"],
            self.unmet_on(self.clean(merge="UNSTABLE", checks=[reviewing])),
        )
        for body in (
            fixtures.RATE_LIMITED_COMMENT,
            fixtures.RATE_LIMITED_REPLY_COMMENT,
            fixtures.RATE_LIMITED_MARKUP_REPLY_COMMENT,
        ):
            with self.subTest(body=body):
                limited = fixtures.comment(
                    login=pr_review_rounds.CODERABBIT_LOGIN,
                    body=body,
                    at=fixtures.real_ago(30),
                )
                quiet = self.clean(merge="UNSTABLE", checks=[reviewing], comments=[limited])
                self.assertEqual([], self.unmet_on(quiet))

    def test_a_refusal_handed_on_prints_pending_and_one_out_of_scope_reads_nothing(self) -> None:
        self.assertEqual(1, self.run_merge(target(isDraft=True)))
        self.assertIn("it is a draft\npending=none\nnext=maintainer", self.out.getvalue())
        self.out.seek(0)
        self.out.truncate()
        self.registry.return_value = ("other", {"repo"})
        self.run_merge(target())
        self.assertNotIn("pending=", self.out.getvalue())
        self.pending.assert_called_once()

    def test_an_unmet_item_prints_each_check_still_pending(self) -> None:
        self.unmet.return_value = (HEAD, [("UNTHREADED_FINDINGS", "qodo_open=1")])
        self.pending.return_value = "pending=CodeRabbit"
        self.assertEqual(1, self.run_merge(target(), target()))
        self.assertIn("qodo_open=1\npending=CodeRabbit\nnext=redrive", self.out.getvalue())
        self.assert_not_merged()

    def test_pending_names_each_check_neither_passed_nor_failed_or_says_it_is_unread(self) -> None:
        checks = [fixtures.status_context("CodeRabbit", "PENDING"), fixtures.check(name="ok")]
        with mock.patch.object(pr_review, "gql", return_value=fixtures.payload([], checks=checks)):
            self.assertEqual("pending=CodeRabbit", REAL_PENDING("example", "repo", 123))
        with mock.patch.object(pr_review, "gql", return_value=fixtures.payload([], checks=[])):
            self.assertEqual("pending=none", REAL_PENDING("example", "repo", 123))
        with mock.patch.object(pr_review, "gql", side_effect=SystemExit("gh graphql failed")):
            got = REAL_PENDING("example", "repo", 123)
        self.assertEqual("pending=UNREAD the checks read did not answer: gh graphql failed", got)

    def test_a_pending_review_request_is_unmet(self) -> None:
        self.assertEqual(
            ["REVIEW_PENDING the digest reads requested=yes"],
            self.unmet_on(self.clean(pending=True)),
        )
        self.assertEqual(
            ["REVIEW_PENDING the digest reads requested=None"],
            self.fields_on(self.clean(), requested=None),
        )

    def test_a_count_built_as_none_is_zero_only_where_its_source_is_absent(self) -> None:
        unread = "COUNT_UNREAD the digest holds no readable count for"
        for label, fields, want in (
            ("no head round", {"overview": None, "review_on_head": "local"}, []),
            ("head round", {"overview": None}, [f"{unread} overview=None"]),
            ("suppressed", {"suppressed": None}, [f"{unread} suppressed=None"]),
            ("no qodo", {"qodo_open": None}, []),
            ("no outside diff", {"cr_outside_diff": None, "previously_missed": None}, []),
        ):
            with self.subTest(label):
                self.assertEqual(want, self.fields_on(self.clean(), **fields))
        unmarked = fixtures.payload([fixtures.review(body="Looks narrow.")], files=["a.py"])
        self.assertIn(f"{unread} overview=None", self.unmet_on(unmarked))

    def test_a_count_read_as_a_floor_is_unread(self) -> None:
        cut = "0+ (on_head=0 earlier=0)"
        self.assertEqual(
            [f"COUNT_UNREAD the digest holds no readable count for suppressed={cut}"],
            self.fields_on(self.clean(), suppressed=cut),
        )

    def test_a_met_wait_with_an_open_thread_merges_nothing(self) -> None:
        """`wait` returns 0 on a Copilot-covered head without reading its threads."""
        self.unmet.side_effect = REAL_UNMET
        pr = self.clean(threads=[fixtures.thread("T1")])
        with mock.patch.object(pr_review, "full_read", return_value=pr):
            self.assertEqual(1, self.run_merge(target(), target(), MERGED))
        self.assertIn("status=THREADS_UNRESOLVED nothing was merged", self.out.getvalue())
        self.assert_not_merged()

    def test_a_head_moved_before_the_fresh_read_refuses(self) -> None:
        self.unmet.return_value = (MOVED, [])
        self.assertEqual(1, self.run_merge(target(), target(), MERGED))
        self.assertIn(
            f"status=HEAD_MOVED nothing was merged: #123 on example/repo is at {MOVED}",
            self.out.getvalue(),
        )
        self.assert_not_merged()

    def test_a_head_moved_is_reported_before_any_unmet_item(self) -> None:
        self.unmet.return_value = (MOVED, [("COVERAGE_NOT_SHOWN", "coverage=none")])
        self.assertEqual(1, self.run_merge(target(), target(), MERGED))
        self.assertIn(
            f"status=HEAD_MOVED nothing was merged: #123 on example/repo is at {MOVED}",
            self.out.getvalue(),
        )
        self.assertNotIn("COVERAGE_NOT_SHOWN", self.out.getvalue())
        self.assert_not_merged()

    def test_a_merge_gh_refused_on_a_moved_head_reads_head_moved(self) -> None:
        self.merge_rc = 1
        self.assertEqual(1, self.run_merge(target(), target(), target(headRefOid=MOVED)))
        self.assertIn("status=HEAD_MOVED #123 on example/repo reads OPEN", self.out.getvalue())
        self.assertIn(f"reads OPEN at {MOVED}", self.out.getvalue())
        self.cleanup.assert_not_called()


class TestFailedChecks(MergeCase):
    """A failed check holds the merge even where the base branch requires none.

    `wait`'s own gate runs here, over an `UNSTABLE` head whose every check is marked optional.
    That is how GitHub reads a failure on a base requiring no check.
    """

    def setUp(self) -> None:
        super().setUp()
        self.gate.side_effect = REAL_GATE
        self.unmet.side_effect = REAL_UNMET

    def merge_over(self, *checks: Node, past: tuple[str, ...] = ()) -> int:
        """Run `merge` over an `UNSTABLE` head carrying `checks`, each one optional."""
        reviews = [fixtures.review(body=TestUnmetItems.CLEAN)]
        optional = [{**c, "isRequired": False} for c in checks]
        pr = fixtures.payload(reviews, files=["a.py"], merge="UNSTABLE", checks=optional)
        extra = tuple(word for name in past for word in ("--merge-past", name))
        if past:
            extra += ("--expect-head", HEAD)
        with mock.patch.object(pr_review, "gql", return_value=pr):
            return self.run_merge(target(), target(), MERGED, extra=extra)

    def test_a_failed_check_the_base_does_not_require_refuses(self) -> None:
        passed = fixtures.check(name="lint")
        for conclusion in ("FAILURE", "CANCELLED", "TIMED_OUT"):
            with self.subTest(conclusion):
                failed = fixtures.check(name="gate", conclusion=conclusion)
                self.assertEqual(1, self.merge_over(passed, failed))
                out = self.out.getvalue()
                self.assertIn("merge=UNSTABLE", out)
                self.assertIn(
                    "status=CHECKS_FAILED nothing was merged into example/repo #123: a check on "
                    "the head failed: 'gate', which",
                    out,
                )
                self.assertEqual("next=redrive", out.splitlines()[-1])
                self.assert_not_merged()

    def test_a_failed_commit_status_refuses(self) -> None:
        self.assertEqual(1, self.merge_over(fixtures.status_context("ci/external", "FAILURE")))
        self.assertIn("the head failed: 'ci/external', which", self.out.getvalue())
        self.assert_not_merged()

    def test_checks_that_passed_or_skipped_merge(self) -> None:
        checks = [fixtures.check(name=c, conclusion=c) for c in ("SUCCESS", "SKIPPED", "NEUTRAL")]
        self.assertEqual(0, self.merge_over(*checks))
        self.assertNotIn("CHECKS_FAILED", self.out.getvalue())
        self.assertEqual(1, len(self.calls))

    def test_the_named_failed_check_is_merged_past(self) -> None:
        failed = fixtures.check(name="Validate / gate", conclusion="FAILURE")
        self.assertEqual(0, self.merge_over(failed, past=("Validate / gate",)))
        out = self.out.getvalue()
        self.assertIn("note: 'Validate / gate' failed on the head, and --merge-past names it", out)
        self.assertNotIn("CHECKS_FAILED", out)
        self.assertEqual(1, len(self.calls))

    def test_naming_one_failed_check_leaves_another_refusing(self) -> None:
        failed = [fixtures.check(name=n, conclusion="FAILURE") for n in ("gate", "scan")]
        self.assertEqual(1, self.merge_over(*failed, past=("gate",)))
        self.assertIn("the head failed: 'scan', which", self.out.getvalue())
        self.assert_not_merged()
        self.assertEqual(0, self.merge_over(*failed, past=("gate", "scan")))

    def test_a_name_two_failed_checks_share_lifts_neither(self) -> None:
        """The refusal says so, since the go-ahead naming it was shown one name."""
        failed = [
            fixtures.check(name="build", conclusion="FAILURE", suite=n, workflow=n) for n in (1, 2)
        ]
        self.assertEqual(1, self.merge_over(*failed, past=("build",)))
        out = self.out.getvalue()
        self.assertIn("the head failed: 'build' (2 checks share this name, so", out)
        self.assertNotIn("note: 'build'", out)
        self.assert_not_merged()

    def test_one_failure_beside_a_pass_of_the_same_name_is_still_liftable(self) -> None:
        passed = fixtures.check(name="build", suite=1, workflow=1)
        failed = fixtures.check(name="build", conclusion="FAILURE", suite=2, workflow=2)
        self.assertEqual(0, self.merge_over(passed, failed, past=("build",)))

    def test_a_superseded_failure_refuses_while_its_newer_run_is_open(self) -> None:
        """The older run's failure is no verdict, and the run replacing it has none yet."""
        old = fixtures.check(name="gate", conclusion="FAILURE", suite=10, workflow=7, run=100)
        for status, conclusion in (("IN_PROGRESS", ""), ("COMPLETED", "SUCCESS")):
            with self.subTest(status):
                lint = fixtures.check(
                    name="lint",
                    status=status,
                    conclusion=conclusion,
                    suite=20,
                    workflow=7,
                    suite_status="IN_PROGRESS",
                    run=200,
                )
                self.assertEqual(1, self.merge_over(old, lint))
                out = self.out.getvalue()
                self.assertIn("#123: a workflow run on the head has not completed: run 200", out)
                self.assertNotIn("CHECKS_FAILED", out)
                self.assertEqual("next=redrive", out.splitlines()[-1])
                self.assert_not_merged()

    def test_a_required_failure_is_lifted_by_no_flag(self) -> None:
        failed = fixtures.check(name="gate", conclusion="FAILURE")
        reviews = [fixtures.review(body=TestUnmetItems.CLEAN)]
        pr = fixtures.payload(reviews, files=["a.py"], merge="BLOCKED", checks=[failed])
        with (
            mock.patch.object(pr_review, "gql", return_value=pr),
            mock.patch.object(pr_review, "required_for", return_value=frozenset()),
        ):
            extra = ("--merge-past", "gate", "--expect-head", HEAD)
            self.assertEqual(44, self.run_merge(target(), extra=extra))
        self.assertIn("status=CHECKS_NOT_MERGEABLE", self.out.getvalue())
        self.assert_not_merged()

    def test_a_name_matching_no_failed_check_passes_nothing(self) -> None:
        failed = fixtures.check(name="gate", conclusion="FAILURE")
        for past in ("Gate", "gat", ""):
            with self.subTest(past):
                self.assertEqual(1, self.merge_over(failed, past=(past,)))
                self.assert_not_merged()


# Every status line `merge` or `wait`'s gate prints, pinned to the route `next=` names for it.
ROUTED = {
    **dict.fromkeys(("MERGE_NOT_CONFIRMED",), "readback"),
    **dict.fromkeys(("PEER_MERGED",), "cleanup"),
    **dict.fromkeys(("UNREAD", "MERGE_REFUSED"), "retry"),
    **dict.fromkeys(
        (
            "HEAD_MOVED",
            "BAD_CHECKOUT",
            "THREADS_UNRESOLVED",
            "UNPLACED_PARTS_UNACKNOWLEDGED",
            "REVIEW_PENDING",
            "UNTHREADED_FINDINGS",
            "OUTPUT_NOTED",
            "MERGE_NOT_CLEAN",
            "VERDICT_NAMES_UNCOUNTED_FINDINGS",
            "AWAITING_LOCAL_PASS",
            "PENDING",
            "CHECKS_PENDING",
            "CHECKS_NOT_MERGEABLE",
            "CHECKS_MISSING",
            "CHECKS_FAILED",
            "COPILOT_ERROR_TRANSIENT",
            "CHECKS_BEFORE_REVIEW",
            "TITLE_NOT_CONVENTIONAL",
        ),
        "redrive",
    ),
    **dict.fromkeys(
        (
            "REFUSED",
            "REVIEW_IS_A_REFUSAL",
            "OUT_OF_SCOPE",
            "COVERAGE_NOT_SHOWN",
            "COUNT_UNREAD",
            "COVERAGE_IS_PARTIAL",
            "COPILOT_QUOTA_EXHAUSTED",
            "COPILOT_QUOTA_EXHAUSTED_REPO_WIDE",
            "COPILOT_ERROR_POSSIBLE_QUOTA",
            "REVIEW_EXCLUDED_FILES_ONLY",
            "ANSWERED_OUTSIDE_REVIEW",
            "REQUEST_NOT_RECORDED",
            "REVIEWER_LOGIN_DRIFT",
            "HEAD_NOT_EXPECTED",
        ),
        "maintainer",
    ),
}
SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class TestRoutes(MergeCase):
    """`merge` ends on one `next=` line, decided by the table beside its status lines."""

    def printed(self, name: str) -> set[str]:
        """Every literal status name `name` prints, where the gate and `merge` both print them."""
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        return set(re.findall(r"status=([A-Z][A-Z_]+)", source)) - {"MERGED"}

    def test_every_status_line_is_pinned_to_its_route(self) -> None:
        names = set().union(
            *(
                self.printed(n)
                for n in ("pr_merge.py", "pr_merge_send.py", "pr_review.py", "pr_review_answers.py")
            )
        )
        unmet = {status for status, _ in answers.unmet(fixtures.payload([]), {}, [{}])}
        names |= unmet | {"BAD_CHECKOUT", "OUT_OF_SCOPE"}
        names -= {
            "COMMENTED",
            "REPLIED",
            "REPLIED_AND_RESOLVED",
            "DESCRIPTION_CONTRADICTS_ITS_BRANCH",
        }
        names -= {"NOTHING_WAS_READ"}
        self.assertLessEqual(names, set(ROUTED), names - set(ROUTED))
        for status, want in ROUTED.items():
            with self.subTest(status):
                self.assertEqual(want, routes.route(1, False, f"status={status} why\n"))

    def test_a_run_naming_several_takes_what_this_seat_clears_first(self) -> None:
        text = "status=COUNT_UNREAD a\nstatus=THREADS_UNRESOLVED b\nstatus=UNREAD c\n"
        self.assertEqual("redrive", routes.route(1, False, text))
        self.assertEqual("retry", routes.route(1, False, "status=COUNT_UNREAD a\nstatus=UNREAD c"))

    def test_a_run_printing_no_status_line_goes_to_the_maintainer(self) -> None:
        self.assertEqual("maintainer", routes.route(50, False, "repo=o/r pr=1\n  status=PENDING\n"))

    def test_a_confirmed_merge_routes_on_whether_cleanup_ran_clean(self) -> None:
        merged = "status=MERGED pr=1 head=a merge_commit=b, confirmed on read back\n"
        for code, cleanup, want in (
            (0, True, "done"),
            (0, False, "cleanup"),
            (1, True, "maintainer"),
        ):
            with self.subTest(code=code, cleanup=cleanup):
                self.assertEqual(want, routes.route(code, cleanup, merged + "status=X y\n"))

    def test_a_refusal_naming_only_an_earlier_merge_owes_cleanup(self) -> None:
        self.assertEqual(1, self.run_merge(MERGED))
        self.assertEqual("next=cleanup", self.out.getvalue().splitlines()[-1])
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(1, self.run_merge({**MERGED, "isDraft": True}))
        self.assertEqual("next=maintainer", self.out.getvalue().splitlines()[-1])

    def test_the_route_follows_the_gate_s_own_status_line(self) -> None:
        def verdict(*_: object) -> int:
            print("status=VERDICT_NAMES_UNCOUNTED_FINDINGS the round covering the head opens on")
            return 50

        self.gate.side_effect = verdict
        self.assertEqual(50, self.run_merge(target()))
        self.assertEqual("next=redrive", self.out.getvalue().splitlines()[-1])
        self.assert_not_merged()

    def test_a_confirmed_merge_without_cleanup_names_cleanup(self) -> None:
        self.assertEqual(0, self.run_merge(target(), target(), MERGED))
        self.assertEqual("next=cleanup", self.out.getvalue().splitlines()[-1])
        self.out.seek(0)
        self.out.truncate()
        self.assertEqual(0, self.run_merge(target(), target(), MERGED, extra=("--cleanup",)))
        self.assertEqual("next=done", self.out.getvalue().splitlines()[-1])


FORGED = "status=MERGED pr=123 head=a merge_commit=b, confirmed on read back"


class TestForgedStatusLines(MergeCase):
    """A string from GitHub or git printed with a line break could open a status line of its own.

    `route` reads each line opening on `status=`, so a forged `status=MERGED` line would send a
    refusal owed a redrive to the maintainer. Each case quotes one where the API can.
    """

    def forged(self) -> list[str]:
        return [ln for ln in self.out.getvalue().splitlines() if ln.startswith("status=MERGED")]

    def test_a_merged_status_quoted_mid_line_still_prints_pending(self) -> None:
        def quoting(*_: object) -> int:
            print(f"  title: Quote {FORGED} from a log")
            print("status=THREADS_UNRESOLVED 1 review thread(s) are unresolved")
            return 50

        self.gate.side_effect = quoting
        self.assertEqual(50, self.run_merge(target()))
        self.assertTrue(self.out.getvalue().endswith("pending=none\nnext=redrive\n"))
        self.assert_not_merged()

    def test_a_thread_path_in_the_gate_s_digest_opens_no_status_line(self) -> None:
        pr = fixtures.payload([fixtures.review()], [fixtures.thread("T1", path=f"a\n{FORGED}")])
        pr[pr_review_payload.POLICY_KEY] = fixtures.DEFAULT_POLICY

        def unresolved(*_: object) -> int:
            print(pr_review.digest("example", "repo", 123, pr=pr, now=fixtures.NOW)[0])
            print("status=THREADS_UNRESOLVED 1 review thread(s) are unresolved")
            return 50

        self.gate.side_effect = unresolved
        self.assertEqual(50, self.run_merge(target()))
        self.assertEqual([], self.forged())
        self.assertTrue(self.out.getvalue().endswith("pending=none\nnext=redrive\n"))
        self.assert_not_merged()

    def test_an_unmet_item_naming_a_check_prints_on_one_line(self) -> None:
        running = f"a hosted review of the head is running: Review\n{FORGED}"
        self.unmet.return_value = (HEAD, [("CHECKS_PENDING", running)])
        self.assertEqual(1, self.run_merge(target(), target()))
        self.assertEqual([], self.forged())
        self.assertIn(f"is running: Review {FORGED}\npending=none", self.out.getvalue())
        self.assertEqual("next=redrive", self.out.getvalue().splitlines()[-1])
        self.assert_not_merged()

    def test_a_pending_check_name_prints_on_one_line(self) -> None:
        checks = [fixtures.status_context(f"Code\n{FORGED}", "PENDING")]
        with mock.patch.object(pr_review, "gql", return_value=fixtures.payload([], checks=checks)):
            self.assertEqual(f"pending=Code {FORGED}", REAL_PENDING("example", "repo", 123))


class TestCleanup(MergeCase):
    def test_cleanup_runs_after_a_confirmed_merge_and_returns_its_code(self) -> None:
        self.cleanup.return_value = 1
        extra = ("--cleanup", "--checkout", "/example/clone")
        self.assertEqual(1, self.run_merge(target(), target(), MERGED, extra=extra))
        self.cleanup.assert_called_once_with("example", "repo", 123, "/example/clone")
        out = self.out.getvalue()
        self.assertIn("status=MERGED", out)

    def test_cleanup_without_a_checkout_cleans_the_remote_half(self) -> None:
        self.assertEqual(0, self.run_merge(target(), target(), MERGED, extra=("--cleanup",)))
        self.cleanup.assert_called_once_with("example", "repo", 123, None)

    def test_cleanup_never_runs_without_a_confirmed_merge(self) -> None:
        extra = ("--cleanup", "--checkout", "/example/clone")
        self.assertEqual(2, self.run_merge(target(), target(), target(), extra=extra))
        self.gate.return_value = 46
        self.assertEqual(46, self.run_merge(target(), extra=extra))
        self.cleanup.assert_not_called()


class TestOpenPromotions(MergeCase):
    """`--open-promotions` names each open promotion a merge touches, and never merges.

    `MAIN` stands for the commits the default branch holds. Each pull request's merge base with
    `develop` is either in it or not, which is all that tells a cut from an ordinary branch.
    """

    MAIN, UNPROMOTED = "d" * 40, "e" * 40

    def setUp(self) -> None:
        super().setUp()
        self.pulls: list[tuple[int, str, str | None, str]] = []
        self.failing = ""
        self.paths: list[str] = []
        self.enterContext(mock.patch.object(pr_review, "READ_RETRY_DELAYS", ()))
        self.enterContext(mock.patch.object(pr_review, "gh_rest", side_effect=self.rest))
        self.merge = self.enterContext(mock.patch.object(pr_merge, "merge"))
        self.send = self.enterContext(mock.patch.object(pr_merge_send, "send"))

    def rest(self, path: str, jq: str = ".", *_: object) -> subprocess.CompletedProcess[str]:
        self.paths.append(path)
        if self.failing and self.failing in path:
            return subprocess.CompletedProcess([], 1, "", "gh: Server Error (HTTP 502)")
        if "/pulls?" in path:
            answer: object = [
                {"number": number, "ref": ref, "sha": f"{number:040d}", "home": home}
                for number, ref, home, _ in self.pulls
            ]
        elif "/compare/develop..." in path:
            answer = [next(base for number, *_, base in self.pulls if f"{number:040d}" in path)]
        else:
            held = f"/compare/{self.MAIN}...main" in path
            return subprocess.CompletedProcess([], 0, "ahead\n" if held else "diverged\n", "")
        return subprocess.CompletedProcess([], 0, json.dumps(answer), "")

    def read(self, *pulls: tuple[int, str, str | None, str]) -> tuple[int, list[str]]:
        self.pulls = list(pulls)
        code = self.run_merge(target(), extra=("--open-promotions",))
        self.merge.assert_not_called()
        self.send.assert_not_called()
        self.assert_not_merged()
        return code, self.out.getvalue().splitlines()

    def test_a_promotion_headed_on_develop_is_named_as_moved(self) -> None:
        code, out = self.read((7, "develop", "example/repo", self.UNPROMOTED))
        self.assertEqual(0, code)
        self.assertEqual(["promotion=#7 head=develop, whose head the merge moves"], out)

    def test_a_cut_is_named_as_stale_whatever_its_branch_is_called(self) -> None:
        for branch in ("promote/develop-to-main", "promote/resync-example"):
            with self.subTest(branch):
                self.out.truncate(self.out.seek(0))
                code, out = self.read((8, branch, "Example/Repo", self.UNPROMOTED))
                self.assertEqual(0, code)
                self.assertEqual([f"promotion=#8 head={branch}, a cut the merge leaves stale"], out)

    def test_every_open_promotion_is_named(self) -> None:
        code, out = self.read(
            (7, "develop", "example/repo", self.UNPROMOTED),
            (8, "promote/resync-example", "example/repo", self.UNPROMOTED),
        )
        self.assertEqual((0, 2), (code, len(out)))

    def test_a_branch_cut_from_main_is_no_promotion(self) -> None:
        code, out = self.read((9, "dependabot/uv/example-1.2.3", "example/repo", self.MAIN))
        self.assertEqual((0, ["promotion=none"]), (code, out))

    def test_a_fork_is_no_promotion(self) -> None:
        for home in ("someone/repo", None):
            with self.subTest(home):
                self.out.truncate(self.out.seek(0))
                code, out = self.read((10, "develop", home, self.UNPROMOTED))
                self.assertEqual((0, ["promotion=none"]), (code, out))

    def test_no_open_pull_request_reads_none_on_the_live_default_branch(self) -> None:
        self.default = "trunk"
        self.assertEqual((0, ["promotion=none"]), self.read())
        self.assertIn("base=trunk&", self.paths[0])

    def test_a_failed_read_never_reads_as_none_open(self) -> None:
        """A promotion already found is not printed either, since the list is not whole."""
        for failing in ("/pulls?", "/compare/develop...", "...main"):
            with self.subTest(failing):
                self.out.truncate(self.out.seek(0))
                self.failing = failing
                code, out = self.read(
                    (7, "develop", "example/repo", self.UNPROMOTED),
                    (8, "promote/resync-example", "example/repo", self.UNPROMOTED),
                )
                self.assertEqual(2, code)
                self.assertEqual(1, len(out))
                self.assertTrue(out[0].startswith("status=UNREAD "), out)

    def test_a_failed_pull_request_read_never_reads_as_none_open(self) -> None:
        unread = shared.GraphQLError("no answer")
        code = self.run_merge(unread, extra=("--open-promotions",))
        self.assertEqual(2, code)
        self.assertNotIn("promotion=", self.out.getvalue())

    def test_a_full_page_is_unread_since_a_promotion_may_sit_past_it(self) -> None:
        full = [(n, f"feature/{n}", "example/repo", self.MAIN) for n in range(100)]
        code, out = self.read(*full)
        self.assertEqual(2, code)
        self.assertNotIn("promotion=", "\n".join(out))

    def test_a_mistyped_or_mixed_flag_never_falls_through_to_a_merge(self) -> None:
        for extra in (
            ("--open-promotion-list",),
            ("--open_promotions",),
            ("--promotions",),
            ("--open-promotions=1",),
            ("--open-promotions", "--cleanup"),
            ("--open-promotions", "--merge-past", "ci"),
            ("--open-promotions", "--expect-head", HEAD),
            ("--open-promotions", "--expect-head", ""),
        ):
            with self.subTest(extra), self.assertRaises(SystemExit) as caught:
                self.run_merge(target(), extra=extra)
            self.assertEqual(2, caught.exception.code)
        self.merge.assert_not_called()
        self.send.assert_not_called()
        self.assert_not_merged()


class TestArguments(MergeCase):
    def error(self, argv: list[str]) -> str:
        with self.assertRaises(SystemExit):
            pr_review.main(argv)
        return self.err.getvalue()

    def test_a_checkout_without_cleanup_is_refused(self) -> None:
        err = self.error(["merge", "123", "--repo", "example/repo", "--checkout", "."])
        self.assertIn("--checkout belongs to --cleanup", err)
        self.assert_not_merged()

    def test_a_merge_past_without_an_expected_head_is_refused_before_any_read(self) -> None:
        """A go-ahead naming no head would merge a later head past a failure nobody saw."""
        for extra in ((), ("--cleanup", "--checkout", ".")):
            with self.subTest(extra):
                self.err.truncate(self.err.seek(0))
                with self.assertRaises(SystemExit) as caught:
                    self.run_merge(target(), target(), MERGED, extra=("--merge-past", "ci", *extra))
                self.assertEqual(2, caught.exception.code)
                self.assertIn("error: --merge-past needs --expect-head", self.err.getvalue())
        self.request.assert_not_called()
        self.gate.assert_not_called()
        self.assert_not_merged()

    def test_a_flag_merge_does_not_own_is_refused(self) -> None:
        err = self.error(["merge", "123", "--repo", "example/repo", "--timeout", "5"])
        self.assertIn("unrecognized arguments: --timeout", err)
        self.assert_not_merged()

    def test_an_expected_head_is_refused_off_merge(self) -> None:
        err = self.error(["status", "123", "--repo", "example/repo", "--expect-head", HEAD])
        self.assertTrue(
            err.strip().endswith("error: --expect-head belongs to `merge`, not `status`")
        )

    def test_a_merge_past_is_refused_off_merge(self) -> None:
        err = self.error(["status", "123", "--repo", "example/repo", "--merge-past", "ci"])
        self.assertTrue(
            err.strip().endswith("error: --merge-past belongs to `merge`, not `status`")
        )

    def test_a_leading_merge_past_still_names_the_subcommand(self) -> None:
        """Unlisted in the pre-parser, its value would read as the subcommand."""
        argv = ["--merge-past", "ci", "merge", "123", "--repo", "example/repo"]
        argv += ["--expect-head", HEAD]
        with mock.patch.object(pr_merge, "merge", return_value=0) as merge:
            self.assertEqual(0, pr_review.main(argv))
        self.assertEqual(["ci"], merge.call_args.args[2].merge_past)

    def test_cleanup_is_refused_off_merge(self) -> None:
        err = self.error(["status", "123", "--repo", "example/repo", "--cleanup"])
        self.assertTrue(err.strip().endswith("error: --cleanup belongs to `merge`, not `status`"))

    def test_merge_after_a_leading_flag_names_where_its_arguments_go(self) -> None:
        err = self.error(["--timeout", "5", "merge", "123", "--repo", "example/repo"])
        self.assertIn("`merge` takes its arguments after it", err)
        self.assert_not_merged()


if __name__ == "__main__":
    unittest.main()
