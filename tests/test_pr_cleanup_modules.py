#!/usr/bin/env python3
"""Drive cleanup's removal of a worktree git keeps for a submodule, against real throwaway clones.

The worktree goes only once each submodule repository is clean and contained in its own remote
after a fetch. Every other case keeps it before anything is deleted, naming the submodule.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_cleanup_modules
import test_pr_cleanup as base
from test_pr_cleanup import CLEANUP_BRANCH, run_git


class TestCleanupRemovesASavedSubmodule(base.LocalCleanupCase):
    def populated(self) -> tuple[str, str, str]:
        """A worktree holding the populated submodule `deps/lib`, its path, tip, and submodule."""
        path, _ = self.worktree(CLEANUP_BRANCH)
        tip = self.add_submodule(path, populated=True)
        sub = os.path.join(path, "deps", "lib")
        self.configure(sub)
        self.wire_merged(tip)
        return path, tip, sub

    def assert_removed(self, path: str) -> None:
        out = self.out.getvalue()
        self.assertIn("clearing submodule deps/lib, clean and contained in its remote", out)
        self.assertIn("status=CLEANED", out)
        self.assertTrue(self.deleted())
        self.assertFalse(os.path.exists(path))
        self.assertNotIn(path, self.listed())
        self.assertNotIn(CLEANUP_BRANCH, self.branches())

    def assert_kept(self, path: str, tip: str, reason: str) -> None:
        out = self.out.getvalue()
        self.assertIn("status=WORKTREE_KEPT", out)
        self.assertIn("nothing was deleted, remote branch included", out)
        self.assertIn(f"(submodules): {reason}", out)
        self.assertFalse(self.deleted())
        self.assertTrue(os.path.isdir(path))
        self.assertIn(path, self.listed())
        self.assertEqual(tip, run_git(self.primary, "rev-parse", CLEANUP_BRANCH))

    def test_a_clean_submodule_its_remote_contains_is_cleared_and_the_worktree_removed(
        self,
    ) -> None:
        path, _, _ = self.populated()
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assertNotIn("git-ignored", self.out.getvalue())
        self.assert_removed(path)

    def test_a_deinitialized_submodule_whose_modules_directory_remains_is_removed(self) -> None:
        path, _, _ = self.populated()
        run_git(path, "submodule", "deinit", "--all")
        self.assertTrue(Path(run_git(path, "rev-parse", "--absolute-git-dir"), "modules").is_dir())
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assert_removed(path)

    def test_a_commit_only_the_fetch_finds_on_the_remote_counts_as_contained(self) -> None:
        path, _, sub = self.populated()
        self.commit(sub, "library work")
        library = os.path.join(self.root, "library")
        run_git(sub, "push", library, "HEAD:refs/heads/pushed")
        run_git(path, "add", "deps/lib")
        self.wire_merged(self.commit(path, "bump the library"))
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assert_removed(path)

    def test_a_submodule_commit_no_remote_contains_keeps_the_worktree_naming_it(self) -> None:
        path, tip, sub = self.populated()
        lost = self.commit(sub, "unpushed library work")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"submodule deps/lib holds {lost}")
        self.assertEqual(lost, run_git(sub, "rev-parse", "HEAD"))

    def test_a_local_branch_no_remote_contains_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "checkout", "-b", "side")
        lost = self.commit(sub, "side work")
        run_git(sub, "checkout", "--detach", "HEAD~1")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"submodule deps/lib holds {lost}")

    def test_an_untracked_file_in_the_submodule_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        Path(sub, "notes.txt").write_text("draft\n", encoding="utf-8")
        self.assertEqual(1, self.run_local())
        self.assertTrue(os.path.isdir(path))
        self.assertIn("status=WORKTREE_", self.out.getvalue())
        self.assertFalse(self.deleted())
        self.assertTrue(Path(sub, "notes.txt").is_file())
        self.assertEqual(tip, run_git(self.primary, "rev-parse", CLEANUP_BRANCH))

    def test_a_stash_in_the_submodule_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        Path(sub, "notes.txt").write_text("draft\n", encoding="utf-8")
        run_git(sub, "stash", "push", "--include-untracked", "-m", "parked")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib holds a stash")

    def test_a_submodule_whose_fetch_fails_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "remote", "set-url", "origin", os.path.join(self.root, "missing"))
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib could not be fetched")

    def test_a_submodule_with_no_remote_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "remote", "remove", "origin")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has no remote to prove its commits against")

    def test_a_git_ignored_file_in_the_submodule_is_named_before_its_removal(self) -> None:
        path, _, sub = self.populated()
        exclude = Path(run_git(sub, "rev-parse", "--absolute-git-dir"), "info", "exclude")
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("*.o\n", encoding="utf-8")
        Path(sub, "build.o").write_text("object\n", encoding="utf-8")
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assertIn(
            "clearing submodule deps/lib, clean and contained in its remote, "
            "deleting its git-ignored build.o",
            self.out.getvalue(),
        )
        self.assert_removed(path)


class TestSubmoduleRepositories(unittest.TestCase):
    def test_a_nested_repository_is_listed_after_its_parent(self) -> None:
        root = Path(self.enterContext(base.tempfile.TemporaryDirectory()))
        for repo in ("modules/deps/lib", "modules/deps/lib/modules/inner"):
            Path(root, repo, "objects").mkdir(parents=True)
            Path(root, repo, "HEAD").write_text("ref: refs/heads/develop\n", encoding="utf-8")
        Path(root, "modules/deps/lib/objects/pack").mkdir()
        found = pr_cleanup_modules.repositories(str(root))
        self.assertEqual(
            [str(root / "modules/deps/lib"), str(root / "modules/deps/lib/modules/inner")],
            [str(Path(f)) for f in found],
        )


if __name__ == "__main__":
    unittest.main()
