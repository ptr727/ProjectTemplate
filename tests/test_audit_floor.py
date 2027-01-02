#!/usr/bin/env python3
"""spec/audit_floor.py over constructed version.json histories, and its registration in spec/audit.py."""

import base64
import json
import pathlib
import sys
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_floor

AGENT = "Bump the floor\n\nCo-authored-by: Claude Opus 5.5 <noreply@anthropic.com>\n"
HUMAN = "Bump the floor\n\nCo-authored-by: Jane Example <jane@example.com>\n"
SLUG = "o/r"


def sha(n: int) -> str:
    return f"{n:040x}"


def commit(n: int, message: str, parents: tuple[int, ...] = ()) -> dict[str, Any]:
    """A commits API entry for commit `n`, its parents defaulting to `n - 1`."""
    return {
        "sha": sha(n),
        "parents": [{"sha": sha(p)} for p in (parents or (n - 1,))],
        "commit": {"message": message, "committer": {"date": "2026-07-27T10:00:00Z"}},
    }


def version(text: str | None) -> str | None:
    return None if text is None else json.dumps({"version": text})


class FloorCase(unittest.TestCase):
    """The floor a version.json text carries."""

    def test_major_minor_is_read_from_each_version_shape(self) -> None:
        for text, expected in (("2.15", "2.15"), ("2.15-preview", "2.15"), ("v1.0", "1.0")):
            with self.subTest(text=text):
                self.assertEqual(audit_floor.floor(version(text)), expected)

    def test_no_readable_floor_is_none(self) -> None:
        for text in (None, "not json", json.dumps({"other": "1.0"}), version("next")):
            with self.subTest(text=text):
                self.assertIsNone(audit_floor.floor(text))

    def test_a_malformed_shape_in_an_old_commit_is_none(self) -> None:
        for text in (json.dumps(["2.15"]), json.dumps("2.15"), json.dumps({"version": 2.15})):
            with self.subTest(text=text):
                self.assertIsNone(audit_floor.floor(text))


class AttributionCase(unittest.TestCase):
    """Which commit messages carry an agent's attribution line."""

    def test_agent_trailers_match_in_any_case(self) -> None:
        for line in (
            "Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>",
            "CO-AUTHORED-BY: Copilot <175728472+Copilot@users.noreply.github.com>",
            "co-authored-by: opencode <noreply@opencode.example>",
        ):
            with self.subTest(line=line):
                self.assertTrue(audit_floor.agent_authored(f"Subject\n\n{line}\n"))

    def test_a_human_trailer_or_an_agent_named_in_the_body_does_not_match(self) -> None:
        self.assertFalse(audit_floor.agent_authored(HUMAN))
        self.assertFalse(audit_floor.agent_authored("Subject\n\nAsked Claude to review it.\n"))

    def test_a_generated_with_line_naming_an_agent_matches(self) -> None:
        for line in (
            "\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)",
            "Generated with [Claude Code](https://claude.com/claude-code)",
            "Generated with GitHub Copilot",
        ):
            with self.subTest(line=line):
                self.assertTrue(audit_floor.agent_authored(f"Subject\n\nBody.\n\n{line}"))

    def test_generated_with_inside_a_sentence_does_not_match(self) -> None:
        for text in (
            "The table is generated with Claude Code.",
            "Drop the footer reading Generated with [Claude Code](https://claude.com/claude-code).",
            "The notes in this release were\ngenerated with Claude Code.",
        ):
            with self.subTest(text=text):
                self.assertFalse(audit_floor.agent_authored(f"Subject\n\n{text}\n"))

    def test_a_generated_with_line_naming_no_agent_does_not_match(self) -> None:
        for text in (
            "\U0001f916 Generated with [Hugo](https://gohugo.io)",
            "Generated with Hugo.\nClaude reviewed it.",
        ):
            with self.subTest(text=text):
                self.assertFalse(audit_floor.agent_authored(f"Subject\n\n{text}\n"))


class MovesCase(unittest.TestCase):
    """The agent-attributed commits whose own change moved the floor."""

    def moved(
        self, commits: list[dict[str, Any]], texts: dict[int, str | None]
    ) -> list[tuple[str, str, str, str]]:
        return audit_floor.moves(commits, lambda s: texts.get(int(s, 16)))

    def test_an_agent_move_is_reported_in_either_direction(self) -> None:
        texts = {1: version("2.13"), 2: version("2.14"), 3: version("2.13")}
        moved = self.moved([commit(3, AGENT), commit(2, AGENT)], texts)
        self.assertEqual(
            moved,
            [(sha(3), "2026-07-27", "2.14", "2.13"), (sha(2), "2026-07-27", "2.13", "2.14")],
        )

    def test_a_human_move_is_not_reported(self) -> None:
        self.assertEqual(
            self.moved([commit(2, HUMAN)], {1: version("2.13"), 2: version("2.14")}), []
        )

    def test_an_agent_edit_keeping_the_floor_is_not_reported(self) -> None:
        texts = {1: version("2.14"), 2: version("2.14-preview")}
        self.assertEqual(self.moved([commit(2, AGENT)], texts), [])

    def test_creating_the_file_moves_no_floor_and_a_merge_commit_is_not_read(self) -> None:
        texts = {1: None, 2: version("1.0"), 3: version("1.1"), 4: version("1.1")}
        reads: list[str] = []

        def read(s: str) -> str | None:
            reads.append(s)
            return texts.get(int(s, 16))

        commits = [commit(4, AGENT, (1, 3)), commit(2, AGENT), commit(0, AGENT, ())]
        commits[2]["parents"] = []
        self.assertEqual(audit_floor.moves(commits, read), [])
        self.assertNotIn(sha(4), reads)
        self.assertIn(sha(1), reads)


class FindingsCase(unittest.TestCase):
    """Each unacknowledged move, and each acknowledgement covering none."""

    MOVE = (sha(7), "2026-07-27", "2.14", "2.15")

    def test_an_unacknowledged_move_names_its_commit_and_floors(self) -> None:
        [(severity, text)] = audit_floor.findings([self.MOVE], "develop", [])
        self.assertEqual(severity, "DRIFT")
        for part in ("2.14 -> 2.15", sha(7)[:7], "develop", f"({audit_floor.CHECK_ID})"):
            self.assertIn(part, text)

    def test_a_short_sha_acknowledgement_clears_its_move(self) -> None:
        self.assertEqual(audit_floor.findings([self.MOVE], "develop", [[sha(7)[:7]]]), [])

    def test_two_acknowledgements_of_one_move_are_both_used(self) -> None:
        self.assertEqual(audit_floor.findings([self.MOVE], "develop", [[sha(7)[:7], sha(7)]]), [])

    def test_an_acknowledgement_covering_no_move_is_reported(self) -> None:
        [(severity, text)] = audit_floor.findings([], "develop", [["abcdef1"]])
        self.assertEqual(severity, "DRIFT")
        self.assertIn("abcdef1", text)

    def test_each_note_reports_its_own_stale_acknowledgements_capped(self) -> None:
        spans = [[f"abcde{n:02}" for n in range(7)], ["fedcba9"]]
        first, second = [t for _, t in audit_floor.findings([], "develop", spans)]
        self.assertTrue(first.endswith("abcde04 and 2 more"), first)
        self.assertTrue(second.endswith("fedcba9"), second)


def contents(text: str) -> dict[str, str]:
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


class CheckCase(unittest.TestCase):
    """The registered check over a fake gh, from the tree gate to the driftNote acknowledgement."""

    calls: list[str]

    def gh_for(self, commits: list[dict[str, Any]], texts: dict[int, str]) -> Callable[..., Any]:
        """A gh stand-in serving `commits` a page at a time and each version.json text, recording each path in `self.calls`."""
        self.calls = calls = []

        def gh(path: str, ok404: bool = False) -> Any:
            calls.append(path)
            if path.startswith(f"repos/{SLUG}/commits?"):
                page = int(path.rsplit("page=", 1)[1])
                size = audit_floor.PAGE
                return commits[(page - 1) * size : page * size]
            text = texts.get(int(path.rsplit("ref=", 1)[1], 16))
            return None if text is None else contents(text)

        return gh

    def run_for(self, tree: set[str] | None, notes: list[str] | None = None) -> SimpleNamespace:
        entry = {"name": "r", "driftNotes": notes or []}
        return SimpleNamespace(tree=tree, slug=SLUG, ref=sha(99), ground="main", entry=entry)

    def floor_check(self, run: SimpleNamespace, gh: Any) -> list[tuple[str, str]]:
        """The check with spec/audit.py's own helpers, its reads going to `gh`."""
        with mock.patch.object(audit, "gh", gh):
            return audit_floor.check(run, gh, audit.spanned_notes, audit.read_baseline_file)

    def test_an_empty_history_page_is_a_failed_read(self) -> None:
        with self.assertRaises(RuntimeError):
            self.floor_check(self.run_for({"version.json"}), lambda path, ok404=False: None)

    def test_a_tree_without_version_json_reads_nothing(self) -> None:
        gh = self.gh_for([], {})
        for tree in (None, {"README.md"}):
            with self.subTest(tree=tree):
                self.assertEqual(self.floor_check(self.run_for(tree), gh), [])
        self.assertEqual(self.calls, [])

    def test_an_acknowledgement_without_version_json_is_stale(self) -> None:
        gh = self.gh_for([], {})
        note = f"({audit_floor.CHECK_ID}) Floor move confirmed: `abcdef1`."
        [(severity, text)] = self.floor_check(self.run_for({"README.md"}, [note]), gh)
        self.assertEqual(severity, "DRIFT")
        self.assertIn("abcdef1", text)
        self.assertEqual(self.calls, [])

    def test_every_page_of_history_is_read(self) -> None:
        texts = {n: version(f"1.{n}") or "" for n in range(6)}
        gh = self.gh_for([commit(n, AGENT) for n in range(5, 0, -1)], texts)
        with mock.patch.object(audit_floor, "PAGE", 2):
            found = self.floor_check(self.run_for({"version.json"}), gh)
        self.assertEqual(len(found), 5)
        self.assertEqual(sum("commits?" in c for c in self.calls), 3)

    def test_a_driftnote_acknowledges_a_move_by_sha(self) -> None:
        gh = self.gh_for([commit(2, AGENT)], {1: version("2.14") or "", 2: version("2.15") or ""})
        note = f"({audit_floor.CHECK_ID}) Floor move confirmed: `{sha(2)[:7]}`."
        run = self.run_for({"version.json"}, [note])
        self.assertEqual(self.floor_check(run, gh), [])
        self.assertEqual(len(self.floor_check(self.run_for({"version.json"}), gh)), 1)

    def test_audit_registers_the_check(self) -> None:
        [check] = [c for c in audit.registered_checks() if c["id"] == audit_floor.CHECK_ID]
        self.assertIs(audit.check_function(check).func, audit_floor.check)
        self.assertEqual(check["scope"], "repo")
        gh = self.gh_for([commit(2, AGENT)], {1: version("2.14") or "", 2: version("2.15") or ""})
        with mock.patch.object(audit, "gh", gh):
            registered = audit.check_function(check)
            self.assertEqual(len(registered(self.run_for({"version.json"}))), 1)

    def test_an_acknowledging_driftnote_is_not_a_stale_note(self) -> None:
        self.assertTrue(audit.is_suppression_id({"types": []}, audit_floor.CHECK_ID))


if __name__ == "__main__":
    unittest.main()
