#!/usr/bin/env python3
"""Drive the body's findings check against constructed pull request bodies.

A wrong answer here lets a pull request merge with a finding its body names and nothing records.
Or it holds one whose every finding links its record. So each case pins one decision.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_answers
import pr_review_findings as findings
import test_pr_review as fixtures

LINKED = "- [ ] `a.py`: wording. Reads ambiguously. Recorded on #4486."
UNLINKED = "- [ ] `b.py`: wrong output. Returns the head for the base."


def section(heading: str, *lines: str) -> str:
    """A body holding `heading` as a level-two heading with `lines` beneath it."""
    return "\n".join(("Summary.", "", f"## {heading}", "", *lines, ""))


class TestUnrecorded(unittest.TestCase):
    def test_a_linked_line_is_recorded(self) -> None:
        self.assertEqual([], findings.unrecorded(section("Recorded findings", LINKED)))

    def test_an_unlinked_line_is_named(self) -> None:
        body = section("Recorded findings", LINKED, UNLINKED)
        self.assertEqual([UNLINKED], findings.unrecorded(body))

    def test_each_findings_heading_is_read(self) -> None:
        for heading in (
            "Recorded findings",
            "Open findings",
            "Pre-existing findings, not filed",
            "Pre-existing findings, filed",
            "Dropped findings",
            "Remaining `introduced` findings",
            "Out of scope",
            "Held for the maintainer",
        ):
            with self.subTest(heading=heading):
                self.assertEqual([UNLINKED], findings.unrecorded(section(heading, UNLINKED)))

    def test_any_other_heading_is_not_read(self) -> None:
        for heading in (
            "Owed actions",
            "Observed data recorded",
            "Summary",
            "Scope",
            "Declined findings",
            "Fixed findings",
            "Resolved introduced findings",
            "Disproven findings",
        ):
            with self.subTest(heading=heading):
                self.assertEqual([], findings.unrecorded(section(heading, UNLINKED)))

    def test_a_body_with_no_findings_section_holds_nothing(self) -> None:
        for body in ("", "Fixes nothing.\n\n- a list with no link\n", "Closes on promotion: none"):
            with self.subTest(body=body):
                self.assertEqual([], findings.unrecorded(body))

    def test_each_reference_form_records_a_line(self) -> None:
        for ref in (
            "#12",
            "(#12)",
            "ptr727/ProjectTemplate#12",
            "https://github.com/ptr727/ProjectTemplate/issues/12",
            "https://github.com/ptr727/ProjectTemplate/issues/12#issuecomment-3",
        ):
            with self.subTest(ref=ref):
                body = section("Recorded findings", f"- `a.py`: style. Fine. {ref}")
                self.assertEqual([], findings.unrecorded(body))

    def test_the_pull_requests_own_number_is_no_record(self) -> None:
        line = "- [ ] `a.py`: style. Fine. From #7."
        for ref in ("#7", "https://github.com/ptr727/ProjectTemplate/issues/7"):
            with self.subTest(ref=ref):
                body = section("Recorded findings", line.replace("#7", ref))
                self.assertEqual(1, len(findings.unrecorded(body, 7)))
        body = section("Recorded findings", line + " Ledger: #4486.")
        self.assertEqual([], findings.unrecorded(body, 7))
        body = section("Recorded findings", "- `a.py`: style. Fine. ptr727/Other#7.")
        self.assertEqual([], findings.unrecorded(body, 7))

    def test_a_number_that_is_not_an_issue_reference_records_nothing(self) -> None:
        for text in ("&#12;", "page#12", "docs/a.md#heading", "issue 12", "#heading"):
            with self.subTest(text=text):
                body = section("Recorded findings", f"- `a.py`: style. Fine. {text}")
                self.assertEqual(1, len(findings.unrecorded(body)))

    def test_the_section_ends_at_a_heading_at_its_level_or_above(self) -> None:
        body = section("Recorded findings", LINKED, "", "## Owed actions", "", UNLINKED)
        self.assertEqual([], findings.unrecorded(body))
        body = section("Recorded findings", LINKED, "", "# Notes", "", UNLINKED)
        self.assertEqual([], findings.unrecorded(body))

    def test_a_subheading_stays_inside_the_section(self) -> None:
        body = section("Recorded findings", LINKED, "", "### Local pass", "", UNLINKED)
        self.assertEqual([UNLINKED], findings.unrecorded(body))

    def test_an_end_state_subheading_ends_that_part_of_the_section(self) -> None:
        for sub in ("Fixed", "Declined", "Resolved introduced findings", "Disproven"):
            with self.subTest(sub=sub):
                body = section("Review findings", LINKED, "", f"### {sub}", "", UNLINKED)
                self.assertEqual([], findings.unrecorded(body))
                body += "\n### Recorded\n\n" + UNLINKED + "\n"
                self.assertEqual([UNLINKED], findings.unrecorded(body))

    def test_a_paragraph_reading_none_is_not_an_entry(self) -> None:
        for text in ("None", "None.", "none."):
            with self.subTest(text=text):
                self.assertEqual([], findings.unrecorded(section("Recorded findings", text)))
        body = section("Recorded findings", "None found here.")
        self.assertEqual(["None found here."], findings.unrecorded(body))

    def test_a_setext_heading_opens_a_section(self) -> None:
        body = "Out of scope\n------------\n\n" + UNLINKED + "\n"
        self.assertEqual([UNLINKED], findings.unrecorded(body))

    def test_a_wrapped_or_nested_entry_is_one_entry(self) -> None:
        wrapped = section("Recorded findings", "- `a.py`: style. Reads", "  ambiguously. #4486.")
        self.assertEqual([], findings.unrecorded(wrapped))
        nested = section("Recorded findings", "- On the ledger, #4486:", "  - `a.py`: style.")
        self.assertEqual([], findings.unrecorded(nested))

    def test_paragraphs_quotes_and_table_rows_are_entries(self) -> None:
        body = section(
            "Recorded findings",
            "A paragraph naming no record.",
            "",
            "> A quote naming no record.",
            "",
            "| Where | What |",
            "| --- | --- |",
            "| `a.py` | linked, #4486 |",
            "| `b.py` | unlinked |",
        )
        self.assertEqual(
            [
                "A paragraph naming no record.",
                "> A quote naming no record.",
                "| `b.py` | unlinked |",
            ],
            findings.unrecorded(body),
        )

    def test_code_html_and_rules_are_passed_over(self) -> None:
        body = section(
            "Recorded findings", "```text", UNLINKED, "```", "", "<!-- no record -->", "", "---"
        )
        self.assertEqual([], findings.unrecorded(body))

    def test_a_long_entry_is_cut_to_its_excerpt(self) -> None:
        body = section("Recorded findings", "- " + "x" * 200)
        self.assertEqual([findings.EXCERPT], [len(line) for line in findings.unrecorded(body)])

    def test_carriage_returns_split_rows_as_the_parser_does(self) -> None:
        body = section("Recorded findings", LINKED, UNLINKED).replace("\n", "\r\n")
        self.assertEqual([UNLINKED], findings.unrecorded(body))


class TestReport(unittest.TestCase):
    def report(self, pr: dict, code: int) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = findings.report(pr, code)
        return got, out.getvalue()

    def test_a_recorded_body_keeps_the_code_and_prints_nothing(self) -> None:
        for body in (section("Recorded findings", LINKED), "", None):
            for code in (0, 42, 50):
                with self.subTest(body=body, code=code):
                    self.assertEqual((code, ""), self.report({"body": body}, code))

    def test_an_unrecorded_entry_turns_a_zero_into_fifty_on_one_line(self) -> None:
        code, out = self.report({"body": section("Recorded findings", UNLINKED, UNLINKED)}, 0)
        self.assertEqual(50, code)
        self.assertTrue(out.startswith(f"status={findings.STATUS} 2 entries "), out)
        self.assertIn("Returns the head for the base.", out)
        self.assertEqual(1, len(out.splitlines()))

    def test_a_code_the_verdict_already_holds_keeps_its_meaning(self) -> None:
        code, out = self.report({"body": section("Open findings", UNLINKED)}, 42)
        self.assertEqual(42, code)
        self.assertIn(f"status={findings.STATUS} 1 entry ", out)

    def test_the_payloads_own_number_is_read(self) -> None:
        body = section("Recorded findings", "- `a.py`: style. Fine. From #7.")
        self.assertEqual(50, self.report({"number": 7, "body": body}, 0)[0])
        self.assertEqual((0, ""), self.report({"number": 8, "body": body}, 0))

    def test_a_pull_request_no_longer_open_is_not_held(self) -> None:
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                pr = {"state": state, "body": section("Recorded findings", UNLINKED)}
                self.assertEqual((0, ""), self.report(pr, 0))


class TestRoute(unittest.TestCase):
    def test_a_merge_held_on_an_unrecorded_entry_routes_to_a_redrive(self) -> None:
        """A body edit clears the hold, so the seat that can edit the body is where it goes."""
        line = f"status={findings.STATUS} 1 entry under a findings heading in the body"
        self.assertEqual("redrive", pr_review_answers.route(50, False, line))


class TestGate(fixtures.GqlCase):
    """Through `status` and `wait`, so the wiring from the full read to the exit is held too."""

    def run_main(self, body: str, command: str) -> tuple[int, str]:
        self.answer({**fixtures.payload([fixtures.review()]), "body": body})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(pr_review.time, "sleep"):
            code = pr_review.main([command, "7", "--repo", "o/r"])
        return code, out.getvalue()

    def test_status_and_wait_hold_an_unrecorded_entry(self) -> None:
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out = self.run_main(section("Recorded findings", UNLINKED), command)
                self.assertEqual(50, code, out)
                self.assertIn(f"status={findings.STATUS} ", out)

    def test_a_recorded_body_exits_as_before(self) -> None:
        for command in ("status", "wait"):
            with self.subTest(command=command):
                code, out = self.run_main(section("Recorded findings", LINKED), command)
                self.assertEqual(0, code, out)
                self.assertNotIn(findings.STATUS, out)

    def test_the_full_read_asks_for_the_body(self) -> None:
        self.assertIn(" body number reviewThreads(", pr_review.Q_FULL)


if __name__ == "__main__":
    unittest.main()
