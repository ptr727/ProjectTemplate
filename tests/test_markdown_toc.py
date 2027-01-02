#!/usr/bin/env python3
"""Drive the Table of Contents generator and checker against constructed Markdown.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_markdown_toc.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import no_live_gh  # noqa: F401

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "toc_lint.py"
sys.path.insert(0, str(REPO / ".github" / "actions" / "prose-gate"))
import markdown_toc as toc
from fake_child import FakeChild, deliver, signal_as_called
from host_capability import requires_symlink
from test_hub_fetch_run import InterruptExitCases
from test_pre_commit_hook import assert_group_ended, end_group, wait_until_started
from test_signal_guard import load

GATE = load(".github/actions/prose-gate/prose_lint.py")
OMIT = "<!-- omit from toc -->"
DOC = (
    f"# Title {OMIT}\n\n## Table of Contents {OMIT}\n\n- [Old](#old)\n\n"
    "## Alpha\n\n### Beta\n\n#### Deep\n\n## Gamma\n"
)
FIXED = (
    f"# Title {OMIT}\n\n## Table of Contents {OMIT}\n\n"
    "- [Alpha](#alpha)\n  - [Beta](#beta)\n- [Gamma](#gamma)\n\n"
    "## Alpha\n\n### Beta\n\n#### Deep\n\n## Gamma\n"
)


def messages(text: str, **kwargs: object) -> list[str]:
    return [f.message for f in toc.check(text.encode(), **kwargs)]  # type: ignore[arg-type]


def load_from(directory: str, name: str) -> ModuleType:
    """The module `name`, imported from `directory` without leaving that directory on the path."""
    sys.path.insert(0, str(REPO / directory))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(REPO / directory))


def load_toc_lint() -> ModuleType:
    """The CLI script, imported from `scripts/`."""
    return load_from("scripts", "toc_lint")


class TestSlugs(unittest.TestCase):
    def slug(self, text: str) -> str:
        return toc.slugs(toc.headings([f"## {text}"]))[0]

    def test_punctuation_is_dropped_and_spaces_become_hyphens(self) -> None:
        self.assertEqual(
            "if-publishing-a-package-nuget-or-pypi",
            self.slug("If Publishing a Package (NuGet or PyPI)"),
        )

    def test_keeps_underscore_hyphen_and_digits(self) -> None:
        self.assertEqual("3rd-party_tools-v2", self.slug("3rd Party_Tools-v2"))

    def test_markup_is_reduced_to_text(self) -> None:
        self.assertEqual(
            "run-the-tool-now", self.slug("Run **the** [tool](https://example.invalid) `now`")
        )

    def test_rendered_text_decides_the_slug(self) -> None:
        self.assertEqual("the-__init__-method", self.slug("The `__init__` Method"))
        self.assertEqual("a--b", self.slug("A &amp; B"))
        self.assertEqual("co-levels-", self.slug("CO\u2082 Levels \u00bd"))
        self.assertEqual("see-httpsexampleinvalid", self.slug("See <https://example.invalid>"))
        self.assertEqual("emphasis-and-text", self.slug("_Emphasis_ and <b>text</b>"))

    def test_comment_is_removed_but_not_the_space_before_it(self) -> None:
        self.assertEqual("name-", self.slug(f"Name {OMIT}"))

    def test_unicode_letters_are_kept(self) -> None:
        self.assertEqual("café-menu", self.slug("Café: Menu"))

    def test_duplicates_count_in_document_order(self) -> None:
        found = toc.headings(["## Same", "## Same", "## Same", "## Same-1"])
        self.assertEqual(["same", "same-1", "same-2", "same-1"], toc.slugs(found))

    def test_each_anchor_the_list_writes_names_a_region_the_audit_reads(self) -> None:
        extract_anchored: Callable[[str, str], str | None] = load_from(
            "spec", "fidelity_text"
        ).extract_anchored
        titles = (
            "Cafe\u0301 & Co.",
            "CO\u2082 Levels \u00bd",
            "a\u203fb",
            "\u0130stanbul",
            "See [Docs](https://example.invalid) `now`",
            "Name <!-- note -->",
        )
        body = "".join(f"\n## {title}\n\nBody.\n" for title in titles)
        text = toc.fix(f"# T {OMIT}\n\n## Table of Contents {OMIT}\n{body}".encode()).decode()
        anchors = [line.split("](#", 1)[1][:-1] for line in text.split("\n") if "](#" in line]
        self.assertEqual(len(titles), len(anchors))
        for title, anchor in zip(titles, anchors):
            with self.subTest(title=title):
                region = extract_anchored(text, anchor)
                self.assertIsNotNone(region)
                assert region is not None
                self.assertEqual(f"## {title}", region.split("\n")[0])


class TestExtensionParity(unittest.TestCase):
    def test_every_heading_matches_what_the_extension_wrote(self) -> None:
        path = REPO / "tests" / "fixtures" / "toc_extension_parity.json"
        cases: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 50)
        for case in cases:
            with self.subTest(case=case["name"]):
                found = toc.headings(case["markdown"])
                got = [
                    {"level": h.level, "omitted": h.omitted, "text": h.entry, "slug": slug}
                    for h, slug in zip(found, toc.slugs(found))
                ]
                self.assertEqual(case["headings"], got)


class TestHeadings(unittest.TestCase):
    def test_fenced_headings_are_not_headings(self) -> None:
        lines = ["## A", "```", "## B", "```", "~~~~", "## C", "~~~", "## D", "~~~~", "## E"]
        self.assertEqual(["A", "E"], [h.raw for h in toc.headings(lines)])

    def test_closing_hashes_and_indent(self) -> None:
        self.assertEqual("A", toc.headings(["  ## A ##"])[0].raw)
        self.assertEqual([], toc.headings(["    ## code"]))

    def test_first_toc_heading_counts_case_insensitively(self) -> None:
        found = toc.headings(["# A", "## table of CONTENTS <!-- x -->", "## Table of Contents"])
        self.assertEqual(1, toc.toc_index(found))


class TestHeadingSource(unittest.TestCase):
    def test_a_lone_carriage_return_does_not_shift_the_entry_source(self) -> None:
        found = toc.headings(["a\rb", "## First", "", "## Second"])
        self.assertEqual(["First", "Second"], [h.entry for h in found])

    def test_a_carriage_return_ending_no_line_is_refused_where_it_sits(self) -> None:
        for text, line in (
            (f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A\rB\n\n## C\n", 5),
            ("# T\rX\n\n## Table of Contents\n\n## A\n", 1),
            (f"# T {OMIT}\r\n\r\n## Table of Contents {OMIT}\r\n\r\nText\r\r\n## A\r\n", 5),
            ("# T\rX\n", 1),
            (f"Intro\r## Table of Contents {OMIT}\n\n- [Old](#old)\n\n## A\n", 1),
        ):
            with self.subTest(text=text):
                data = text.encode()
                self.assertEqual(data, toc.fix(data))
                for require in (False, True):
                    self.assertEqual([(line, toc.BARE_CR)], list(toc.check(data, require=require)))

    def test_only_a_plain_title_is_the_toc_heading(self) -> None:
        for title in ('Table of Contents <a id="t"></a>', "<b>Table of Contents</b>"):
            with self.subTest(title=title):
                self.assertIsNone(toc.toc_index(toc.headings([f"## {title}"])))
        self.assertIsNone(toc.toc_index(toc.headings(["Intro", "Table of Contents", "---"])))
        self.assertEqual(0, toc.toc_index(toc.headings([f"## Table of Contents {OMIT}"])))


class TestCheck(unittest.TestCase):
    def test_stale_list_is_reported_on_the_heading(self) -> None:
        found = toc.check(DOC.encode())
        self.assertEqual(
            [(3, "Stale TOC, run scripts/toc_lint.py --fix FILE, downstream via hub_fetch_run.py")],
            found,
        )

    def test_current_list_is_clean(self) -> None:
        self.assertEqual([], messages(FIXED))

    def test_file_without_toc_is_out_of_scope_unless_root_readme(self) -> None:
        self.assertEqual([], messages("# T\n\n## A\n"))
        self.assertEqual(
            [
                "README.md carries no Table of Contents heading, add one, then run scripts/toc_lint.py --fix, downstream via hub_fetch_run.py"
            ],
            messages("# T\n", require=True),
        )

    def test_h1_and_above_toc_need_the_marker(self) -> None:
        text = "# T\n\n## Intro\n\n## Table of Contents\n\n## A\n"
        found = messages(text)
        self.assertIn(f"H1 heading must end with {OMIT}", found)
        self.assertIn(f"heading at or above the Table of Contents must end with {OMIT}", found)
        self.assertEqual(4, len(found))

    def test_included_level_after_toc_must_not_carry_marker(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A {OMIT}\n\n#### D {OMIT}\n"
        found = messages(text)
        self.assertIn(f"heading at an included level must not carry {OMIT}", found)
        self.assertEqual(2, len(found))

    def test_legacy_spelling_is_omitted_but_reported(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A <!-- omit in toc -->\n"
        found = messages(text)
        self.assertEqual(
            [
                "use <!-- omit from toc --> rather than <!-- omit in toc -->",
                f"heading at an included level must not carry {OMIT}",
            ],
            found,
        )

    def test_levels_parameter_widens_the_list(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A\n\n#### D\n"
        want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n    - [D](#d)\n\n## A\n\n#### D\n"
        self.assertEqual(want.encode(), toc.fix(text.encode(), (2, 4)))


class TestFix(unittest.TestCase):
    def test_rewrites_stale_list(self) -> None:
        self.assertEqual(FIXED.encode(), toc.fix(DOC.encode()))

    def test_is_idempotent(self) -> None:
        once = toc.fix(DOC.encode())
        self.assertEqual(once, toc.fix(once))

    def test_crlf_and_bom_are_kept(self) -> None:
        data = toc.BOM + DOC.replace("\n", "\r\n").encode()
        fixed = toc.fix(data)
        self.assertEqual(toc.BOM + FIXED.replace("\n", "\r\n").encode(), fixed)
        self.assertNotIn(b"\n", fixed.replace(b"\r\n", b""))

    def test_empty_and_hand_written_regions_are_replaced(self) -> None:
        for body in ("", "\n", "- [x](#x)\n", "\n\n- [x](#x)\n\n"):
            text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n{body}\n## A\n"
            want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A\n"
            with self.subTest(body=body):
                self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_toc_last_in_file_keeps_final_newline(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n"
        self.assertEqual(text.encode(), toc.fix(text.encode()))

    def test_list_below_toc_with_no_entries_leaves_one_blank_line(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n- [Old](#old)\n\n#### Deep\n"
        want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n#### Deep\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_content_beside_the_list_is_kept(self) -> None:
        head = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
        for extra in ("Some words.\n", "<!-- markdownlint-disable MD033 -->\n"):
            text = f"{head}{extra}\n## A\n"
            want = f"{head}- [A](#a)\n\n{extra}\n## A\n"
            with self.subTest(extra=extra):
                self.assertEqual(want.encode(), toc.fix(text.encode()))
                self.assertEqual(want.encode(), toc.fix(want.encode()))
        text = f"{head}- [Old](#old)\n\nKept.\n\n## A\n"
        self.assertEqual(f"{head}- [A](#a)\n\nKept.\n\n## A\n".encode(), toc.fix(text.encode()))

    def test_setext_headings_are_read_and_marked_on_the_text_line(self) -> None:
        text = f"Title\n=====\n\n## Table of Contents {OMIT}\n\nSection\n-------\n"
        want = (
            f"Title {OMIT}\n=====\n\n## Table of Contents {OMIT}\n\n"
            "- [Section](#section)\n\nSection\n-------\n"
        )
        self.assertEqual(want.encode(), toc.fix(text.encode()))
        self.assertEqual(want.encode(), toc.fix(want.encode()))

    def test_html_blocks_comments_and_details_hold_no_headings(self) -> None:
        text = (
            f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n<!--\n## Hidden\n-->\n\n"
            "<details>\n\n## In Details\n\n</details>\n\n<div>\n## Raw\n</div>\n\n## Real\n"
        )
        self.assertEqual(
            ["Table of Contents", "Real"],
            [h.raw.replace(OMIT, "").strip() for h in toc.headings(text.split("\n"))][1:2]
            + ["Real"],
        )
        listed = [
            line for line in toc.fix(text.encode()).decode().split("\n") if line.startswith("- [")
        ]
        self.assertEqual(["- [In Details](#in-details)", "- [Real](#real)"], listed)

    def test_marker_line_above_a_heading_omits_it_once(self) -> None:
        text = f"# T {OMIT}\n\n{OMIT}\n## Intro\n\n## Table of Contents {OMIT}\n\n## Keep\n"
        want = f"# T {OMIT}\n\n{OMIT}\n## Intro\n\n## Table of Contents {OMIT}\n\n- [Keep](#keep)\n\n## Keep\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))
        self.assertEqual([], toc.check(want.encode()))

    def test_marker_line_above_is_respelled_and_counts_above_the_toc(self) -> None:
        text = "<!-- omit in toc -->\n# T\n\n<!-- omit in toc -->\n## Table of Contents\n"
        want = f"{OMIT}\n# T\n\n{OMIT}\n## Table of Contents\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_marker_line_above_an_included_heading_is_deleted(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n{OMIT}\n## A\n"
        want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_indent_counts_from_the_shallowest_level_listed(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n### A\n\n#### B\n"
        self.assertIn(b"- [A](#a)\n  - [B](#b)\n", toc.fix(text.encode(), (2, 4)))
        flat = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A\n\n### B\n"
        self.assertIn(b"\n- [A](#a)\n  - [B](#b)\n", toc.fix(flat.encode(), (1, 3)))
        only3 = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n### A\n\n### B\n"
        self.assertIn(b"\n- [A](#a)\n- [B](#b)\n", toc.fix(only3.encode(), (2, 3)))

    def converges(self, text: str, want: str) -> None:
        once = toc.fix(text.encode())
        self.assertEqual(want.encode(), once)
        self.assertEqual(once, toc.fix(once))
        self.assertEqual([], toc.check(once))

    def test_a_note_above_the_list_is_kept_and_the_list_replaced_in_place(self) -> None:
        head = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
        text = f"{head}Generated by hand.\n\n- [Old](#old)\n\n## A\n"
        self.converges(text, f"{head}Generated by hand.\n\n- [A](#a)\n\n## A\n")
        self.assertEqual(1, toc.fix(text.encode()).count(b"- ["))

    def test_a_comment_pair_around_the_list_is_kept(self) -> None:
        head = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
        pair = "<!-- markdownlint-disable MD033 -->\n\n{}\n\n<!-- markdownlint-enable MD033 -->\n"
        text = f"{head}{pair.format('- [Old](#old)')}\n## A\n"
        self.converges(text, f"{head}{pair.format('- [A](#a)')}\n## A\n")

    def test_a_second_list_of_anchors_is_stale_and_removed(self) -> None:
        head = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
        text = f"{head}- [A](#a)\n\nNote.\n\n- [Old](#old)\n\n## A\n"
        self.assertEqual(1, len(toc.check(text.encode())))
        self.converges(text, f"{head}- [A](#a)\n\nNote.\n\n## A\n")

    def test_an_indented_paragraph_after_a_missing_list_refuses_the_insert(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n    indented note\n\n## A\n"
        found = toc.check(text.encode())
        self.assertEqual([5], [f.line for f in found])
        self.assertIn("would join it", found[0].message)
        self.assertEqual(text.encode(), toc.fix(text.encode()))

    def test_a_hand_written_list_that_is_not_anchors_is_not_replaced(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- Intro\n\n## A\n"
        self.assertEqual(text.encode(), toc.fix(text.encode()))
        self.assertEqual([5], [f.line for f in toc.check(text.encode())])

    def test_a_multi_line_comment_is_no_marker_and_nothing_is_deleted(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n<!--\nomit from toc\n-->\n## A\n"
        once = toc.fix(text.encode())
        self.assertIn(b"<!--\nomit from toc\n-->\n## A\n", once)
        self.assertIn(b"- [A](#a)", once)
        inline = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A <!--\nomit from toc -->\n"
        self.assertEqual(["A <!--"], [h.raw for h in toc.headings(inline.split("\n"))][2:3])

    def test_file_without_toc_is_unchanged(self) -> None:
        self.assertEqual(b"# T\n\n## A\n", toc.fix(b"# T\n\n## A\n"))

    def test_missing_markers_are_added(self) -> None:
        text = "# T\n\n## Intro\n\n## Table of Contents\n\n## A\n"
        want = (
            f"# T {OMIT}\n\n## Intro {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A\n"
        )
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_legacy_spelling_is_respelled(self) -> None:
        text = f"# T <!-- omit in toc -->\n\n## Table of Contents {OMIT}\n"
        want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_marker_on_an_included_heading_is_removed(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A {OMIT}\n\n#### D {OMIT}\n"
        want = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A\n\n#### D {OMIT}\n"
        self.assertEqual(want.encode(), toc.fix(text.encode()))

    def test_h1_after_the_toc_keeps_its_marker_at_every_level_setting(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n# Late {OMIT}\n"
        self.assertEqual(text.encode(), toc.fix(text.encode(), (1, 3)))

    def fixed_once(self, text: str) -> bytes:
        once = toc.fix(text.encode())
        self.assertEqual([], toc.check(once))
        self.assertEqual(once, toc.fix(once))
        return once

    def test_a_shortcut_reference_link_heading_converges(self) -> None:
        text = (
            f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
            "## [1.0.0] - 2026-01-01\n\n## [Plain]\n\n[1.0.0]: https://x.invalid/a\n"
        )
        once = self.fixed_once(text).decode()
        self.assertIn("- [1.0.0 - 2026-01-01](#100---2026-01-01)\n", once)
        self.assertIn("- [\\[Plain\\]](#plain)\n", once)

    def test_a_collapsed_reference_link_heading_converges(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## [Doc][]\n\n[doc]: https://x.invalid/a\n"
        self.assertIn("- [Doc](#doc)\n", self.fixed_once(text).decode())

    def test_an_autolink_heading_converges(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## See <https://x.invalid/a>\n"
        self.assertIn(
            "- [See https://x.invalid/a](#see-httpsxinvalida)\n", self.fixed_once(text).decode()
        )

    def test_awkward_entry_text_converges_as_written(self) -> None:
        head = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n"
        cases = {
            "Contact <me@x.invalid>": "- [Contact me@x.invalid](#contact-mexinvalid)",
            "[Note]: x": "- [Note: x](#note-x)",
            "[a [b] c](https://x.invalid/u)": "- [a \\[b\\] c](#a-b-c)",
            "Use `[x](y)` here": "- [Use `[x](y)` here](#use-xy-here)",
            "Ranges [0, 1)": "- [Ranges \\[0, 1)](#ranges-0-1)",
            "Path C:\\": "- [Path C:\\\\](#path-c)",
            "Step 1] Setup": "- [Step 1\\] Setup](#step-1-setup)",
            "Escaped \\[x\\](y) &amp; more": "- [Escaped \\[x\\](y) \\& more](#escaped-xy--more)",
        }
        for heading, entry in cases.items():
            with self.subTest(heading=heading):
                text = f"{head}## {heading}\n\n[note]: https://x.invalid/n\n"
                self.assertIn(f"\n{entry}\n", self.fixed_once(text).decode())

    def test_a_setext_heading_reads_its_last_line_as_the_extension_does(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\nFoo <span\nclass=a>bar</span>\n---\n"
        self.assertIn("\n- [class=a\\>bar](#classabar)\n", self.fixed_once(text).decode())

    def test_a_first_entry_one_level_deeper_keeps_the_extensions_indent(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n### A\n\n### B\n\n## C\n"
        self.assertIn("\n  - [A](#a)\n  - [B](#b)\n- [C](#c)\n", self.fixed_once(text).decode())

    def test_an_ordered_list_of_anchors_is_replaced_in_place(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n1. [Old](#old)\n\n## A\n"
        once = self.fixed_once(text).decode()
        self.assertIn("\n- [A](#a)\n", once)
        self.assertNotIn("Old", once)

    def test_a_first_entry_deeper_than_a_later_one_stays_flush(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n#### Deep\n\n## Top\n"
        data = text.encode()
        once = toc.fix(data, (2, 4))
        self.assertEqual([], toc.check(once, (2, 4)))
        self.assertEqual(once, toc.fix(once, (2, 4)))
        self.assertIn("\n- [Deep](#deep)\n- [Top](#top)\n", once.decode())

    def test_a_legacy_marker_below_the_listed_levels_is_respelled(self) -> None:
        text = (
            f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n## A\n\n"
            "#### Deep <!-- omit in toc -->\n\n<!-- omit in toc -->\n##### Deeper\n"
        )
        once = self.fixed_once(text).decode()
        self.assertIn(f"#### Deep {OMIT}\n", once)
        self.assertIn(f"{OMIT}\n##### Deeper\n", once)
        self.assertNotIn("omit in toc", once)

    def test_a_list_is_recognized_by_the_shape_of_its_lines(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A [b]](#a)\n  - [c](#c)\n\n## A\n"
        self.assertEqual([(4, 6)], toc.parse(text.split("\n")).list_spans)

    def test_a_bom_is_ignored_by_the_shared_text_entry_point(self) -> None:
        text = "\ufeff# T\n\n## Table of Contents\n\n## A\n\n## A\n"
        plain = text.removeprefix("\ufeff")
        self.assertEqual(
            [f.message for f in toc.check_text(plain)], [f.message for f in toc.check_text(text)]
        )
        self.assertTrue(toc.check_text(text))

    def test_the_audit_path_agrees_on_a_bom_file(self) -> None:
        sys.path.insert(0, str(REPO / "spec"))
        try:
            import audit_markdown
        finally:
            sys.path.remove(str(REPO / "spec"))
        text = "\ufeff# T\n\n## Table of Contents\n\n## A\n\n## A\n"
        expected = [(f.line, f.message) for f in toc.check(text.encode())]
        self.assertEqual(expected, audit_markdown.toc_findings(text, toc.DEFAULT_LEVELS))

    def test_one_fix_converges_with_crlf_and_bom(self) -> None:
        text = "# T\n\n## Table of Contents\n\n- [x](#x)\n\n## A <!-- omit in toc -->\n\n## B <!-- omit from toc -->\n"
        data = toc.BOM + text.replace("\n", "\r\n").encode()
        once = toc.fix(data)
        self.assertEqual([], toc.check(once))
        self.assertEqual(once, toc.fix(once))
        self.assertTrue(once.startswith(toc.BOM))
        self.assertNotIn(b"\n", once.replace(b"\r\n", b""))


class TestHubFixedPoint(unittest.TestCase):
    def test_regenerating_each_hub_contents_list_changes_nothing(self) -> None:
        levels = toc.repo_levels(REPO)
        paths = [REPO / "README.md", *sorted((REPO / "docs").glob("*.md"))]
        carrying = [
            p
            for p in paths
            if toc.toc_index(toc.headings(toc.split(p.read_bytes())[0])) is not None
        ]
        self.assertGreaterEqual(len(carrying), 2)
        for path in carrying:
            with self.subTest(path=path.relative_to(REPO).as_posix()):
                data = path.read_bytes()
                self.assertEqual(data, toc.fix(data, levels))


class TestWorkspace(unittest.TestCase):
    JSONC = (
        '{\n  // note with "quotes"\n  "settings": {"markdown.extension.toc.levels": "2..4", '
        '"url": "https://example.invalid/a//b",},\n}\n'
    )

    def test_levels_read_through_comments_and_trailing_commas(self) -> None:
        self.assertEqual((2, 4), toc.levels_from_workspace(self.JSONC))

    def test_default_when_absent_or_unreadable(self) -> None:
        for text in (
            None,
            "{",
            '{"settings": {}}',
            '{"settings": {"markdown.extension.toc.levels": "x"}}',
        ):
            with self.subTest(text=text):
                self.assertEqual(toc.DEFAULT_LEVELS, toc.levels_from_workspace(text))


class TestWorkspaceFragments(unittest.TestCase):
    """The audit's workspace check, run against constructed workspace texts and the hub's own fragments."""

    audit: ModuleType
    md: ModuleType
    base: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        sys.path.insert(0, str(REPO / "spec"))
        try:
            import audit
            import audit_markdown
        finally:
            sys.path.remove(str(REPO / "spec"))
        cls.audit = audit
        cls.md = audit_markdown
        base = (audit_markdown.VSCODE_FRAGMENTS / "base.jsonc").read_text(encoding="utf-8")
        cls.base = json.loads(toc.strip_jsonc(base))

    def findings(self, doc: object, *selectors: str, raw: str | None = None) -> list[str]:
        text = raw if raw is not None else json.dumps(doc)
        found: list[str] = self.md.workspace_fragment_findings(
            text, set(selectors), self.audit.applies
        )
        return found

    def leaf_count(self) -> int:
        def leaves(value: object) -> int:
            return sum(leaves(v) for v in value.values()) if isinstance(value, dict) else 1

        return leaves(self.base["settings"]) + len(self.base["extensions"]["recommendations"])

    def base_doc(self) -> dict[str, Any]:
        doc: dict[str, Any] = json.loads(json.dumps(self.base))
        return doc

    def test_a_base_only_workspace_conforms(self) -> None:
        self.assertEqual([], self.findings(self.base_doc(), "docs"))

    def test_a_missing_base_setting_names_the_key_and_fragment(self) -> None:
        doc = self.base_doc()
        del doc["settings"]["git.alwaysSignOff"]
        self.assertEqual(
            ['settings["git.alwaysSignOff"] must be true (from base.jsonc)'], self.findings(doc)
        )

    def test_a_differing_value_is_a_finding(self) -> None:
        doc = self.base_doc()
        doc["settings"]["markdown.extension.toc.levels"] = "1..6"
        self.assertEqual(
            ['settings["markdown.extension.toc.levels"] must be "2..3" (from base.jsonc)'],
            self.findings(doc),
        )

    def test_a_missing_recommendation_is_case_insensitive_and_named(self) -> None:
        doc = self.base_doc()
        doc["extensions"]["recommendations"] = [
            r.upper() for r in doc["extensions"]["recommendations"] if "markdown-all" not in r
        ]
        self.assertEqual(
            ["extensions.recommendations must list yzhang.markdown-all-in-one (from base.jsonc)"],
            self.findings(doc),
        )

    def test_a_per_type_recommendation_is_owed_only_where_the_type_applies(self) -> None:
        doc = self.base_doc()
        self.assertEqual([], self.findings(doc, "docs", "hugo", "source-only"))
        for selector, fragment, key in (
            ("docker", "docker.jsonc", "ms-azuretools.vscode-docker"),
            ("csharp", "dotnet.jsonc", "ms-dotnettools.csdevkit"),
            ("python", "python.jsonc", "ms-python.python"),
        ):
            with self.subTest(selector=selector):
                got = self.findings(doc, selector)
                self.assertIn(f"extensions.recommendations must list {key} (from {fragment})", got)

    def test_a_nested_per_type_setting_is_a_subset_comparison(self) -> None:
        doc = self.base_doc()
        doc["settings"]["[python]"] = {"editor.formatOnSave": True}
        got = self.findings(doc, "python")
        self.assertIn(
            'settings["[python]"]["editor.defaultFormatter"] must be "charliermarsh.ruff" (from python.jsonc)',
            got,
        )
        self.assertFalse([g for g in got if "formatOnSave" in g])

    def test_a_number_is_not_a_boolean(self) -> None:
        doc = self.base_doc()
        doc["settings"]["git.alwaysSignOff"] = 1
        doc["settings"]["[markdown]"]["files.trimTrailingWhitespace"] = 0
        self.assertEqual(2, len(self.findings(doc)))

    def test_a_malformed_extensions_or_settings_block_is_a_finding_not_a_crash(self) -> None:
        for bad in (["x"], "x", None, 3):
            with self.subTest(bad=bad):
                doc = self.base_doc()
                doc["extensions"] = bad
                doc["settings"] = bad
                self.assertEqual(self.leaf_count(), len(self.findings(doc)))

    def test_repository_additions_are_allowed(self) -> None:
        doc = self.base_doc()
        doc["folders"] = [{"path": "."}]
        doc["settings"]["editor.rulers"] = [100]
        doc["settings"]["[markdown]"]["editor.wordWrap"] = "on"
        doc["extensions"]["recommendations"].append("acme.extra")
        self.assertEqual([], self.findings(doc))

    def test_a_nested_markdown_subset_requires_the_fragment_value(self) -> None:
        doc = self.base_doc()
        doc["settings"]["[markdown]"] = {"files.trimTrailingWhitespace": True}
        self.assertEqual(
            [
                'settings["[markdown]"]["files.trimTrailingWhitespace"] must be false (from base.jsonc)'
            ],
            self.findings(doc),
        )
        doc["settings"]["[markdown]"] = {}
        self.assertEqual(1, len(self.findings(doc)))

    def test_jsonc_comments_and_trailing_commas_read(self) -> None:
        raw = "// header\n" + json.dumps(self.base_doc(), indent=1).replace(
            '"git.alwaysSignOff": true', '"git.alwaysSignOff": true, // note'
        )
        self.assertEqual([], self.findings(None, raw=raw))
        self.assertEqual(1, len(self.findings(None, raw="{")))

    def test_the_fragment_table_maps_each_fragment_to_its_selector(self) -> None:
        self.assertEqual(
            {
                "base.jsonc": "*",
                "dotnet.jsonc": ["csharp"],
                "python.jsonc": ["python"],
                "docker.jsonc": ["docker"],
            },
            dict(self.md.WORKSPACE_FRAGMENTS),
        )
        fragments: tuple[tuple[str, str | list[str]], ...] = self.md.WORKSPACE_FRAGMENTS
        for name, _ in fragments:
            text: str = (self.md.VSCODE_FRAGMENTS / name).read_text(encoding="utf-8")
            self.assertIsInstance(self.md.fragment_requirements(text), tuple, name)

    def test_a_wholly_missing_block_reports_each_leaf(self) -> None:
        doc = self.base_doc()
        got = self.findings(doc, "python")
        self.assertIn(
            'settings["[python]"]["editor.formatOnSave"] must be true (from python.jsonc)', got
        )
        self.assertFalse([g for g in got if "must be {" in g])

    def test_fragments_come_from_the_injected_reader(self) -> None:
        seen: list[str] = []

        def reader(rel_path: str) -> str | None:
            seen.append(rel_path)
            return '{"settings": {"a": 1}}'

        got: list[str] = self.md.workspace_fragment_findings(
            "{}", {"python"}, self.audit.applies, reader
        )
        self.assertEqual('settings["a"] must be 1 (from base.jsonc)', got[0])
        self.assertEqual(
            ["catalog/snippets/vscode/base.jsonc", "catalog/snippets/vscode/python.jsonc"], seen
        )

    def run_for(
        self, texts: dict[str, str | None], sel: set[str], reader: Any
    ) -> list[tuple[str, str]]:
        run = unittest.mock.Mock(sel=sel, workspace_names=sorted(texts))
        run.read_text.side_effect = texts.get
        run.unread.return_value = ("DRIFT", "unread")
        found: list[tuple[str, str]] = self.md.workspace_fragment_run_findings(
            run, None, self.audit.applies, reader
        )
        return found

    def test_the_run_path_labels_findings_and_uses_its_reader_and_selectors(self) -> None:
        seen: list[str] = []

        def reader(rel_path: str) -> str | None:
            seen.append(rel_path)
            return '{"settings": {"a": 1}}'

        got = self.run_for({"X.code-workspace": "{}", "Y.code-workspace": None}, {"docs"}, reader)
        self.assertEqual(
            [
                ("LETTER", 'markdown: X.code-workspace: settings["a"] must be 1 (from base.jsonc)'),
                ("DRIFT", "unread"),
            ],
            got,
        )
        self.assertEqual({"catalog/snippets/vscode/base.jsonc"}, set(seen))

    def test_an_unreadable_fragment_is_a_hub_side_drift_not_a_workspace_letter(self) -> None:
        got = self.run_for({"X.code-workspace": "{}"}, {"docs"}, lambda rel_path: None)
        self.assertEqual(1, len(got))
        self.assertEqual("DRIFT", got[0][0])
        self.assertIn("base.jsonc", got[0][1])
        self.assertNotIn("X.code-workspace", got[0][1])

    def test_a_malformed_fragment_is_a_drift_per_fragment_not_a_crash(self) -> None:
        got = self.run_for({"X.code-workspace": "{}"}, {"python"}, lambda rel_path: "{{{ not json")
        self.assertEqual(2, len(got))
        self.assertTrue(all(g[0] == "DRIFT" for g in got))
        for name in ("base.jsonc", "python.jsonc"):
            self.assertEqual(1, sum(name in g[1] for g in got), name)

    def test_an_unreadable_fragment_keeps_earlier_findings_and_reports_once(self) -> None:
        def reader(rel_path: str) -> str | None:
            return None if rel_path.endswith("python.jsonc") else '{"settings": {"a": 1}}'

        got = self.run_for({"A.code-workspace": "{}", "B.code-workspace": "{}"}, {"python"}, reader)
        letters = [g for g in got if g[0] == "LETTER"]
        drifts = [g for g in got if g[0] == "DRIFT"]
        self.assertEqual(2, len(letters))
        self.assertEqual(1, len(drifts))
        self.assertIn("python.jsonc", drifts[0][1])

    def test_without_a_collecting_list_an_unreadable_fragment_raises(self) -> None:
        for text in (None, "{{{ not json"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "base.jsonc"):
                self.md.workspace_fragment_findings(
                    "{}", set(), self.audit.applies, lambda rel_path, t=text: t
                )

    def test_the_checkout_reader_returns_none_for_an_absent_file(self) -> None:
        self.assertIsNone(self.md.checkout_fragment("catalog/snippets/vscode/absent.jsonc"))
        collected: list[str] = []
        self.md.workspace_fragment_findings(
            "{}",
            set(),
            self.audit.applies,
            lambda rel_path: self.md.checkout_fragment(rel_path + ".absent"),
            collected,
        )
        self.assertEqual(["base.jsonc"], collected)

    def test_the_fragment_table_names_real_selectors_and_files(self) -> None:
        fragments: tuple[tuple[str, str | list[str]], ...] = self.md.WORKSPACE_FRAGMENTS
        names = {n for n, _ in fragments}
        directory: Path = self.md.VSCODE_FRAGMENTS
        on_disk: set[str] = {p.name for p in directory.glob("*.jsonc")}
        self.assertEqual(on_disk, names)
        types: dict[str, Any] = json.loads(
            (REPO / "spec" / "project-types.json").read_text(encoding="utf-8")
        )
        for name, applies_to in fragments:
            if applies_to != "*":
                self.assertTrue(set(applies_to) <= set(types["types"]), name)

    def test_a_repo_with_no_root_workspace_gets_the_workspace_letter(self) -> None:
        run = unittest.mock.Mock(
            sel={"docs"}, workspace_names=[], tree={"README.md", "src/a.code-workspace"}
        )
        got: list[tuple[str, str]] = self.md.workspace_fragment_run_findings(
            run, None, self.audit.applies, lambda p: "{}"
        )
        self.assertEqual([("LETTER", self.md.MISSING_WORKSPACE)], got)
        self.assertTrue(self.md.MISSING_WORKSPACE.startswith("workspace: "))

    def test_the_root_listing_counts_files_and_not_directories(self) -> None:
        listing = [
            {"name": "A.code-workspace", "type": "file"},
            {"name": "B.code-workspace", "type": "dir"},
            {"name": "C.md", "type": "file"},
        ]
        run = unittest.mock.Mock(spec=["slug", "ref"], slug="o/r", ref="main")
        self.assertEqual(
            ["A.code-workspace"], self.md.root_workspaces(run, lambda *a, **k: listing)
        )

    def test_an_unreadable_tree_emits_no_missing_workspace_letter(self) -> None:
        run = unittest.mock.Mock(sel={"docs"}, workspace_names=[], tree=None)
        self.assertEqual(
            [],
            self.md.workspace_fragment_run_findings(run, None, self.audit.applies, lambda p: "{}"),
        )

    def test_a_tree_holding_a_root_workspace_emits_no_letter_even_if_the_listing_missed_it(
        self,
    ) -> None:
        run = unittest.mock.Mock(sel={"docs"}, workspace_names=[], tree={"Example.code-workspace"})
        self.assertEqual(
            [],
            self.md.workspace_fragment_run_findings(run, None, self.audit.applies, lambda p: "{}"),
        )

    def test_the_hub_workspace_conforms_for_the_hub_types(self) -> None:
        registry: dict[str, Any] = json.loads(
            (REPO / "registry" / "repos.json").read_text(encoding="utf-8")
        )
        entry = next(e for e in registry["repos"] if e["name"] == "ProjectTemplate")
        sel: set[str] = self.audit.repo_selectors(entry)
        text = (REPO / "ProjectTemplate.code-workspace").read_text(encoding="utf-8")
        self.assertEqual([], self.md.workspace_fragment_findings(text, sel, self.audit.applies))


class TestCli(unittest.TestCase):
    def run_cli(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            timeout=60,
        )

    def repo(self, files: dict[str, bytes]) -> Path:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        for name, data in files.items():
            (root / name).write_bytes(data)
        subprocess.run(["git", "add", "--", *files], cwd=root, check=True)
        return root

    def test_check_lists_findings_and_fix_converges(self) -> None:
        root = self.repo({"README.md": DOC.encode(), "docs.md": b"# Plain\n"})
        checked = self.run_cli(root, "--check")
        self.assertEqual(1, checked.returncode)
        self.assertEqual(
            "README.md:3: Stale TOC, run scripts/toc_lint.py --fix FILE, downstream via hub_fetch_run.py\n",
            checked.stdout,
        )
        fixed = self.run_cli(root, "--fix")
        self.assertEqual((0, ""), (fixed.returncode, fixed.stdout))
        self.assertEqual(FIXED.encode(), (root / "README.md").read_bytes())

    def test_an_untracked_root_readme_is_still_read(self) -> None:
        root = self.repo({"other.md": b"# O\n"})
        (root / "README.md").write_bytes(b"# T\n")
        done = self.run_cli(root)
        self.assertEqual(1, done.returncode)
        self.assertIn("carries no Table of Contents", done.stdout)

    def test_a_run_from_a_subdirectory_reads_every_tracked_file(self) -> None:
        stale = b"# T\n\n## Table of Contents\n\n- [x](#x)\n\n## A\n"
        root = self.repo({"README.md": stale})
        (root / "docs").mkdir()
        done = self.run_cli(root / "docs")
        self.assertEqual(1, done.returncode)
        self.assertIn("README.md:3:", done.stdout)

    def test_a_failed_listing_is_exit_two_naming_the_failure(self) -> None:
        toc_lint = load_toc_lint()
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        failure = subprocess.CompletedProcess([], 128, b"", b"boom")
        stderr = io.StringIO()
        with (
            unittest.mock.patch.object(toc_lint, "toplevel", return_value=root),
            unittest.mock.patch.object(toc_lint, "run_child", return_value=failure),
            contextlib.redirect_stderr(stderr),
        ):
            status: int = toc_lint.main([])
        self.assertEqual(2, status)
        self.assertIn("boom", stderr.getvalue())

    @unittest.skipIf(sys.platform == "win32", "chmod sets only the read-only bit there")
    def test_fix_keeps_the_mode_and_leaves_no_temporary_file(self) -> None:
        root = self.repo({"README.md": b"# T\n\n## Table of Contents\n\n- [x](#x)\n\n## A\n"})
        (root / "README.md").chmod(0o640)
        self.assertEqual(0, self.run_cli(root, "--fix").returncode)
        self.assertEqual(0o640, (root / "README.md").stat().st_mode & 0o777)
        self.assertEqual(["README.md"], sorted(p.name for p in root.iterdir() if p.is_file()))

    @requires_symlink
    def test_fix_writes_through_a_symlink_and_keeps_the_link(self) -> None:
        root = self.repo({"real.md": b"# T\n\n## Table of Contents\n\n- [x](#x)\n\n## A\n"})
        (root / "README.md").symlink_to("real.md")
        subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
        self.assertEqual(0, self.run_cli(root, "--fix").returncode)
        self.assertTrue((root / "README.md").is_symlink())
        self.assertIn(b"- [A](#a)", (root / "real.md").read_bytes())

    @requires_symlink
    def test_a_symlinked_root_readme_without_a_toc_is_still_a_finding(self) -> None:
        root = self.repo({"real.md": b"# T\n"})
        (root / "README.md").symlink_to("real.md")
        subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
        done = self.run_cli(root)
        self.assertEqual(1, done.returncode)
        self.assertIn("carries no Table of Contents", done.stdout)

    @requires_symlink
    def test_an_explicit_path_through_a_symlinked_directory_still_requires_the_root_readme(
        self,
    ) -> None:
        root = self.repo({"README.md": b"# T\n"})
        link = root.parent / f"{root.name}-link"
        link.symlink_to(root, target_is_directory=True)
        self.addCleanup(link.unlink)
        done = self.run_cli(root, str(link / "README.md"))
        self.assertEqual(1, done.returncode)
        self.assertIn("carries no Table of Contents", done.stdout)

    def test_nothing_installed_is_exit_two(self) -> None:
        toc_lint = load_toc_lint()
        stderr = io.StringIO()
        with (
            unittest.mock.patch.object(toc_lint.importlib.util, "find_spec", return_value=None),
            unittest.mock.patch.object(toc_lint.shutil, "which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            status: int = toc_lint.main([])
        self.assertEqual(2, status)
        self.assertIn("nothing ran", stderr.getvalue())

    def test_a_relative_explicit_path_prints_relative(self) -> None:
        root = self.repo({"README.md": DOC.encode()})
        done = self.run_cli(root, "README.md")
        self.assertEqual(1, done.returncode)
        self.assertTrue(done.stdout.startswith("README.md:3:"), done.stdout)

    def test_a_write_failure_is_exit_two_and_the_run_continues(self) -> None:
        toc_lint = load_toc_lint()
        stale = b"# T\n\n## Table of Contents\n\n- [x](#x)\n\n## A\n"
        root = self.repo({"README.md": stale, "b.md": stale})
        stderr = io.StringIO()
        with (
            contextlib.chdir(root),
            unittest.mock.patch.object(toc_lint, "toplevel", return_value=root.resolve()),
            unittest.mock.patch.object(toc_lint, "write_atomic", side_effect=OSError("disk full")),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            status: int = toc_lint.main(["--fix"])
        self.assertEqual(2, status)
        self.assertEqual(2, stderr.getvalue().count("cannot write: disk full"))

    def test_an_interrupted_write_leaves_the_file_and_no_temporary(self) -> None:
        toc_lint = load_toc_lint()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = root / "a.md"
        target.write_bytes(b"old")
        with (
            unittest.mock.patch.object(toc_lint.os, "replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            toc_lint.write_atomic(target, b"new")
        self.assertEqual(b"old", target.read_bytes())
        self.assertEqual(["a.md"], sorted(p.name for p in root.iterdir()))

    def test_root_readme_without_toc_is_a_finding(self) -> None:
        root = self.repo({"README.md": b"# T\n"})
        done = self.run_cli(root)
        self.assertEqual(1, done.returncode)
        self.assertIn(
            "README.md:1: README.md carries no Table of Contents heading, add one, then run scripts/toc_lint.py --fix, downstream via hub_fetch_run.py",
            done.stdout,
        )

    def test_workspace_levels_apply(self) -> None:
        ws = b'{"settings": {"markdown.extension.toc.levels": "2..4"}}'
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n\n- [A](#a)\n\n## A\n\n#### D\n"
        root = self.repo({"README.md": text.encode(), "x.code-workspace": ws})
        self.assertEqual(1, self.run_cli(root, "--check").returncode)
        self.assertEqual(0, self.run_cli(root, "--fix").returncode)
        self.assertIn(b"    - [D](#d)", (root / "README.md").read_bytes())

    def test_a_non_ascii_file_name_is_read(self) -> None:
        name = "r\u00e9sum\u00e9.md"
        root = self.repo({"README.md": FIXED.encode(), name: DOC.encode()})
        done = self.run_cli(root, "--check")
        self.assertEqual(1, done.returncode)
        self.assertEqual(
            f"{name}:3: Stale TOC, run scripts/toc_lint.py --fix FILE, downstream via hub_fetch_run.py\n",
            done.stdout,
        )

    def test_unknown_argument_is_refused(self) -> None:
        done = self.run_cli(REPO, "--bogus")
        self.assertEqual(2, done.returncode)
        self.assertIn("--bogus", done.stderr)

    def test_help_exits_zero(self) -> None:
        done = self.run_cli(REPO, "--help")
        self.assertEqual(0, done.returncode)
        self.assertTrue(done.stdout.startswith("usage: toc_lint.py"))


HELD_GIT = '#!/bin/sh\n: > "$GIT_READY"\nexec sleep 60\n'


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
@unittest.skipIf(
    signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
    "the script keeps a SIGINT it inherits as ignored, as a background job's is",
)
class TestInterrupt(unittest.TestCase):
    """A signal mid-run prints one line and ends the script by the signal.

    The script runs under this interpreter directly, since `uv run` would exit with a status
    rather than die by the signal. The `git` it starts is `HELD_GIT`, a stub ahead of the real one
    on PATH. The stub marks itself started and then holds the run open, so the signal lands mid-call.
    The script leads a process group of its own, so the harness can read whether that `git`
    outlived it.
    """

    def interrupted(
        self, sigs: tuple[signal.Signals, ...], dead_stderr: bool = False
    ) -> tuple[subprocess.Popen[str], str]:
        """Signal the run once the stub `git` blocks, returning the finished process and its stderr.

        With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C
        ends `tee` too. The interrupt line then meets a dead pipe, so the returned text is empty.
        """
        bin_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git = bin_dir / "git"
        git.write_text(HELD_GIT, encoding="utf-8")
        git.chmod(0o755)
        ready = bin_dir / "started"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "GIT_READY": str(ready),
            "PYTHONIOENCODING": "utf-8",
        }
        reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
        try:
            script = subprocess.Popen(
                [sys.executable, str(SCRIPT), "--check"],
                cwd=bin_dir,
                stdout=subprocess.PIPE,
                stderr=writer,
                text=True,
                encoding="utf-8",
                env=env,
                start_new_session=True,
            )
        finally:
            if dead_stderr:
                os.close(writer)
        try:
            wait_until_started(script, ready)
            if dead_stderr:
                os.close(reader)
                reader = -1
            for each in sigs:
                script.send_signal(each)
            _, stderr = script.communicate(timeout=60)
        finally:
            if reader != -1:
                os.close(reader)
            end_group(script)
        assert_group_ended(script.pid)
        return script, stderr or ""

    def test_a_signal_mid_run_ends_the_script_by_it(self) -> None:
        """A SIGTERM straight after a SIGINT is the one `uv run` forwards, and the SIGINT decides."""
        for sigs in ((signal.SIGINT,), (signal.SIGTERM,), (signal.SIGINT, signal.SIGTERM)):
            sig = sigs[0]
            with self.subTest(signals=[s.name for s in sigs]):
                script, stderr = self.interrupted(sigs)
                self.assertEqual(-sig, script.returncode, stderr)
                self.assertEqual(f"toc_lint.py: interrupted by {sig.name}.\n", stderr)

    def test_a_dead_stderr_pipe_still_ends_the_script_by_the_signal(self) -> None:
        """`toc_lint.py 2>&1 | tee` ends `tee` with the script, so the interrupt line meets a dead pipe.

        The write was once unsuppressed, so it raised before the signal was re-sent and the script
        exited 120 rather than dying by the signal.
        """
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                script, _ = self.interrupted((sig,), dead_stderr=True)
                self.assertEqual(-sig, script.returncode)


class TestASignalAsAChildStartsStillStopsIt(unittest.TestCase):
    """A signal landing while `Popen` starts a child is held until it is bound, so the stop reaches it.

    The stand-in `Popen` takes the signal once it has a child to return. Raised there, the signal
    would unwind with no child bound, and the git or `uv run` it started would run on. Each
    signal goes through the handler installed at that moment, so the stop's hold takes it there.
    """

    def setUp(self) -> None:
        self.module = load_toc_lint()
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, self.module.on_signal)
        self.module.received.clear()
        self.addCleanup(self.module.received.clear)

    def interrupted(self, call: Callable[[], object]) -> FakeChild:
        """Run `call` with a SIGTERM landing inside `Popen`, returning the child it was handed."""
        self.module.received.clear()
        child = FakeChild()

        def start(*_args: object, **_kwargs: object) -> FakeChild:
            deliver(signal.SIGTERM)
            return child

        with (
            unittest.mock.patch.object(self.module.subprocess, "Popen", side_effect=start),
            unittest.mock.patch.object(self.module.shutil, "which", return_value="uv"),
            self.assertRaises(KeyboardInterrupt),
        ):
            call()
        return child

    def test_each_child_is_stopped_and_then_the_signal_raised(self) -> None:
        calls: dict[str, Callable[[], object]] = {
            "git_fields": lambda: self.module.git_fields("ls-files"),
            "toplevel": self.module.toplevel,
            "rerun_under_uv": lambda: self.module.rerun_under_uv(["--check"]),
        }
        for name, call in calls.items():
            with self.subTest(site=name):
                child = self.interrupted(call)
                self.assertEqual(["terminate", "timed-wait", "kill", "reap", "close"], child.calls)
                self.assertEqual([signal.SIGTERM], self.module.received)
                self.assertEqual([], self.module.held)

    def test_a_first_signal_as_the_stop_wait_expires_still_kills_and_reaps_the_child(self) -> None:
        """The run failed with the child still running, and the first signal lands at the kill.

        Raised there, the signal would skip the kill, and the child would run on after the script.
        Held, it replaces the failure once the child is reaped.
        """
        child = FakeChild(signal_at="kill-check", communicate=OSError("read failed"))
        with (
            unittest.mock.patch.object(self.module.subprocess, "Popen", return_value=child),
            self.assertRaises(KeyboardInterrupt) as caught,
        ):
            self.module.toplevel()
        self.assertIsInstance(caught.exception.__context__, OSError)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGINT], self.module.received)

    def test_a_first_signal_as_the_first_stop_starts_leaves_the_second_call_to_stop(self) -> None:
        """Raised before the first stop's hold, the signal leaves the second call to stop the child whole.

        Deleting that second call leaves the child running, which this case fails on.
        """
        child = FakeChild(communicate=OSError("read failed"))
        with (
            unittest.mock.patch.object(self.module.subprocess, "Popen", return_value=child),
            signal_as_called(self.module.stop.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.module.toplevel()
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], self.module.received)

    def test_a_signal_held_by_a_failed_start_is_still_raised(self) -> None:
        def start(*_args: object, **_kwargs: object) -> None:
            deliver(signal.SIGTERM)
            raise FileNotFoundError("git")

        with (
            unittest.mock.patch.object(self.module.subprocess, "Popen", side_effect=start),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.module.toplevel()
        self.assertEqual([signal.SIGTERM], self.module.received)
        self.assertEqual([], self.module.held)


class InterruptExitTests(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `run` installs its handler for both signals."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        self.module = load_toc_lint()
        self.module.received.clear()
        self.addCleanup(self.module.received.clear)

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return unittest.mock.patch.object(sys, "platform", "win32" if on else "linux")


class TestOneEntryPoint(unittest.TestCase):
    def test_gate_and_cli_agree_when_the_toc_heading_is_last(self) -> None:
        text = f"# T {OMIT}\n\n## Table of Contents {OMIT}\n"
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "DOC.md"
        path.write_text(text, encoding="utf-8")
        self.assertEqual([], GATE.check_file(path, {"toc"}, root))
        self.assertEqual([], toc.check(text.encode()))


class TestGateWithoutTheSibling(unittest.TestCase):
    """A downstream copy of the gate fetched beside its data file alone."""

    def run_gate(self, *args: str, text: str = "A line.\n") -> subprocess.CompletedProcess[str]:
        gate_dir = REPO / ".github" / "actions" / "prose-gate"
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("prose_lint.py", "prose-gate.json"):
            shutil.copy(gate_dir / name, tmp / name)
        (tmp / "doc.md").write_text(text, encoding="utf-8")
        return subprocess.run(
            [
                "uv",
                "run",
                "--no-project",
                "--script",
                str(tmp / "prose_lint.py"),
                *args,
                str(tmp / "doc.md"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
            timeout=120,
        )

    def test_a_toc_entry_is_read_as_before(self) -> None:
        text = (
            "# T <!-- omit from toc -->\n\n## Table of Contents\n\n"
            "- [A - b](#a---b)\n\n## A - b\n\nText.\n"
        )
        done = self.run_gate("--check", "dash", text=text)
        self.assertEqual(1, done.returncode, done.stderr)
        self.assertEqual(2, done.stdout.count("dash"), done.stdout)

    def test_a_run_holding_the_toc_rule_refuses_naming_the_file(self) -> None:
        """The default rules hold `toc`, so a run naming no rule refuses too."""
        for args in ((), ("--check", "toc")):
            with self.subTest(args=args):
                done = self.run_gate(*args)
                self.assertEqual(2, done.returncode, done.stderr)
                self.assertIn("markdown_toc.py", done.stderr)


class TestHubReadme(unittest.TestCase):
    def test_hub_readme_is_a_fixed_point(self) -> None:
        data = (REPO / "README.md").read_bytes()
        self.assertEqual([], toc.check(data, toc.repo_levels(REPO), require=True))
        self.assertEqual(data, toc.fix(data, toc.repo_levels(REPO)))


class TestMissingTocReportedOnce(unittest.TestCase):
    def test_a_readme_without_a_toc_yields_one_finding_across_the_audit(self) -> None:
        audit_markdown = load_from("spec", "audit_markdown")
        text = "# T\n\n## Overview\n\n## Usage\n"
        run = types.SimpleNamespace(
            tree={"README.md"},
            docs={"README.md": text},
            spec={"files": {}},
            workspace_names=[],
            read_text=lambda _path: text,
        )
        model: dict[str, Any] = json.loads(
            (REPO / "spec" / "readme-sections.json").read_text(encoding="utf-8")
        )
        toc_owned: list[tuple[str, str]] = audit_markdown.markdown_toc_findings(
            run, lambda *_a, **_k: []
        )
        section_owned: list[tuple[str, str]] = audit_markdown.readme_section_findings(
            text, model, set(), True
        )
        missing = [
            message for _, message in [*toc_owned, *section_owned] if "Table of Contents" in message
        ]
        self.assertEqual([], toc_owned)
        self.assertEqual(1, len(missing), missing)


class TestHubOwnedTreesSkipped(unittest.TestCase):
    """The audit's TOC check passes over each tree the manifest says the hub owns."""

    def audited(self, paths: set[str], files: dict[str, Any]) -> tuple[list[str], set[str]]:
        """The paths read and the paths reported, each file holding the stale `DOC`."""
        read: list[str] = []

        def read_text(path: str) -> str:
            read.append(path)
            return DOC

        run = types.SimpleNamespace(
            tree=paths, docs={}, spec={"files": files}, workspace_names=[], read_text=read_text
        )
        found: list[tuple[str, str]] = load_from("spec", "audit_markdown").markdown_toc_findings(
            run, lambda *_a, **_k: []
        )
        return read, {message.split(":")[1].strip() for _, message in found}

    def test_a_file_under_a_declared_target_is_neither_read_nor_reported(self) -> None:
        trees = [
            {"target": "vendor/one", "include": ["**/*"]},
            {"target": "vendor/two/", "include": ["**/*"]},
        ]
        kept = ["docs/guide.md", "nested/vendor/one/a.md", "vendor/one-extra/a.md", "vendor/one.md"]
        skipped = ["vendor/one/a.md", "vendor/one/deep/b.md", "vendor/two/a.md"]
        read, reported = self.audited({*kept, *skipped}, {"trees": trees})
        self.assertEqual(kept, read)
        self.assertEqual(set(kept), reported)

    def test_a_file_a_narrower_include_leaves_out_is_still_read(self) -> None:
        trees = [{"target": "vendor/one", "include": ["SKILL.md"]}]
        read, reported = self.audited(
            {"vendor/one/SKILL.md", "vendor/one/notes.md"}, {"trees": trees}
        )
        self.assertEqual(["vendor/one/notes.md"], read)
        self.assertEqual({"vendor/one/notes.md"}, reported)

    def test_the_hub_manifest_skips_the_carried_skills(self) -> None:
        files: dict[str, Any] = json.loads(
            (REPO / "spec" / "files.json").read_text(encoding="utf-8")
        )
        kept = [".github/skills-extra/a.md", "docs/guide.md", "vendor/docs/a.md"]
        read, reported = self.audited({*kept, ".github/skills/x/SKILL.md"}, files)
        self.assertEqual(kept, read)
        self.assertEqual(set(kept), reported)


if __name__ == "__main__":
    unittest.main()
