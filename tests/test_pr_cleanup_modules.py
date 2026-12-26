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
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_cleanup_clear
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
        self.assertRegex(
            out, r"clearing submodule deps/lib( \(no tree, [^)]*\))?, clean and contained"
        )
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

    def test_a_deinitialized_submodule_s_refusal_names_its_git_directory(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "checkout", "-b", "side")
        lost = self.commit(sub, "side work")
        run_git(sub, "checkout", "--detach", "HEAD~1")
        git_dir = run_git(sub, "rev-parse", "--absolute-git-dir")
        run_git(path, "submodule", "deinit", "--all")
        self.assertEqual(1, self.run_local())
        named = f"deps/lib (no tree, git directory {os.path.realpath(git_dir)})"
        self.assert_kept(path, tip, f"submodule {named} holds {lost}, reached from side")
        self.assertEqual(lost, run_git(path, "--git-dir", git_dir, "rev-parse", "side"))

    def test_a_commit_only_a_note_reaches_is_named_by_that_ref(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "checkout", "--detach")
        lost = self.commit(sub, "noted work")
        run_git(sub, "update-ref", "refs/notes/kept", lost)
        run_git(sub, "checkout", "--detach", "HEAD~1")
        run_git(sub, "reflog", "expire", "--expire=now", "--all")
        self.assertEqual(1, self.run_local())
        self.assert_kept(
            path, tip, f"submodule deps/lib holds {lost}, reached from refs/notes/kept"
        )

    def test_files_left_in_a_deinitialized_submodule_s_path_keep_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(path, "submodule", "deinit", "--all")
        Path(sub, "vendored.txt").write_text("copy\n", encoding="utf-8")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"{sub} holds files no submodule repository tracks")
        self.assertTrue(Path(sub, "vendored.txt").is_file())

    def test_folder_metadata_in_a_never_initialized_submodule_s_path_is_not_work(self) -> None:
        path, _ = self.worktree(CLEANUP_BRANCH)
        tip = self.add_submodule(path, populated=False)
        Path(path, "deps", "lib", ".DS_Store").write_bytes(b"\0\0\0\1Bud1")
        self.wire_merged(tip)
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assertFalse(os.path.exists(path))

    def test_files_in_a_never_initialized_submodule_s_path_keep_the_worktree(self) -> None:
        path, _ = self.worktree(CLEANUP_BRANCH)
        tip = self.add_submodule(path, populated=False)
        Path(path, "deps", "lib", "vendored.txt").write_text("copy\n", encoding="utf-8")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assertIn("holds files no submodule repository tracks", self.out.getvalue())
        self.assertFalse(self.deleted())
        self.assertTrue(Path(path, "deps", "lib", "vendored.txt").is_file())

    def test_an_interrupted_clear_s_hand_step_followed_literally_finishes_it(self) -> None:
        path, _, sub = self.populated()
        Path(sub, "tracked.txt").write_text("content\n", encoding="utf-8")
        run_git(sub, "add", "tracked.txt")
        self.commit(sub, "library content")
        run_git(sub, "push", os.path.join(self.root, "library"), "HEAD:refs/heads/pushed")
        run_git(path, "add", "deps/lib")
        tip = self.commit(path, "bump the library")
        self.wire_merged(tip)
        git_dir = os.path.realpath(run_git(path, "rev-parse", "--absolute-git-dir"))
        modules = os.path.join(git_dir, "modules")

        def held(target: str, **_: Any) -> None:
            raise PermissionError("held by another process")

        with mock.patch.object(pr_cleanup_clear.shutil, "rmtree", side_effect=held):
            self.assertEqual(2, self.run_local())
        out = self.out.getvalue()
        self.assertIn(
            f"the maintainer deletes {modules} and each submodule's .git link in {path} by hand",
            out,
        )
        common = os.path.dirname(os.path.dirname(git_dir))
        self.assertIn(f'`git -C "{common}" worktree remove "{path}"`', out)
        base.shutil.rmtree(modules, onexc=pr_cleanup_clear.unlink_read_only)
        os.remove(os.path.join(sub, ".git"))
        run_git(common, "worktree", "remove", path)
        self.wire_merged(tip)
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assertFalse(os.path.exists(path))
        self.assertNotIn(CLEANUP_BRANCH, self.branches())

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
        self.assert_kept(path, tip, f"submodule deps/lib holds {lost}, reached from side")

    def test_an_untracked_file_in_the_submodule_keeps_the_worktree(self) -> None:
        _, tip, sub = self.populated()
        Path(sub, "notes.txt").write_text("draft\n", encoding="utf-8")
        self.assertEqual(1, self.run_local())
        self.assertIn("status=WORKTREE_", self.out.getvalue())
        self.assertFalse(self.deleted())
        self.assertTrue(Path(sub, "notes.txt").is_file())
        self.assertEqual(tip, run_git(self.primary, "rev-parse", CLEANUP_BRANCH))

    def test_an_untracked_file_the_superproject_ignores_still_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(path, "config", "submodule.deps/lib.ignore", "all")
        Path(sub, "notes.txt").write_text("draft\n", encoding="utf-8")
        self.assertEqual("", run_git(path, "status", "--porcelain"))
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has uncommitted changes")

    def test_a_commit_only_a_local_tag_reaches_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "checkout", "--detach")
        lost = self.commit(sub, "tagged work")
        run_git(sub, "tag", "local-only")
        run_git(sub, "checkout", "--detach", "HEAD~1")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib holds the tag local-only")
        self.assertEqual(lost, run_git(sub, "rev-parse", "local-only"))

    def test_an_unpushed_annotated_tag_on_a_pushed_commit_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "tag", "-a", "rel", "-m", "release notes")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib holds the tag rel")

    def test_a_tag_the_remote_holds_on_no_branch_does_not_keep_the_worktree(self) -> None:
        path, _, sub = self.populated()
        library = os.path.join(self.root, "library")
        run_git(library, "checkout", "-b", "release")
        self.commit(library, "release only")
        run_git(library, "tag", "-a", "v1", "-m", "v1")
        run_git(library, "checkout", "develop")
        run_git(library, "branch", "-D", "release")
        run_git(sub, "fetch", "origin", "tag", "v1")
        run_git(sub, "checkout", "--detach", "v1")
        run_git(path, "add", "deps/lib")
        self.wire_merged(self.commit(path, "pin the library at its release"))
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assert_removed(path)

    def test_a_commit_only_the_head_reflog_reaches_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "checkout", "--detach")
        lost = self.commit(sub, "orphaned work")
        run_git(sub, "checkout", "--detach", "HEAD~1")
        self.assertEqual(1, self.run_local())
        reach = "reached only from its HEAD reflog"
        self.assert_kept(path, tip, f"submodule deps/lib holds {lost}, {reach}")

    def test_a_nested_fetch_cannot_prune_a_local_tag_before_its_own_proof(self) -> None:
        path, tip = self.nested_submodules()
        nested = os.path.join(path, "deps", "lib", "inner")
        self.configure(nested)
        run_git(nested, "config", "--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*")
        run_git(nested, "checkout", "--detach")
        lost = self.commit(nested, "tagged nested work")
        run_git(nested, "tag", "local-only")
        run_git(nested, "checkout", "--detach", "HEAD~1")
        run_git(nested, "reflog", "expire", "--expire=now", "--all")
        inner = os.path.join(self.root, "inner")
        self.commit(inner, "inner moves on")
        library = os.path.join(self.root, "library")
        run_git(os.path.join(library, "inner"), "pull", "-q", "--ff-only", "origin", "develop")
        run_git(library, "add", "inner")
        self.commit(library, "library follows inner")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib/inner holds the tag local-only")
        self.assertEqual(lost, run_git(nested, "rev-parse", "local-only"))

    def test_a_staged_gitlink_the_superproject_ignores_still_keeps_the_worktree(self) -> None:
        path, tip = self.nested_submodules()
        nested = os.path.join(path, "deps", "lib", "inner")
        self.configure(nested)
        self.commit(nested, "nested bump")
        run_git(nested, "push", os.path.join(self.root, "inner"), "HEAD:refs/heads/pushed")
        run_git(os.path.join(path, "deps", "lib"), "add", "inner")
        run_git(path, "config", "submodule.deps/lib.ignore", "all")
        self.assertEqual("", run_git(path, "status", "--porcelain"))
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has uncommitted changes")

    def test_an_untracked_file_in_a_nested_submodule_names_the_nested_one(self) -> None:
        path, tip = self.nested_submodules()
        Path(path, "deps", "lib", "inner", "notes.txt").write_text("draft\n", encoding="utf-8")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assertIn("submodule deps/lib/inner has uncommitted changes", self.out.getvalue())
        self.assertFalse(self.deleted())

    def test_a_shallow_submodule_keeps_the_worktree(self) -> None:
        library = os.path.join(self.root, "library")
        base.subprocess.run(
            ["git", "init", "-b", "develop", library], check=True, capture_output=True
        )
        self.configure(library)
        self.commit(library, "library release")
        path, _ = self.worktree(CLEANUP_BRANCH)
        add = ("submodule", "add", "--depth", "1", Path(library).as_uri(), "deps/lib")
        run_git(path, "-c", "protocol.file.allow=always", *add)
        tip = self.commit(path, "pin a shallow library")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        why = "submodule deps/lib is shallow, so git cannot show what its remote holds"
        self.assert_kept(path, tip, why)

    def test_a_worktree_whose_tree_is_gone_keeps_its_submodule_repositories(self) -> None:
        path, _, sub = self.populated()
        run_git(sub, "checkout", "-b", "side")
        self.commit(sub, "side work")
        modules = os.path.join(
            os.path.realpath(run_git(path, "rev-parse", "--absolute-git-dir")), "modules"
        )
        base.shutil.rmtree(path)
        self.assertEqual(1, self.run_local())
        out = self.out.getvalue()
        self.assertIn(f"it is prunable, and {modules} still holds its submodule repositories", out)
        self.assertFalse(self.deleted())
        self.assertTrue(os.path.isdir(modules))

    def test_a_husk_nested_in_the_primary_never_clears_the_primary_s_submodules(self) -> None:
        allow = ("-c", "protocol.file.allow=always")
        library = os.path.join(self.root, "library")
        base.subprocess.run(
            ["git", "init", "-b", "develop", library], check=True, capture_output=True
        )
        self.configure(library)
        self.commit(library, "library seed")
        run_git(self.primary, *allow, "submodule", "add", library, "deps/lib")
        primary_modules = os.path.join(self.primary, ".git", "modules")
        husk = os.path.join(self.primary, "nested-wt")
        run_git(self.primary, "worktree", "add", "-b", CLEANUP_BRANCH, husk, "origin/develop")
        tip = run_git(husk, "rev-parse", "HEAD")
        os.remove(os.path.join(husk, ".git"))
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        out = self.out.getvalue()
        self.assertIn("its directory survives without its .git file", out)
        self.assertFalse(self.deleted())
        self.assertTrue(os.path.isdir(primary_modules))
        self.assertNotIn("clearing submodule", out)

    def test_a_linked_worktree_of_the_submodule_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        run_git(sub, "worktree", "add", "--detach", os.path.join(self.root, "lib-wt"))
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has linked worktrees of its own")

    def test_a_multi_commit_pick_still_pending_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        Path(run_git(sub, "rev-parse", "--absolute-git-dir"), "sequencer").mkdir()
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has a rebase, am, merge")

    def test_a_moved_submodule_is_named_by_its_path_in_the_tree(self) -> None:
        path, _, sub = self.populated()
        os.mkdir(os.path.join(path, "vendor"))
        run_git(path, "mv", "deps/lib", "vendor/lib")
        tip = self.commit(path, "move the library")
        self.wire_merged(tip)
        sub = os.path.join(path, "vendor", "lib")
        self.configure(sub)
        run_git(sub, "checkout", "-b", "side")
        lost = self.commit(sub, "side work")
        run_git(sub, "checkout", "--detach", "HEAD~1")
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"submodule vendor/lib holds {lost}")

    def test_a_repository_embedded_in_the_submodule_keeps_the_worktree(self) -> None:
        path, _, sub = self.populated()
        inner = os.path.join(sub, "emb")
        base.subprocess.run(
            ["git", "init", "-b", "develop", inner], check=True, capture_output=True
        )
        self.configure(inner)
        self.commit(inner, "embedded work")
        run_git(sub, "add", "emb")
        self.commit(sub, "embed")
        run_git(sub, "push", os.path.join(self.root, "library"), "HEAD:refs/heads/pushed")
        run_git(path, "add", "deps/lib")
        tip = self.commit(path, "bump the library")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"{inner} holds a repository embedded in the tree")

    def nested_submodules(self) -> tuple[str, str]:
        """A worktree holding `deps/lib`, which holds the submodule `inner`, its path and tip."""
        inner = os.path.join(self.root, "inner")
        base.subprocess.run(
            ["git", "init", "-b", "develop", inner], check=True, capture_output=True
        )
        self.configure(inner)
        self.commit(inner, "inner seed")
        library = os.path.join(self.root, "library")
        base.subprocess.run(
            ["git", "init", "-b", "develop", library], check=True, capture_output=True
        )
        self.configure(library)
        run_git(library, "-c", "protocol.file.allow=always", "submodule", "add", inner, "inner")
        self.commit(library, "library with inner")
        path, _ = self.worktree(CLEANUP_BRANCH)
        allow = ("-c", "protocol.file.allow=always")
        run_git(path, *allow, "submodule", "add", library, "deps/lib")
        run_git(path, *allow, "submodule", "update", "--init", "--recursive")
        tip = self.commit(path, "add nested submodules")
        return path, tip

    def nested_work(self) -> tuple[str, str, str, str]:
        """The nested worktree with an unpushed commit checked out in `inner`, and that commit."""
        path, tip = self.nested_submodules()
        nested = os.path.join(path, "deps", "lib", "inner")
        self.configure(nested)
        lost = self.commit(nested, "nested work")
        self.wire_merged(tip)
        return path, tip, nested, lost

    def test_a_nested_submodule_commit_no_remote_contains_keeps_the_worktree(self) -> None:
        path, tip = self.nested_submodules()
        nested = os.path.join(path, "deps", "lib", "inner")
        self.configure(nested)
        run_git(nested, "checkout", "-b", "side")
        lost = self.commit(nested, "nested work")
        run_git(nested, "checkout", "--detach", "HEAD~1")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"submodule deps/lib/inner holds {lost}")

    def test_a_nested_commit_left_checked_out_names_the_nested_submodule(self) -> None:
        path, tip, nested, lost = self.nested_work()
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, f"submodule deps/lib/inner holds {lost}")
        self.assertEqual(lost, run_git(nested, "rev-parse", "HEAD"))

    def test_the_skill_s_recovery_steps_followed_literally_remove_the_worktree(self) -> None:
        path, tip = self.nested_submodules()
        nested = os.path.join(path, "deps", "lib", "inner")
        self.configure(nested)
        Path(nested, "task.txt").write_text("task work\n", encoding="utf-8")
        self.wire_merged(tip)
        self.assertEqual(1, self.run_local())
        reason = "submodule deps/lib/inner has uncommitted changes"
        self.assertIn(reason, self.out.getvalue())
        run_git(nested, "checkout", "-b", "task-work")
        run_git(nested, "add", "task.txt")
        self.commit(nested, "task work")
        run_git(nested, "push", "origin", "task-work")
        run_git(
            path,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "update",
            "--checkout",
            "--recursive",
        )
        self.wire_merged(tip)
        self.out.truncate(0)
        self.out.seek(0)
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assert_removed(path)

    def test_a_branch_that_removed_the_submodule_still_removes_the_worktree(self) -> None:
        path, _, _ = self.populated()
        run_git(path, "rm", "-q", "deps/lib")
        self.assertTrue(Path(run_git(path, "rev-parse", "--absolute-git-dir"), "modules").is_dir())
        self.wire_merged(self.commit(path, "drop the library"))
        self.assertEqual(0, self.run_local(), self.out.getvalue())
        self.assert_removed(path)

    def test_an_operation_paused_in_the_submodule_keeps_the_worktree(self) -> None:
        path, tip, sub = self.populated()
        Path(run_git(sub, "rev-parse", "--absolute-git-dir"), "rebase-apply").mkdir()
        self.assertEqual(1, self.run_local())
        self.assert_kept(path, tip, "submodule deps/lib has a rebase, am, merge")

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
    def test_a_read_only_file_is_removed_and_any_other_failure_raised(self) -> None:
        root = Path(self.enterContext(base.tempfile.TemporaryDirectory()))
        locked = root / "object"
        locked.write_text("x", encoding="utf-8")
        locked.chmod(0o444)
        pr_cleanup_clear.unlink_read_only(os.unlink, str(locked), PermissionError())
        self.assertFalse(locked.exists())
        with self.assertRaises(OSError):
            pr_cleanup_clear.unlink_read_only(os.rmdir, str(root), OSError("busy"))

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
