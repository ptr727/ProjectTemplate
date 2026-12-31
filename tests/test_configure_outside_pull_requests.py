#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's outside pull request policy: who may open one, and whose fork workflow runs wait for approval.

The shell is lifted out of the file, through the helpers the sibling configure tests already share, rather than restated here.
An edit that drops a guard therefore fails these tests.
Only `gh`, the boundary the functions call out to, is stubbed, and every case runs offline.
"""

from __future__ import annotations

import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import no_live_gh  # noqa: F401
from test_configure_archived import lift, run_bash
from test_configure_interaction import HELPERS, function

ROOT = Path(__file__).resolve().parents[1]
REPO = "ptr727/Fixture"
ENDPOINT = f"repos/{REPO}/actions/permissions/fork-pr-contributor-approval"
POLICY = lift(r"^(pull_request_policy=.*?\nfork_approval_policy=.*?\n)")
LIVE = function("fork_approval_live")
WANT = "all_external_contributors"
WEAK = "first_time_contributors"


def body(policy: str) -> str:
    return json.dumps({"approval_policy": policy})


def gh_stub(log: Path, private: str, before: str | None, after: str, put_status: int = 0) -> str:
    """A `gh` logging each call, whose approval read answers `before` until a PUT and `after` from then on.

    A None `before` stands for GitHub's refusal of the read on a private repository.
    """
    calls = shlex.quote(str(log))
    first = "return 1" if before is None else f"printf '%s' {shlex.quote(before)}"
    return (
        "gh() {\n"
        f'  printf "%s\\n" "$*" >>{calls}\n'
        '  case "$*" in\n'
        f'  "api repos/{REPO} --jq .private") echo {private} ;;\n'
        f'  "api --method PUT {ENDPOINT} --input -") cat >>{calls}; return {put_status} ;;\n'
        f'  "api {ENDPOINT}") if grep -q PUT {calls}; then printf "%s" {shlex.quote(after)}; else {first}; fi ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; return 1 ;;\n'
        "  esac\n"
        "}\n"
    )


class Harness(unittest.TestCase):
    def run_script(
        self,
        tail: str,
        private: str = "false",
        before: str | None = None,
        after: str = "",
        put_status: int = 0,
    ) -> tuple[str, str, int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "gh-calls.txt"
            log.touch()
            result = run_bash(
                f"repo={REPO}\nFAILED=0\nreadback_attempts=2\nreadback_delay=0\n{POLICY}{HELPERS}"
                f"{gh_stub(log, private, before, after, put_status)}{LIVE}"
                f"{function('read_back_settles')}{tail}",
                "jq",
                "sed",
            )
            return result.stdout, result.stderr, result.returncode, log.read_text(encoding="utf-8")


class ApplyCase(Harness):
    """The approval policy is written only on a public repo, only where it differs, and only reported once read back."""

    def apply(
        self, private: str, live: str, after: str = body(WANT), put_status: int = 0
    ) -> tuple[str, str, int, str]:
        tail = (
            f"{function('apply_fork_approval')}apply_fork_approval {private} {shlex.quote(live)}\n"
        )
        return self.run_script(tail, private, body(WEAK), after, put_status)

    def test_a_weaker_policy_is_written_and_read_back(self) -> None:
        out, err, status, calls = self.apply("false", WEAK)
        self.assertEqual(status, 0, err)
        self.assertIn(f"--method PUT {ENDPOINT}", calls)
        self.assertIn(WANT, calls)
        self.assertIn(f"Set the fork workflow approval policy from {WEAK} to {WANT}", out)

    def test_a_matching_policy_is_not_written_again(self) -> None:
        out, err, status, calls = self.apply("false", WANT)
        self.assertEqual(status, 0, err)
        self.assertEqual(calls, "")
        self.assertIn("already is", out)

    def test_a_private_repo_is_skipped_with_no_call(self) -> None:
        out, err, status, calls = self.apply("true", "")
        self.assertEqual(status, 0, err)
        self.assertEqual(calls, "")
        self.assertIn("is private", out)

    def test_a_refused_write_stops_the_run(self) -> None:
        out, err, status, _ = self.apply("false", WEAK, put_status=1)
        self.assertEqual(status, 1)
        self.assertIn("Failed to set the fork workflow approval policy", err)
        self.assertNotIn("Set the fork", out)

    def test_a_write_that_does_not_read_back_is_unconfirmed(self) -> None:
        out, err, status, _ = self.apply("false", WEAK, after=body(WEAK))
        self.assertEqual(status, 1)
        self.assertIn("unconfirmed", err)
        self.assertNotIn("Set the fork", out)


class CheckApprovalCase(Harness):
    """The check fails on a weaker or unreadable policy and owes none on a private repo."""

    def check(self, private: str, live: str | None) -> str:
        tail = f"{function('check_fork_approval')}check_fork_approval\necho FAILED=$FAILED\n"
        out, err, status, _ = self.run_script(tail, private, live)
        self.assertEqual(status, 0, err)
        return out

    def test_the_declared_policy_passes(self) -> None:
        out = self.check("false", body(WANT))
        self.assertIn(f"ok   fork workflow approval policy = {WANT}", out)
        self.assertIn("FAILED=0", out)

    def test_a_weaker_policy_fails_naming_the_live_value(self) -> None:
        out = self.check("false", body(WEAK))
        self.assertIn(f"FAIL fork workflow approval policy = {WANT}, live {WEAK}", out)
        self.assertIn("FAILED=1", out)

    def test_an_unreadable_policy_fails_without_ending_the_run(self) -> None:
        for live in (None, "[]", "{}"):
            with self.subTest(live=live):
                out = self.check("false", live)
                self.assertIn("FAIL could not read the fork workflow approval policy", out)
                self.assertIn("FAILED=1", out)

    def test_a_private_repo_owes_none_and_never_reads_it(self) -> None:
        out = self.check("true", None)
        self.assertIn("is private, so none is owed", out)
        self.assertIn("FAILED=0", out)


class CreationPolicyCase(unittest.TestCase):
    """Both the shell check and spec/audit.py want pull request creation closed on a public repo alone."""

    def shell(self, private: bool, policy: str) -> str:
        live = json.dumps(
            {
                "has_wiki": False,
                "private": private,
                "has_discussions": False,
                "pull_request_creation_policy": policy,
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.json"
            settings.write_text(json.dumps({"has_wiki": False}), encoding="utf-8")
            result = run_bash(
                f"repo={REPO}\nname=Fixture\nFAILED=0\ndescription=''\nregistry=/nonexistent\n"
                f"public_discussions=false\nsettings_file={shlex.quote(str(settings))}\n{POLICY}{HELPERS}"
                f'gh() {{ if [ "$2" = repos/{REPO} ]; then printf "%s" {shlex.quote(live)}; else return 1; fi; }}\n'
                f"{function('check_settings')}check_settings\n",
                "jq",
                "sed",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

    def audit(self, private: bool, policy: str) -> list[str]:
        sys.path.insert(0, str(ROOT / "spec"))
        self.addCleanup(sys.path.remove, str(ROOT / "spec"))
        import audit  # spec/ joins the path only for this case

        live = {
            "private": private,
            "has_discussions": False,
            "pull_request_creation_policy": policy,
        }
        run: Any = SimpleNamespace(
            spec={"settings": {}}, live=live, entry={"name": "Fixture"}, main=None
        )
        return [text for _, text in audit.check_settings_general(run)]

    def test_a_public_repo_open_to_all_is_drift(self) -> None:
        self.assertIn(
            "FAIL pull_request_creation_policy = collaborators_only", self.shell(False, "all")
        )
        self.assertTrue(self.audit(False, "all"))

    def test_a_public_repo_limited_to_collaborators_is_clean(self) -> None:
        self.assertIn(
            "ok   pull_request_creation_policy = collaborators_only",
            self.shell(False, "collaborators_only"),
        )
        self.assertEqual(self.audit(False, "collaborators_only"), [])

    def test_a_private_repo_is_not_asserted(self) -> None:
        self.assertNotIn("pull_request_creation_policy", self.shell(True, "all"))
        self.assertEqual(self.audit(True, "all"), [])


class WiringCase(unittest.TestCase):
    """The call sites that decide whether any of the above runs, and in which order."""

    def test_apply_reads_before_its_first_write(self) -> None:
        text = function("cmd_apply")
        read = text.index('[ "$private" = false ] && ! fork_live="$(fork_approval_live)"')
        self.assertLess(read, text.index("General repository settings"))
        self.assertLess(
            text.index("--method PATCH"),
            text.index('apply_fork_approval "$private" "$fork_live"'),
        )

    def test_apply_sends_the_creation_policy_on_a_public_repo_only(self) -> None:
        block = lift(r"^(    # Pull request creation closes to outside accounts .*?\n    fi\n)")
        for private, expected in (("false", "collaborators_only"), ("true", "null")):
            with self.subTest(private=private):
                result = run_bash(
                    f"{POLICY}private={private}\npayload='{{}}'\n{block}"
                    "jq -r '.pull_request_creation_policy' <<<\"$payload\"\n",
                    "jq",
                )
                self.assertEqual(result.stdout.strip(), expected, result.stderr)

    def test_check_runs_the_approval_group(self) -> None:
        self.assertIn("\n    check_fork_approval\n", function("cmd_check"))


if __name__ == "__main__":
    unittest.main()
