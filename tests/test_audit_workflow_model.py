#!/usr/bin/env python3
"""spec/audit_workflow_model.py over constructed AGENTS.md copies, resolved and called as the audit calls it."""

from __future__ import annotations

import pathlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any

import no_live_gh  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "spec"))
import audit

CHECK_ID = "branch.operational.declared"
SERVICE = {"kind": "service", "name": "Acme Dashboard"}
DECLARED = "**Widget** is a config. This is an **operational** repository, since Acme Dashboard loads the checkout."


class DeclarationCase(unittest.TestCase):
    """The registered branch.operational.declared check."""

    def findings(
        self,
        intro: str | None,
        model: str = "operational",
        consumer: dict[str, str] | None = None,
        carried: str = "Generic rules.",
        path: str = "AGENTS.md",
    ) -> list[str]:
        text = None if intro is None else f"# Agents\n\n{intro}\n\n## Rules\n\n{carried}\n"
        run: Any = SimpleNamespace(
            entry={"name": "Widget", "inPlaceConsumer": consumer or SERVICE},
            sel={"source-only", model},
            content={path: text},
            baseline={path: (None, {"Rules"}, {"Rules"})},
            unread=lambda family, path, purpose: ("DRIFT", f"{family}: unread {path}"),
        )
        found = audit.check_function(audit.registered_check(CHECK_ID))(run, path)
        self.assertLessEqual({kind for kind, _ in found}, {"DRIFT"})
        return [text for _, text in found]

    def test_a_declaration_naming_the_consumer_passes(self) -> None:
        for label, intro in (
            ("one line", DECLARED),
            ("wrapped", DECLARED.replace("**operational** ", "**operational**\n")),
            ("underscore italic", DECLARED.replace("**operational**", "_operational_")),
            ("underscore bold", DECLARED.replace("**operational**", "__operational__")),
            (
                "italic phrase",
                DECLARED.replace("**operational** repository", "_operational repository_"),
            ),
            (
                "bold phrase",
                DECLARED.replace("an **operational** repository", "**an operational repository**"),
            ),
            (
                "linked words",
                "This is an [operational repository](./GOVERNANCE.md), since Acme Dashboard loads it.",
            ),
            (
                "linked phrase",
                "This is [an operational repository](./GOVERNANCE.md), since Acme Dashboard loads it.",
            ),
            (
                "linked opening",
                "This [is an](./GOVERNANCE.md) operational repository, since Acme Dashboard loads it.",
            ),
            (
                "linked word",
                "This is an [operational](./GOVERNANCE.md) repository, since Acme Dashboard loads it.",
            ),
            ("code span", DECLARED.replace("**operational**", "`operational`")),
            ("hard break", DECLARED.replace("**operational** ", "**operational**\\\n")),
            ("CRLF wrap", DECLARED.replace("**operational** ", "**operational**\r\n")),
            ("wrapped phrase", DECLARED.replace("is an ", "is\nan ")),
            ("short form", DECLARED.replace("repository", "repo")),
            ("emphasized name", DECLARED.replace("Acme Dashboard", "_Acme Dashboard_")),
            ("wrapped name", DECLARED.replace("Acme Dashboard", "Acme\nDashboard")),
            ("CRLF", f"Widget.\r\n\r\n{DECLARED}"),
        ):
            with self.subTest(label):
                self.assertEqual([], self.findings(intro))

    def test_a_missing_or_partial_declaration_is_drift(self) -> None:
        for label, intro in (
            ("none", "**Widget** is a config Acme Dashboard loads."),
            ("no consumer", "This is an **operational** repository."),
            ("two paragraphs", "This is an operational repository.\n\nAcme Dashboard loads it."),
            (
                "longer word",
                "This is an inoperational repository, since Acme Dashboard is retired.",
            ),
            ("denied", "This is not an operational repository. Acme Dashboard reads it."),
            ("no longer", "This is no longer an operational repository for Acme Dashboard."),
            ("denied by prefix", "This is a non-operational repository for Acme Dashboard."),
            ("name in a longer word", DECLARED.replace("Acme", "Pacme")),
            ("code fence", f"```text\n{DECLARED}\n```"),
            ("other sense", "The operational runbook for Acme Dashboard is in OPERATIONS.md."),
        ):
            with self.subTest(label):
                [text] = self.findings(intro)
                self.assertTrue(text.startswith("workflow-model: AGENTS.md declares no"), text)
                self.assertIn("'Acme Dashboard'", text)

    def test_a_carried_section_declares_nothing(self) -> None:
        self.assertEqual(1, len(self.findings("**Widget** is a config.", carried=DECLARED)))

    def test_a_link_defined_in_a_carried_section_resolves(self) -> None:
        intro = "This is an [operational repository][model], since Acme Dashboard loads it."
        self.assertEqual([], self.findings(intro, carried="[model]: ./GOVERNANCE.md"))

    def test_the_maintainer_kind_is_named_by_its_role(self) -> None:
        maintainer = {"kind": "maintainer"}
        intro = "This is an operational repository, since the maintainer works in its documents."
        self.assertEqual([], self.findings(intro, consumer=maintainer))
        self.assertEqual(
            [], self.findings(intro.replace("r works", "rs work"), consumer=maintainer)
        )
        [text] = self.findings(DECLARED, consumer=maintainer)
        self.assertIn("'maintainer'", text)

    def test_a_name_holding_pattern_characters_is_read_literally(self) -> None:
        consumer = {"kind": "tool", "name": "Acme C++ (Beta"}
        intro = DECLARED.replace("Acme Dashboard", consumer["name"])
        self.assertEqual([], self.findings(intro, consumer=consumer))

    def test_only_an_operational_agents_file_is_read(self) -> None:
        self.assertEqual([], self.findings("**Widget** is a tool.", model="release"))
        self.assertEqual([], self.findings("**Widget** is a config.", path="GOVERNANCE.md"))

    def test_an_unread_file_is_reported_rather_than_passed(self) -> None:
        self.assertEqual(["workflow-model: unread AGENTS.md"], self.findings(None))


if __name__ == "__main__":
    unittest.main()
