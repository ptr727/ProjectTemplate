#!/usr/bin/env python3
"""Hold each audit module CEILINGS names under its size ceiling."""

from __future__ import annotations

import unittest
from pathlib import Path

import no_live_gh  # noqa: F401

SPEC = Path(__file__).resolve().parents[1] / "spec"
CEILINGS = {
    "audit.py": 3000,
    "audit_markdown.py": 1000,
    "audit_pins.py": 500,
    "audit_pyconfig.py": 500,
    "audit_contract.py": 200,
    "audit_dependabot.py": 200,
    "audit_environments.py": 200,
    "audit_python_lines.py": 200,
    "audit_release_trigger.py": 200,
    "audit_floor.py": 200,
    "audit_paging.py": 50,
    "audit_develop.py": 100,
    "audit_replaced.py": 100,
    "audit_unselected.py": 100,
    "audit_workflow_model.py": 100,
    "audit_hooks.py": 50,
}


class AuditSizeCase(unittest.TestCase):
    """Tests live in tests/ and parsing is a library's, so no module here has a reason to grow back."""

    def test_each_file_stays_under_its_ceiling(self) -> None:
        for name, ceiling in CEILINGS.items():
            with self.subTest(name=name):
                lines = len((SPEC / name).read_text(encoding="utf-8").splitlines())
                self.assertLess(lines, ceiling, f"{name} has {lines} lines")


if __name__ == "__main__":
    unittest.main()
