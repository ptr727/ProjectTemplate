"""The clearing of a worktree's submodule repositories once `pr_cleanup_modules.py` proved them.

This is a library module and has no command line. It deletes the worktree's `modules` directory
and then each submodule's `.git` link, so git's own `worktree remove` takes the worktree.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable

from pr_cleanup_modules import label, repositories, tree_status, working_tree
from pr_cleanup_reach import Git
from pr_cleanup_rest import CleanupUnread
from pr_cleanup_tree import gitlink_entries


def unlink_read_only(func: Callable[..., object], path: str, exc: BaseException) -> None:
    """Remove a read-only file rmtree could not, as git's objects are on Windows, else re-raise.

    `local_review.py` and `docker_lint.py` have handlers of this name that swallow any other
    failure instead. `docker_lint.py` is fetched alone, so it cannot share one. In `local_review.py`
    it runs in a `finally` that must not replace a result. A failure here must stop the removal.
    """
    if func is not os.unlink or not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)


def clear(git: Git, path: str, git_dir: str, gitlinks: str) -> None:
    """Delete the worktree's `modules`, then each submodule's link, once `unsaved` found none.

    A later run cannot read half-deleted repositories, and with the links gone their files are
    ones no repository tracks. So a delete that stops partway names the hand step that finishes.

    The git-ignored entries a populated submodule's tree holds are named first, since the
    worktree's removal deletes them.
    """
    modules = os.path.join(git_dir, "modules")
    for repo in repositories(git_dir):
        tree = working_tree(git, repo)
        note = tree_status(git, tree, True)[1] if tree is not None else ""
        name = label(git, repo, path, modules)
        print(f"  clearing submodule {name}, clean and contained in its remote{note and ','}{note}")
    try:
        links = gitlink_entries(path, gitlinks)
        if os.path.isdir(modules):
            shutil.rmtree(modules, onexc=unlink_read_only)
        for entry in links:
            os.unlink(entry)
    except OSError as exc:
        raise CleanupUnread(
            f"the submodule repositories in {modules} were not cleared: {exc}. They were proved,"
            f" so once nothing holds them, the maintainer deletes {modules} and each submodule's"
            f" .git link in"
            f' {path} by hand. Then run `git -C "{os.path.dirname(os.path.dirname(git_dir))}" worktree'
            f' remove "{path}"`, and run cleanup again'
        ) from exc
