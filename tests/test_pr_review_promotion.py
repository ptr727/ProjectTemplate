#!/usr/bin/env python3
"""Drive the promotion's read of its constituent pull requests against constructed responses.

A wrong answer here counts a change as covered that nobody read, or sends a promotion that met
Merge Gate item 2 to the maintainer. So each case pins one decision of the Dependabot clause.
"""

from __future__ import annotations

import io
import itertools
import sys
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_answers
import pr_review_closing as closing
import pr_review_promotion as promotion
import pr_review_rounds
import test_pr_review as fixtures
from pr_review_payload import Node

HEAD = fixtures.HEAD
BUMP = "c" * 40
FEATURE = "d" * 40
TIP = "9" * 40


def landed(
    oid: str,
    paths: list[str],
    login: str = "dependabot",
    state: str = "SUCCESS",
    base: str = "develop",
    more: bool = False,
    number: int = 11,
) -> Node:
    """One commit on the promotion and the pull request that landed it."""
    return {
        "commit": {
            "oid": oid,
            "associatedPullRequests": {
                "nodes": [
                    {
                        "number": number,
                        "baseRefName": base,
                        "mergeCommit": {"oid": oid},
                        "author": {"login": login},
                        "files": {
                            "pageInfo": {"hasNextPage": more},
                            "nodes": [{"path": p} for p in paths],
                        },
                        "headRefOid": TIP,
                        "commits": {
                            "nodes": [
                                {"commit": {"oid": TIP, "statusCheckRollup": {"state": state}}}
                            ]
                        },
                    }
                ]
            },
        }
    }


def chain(*nodes: Node, parent: str = "") -> list[Node]:
    """`nodes` oldest first, the first a child of `parent` and each other of the one before it."""
    for before, node in itertools.pairwise([{"commit": {"oid": parent}}, *nodes]):
        oid = before["commit"]["oid"]
        node["commit"]["parents"] = {"nodes": [{"oid": oid}] if oid else []}
    return list(nodes)


def page(*nodes: Node, head: str = HEAD, total: int | None = None, parent: str = "") -> Node:
    """One page of the promotion's commits, chained oldest first, its body closing nothing."""
    return {
        "headRefOid": head,
        "body": "",
        "closingIssuesReferences": {"totalCount": 0, "nodes": []},
        "commits": {
            "totalCount": len(nodes) if total is None else total,
            "pageInfo": {"hasNextPage": False},
            "nodes": chain(*nodes, parent=parent),
        },
    }


def promotion_pr(paths: list[str], table: list[str] | None = None) -> Node:
    """A develop -> main promotion whose round on the head states nothing, with one table or none."""
    body = fixtures.summarized(table, covers="") if table is not None else fixtures.OVERVIEW
    pr = fixtures.payload([fixtures.review(body=body)], files=paths)
    return {
        **pr,
        "headRefName": "develop",
        "baseRefName": "main",
        "baseRepository": {"defaultBranchRef": {"name": "main"}},
    }


class TestReadBumps(unittest.TestCase):
    def test_a_green_dependabot_lockfile_bump_is_counted(self) -> None:
        got = promotion.read_bumps([landed(BUMP, ["pkg/uv.lock", "pkg/pyproject.toml"])])
        self.assertEqual(frozenset({"pkg/uv.lock", "pkg/pyproject.toml"}), got.paths)
        self.assertEqual((11,), got.numbers)
        self.assertEqual("", got.why)

    def test_each_named_manifest_is_a_manifest(self) -> None:
        for path in (
            "pyproject.toml",
            "a/uv.lock",
            "a/requirements-dev.txt",
            "requirements.txt",
            "Directory.Packages.props",
            "a/packages.lock.json",
            ".config/dotnet-tools.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(promotion.is_manifest(path))

    def test_a_workflow_or_other_source_is_no_manifest(self) -> None:
        for path in (".github/workflows/ci.yml", "Dockerfile", "a/uv.lock.txt", "src/main.py"):
            with self.subTest(path=path):
                self.assertFalse(promotion.is_manifest(path))

    def test_a_path_another_pull_request_also_changed_is_not_counted(self) -> None:
        got = promotion.read_bumps(
            [
                landed(BUMP, ["uv.lock"]),
                landed(FEATURE, ["uv.lock", "a.py"], login="maintainer"),
            ]
        )
        self.assertEqual(frozenset(), got.paths)

    def test_a_bump_touching_anything_else_is_not_counted(self) -> None:
        got = promotion.read_bumps([landed(BUMP, ["uv.lock", "a.py"])])
        self.assertEqual(frozenset(), got.paths)

    def test_another_bot_is_not_counted(self) -> None:
        got = promotion.read_bumps([landed(BUMP, ["uv.lock"], login="renovate")])
        self.assertEqual(frozenset(), got.paths)

    def test_a_bump_not_green_is_not_counted(self) -> None:
        for state in ("FAILURE", "PENDING", "ERROR"):
            with self.subTest(state=state):
                got = promotion.read_bumps([landed(BUMP, ["uv.lock"], state=state)])
                self.assertEqual(frozenset(), got.paths)

    def test_a_commit_no_pull_request_landed_withdraws_the_reading(self) -> None:
        got = promotion.read_bumps(
            [landed(BUMP, ["uv.lock"]), {"commit": {"oid": FEATURE, "associatedPullRequests": {}}}]
        )
        self.assertEqual(frozenset(), got.paths)
        self.assertIn(f"commit {FEATURE[:8]} landed through no pull request", got.why)

    def test_a_pull_request_into_another_base_does_not_land_the_commit(self) -> None:
        got = promotion.read_bumps([landed(BUMP, ["uv.lock"], base="main")])
        self.assertEqual(frozenset(), got.paths)
        self.assertIn("landed through no pull request", got.why)

    def test_only_the_bumps_behind_a_counted_path_are_named(self) -> None:
        got = promotion.read_bumps(
            [
                landed(BUMP, ["uv.lock"], number=11),
                landed("e" * 40, ["requirements.txt"], number=12),
                landed(FEATURE, ["uv.lock"], login="m", number=13),
            ]
        )
        self.assertEqual(frozenset({"requirements.txt"}), got.paths)
        self.assertEqual((12,), got.numbers)

    def test_a_file_list_past_its_page_withdraws_the_reading(self) -> None:
        got = promotion.read_bumps(
            [
                landed(BUMP, ["uv.lock"]),
                landed(FEATURE, ["a.py"], more=True, login="m", number=12),
            ]
        )
        self.assertEqual(frozenset(), got.paths)
        self.assertIn("#12's file list runs past a page", got.why)

    def test_the_newest_commit_to_change_a_path_is_its_last_changer(self) -> None:
        got = promotion.read_bumps(
            [landed(BUMP, ["a.py", "b.py"], login="m"), landed(FEATURE, ["b.py"], number=12)]
        )
        self.assertEqual({"a.py": 11, "b.py": 12}, dict(got.last))


def pager(*pages: Node) -> mock.MagicMock:
    """A `follow` that pages `pages` afresh for each walk, the bumps' and the closing set's."""
    return mock.MagicMock(side_effect=lambda *_: iter(pages))


def no_cut(_: Node) -> bool:
    """The history read of a head that is no conflicted-promotion cut."""
    return False


def walks(follow: mock.MagicMock) -> list[str]:
    """The query each walk `follow` was asked for, in order."""
    return [c.args[0] for c in follow.call_args_list]


class TestAttach(unittest.TestCase):
    def follow(self, *pages: Node) -> mock.MagicMock:
        return pager(*pages)

    def assert_no_bump_walk(self, follow: mock.MagicMock) -> None:
        self.assertEqual([closing.Q_RANGE], walks(follow))

    def test_a_promotion_reading_none_is_walked(self) -> None:
        pr = promotion_pr(["uv.lock"])
        follow = self.follow(page(landed(BUMP, ["uv.lock"])))
        self.assertIs(pr, promotion.attach(pr, "o", "r", 7, follow, no_cut))
        self.assertEqual(
            [
                mock.call(promotion.Q_CONSTITUENTS, "o", "r", 7, "commits"),
                mock.call(closing.Q_RANGE, "o", "r", 7, "commits"),
            ],
            follow.call_args_list,
        )
        self.assertEqual(frozenset({"uv.lock"}), pr[promotion.BUMPS_KEY].paths)
        self.assertEqual(closing.Closing(), pr[closing.CLOSING_KEY])

    def test_nothing_is_walked_off_a_promotion(self) -> None:
        for change in ({"headRefName": "feature/x"}, {"baseRefName": "develop"}):
            with self.subTest(change=change):
                pr = {**promotion_pr(["uv.lock"]), **change}
                follow = self.follow()
                promotion.attach(pr, "o", "r", 7, follow, no_cut)
                follow.assert_not_called()
                self.assertNotIn(promotion.BUMPS_KEY, pr)
                self.assertNotIn(closing.CLOSING_KEY, pr)

    def test_a_covered_head_is_not_walked(self) -> None:
        pr = promotion_pr(["uv.lock"], table=["uv.lock"])
        follow = self.follow()
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        self.assert_no_bump_walk(follow)

    def test_a_head_with_no_round_is_not_walked(self) -> None:
        pr = {**promotion_pr(["uv.lock"]), "reviews": {"nodes": [], "pageInfo": {}}}
        follow = self.follow()
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        self.assert_no_bump_walk(follow)

    def test_a_truncated_review_history_is_not_walked(self) -> None:
        pr = promotion_pr(["uv.lock"])
        pr["reviews"]["pageInfo"]["hasPreviousPage"] = True
        follow = self.follow()
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        self.assert_no_bump_walk(follow)

    def test_an_unread_file_list_is_not_walked(self) -> None:
        pr = promotion_pr(["uv.lock"])
        pr["files"]["unread"] = "the head moved while the list was paged"
        follow = self.follow()
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        self.assert_no_bump_walk(follow)

    def test_a_cut_file_list_is_not_walked(self) -> None:
        pr = promotion_pr(["uv.lock"])
        pr["files"]["pageInfo"]["hasNextPage"] = True
        follow = self.follow()
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        self.assert_no_bump_walk(follow)

    def test_a_head_that_moved_while_paging_counts_nothing(self) -> None:
        pr = promotion_pr(["uv.lock"])
        promotion.attach(
            pr, "o", "r", 7, self.follow(page(landed(BUMP, ["uv.lock"]), head="f" * 40)), no_cut
        )
        bumps = pr[promotion.BUMPS_KEY]
        self.assertEqual(frozenset(), bumps.paths)
        self.assertIn("the head moved", bumps.why)

    def test_a_failed_read_counts_nothing_and_does_not_end_the_run(self) -> None:
        pr = promotion_pr(["uv.lock"])
        follow = mock.MagicMock(side_effect=SystemExit("GraphQL request failed"))
        promotion.attach(pr, "o", "r", 7, follow, no_cut)
        bumps = pr[promotion.BUMPS_KEY]
        self.assertEqual(frozenset(), bumps.paths)
        self.assertIn("its commits could not be read", bumps.why)

    def test_commits_paged_out_of_history_order_are_read_in_it(self) -> None:
        pr = promotion_pr(["uv.lock"])
        newer = page(landed(FEATURE, ["uv.lock"], number=12), total=2, parent=BUMP)
        older = page(landed(BUMP, ["uv.lock"]), total=2)
        promotion.attach(pr, "o", "r", 7, self.follow(newer, older), no_cut)
        self.assertEqual((("uv.lock", 12),), pr[promotion.BUMPS_KEY].last)

    def test_a_commit_list_github_cut_short_counts_nothing(self) -> None:
        pr = promotion_pr(["uv.lock"])
        promotion.attach(
            pr, "o", "r", 7, self.follow(page(landed(BUMP, ["uv.lock"]), total=251)), no_cut
        )
        self.assertIn("cut short", pr[promotion.BUMPS_KEY].why)


class TestDigestReading(fixtures.GqlCase):
    """Through `status`, so the wiring from the full read to the digest and the gate is held too."""

    def status(self, pr: Node, *pages: Node) -> int:
        self.answer(pr)
        with mock.patch.object(pr_review, "follow", pager(*pages)):
            return pr_review.main(["status", "7", "--repo", "o/r"])

    def setUp(self) -> None:
        super().setUp()
        self.out = self.enterContext(mock.patch("sys.stdout", new_callable=io.StringIO))

    def test_a_promotion_of_only_a_green_bump_reads_dependabot(self) -> None:
        self.assertEqual(0, self.status(promotion_pr(["uv.lock"]), page(landed(BUMP, ["uv.lock"]))))
        out = self.out.getvalue()
        self.assertIn("coverage=dependabot ", out)
        self.assertIn("COVERAGE IS DEPENDABOT: every changed file is one of 1 changed", out)
        self.assertIn("(#11)", out)
        self.assertNotIn("Merge Gate item 2 is unmet", out)

    def test_a_table_naming_all_but_the_bump_reads_dependabot(self) -> None:
        pr = promotion_pr(["a.py", "uv.lock"], table=["a.py"])
        pages = page(landed(BUMP, ["uv.lock"]), landed(FEATURE, ["a.py"], login="m"))
        self.assertEqual(0, self.status(pr, pages))
        out = self.out.getvalue()
        self.assertIn("coverage=dependabot ", out)
        self.assertIn("with 1 changed only by green Dependabot bumps (#11) left out", out)

    def test_a_table_naming_a_bumped_path_too_reads_dependabot(self) -> None:
        pr = promotion_pr(["a.py", "pyproject.toml", "uv.lock"], table=["a.py", "pyproject.toml"])
        pages = page(
            landed(BUMP, ["pyproject.toml", "uv.lock"]), landed(FEATURE, ["a.py"], login="m")
        )
        self.assertEqual(0, self.status(pr, pages))
        out = self.out.getvalue()
        self.assertIn("coverage=dependabot ", out)
        self.assertIn("with 2 changed only by", out)

    def test_a_glob_row_naming_only_the_bump_leaves_the_match(self) -> None:
        pr = promotion_pr(["a.py", "pkg/uv.lock", "pyproject.toml"], table=["a.py", "pkg/*.lock"])
        pages = page(
            landed(BUMP, ["pkg/uv.lock", "pyproject.toml"]), landed(FEATURE, ["a.py"], login="m")
        )
        self.assertEqual(0, self.status(pr, pages))
        self.assertIn("coverage=dependabot ", self.out.getvalue())

    def test_a_glob_row_naming_a_kept_path_too_stays_in_the_match(self) -> None:
        pr = promotion_pr(["pkg/a.py", "pkg/uv.lock", "pyproject.toml"], table=["pkg/*"])
        pages = page(
            landed(BUMP, ["pkg/uv.lock", "pyproject.toml"]),
            landed(FEATURE, ["pkg/a.py"], login="m"),
        )
        self.assertEqual(0, self.status(pr, pages))
        self.assertIn("coverage=dependabot ", self.out.getvalue())

    def test_a_table_missing_a_file_beside_the_bump_reads_none(self) -> None:
        pr = promotion_pr(["a.py", "b.py", "uv.lock"], table=["a.py"])
        pages = page(
            landed(BUMP, ["uv.lock"]),
            landed(FEATURE, ["a.py", "b.py"], login="m"),
        )
        self.assertEqual(0, self.status(pr, pages))
        out = self.out.getvalue()
        self.assertIn("coverage=none ", out)
        self.assertIn("names 1 path(s) where the pull request changes 2 file(s)", out)

    def test_a_direct_push_says_why_nothing_is_counted(self) -> None:
        pr = promotion_pr(["uv.lock"])
        pages = page(
            landed(BUMP, ["uv.lock"]), {"commit": {"oid": FEATURE, "associatedPullRequests": {}}}
        )
        self.assertEqual(0, self.status(pr, pages))
        out = self.out.getvalue()
        self.assertIn("coverage=none ", out)
        self.assertIn("no Dependabot bump can be counted", out)

    def test_the_merge_gate_reads_a_dependabot_reading_as_coverage_shown(self) -> None:
        pr = promotion_pr(["uv.lock"])
        codes = [code for code, _ in pr_review_answers.unmet(pr, {"coverage": "dependabot"}, [])]
        self.assertNotIn("COVERAGE_NOT_SHOWN", codes)

    def test_a_promotion_with_no_bump_reads_as_it_did(self) -> None:
        pr = promotion_pr(["a.py"])
        pages = page(landed(FEATURE, ["a.py"], login="m"))
        self.assertEqual(0, self.status(pr, pages))
        out = self.out.getvalue()
        self.assertIn("coverage=none ", out)
        self.assertNotIn("Dependabot", out)


OTHER = "e" * 40


def attesting(head: str = TIP, base: str = "develop") -> Node:
    """An owner's attestation of `head` against `base`, as `pr_review.py attest` posts it."""
    body = f"Attested.\n\n<!-- fleet-local-review: head={head} base={base} findings=0 -->"
    return {"author": {"login": "m"}, "authorAssociation": "OWNER", "body": body}


def develop(*reviews: Node, comments: tuple[Node, ...] = ()) -> Node:
    """A merged develop pull request as `Q_DEVELOP` reads it, its merged head at `TIP`."""
    return {
        "headRefOid": TIP,
        "baseRefName": "develop",
        "comments": {"nodes": list(comments)},
        "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": list(reviews)},
    }


def tabled(paths: list[str], covers: str = "", oid: str = TIP) -> Node:
    """A Copilot round on `oid` whose file table names `paths`, stating `covers`."""
    return fixtures.review(oid=oid, body=fixtures.summarized(paths, covers=covers))


def routed(commits: Node, pulls: dict[int, Node | BaseException]) -> mock.MagicMock:
    """A `follow` that pages `commits` for each walk and `pulls[n]` for develop pull request `n`."""

    def follow(query: str, owner: str, repo: str, num: int, *_: object) -> object:
        if query != promotion.Q_DEVELOP:
            return iter([commits])
        if isinstance(found := pulls[num], BaseException):
            raise found
        return iter([found])

    return mock.MagicMock(side_effect=follow)


def subset(paths: list[str], table: list[str], attest: bool = True) -> Node:
    """A promotion whose head round's table names `table` of `paths`, attested against main."""
    return fixtures.into(promotion_pr(paths, table=table), base="main", attest=attest)


class TestNotedRowBesideBumps(unittest.TestCase):
    def read(self, table: list[str], unread: str, attest: bool = True) -> tuple[str, str]:
        body = fixtures.noted(table, unread)
        pr = promotion_pr(["a.py", "uv.lock"])
        pr["reviews"] = fixtures.payload([fixtures.review(body=body)])["reviews"]
        pr = fixtures.into(pr, base="main", attest=attest)
        pr[promotion.BUMPS_KEY] = promotion.Bumps(frozenset({"uv.lock"}), (11,))
        return promotion.coverage(pr)

    def test_a_noted_row_for_a_bumped_path_leaves_the_match(self) -> None:
        self.assertEqual("dependabot", self.read(["a.py", "uv.lock"], "uv.lock", attest=False)[0])

    def test_a_noted_row_beside_bumps_is_the_local_pass_s_to_cover(self) -> None:
        for table in (["a.py"], ["a.py", "uv.lock"]):
            with self.subTest(table=table):
                self.assertEqual("local", self.read(table, "a.py")[0])
                state, why = self.read(table, "a.py", attest=False)
                self.assertEqual("none", state)
                self.assertIn("possibly not reviewed (a.py)", why)


class TestOmittedReads(fixtures.GqlCase):
    """A head table naming some changed files, with the rest read on their develop pull requests."""

    def status(self, pr: Node, follow: mock.MagicMock) -> str:
        self.answer(pr)
        with (
            mock.patch.object(pr_review, "follow", follow),
            mock.patch("sys.stdout", new_callable=io.StringIO) as out,
        ):
            self.assertEqual(0, pr_review.main(["status", "7", "--repo", "o/r"]))
        return out.getvalue()

    def two(self, pulls: dict[int, Node | BaseException]) -> tuple[Node, mock.MagicMock]:
        """`a.py` landed by the first pull request and named in the table, `b.py` by the second."""
        commits = page(
            landed(FEATURE, ["a.py"], login="m"), landed(OTHER, ["b.py"], login="m", number=12)
        )
        return subset(["a.py", "b.py"], ["a.py"]), routed(commits, pulls)

    def test_a_left_out_file_attested_on_its_pull_request_reads_local(self) -> None:
        pr, follow = self.two({12: develop(comments=(attesting(),))})
        out = self.status(pr, follow)
        self.assertIn("coverage=local ", out)
        self.assertIn("the 1 file(s) it leaves out were read where last changed (#12)", out)
        self.assertNotIn("Merge Gate item 2 is unmet", out)
        reads: list[int] = [
            c.args[3] for c in follow.call_args_list if c.args[0] == promotion.Q_DEVELOP
        ]
        self.assertEqual([12], reads)

    def test_a_table_row_on_the_merged_head_reads_local(self) -> None:
        pr, follow = self.two({12: develop(tabled(["b.py"]))})
        self.assertIn("coverage=local ", self.status(pr, follow))

    def test_a_noted_row_on_the_merged_head_reads_none(self) -> None:
        noted = fixtures.review(oid=TIP, body=fixtures.noted(["b.py"], "b.py"))
        pr, follow = self.two({12: develop(noted)})
        out = self.status(pr, follow)
        self.assertIn("coverage=none ", out)
        self.assertIn("#12, which last changed b.py, shows no read of it", out)

    def test_a_row_on_an_earlier_head_of_that_pull_request_reads_none(self) -> None:
        pr, follow = self.two({12: develop(tabled(["b.py"], oid=OTHER))})
        out = self.status(pr, follow)
        self.assertIn("coverage=none ", out)
        self.assertIn("#12, which last changed b.py, shows no read of it", out)

    def test_an_attestation_of_another_head_or_base_reads_none(self) -> None:
        for comment in (attesting(head=OTHER), attesting(base="main")):
            with self.subTest(body=comment["body"]):
                pr, follow = self.two({12: develop(comments=(comment,))})
                self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_partial_round_on_that_pull_request_reads_none(self) -> None:
        partial = tabled(["b.py"], covers="<!-- fleet-review: reviewed=1 changed=2 -->", oid=OTHER)
        pr, follow = self.two({12: develop(partial, tabled(["b.py"]))})
        self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_row_carrying_a_finding_on_the_file_reads_none(self) -> None:
        body = fixtures.summarized(["b.py"], covers="").replace(
            "| File | Description |\n| ---- | ----------- |\n| `b.py` | Prose about the change. |",
            "| File | Review notes |\n|---|---|\n| `b.py` | **[P1]** Guard the empty input. |",
        )
        self.assertIn("**[P1]**", body)
        pr, follow = self.two({12: develop(fixtures.review(oid=TIP, body=body))})
        self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_round_with_an_inline_finding_reads_none(self) -> None:
        pr, follow = self.two({12: develop({**tabled(["b.py"]), "comments": {"totalCount": 1}})})
        self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_flagging_round_counting_no_finding_reads_none(self) -> None:
        body = fixtures.overview_v2(
            open_count="0 open findings", entries=0, covers="", paths=("b.py",)
        )
        self.assertEqual("flagging", pr_review_rounds.reading({"body": body}).verdict)
        pr, follow = self.two({12: develop(fixtures.review(oid=TIP, body=body))})
        self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_round_with_only_a_suppressed_finding_reads_none(self) -> None:
        body = fixtures.summarized(["b.py"], covers="") + (
            "\n<details>\n<summary>Comments suppressed due to low confidence (1)</summary>\n\n"
            "One nit.\n</details>\n"
        )
        pr, follow = self.two({12: develop(fixtures.review(oid=TIP, body=body))})
        self.assertIn("coverage=none ", self.status(pr, follow))

    def test_a_newer_head_table_naming_nothing_leaves_every_file_out(self) -> None:
        pr, follow = self.two({11: develop(), 12: develop(comments=(attesting(),))})
        empty = fixtures.summarized([], covers="")
        pr["reviews"]["nodes"].append(fixtures.review(body=empty, at=fixtures.LATE, rid="PRR_two"))
        out = self.status(pr, follow)
        self.assertIn("coverage=none ", out)
        self.assertIn("#11, which last changed a.py, shows no read of it", out)

    def test_the_last_pull_request_to_change_a_file_decides(self) -> None:
        commits = page(
            landed(FEATURE, ["a.py", "b.py"], login="m"),
            landed(OTHER, ["b.py"], login="m", number=12),
        )
        pulls: dict[int, Node | BaseException] = {11: develop(comments=(attesting(),))}
        pulls[12] = develop()
        out = self.status(subset(["a.py", "b.py"], ["a.py"]), routed(commits, pulls))
        self.assertIn("coverage=none ", out)
        self.assertIn("#12, which last changed b.py", out)

    def test_commits_listed_out_of_history_order_are_read_in_it(self) -> None:
        commits = page(
            landed(FEATURE, ["a.py", "b.py"], login="m"),
            landed(OTHER, ["b.py"], login="m", number=12),
        )
        commits["commits"]["nodes"].reverse()
        pulls: dict[int, Node | BaseException] = {11: develop(comments=(attesting(),))}
        pulls[12] = develop()
        out = self.status(subset(["a.py", "b.py"], ["a.py"]), routed(commits, pulls))
        self.assertIn("coverage=none ", out)
        self.assertIn("#12, which last changed b.py, shows no read of it", out)

    def test_a_failed_read_reads_none_and_does_not_end_the_run(self) -> None:
        pr, follow = self.two({12: SystemExit("GraphQL request failed")})
        out = self.status(pr, follow)
        self.assertIn("coverage=none ", out)
        self.assertIn("#12, which last changed b.py, could not be read", out)

    def test_an_unattested_promotion_reads_none_and_reads_no_pull_request(self) -> None:
        commits = page(
            landed(FEATURE, ["a.py"], login="m"), landed(OTHER, ["b.py"], login="m", number=12)
        )
        follow = routed(commits, {12: develop(comments=(attesting(),))})
        pr = subset(["a.py", "b.py"], ["a.py"], attest=False)
        self.assertIn("coverage=none ", self.status(pr, follow))
        self.assertNotIn(promotion.Q_DEVELOP, walks(follow))

    def test_a_table_naming_an_unchanged_path_reads_none_and_reads_no_pull_request(self) -> None:
        commits = page(
            landed(FEATURE, ["a.py"], login="m"), landed(OTHER, ["b.py"], login="m", number=12)
        )
        follow = routed(commits, {12: develop(comments=(attesting(),))})
        pr = subset(["a.py", "b.py"], ["a.py", "c.py"])
        self.assertIn("coverage=none ", self.status(pr, follow))
        self.assertNotIn(promotion.Q_DEVELOP, walks(follow))

    def test_a_green_bump_beside_a_left_out_file_reads_local_with_its_note(self) -> None:
        commits = page(
            landed(BUMP, ["uv.lock"]),
            landed(FEATURE, ["a.py"], login="m", number=12),
            landed(OTHER, ["b.py"], login="m", number=13),
        )
        follow = routed(commits, {13: develop(comments=(attesting(),))})
        out = self.status(subset(["a.py", "b.py", "uv.lock"], ["a.py"]), follow)
        self.assertIn("coverage=local ", out)
        self.assertIn("with 1 changed only by green Dependabot bumps (#11) left out, and", out)
        self.assertIn("the 1 file(s) it leaves out were read where last changed (#13)", out)


if __name__ == "__main__":
    unittest.main()
