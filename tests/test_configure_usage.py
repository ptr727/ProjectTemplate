#!/usr/bin/env python3
"""Exercise repo-config/configure.sh's command-line refusals by running the whole script.

The script is copied into a scratch tree beside a `gh` stub that records every call.
Each case therefore asserts both the exit and that a refused or help invocation never reached the API. A run whose
arguments are valid is the control, proving the stub would have recorded a call had one been made.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import no_live_gh  # noqa: F401
from host_capability import bash_or_skip
from test_configure_archived import lift, run_bash

CONFIGURE = Path(__file__).resolve().parents[1] / "repo-config" / "configure.sh"


class UsageCase(unittest.TestCase):
    """Help exits 0 and a usage error exits 1, each before any `gh` call."""

    def run_configure(self, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
        bash = bash_or_skip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "repo-config").mkdir()
            (root / "bin").mkdir()
            shutil.copy(CONFIGURE, root / "repo-config" / "configure.sh")
            hub = CONFIGURE.parents[1]
            for rel in (
                "scripts/agent_policy.py",
                "scripts/gh_graphql.py",
                "scripts/pr_review_policy.py",
                "scripts/run_deadline.py",
                "spec/agent-policy.default.json",
                "repo-config/main.json",
                "repo-config/develop.json",
                "repo-config/operational/develop.json",
                "lib/sh/secrets.sh",
            ):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(hub / rel, root / rel)
            calls = root / "gh-calls"
            gh_stub = root / "bin" / "gh"
            gh_stub.write_text(
                f'#!/bin/sh\necho "$*" >>"{calls}"\nexit 1\n',
                encoding="utf-8",
            )
            gh_stub.chmod(0o755)
            env = dict(
                os.environ, PATH=f"{root / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
            )
            result = subprocess.run(
                [bash, str(root / "repo-config" / "configure.sh"), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                check=False,
                env=env,
            )
            recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
            return result, recorded

    def test_help_prints_the_usage_and_exits_zero(self) -> None:
        for args in (["--help"], ["-h"], ["apply", "--help"], ["check", "owner/name", "-h"]):
            with self.subTest(args=args):
                result, calls = self.run_configure(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Usage: repo-config/configure.sh apply|check", result.stdout)
                self.assertIn("configure.sh apply|check release|operational", result.stdout)
                self.assertEqual(calls, "")

    def test_a_usage_error_exits_one_before_any_gh_call(self) -> None:
        cases = {
            (): "No command given",
            ("owner/name",): "Unknown command 'owner/name'",
            ("--bogus-flag",): "Unknown command '--bogus-flag'",
            ("apply", "--bogus-flag"): "Unknown option '--bogus-flag'",
            ("apply", "owner/name", "release", "extra"): "Too many arguments",
            ("apply", "not-a-repo"): "Repo 'not-a-repo' is not shaped owner/name",
            ("apply", "owner/name/extra"): "is not shaped owner/name",
            ("apply", "owner/.."): "Repo 'owner/..' is not shaped owner/name",
            ("apply", "owner/."): "Repo 'owner/.' is not shaped owner/name",
            ("apply", "../name"): "Repo '../name' is not shaped owner/name",
            ("apply", "owner_x/name"): "Repo 'owner_x/name' is not shaped owner/name",
            ("check", "owner/name", "bogus"): "Unknown workflow model 'bogus'",
            ("apply", "release", "owner/name"): "The model 'release' comes before the repo",
            ("check", "release", "operational"): "The model 'release' comes before the repo",
            ("check", "owner/name", "--dry-run"): "Option '--dry-run' is valid only with apply",
            ("check", "owner/name", "--lower-workflow-token"): (
                "Option '--lower-workflow-token' is valid only with apply"
            ),
            ("check", "owner/name", "--secrets-only"): (
                "Option '--secrets-only' is valid only with apply"
            ),
            ("apply", "owner/name", "--secrets-only", "--checkout", "somewhere"): (
                "Option '--secrets-only' cannot be combined with '--checkout'"
            ),
            ("apply", "owner/name", "--secrets-only", "--lower-workflow-token"): (
                "Option '--secrets-only' cannot be combined with '--lower-workflow-token'"
            ),
            ("apply", "owner/name", "--ref", "develop"): "Option '--ref' is valid only with check",
            ("apply", "owner/name", "--ref=develop"): "Option '--ref' is valid only with check",
            ("check", "owner/name", "--ref"): "Option '--ref' needs a branch",
            ("check", "owner/name", "--ref="): "Option '--ref' needs a branch",
        }
        for args, message in cases.items():
            with self.subTest(args=args):
                result, calls = self.run_configure(*args)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertIn("--help", result.stderr)
                self.assertEqual(calls, "")

    def test_valid_arguments_reach_gh(self) -> None:
        """The control: a well-formed run gets past argument handling to its first API call."""
        for args in (
            ["check", "owner/a.b_c-d", "release"],
            ["check", "operational"],
            ["check", "owner/name", "release", "--ref", "develop"],
        ):
            with self.subTest(args=args):
                result, calls = self.run_configure(*args)
                self.assertNotIn("Could not compose", result.stderr)
                self.assertNotEqual(calls, "", result.stderr)


PROBE = lift(r"(if py -3 -c .*?\n^fi\n)")


class InterpreterProbeCase(unittest.TestCase):
    """The probe takes an interpreter that exits 0 for 3.10+ and refuses an older one without a traceback."""

    def probe(self, exit_code: int) -> subprocess.CompletedProcess[str]:
        # Functions shadow both names on every platform, where a script on PATH runs only off Windows.
        script = (
            f"py() {{ return 1; }}\npython3() {{ return {exit_code}; }}\n"
            f'{PROBE}echo "picked ${{py_cmd[*]}}"\n'
        )
        return run_bash(script)

    def test_a_new_enough_interpreter_is_picked(self) -> None:
        done = self.probe(0)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("picked python3", done.stdout)

    def test_an_older_interpreter_is_refused_with_a_message(self) -> None:
        done = self.probe(1)
        self.assertEqual(done.returncode, 1)
        self.assertIn("3.10", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_the_probe_asks_for_3_10(self) -> None:
        self.assertEqual(PROBE.count("sys.version_info < (3, 10)"), 2)


if __name__ == "__main__":
    unittest.main()
