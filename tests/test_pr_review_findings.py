#!/usr/bin/env python3
"""Drive the body's findings check against constructed pull request bodies.

A wrong answer here lets a pull request merge with a finding its body names and nothing records.
Or it holds one whose every finding links its record. So each case pins one decision.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_findings as findings
import pr_review_routes
import pr_review_title
import test_pr_review as fixtures
from pr_review_payload import Node

LINKED = "- [ ] `a.py`: wording. Reads ambiguously. Recorded on #4486."
UNLINKED = "- [ ] `b.py`: wrong output. Returns the head for the base."
OPENING = "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->"
CLOSING = "<!-- end of auto-generated comment: release notes by coderabbit.ai -->"
NOTES = [OPENING, "", "<!-- coderabbit-ai-generated:v1 -->", "", "## Summary by CodeRabbit", ""]
NOTES += ["* **Tests**", "  * Added coverage.", "", CLOSING]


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
        self.assertEqual([], findings.unrecorded(body, 7, "ptr727/ProjectTemplate"))

    def own(self, ref: str, repo: str = "o/r") -> list[str]:
        """What a findings entry holding only `ref` leaves unrecorded on pull request 7 of `repo`."""
        body = section("Recorded findings", f"- `a.py`: style. Fine. From {ref}.")
        return findings.unrecorded(body, 7, repo)

    def test_a_reference_is_own_by_repository_and_number_together(self) -> None:
        for ref in (
            "#7",
            "o/r#7",
            "O/R#7",
            "https://github.com/o/r/issues/7",
            "HTTPS://GitHub.com/O/R/issues/7#x",
        ):
            with self.subTest(ref=ref):
                self.assertEqual(1, len(self.own(ref)))
        for ref in ("o/other#7", "https://github.com/o/other/issues/7", "o/r#8", "#8"):
            with self.subTest(ref=ref):
                self.assertEqual([], self.own(ref))

    def test_a_payload_without_the_repository_compares_the_number_alone(self) -> None:
        for ref in ("#7", "o/r#7", "o/other#7", "https://github.com/o/other/issues/7"):
            with self.subTest(ref=ref):
                self.assertEqual(1, len(self.own(ref, "")))
        self.assertEqual([], self.own("o/other#8", ""))

    def test_a_path_anchor_is_no_record(self) -> None:
        for entry in (
            "- [ ] `docs/a.md#12`: style. x. From #7.",
            "- [ ] [docs](docs/a.md#12): style. x. From #7.",
            "- [ ] [docs](https://example.com/page#12): style. x. From #7.",
        ):
            with self.subTest(entry=entry):
                self.assertEqual(
                    1, len(findings.unrecorded(section("Recorded findings", entry), 7))
                )

    def test_an_issues_url_needs_a_boundary_after_its_number(self) -> None:
        url = "https://github.com/o/r/issues/12"
        for tail in ("abc", "1x", "_"):
            with self.subTest(tail=tail):
                self.assertEqual(1, len(self.own(url + tail)))
        for tail in ("", "#issuecomment-3", "?x=1", "/", ".", ")"):
            with self.subTest(tail=tail):
                self.assertEqual([], self.own(url + tail))

    def test_a_reference_in_nested_code_is_no_record(self) -> None:
        fenced = ["- [ ] `a.py`: style.", "", "  ```text", "  see #12", "  ```"]
        indented = ["- [ ] `a.py`: style.", "", "      see #12"]
        for lines in (fenced, indented, ["- [ ] `a.py`: `#12`, <!-- #12 -->"]):
            with self.subTest(lines=lines):
                self.assertEqual(1, len(findings.unrecorded(section("Recorded findings", *lines))))

    def test_a_reference_in_its_own_cell_or_block_is_not_joined_to_its_neighbour(self) -> None:
        cells = section(
            "Recorded findings", "| Where | What |", "| --- | --- |", "| wrong output | #12 |"
        )
        self.assertEqual([], findings.unrecorded(cells, 7, "o/r"))
        cells = section(
            "Recorded findings", "| Where | What |", "| --- | --- |", "| #7 | 2 callers |"
        )
        self.assertEqual(1, len(findings.unrecorded(cells, 7, "o/r")))
        cells = section(
            "Recorded findings", "| Where | What |", "| --- | --- |", "| o/other | #7 |"
        )
        self.assertEqual(1, len(findings.unrecorded(cells, 7, "o/r")))
        nested = section("Recorded findings", "- `a.py`: style.", "", "  #12")
        self.assertEqual([], findings.unrecorded(nested, 7, "o/r"))

    def test_markup_touching_a_reference_does_not_join_it_to_its_neighbour(self) -> None:
        for entry in ("- [a.py](src/a.py)#12: style.", "- **a.py**#12: style."):
            with self.subTest(entry=entry):
                self.assertEqual([], findings.unrecorded(section("Recorded findings", entry), 7))
        entry = "- style. From #7**2 callers**"
        self.assertEqual(1, len(findings.unrecorded(section("Recorded findings", entry), 7)))

    def test_a_reference_style_link_resolves(self) -> None:
        defined = "[l]: https://github.com/o/r/issues/12#issuecomment-3"
        for entry in ("- [ ] `a.py`: style. See [the ledger][l].", "- [ ] `a.py`: style. See [l]."):
            with self.subTest(entry=entry):
                body = section("Recorded findings", entry, "", defined)
                self.assertEqual([], findings.unrecorded(body, 7, "o/r"))
        body = section(
            "Recorded findings",
            "- [ ] `a.py`: style. See [the ledger][l].",
            "",
            "[l]: docs/a.md#12",
        )
        self.assertEqual(1, len(findings.unrecorded(body, 7, "o/r")))
        body = section(
            "Recorded findings", "- [ ] `a.py`: style. See `[the ledger][l]`.", "", defined
        )
        self.assertEqual(1, len(findings.unrecorded(body, 7, "o/r")))
        body = section(
            "Recorded findings",
            "- [ ] `a.py`: style. See [the ledger][l].",
            "",
            defined.replace("12", "7"),
        )
        self.assertEqual(1, len(findings.unrecorded(body, 7, "o/r")))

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

    def test_the_closing_attribution_line_under_a_last_findings_heading_is_not_an_entry(
        self,
    ) -> None:
        """The reported shape: the attribution line every agent body ends on falls under it."""
        issue = "## Summary\n\nFixes a stale doc line.\n\nCloses on promotion: none\n\n"
        issue += f"## Recorded findings\n\nNone\n\n{findings.ATTRIBUTION}\n"
        self.assertEqual([], findings.unrecorded(issue))
        for tail in ("", "\n", "\n\n  \n", "  "):
            with self.subTest(tail=tail):
                body = section("Recorded findings", "None", "", findings.ATTRIBUTION + tail)
                self.assertEqual([], findings.unrecorded(body))
        body = section("Recorded findings", UNLINKED, "", findings.ATTRIBUTION)
        self.assertEqual([UNLINKED], findings.unrecorded(body))
        body = section("Recorded findings", LINKED, "", findings.ATTRIBUTION)
        self.assertEqual([], findings.unrecorded(body))
        crlf = section("Recorded findings", "None", "", findings.ATTRIBUTION).replace("\n", "\r\n")
        self.assertEqual([], findings.unrecorded(crlf))

    def test_a_trailing_release_notes_block_is_not_counted_past_the_attribution_line(self) -> None:
        """A reviewer appends its release notes after the line, as on a live body."""
        body = section("Recorded findings", "None", "", findings.ATTRIBUTION, "", "", *NOTES)
        self.assertEqual([], findings.unrecorded(body))
        body = section("Recorded findings", UNLINKED, "", findings.ATTRIBUTION, "", *NOTES)
        self.assertEqual([UNLINKED], findings.unrecorded(body))
        excerpt = findings.ATTRIBUTION[: findings.EXCERPT]
        for notes, more in (
            (NOTES[:-1], []),
            ([*NOTES, "", "Trailing prose."], ["Trailing prose."]),
            ([*NOTES[:-1], CLOSING + " "], []),
        ):
            with self.subTest(notes=notes[-1]):
                body = section("Recorded findings", "None", "", findings.ATTRIBUTION, "", *notes)
                self.assertEqual([excerpt, *more], findings.unrecorded(body))
        body = section("Recorded findings", "None", "", findings.ATTRIBUTION, "", *NOTES[1:])
        self.assertEqual([excerpt], findings.unrecorded(body))

    def test_a_release_notes_block_holds_no_entry_at_any_heading_level(self) -> None:
        """The reported shape: the block's level-two heading ends no level-one section."""
        for level in range(1, 7):
            for lines in (["None"], [LINKED], ["None", "", findings.ATTRIBUTION]):
                with self.subTest(level=level, lines=lines):
                    body = "\n".join([f"{'#' * level} Recorded findings", "", *lines, "", *NOTES])
                    self.assertEqual([], findings.unrecorded(body))
                    self.assertEqual([], findings.unrecorded(body.replace("\n", "\r\n")))

    def test_an_entry_before_or_after_a_release_notes_block_is_counted(self) -> None:
        """The block's own heading ends no section, so an entry past it still counts."""
        after = UNLINKED.replace("b.py", "c.py")
        for level in (1, 2, 3):
            for gap in ([""], []):
                with self.subTest(level=level, gap=gap):
                    lines = [f"{'#' * level} Recorded findings", "", UNLINKED, *gap, *NOTES]
                    body = "\n".join([*lines, *gap, after])
                    self.assertEqual([UNLINKED, after], findings.unrecorded(body))

    def test_an_entry_between_two_release_notes_blocks_is_counted(self) -> None:
        body = "\n".join(["# Recorded findings", "", *NOTES, "", UNLINKED, "", *NOTES])
        self.assertEqual([UNLINKED], findings.unrecorded(body))

    def test_a_marker_missing_malformed_or_quoted_hides_no_entry(self) -> None:
        opened, closed = [OPENING, "", UNLINKED, ""], ["", UNLINKED, "", CLOSING]
        inside = ["", UNLINKED, ""]
        for lines in (
            opened,
            closed,
            [CLOSING, *inside, OPENING],
            [OPENING + " ", *inside, CLOSING],
            [OPENING, *inside, CLOSING + " "],
            [" " + OPENING, *inside, CLOSING],
            [OPENING.replace("release notes", "summarize"), *inside, CLOSING],
            [OPENING, *inside, CLOSING.replace("coderabbit.ai", "example.com")],
            ["```text", OPENING, "```", *inside, CLOSING],
            [OPENING, *inside, "```text", CLOSING, "```"],
            ["> " + OPENING, *inside, CLOSING],
            [f"`{OPENING}`", *inside, CLOSING],
            [OPENING, *inside, "- " + CLOSING],
            [*opened, *NOTES],
        ):
            with self.subTest(lines=lines):
                body = "\n".join(["# Recorded findings", "", *lines, ""])
                self.assertIn(UNLINKED, findings.unrecorded(body))

    def test_only_the_block_from_the_last_start_marker_is_set_aside(self) -> None:
        """Setting aside from the first marker would also drop the prose and skip the line."""
        tail = ("Prose.", "", OPENING, "", CLOSING)
        body = section(
            "Recorded findings", "None", "", findings.ATTRIBUTION, "", OPENING, "", *tail
        )
        excerpt = findings.ATTRIBUTION[: findings.EXCERPT]
        self.assertEqual([excerpt, "Prose."], findings.unrecorded(body))

    def test_an_attribution_line_not_last_or_not_exact_is_still_an_entry(self) -> None:
        """Only the exact line, alone and last, is passed over, so the hold stays closed."""
        excerpt = findings.ATTRIBUTION[: findings.EXCERPT]
        followed = section("Recorded findings", findings.ATTRIBUTION, "", "Trailing prose.")
        self.assertEqual([excerpt, "Trailing prose."], findings.unrecorded(followed))
        commented = section("Recorded findings", findings.ATTRIBUTION, "", "<!-- note -->")
        self.assertEqual([excerpt], findings.unrecorded(commented))
        joined = section("Recorded findings", "None", findings.ATTRIBUTION)
        self.assertEqual(["None"], findings.unrecorded(joined))
        for line in (
            "Generated with [Claude Code](https://claude.com/claude-code)",
            findings.ATTRIBUTION + ".",
            findings.ATTRIBUTION.replace("claude.com", "example.com"),
            "\U0001f916 Generated with [Other Agent](https://example.com/agent)",
            "> " + findings.ATTRIBUTION,
            "- " + findings.ATTRIBUTION,
        ):
            with self.subTest(line=line):
                body = section("Recorded findings", "None", "", line)
                want = " ".join(line.split())[: findings.EXCERPT]
                self.assertEqual([want], findings.unrecorded(body))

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
    def report(self, pr: Node, code: int) -> tuple[int, str]:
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

    def test_the_payloads_own_repository_is_read(self) -> None:
        body = section("Recorded findings", "- `a.py`: style. Fine. From o/r#7.")
        pr = {"number": 7, "body": body, "baseRepository": {"nameWithOwner": "O/R"}}
        self.assertEqual(50, self.report(pr, 0)[0])
        pr["baseRepository"] = {"nameWithOwner": "o/fork"}
        self.assertEqual((0, ""), self.report(pr, 0))

    def test_every_verdict_exit_prints_the_hold(self) -> None:
        """`exit_holds` serves the `wait` exits no verdict reached, so they carry the line too."""
        pr = {"number": 7, "body": section("Recorded findings", UNLINKED)}
        for code, held in ((30, 30), (41, 41), (0, 50)):
            with self.subTest(code=code):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    got = pr_review_title.exit_holds(pr, code)
                self.assertEqual(held, got)
                self.assertIn(f"status={findings.STATUS} ", out.getvalue())

    def test_a_pull_request_no_longer_open_is_not_held(self) -> None:
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                pr = {"state": state, "body": section("Recorded findings", UNLINKED)}
                self.assertEqual((0, ""), self.report(pr, 0))


class TestRoute(unittest.TestCase):
    def test_a_merge_held_on_an_unrecorded_entry_routes_to_a_redrive(self) -> None:
        """A body edit clears the hold, so the seat that can edit the body is where it goes."""
        line = f"status={findings.STATUS} 1 entry under a findings heading in the body"
        self.assertEqual("redrive", pr_review_routes.route(50, False, line))


class TestGate(fixtures.GqlCase):
    """Through `status` and `wait`, so the wiring from the full read to the exit is held too."""

    def run_main(self, body: str, command: str) -> tuple[int, str]:
        self.answer({**fixtures.payload([fixtures.review()]), "body": body})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(time, "sleep"):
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

    def test_the_full_read_asks_for_the_base_repository_name(self) -> None:
        """Without it a reference to the pull request itself compares the number alone."""
        self.assertIn("baseRepository{ nameWithOwner ", pr_review.Q_FULL)

    def test_status_does_not_hold_on_what_closes_a_body(self) -> None:
        attributed = section("Recorded findings", "None", "", findings.ATTRIBUTION)
        noted = "\n".join(["# Recorded findings", "", "None", "", *NOTES])
        for command, body in itertools.product(("status", "wait"), (attributed, noted)):
            with self.subTest(command=command, body=body):
                code, out = self.run_main(body, command)
                self.assertEqual(0, code, out)
                self.assertNotIn(findings.STATUS, out)


if __name__ == "__main__":
    unittest.main()
