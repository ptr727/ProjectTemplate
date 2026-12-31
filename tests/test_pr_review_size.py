#!/usr/bin/env python3
"""Hold the review gate, its readers, and the cleanup script under their size ceilings."""

from __future__ import annotations

import unittest
from pathlib import Path

import no_live_gh  # noqa: F401

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CEILINGS = {
    "pr_review.py": 2200,
    "pr_review_checks.py": 450,
    "pr_review_check_lines.py": 200,
    "pr_review_rounds.py": 700,
    "pr_review_digest.py": 350,
    "pr_review_copilot.py": 1500,
    "pr_cleanup.py": 1200,
    "pr_cleanup_rest.py": 100,
    "pr_cleanup_tree.py": 100,
    "pr_cleanup_holders.py": 100,
    "pr_cleanup_modules.py": 200,
    "pr_cleanup_reach.py": 200,
    "pr_cleanup_clear.py": 100,
    "pr_merge.py": 250,
    "pr_merge_promotions.py": 100,
    "pr_merge_send.py": 100,
    "pr_review_answers.py": 450,
    "pr_review_routes.py": 100,
    "pr_review_side.py": 350,
    "pr_review_policy.py": 350,
    "pr_review_payload.py": 100,
    "pr_review_bot.py": 100,
    "pr_review_promotion.py": 250,
    "pr_review_closing.py": 250,
    "pr_review_range.py": 100,
    "pr_review_settle.py": 100,
    "pr_review_hold.py": 200,
    "pr_review_summary.py": 100,
    "pr_review_title.py": 200,
    "pr_review_base.py": 100,
    "pr_review_findings.py": 100,
    "pr_review_references.py": 100,
    "pr_review_notes.py": 100,
    "pr_review_tables.py": 100,
    "pr_review_resolved.py": 100,
    "pr_review_excerpt.py": 150,
}


class ReviewSizeCase(unittest.TestCase):
    """A reviewer's new spelling is a vocabulary edit, so none of these grows by one more branch.

    A ceiling reached is a prompt to redesign the file along its boundaries, never to raise it.
    """

    def test_each_script_stays_under_its_ceiling(self) -> None:
        for name, ceiling in CEILINGS.items():
            with self.subTest(name=name):
                lines = len((SCRIPTS / name).read_text(encoding="utf-8").splitlines())
                self.assertLess(lines, ceiling, f"{name} has {lines} lines")


if __name__ == "__main__":
    unittest.main()
