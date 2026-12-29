#!/usr/bin/env python3
"""Read constructed reviewer bodies through the adapter and assert the typed result.

Every body here is built from the current format's own markers, with titles, paths, and prose
invented for the case, per GOVERNANCE.md "Representative Data in Agent-Authored Text". A new
spelling the reviewer adopts is a vocabulary edit in `scripts/reviewers/` plus one case here.

Run under `uv run --no-project --with-requirements tests/requirements.txt`, as
`python tests/test_pr_review_copilot.py` or `python -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review
import pr_review_answers as answers
import pr_review_copilot as adapter
import pr_review_policy
import pr_review_rounds
import test_pr_review as fixtures
from pr_review_payload import Node

MARKER = "<!-- ccr-overview-v2 -->"
BADGE = (
    '<picture><source media="(prefers-color-scheme: dark)" srcset="https://example.test/m.svg">'
    '<img src="https://example.test/m.png" alt="Medium severity" width="62" height="18"></picture>'
)


def body(
    verdict: str = "### \U0001f7e1 Changes recommended",
    headline: str = "One reader still needs a look.",
    sections: str = "",
    tail: str = "<sub>Review effort: Lite</sub>",
) -> str:
    """A body in the current overview format: marker, verdict, headline, sections, effort."""
    return f"{MARKER}\n\n{verdict}\n\n{headline}\n\n{sections}\n\n{tail}\n"


def open_section(label: str = "2 open findings", ids: tuple[str, ...] = ("101", "102")) -> str:
    """An open section whose entries each link a thread's first comment."""
    entries = "\n".join(
        f"- {BADGE} [Finding {n}](https://example.test/pull/1#discussion_r{n}) \u00b7 New"
        for n in ids
    )
    return f"<details open>\n<summary><strong>{label}</strong></summary>\n\n{entries}\n</details>"


def collapsed(label: str, finding: str = "Validate the input before the write.") -> str:
    """A collapsed finding section holding one finding as a nested block, as the format does."""
    return (
        f"<details>\n<summary><strong>{label}</strong></summary>\n\n"
        "In code that has not changed since last review\n\n"
        f"<details>\n<summary>{BADGE} Guard the write</summary>\n\n"
        f"`src/example.py:12`\n\n[P2] {finding}\n</details>\n</details>"
    )


def what_changed(paths: tuple[str, ...] = ("a.py", "docs/b.md"), extra: str = "") -> str:
    """The narrative section with its change list and file table."""
    rows = "\n".join(f"| `{p}` | Narrows the reader. |" for p in paths)
    return (
        "<details>\n<summary><strong>What changed in this PR</strong></summary>\n\n"
        "This pull request narrows one reader.\n\n**Changes:**\n- Narrow the reader.\n\n"
        f"{extra}| File | Description |\n|---|---|\n{rows}\n</details>"
    )


def skipped_list(listed: int, files: int, closes: str = "\n") -> str:
    """A section listing `listed` generated files Copilot skipped, of the `files` it states."""
    entry = "<li><strong><code>web/lock.json</code></strong>: Generated file</li>\n"
    summary = f"<summary><strong>{files} files not reviewed</strong></summary>"
    return f"<details>\n{summary}\n\n<ul>\n{entry * listed}</ul>{closes}</details>"


class TestVocabulary(unittest.TestCase):
    def test_every_file_carries_every_key_the_adapter_reads_in_its_shape(self) -> None:
        for name in adapter.REVIEWERS:
            with self.subTest(name=name):
                data: Node = json.loads(
                    (adapter.VOCABULARY / f"{name}.json").read_text(encoding="utf-8")
                )
                self.assertEqual(set(adapter.KEYS), set(data))
                for key, kind in adapter.KEYS.items():
                    self.assertIsInstance(data[key], kind, key)
                self.assertEqual(set(adapter.KINDS) | {"vetted"}, set(data["sections"]))
                kinds = set(adapter.REFUSALS) - {"none", "unknown"}
                self.assertLessEqual(set(data["refusal_kinds"]), kinds)
                if name == "copilot":
                    self.assertEqual(kinds, set(data["refusal_kinds"]))
                self.assertEqual({"clean", "flagging"}, set(data["verdicts"]))

    def test_every_key_the_adapter_source_names_is_declared(self) -> None:
        source = Path(adapter.__file__).read_text(encoding="utf-8")
        named: set[str] = set(re.findall(r'vocab(?:ulary)?\["([a-z_]+)"\]', source))
        self.assertTrue(named)
        self.assertLessEqual(named, set(adapter.KEYS))

    def test_each_login_maps_to_its_own_vocabulary(self) -> None:
        self.assertEqual("copilot", adapter.LOGINS["copilot-pull-request-reviewer"])
        self.assertEqual("coderabbit", adapter.LOGINS["coderabbitai"])
        self.assertEqual("qodo", adapter.LOGINS["qodo-free-for-open-source-projects"])

    def test_the_vocabulary_files_are_ascii(self) -> None:
        for path in adapter.VOCABULARY.glob("*.json"):
            with self.subTest(path=path.name):
                self.assertTrue(path.read_bytes().isascii())


class TestNotedRows(unittest.TestCase):
    NOTE = "This file's changes may not have been reviewed."

    def unread(self, cell: str) -> tuple[str, ...]:
        body = f"| File | Description |\n|---|---|\n| `a.py` | Narrows. |\n| `b.py` | {cell} |\n"
        return adapter.read(body).table_unread

    def test_the_note_is_read_whatever_its_case_and_markup(self) -> None:
        for cell in (
            self.NOTE,
            self.NOTE.upper(),
            "This file's changes **may not** have been _reviewed_.",
            "This file's changes may <em>not</em> have been reviewed.",
            "This file's changes may&nbsp;not have\u200b been reviewed.",
            "Narrows the reader. This file may not have been fully reviewed.",
        ):
            with self.subTest(cell=cell):
                self.assertEqual(("b.py",), self.unread(cell))

    def test_a_row_saying_nothing_readable_is_unread(self) -> None:
        for cell in ("", " ", "-", "<!-- note -->"):
            with self.subTest(cell=cell):
                self.assertEqual(("b.py",), self.unread(cell))

    def test_an_ordinary_description_is_not_a_note(self) -> None:
        self.assertEqual((), self.unread("Lists the files that are not reviewed."))


class TestRefusal(unittest.TestCase):
    def test_each_kind_is_named_from_the_vocabulary(self) -> None:
        for text, kind in (
            (
                (
                    "Copilot was unable to review this pull request because the user who "
                    "requested the review has reached their quota limit."
                ),
                "quota",
            ),
            (
                "Copilot encountered an error and was unable to review this pull request.",
                "error",
            ),
            (
                (
                    "Copilot wasn't able to review this pull request because it exceeds the "
                    "maximum number of files (300)."
                ),
                "file_count",
            ),
            (
                (
                    "Copilot wasn't able to review any files in this pull request. Check if the "
                    "**Files changed** in this pull request are included in default exclusions."
                ),
                "excluded",
            ),
            ("Copilot wasn\u2019t able to review this pull request.", "unknown"),
        ):
            with self.subTest(kind=kind):
                found = adapter.read(text)
                self.assertEqual(kind, found.refusal)
                self.assertEqual("none", found.coverage)
                self.assertEqual((), found.notes)

    def test_a_job_that_never_started_over_billing_is_a_refusal(self) -> None:
        """The notice reviews nothing, and names no cause a kind routes, so its kind is unknown."""
        found = adapter.read(
            "The job was not started because a payment on this account failed or its spending "
            "limit is too low."
        )
        self.assertEqual("unknown", found.refusal)
        self.assertEqual("none", found.coverage)
        self.assertEqual((), found.notes)

    def test_the_wording_quoted_below_an_opening_is_not_a_refusal(self) -> None:
        found = adapter.read(
            body(headline="This change reads a body saying it was unable to review.")
        )
        self.assertEqual("none", found.refusal)

    def test_a_refusal_after_the_format_marker_is_still_read(self) -> None:
        found = adapter.read(f"{MARKER}\n\nCopilot was not able to review this pull request.\n")
        self.assertEqual("unknown", found.refusal)

    def test_the_wording_in_a_code_span_opening_the_body_is_not_a_refusal(self) -> None:
        found = adapter.read("`unable to review` is the phrase this reads.\n")
        self.assertEqual("none", found.refusal)

    def test_a_refusal_in_emphasis_is_still_read(self) -> None:
        found = adapter.read("**Copilot** wasn't able to *review* this pull request.\n")
        self.assertEqual("unknown", found.refusal)


class TestCoverage(unittest.TestCase):
    def test_the_marker_states_full_partial_or_an_unbelievable_pair(self) -> None:
        for marker, state in (
            ("<!-- fleet-review: reviewed=3 changed=3 -->", "full"),
            ("<!-- fleet-review: reviewed=2 changed=3 -->", "partial"),
            ("<!-- fleet-review: reviewed=4 changed=3 -->", "unknown"),
            ("<!-- fleet-review: reviewed=12345 changed=12345 -->", "unknown"),
        ):
            with self.subTest(marker=marker):
                found = adapter.read(body(tail=marker))
                self.assertEqual(state, found.coverage)
                self.assertEqual(marker, found.coverage_line)

    def test_a_marker_ending_a_sentence_is_read(self) -> None:
        found = adapter.read(
            body(headline="Read it all. <!-- fleet-review: reviewed=1 changed=1 -->")
        )
        self.assertEqual("full", found.coverage)

    def test_the_worst_marker_wins(self) -> None:
        tail = (
            "<!-- fleet-review: reviewed=3 changed=3 -->\n\n"
            "<!-- fleet-review: reviewed=1 changed=3 -->"
        )
        self.assertEqual("partial", adapter.read(body(tail=tail)).coverage)

    def test_a_quoted_marker_states_nothing(self) -> None:
        marker = "<!-- fleet-review: reviewed=1 changed=3 -->"
        for quoted in (f"`{marker}`", f"```\n{marker}\n```", f"    {marker}"):
            with self.subTest(quoted=quoted):
                found = adapter.read(body(tail=f"Lead.\n\n{quoted}"))
                self.assertEqual("none", found.coverage)

    def test_a_count_stated_in_a_paragraph_of_its_own_is_read(self) -> None:
        for line, state, noted in (
            ("**Files reviewed:** 3/4 changed files", "partial", False),
            ("Copilot reviewed 4 out of 4 changed files.", "full", False),
            ("Copilot reviewed 3 out of\n4 changed files.", "partial", False),
            ("Copilot reviewed 5 out of 4 changed files.", "unknown", True),
            ("Copilot reviewed 12345 out of 12345 changed files.", "unknown", True),
            ("Copilot reviewed 12340 out of 12349 changed files.", "unknown", True),
        ):
            with self.subTest(line=line):
                found = adapter.read(body(sections=line))
                self.assertEqual(state, found.coverage)
                self.assertEqual(noted, any("cannot believe" in n for n in found.notes))

    def test_a_count_directly_under_the_verdict_is_read_and_is_no_headline(self) -> None:
        for line in (
            "**Files reviewed:** 3/4 changed files",
            "Copilot reviewed 3 out of 4 changed files.",
        ):
            with self.subTest(line=line):
                found = adapter.read(body(headline=f"{line}\n\nOne reader still needs a look."))
                self.assertEqual("partial", found.coverage)
                self.assertEqual("One reader still needs a look.", found.headline)

    def test_a_count_in_the_narrative_section_is_read_beside_its_table(self) -> None:
        extra = "Copilot reviewed 1 out of 2 changed files.\n\n"
        found = adapter.read(body(sections=what_changed(extra=extra)))
        self.assertEqual("partial", found.coverage)
        self.assertEqual(("a.py", "docs/b.md"), found.table)

    def test_a_count_opening_a_list_item_states_nothing(self) -> None:
        count = "Reviewed 3 of 3 changed files in the earlier round."
        resolved = open_section("1 resolved since last review", ("101",)).replace(
            "[Finding", f"{count} [Finding"
        )
        for text in (
            body(sections=resolved),
            body(sections=what_changed(extra=f"**Changes:**\n- {count}\n\n")),
        ):
            with self.subTest(text=text[60:120]):
                self.assertEqual("none", adapter.read(text).coverage)

    def test_a_count_opening_a_nested_resolved_entry_states_nothing(self) -> None:
        entry = collapsed("2 resolved since last review", "Done.").replace(
            "`src/example.py:12`", "Copilot reviewed 4 out of 4 changed files."
        )
        self.assertEqual("none", adapter.read(body(sections=entry)).coverage)

    def test_a_sentence_naming_the_count_midway_states_nothing(self) -> None:
        for text in (
            body(headline="The reader treats Copilot reviewed 1 of 2 changed files as partial."),
            body(sections="This round reads that Copilot reviewed 1 of 2 changed files."),
        ):
            with self.subTest(text=text[40:90]):
                self.assertEqual("none", adapter.read(text).coverage)

    def test_a_partial_wins_over_any_reading_beside_it(self) -> None:
        tail = (
            "<!-- fleet-review: reviewed=4 changed=4 -->\n\n"
            "<!-- fleet-review: reviewed=5 changed=4 -->\n\n"
            "Copilot reviewed 3 out of 4 changed files."
        )
        self.assertEqual("partial", adapter.read(body(tail=tail)).coverage)

    def test_a_count_quoted_in_code_or_a_finding_states_nothing(self) -> None:
        quoted = "A fixture reads `Copilot reviewed 3 out of 4 changed files` here."
        self.assertEqual("none", adapter.read(body(headline=quoted)).coverage)
        inside = body(
            sections=collapsed(
                "1 previously missed issue", "Copilot reviewed 3 out of 4 changed files."
            )
        )
        self.assertEqual("none", adapter.read(inside).coverage)

    def test_no_marker_states_none(self) -> None:
        self.assertEqual("none", adapter.read(body()).coverage)


class TestVerdictAndHeadline(unittest.TestCase):
    def test_each_verdict_class_and_its_headline(self) -> None:
        for heading, kind in (
            ("### \U0001f7e2 Approval recommended", "clean"),
            ("### Ready to approve", "clean"),
            ("### \U0001f7e1 Changes recommended", "flagging"),
            ("### \U0001f535 Needs a closer look", "flagging"),
        ):
            with self.subTest(heading=heading):
                found = adapter.read(body(verdict=heading))
                self.assertEqual(kind, found.verdict)
                self.assertEqual("One reader still needs a look.", found.headline)

    def test_the_headline_stops_at_the_bold_count_line(self) -> None:
        found = adapter.read(body(headline="A caution.\n\n**No open issues** \U0001f389"))
        self.assertEqual("A caution.", found.headline)
        self.assertEqual(0, found.open)

    def test_a_headline_keeps_its_code_spans(self) -> None:
        found = adapter.read(body(headline="The `<summary>` reader needs a look."))
        self.assertEqual("The `<summary>` reader needs a look.", found.headline)

    def test_no_verdict_heading_reads_unknown(self) -> None:
        self.assertEqual("unknown", adapter.read(f"{MARKER}\n\nProse only.\n").verdict)


def narrative(
    listed: tuple[str, ...] = (
        "moderate ([P1], 1 vote) keep the old path.",
        "nit ([P2]) document `-x`.",
    ),
    cells: tuple[str, ...] = (
        "Moderate ([P1], 1 vote): keep the old path.",
        "Nit ([P2]): document it.",
    ),
) -> str:
    """The narrative section naming findings in a nested change list and a Findings column."""
    items = "".join(f"\n  - `src/f{n}.sh`: {text}" for n, text in enumerate(listed))
    nested = f"- Review findings remain unresolved:{items}" if listed else ""
    rows = "\n".join(f"| `src/f{n}.sh` | Changes the flags. | {c} |" for n, c in enumerate(cells))
    return (
        "<details>\n<summary><strong>What changed in this PR</strong></summary>\n\n"
        f"**Changes:**\n- Adds a test case.\n{nested}\n\n"
        f"| File | Summary | Findings |\n|---|---|---|\n{rows}\n</details>"
    )


def unresolved(sections: str = "**No open issues** \U0001f389\n\n") -> str:
    """A clean-verdict round stating no open finding while its narrative names some."""
    return body(
        verdict="### \U0001f7e2 Approval recommended",
        headline="The recorded no_active_issues status supports approval.",
        sections=sections + narrative(),
    )


class TestOpenFindings(unittest.TestCase):
    def test_each_open_spelling_states_its_count(self) -> None:
        for label, ids, count in (
            ("2 open findings", ("101", "102"), 2),
            ("1 open issue", ("101",), 1),
            ("3 open issues", ("101", "102", "103"), 3),
            ("Open (2)", ("101", "102"), 2),
        ):
            with self.subTest(label=label):
                found = adapter.read(body(sections=open_section(label, ids)))
                self.assertEqual(count, found.open)
                self.assertEqual(len(ids), found.entries)
                self.assertEqual(0, found.unthreaded)
                self.assertEqual((), found.notes)

    def test_a_bold_count_line_states_zero(self) -> None:
        for line in ("**0 open findings**", "**No open issues** \U0001f389"):
            with self.subTest(line=line):
                found = adapter.read(body(sections=line))
                self.assertEqual(0, found.open)
                self.assertEqual(
                    {"threaded": 0, "suppressed": 0, "previously_missed": 0}, found.counts
                )

    def test_no_count_reads_as_none_rather_than_zero(self) -> None:
        self.assertIsNone(adapter.read(body()).open)

    def test_an_oversized_count_reads_as_none_and_is_noted(self) -> None:
        for sections in (
            open_section("99999 open findings"),
            "**99999 open findings**",
            f"{open_section('1 open issue', ('101',))}\n\n**99999 open findings**",
        ):
            with self.subTest(sections=sections):
                found = adapter.read(body(sections=sections))
                self.assertIsNone(found.open)
                self.assertTrue(any("cannot believe" in n for n in found.notes), found.notes)

    def test_an_entry_linking_no_thread_on_the_pull_request_is_unthreaded(self) -> None:
        found = adapter.read(body(sections=open_section()), threads=("101",))
        self.assertEqual(1, found.unthreaded)
        self.assertEqual(
            0, adapter.read(body(sections=open_section()), threads=("101", "102")).unthreaded
        )

    def test_a_count_beyond_the_linked_entries_is_unthreaded(self) -> None:
        found = adapter.read(body(sections=open_section("3 open findings")), threads=("101", "102"))
        self.assertEqual(1, found.unthreaded)

    def test_a_findings_list_longer_than_the_threads_is_unthreaded(self) -> None:
        listed = "**Review findings:**\n- P1 moderate (2 votes): one.\n- P2 nit (1 vote): two.\n- P2 nit (1 vote): three.\n\n"
        found = adapter.read(
            body(sections=open_section() + "\n\n" + what_changed(extra=listed)),
            threads=("101", "102"),
        )
        self.assertEqual(1, found.unthreaded)

    def test_each_top_level_findings_list_spelling_is_placed_and_counted(self) -> None:
        for label in (
            "Review findings:",
            "Open findings remain:",
            "Unresolved findings:",
            "Outstanding findings:",
            "Unresolved review findings:",
            "Open review findings:",
            "Open findings:",
            "Review findings remain:",
        ):
            with self.subTest(label=label):
                listed = f"**{label}**\n- P1 moderate: one.\n- P2 nit: two.\n- P2 nit: three."
                found = adapter.read(
                    body(sections=f"{open_section()}\n\n{listed}\n\n{what_changed()}"),
                    threads=("101", "102"),
                )
                self.assertEqual(1, found.unthreaded)
                self.assertEqual((), found.notes)
                self.assertEqual((), found.unplaced)

    def test_a_findings_list_in_the_narrative_keeps_each_item_s_text(self) -> None:
        for label in (
            "Outstanding findings:",
            "Unresolved review findings:",
            "Open review findings:",
            "Open findings:",
            "Review findings remain:",
        ):
            with self.subTest(label=label):
                listed = (
                    f"{label}\n- **Moderate, P2 \u2014 `src/x.py:12` (1 vote):** Guard the write.\n"
                    "  It can run twice.\n- **Nit, P3:** Name the constant.\n\n"
                )
                found = adapter.read(body(sections=what_changed(extra=listed)))
                self.assertEqual(2, found.listed)
                self.assertEqual(2, found.unthreaded)
                self.assertEqual(
                    (
                        adapter.Item(
                            "**Moderate, P2 \u2014 `src/x.py:12` (1 vote):** Guard the write. "
                            "It can run twice.",
                            (("src/x.py", 12, 12),),
                        ),
                        adapter.Item("**Nit, P3:** Name the constant.", ()),
                    ),
                    found.listed_items,
                )
                self.assertEqual((), found.notes)
                self.assertEqual((), found.unplaced)

    IDENTIFIED = (
        "The review identified these findings:\n"
        "- `src/example.py`: **moderate**, P1, 1 vote \u2014 an entry should be judged against "
        "the stored value.\n"
        "- `docs/example.md`: **nit**, P2, 2 votes \u2014 avoid an incidental count.\n\n"
    )
    ON_FIRST = (
        (
            "src/example.py",
            "An entry should be judged against the stored value, not the cached one.",
        ),
    )

    def test_the_identified_findings_list_is_placed_and_each_item_names_its_path(self) -> None:
        found = adapter.read(body(sections=what_changed(extra=self.IDENTIFIED)))
        self.assertEqual((), found.notes)
        self.assertEqual((), found.unplaced)
        self.assertEqual(2, found.listed)
        self.assertEqual(
            (("src/example.py",), ("docs/example.md",)), tuple(i.paths for i in found.listed_items)
        )

    def test_an_item_a_thread_carries_is_not_counted_again(self) -> None:
        found = adapter.read(
            body(sections=what_changed(extra=self.IDENTIFIED)), thread_texts=self.ON_FIRST
        )
        self.assertEqual(1, found.unthreaded)

    def test_a_thread_on_the_path_saying_something_else_carries_nothing(self) -> None:
        other = (("src/example.py", "Rename this constant to something shorter."),)
        found = adapter.read(body(sections=what_changed(extra=self.IDENTIFIED)), thread_texts=other)
        self.assertEqual(2, found.unthreaded)

    def test_a_long_thread_sharing_common_words_carries_nothing(self) -> None:
        item = "**Review findings:**\n- `a.py`: moderate - this should return when the value is missing.\n\n"
        other = (
            ("a.py", "This should check the value type when the list is empty, or return wrong."),
        )
        found = adapter.read(body(sections=what_changed(extra=item)), thread_texts=other)
        self.assertEqual(1, found.unthreaded)

    def test_an_item_with_one_longer_word_is_never_carried(self) -> None:
        item = "**Review findings:**\n- `a.py`: **nit**, P3 - name the constant.\n\n"
        other = (("a.py", "This constant is read before it is assigned."),)
        found = adapter.read(body(sections=what_changed(extra=item)), thread_texts=other)
        self.assertEqual(1, found.unthreaded)

    def test_one_thread_carries_one_item(self) -> None:
        twice = "**Review findings:**\n- `a.py`: guard the entry.\n- `a.py`: guard the entry.\n\n"
        one = (("a.py", "Please guard the entry."),)
        found = adapter.read(body(sections=what_changed(extra=twice)), thread_texts=one)
        self.assertEqual(1, found.unthreaded)

    def test_a_path_only_item_is_marked_by_the_thread_carrying_it(self) -> None:
        items = adapter.read(body(sections=what_changed(extra=self.IDENTIFIED))).listed_items
        threads = self.threads(
            {"path": "src/example.py", "line": 3, "body": self.ON_FIRST[0][1]},
        )
        files = [{"path": "src/example.py"}, {"path": "docs/example.md"}]
        unmatched, marks = adapter.listed_lines(items, threads, files, False)
        self.assertEqual(1, unmatched)
        self.assertTrue(marks[0].startswith("    [thread on its path] `src/example.py`"))
        self.assertTrue(marks[1].startswith("    [no Copilot thread matches it] `docs/example.md`"))
        cut = adapter.listed_lines(items, threads, files, True)[1][1]
        self.assertTrue(cut.startswith("    [thread page cut, unknown] `docs/example.md`"))

    NOTES = (
        "| File | Review notes |\n|---|---|\n"
        "| `scripts/example.py` | **[P1]** Guard the empty input before indexing it \u2014 "
        "moderate, 1 vote. |\n"
        "| `scripts/other.py` | Reviewed. |\n"
    )

    def test_a_notes_table_counts_its_markers_and_a_filler_row_counts_nothing(self) -> None:
        found = adapter.read(body(sections=self.NOTES))
        self.assertEqual((1, 1), (found.listed, found.unthreaded))
        self.assertEqual(("scripts/example.py", "scripts/other.py"), found.table)
        self.assertEqual((), found.notes)
        self.assertEqual(
            (
                adapter.Item(
                    "`scripts/example.py`: [P1] Guard the empty input before indexing it "
                    "\u2014 moderate, 1 vote.",
                    (),
                    ("scripts/example.py",),
                ),
            ),
            found.listed_items,
        )

    def test_a_notes_cell_holding_two_markers_counts_both(self) -> None:
        table = "| File | Review notes |\n|---|---|\n| `a.py` | [P1] Guard the empty input. [P2] Rename the helper. |\n"
        found = adapter.read(body(sections=table))
        self.assertEqual((2, 2), (found.listed, found.unthreaded))
        self.assertEqual(
            ("`a.py`: [P1] Guard the empty input.", "`a.py`: [P2] Rename the helper."),
            tuple(i.text for i in found.listed_items),
        )
        threads = self.threads({"path": "a.py", "body": "Guard the empty input here."})
        self.assertEqual(
            1, adapter.listed_lines(found.listed_items, threads, [{"path": "a.py"}], False)[0]
        )

    def test_a_marker_quoted_in_a_code_span_counts_nothing(self) -> None:
        def notes(cell: str) -> str:
            return f"| File | Review notes |\n|---|---|\n| `a.py` | {cell} |\n"

        for sections, items in (
            (
                notes("[P1] Guard the input, as `[P2]` says."),
                ("[P1] Guard the input, as [P2] says.",),
            ),
            (notes("[P1] One `x [P9] y`. [P2] Two."), ("[P1] One x [P9] y.", "[P2] Two.")),
            (notes("`[P1]` is quoted only."), ()),
            (
                notes("[P1] One. Same root as the [P2] note."),
                ("[P1] One. Same root as the", "[P2] note."),
            ),
        ):
            with self.subTest(sections=sections):
                found = adapter.read(body(sections=sections))
                self.assertEqual(len(items), found.listed)
                self.assertEqual(
                    tuple(f"`a.py`: {i}" for i in items), tuple(i.text for i in found.listed_items)
                )
        found = adapter.read(
            body(sections=narrative(listed=(), cells=("`[P1]` and `[P2]` quoted.",)))
        )
        self.assertEqual(1, found.listed)

    def test_a_notes_table_matches_its_thread_by_path_and_text(self) -> None:
        carrier = (("scripts/example.py", "Guard the empty input before indexing it here."),)
        found = adapter.read(body(sections=self.NOTES), thread_texts=carrier)
        self.assertEqual(0, found.unthreaded)

    def test_a_longer_findings_list_keeps_its_items_over_the_notes_table(self) -> None:
        listed = "**Review findings:**\n- `a.py`: one.\n- `b.py`: two.\n\n"
        found = adapter.read(body(sections=listed + self.NOTES))
        self.assertEqual(2, found.listed)
        self.assertEqual(
            ("`a.py`: one.", "`b.py`: two."), tuple(i.text for i in found.listed_items)
        )

    def test_a_numbered_findings_list_is_read_like_a_bulleted_one(self) -> None:
        listed = "Outstanding findings:\n\n1. **P1 `src/x.py:12`:** Guard.\n2. **P2:** Name.\n"
        found = adapter.read(body(sections=listed))
        self.assertEqual(2, found.listed)
        self.assertEqual(
            ("**P1 `src/x.py:12`:** Guard.", "**P2:** Name."),
            tuple(i.text for i in found.listed_items),
        )
        self.assertEqual((), found.notes)

    def test_a_quoted_findings_list_drops_its_quote_markers(self) -> None:
        found = adapter.read(body(sections="> Outstanding findings:\n> - **P1:** Guard.\n"))
        self.assertEqual(("**P1:** Guard.",), tuple(i.text for i in found.listed_items))

    def test_a_findings_list_label_with_no_list_is_noted_rather_than_placed(self) -> None:
        for sections, held in (
            ("Outstanding findings:\n\nGuard the write in `src/x.py`.", True),
            (what_changed(extra="Outstanding findings:\n\nGuard the write.\n\n"), False),
        ):
            with self.subTest(held=held):
                found = adapter.read(body(sections=sections))
                note = (
                    "a findings list label with no list this reader reads: `outstanding findings:`"
                )
                self.assertEqual(0, found.listed)
                self.assertIn(note, found.notes)
                self.assertEqual(held, any(p.note == note for p in found.unplaced))

    def test_an_item_s_spans_come_from_its_code_spans_whole(self) -> None:
        for text, spans in (
            ("`docs/my file.md:12` spaces.", (("docs/my file.md", 12, 12),)),
            ("`src/x.py:12-14` a range.", (("src/x.py", 12, 14),)),
            ("`src/[id]/x.py:L3` brackets.", (("src/[id]/x.py", 3, 3),)),
            ("`src/\u200bx.py:5` a zero-width space.", (("src/x.py", 5, 5),)),
            ("Guard it (src/y.py:3).", ()),
            ("[src/y.py:3](https://example.test/x) a link.", ()),
            ("`src/y.py` with no line.", ()),
        ):
            with self.subTest(text=text):
                found = adapter.read(body(sections=f"Outstanding findings:\n- {text}\n"))
                self.assertEqual(spans, found.listed_items[0].spans)

    @staticmethod
    def threads(*comments: Node) -> list[Node]:
        """Thread nodes whose first comments are `comments`, by Copilot unless one names an author."""
        author = {"author": {"login": pr_review_rounds.REVIEWER}}
        return [{"comments": {"nodes": [{**author, **c}]}} for c in comments]

    def test_each_listed_item_is_marked_by_whether_a_thread_sits_on_its_line(self) -> None:
        items = (
            adapter.Item("one.", (("src/x.py", 12, 12),)),
            adapter.Item("two.", (("src/y.py", 12, 14),)),
            adapter.Item("three.", ()),
            adapter.Item("four.", (("src/z.py", 9, 9),)),
        )
        threads = self.threads(
            {"path": "src/y.py", "line": 14}, {"path": "src/z.py", "line": 30, "startLine": 5}
        )
        files = [{"path": "src/x.py"}]
        self.assertEqual(
            (
                1,
                [
                    "    [no Copilot thread at its line] one.",
                    "    [thread at its line] two.",
                    "    [no path:line code span] three.",
                    "    [thread at its line] four.",
                ],
            ),
            adapter.listed_lines(items, threads, files, False),
        )
        cut = adapter.listed_lines(items, threads, files, True)
        self.assertEqual((1, "    [thread page cut, unknown] one."), (cut[0], cut[1][0]))

    def test_a_span_naming_no_changed_file_or_thread_path_is_no_line(self) -> None:
        items = (adapter.Item("Pin `node:20`.", (("node", 20, 20),)),)
        self.assertEqual(
            (0, ["    [no path:line code span] Pin `node:20`."]),
            adapter.listed_lines(items, [], [{"path": "Dockerfile"}], False),
        )

    def test_another_account_s_thread_answers_no_listed_item(self) -> None:
        said = "guard the empty input here."
        spanned = adapter.Item("one.", (("a.py", 12, 12),))
        pathed = adapter.Item(f"`a.py`: {said}", (), ("a.py",))
        comment = {"path": "a.py", "line": 12, "body": said}
        for login, want in ((pr_review_rounds.REVIEWER, 0), ("someone", 1), ("coderabbitai", 1)):
            for item, outdated in ((spanned, False), (spanned, True), (pathed, False)):
                with self.subTest(login=login, item=item.text, outdated=outdated):
                    (node,) = self.threads({**comment, "author": {"login": login}})
                    threads = [{**node, "isOutdated": outdated}]
                    self.assertEqual(want, adapter.listed_lines((item,), threads, [], False)[0])
        listed = f"**Review findings:**\n- `a.py`: {said}\n\n"
        text = body(sections=what_changed(extra=listed))
        for login, want in ((pr_review_rounds.REVIEWER, 0), ("someone", 1)):
            with self.subTest(login=login, read="body"):
                pr = {
                    "reviewThreads": {
                        "nodes": self.threads({**comment, "author": {"login": login}})
                    }
                }
                self.assertEqual(want, pr_review_rounds.reading({"body": text}, pr=pr).unthreaded)

    def test_a_span_on_no_known_path_leaves_the_item_s_path_to_decide(self) -> None:
        said = "pin the builder image."
        pin = ("node", 20, 20)
        path_only = adapter.Item(f"`Dockerfile`: {said}", (pin,), ("Dockerfile",))
        lined = adapter.Item("one.", (pin, ("Dockerfile", 3, 3)), ("a.py",))
        files = [{"path": "Dockerfile"}, {"path": "a.py"}]
        for name, item, comment, want in (
            ("no thread", path_only, None, "no Copilot thread matches it"),
            ("carried", path_only, {"line": 9, "body": said}, "thread on its path"),
            (
                "another finding",
                path_only,
                {"line": 9, "body": "x"},
                "no Copilot thread matches it",
            ),
            ("at its line", lined, {"line": 3, "body": "x"}, "thread at its line"),
            ("off its line", lined, {"line": 9, "body": "x"}, "no Copilot thread at its line"),
        ):
            with self.subTest(name=name):
                threads = self.threads({"path": "Dockerfile", **comment}) if comment else []
                self.assertEqual(
                    (int(want.startswith("no ")), [f"    [{want}] {item.text}"]),
                    adapter.listed_lines((item,), threads, files, False),
                )

    def test_a_carried_item_holding_a_span_on_no_known_path_owes_nothing(self) -> None:
        said = "pin the builder image to `node:20`."
        listed = f"**Review findings:**\n- `Dockerfile`: {said}\n\n"
        comment = {"path": "Dockerfile", "line": 9, "body": f"Please {said}"}
        pinned = ("Dockerfile",)
        for name, changed, threads, cut, want in (
            ("carried", pinned, (comment,), {}, 0),
            ("no thread", pinned, (), {}, 1),
            ("span on a changed file", (*pinned, "node"), (comment,), {}, 1),
            ("file list empty", (), (comment,), {}, 1),
            ("file list cut", pinned, (comment,), {"files": True}, 1),
            ("thread page cut", pinned, (comment,), {"reviewThreads": True}, 1),
        ):
            with self.subTest(name=name):
                pr = self.listing(listed, threads, *changed)
                for field, more in cut.items():
                    pr[field]["pageInfo"] = {"hasNextPage": more}
                self.assertEqual(want, answers.owed(pr)[0])
                (node,) = pr["reviews"]["nodes"]
                self.assertEqual(want, pr_review_rounds.reading(node, pr=pr).unthreaded)

    def listing(self, listed: str, comments: tuple[Node, ...], *changed: str) -> Node:
        """A payload whose head round lists `listed`, with those threads and changed files."""
        node = {
            "author": {"login": pr_review_rounds.REVIEWER},
            "body": body(sections=what_changed(extra=listed)),
            "commit": {"oid": "a" * 40},
            "submittedAt": "2026-01-01T00:00:00Z",
        }
        return {
            "headRefOid": "a" * 40,
            "reviews": {"nodes": [node]},
            "reviewThreads": {"nodes": self.threads(*comments)},
            "files": {"nodes": [{"path": p} for p in changed]},
        }

    def test_an_outdated_thread_on_an_item_s_path_is_named_rather_than_counted(self) -> None:
        items = (adapter.Item("one.", (("src/x.py", 12, 12),)),)
        threads = [
            {**t, "isOutdated": True} for t in self.threads({"path": "src/x.py", "line": 12})
        ]
        self.assertEqual(
            (0, ["    [outdated thread on its path] one."]),
            adapter.listed_lines(items, threads, [], False),
        )

    def test_a_current_file_level_thread_is_neither_outdated_nor_at_a_line(self) -> None:
        items = (adapter.Item("one.", (("src/x.py", 12, 12),)),)
        threads = [
            {**t, "isOutdated": False} for t in self.threads({"path": "src/x.py", "line": None})
        ]
        self.assertEqual(
            (1, ["    [no Copilot thread at its line] one."]),
            adapter.listed_lines(items, threads, [], False),
        )

    def test_a_narrative_naming_findings_is_counted_beside_a_clean_headline(self) -> None:
        found = adapter.read(unresolved())
        self.assertEqual("clean", found.verdict)
        self.assertEqual(0, found.open)
        self.assertEqual(2, found.listed)
        self.assertEqual(2, found.unthreaded)
        self.assertEqual(("src/f0.sh", "src/f1.sh"), found.table)
        self.assertEqual((), found.notes)
        self.assertEqual((), found.unplaced)

    def test_the_nested_list_and_the_findings_column_each_count_alone(self) -> None:
        for sections, want in (
            (narrative(cells=("", " ")), 2),
            (narrative(listed=()), 2),
            (narrative(listed=("one.",), cells=("One.", "", "Two.")), 2),
            (narrative(listed=(), cells=("Moderate ([P1]): one. Nit ([P2]): two.", "Three.")), 3),
            (what_changed(), 0),
        ):
            with self.subTest(sections=sections[-60:]):
                found = adapter.read(body(sections=sections))
                self.assertIsNone(found.open)
                self.assertEqual(want, found.listed)
                self.assertEqual(want, found.unthreaded)
                self.assertEqual((), found.notes)

    def test_a_stated_count_stands_beside_the_lists_that_name_findings(self) -> None:
        stated = adapter.read(unresolved(open_section("3 open findings", ("101", "102", "103"))))
        self.assertEqual(
            (3, 3, 2, 0), (stated.open, stated.entries, stated.listed, stated.unthreaded)
        )
        unbelievable = adapter.read(unresolved("**99999 open findings**\n\n"))
        self.assertIsNone(unbelievable.open)
        self.assertEqual(2, unbelievable.unthreaded)

    def test_a_nested_back_reference_is_not_an_entry(self) -> None:
        nested = open_section().replace(
            "\u00b7 New\n- ", "\u00b7 New\n  - see [earlier](#discussion_r999)\n- ", 1
        )
        found = adapter.read(body(sections=nested), threads=("101", "102"))
        self.assertEqual(2, found.entries)


class TestLeftOut(unittest.TestCase):
    @staticmethod
    def node(path: str, kind: str = "ADDED", added: int = 0, deleted: int = 0) -> Node:
        return {"path": path, "changeType": kind, "additions": added, "deletions": deleted}

    def test_a_lineless_added_modified_renamed_or_deleted_file_may_be_left_out(self) -> None:
        for kind in ("ADDED", "MODIFIED", "RENAMED", "DELETED"):
            with self.subTest(kind=kind):
                files = [self.node("a.md", added=3), self.node("b.png", kind)]
                self.assertEqual({"b.png"}, adapter.left_out(("a.md",), files))

    def test_a_copy_a_type_change_or_a_missing_count_is_never_left_out(self) -> None:
        for odd in (
            self.node("b.sh", "COPIED"),
            self.node("b.sh", "CHANGED"),
            {"path": "b.png", "changeType": "ADDED"},
            {"path": "b.png", "additions": 0, "deletions": 0},
        ):
            with self.subTest(odd=odd):
                self.assertEqual(
                    set(), adapter.left_out(("a.md",), [self.node("a.md", added=1), odd])
                )

    def test_nothing_is_left_out_where_no_file_with_a_changed_line_remains(self) -> None:
        for other in (
            self.node("b.png"),
            self.node("b.sh", "RENAMED"),
            self.node("b.sh", "CHANGED"),
            {"path": "b.md", "changeType": "MODIFIED"},
        ):
            with self.subTest(other=other):
                files = [self.node("a.png"), other]
                self.assertEqual(set(), adapter.left_out((other["path"],), files))

    def test_a_file_the_table_names_is_never_left_out(self) -> None:
        files = [self.node("a.md", added=1), self.node("static/b.png")]
        self.assertEqual(set(), adapter.left_out(("a.md", "static/*"), files))


class TestCollapsedSections(unittest.TestCase):
    def test_previously_missed_in_both_spellings(self) -> None:
        for label, count in (("1 previously missed issue", 1), ("Previously missed (2)", 2)):
            with self.subTest(label=label):
                found = adapter.read(body(sections=collapsed(label)))
                self.assertEqual(count, found.counts["previously_missed"])
                section = found.sections[0]
                self.assertEqual("previously_missed", section.kind)
                self.assertIn("Validate the input before the write.", section.text)
                self.assertIn("[Medium severity] Guard the write", section.text)
                self.assertEqual((), found.notes)

    def test_suppressed_in_both_spellings(self) -> None:
        for label in ("Suppressed comments (2)", "Comments suppressed due to low confidence (2)"):
            with self.subTest(label=label):
                self.assertEqual(
                    2, adapter.read(body(sections=collapsed(label))).counts["suppressed"]
                )

    def test_an_unbelievable_section_count_is_none_beside_a_believed_open_count(self) -> None:
        for label, kind in (
            ("Comments suppressed due to low confidence (99999)", "suppressed"),
            ("Previously missed (99999)", "previously_missed"),
        ):
            with self.subTest(label=label):
                sections = f"{open_section('1 open issue', ('101',))}\n\n{collapsed(label)}"
                found = adapter.read(body(sections=sections))
                self.assertIsNone(found.counts[kind])
                self.assertEqual(1, found.open)
                self.assertTrue(any("cannot believe" in n for n in found.notes), found.notes)

    def test_a_resolved_section_counts_nothing(self) -> None:
        resolved = open_section("3 resolved since last review", ("1", "2", "3"))
        found = adapter.read(body(sections=resolved))
        self.assertEqual((), found.sections)
        self.assertIsNone(found.open)
        self.assertEqual((), found.notes)

    def test_a_section_quoted_in_code_is_not_read(self) -> None:
        for quoted in (
            "The `<details><summary>Previously missed (1)</summary>` shape is read.",
            "```\n<details>\n<summary>Previously missed (1)</summary>\n</details>\n```",
        ):
            with self.subTest(quoted=quoted[:20]):
                found = adapter.read(body(headline=quoted))
                self.assertEqual((), found.sections)
                self.assertEqual((), found.notes)


class TestTableAndEffort(unittest.TestCase):
    def test_the_table_names_its_paths_with_format_characters_dropped(self) -> None:
        found = adapter.read(body(sections=what_changed(("a.py", "docs/\u200bb.md"))))
        self.assertEqual(("a.py", "docs/b.md"), found.table)

    def test_a_table_quoted_inside_a_finding_is_not_the_file_table(self) -> None:
        quoted = "Quoted below.\n\n| File | Note |\n|---|---|\n| `x.py` | y |"
        nested = "- One finding quotes a table.\n\n  | File | Note |\n  |---|---|\n  | `x.py` | y |"
        for sections in (
            collapsed("1 previously missed issue", quoted) + "\n\n" + what_changed(),
            "**Review findings:**\n\n" + nested + "\n\n" + what_changed(),
        ):
            with self.subTest(sections=sections[:30]):
                self.assertEqual(("a.py", "docs/b.md"), adapter.read(body(sections=sections)).table)

    def test_a_table_under_another_header_is_not_the_file_table(self) -> None:
        found = adapter.read(body(sections="| Name | Note |\n|---|---|\n| x | y |"))
        self.assertIsNone(found.table)

    def test_effort_in_each_spelling(self) -> None:
        for tail, want in (
            ("<sub>Review effort: Lite</sub>", ("lite", "explicit")),
            ("\U0001f9e0 **Review effort:** Balanced", ("balanced", "explicit")),
            ("<sub>Review effort: Default (Max)</sub>", ("max", "default")),
            ("", ("unknown", "unknown")),
        ):
            with self.subTest(tail=tail):
                found = adapter.read(body(tail=tail))
                self.assertEqual(want, (found.effort, found.effort_source))


class TestNotes(unittest.TestCase):
    def test_a_copilot_body_without_the_marker_is_noted(self) -> None:
        found = adapter.read("## Pull request overview\n\nThe change is narrow.\n")
        self.assertEqual(1, len(found.notes))
        self.assertIn("ccr-overview-v2", found.notes[0])

    def test_an_empty_copilot_body_is_noted(self) -> None:
        self.assertEqual(("the body is empty",), adapter.read("").notes)

    def test_an_unknown_section_heading_and_label_are_each_noted(self) -> None:
        odd = (
            "<details>\n<summary>Confidence notes (2)</summary>\n\nText.\n</details>\n\n"
            "### Confidence assessment\n\n**Risk level:**\n\nLow."
        )
        notes = adapter.read(body(sections=odd)).notes
        self.assertEqual(3, len(notes))
        self.assertTrue(any("confidence notes (2)" in n for n in notes))
        self.assertTrue(any("confidence assessment" in n for n in notes))
        self.assertTrue(any("risk level:" in n for n in notes))

    def test_a_live_shaped_body_carries_no_note(self) -> None:
        sections = "\n\n".join(
            (open_section(), collapsed("1 previously missed issue"), what_changed())
        )
        self.assertEqual((), adapter.read(body(sections=sections)).notes)

    def test_a_plain_paragraph_after_the_headline_is_reported_unplaced(self) -> None:
        plain = "`scripts/example.py` line 12 returns the head commit where the base is asked for."
        sections = f"{plain}\n\n{open_section()}\n\n{what_changed()}"
        found = adapter.read(body(sections=sections))
        (part,) = found.unplaced
        self.assertIn("line 12 returns the head commit", part.text)
        self.assertNotIn("One reader still needs a look.", part.text)
        self.assertNotIn("Review effort", part.text)
        self.assertEqual((part.note,), found.notes)

    def test_a_plain_paragraph_is_reported_where_no_headline_precedes_it(self) -> None:
        text = (
            f"{MARKER}\n\n### \U0001f7e1 Changes recommended\n\n**Heads up**\n\n"
            "`a.py` line 3 drops the error.\n\n<sub>Review effort: Lite</sub>\n"
        )
        (part,) = adapter.read(text).unplaced
        self.assertIn("line 3 drops the error", part.text)

    def test_a_headline_opening_on_bold_is_not_reported(self) -> None:
        headline = "**One reader** still needs a look."
        self.assertEqual(
            (), adapter.read(body(headline=headline, sections=open_section())).unplaced
        )

    def test_a_non_ascii_plain_paragraph_is_reported_unplaced(self) -> None:
        sections = f"{open_section()}\n\n\u8fd9\u91cc\u4f1a\u4e22\u5931\u9519\u8bef\u3002"
        found = adapter.read(body(sections=sections))
        (part,) = found.unplaced
        self.assertIn("\u8fd9\u91cc", part.text)
        self.assertIn("\u8fd9\u91cc", part.note)

    def test_two_non_ascii_paragraphs_carry_their_own_notes(self) -> None:
        sections = f"\u8fd9\u91cc\u4e00\u3002\n\n{open_section()}\n\n\u8fd9\u91cc\u4e8c\u3002"
        notes = adapter.read(body(sections=sections)).notes
        self.assertEqual(2, len(notes))
        self.assertTrue(any("\u4e00" in n for n in notes))
        self.assertTrue(any("\u4e8c" in n for n in notes))

    def test_non_ascii_paragraphs_ending_in_ascii_punctuation_keep_distinct_notes(self) -> None:
        sections = f"\u8fd9\u91cc\u4e00.\n\n{open_section()}\n\n\u8fd9\u91cc\u4e8c."
        first, second = adapter.read(body(sections=sections)).notes
        self.assertIn("\u4e00", first)
        self.assertIn("\u4e8c", second)
        self.assertNotEqual(first, second)

    def test_a_mixed_paragraph_keeps_its_ascii_label_as_the_note(self) -> None:
        sections = f"Fix \u8fd9\u91cc\u3002\n\n{open_section()}"
        (note,) = adapter.read(body(sections=sections)).notes
        self.assertIn("`fix`", note)

    def test_a_format_character_and_a_backtick_stay_out_of_a_fallback_note(self) -> None:
        sections = f"\u8fd9\u200b\u91cc\\`\u3002\n\n{open_section()}"
        (note,) = adapter.read(body(sections=sections)).notes
        self.assertNotIn("\u200b", note)
        self.assertEqual(2, note.count("`"))

    def test_two_plain_paragraphs_carry_their_own_notes(self) -> None:
        sections = f"First finding here.\n\n{open_section()}\n\nSecond finding there."
        notes = adapter.read(body(sections=sections)).notes
        self.assertEqual(2, len(notes))

    def assert_own_notes(self, text: str, *words: str) -> None:
        """Each word sits in one part's text alone, and every part keeps a note of its own."""
        found = adapter.read(text)
        parts = {p.note: p.text for p in found.unplaced}
        self.assertEqual(len(words), len(parts))
        self.assertEqual(tuple(parts), found.notes)
        for word in words:
            with self.subTest(word=word):
                self.assertEqual(1, sum(word in t for t in parts.values()))

    def test_a_paragraph_s_part_stops_before_the_next_paragraph(self) -> None:
        finding = "`a.py` line 3 drops the error."
        sections = f"{open_section()}\n\n\u8fd9\u91cc\u4e00\u3002\n\n{finding}"
        found = adapter.read(body(sections=sections))
        first, second = found.unplaced
        self.assertEqual("\u8fd9\u91cc\u4e00\u3002", first.text)
        self.assertIn("\u8fd9\u91cc", first.note)
        self.assertEqual(finding, second.text)
        self.assertIn("`a.py line 3 drops the error.`", second.note)

    def test_a_paragraph_s_part_keeps_its_own_list_and_a_textless_line(self) -> None:
        sections = (
            f"{open_section()}\n\nThe loop may not end.\n\n- It retries forever.\n\n---\n\n\u2728"
        )
        (part,) = adapter.read(body(sections=sections)).unplaced
        self.assertIn("- It retries forever.", part.text)
        self.assertIn("\u2728", part.text)

    def test_a_heading_s_part_still_groups_the_paragraphs_under_it(self) -> None:
        sections = "### Risk notes\n\nThe loop may not end.\n\nThe retry is unbounded."
        (part,) = adapter.read(body(sections=sections)).unplaced
        self.assertIn("The retry is unbounded.", part.text)

    def test_paragraphs_sharing_an_ascii_label_each_name_their_line(self) -> None:
        sections = (
            f"{open_section()}\n\n`foo` \u8fd9\u91cc\u4e00\u3002\n\n`foo` \u8fd9\u91cc\u4e8c\u3002"
        )
        text = body(sections=sections)
        self.assert_own_notes(text, "\u4e00", "\u4e8c")
        lines = text.split("\n")
        for part in adapter.read(text).unplaced:
            with self.subTest(note=part.note):
                line = re.search(r"\(line (\d+)\)$", part.note)
                assert line is not None
                self.assertEqual(part.text, lines[int(line.group(1)) - 1])

    def test_a_wrapped_paragraph_is_one_part_and_two_adjacent_ones_are_two(self) -> None:
        sections = (
            f"{open_section()}\n\n`foo` \u8fd9\u91cc\u4e00\u3002\n`foo` \u8fd9\u91cc\u4e8c\u3002"
        )
        (part,) = adapter.read(body(sections=sections)).unplaced
        self.assertNotIn("(line", part.note)
        self.assert_own_notes(
            body(sections=sections.replace("\u3002\n`", "\u3002\n\n`")), "\u4e00", "\u4e8c"
        )

    def test_paragraphs_sharing_a_long_prefix_keep_distinct_notes(self) -> None:
        shared = "\u8fd9\u91cc" * 40
        sections = f"{open_section()}\n\n{shared}\u4e00\u3002\n\n{shared}\u4e8c\u3002"
        self.assert_own_notes(body(sections=sections), "\u4e00", "\u4e8c")

    def test_non_ascii_labels_headings_and_sections_quote_their_own_text(self) -> None:
        def details(summary: str) -> str:
            return f"<details>\n<summary>{summary}</summary>\n\nText {summary}.\n</details>"

        for kind, one, two in (
            ("label", "\u8fd9\u91cc\u4e00:\n\nLow.", "\u8fd9\u91cc\u4e8c:\n\nHigh."),
            ("heading", "### \u8fd9\u91cc\u4e00\n\nLow.", "### \u8fd9\u91cc\u4e8c\n\nHigh."),
            ("collapsed section", details("\u8fd9\u91cc\u4e00"), details("\u8fd9\u91cc\u4e8c")),
        ):
            with self.subTest(kind=kind):
                text = body(sections=f"{open_section()}\n\n{one}\n\n{two}")
                self.assert_own_notes(text, "\u4e00", "\u4e8c")
                notes = adapter.read(text).notes
                self.assertTrue(
                    all(f"a {kind} this reader has no spelling for" in n for n in notes)
                )
                self.assertTrue(all("(line" not in n for n in notes))

    def test_a_part_sharing_a_nested_label_s_note_names_its_line(self) -> None:
        sections = "- Odd label:\n\n  - The loop may not end.\n\n**Odd label:**\n\nLow."
        found = adapter.read(body(sections=sections))
        (part,) = found.unplaced
        self.assertRegex(part.note, r"`odd label:` \(line \d+\)$")
        self.assertEqual(2, len(set(found.notes)))
        self.assertTrue(all(re.search(r"`odd label:` \(line \d+\)$", n) for n in found.notes))

    def test_direct_notes_sharing_a_note_each_name_their_line(self) -> None:
        listing = "a findings list label with no list this reader reads: `outstanding findings:`"
        for shape, sections, note in (
            ("nested", "- Odd label:\n\n  - One.\n- Odd label:\n\n  - Two.", "odd label:"),
            (
                "in a placed section",
                what_changed(extra="Odd label:\n\nOne.\n\nOdd label:\n\nTwo.\n\n"),
                "odd label:",
            ),
            (
                "findings list label",
                what_changed(
                    extra="Outstanding findings:\n\nOne.\n\nOutstanding findings:\n\nTwo.\n\n"
                ),
                "outstanding findings:",
            ),
        ):
            with self.subTest(shape=shape):
                text = body(sections=sections)
                found = adapter.read(text)
                self.assertEqual((), found.unplaced)
                self.assertEqual(2, len(set(found.notes)))
                for n in found.notes:
                    line = re.search(rf"`{note}` \(line (\d+)\)$", n)
                    assert line is not None, n
                    self.assertIn(note, text.split("\n")[int(line.group(1)) - 1].lower())
                if note != "odd label:":
                    self.assertTrue(all(n.startswith(listing) for n in found.notes))

    def test_two_identical_unbelievable_counts_each_keep_a_note(self) -> None:
        coverage = "Copilot reviewed 5 out of 4 changed files."
        for shape, sections, note in (
            (
                "finding count in a section",
                f"{open_section('99999 open findings')}\n\n{open_section('99999 open findings')}",
                "a finding count this reader cannot believe",
            ),
            (
                "finding count in a paragraph",
                "**99999 open findings**\n\n**99999 open findings**",
                "a finding count this reader cannot believe",
            ),
            (
                "coverage count",
                f"{coverage}\n\n{coverage}",
                "a coverage count this reader cannot believe",
            ),
        ):
            with self.subTest(shape=shape):
                found = adapter.read(body(sections=sections))
                shared = [n for n in found.notes if n.startswith(note)]
                self.assertEqual(2, len(shared), found.notes)
                self.assertTrue(all(re.search(r"\(line \d+\)$", n) for n in shared), shared)

    def test_direct_notes_sharing_nothing_stay_bare(self) -> None:
        for sections, notes in (
            ("- Odd label:\n\n  - One.", ("odd label:",)),
            (
                "- Odd label:\n\n  - One.\n- Other label:\n\n  - Two.",
                ("odd label:", "other label:"),
            ),
        ):
            with self.subTest(sections=sections):
                found = adapter.read(body(sections=sections))
                self.assertEqual(
                    tuple(f"a label this reader has no spelling for: `{n}`" for n in notes),
                    found.notes,
                )

    ODD = "<details><summary>Odd</summary>Text.</details>"
    UNSPELLED = "a collapsed section this reader has no spelling for: `odd`"

    def test_collapsed_sections_on_one_line_each_number_their_part(self) -> None:
        found = adapter.read(f"{MARKER}\n\n{self.ODD}{self.ODD}\n")
        notes = (f"{self.UNSPELLED} (line 3, part 1)", f"{self.UNSPELLED} (line 3, part 2)")
        self.assertEqual(notes, found.notes)
        self.assertEqual(notes, tuple(p.note for p in found.unplaced))

    def test_only_a_line_holding_two_parts_sharing_a_note_numbers_them(self) -> None:
        other = "<details><summary>Other</summary>Text.</details>"
        found = adapter.read(f"{MARKER}\n\n{self.ODD}{other}{self.ODD}\n\n{self.ODD}\n")
        self.assertEqual(
            (
                f"{self.UNSPELLED} (line 3, part 1)",
                "a collapsed section this reader has no spelling for: `other`",
                f"{self.UNSPELLED} (line 3, part 2)",
                f"{self.UNSPELLED} (line 5)",
            ),
            tuple(p.note for p in found.unplaced),
        )

    def test_collapsed_sections_sharing_any_line_keep_distinct_notes(self) -> None:
        pair = f"{self.ODD}{self.ODD}"
        nested = f"<details><summary>Odd</summary>{self.ODD}</details>{self.ODD}"
        for shape, sections in (
            ("heading", f"### {pair}"),
            ("label", f"{open_section()}\n\n**Odd label:** {pair}"),
            ("paragraph", f"{open_section()}\n\nSome text {self.ODD} more {self.ODD}"),
            ("nested", nested),
        ):
            with self.subTest(shape=shape):
                found = adapter.read(body(sections=sections))
                notes = [p.note for p in found.unplaced]
                self.assertEqual(2, len(notes))
                self.assertEqual(len(notes), len(set(notes)))
                self.assertEqual(tuple(notes), found.notes)
                self.assertTrue(all(re.search(r"\(line \d+, part [12]\)$", n) for n in notes))

    def test_headings_and_labels_sharing_a_note_each_name_their_line(self) -> None:
        for kind, sections in (
            ("heading", "### Odd\n\nLow.\n\n### Odd\n\nHigh."),
            ("label", f"{open_section()}\n\n**Odd label:**\n\nLow.\n\n**Odd label:**\n\nHigh."),
        ):
            with self.subTest(kind=kind):
                found = adapter.read(body(sections=sections))
                notes = [p.note for p in found.unplaced]
                self.assertEqual(2, len(set(notes)))
                self.assertEqual(tuple(notes), found.notes)
                self.assertTrue(all(re.search(r"\(line \d+\)$", n) for n in notes))

    def test_a_shared_ascii_label_keeps_its_note_where_only_one_part_holds_it(self) -> None:
        sections = f"{open_section()}\n\n`foo` \u8fd9\u91cc\u4e00\u3002"
        (note,) = adapter.read(body(sections=sections)).notes
        self.assertEqual(
            "a paragraph this reader has no place for, which may be a finding: `foo`", note
        )

    def test_the_reader_never_raises(self) -> None:
        with mock.patch.object(adapter, "_read", side_effect=ValueError("boom")):
            found = adapter.read("anything")
        self.assertEqual("unknown", found.coverage)
        self.assertEqual("none", found.refusal)
        self.assertEqual(("the reader failed on this body (ValueError)",), found.notes)
        self.assertEqual(("anything",), tuple(p.text for p in found.unplaced))

    def test_a_pathological_body_reads_in_bounded_time(self) -> None:
        for text in ("<details>" * 5000, "> " * 20000 + "x", "`" * 30000, "\u00a0" * 30000):
            with self.subTest(text=text[:10]):
                adapter.read(text)


class TestDetailsLines(unittest.TestCase):
    """A collapsed section inside a paragraph is placed on its own source line."""

    ODD = "<details><summary>Odd</summary>x</details>"

    def test_each_line_break_before_a_tag_moves_it_one_line(self) -> None:
        odd = self.ODD
        for before, line in (
            ("x ", 2),
            ("x\ny ", 3),
            ("x  \ny ", 3),
            ("x\\\ny ", 3),
            ("x `a\nb` ", 3),
            ('x <span\nclass="y"> ', 3),
            ("x <!-- a\nb\nc --> ", 4),
            ("x `a\nb`\nc ", 4),
            (f"x `{odd}` ", 2),
            ("x \\<details> ", 2),
            ("> x `a\n> b` ", 3),
            ("- x `a\n  b` ", 3),
        ):
            with self.subTest(before=before):
                found = adapter.details(adapter.PARSER.parse(f"first\n\n{before}{odd}\n"))
                self.assertEqual([line], [d.start for d in found])
                self.assertEqual([line], [d.end for d in found])

    def test_a_wrapped_code_span_or_tag_leaves_each_note_on_its_own_line(self) -> None:
        for wrap in ("`a\nb`", '<span\nclass="y">'):
            with self.subTest(wrap=wrap):
                text = f"{MARKER}\n\nx {wrap} {self.ODD}\nmore {self.ODD}\n"
                notes = adapter.read(text).notes
                self.assertEqual(
                    tuple(
                        f"a collapsed section this reader has no spelling for: `odd` (line {n})"
                        for n in (4, 5)
                    ),
                    notes,
                )


class TestUnplaced(unittest.TestCase):
    def test_each_unplaced_part_carries_its_own_text(self) -> None:
        odd = (
            "<details>\n<summary>Confidence notes (2)</summary>\n\nHidden finding.\n</details>\n\n"
            "### Confidence assessment\n\nThe loop may not end.\n\n**Risk level:**\n\nLow."
        )
        parts = {p.note: p.text for p in adapter.read(body(sections=odd)).unplaced}
        self.assertEqual(3, len(parts))
        texts = list(parts.values())
        self.assertTrue(any("Hidden finding." in t and "<summary>" in t for t in texts))
        self.assertIn("### Confidence assessment\n\nThe loop may not end.", texts)
        self.assertIn("**Risk level:**\n\nLow.", texts)

    def test_a_body_in_another_layout_is_unplaced_whole(self) -> None:
        text = "## Pull request overview\n\nThe change is narrow."
        self.assertEqual((text,), tuple(p.text for p in adapter.read(text).unplaced))

    def test_an_empty_body_and_a_placed_body_leave_nothing_unplaced(self) -> None:
        self.assertEqual((), adapter.read("").unplaced)
        self.assertEqual((), adapter.read(body(sections=open_section())).unplaced)

    def test_the_fingerprint_is_short_stable_and_named_by_the_text(self) -> None:
        a, b = adapter.Unplaced("one", "first part"), adapter.Unplaced("two", "second part")
        fp = adapter.fingerprint([a, b])
        self.assertRegex(fp, r"^[0-9a-f]{12}$")
        self.assertEqual(fp, adapter.fingerprint([b, a]))
        self.assertNotEqual(fp, adapter.fingerprint([a, b._replace(text="second part.")]))

    def test_an_excerpt_is_bounded_in_lines_and_width(self) -> None:
        text = "\n".join(["x" * 500] + [f"line {n}" for n in range(40)])
        shown = adapter.excerpt(text)
        self.assertEqual(adapter.EXCERPT_LINES + 1, len(shown))
        self.assertTrue(shown[0].endswith("x..."))
        self.assertLessEqual(len(shown[0]), adapter.EXCERPT_WIDTH + 10)
        self.assertIn("29 more lines in the body", shown[-1])

    def test_an_unplaced_label_stops_before_what_the_reader_places(self) -> None:
        odd = "**Reviewer musings:**\n\nThe loop may not end.\n\n" + what_changed()
        (part,) = adapter.read(body(sections=odd)).unplaced
        self.assertIn("The loop may not end.", part.text)
        self.assertNotIn("What changed", part.text)

    def test_a_list_of_skipped_generated_files_is_placed_and_any_other_reason_is_held(self) -> None:
        def entry(reason: str = "Generated file") -> str:
            return f"<li><strong><code>web/lock.json</code></strong>: {reason}</li>"

        def skipped(files: str, content: str, opens: str = "\n\n", closes: str = "\n") -> str:
            summary = f"<summary><strong>{files} not reviewed</strong></summary>"
            return f"<details>\n{summary}{opens}{content}{closes}</details>"

        one, large = entry(), entry("File too large")
        twenty, loop = "<ul>\n" + f"{one}\n" * 20 + "</ul>", "The loop may not end."
        for text, held in (
            (skipped("1 file", f"<ul>\n{one}\n</ul>"), False),
            (skipped("2 files", f"<ul>\n{one}\n{one}\n</ul>"), False),
            (skipped("1 file", f"<ul>\n{large}\n</ul>"), True),
            (skipped("2 files", f"<ul>\n{one}\n{large}\n</ul>"), True),
            (skipped("3 files", f"<ul>\n{one}\n</ul>"), True),
            (skipped("1 file", f"<ul>\n{one}\n</ul>\n\nThe loop may not end."), True),
            (skipped("1 file", f"<ul>\n{one}\n</ul>", opens=f"<ul>{large}</ul>\n"), True),
            (skipped("1 file", f"<ul>\n{one}\n</ul>", closes=f"\n<ul>{large}</ul>"), True),
            (
                skipped("1 file", f"<ul>\n{entry('File too large. Type: Generated file')}\n</ul>"),
                True,
            ),
            (skipped("2 files", "- `a.py`: File too large\n- `b.json`: Generated file"), True),
            (skipped("1 file", ""), True),
            (skipped("56 files", twenty, closes="\n\n_And 36 more._\n"), False),
            (skipped("56 files", twenty, closes="\n\n_And 35 more._\n"), True),
            (skipped("56 files", twenty, closes="\n\n_And 37 more._\n"), True),
            (skipped("3 files", f"<ul>\n{one}\n</ul>", closes="\n_And 2 more._\n"), False),
            (skipped("3 files", f"<ul>\n{large}\n</ul>", closes="\n\n_And 2 more._\n"), True),
            (
                skipped("3 files", f"<ul>\n{one}\n</ul>", closes=f"\n\n_And 2 more._\n\n{loop}\n"),
                True,
            ),
            (
                skipped("3 files", f"<ul>\n{one}\n</ul>\n\n{loop}", closes="\n\n_And 2 more._\n"),
                True,
            ),
            (
                skipped(
                    "3 files", f"<ul>\n{one}\n</ul>", closes="\n\n_And 1 more._\n_And 1 more._\n"
                ),
                True,
            ),
            (skipped("99999 files", f"<ul>\n{one}\n</ul>", closes="\n\n_And 99998 more._\n"), True),
            (skipped("3 files", f"<ul>\n{one}\n</ul>", closes="\n\n_And some more._\n"), True),
        ):
            with self.subTest(text=text):
                found = adapter.read(body(sections=f"{text}\n\n{what_changed()}"))
                self.assertEqual(held, bool(found.unplaced))
                self.assertEqual(("a.py", "docs/b.md"), found.table)

    def test_a_cut_list_that_adds_up_is_placed_with_a_note_naming_the_files_it_leaves_unread(
        self,
    ) -> None:
        unread = "a skipped-files list naming 20 of 56 files, the other 36 skipped for reasons"
        for closes, held, noted in (
            ("\n\n_And 36 more._\n", False, 1),
            ("\n\n_And 35 more._\n", True, 0),
            ("\n\n_And 0 more._\n", True, 0),
            ("\n", True, 0),
        ):
            with self.subTest(closes=closes):
                found = adapter.read(
                    body(sections=f"{skipped_list(20, 56, closes)}\n\n{what_changed()}")
                )
                self.assertEqual(held, bool(found.unplaced))
                self.assertEqual(noted, sum(n.startswith(unread) for n in found.notes))
        whole = adapter.read(body(sections=f"{skipped_list(2, 2)}\n\n{what_changed()}"))
        self.assertEqual(((), ()), (whole.unplaced, whole.notes))

    def test_two_identical_cut_lists_each_keep_a_note(self) -> None:
        cut = skipped_list(1, 3, "\n\n_And 2 more._\n")
        found = adapter.read(body(sections=f"{cut}\n\n{cut}\n\n{what_changed()}"))
        self.assertEqual((), found.unplaced)
        notes = [n for n in found.notes if n.startswith("a skipped-files list naming 1 of 3")]
        self.assertEqual(2, len(notes))
        self.assertTrue(all(re.search(r"\(line \d+\)$", n) for n in notes), notes)

    def test_a_label_inside_a_list_item_is_a_note_and_not_a_part(self) -> None:
        nested = "**Changes:**\n\n- Test updates:\n\n  - Cover the empty case.\n"
        found = adapter.read(body(sections=nested))
        self.assertEqual((), found.unplaced)
        self.assertTrue(any("test updates:" in n for n in found.notes))

    def test_the_effort_tail_stays_out_of_a_trailing_part(self) -> None:
        texts = [
            adapter.read(body(sections="**Risk level:**\n\nLow.", tail=tail)).unplaced[0].text
            for tail in ("<sub>Review effort: Lite</sub>", "<sub>Review effort: Balanced</sub>")
        ]
        self.assertEqual(["**Risk level:**\n\nLow."] * 2, texts)

    def test_a_count_line_ends_a_trailing_part(self) -> None:
        texts = [
            adapter.read(body(sections=f"**Risk level:**\n\nLow.\n\n{count}")).unplaced[0].text
            for count in ("**0 open findings**", "**No open findings**")
        ]
        self.assertEqual(["**Risk level:**\n\nLow."] * 2, texts)

    def test_an_other_table_or_html_line_stays_inside_the_part(self) -> None:
        for middle in ("| Area | Note |\n|---|---|\n| retry | off by one |", "<!-- aside -->"):
            with self.subTest(middle=middle):
                odd = f"### Risk notes\n\n{middle}\n\nThe loop may not end."
                (part,) = adapter.read(body(sections=odd)).unplaced
                self.assertIn("The loop may not end.", part.text)

    def test_a_heading_inside_an_unknown_section_is_not_a_second_part(self) -> None:
        odd = (
            "<details>\n<summary>Confidence notes (1)</summary>\n\n### Inner\n\n"
            "**Odd label:**\n\nText.\n</details>"
        )
        (part,) = adapter.read(body(sections=odd)).unplaced
        self.assertIn("### Inner", part.text)


class TestHasProse(unittest.TestCase):
    """Prose is text outside code and raw HTML, so a marker never rides on a body of code alone."""

    def test_a_body_of_code_or_html_alone_has_none(self) -> None:
        for text in (
            "`Fixed in abc`",
            "`one` `two`",
            "# `Fixed`",
            "- `Fixed in abc`",
            "> `Fixed in abc`",
            "| `a` |\n| --- |\n| `b` |",
            "[`abc`](https://example.com/abc)",
            "<b></b>",
            "```\nFixed in abc\n```",
            "    Fixed in abc",
            "<!-- marker -->",
            " \n\n ",
            "",
        ):
            with self.subTest(text=text):
                self.assertFalse(adapter.has_prose(text))

    def test_text_beside_code_or_html_has_some(self) -> None:
        for text in (
            "Fixed in `abc`.",
            "`abc` fixes it.",
            "<b>Fixed</b> in `abc`",
            "[Fixed in abc](https://example.com/abc)",
            "`Fixed in abc`\n\nThe check now reads the head.",
            "```\ncode\n```\n\nFixed.",
        ):
            with self.subTest(text=text):
                self.assertTrue(adapter.has_prose(text))


class TestOtherReviewers(unittest.TestCase):
    def test_coderabbit_outside_diff_counts_its_heading(self) -> None:
        text = (
            "Walkthrough prose.\n\n> <details>\n> <summary>\u26a0\ufe0f Outside diff range "
            "comments (3)</summary><blockquote>\n> \n> <details>\n> <summary>a.py (3)</summary>"
            "<blockquote>\n> \n> `12-14`: **Off by one.**\n> \n> </blockquote></details>\n> \n"
            "> </blockquote></details>\n"
        )
        found = adapter.read(text, "coderabbit")
        self.assertEqual(3, found.counts["previously_missed"])
        self.assertIn("Off by one.", found.sections[0].text)
        self.assertEqual((), found.notes)

    def test_coderabbit_rate_limit_in_both_shapes(self) -> None:
        marker = (
            "<!-- This is an auto-generated comment: rate limited by coderabbit.ai -->\n\nText."
        )
        reply = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n<details>\n"
            "<summary>\u26a0\ufe0f Action not completed</summary>\n\nReview rate limited.\n"
            "</details>\n"
        )
        self.assertEqual("coderabbit.ai", adapter.read(marker, "coderabbit").rate_limited)
        self.assertEqual("coderabbit.ai", adapter.read(reply, "coderabbit").rate_limited)
        self.assertIsNone(adapter.read("Walkthrough prose.", "coderabbit").rate_limited)

    def test_qodo_open_findings_skip_closed_badges_and_nested_blocks(self) -> None:
        def finding(n: int, title: str, badge: str = "") -> str:
            return (
                f"<details>\n<summary>  {n}.  {title}{badge} <code>Bug</code></summary>\n\n"
                "> <details>\n><summary>Description</summary>\n>\n>The name misleads.\n"
                "></details>\n\n</details>\n"
            )

        text = (
            "<h3>Code Review by Qodo</h3>\n\n"
            + finding(1, "Bad naming")
            + finding(2, "<s>Old</s>", " <code>\u2713 Resolved</code>")
        )
        found = adapter.read(text, "qodo")
        self.assertEqual(1, found.open)
        self.assertEqual(["1. Bad naming Bug"], [s.title.strip() for s in found.sections])


class TestCutSkippedListThroughTheGate(fixtures.GqlCase):
    """A cut-short skipped-files list read by the gate: placed, noted, and answered per round."""

    def setUp(self) -> None:
        super().setUp()
        default = pr_review_policy.load_default()
        self.enterContext(mock.patch.object(pr_review_policy, "policy_for", return_value=default))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    @staticmethod
    def round_with(closes: str, oid: str = fixtures.HEAD, rid: str = "PRR_cut") -> Node:
        """A clean round on `oid` carrying a list of 20 skipped files of the 56 it states."""
        clean = fixtures.overview_v2(
            open_count="0 open findings", entries=0, verdict="### Approval recommended"
        )
        cut = skipped_list(20, 56, closes)
        return fixtures.review(
            oid=oid, body=clean.replace("\n\n<sub>", f"\n\n{cut}\n\n<sub>"), rid=rid
        )

    def status(self, pr: Node) -> int:
        self.answer(pr)
        return pr_review.main(["status", "7", "--repo", "o/r"])

    @staticmethod
    def owed(pr: Node) -> list[str]:
        """The noted count `merge` reads as `OUTPUT_NOTED`, every other count read as zero."""
        fields = dict.fromkeys(answers.COUNTED, "0") | {answers.NOTED: "1"}
        return answers.unanswered(pr, fields)[1]

    @staticmethod
    def acked(item: answers.Item) -> Node:
        mark = answers.FINDING_ACK.format(item.key, "declined")
        return fixtures.ack(
            "0" * 12, "OWNER", text=f"Declined: the cut files are generated.\n\n{mark}"
        )

    def test_a_cut_list_that_adds_up_holds_only_the_merge_until_an_ack_answers_it(self) -> None:
        pr = fixtures.payload([self.round_with("\n\n_And 36 more._\n")], files=["a.py"])
        self.assertEqual(0, self.status(pr))
        out = self.out.getvalue()
        self.assertIn("shapes=NOTED ", out)
        self.assertIn(f"{answers.NOTED} (1): a skipped-files list names only some", out)
        self.assertIn("anything the read finds its outcome under `pr-review-conduct`", out)
        self.assertIn("answer the note's key with that outcome", out)
        self.assertIn(
            "Where the read finds nothing, answer it as `declined`, naming the files read", out
        )
        self.assertIn("`comment 7 --repo o/r --ack <key>=<outcome> --body <outcomes>`", out)
        self.assertNotIn("scripts/reviewers/", out)
        (item,) = [i for i in answers.items(pr) if i.kind == answers.NOTED]
        self.assertIn("naming 20 of 56 files, the other 36 skipped", item.text)
        self.assertEqual([f"{answers.NOTED}=1"], self.owed(pr))
        answered = fixtures.payload(
            [self.round_with("\n\n_And 36 more._\n")], comments=[self.acked(item)], files=["a.py"]
        )
        self.assertEqual([], self.owed(answered))

    def test_an_unplaced_note_beside_a_cut_list_keeps_its_own_guidance(self) -> None:
        earlier = fixtures.review(oid=fixtures.OLD, body=fixtures.unplaced("Earlier."), rid="PRR_o")
        rounds = [earlier, self.round_with("\n\n_And 36 more._\n")]
        self.assertEqual(0, self.status(fixtures.payload(rounds, files=["a.py"])))
        out = self.out.getvalue()
        self.assertIn(f"{answers.NOTED} (2): the reader placed part of what the reviewer", out)
        self.assertIn("which hosts this script. A skipped-files list names only some", out)

    def test_a_new_round_renews_the_note(self) -> None:
        first = self.round_with("\n\n_And 36 more._\n", oid=fixtures.OLD, rid="PRR_one")
        (item,) = [i for i in answers.items(fixtures.payload([first])) if i.kind == answers.NOTED]
        rounds = [first, self.round_with("\n\n_And 36 more._\n", rid="PRR_two")]
        pr = fixtures.payload(rounds, comments=[self.acked(item)], files=["a.py"])
        self.assertEqual([f"{answers.NOTED}=1"], self.owed(pr))

    def test_a_cut_list_that_does_not_add_up_still_holds(self) -> None:
        pr = fixtures.payload([self.round_with("\n\n_And 35 more._\n")], files=["a.py"])
        self.assertEqual(50, self.status(pr))
        self.assertIn("shapes=HELD ", self.out.getvalue())


def cr_badge(level: str) -> str:
    """CodeRabbit's severity badge, a `picture` whose alt text names the level in words."""
    return (
        '<sub><picture><source media="(prefers-color-scheme: dark)" '
        f'srcset="https://example.test/{level}-dark.svg" /><img width="37" height="16" '
        f'alt="{level.replace("-", " ").capitalize()}" src="https://example.test/{level}.svg" />'
        "</picture></sub>"
    )


def cr_row(text: str) -> str:
    """One architecture row, the finding's text between the layout's row markers."""
    return (
        "<dl><dd>\n\n<!-- actionable-architecture-row:start -->\n\n"
        f"<div>{text}</div>\n\n<!-- actionable-architecture-row:end -->\n\n</dd></dl>\n\n"
    )


def cr_entry(level: str, *texts: str) -> str:
    """One collapsed entry under a findings heading, a group of several rows where it has them.

    One row titles the entry with its own opening words. Several title it with their count and
    each open on their badge, the way the layout groups findings of one severity.
    """
    title = f"{texts[0][:24]}\u2026" if len(texts) == 1 else str(len(texts))
    rows = (
        cr_row(texts[0])
        if len(texts) == 1
        else "".join(f"{cr_badge(level)} \u00b7 {t[:24]}\u2026\n\n{cr_row(t)}" for t in texts)
    )
    return (
        f"<details>\n<summary>&nbsp;&nbsp;{cr_badge(level)} \u00b7 {title}</summary>\n\n"
        f"<dl><dd>\n\n{rows}</dd></dl>\n\n</details>\n\n"
    )


CR_PROMPT = (
    "---\n\n<details>\n<summary>Prompt to fix all issues</summary>\n<dl>\n<dd>\n\n"
    "```\nArchitecture findings:\n- minor: The cache outlives its key.\n```\n\n"
    "</dd>\n</dl>\n</details>\n"
)
CR_PRE_MERGE = (
    "<details>\n<summary><strong>Pre-merge checks: 1 failed</strong></summary>\n<dl>\n<dd>\n\n"
    "The title check failed on its casing.\n\n</dd>\n</dl>\n</details>\n\n"
)


def cr_findings_layout(*sections: tuple[str, str], tail: str = CR_PROMPT) -> str:
    """A CodeRabbit review body in its `actionable-findings-layout:v1` shape.

    Each section is a heading and its entries, wrapped in the layout's `<dl><dd>`. `tail` follows
    the last wrapper directly. The prompt block the layout closes on repeats every finding as
    plain text. Neither it nor a pre-merge checks block is a finding of its own.
    """
    headed = "".join(
        f"#### {heading}\n\n<dl><dd>\n\n{entries}</dd></dl>\n\n" for heading, entries in sections
    )
    return (
        "<!-- coderabbit-ai-generated:v1 -->\n\n<!-- actionable-findings-layout:v1 -->\n\n"
        f"## Review comments\n\n{headed}{tail}"
    )


CR_CACHE = "The cache outlives its key, so a renamed entry reads stale data."
CR_RETRY = "The retry loop has no bound, so a refused call spins until the job times out."
CR_LOG = "The log line prints the whole request, which a later reader cannot page through."


def cr_unthreaded(level: str, *texts: str, mark: bool = True) -> str:
    """A group of findings CodeRabbit lists whole under its inline heading, opening no thread.

    Each finding is a list item carrying its own collapsed prompt block, and its id where `mark`.
    """
    items = "".join(
        f"<li><div><strong>{t}</strong></div>\n<div><code>a.py</code>, lines <code>1{n}</code></div>"
        "\n\n<details>\n<summary>Prompt to fix issue</summary>\n<dl>\n<dd>\n\n"
        f"```\nReview comment at @a.py at line 1{n}:\n{t}\n```\n\n</dd>\n</dl>\n</details>\n\n"
        f"{f'<!-- cr-comment:v1:b0{n} -->' if mark else ''}</li>\n"
        for n, t in enumerate(texts)
    )
    return cr_group(level, len(texts), items)


def cr_group(level: str, count: int, items: str) -> str:
    """One badged group under the inline heading, stating its count over its list items."""
    return (
        f"<details>\n<summary>&nbsp;&nbsp;{cr_badge(level)} \u00b7 {count}</summary>\n\n"
        f"<dl><dd>\n\n<ol>\n{items}</ol>\n\n</dd></dl>\n\n</details>\n\n"
    )


def cr_linked(level: str, *ids: str) -> str:
    """A group CodeRabbit threads, each finding a titled link ending on the id its thread carries."""
    return cr_group(level, len(ids), "".join(cr_item(i) for i in ids))


def cr_item(finding: str) -> str:
    """One threaded finding's item, its title linking to its id."""
    return (
        f'<li><a href="https://example.test/files?file=a.py#finding-{finding}">Threaded {finding}.'
        f"</a><!-- actionable-inline:0{finding} --></li>\n"
    )


def cr_thread(*ids: str, login: str = "coderabbitai") -> Node:
    """The thread CodeRabbit opens for one finding, or for several it posts as one comment."""
    said = "\n\n".join(f"**Threaded {i}.**\n\n<!-- cr-comment:v1:{i} -->" for i in ids)
    return fixtures.thread(f"T_{ids[0]}", login=login, body=said, resolved=True)


CR_ARCHITECTURE = cr_findings_layout(
    (
        "Architecture Findings",
        cr_entry("minor", CR_CACHE) + cr_entry("trivial", CR_RETRY, CR_LOG),
    ),
    ("Inline Comments", cr_linked("minor", "a1", "a2")),
)
CR_THREADS = [cr_thread("a1"), cr_thread("a2")]


class TestCodeRabbitFindingsLayout(fixtures.GqlCase):
    """CodeRabbit's unthreaded findings in its headed layout, read and held until answered."""

    def setUp(self) -> None:
        super().setUp()
        default = pr_review_policy.load_default()
        self.enterContext(mock.patch.object(pr_review_policy, "policy_for", return_value=default))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    @staticmethod
    def rabbit(body: str) -> Node:
        return fixtures.review(login="coderabbitai", body=body, at=fixtures.LATE, rid="PRR_cr")

    @staticmethod
    def owed(pr: Node, count: str = "3") -> list[str]:
        """The counts `merge` reads as unanswered, `cr_outside_diff` reading `count`, others zero."""
        fields = dict.fromkeys(answers.COUNTED, "0") | {"cr_outside_diff": count}
        return answers.unanswered(pr, fields)[0]

    def test_each_architecture_entry_is_a_section_of_its_own(self) -> None:
        found = adapter.read(
            CR_ARCHITECTURE, "coderabbit", thread_texts=adapter.carriers(CR_THREADS, "coderabbitai")
        )
        self.assertEqual(
            [("previously_missed", 1), ("previously_missed", 2)],
            [(s.kind, s.findings) for s in found.sections],
        )
        self.assertEqual({"Architecture Findings"}, {s.title for s in found.sections})
        self.assertIn(CR_CACHE, found.sections[0].text)
        self.assertIn("[Minor]", found.sections[0].text)
        self.assertNotIn(CR_RETRY, found.sections[0].text)
        self.assertIn(CR_RETRY, found.sections[1].text)
        self.assertIn(CR_LOG, found.sections[1].text)
        self.assertEqual(3, found.counts["previously_missed"])
        self.assertEqual((), found.notes)

    def test_a_group_no_thread_carries_is_counted_printed_and_held_whatever_its_badge(self) -> None:
        for level in ("additional-comments", "nitpick", "some-later-badge"):
            with self.subTest(level=level):
                loose = cr_unthreaded(level, CR_RETRY, CR_LOG)
                body = cr_findings_layout(("Inline Comments", cr_linked("minor", "a1") + loose))
                rounds = [fixtures.review(), self.rabbit(body)]
                threads = [cr_thread("a1")]
                pr = fixtures.payload(rounds, threads, files=["a.py"])
                self.answer(pr)
                self.assertEqual(0, pr_review.main(["status", "7", "--repo", "o/r"]))
                out = self.out.getvalue()
                self.out.truncate(self.out.seek(0))
                self.assertIn("cr_outside_diff=2 (on_head=2 earlier=0)", out)
                self.assertIn(CR_RETRY, out)
                self.assertIn(CR_LOG, out)
                self.assertNotIn("Threaded a1.", out)
                (item,) = [i for i in answers.items(pr) if i.kind == "cr_outside_diff"]
                self.assertEqual(["cr_outside_diff=2"], self.owed(pr, "2"))
                mark = answers.FINDING_ACK.format(item.key, "declined")
                acked = fixtures.ack("0" * 12, "OWNER", text=f"Declined: disproved.\n\n{mark}")
                answered = fixtures.payload(rounds, threads, comments=[acked], files=["a.py"])
                self.assertEqual([], self.owed(answered, "2"))

    def test_an_inline_group_counts_only_the_findings_no_thread_carries(self) -> None:
        loose = cr_unthreaded("nitpick", CR_LOG)
        over = cr_group("minor", 1, cr_item("a1") + cr_item("a2"))
        mixed = cr_group("minor", 2, f"{cr_item('a1')}<li><div>{CR_LOG}</div></li>\n")
        for name, group, threads, want in (
            ("one thread each", cr_linked("minor", "a1", "a2"), CR_THREADS, []),
            ("one thread for both", cr_linked("minor", "a1", "a2"), [cr_thread("a1", "a2")], []),
            ("one of two", cr_linked("minor", "a1", "a2"), [cr_thread("a1")], [1]),
            ("an unrelated thread", cr_linked("minor", "a1"), [cr_thread("a2")], [1]),
            ("no thread", cr_linked("minor", "a1", "a2"), [], [2]),
            ("another's thread", cr_linked("minor", "a1"), [cr_thread("a1", login="someone")], [1]),
            ("another's on a nitpick", loose, [cr_thread("b00", login="someone")], [1]),
            ("one threaded, one with no id", mixed, [cr_thread("a1")], [1]),
            ("more ids than its count", over, [cr_thread("a1")], [1]),
            ("no id", cr_unthreaded("nitpick", CR_LOG, mark=False), CR_THREADS, [1]),
        ):
            with self.subTest(name=name):
                body = cr_findings_layout(("Inline Comments", group))
                pr = fixtures.payload([fixtures.review(), self.rabbit(body)], threads)
                found, _ = pr_review_rounds.collected(pr, "coderabbitai", "previously_missed")
                self.assertEqual(want, [s.findings for _, s, _ in found])

    def test_an_additional_comments_group_is_read_under_a_renamed_heading(self) -> None:
        body = cr_findings_layout(("Notes", cr_unthreaded("additional-comments", CR_LOG)))
        self.assertEqual([1], [s.findings for s in adapter.read(body, "coderabbit").sections])

    def test_the_inline_comments_and_the_prompt_block_are_not_findings_of_their_own(self) -> None:
        found = adapter.read(
            CR_ARCHITECTURE, "coderabbit", thread_texts=adapter.carriers(CR_THREADS, "coderabbitai")
        )
        text = " ".join(s.text for s in found.sections)
        self.assertNotIn("Threaded a1.", text)
        self.assertNotIn("Architecture findings:", text)

    def test_a_block_right_after_the_last_wrapper_is_no_finding(self) -> None:
        for heading, entries, want in (
            ("Architecture Findings", cr_entry("minor", CR_CACHE), [1]),
            ("Outside the diff (1)", cr_entry("minor", CR_CACHE), [1]),
        ):
            with self.subTest(heading=heading):
                body = cr_findings_layout((heading, entries), tail=CR_PRE_MERGE + CR_PROMPT)
                found = adapter.read(body, "coderabbit")
                self.assertEqual(want, [s.findings for s in found.sections])
                self.assertIn(CR_CACHE, found.sections[0].text)
                self.assertNotIn("title check", found.sections[0].text)

    def test_counted_headings_of_the_layout_each_count_their_run(self) -> None:
        body = cr_findings_layout(
            ("Outside the diff (1)", cr_entry("minor", CR_CACHE)),
            ("Additional findings (2)", cr_entry("minor", CR_RETRY) + cr_entry("major", CR_LOG)),
        )
        found = adapter.read(body.replace("<dl><dd>\n\n<details>", "<details>"), "coderabbit")
        self.assertEqual(
            [("Outside the diff (1)", 1), ("Additional findings (2)", 2)],
            [(s.title, s.findings) for s in found.sections],
        )
        self.assertIn(CR_CACHE, found.sections[0].text)
        self.assertIn(CR_LOG, found.sections[1].text)

    def test_an_architecture_heading_with_no_entry_still_counts_one(self) -> None:
        found = adapter.read(cr_findings_layout(("Architecture Findings", "")), "coderabbit")
        self.assertEqual([("previously_missed", 1)], [(s.kind, s.findings) for s in found.sections])

    def test_an_entry_whose_summary_states_zero_still_holds_one(self) -> None:
        entry = cr_entry("minor", CR_CACHE).replace(f"\u00b7 {CR_CACHE[:24]}\u2026", "\u00b7 0")
        found = adapter.read(cr_findings_layout(("Architecture Findings", entry)), "coderabbit")
        self.assertEqual([1], [s.findings for s in found.sections])
        self.assertIn(CR_CACHE, found.sections[0].text)

    def test_the_digest_keys_each_entry_and_merge_holds_until_each_is_answered(self) -> None:
        rounds = [fixtures.review(), self.rabbit(CR_ARCHITECTURE)]
        pr = fixtures.payload(rounds, CR_THREADS, files=["a.py"])
        self.answer(pr)
        self.assertEqual(0, pr_review.main(["status", "7", "--repo", "o/r"]))
        out = self.out.getvalue()
        self.assertIn("cr_outside_diff=3 (on_head=3 earlier=0)", out)
        self.assertEqual(2, len(re.findall(r"CODERABBIT OUTSIDE-DIFF \(on head\) key=", out)))
        self.assertIn(CR_CACHE, out)
        found = [i for i in answers.items(pr) if i.kind == "cr_outside_diff"]
        self.assertEqual(2, len({i.key for i in found}))
        self.assertEqual(["cr_outside_diff=3"], self.owed(pr))
        marks = [answers.FINDING_ACK.format(i.key, "declined") for i in found]
        one = fixtures.ack("0" * 12, "OWNER", text=f"Declined: disproved.\n\n{marks[0]}")
        half = fixtures.payload(rounds, CR_THREADS, comments=[one], files=["a.py"])
        self.assertEqual(["cr_outside_diff=3"], self.owed(half))
        both = fixtures.ack("0" * 12, "OWNER", text="Declined: disproved.\n\n" + "\n".join(marks))
        whole = fixtures.payload(rounds, CR_THREADS, comments=[both], files=["a.py"])
        self.assertEqual([], self.owed(whole))


if __name__ == "__main__":
    unittest.main(verbosity=2)
