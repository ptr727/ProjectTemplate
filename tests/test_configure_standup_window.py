#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's `check --ref` and `apply --secrets-only` by running its own lines.

The functions are lifted out of the script, with the tools they call replaced by shell functions that print their arguments.
An edit that removes either behavior therefore fails these tests instead of leaving a reimplementation to agree with itself.
"""

from __future__ import annotations

import unittest

import no_live_gh  # noqa: F401
from test_configure_archived import lift, run_bash

CHECK_AGENT_POLICY = lift(r"^(check_agent_policy\(\) \{.*?\n\}\n)")
CMD_SECRETS_ONLY = lift(r"^(cmd_secrets_only\(\) \{.*?\n\}\n)")
APPLY_SECRETS = lift(r"^(apply_secrets\(\) \{.*?\n\}\n)")
# The full apply's tail, from its secrets group to the end of cmd_apply, wrapped as a function of its own.
CMD_APPLY_TAIL = (
    "apply_tail() {\n"
    + lift(
        r"^(    # ----- Secrets, read from the host's ~/\.secrets/ and written last -----\n.*?\n)\}\n"
    )
    + "}\n"
)
FULL_APPLY_FAILED = "Configuration applied to owner/Example except for the secrets listed above, which were not set.\n"
# The head of cmd_apply is lifted up to the end of the secrets-only branch, and a closing brace is added.
# The tail has its own lift above.
# A lifted part must carry no escaped quote, which a Windows bash argument does not survive.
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
secrets_skip_reason="owner/Example has the registry status 'excluded'"
secret_names_skip="{skip}"
dry_run={dry}
repo_arg=owner/Example
model=release
HOME=/nonexistent
load_secret_names() {{ echo load; }}
plan_secrets() {{ echo "plan $1"; }}
dry_run_secrets() {{ echo "dry $1"; exit 0; }}
apply_secrets() {{ echo "apply $1"; echo "summary $2"; }}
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

    def test_an_excluded_entry_sets_nothing_and_ends_non_zero(self) -> None:
        code, out = self.run_secrets(registered="false", skip="", dry="false")
        self.assertEqual(code, 1, out)
        self.assertNotIn("apply ", out)

    def test_an_excluded_entry_ends_a_dry_run_non_zero_too(self) -> None:
        code, out = self.run_secrets(registered="false", skip="", dry="true")
        self.assertEqual(code, 1, out)
        self.assertNotIn("dry ", out)

    def test_its_messages_are_its_own_rather_than_a_full_apply_s(self) -> None:
        code, out = self.run_secrets(registered="true", skip="", dry="false")
        self.assertEqual(code, 0, out)
        self.assertIn("summary The secrets listed above were not set on owner/Example.", out)
        self.assertNotIn("Configuration applied", out)
        self.assertIn(
            'apply owner/Example --checkout "<feature-checkout>"\' where STANDUP.md section 4 places it.',
            out,
        )
        self.assertNotIn(" check", out)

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


class SecretsSummaryCase(unittest.TestCase):
    """Each mode's failure line is its own, and a full apply's lines stay as they were."""

    def run_tail(self, body: str, missing: str) -> tuple[int, str, str]:
        script = f"""{STUBS}
repo_arg=owner/Example
secret_ready=""
secret_missing="{missing}"
secret_refused=""
report_secret_problems() {{ echo "listed"; }}
{APPLY_SECRETS}{body}"""
        result = run_bash(script)
        return result.returncode, result.stdout, result.stderr

    def test_a_secrets_only_failure_says_only_that_the_secrets_were_not_set(self) -> None:
        call = 'apply_secrets "$HOME/.secrets" "The secrets listed above were not set on $repo."'
        self.assertIn(call, CMD_SECRETS_ONLY)
        code, _, err = self.run_tail(f"HOME=/nonexistent\n{call}\n", "NAME")
        self.assertEqual(code, 1)
        self.assertEqual(err, "The secrets listed above were not set on owner/Example.\n")

    def test_a_full_apply_failure_line_is_unchanged(self) -> None:
        body = (
            "workflow_held=false\nsecrets_registered=true\nsecret_names_skip=\n"
            f"HOME=/nonexistent\n{CMD_APPLY_TAIL}apply_tail\n"
        )
        code, _, err = self.run_tail(body, "NAME")
        self.assertEqual(code, 1)
        self.assertEqual(err, FULL_APPLY_FAILED)

    def test_a_full_apply_success_line_is_unchanged(self) -> None:
        body = (
            "workflow_held=false\nsecrets_registered=true\nsecret_names_skip=\n"
            f"HOME=/nonexistent\n{CMD_APPLY_TAIL}apply_tail\n"
        )
        code, out, err = self.run_tail(body, "")
        self.assertEqual(code, 0, err)
        self.assertRegex(
            out,
            r"Configuration applied to owner/Example\. Run '.*check owner/Example' to validate\.\n$",
        )


if __name__ == "__main__":
    unittest.main()
