#!/usr/bin/env python3
"""spec/audit_pins.py's `pins.age` check on constructed fixtures, with every API read stubbed."""

from __future__ import annotations

import pathlib
import sys
import unittest
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_develop
import audit_paging
import audit_pins

HUB = "acme/hub"
NOW = datetime(2030, 6, 1, tzinfo=UTC)
SHA_OLD = "a" * 40
SHA_MID = "b" * 40
SHA_NEW = "c" * 40


def at(days_ago: float) -> datetime:
    return NOW - timedelta(days=days_ago)


def caller(*refs: str, owner: str = "acme/hub") -> str:
    jobs = "".join(
        f"  job{i}:\n    uses: {owner}/.github/workflows/validate-task.yml@{ref} # 1.0.{i}\n"
        for i, ref in enumerate(refs)
    )
    return f"name: Test\non: pull_request\njobs:\n{jobs}"


def releases(*rows: tuple[str, float, bool]) -> dict[str, audit_pins.Release]:
    return {tag: (tag, at(days), pre) for tag, days, pre in rows}


RELEASES = releases(("1.0.1", 60, False), ("1.0.2", 40, False), ("1.0.3", 5, False))
SHAS = {SHA_OLD: "1.0.1", SHA_MID: "1.0.2", SHA_NEW: "1.0.3"}


def findings(
    pins: Mapping[str, Mapping[str, list[str]] | None], notes: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    entry = {"name": "Widget", "driftNotes": list(notes)}
    return audit_pins.pin_findings(entry, pins, RELEASES, SHAS, NOW)


def pin(ref: str) -> dict[str, dict[str, list[str]]]:
    return {".github/workflows/test.yml": {ref: ["validate-task.yml"]}}


class HubPinsCase(unittest.TestCase):
    """Which `uses:` lines count as a pin on the hub's reusable workflows."""

    def test_a_job_level_hub_call_is_a_pin(self) -> None:
        self.assertEqual(
            audit_pins.hub_pins(caller(SHA_OLD), HUB), {SHA_OLD: ["validate-task.yml"]}
        )

    def test_the_owner_and_repo_match_without_case(self) -> None:
        got = audit_pins.hub_pins(caller(SHA_OLD, owner="Acme/Hub"), HUB)
        self.assertEqual(got, {SHA_OLD: ["validate-task.yml"]})

    def test_one_ref_names_each_task_once(self) -> None:
        self.assertEqual(
            audit_pins.hub_pins(caller(SHA_OLD, SHA_OLD), HUB), {SHA_OLD: ["validate-task.yml"]}
        )

    def test_another_repo_a_step_and_an_unparsed_file_are_not_pins(self) -> None:
        for label, text in (
            ("another repository", caller(SHA_OLD, owner="other/hub")),
            (
                "a step-level action",
                (
                    "jobs:\n  a:\n    runs-on: x\n    steps:\n"
                    f"      - uses: acme/hub/.github/workflows/validate-task.yml@{SHA_OLD}\n"
                ),
            ),
            ("no ref", "jobs:\n  a:\n    uses: acme/hub/.github/workflows/validate-task.yml\n"),
            ("a local call", "jobs:\n  a:\n    uses: ./.github/workflows/validate-task.yml\n"),
            ("no jobs mapping", "jobs: []\n"),
        ):
            with self.subTest(label):
                self.assertEqual(audit_pins.hub_pins(text, HUB), {})

    def test_an_unparsed_workflow_is_none(self) -> None:
        self.assertIsNone(audit_pins.hub_pins("jobs:\n  - [\n", HUB))

    def test_only_files_directly_under_workflows_are_read(self) -> None:
        tree = {
            ".github/workflows/a.yml",
            ".github/workflows/b.yaml",
            ".github/workflows/sub/c.yml",
            ".github/workflows/notes.md",
            "catalog/x.yml",
        }
        self.assertEqual(
            audit_pins.workflow_paths(tree),
            [".github/workflows/a.yml", ".github/workflows/b.yaml"],
        )


class PinFindingsCase(unittest.TestCase):
    """The two severities, the hold, and the stale hold."""

    def test_a_pin_on_the_newest_release_reports_nothing(self) -> None:
        self.assertEqual(findings(pin(SHA_NEW)), [])

    def test_a_pin_superseded_within_the_bound_is_an_advisory_with_its_count(self) -> None:
        got = findings(pin(SHA_MID))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("(1.0.2), 1 release(s) behind 1.0.3", got[0][1])

    def test_a_pin_superseded_past_the_bound_is_drift(self) -> None:
        got = findings(pin(SHA_OLD))
        self.assertEqual([k for k, _ in got], ["DRIFT"])
        self.assertIn("2 release(s) behind 1.0.3", got[0][1])
        self.assertIn("superseded 40 days ago", got[0][1])
        self.assertIn("(pins.age)", got[0][1])

    def test_a_tag_ref_resolves_like_its_commit(self) -> None:
        for ref in ("1.0.1", SHA_OLD.upper()):
            with self.subTest(ref):
                got = findings(pin(ref))
                self.assertEqual([k for k, _ in got], ["DRIFT"])
                self.assertIn("(1.0.1), 2 release(s) behind 1.0.3", got[0][1])

    def test_a_ref_naming_no_release_is_an_advisory(self) -> None:
        got = findings(pin("main"))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("no hub release", got[0][1])

    def test_a_held_pin_past_the_bound_is_an_advisory(self) -> None:
        got = findings(pin(SHA_OLD), ("Held at 1.0.1 for a regression (pins.age).",))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("held by a driftNote", got[0][1])

    def test_a_hold_with_no_pin_behind_is_stale(self) -> None:
        for label, pins in (("a pin on the newest release", pin(SHA_NEW)), ("no pin at all", {})):
            with self.subTest(label):
                got = findings(pins, ("Held for a regression (pins.age).",))
                self.assertEqual(got, [("DRIFT", got[-1][1])])
                self.assertIn("Delete the note", got[-1][1])

    def test_a_hold_on_a_pin_still_within_the_bound_is_not_stale(self) -> None:
        got = findings(pin(SHA_MID), ("Held for a regression (pins.age).",))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])

    def test_an_unparsed_workflow_is_drift_that_keeps_a_hold(self) -> None:
        got = findings({".github/workflows/a.yml": None}, ("Held (pins.age).",))
        self.assertEqual([k for k, _ in got], ["DRIFT"])
        self.assertIn("does not parse as YAML", got[0][1])

    def test_an_unparsed_baseline_workflow_is_left_to_its_interface_check(self) -> None:
        path = ".github/workflows/a.yml"
        entry = {"name": "Widget", "driftNotes": ["Held (pins.age)."]}
        got = audit_pins.pin_findings(entry, {path: None}, RELEASES, SHAS, NOW, {path})
        self.assertEqual(got, [])

    def test_a_hold_is_not_stale_while_a_pin_s_age_is_unread(self) -> None:
        got = findings(pin("main"), ("Held for a regression (pins.age).",))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])

    def test_releases_order_by_version_not_by_publish_time(self) -> None:
        rows = releases(("1.0.9", 50, False), ("1.0.10", 45, False), ("1.0.8", 1, False))
        entry: dict[str, Any] = {"name": "Widget"}
        self.assertEqual(audit_pins.pin_findings(entry, pin("1.0.10"), rows, {}, NOW), [])
        got = audit_pins.pin_findings(entry, pin("1.0.8"), rows, {}, NOW)
        self.assertEqual([k for k, _ in got], ["DRIFT"])
        self.assertIn("2 release(s) behind 1.0.10, superseded 50 days ago", got[0][1])

    def test_a_prerelease_orders_below_its_stable_release(self) -> None:
        key = audit_pins.version_key
        self.assertLess(key("1.0.3-rc") or (), key("1.0.3") or ())
        self.assertGreater(key("1.0.3-rc") or (), key("1.0.2") or ())

    def test_a_cached_empty_workflow_is_not_read_again(self) -> None:
        read = mock.Mock(return_value="on: push")
        self.assertEqual(audit_pins._workflow_text("w.yml", "", read), "")
        read.assert_not_called()
        self.assertEqual(audit_pins._workflow_text("w.yml", None, read), "on: push")

    def test_a_tag_of_another_shape_is_unread(self) -> None:
        self.assertEqual(audit_pins.version_key("2.0.1509"), (2, 0, 1509, 1))
        self.assertEqual(audit_pins.version_key("1.0.59-gad39ee1061"), (1, 0, 59, 0))
        self.assertIsNone(audit_pins.version_key("v1.0"))
        got = audit_pins.pin_findings({}, pin("v1.0"), releases(("v1.0", 50, False)), {}, NOW)
        self.assertIn("no hub release", got[0][1])

    def test_a_prerelease_is_never_the_release_a_pin_trails(self) -> None:
        rows = releases(("1.0.1", 10, False), ("1.0.0-pre", 50, True), ("2.0.0-pre", 1, True))
        entry: dict[str, Any] = {"name": "Widget"}
        self.assertEqual(audit_pins.pin_findings(entry, pin("1.0.1"), rows, {}, NOW), [])
        got = audit_pins.pin_findings(entry, pin("1.0.0-pre"), rows, {}, NOW)
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("1 release(s) behind 1.0.1", got[0][1])


class PagedReadsCase(unittest.TestCase):
    """The one paged reader the audit's listings share."""

    def test_a_full_last_page_asks_for_one_more_with_page_last(self) -> None:
        for path, joiner in (("repos/a/b/releases", "?"), ("user/repos?affiliation=owner", "&")):
            with self.subTest(path=path):
                read = mock.Mock(side_effect=[[1, 2], []])
                self.assertEqual(audit_paging.paged(read, path, 2), [1, 2])
                want = [mock.call(f"{path}{joiner}per_page=2&page={n}") for n in (1, 2)]
                self.assertEqual(read.call_args_list, want)

    def test_an_empty_response_raises_naming_the_page_asked(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            audit_paging.paged(lambda _: None, "repos/a/b/releases", 2)
        want = "gh api repos/a/b/releases?per_page=2&page=1: returned an empty response"
        self.assertEqual(str(ctx.exception), want)


class PinAgeReadsCase(unittest.TestCase):
    """What the check reads, through stubbed `gh` and file reads."""

    @staticmethod
    def reader(pages: list[list[dict[str, Any]]], calls: list[str]) -> Callable[[str], Any]:
        refs = [
            {"ref": "refs/tags/1.0.1", "object": {"type": "commit", "sha": SHA_OLD}},
            {"ref": "refs/tags/1.0.3", "object": {"type": "tag", "sha": SHA_NEW}},
        ]

        def read(path: str) -> Any:
            calls.append(path)
            if path.startswith(f"repos/{HUB}/releases?"):
                return pages[int(path.rsplit("=", 1)[1]) - 1]
            if path == f"repos/{HUB}/git/matching-refs/tags/":
                return refs
            raise AssertionError(path)

        return read

    @staticmethod
    def release(tag: str, days: float, **extra: Any) -> dict[str, Any]:
        published = at(days).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"tag_name": tag, "published_at": published, **extra}

    def run_check(
        self, read: Any, tree: set[str] | None, text: str, notes: tuple[str, ...] = ()
    ) -> list[tuple[str, str]]:
        entry = {"name": "Widget", "driftNotes": list(notes)}
        return audit_pins.pin_age_findings(entry, HUB, tree, lambda _: text, read, {}, NOW)

    def test_an_unparsed_workflow_is_drift_unless_the_baseline_read_it(self) -> None:
        path = ".github/workflows/test.yml"
        entry: dict[str, Any] = {"name": "Widget"}
        bad = "jobs:\n  - [\n"
        read = self.reader([], [])
        outside = audit_pins.pin_age_findings(entry, HUB, {path}, lambda _: bad, read, {}, NOW)
        self.assertEqual([k for k, _ in outside], ["DRIFT"])
        content: dict[str, str | None] = {path: bad}
        baseline = audit_pins.pin_age_findings(
            entry, HUB, {path}, lambda _: None, read, content, NOW
        )
        self.assertEqual(baseline, [])

    def test_a_workflow_the_baseline_read_is_not_read_again(self) -> None:
        read = self.reader([[self.release("1.0.1", 60), self.release("1.0.3", 40)]], [])
        path = ".github/workflows/test.yml"

        def read_text(name: str) -> str:
            raise AssertionError(name)

        entry: dict[str, Any] = {"name": "Widget"}
        content: dict[str, str | None] = {path: caller(SHA_OLD)}
        got = audit_pins.pin_age_findings(entry, HUB, {path}, read_text, read, content, NOW)
        self.assertEqual([k for k, _ in got], ["DRIFT"])

    def test_releases_page_until_a_short_page_and_drafts_drop_out(self) -> None:
        calls: list[str] = []
        first = [self.release(f"0.0.{i}", 400 - i) for i in range(100)]
        second = [self.release("1.0.1", 60), self.release("1.0.9", 1, draft=True)]
        second.append(self.release("1.0.3", 40))
        read = self.reader([first, second], calls)
        got = self.run_check(read, {".github/workflows/test.yml"}, caller(SHA_OLD))
        self.assertEqual([k for k, _ in got], ["DRIFT"])
        self.assertIn("(1.0.1), 1 release(s) behind 1.0.3", got[0][1])
        self.assertEqual(sum("releases?" in c for c in calls), 2)

    def test_an_annotated_tag_commit_names_no_release(self) -> None:
        read = self.reader([[self.release("1.0.3", 1)]], [])
        got = self.run_check(read, {".github/workflows/test.yml"}, caller(SHA_NEW))
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("no hub release", got[0][1])

    def test_no_pin_reads_no_release(self) -> None:
        calls: list[str] = []
        got = self.run_check(self.reader([], calls), {".github/workflows/test.yml"}, "on: push\n")
        self.assertEqual((got, calls), ([], []))

    def test_an_unread_tree_reports_nothing_even_under_a_hold(self) -> None:
        calls: list[str] = []
        got = self.run_check(self.reader([], calls), None, "", ("Held (pins.age).",))
        self.assertEqual((got, calls), ([], []))

    def test_an_empty_response_or_unread_workflow_is_one_error(self) -> None:
        tree = {".github/workflows/test.yml"}
        empty = self.run_check(lambda _: None, tree, caller(SHA_OLD))
        self.assertEqual([k for k, _ in empty], ["ERROR"])
        self.assertIn("returned an empty response", empty[0][1])
        entry: dict[str, Any] = {"name": "Widget"}
        unread = audit_pins.pin_age_findings(
            entry, HUB, tree, lambda _: None, self.reader([], []), {}, NOW
        )
        self.assertEqual([k for k, _ in unread], ["ERROR"])
        self.assertIn("no inline content", unread[0][1])

    def test_a_failed_read_is_one_error(self) -> None:
        def read(path: str) -> Any:
            raise RuntimeError(f"gh api {path}: HTTP 502")

        got = self.run_check(read, {".github/workflows/test.yml"}, caller(SHA_OLD))
        self.assertEqual([k for k, _ in got], ["ERROR"])
        self.assertIn("HTTP 502", got[0][1])


class AuditWiringCase(unittest.TestCase):
    """How spec/audit.py runs the check and treats its ADVISORY kind."""

    def test_the_check_reads_the_hub_under_the_audited_repository_s_owner(self) -> None:
        run = audit.Run({"name": "Widget"}, {}, "acme/Widget", "main", {}, None, None)
        run.__dict__["tree"] = {".github/workflows/test.yml"}
        seen: list[Any] = []

        def fake(entry: Any, hub: str, tree: Any, text: Any, read: Any, content: Any) -> list[Any]:
            seen.append((hub, tree, read is audit.gh, content is run.content))
            return []

        with (
            mock.patch.object(audit, "hub_repo_name", lambda: "hub"),
            mock.patch.object(audit_pins, "pin_age_findings", fake),
        ):
            self.assertEqual(audit.check_function(audit.registered_check("pins.age"))(run), [])
        self.assertEqual(seen, [(HUB, {".github/workflows/test.yml"}, True, True)])

    def test_a_hold_is_a_suppression_on_every_repository(self) -> None:
        self.assertTrue(audit.is_suppression_id({"types": ["docs"]}, "pins.age"))
        self.assertTrue(audit.is_suppression_id({"types": ["python"]}, "pins.age"))

    def test_an_advisory_is_not_an_open_finding_for_the_driftnote_check(self) -> None:
        entry = {"name": "Widget", "driftNotes": ["Rollout still owed."]}
        run = audit.Run(entry, {"types": {"types": {}}}, "o/r", "main", {}, None, None)
        run.findings = [("ADVISORY", "pins: behind")]
        got = audit.check_function(audit.registered_check("registry.driftnotes"))(run)
        self.assertEqual(len(got), 1)
        self.assertIn("but the audit is clean", got[0][1])

    def test_the_issue_lists_advisories_in_their_own_section(self) -> None:
        found = [("DRIFT", "a drift"), ("ADVISORY", "pins: an advisory")]
        title, body = audit.render_issue({"name": "Widget"}, found, "main", "c0ffee", "now", "hub")
        self.assertIn("(1 detected finding)", title)
        advisory = body.index("## Advisory")
        self.assertGreater(advisory, body.index("## Converge"))
        self.assertIn("- pins: an advisory\n", body[advisory:])
        self.assertNotIn("an advisory", body[:advisory])

    def test_a_repository_with_only_advisories_reads_clean(self) -> None:
        found = [("ADVISORY", "pins: an advisory")]
        title, body = audit.render_issue({"name": "Widget"}, found, "main", "c0ffee", "now", "hub")
        self.assertIn("(0 detected findings)", title)
        self.assertIn("The deterministic checks are clean", body)

    def test_a_branch_override_is_stamped_and_regenerated(self) -> None:
        _, plain = audit.render_issue({"name": "Widget"}, [], "main", "c0ffee", "now", "hub")
        _, branched = audit.render_issue(
            {"name": "Widget"}, [], "main", "c0ffee", "now", "hub", branch="feature/x"
        )
        self.assertNotIn("branch override", plain)
        self.assertIn("--script spec/audit.py --issue Widget`", plain)
        self.assertIn("audit run now | hub hub | branch override feature/x`", branched)
        self.assertIn("--script spec/audit.py --branch feature/x --issue Widget`", branched)

    def test_a_markdown_letter_converges_while_others_stay_must_fix(self) -> None:
        found = [
            ("LETTER", "markdown: a heading"),
            ("LETTER", "workspace: absent"),
            ("DEFECT", "d"),
        ]
        _, body = audit.render_issue({"name": "Widget"}, found, "main", "c0ffee", "now", "hub")
        converge = body.index("## Converge")
        self.assertLess(body.index("workspace: absent"), converge)
        self.assertLess(body.index("- **DEFECT** d"), converge)
        self.assertGreater(body.index("- markdown: a heading"), converge)
        self.assertNotIn("**LETTER** markdown:", body)
        self.assertIn("A `markdown:` or `readme:` item is a repo-owned", body)

    def test_a_readme_letter_converges_with_the_markdown_ones(self) -> None:
        found = [("LETTER", "readme: no section"), ("LETTER", "markdown: a heading")]
        _, body = audit.render_issue({"name": "Widget"}, found, "main", "c0ffee", "now", "hub")
        self.assertNotIn("## Must fix", body)
        self.assertGreater(body.index("- readme: no section"), body.index("## Converge"))

    def test_pending_markers_include_planned_and_yet(self) -> None:
        for word in ("planned", "yet"):
            with self.subTest(word=word):
                self.assertIn(word, audit.PENDING_MARKERS)
        entry = {"name": "Widget", "driftNotes": ["Rollout is planned."]}
        run = audit.Run(entry, {"types": {"types": {}}}, "o/r", "main", {}, None, None)
        got = audit.check_function(audit.registered_check("registry.driftnotes"))(run)
        self.assertEqual(len(got), 1)
        self.assertIn("but the audit is clean", got[0][1])

    def test_a_tree_file_matching_develop_is_an_advisory(self) -> None:
        entries = {"dst/a": "blob-develop"}
        with (
            mock.patch.object(audit, "canonical_blob_sha", return_value="blob-main"),
            mock.patch.object(audit, "git_blob_in_file_history", return_value=False),
            mock.patch.object(audit_develop, "blob_sha", return_value="blob-develop"),
        ):
            got = audit._tree_file_findings("src/a", "dst/a", entries)
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertIn("matches the hub develop canonical, ahead of main", got[0][1])

    def test_a_tree_file_unknown_to_develop_keeps_the_drift(self) -> None:
        entries = {"dst/a": "blob-other"}
        for develop in (None, "blob-develop"):
            with (
                self.subTest(develop=develop),
                mock.patch.object(audit, "canonical_blob_sha", return_value="blob-main"),
                mock.patch.object(audit, "git_blob_in_file_history", return_value=False),
                mock.patch.object(audit_develop, "blob_sha", return_value=develop),
            ):
                got = audit._tree_file_findings("src/a", "dst/a", entries)
            self.assertEqual([k for k, _ in got], ["DRIFT"])

    def test_a_verbatim_file_matching_develop_is_an_advisory(self) -> None:
        with (
            mock.patch.object(audit, "canonical_current_text", return_value="main text\n"),
            mock.patch.object(audit, "git_file_history", return_value=["old text\n"]),
            mock.patch.object(audit_develop, "text", return_value="develop text\n"),
        ):
            got = audit.check_verbatim("f", "develop text\n", "src/f")
            unrelated = audit.check_verbatim("f", "edited text\n", "src/f")
        self.assertEqual([k for k, _ in got], ["ADVISORY"])
        self.assertEqual([k for k, _ in unrelated], ["DRIFT"])

    def test_a_verbatim_file_with_no_develop_copy_keeps_the_drift(self) -> None:
        with (
            mock.patch.object(audit, "canonical_current_text", return_value="main text\n"),
            mock.patch.object(audit, "git_file_history", return_value=[]),
            mock.patch.object(audit_develop, "text", return_value=None),
        ):
            got = audit.check_verbatim("f", "develop text\n", "src/f")
        self.assertEqual([k for k, _ in got], ["DRIFT"])

    def test_the_develop_reader_parses_modes_and_failures(self) -> None:
        def reply(code: int, out: str = "") -> mock.Mock:
            return mock.Mock(returncode=code, stdout=out)

        listings = {
            "100644 blob abc123\tf": "abc123",
            "120000 blob abc123\tf": None,
            "040000 tree abc123\tf": None,
            "": None,
        }
        for listing, expected in listings.items():
            with self.subTest(listing=listing):
                audit_develop.blob_sha.cache_clear()
                with (
                    mock.patch.object(audit_develop, "rev", return_value="tip"),
                    mock.patch.object(audit_develop, "_git", return_value=reply(0, listing)),
                ):
                    self.assertEqual(audit_develop.blob_sha("root", "f"), expected)
        audit_develop.rev.cache_clear()
        with mock.patch.object(audit_develop, "_git", return_value=reply(1)):
            self.assertIsNone(audit_develop.rev("root"))
        audit_develop.text.cache_clear()
        with mock.patch.object(audit_develop, "rev", return_value=None):
            self.assertIsNone(audit_develop.text("root", "f"))


if __name__ == "__main__":
    unittest.main()
