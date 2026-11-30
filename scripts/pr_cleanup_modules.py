"""Whether a worktree git keeps for a submodule can go with nothing lost, and its clearing.

This is a library module and has no command line. git's own `worktree remove` refuses a worktree
whose git directory holds a `modules` directory, and `git submodule deinit` keeps that directory.
So `pr_cleanup.py` proves each repository under it can go before it removes the worktree. A
repository can go once `pr_cleanup_reach.py` finds no commit or state only it holds. Its working
tree must also be clean, untracked files included. A gitlink whose `.git` entry is not a
submodule's link into that directory is an embedded repository, and it always refuses, at any
depth.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable

from pr_cleanup_reach import Git, repo_read, unsaved_commit
from pr_cleanup_rest import CleanupUnread
from pr_cleanup_tree import cleanup_admin, gitlink_entries, status_split


def repositories(git_dir: str) -> list[str]:
    """Every submodule repository under the worktree's `modules`, nested ones after their parent."""
    found: list[str] = []
    for top, dirs, files in os.walk(os.path.join(git_dir, "modules")):
        if "HEAD" in files and "objects" in dirs:
            found.append(top)
            dirs[:] = ["modules"] if "modules" in dirs else []
    return found


def linked(tree: str) -> str | None:
    """The real path of the repository the `.git` entry of `tree` names, or None where none."""
    admin = cleanup_admin(tree)
    return os.path.realpath(admin) if admin is not None else None


def working_tree(git: Git, repo: str) -> str | None:
    """The populated working tree of the submodule repository `repo`, or None where it has none."""
    proc = repo_read(git, repo, "config", "--get", "core.worktree", ok=(0, 1))
    if not proc.stdout.strip():
        return None
    tree = os.path.realpath(os.path.join(repo, proc.stdout.strip()))
    return tree if linked(tree) == os.path.realpath(repo) else None


def embedded(tree: str, modules: str, gitlinks: str) -> str | None:
    """The first gitlink path in `tree` holding a repository outside `modules`, or None."""
    for entry in gitlink_entries(tree, gitlinks):
        repo = linked(os.path.dirname(entry))
        if repo is None or not repo.startswith(os.path.realpath(modules) + os.sep):
            return os.path.dirname(entry)
    return None


def label(git: Git, repo: str, path: str, modules: str) -> str:
    """The submodule's path in the worktree at `path`, or its name and git directory.

    A submodule with no tree is reached only through `git --git-dir`, since running git at its
    path would reach the superproject instead.
    """
    tree = working_tree(git, repo)
    if tree is not None:
        return os.path.relpath(tree, path).replace(os.sep, "/")
    name = os.path.relpath(repo, modules).replace(os.sep, "/")
    return f"{name} (no tree, git directory {repo})"


def unsaved(git: Git, path: str, git_dir: str, gitlinks: str, fetch: bool = True) -> str | None:
    """Why removing the worktree at `path` could lose a submodule's work, or None where it cannot.

    Every repository's commits are proved before any tree is read. A nested submodule's commit
    then names itself, rather than showing as a change in the tree that pins it.
    """
    modules = os.path.join(git_dir, "modules")
    inner = embedded(path, modules, gitlinks)
    if inner is not None:
        return f"{inner} holds a repository embedded in the tree"
    repos = repositories(git_dir)
    for repo in repos:
        why = unsaved_commit(git, repo, label(git, repo, path, modules), fetch)
        if why is not None:
            return why
    for repo in repos:
        tree = working_tree(git, repo)
        if tree is None:
            continue
        flags = ("-uall", "--ignore-submodules=dirty")
        if status_split(git(tree, "status", "--porcelain", "-z", *flags).stdout)[0]:
            name = label(git, repo, path, modules)
            return f"submodule {name} has uncommitted changes, untracked files included"
        listing = git(tree, "ls-files", "-s", "-z").stdout
        inner = embedded(tree, os.path.join(repo, "modules"), listing)
        if inner is not None:
            return f"{inner} holds a repository embedded in the tree"
    return None


def unlink_read_only(func: Callable[..., object], path: str, exc: BaseException) -> None:
    """Remove a read-only file rmtree could not, as git's objects are on Windows, else re-raise.

    `local_review.py` has a handler of this name that swallows any other failure instead, since
    it runs in a `finally` that must not replace a result. A failure here must stop the removal.
    """
    if func is not os.unlink or not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)


def clear(git: Git, path: str, git_dir: str, gitlinks: str) -> None:
    """Delete each submodule's link and the worktree's `modules`, once `unsaved` found none.

    The git-ignored entries a populated submodule's tree holds are named first, since the
    worktree's removal deletes them.
    """
    modules = os.path.join(git_dir, "modules")
    for repo in repositories(git_dir):
        tree = working_tree(git, repo)
        out = git(tree, "status", "--porcelain", "-z", "--ignored=matching").stdout if tree else ""
        named = status_split(out)[1]
        note = f", deleting its git-ignored {', '.join(named)}" if named else ""
        name = label(git, repo, path, modules)
        print(f"  clearing submodule {name}, clean and contained in its remote{note}")
    try:
        for entry in gitlink_entries(path, gitlinks):
            os.unlink(entry)
        if os.path.isdir(modules):
            shutil.rmtree(modules, onexc=unlink_read_only)
    except OSError as exc:
        raise CleanupUnread(
            f"the submodule repositories in {modules} were not cleared: {exc}"
        ) from exc
