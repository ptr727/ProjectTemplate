#!/usr/bin/env python3
"""Exercise spec/fidelity_text.py's heading, code-block, region, and link reading on constructed documents."""

from __future__ import annotations

import sys
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401
from markdown_it import MarkdownIt
from markdown_it.common.utils import unescapeAll

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
import fidelity_text


class HeadingCase(unittest.TestCase):
    def test_a_heading_inside_a_code_block_is_content(self) -> None:
        text = "## One\n\n```md\n## Fenced\n```\n\n    ## Indented\n\n   ## Two ##\n"
        self.assertEqual(
            [(h.line, h.level, h.text) for h in fidelity_text.headings(text)],
            [(0, 2, "One"), (8, 2, "Two")],
        )

    def test_a_quoted_or_listed_heading_opens_no_region(self) -> None:
        text = "## Keep\n\n> ## Quoted\n\n- item\n\n  ## Listed\n\n## Drop\n\nreal\n"
        self.assertEqual([h.text for h in fidelity_text.headings(text)], ["Keep", "Drop"])
        self.assertEqual(fidelity_text.section_span(text, "Drop"), (8, None))

    def test_a_setext_heading_opens_no_region(self) -> None:
        self.assertEqual(fidelity_text.headings("Title\n-----\n\n## One\n"), [(3, 2, "One")])


class CodeBlockCase(unittest.TestCase):
    def test_a_closed_fence_reads_closed_at_any_depth(self) -> None:
        for text in (
            "```\na\n```\n",
            "```\na\n```",
            "> ```\n> a\n> ```\n",
            "- item\n\n  ~~~\n  a\n  ~~~\n",
        ):
            with self.subTest(text=text):
                self.assertEqual([b.closed for b in fidelity_text.code_blocks(text)], [True])

    def test_a_fence_with_no_closing_line_reads_open(self) -> None:
        for text in (
            "```\na\n",
            "```\na",
            "```\n",
            "```",
            "```\na\n\n\n",
            "> ```\n> a\n\nafter\n",
            "> ```\n> a",
        ):
            with self.subTest(text=text):
                self.assertEqual([b.closed for b in fidelity_text.code_blocks(text)], [False])

    def test_code_lines_cover_fenced_and_indented_blocks(self) -> None:
        text = "text\n\n```\na\n```\n\n    code\n\nmore\n"
        self.assertEqual(fidelity_text.code_lines(text), frozenset({2, 3, 4, 6}))
        self.assertEqual(fidelity_text.code_lines(text, fenced_only=True), frozenset({2, 3, 4}))


class SectionCase(unittest.TestCase):
    def test_section_key_strips_then_lowercases(self) -> None:
        self.assertEqual(fidelity_text.section_key("  Mixed CASE \t"), "mixed case")
        self.assertEqual(
            fidelity_text.section_key("Mixed case"), fidelity_text.section_key("MIXED CASE")
        )

    def test_the_last_region_runs_to_the_end(self) -> None:
        text = "intro\n\n## Alpha\n\na\n\n## Beta\n\nb\n"
        self.assertEqual(fidelity_text.section_span(text, "alpha"), (2, 6))
        self.assertEqual(fidelity_text.section_span(text, "Beta"), (6, None))
        self.assertIsNone(fidelity_text.section_span(text, "Gamma"))

    def test_heading_slug_follows_the_github_anchor_shape(self) -> None:
        self.assertEqual(fidelity_text.heading_slug("Line Endings"), "line-endings")
        self.assertEqual(
            fidelity_text.heading_slug("D3 - Versioning and Classification"),
            "d3---versioning-and-classification",
        )
        self.assertEqual(fidelity_text.heading_slug("Why `uv`? (Notes)"), "why-uv-notes")

    def test_extract_anchored_ends_at_a_heading_of_its_level_or_above(self) -> None:
        text = "## A\n\n### Line Endings\n\nlf\n\n#### Detail\n\nd\n\n### Next\n\nn\n\n## B\n"
        self.assertEqual(
            fidelity_text.extract_anchored(text, "line-endings"),
            "### Line Endings\n\nlf\n\n#### Detail\n\nd\n",
        )
        region = fidelity_text.extract_anchored(text, "a")
        assert region is not None
        self.assertTrue(region.endswith("### Next\n\nn\n"))
        self.assertEqual(fidelity_text.extract_anchored(text, "b"), "## B\n")
        self.assertIsNone(fidelity_text.extract_anchored(text, "gone"))

    def test_heading_regions_returns_every_match_under_the_given_key(self) -> None:
        text = "## Dup\n\n### Sub\n\n# Title\n\n### dup\n\nx\n\n## Tail\n"
        found = fidelity_text.heading_regions(text, fidelity_text.section_key, "dup")
        self.assertEqual([(h.line, h.level, end) for h, end in found], [(0, 2, 4), (6, 3, 10)])
        self.assertEqual(
            [(h.line, end) for h, end in fidelity_text.heading_regions(text, str, "Tail")],
            [(10, None)],
        )
        self.assertEqual(fidelity_text.heading_regions(text, fidelity_text.heading_slug, "x"), [])

    def test_extract_anchored_takes_the_first_of_two_matches(self) -> None:
        text = "## Same\n\none\n\n## Same\n\ntwo\n"
        self.assertEqual(fidelity_text.extract_anchored(text, "same"), "## Same\n\none\n")

    def test_strip_sections_keeps_an_identical_passage_elsewhere(self) -> None:
        text = "## Keep\n\nsame\n\n## Drop\n\nsame\n"
        self.assertEqual(fidelity_text.strip_sections(text, ["drop"]), "## Keep\n\nsame\n")


class LinkCase(unittest.TestCase):
    def test_the_first_of_definitions_folding_together_wins(self) -> None:
        text = (
            "[docs]: https://example.com/a\n"
            "[docs]: https://example.com/b\n"
            "[Docs]: https://example.com/c\n"
        )
        self.assertEqual(
            fidelity_text.link_definitions(text),
            [fidelity_text.LinkDefinition("docs", "https://example.com/a", 0, 1)],
        )
        self.assertEqual(fidelity_text.reference_key("Docs"), fidelity_text.reference_key("docs"))

    def test_a_definition_is_read_only_where_the_parser_reads_one(self) -> None:
        text = (
            "Para text\n[para]: p.md\n\n```md\n[fenced]: f.md\n```\n\n"
            "[spaced]: <a b.md>\n[split]:\n  s.md\n\n> [quoted]: q.md\n"
        )
        self.assertEqual(
            [(d.label, d.url, d.line) for d in fidelity_text.link_definitions(text)],
            [("spaced", "a b.md", 7), ("split", "s.md", 8), ("quoted", "q.md", 11)],
        )

    def test_a_definition_ends_where_the_parser_ends_it(self) -> None:
        text = "[titled]: t.md\n  'Title'\n[bare]: b.md\nProse after it.\n"
        self.assertEqual(
            [(d.label, d.line, d.end) for d in fidelity_text.link_definitions(text)],
            [("titled", 0, 2), ("bare", 2, 3)],
        )

    def test_an_escape_in_a_label_or_an_angle_destination_is_read_through(self) -> None:
        text = "[a\\\\]: one.md\n\n[b]: <https://example.test/a\\>b>\n\n[c\\\nd]: two.md\n"
        self.assertEqual(
            [(d.label, d.url) for d in fidelity_text.link_definitions(text)],
            [("a\\\\", "one.md"), ("b", "https://example.test/a\\>b"), ("c\\\nd", "two.md")],
        )

    def test_an_empty_or_wrapped_definition_is_read_as_written(self) -> None:
        text = "[empty]: <>\n\n> [two\n> lines]: t.md\n"
        found = fidelity_text.link_definitions(text)
        self.assertEqual([(d.label, d.url) for d in found], [("empty", ""), ("two\nlines", "t.md")])
        self.assertEqual(fidelity_text.reference_key(found[1].label), "TWO LINES")

    def test_a_destination_ends_where_the_parser_ends_it(self) -> None:
        """Each is read as written, and names the target the parser links to."""
        for written, url in (
            ("x\u00a0y", "x\u00a0y"),
            ("x\\\ty", "x\\\ty"),
            ("x\\\ny", "x\\"),
            ("x\\)y 'title'", "x\\)y"),
            ("<x\u00a0\\> y>", "x\u00a0\\> y"),
            ("\u00a0https://example.test/docs", "\u00a0https://example.test/docs"),
            ("\u3000x '[b]: c'", "\u3000x"),
        ):
            text = f"[a]: {written}\n"
            with self.subTest(text):
                self.assertEqual([d.url for d in fidelity_text.link_definitions(text)], [url])
                env: dict[str, Any] = {}
                parser = MarkdownIt("commonmark")
                parser.parse(text, env)
                self.assertEqual(
                    parser.normalizeLink(unescapeAll(url)), env["references"]["A"]["href"]
                )

    def test_a_destination_that_cannot_be_read_raises_naming_its_line(self) -> None:
        """No document reaches this, so the parser's reader is made to refuse one it took."""
        refused = unittest.mock.Mock(return_value=unittest.mock.Mock(ok=False))
        with (
            unittest.mock.patch.object(fidelity_text, "parseLinkDestination", refused),
            self.assertRaises(ValueError) as caught,
        ):
            fidelity_text.link_definitions("# T\n\n[docs]: d.md\n")
        for part in ("'docs'", "line 3"):
            self.assertIn(part, str(caught.exception))

    def test_a_quote_marker_is_told_apart_from_a_destination(self) -> None:
        text = (
            "[a]: >x\n\n> [b]:\n> y\n\n[c]:\n    >\n\n[d]:\n    >x\n\n"
            "[e]:\n    > 'title'\n\n> [f]:\n> \u00a0y\n\n> [g]:\n>     >x\n"
        )
        self.assertEqual(
            [(d.label, d.url) for d in fidelity_text.link_definitions(text)],
            [
                ("a", ">x"),
                ("b", "y"),
                ("c", ">"),
                ("d", ">x"),
                ("e", ">"),
                ("f", "\u00a0y"),
                ("g", ">x"),
            ],
        )

    def test_a_duplicate_definition_is_still_a_target(self) -> None:
        text = "[notes]: ./ok.md\n[Notes]: ./hub-only.md\n"
        self.assertEqual(fidelity_text.link_targets(text), ["./ok.md", "./hub-only.md"])

    def test_a_link_and_its_definition_read_as_one_target(self) -> None:
        text = "Read [n][n].\n\n[n]: ./docs/a%20b.md\n"
        self.assertEqual(fidelity_text.link_targets(text), ["./docs/a b.md"])

    def test_link_targets_read_every_link_form_and_skip_code(self) -> None:
        text = (
            "See [r][ref], [u](../\u00fc.md), <https://auto.example>, `[c](code.md)`, ![i](i.png).\n\n"
            "    [indented](no.md)\n\n```md\n[fenced](no.md)\n[f]: no.md\n```\n\n"
            "[ref]: ../x.md\n[unused]: other.md\n"
        )
        self.assertEqual(
            fidelity_text.link_targets(text),
            ["../x.md", "../\u00fc.md", "https://auto.example", "i.png", "other.md"],
        )


if __name__ == "__main__":
    unittest.main()
