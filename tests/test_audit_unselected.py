#!/usr/bin/env python3
"""spec/audit_unselected.py over constructed manifests, repository trees, and hub revisions."""

from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit
import audit_develop

FILES: dict[str, Any] = {
    "baseline": [
        {"path": "RULES.md", "fidelity": "verbatim"},
        {"path": "POLICY.md", "fidelity": "verbatim", "appliesTo": ["issues", "community"]},
        {"path": "sdk.json", "fidelity": "intent", "appliesTo": ["csharp"]},
        {"path": "tasks.json", "appliesTo": ["csharp"], "reference": "snippets/tasks.json"},
    ],
    "trees": [{"source": "lib/sh", "target": "lib/fleet/sh", "appliesTo": ["host-secrets"]}],
}
HUB = {
    "RULES.md": ["rules\n"],
    "POLICY.md": ["second policy\n", "first policy\n"],
    "sdk.json": ["sdk line\n"],
    "snippets/tasks.json": ["tasks\n"],
    "lib/sh/secrets.sh": ["secrets\n"],
}


class UnselectedCarryCase(unittest.TestCase):
    """The registered hubonly.unselected check, resolved and called as the audit calls it."""

    def findings(
        self,
        held: dict[str, str | None] | None,
        *selectors: str,
        notes: tuple[str, ...] = (),
        develop: str | None = None,
    ) -> list[str]:
        run = SimpleNamespace(
            entry={"name": "Widget", "driftNotes": list(notes)},
            tree=None if held is None else set(held),
            sel=set(selectors),
            spec={"files": FILES},
            read_text=lambda path: (held or {})[path],
            unread=lambda family, path, purpose: ("DRIFT", f"{family}: unread {path}"),
        )
        check = next(c for c in audit.registered_checks() if c["id"] == "hubonly.unselected")
        with (
            mock.patch.object(audit, "git_file_history", lambda path: HUB.get(path, [])),
            mock.patch.object(audit_develop, "text", lambda root, path: develop),
        ):
            found = audit.check_function(check)(run)
        self.assertEqual({"DRIFT"} if found else set(), {kind for kind, _ in found})
        return [text for _, text in found]

    def assert_one(self, found: list[str], opening: str, holding: str) -> None:
        self.assertEqual(1, len(found), found)
        self.assertTrue(found[0].startswith(opening), found[0])
        self.assertIn(holding, found[0])

    def test_a_copy_matching_a_hub_version_is_owed_a_deletion(self) -> None:
        for label, copy in (
            ("current", "second policy\n"),
            ("past", "first policy\n"),
            ("CRLF", "first policy\r\n"),
        ):
            with self.subTest(label):
                found = self.findings({"POLICY.md": copy}, "collaborators")
                self.assert_one(
                    found, "hub-only: delete this repo's POLICY.md", "matches a hub version"
                )

    def test_a_changed_verbatim_copy_goes_to_the_maintainer(self) -> None:
        found = self.findings({"POLICY.md": "our own policy\n"}, "collaborators")
        self.assert_one(found, "hub-only: POLICY.md", "report it to the maintainer")

    def test_a_copy_of_the_develop_tip_is_a_hub_version(self) -> None:
        opening = "hub-only: delete this repo's POLICY.md"
        for copy in ("third policy\n", "third policy\r\n"):
            held: dict[str, str | None] = {"POLICY.md": copy}
            with self.subTest(copy=copy):
                found = self.findings(held, "collaborators", develop="third policy\n")
                self.assert_one(found, opening, "matches")
                found = self.findings(held, "collaborators", develop="fourth policy\n")
                self.assert_one(found, "hub-only: POLICY.md", "report it")

    def test_a_drift_note_keeps_a_copy_until_the_check_stops_reporting_it(self) -> None:
        note = "(hubonly.unselected) `POLICY.md` is the repository's own guide, kept by the maintainer."
        held: dict[str, str | None] = {"POLICY.md": "our own policy\n"}
        self.assertEqual([], self.findings(held, "collaborators", notes=(note,)))
        self.assert_one(self.findings(held, "issues", notes=(note,)), "registry:", "POLICY.md")
        self.assertTrue(audit.is_suppression_id({"types": []}, "hubonly.unselected"))

    def test_a_selected_or_absent_file_is_not_reported(self) -> None:
        self.assertEqual([], self.findings({"POLICY.md": "first policy\n"}, "issues"))
        self.assertEqual([], self.findings({"RULES.md": "rules\n"}, "collaborators"))

    def test_a_file_a_repository_can_need_on_its_own_account_is_not_judged(self) -> None:
        for path, copy in (("sdk.json", "sdk line\n"), ("tasks.json", "tasks\n")):
            with self.subTest(path):
                self.assertEqual([], self.findings({path: copy}, "docs"))

    def test_a_tree_file_is_judged_by_its_own_source(self) -> None:
        path = "lib/fleet/sh/secrets.sh"
        self.assertEqual([], self.findings({path: "secrets\n"}, "host-secrets"))
        self.assert_one(
            self.findings({path: "secrets\n"}, "docs"), f"hub-only: delete this repo's {path}", ""
        )
        self.assert_one(self.findings({path: "edited\n"}, "docs"), f"hub-only: {path}", "report it")

    def test_an_unreadable_copy_is_reported_and_an_unreadable_tree_is_left_to_its_own_check(
        self,
    ) -> None:
        self.assertEqual(
            ["hub-only: unread POLICY.md"], self.findings({"POLICY.md": None}, "collaborators")
        )
        self.assertEqual([], self.findings(None, "collaborators"))


if __name__ == "__main__":
    unittest.main()
