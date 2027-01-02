#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's check_ruleset() by running its own lines.

The function and the helpers it calls are lifted out of the file rather than restated here.
Only `gh` is stubbed, so every case runs offline.
"""

from __future__ import annotations

import copy
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401
from test_configure_archived import CONFIGURE, lift, run_bash

CHECK_RULESET = "".join(
    lift(pattern)
    for pattern in (
        r"^(jqr\(\) \{ jq -r .*?\}\n)",
        r"^(ruleset_id\(\) \{\n.*?\n\}\n)",
        r"^(note\(\) \{.*?\}\n)",
        r"^(pass\(\) \{.*?\}\n)",
        r"^(fail\(\) \{\n.*?\n\}\n)",
        r"^(assert\(\) \{\n.*?\n\}\n)",
        r"^(jq_has\(\) \{ jq -e .*?\}\n)",
        r"^(check_ruleset\(\) \{.*?\n\}\n)",
    )
)


class CheckRulesetCase(unittest.TestCase):
    """check_ruleset() fails on a live ruleset that differs from the payload in a managed field."""

    def setUp(self) -> None:
        path = CONFIGURE.parent / "develop.json"
        self.payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        self.live: dict[str, Any] = copy.deepcopy(self.payload) | {
            "id": 42,
            "node_id": "fixture",
            "source": "owner/fixture",
            "source_type": "Repository",
            "bypass_actors": [],
            "current_user_can_bypass": "never",
            "created_at": "2027-01-01T00:00:00Z",
            "updated_at": "2027-01-01T00:00:00Z",
            "_links": {},
        }

    def check(self, live: str | None = None) -> tuple[bool, list[str]]:
        """Whether the check passed, and its FAIL lines, for `live` or else `self.live`."""
        with tempfile.TemporaryDirectory() as tmp:
            payload_file, live_file = Path(tmp) / "payload.json", Path(tmp) / "live.json"
            payload_file.write_text(json.dumps(self.payload), encoding="utf-8")
            live_file.write_text(json.dumps(self.live) if live is None else live, encoding="utf-8")
            listed = json.dumps([{"name": self.payload["name"], "id": 42}])
            result = run_bash(
                "repo=owner/fixture\nFAILED=0\n"
                'gh() {\n    case "$2" in\n'
                f"    repos/owner/fixture/rulesets/42) cat {shlex.quote(live_file.as_posix())} ;;\n"
                f"    *) printf '%s' {shlex.quote(listed)} ;;\n    esac\n}}\n"
                f"{CHECK_RULESET}check_ruleset {shlex.quote(payload_file.as_posix())}\n"
                'echo "FAILED=$FAILED"\n',
                "jq",
                "sed",
                "grep",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        failures = [line.strip() for line in lines if line.startswith("  FAIL ")]
        self.assertIn(lines[-1], ("FAILED=0", "FAILED=1"))
        return lines[-1] == "FAILED=0", failures

    def test_a_ruleset_unchanged_since_apply_passes(self) -> None:
        self.assertEqual(self.check(), (True, []))

    def test_a_ruleset_differing_only_in_conditions_fails(self) -> None:
        self.live["conditions"]["ref_name"]["include"] = ["refs/heads/other"]
        passed, failures = self.check()
        self.assertFalse(passed)
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("ruleset 'develop' conditions", failures[0])

    def test_a_ruleset_differing_only_in_target_fails(self) -> None:
        self.live["target"] = "tag"
        passed, failures = self.check()
        self.assertFalse(passed)
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("ruleset 'develop' target", failures[0])

    def test_a_ruleset_differing_only_in_array_order_passes(self) -> None:
        refs = ["refs/heads/develop", "refs/heads/other"]
        self.payload["conditions"]["ref_name"]["include"] = refs
        self.live["conditions"]["ref_name"]["include"] = refs[::-1]
        self.assertEqual(self.check(), (True, []))

    def test_a_live_ruleset_without_the_field_fails(self) -> None:
        for field in ("target", "conditions"):
            with self.subTest(field=field):
                live = {key: value for key, value in self.live.items() if key != field}
                passed, failures = self.check(json.dumps(live))
                self.assertFalse(passed)
                self.assertEqual(len(failures), 1, failures)
                self.assertIn(f"ruleset 'develop' {field}", failures[0])

    def test_a_live_ruleset_that_does_not_parse_fails(self) -> None:
        for live in ("", "<html>not json</html>", '{"target": "branch"'):
            with self.subTest(live=live):
                self.assertFalse(self.check(live)[0])


if __name__ == "__main__":
    unittest.main()
