#!/usr/bin/env python3
"""Prove the merge-bot's delete step fails only where the merged branch still stands or cannot be read back."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess, run

import no_live_gh  # noqa: F401
from host_capability import bash_or_skip
from workflow_steps import step_script

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "spec"))

import git_env

WORKFLOW = REPO / ".github/workflows/merge-bot-task.yml"
BRANCH = "dependabot/example/widget-1.2.3"
REF = f"refs/heads/{BRANCH}"
NOTICE = f"::notice::Branch {BRANCH} moved or is already gone, not deleting"


class DeleteBranchCase(unittest.TestCase):
    """Runs the delete step against a real bare repository, whose pre-receive hook acts between the push's ref read and its ref update."""

    def setUp(self) -> None:
        self.bash = bash_or_skip()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.remote = self.root / "remote.git"
        config = self.root / "gitconfig"
        config.write_text(
            "[user]\n\tname = Example\n\temail = example@example.com\n"
            f'[url "{self.remote.as_uri()}"]\n'
            "\tinsteadOf = https://github.com/example/widget.git\n",
            encoding="utf-8",
        )
        self.env = git_env.without_git_location(os.environ) | {
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_SYSTEM": os.devnull,
            "LC_ALL": "C",
        }
        self.git("init", "--quiet", "--bare", str(self.remote))
        tree = self.git("-C", str(self.remote), "hash-object", "-w", "-t", "tree", "--stdin")
        self.merged, self.other = (
            self.git("-C", str(self.remote), "commit-tree", tree, "-m", subject)
            for subject in ("merged", "other")
        )
        self.set_tip(self.merged)

    def git(self, *args: str) -> str:
        return run(
            ["git", *args],
            check=True,
            env=self.env,
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        ).stdout.strip()

    def set_tip(self, sha: str) -> None:
        self.git("-C", str(self.remote), "update-ref", REF, sha)

    def tip(self) -> str:
        return self.git("-C", str(self.remote), "for-each-ref", "--format=%(objectname)", REF)

    def during_push(self, command: str) -> None:
        hook = self.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\n{command}\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)

    def delete(self) -> CompletedProcess[str]:
        result = run(
            [self.bash, "-c", step_script(WORKFLOW, "Delete branch step")],
            check=False,
            cwd=self.root,
            env=self.env
            | {
                "RUNNER_TEMP": str(self.root),
                "REPO": "example/widget",
                "HEAD_REF": BRANCH,
                "MERGED_SHA": self.merged,
                "GH_TOKEN": "example",
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertFalse((self.root / "delete-branch").exists(), "the step left its repository")
        return result

    def test_a_branch_at_the_merged_head_is_deleted(self) -> None:
        result = self.delete()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(f"Deleted branch {BRANCH} at {self.merged}", result.stdout)
        self.assertEqual("", self.tip())

    def test_a_branch_gone_before_the_push_is_a_notice(self) -> None:
        self.git("-C", str(self.remote), "update-ref", "-d", REF)
        result = self.delete()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(NOTICE, result.stdout)

    def test_a_branch_moved_before_the_push_survives(self) -> None:
        self.set_tip(self.other)
        result = self.delete()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(NOTICE, result.stdout)
        self.assertEqual(self.other, self.tip())

    def test_a_branch_deleted_during_the_push_is_a_notice(self) -> None:
        self.during_push(f"git update-ref -d {REF}")
        result = self.delete()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(NOTICE, result.stdout)
        self.assertEqual("", self.tip())

    def test_a_branch_moved_during_the_push_survives(self) -> None:
        self.during_push(f"git update-ref {REF} {self.other}")
        result = self.delete()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(NOTICE, result.stdout)
        self.assertEqual(self.other, self.tip())

    def test_a_refused_delete_of_the_merged_head_fails(self) -> None:
        self.during_push("echo refused by the example rule >&2; exit 1")
        result = self.delete()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn(f"::error::Deleting branch {BRANCH} failed: ", result.stdout)
        self.assertIn("refused by the example rule", result.stdout)
        self.assertEqual(self.merged, self.tip())

    def test_an_unanswered_read_back_fails(self) -> None:
        self.during_push("mv HEAD HEAD.gone; exit 1")
        result = self.delete()
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("failed, and reading it back failed too: ", result.stdout)


if __name__ == "__main__":
    unittest.main()
