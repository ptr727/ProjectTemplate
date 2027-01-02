#!/usr/bin/env python3
"""spec/audit_replaced.py and its callers in spec/audit.py over constructed hub revisions."""

from __future__ import annotations

import pathlib
import sys
import unittest
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_replaced

OLD_RULE = "The hub states this rule in its first wording."


class ReplacedLineCase(unittest.TestCase):
    """files.intent also reports a copy holding text the hub has since replaced, however recent its last commit."""

    def setUp(self) -> None:
        audit.hub_last_change.cache_clear()
        self.addCleanup(audit.hub_last_change.cache_clear)

    def history(self, **texts: list[str]) -> Any:
        """Each hub file's revisions, newest text first, keyed by its name without the `.md`."""
        table = {
            f"{name}.md": [
                (f"20{29 - i}-01-01T00:00:00+00:00", f"{9 - i}" * 40, t)
                for i, t in enumerate(revisions)
            ]
            for name, revisions in texts.items()
        }
        return mock.patch.object(audit, "_git_revisions", lambda rel: table[rel])

    def held(self, now: str, before: str, copy: str, verbatim: Any = ()) -> list[str]:
        with self.history(DOC=[now, before]):
            return audit_replaced.held_lines(copy, ["DOC.md"], audit._git_revisions, verbatim)

    def test_a_replaced_line_the_copy_still_holds_is_listed(self) -> None:
        new = "The hub states this rule in its second wording."
        self.assertEqual(self.held(new, OLD_RULE, f"# {OLD_RULE}\nlocal\n"), [OLD_RULE])
        self.assertEqual(self.held(new, OLD_RULE, f"{new}\n"), [])
        self.assertEqual(self.held(new, new, f"{OLD_RULE}\n"), [], "a line the hub never held")

    def test_a_line_the_hub_still_holds_in_another_shape_is_not_replaced(self) -> None:
        for label, now in (
            ("re-indented", f"  - {OLD_RULE}"),
            ("renumbered", f"7. {OLD_RULE}"),
            ("rewrapped", "# The hub states this rule\n# in its first wording."),
            ("extended", f"{OLD_RULE} It now says more."),
            ("moved", f"## Other\n\n{OLD_RULE}"),
        ):
            with self.subTest(label):
                self.assertEqual(self.held(now, f"1. {OLD_RULE}", f"1. {OLD_RULE}"), [])

    def test_a_line_a_repository_can_hold_on_its_own_account_is_not_listed(self) -> None:
        for line in (
            "",
            "```",
            '"someword",',
            "## Branching Model",
            "[a-long-label-here]: https://example.com/some/docs/page.html",
        ):
            with self.subTest(line=line):
                self.assertEqual(self.held("Now empty.", line, line), [])

    def test_a_verbatim_section_is_left_to_its_own_check(self) -> None:
        copy = f"# Doc\n\n## Pinned\n\n{OLD_RULE}\n"
        self.assertEqual(self.held("Now empty.", OLD_RULE, copy, {"Pinned"}), [])
        self.assertEqual(self.held("Now empty.", OLD_RULE, copy, {"Other"}), [OLD_RULE])

    def trail(self, item: dict[str, Any], copy: str, committed: str) -> audit.Trail | None:
        commit = [{"commit": {"committer": {"date": committed}}}]
        with (
            self.history(DOC=["The current text.", OLD_RULE]),
            mock.patch.object(audit, "gh", lambda ep, ok404=False: commit),
        ):
            return audit.intent_trail("o/r", "main", "DOC.md", {"path": "DOC.md", **item}, copy)

    def test_a_later_commit_does_not_clear_a_copy_holding_replaced_text(self) -> None:
        newer, older = "2030-01-01T00:00:00+00:00", "2020-01-01T00:00:00+00:00"
        change = ("2029-01-01T00:00:00+00:00", "9999999")
        for label, copy, committed, want in (
            ("held, newer", OLD_RULE, newer, ("DOC.md", (None, *change), None, [OLD_RULE])),
            ("held, older", OLD_RULE, older, ("DOC.md", (older, *change), None, [OLD_RULE])),
            ("reconciled, newer", "Local text.", newer, None),
            ("reconciled, older", "Local text.", older, ("DOC.md", (older, *change), None, [])),
        ):
            with self.subTest(label):
                self.assertEqual(self.trail({}, copy, committed), want)

    def test_a_unit_judged_by_a_rule_section_is_not_read_for_replaced_lines(self) -> None:
        with mock.patch.object(audit_replaced, "held_lines", side_effect=AssertionError):
            got = self.trail({"intentRef": "DOC.md#rules"}, OLD_RULE, "2030-01-01T00:00:00+00:00")
        self.assertIsNone(got)

    def test_a_repo_owned_unit_keeps_its_own_judgment(self) -> None:
        got = self.trail({"repoOwnedKeys": ["a"]}, OLD_RULE, "2030-01-01T00:00:00+00:00")
        self.assertIsNone(got)

    def test_the_finding_names_a_capped_number_of_lines_and_an_acknowledgement_clears_it(
        self,
    ) -> None:
        lines = [f"Replaced line number {n} of the older text." for n in range(5)]
        for repo_date, says in (
            (None, "on main holds text the hub replaced in DOC.md, which last changed at 2020"),
            ("2019-01-01T00:00:00+00:00", "DOC.md changed later at 2020"),
        ):
            with self.subTest(repo_date=repo_date):
                trails: dict[str, Any] = {
                    "DOC.md": (
                        "DOC.md",
                        (repo_date, "2020-01-01T00:00:00+00:00", "abc1234"),
                        None,
                        lines,
                    )
                }
                [(level, text)] = audit.intent_findings({}, "main", trails)
                self.assertEqual(level, "DRIFT")
                self.assertIn(says, text)
                self.assertIn('It holds 5 line(s) the hub has since replaced: "Replaced', text)
                self.assertTrue(text.endswith(f'"{lines[2]}" and 2 more'), text)
                note = {"driftNotes": ["`DOC.md@abc1234` (files.intent)"]}
                self.assertEqual(audit.intent_findings(note, "main", trails), [])

    def presence_texts(self, baseline: list[dict[str, Any]], content: dict[str, str]) -> list[str]:
        spec = {"files": {"baseline": [{"appliesTo": "*", **item} for item in baseline]}}
        run = audit.Run({"name": "Widget"}, spec, "o/r", "main", {}, None, None)
        run.__dict__["sel"] = set()
        run.content.update(content)
        return [t for _, t in audit.check_files_intent(run)]

    def test_a_presence_file_is_judged_by_the_references_it_names_together(self) -> None:
        other = "Another line that only one of the references dropped."
        units = [{"path": "t.json", "reference": ref} for ref in ("A.md", "B.md")]
        with self.history(A=[other, OLD_RULE], B=["The current text.", "x", other]):
            self.assertEqual(self.presence_texts(units, {"t.json": f"{other}\nlocal\n"}), [])
            got = self.presence_texts(units, {"t.json": f"{other}\n{OLD_RULE}\n"})
        self.assertEqual(len(got), 1, got)
        self.assertIn("replaced in A.md and B.md, which last changed at 2029", got[0])
        self.assertTrue(got[0].endswith(f'replaced: "{OLD_RULE}"'), got[0])

    def test_a_reference_with_no_history_leaves_the_others_judged(self) -> None:
        units = [{"path": "t.json", "reference": ref} for ref in ("NEW.md", "DOC.md")]
        with self.history(NEW=[], DOC=["The current text.", OLD_RULE]):
            got = self.presence_texts(units, {"t.json": f"{OLD_RULE}\n"})
        self.assertEqual(len(got), 1, got)
        self.assertIn("which last changed at 2029", got[0])

    def test_only_a_presence_file_read_and_naming_a_reference_is_judged(self) -> None:
        baseline = [
            {"path": "tasks.json", "reference": "DOC.md"},
            {"path": "plain.json"},
            {"path": "pinned.json", "reference": "DOC.md", "fidelity": "verbatim"},
            {"path": "unread.json", "reference": "DOC.md"},
        ]
        content = dict.fromkeys(("tasks.json", "plain.json", "pinned.json"), f"// {OLD_RULE}")
        with self.history(DOC=["The current text.", OLD_RULE]):
            got = self.presence_texts(baseline, content)
        self.assertEqual(len(got), 1, got)
        self.assertIn("intent: tasks.json on main holds text the hub replaced in DOC.md", got[0])


if __name__ == "__main__":
    unittest.main()
