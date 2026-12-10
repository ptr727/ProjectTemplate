#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's `check --ref` and `apply --secrets-only` by running its own lines.

The functions are lifted out of the script, with the tools they call replaced by shell functions that print their arguments.
An edit that removes either behavior therefore fails these tests instead of leaving a reimplementation to agree with itself.
"""

from __future__ import annotations

import unittest

from test_configure_archived import lift, run_bash

CHECK_AGENT_POLICY = lift(r"^(check_agent_policy\(\) \{.*?\n\}\n)")
CMD_SECRETS_ONLY = lift(r"^(cmd_secrets_only\(\) \{.*?\n\}\n)")
# Only the head of cmd_apply is lifted, up to the end of the secrets-only branch, and a closing brace is added.
# The rest of the function carries escaped quotes that a Windows bash argument does not survive.
CMD_APPLY_HEAD = (
    lift(r"^(cmd_apply\(\) \{\n[^\n]*\n.*?cmd_secrets_only\n        exit 0\n    fi\n)") + "}\n"
)

STUBS = """
repo=owner/Example
agent_policy=policy.py
agent_policy_args=(--model release)
FAILED=0
fail() { echo "FAIL: $1"; }
uv() { echo "uv $*"; }
gh() { echo "gh $*" >&2; echo trunk; }
"""


class CheckRefCase(unittest.TestCase):
    """The agent policy check reads the default branch unless --ref names another."""

    def run_check(self, ref_given: str, ref: str) -> str:
        script = (
            f"{STUBS}ref_given={ref_given}\nref={ref}\n{CHECK_AGENT_POLICY}check_agent_policy\n"
        )
        result = run_bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout + result.stderr

    def test_the_default_branch_is_read_without_a_ref(self) -> None:
        out = self.run_check("false", "''")
        self.assertIn("--ref trunk", out)
        self.assertIn("default_branch", out)

    def test_a_ref_replaces_the_default_branch_and_skips_the_read(self) -> None:
        out = self.run_check("true", "develop")
        self.assertIn("--ref develop", out)
        self.assertNotIn("trunk", out)
        self.assertNotIn("default_branch", out)


class SecretsOnlyCase(unittest.TestCase):
    """The secrets-only run reaches the secrets group and no other write group."""

    def run_secrets(self, *, registered: str, skip: str, dry: str) -> tuple[int, str]:
        script = f"""{STUBS}
secrets_registered={registered}
secrets_skip_reason="no entry"
secret_names_skip="{skip}"
dry_run={dry}
repo_arg=owner/Example
model=release
HOME=/nonexistent
load_secret_names() {{ echo load; }}
plan_secrets() {{ echo "plan $1"; }}
dry_run_secrets() {{ echo "dry $1"; exit 0; }}
apply_secrets() {{ echo "apply $1"; }}
{CMD_SECRETS_ONLY}cmd_secrets_only
"""
        result = run_bash(script)
        return result.returncode, result.stdout + result.stderr

    def test_a_real_run_plans_then_sets_the_secrets(self) -> None:
        code, out = self.run_secrets(registered="true", skip="", dry="false")
        self.assertEqual(code, 0, out)
        self.assertLess(out.index("load"), out.index("plan "))
        self.assertLess(out.index("plan "), out.index("apply /nonexistent/.secrets"))

    def test_a_dry_run_previews_and_sets_nothing(self) -> None:
        code, out = self.run_secrets(registered="true", skip="", dry="true")
        self.assertEqual(code, 0, out)
        self.assertIn("dry /nonexistent/.secrets", out)
        self.assertNotIn("apply ", out)

    def test_a_missing_ground_branch_ends_non_zero_without_a_write(self) -> None:
        code, out = self.run_secrets(registered="true", skip="no branch", dry="false")
        self.assertEqual(code, 1, out)
        self.assertNotIn("apply ", out)

    def test_an_unregistered_repo_sets_nothing_and_ends_non_zero(self) -> None:
        code, out = self.run_secrets(registered="false", skip="", dry="false")
        self.assertEqual(code, 1, out)
        self.assertNotIn("apply ", out)

    def test_the_run_touches_no_other_group(self) -> None:
        body = CMD_SECRETS_ONLY
        for group in (
            "apply_ruleset",
            "apply_labels",
            "apply_project",
            "apply_workflow_permissions",
            "apply_actions_policies",
            "apply_interaction",
            "gh api",
            "agent_policy",
        ):
            self.assertNotIn(group, body)

    def test_apply_dispatches_to_it_and_stops_before_any_other_group(self) -> None:
        """The lifted cmd_apply, with no payload variable set, would fail on the first group if it carried on."""
        script = (
            "secrets_only=true\ncmd_secrets_only() { echo secrets-only-ran; }\n"
            f"{CMD_APPLY_HEAD}cmd_apply\necho carried-on\n"
        )
        result = run_bash(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("secrets-only-ran", result.stdout)
        self.assertNotIn("carried-on", result.stdout)


if __name__ == "__main__":
    unittest.main()
