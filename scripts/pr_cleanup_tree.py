"""The reads `pr_cleanup.py` makes of a worktree's own files, with no git call of their own.

This is a library module and has no command line. It holds what a worktree's git directory says
about an operation paused in it, and which live processes stand inside it. It also holds whether
git would keep it for holding a submodule's repository.
"""

from __future__ import annotations

import os
from pathlib import Path

ANY_EXIT_CODE = tuple(range(256))
IN_PROGRESS = (
    "rebase-merge",
    "rebase-apply",
    "BISECT_LOG",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "sequencer",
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
    return admin is not None and paused(admin)


def paused(git_dir: str) -> bool:
    """Whether an operation is paused in the git directory `git_dir`."""
    return any(os.path.exists(os.path.join(git_dir, n)) for n in IN_PROGRESS)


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


def cleanup_holders(path: str) -> list[str]:
    """Each live process standing in the worktree at `path`, as `<name> (pid <n>)`, this one first.

    Other processes are read from Linux's `/proc`, so elsewhere only this one is seen. One whose
    directory this user may not read is not seen either.
    """
    found = [f"this process (pid {os.getpid()})"] if cleanup_cwd_inside(path) else []
    for entry in Path("/proc").glob("[0-9]*"):
        if entry.name == str(os.getpid()):
            continue
        try:
            where = os.readlink(entry / "cwd")
            if where == path or where.startswith(path + os.sep):
                name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
                found.append(f"{name} (pid {entry.name})")
        except OSError:
            continue
    return found


def gitlink_paths(gitlinks: str) -> list[str]:
    """The gitlink paths of `gitlinks`, a `git ls-files -s -z` listing."""
    return [e.partition("\t")[2] for e in gitlinks.split("\0") if e.startswith("160000 ")]


def gitlink_entries(path: str, gitlinks: str) -> list[str]:
    """The `.git` entry at each gitlink path of `gitlinks` that exists, a broken symlink none."""
    found = (os.path.normpath(os.path.join(path, g, ".git")) for g in gitlink_paths(gitlinks))
    return [p for p in found if os.path.exists(p)]


def holds_submodule(path: str, git_dir: str, gitlinks: str) -> bool:
    """Whether git's own `worktree remove` would refuse the worktree at `path` for a submodule.

    Git refuses where the worktree's git directory holds a `modules` directory. It also refuses
    where a gitlink in its index has a `.git` entry at its path. An uninitialized submodule has
    neither.
    """
    return os.path.isdir(os.path.join(git_dir, "modules")) or bool(gitlink_entries(path, gitlinks))


def status_split(out: str) -> tuple[bool, list[str]]:
    """Whether `git status --porcelain -z` output `out` shows a change, and its ignored entries."""
    entries = [e for e in out.split("\0") if e]
    ignored = [e[3:] for e in entries if e.startswith("!! ")]
    return len(ignored) < len(entries), ignored
