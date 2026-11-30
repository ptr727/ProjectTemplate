"""The reads `pr_cleanup.py` makes of a worktree's own files, with no git call of their own.

This is a library module and has no command line. It holds what a worktree's git directory says
about an operation paused in it, and whether this process stands inside it. It also holds whether
git would keep it for holding a submodule's repository.
"""

from __future__ import annotations

import os
from pathlib import Path

IN_PROGRESS = (
    "rebase-merge",
    "rebase-apply",
    "BISECT_LOG",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
)


def cleanup_admin(path: str) -> str | None:
    """The git directory holding the worktree at `path`'s state, or None where unreadable."""
    if os.path.isdir(os.path.join(path, ".git")):
        return os.path.join(path, ".git")
    try:
        text = Path(path, ".git").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    return os.path.join(path, text.removeprefix("gitdir:").strip())


def cleanup_in_progress(path: str) -> bool:
    """Whether a rebase, bisect, merge, cherry-pick, or revert is paused in the worktree."""
    admin = cleanup_admin(path)
    return admin is not None and any(os.path.exists(os.path.join(admin, n)) for n in IN_PROGRESS)


def cleanup_operation_names(path: str) -> set[str]:
    """The branch names a rebase or bisect paused in the worktree at `path` is working on."""
    admin = cleanup_admin(path)
    names: set[str] = set()
    if admin is None:
        return names
    for name in ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START"):
        try:
            text = Path(admin, name).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        names.add(text.removeprefix("refs/heads/"))
    return names


def cleanup_cwd_inside(path: str) -> bool:
    """Whether this process's working directory is the worktree at `path` or inside it."""
    try:
        here = os.path.realpath(os.getcwd())
    except OSError:
        return False
    return here == path or here.startswith(path + os.sep)


def holds_submodule(path: str, git_dir: str, gitlinks: str) -> bool:
    """Whether git's own `worktree remove` would refuse the worktree at `path` for a submodule.

    Git refuses where the worktree's git directory holds a `modules` directory. It also refuses
    where a gitlink in its index has a `.git` entry at its path. A broken symlink is no entry.
    `gitlinks` is `git ls-files -s -z`. An uninitialized submodule has neither.
    """
    if os.path.isdir(os.path.join(git_dir, "modules")):
        return True
    for entry in (e for e in gitlinks.split("\0") if e.startswith("160000 ")):
        if os.path.exists(os.path.join(path, entry.partition("\t")[2], ".git")):
            return True
    return False
