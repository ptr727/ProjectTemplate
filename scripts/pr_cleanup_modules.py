"""Whether a worktree git keeps for a submodule can go with nothing lost, and its clearing.

This is a library module and has no command line. git's own `worktree remove` refuses a worktree
whose git directory holds a `modules` directory, and `git submodule deinit` keeps that directory.
So `pr_cleanup.py` proves each repository under it can go before it removes the worktree. A
repository can go once `pr_cleanup_reach.py` finds no commit or state only it holds. Its working
tree must also be clean, untracked files included. A gitlink whose `.git` entry is not a
submodule's link into that directory is an embedded repository, and it always refuses, at any
depth. A prunable worktree never reaches this proof, since git run at a directory with no `.git`
reads the repository around it.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path

from pr_cleanup_reach import Git, repo_read, unsaved_commit
from pr_cleanup_rest import CleanupUnread
from pr_cleanup_tree import cleanup_admin, gitlink_entries, gitlink_paths, status_split


def loose_gitlink(tree: str, gitlinks: str) -> str | None:
    """The first gitlink path in `tree` holding files with no `.git` entry beside them, or None.

    No repository tracks such files, so no status lists them, and the removal deletes them.
    """
    for gitlink in gitlink_paths(gitlinks):
        full = os.path.normpath(os.path.join(tree, gitlink))
        if os.path.exists(os.path.join(full, ".git")) or not os.path.isdir(full):
            continue
        if any(name != ".git" for name in os.listdir(full)):
            return full
    return None


def worktree_admin(common: str, path: str) -> str | None:
    """The git directory under `common` recording the linked worktree at `path`, or None."""
    base = os.path.join(common, "worktrees")
    for name in os.listdir(base) if os.path.isdir(base) else []:
        try:
            text = Path(base, name, "gitdir").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if os.path.realpath(os.path.dirname(os.path.join(base, name, text))) == path:
            return os.path.join(base, name)
    return None


def orphaned(common: str, path: str) -> str | None:
    """The `modules` directory the missing worktree at `path` left in its git directory, or None."""
    admin = worktree_admin(common, path)
    held = os.path.join(admin, "modules") if admin is not None else ""
    return held if held and os.path.isdir(held) else None


def tree_status(git: Git, path: str, untracked: bool) -> tuple[bool, str]:
    """Whether the tree at `path` has changes, read without refreshing its index, and its note.

    With `untracked` the note names its git-ignored entries, a directory as one, since `git
    worktree remove` deletes those without asking. It is the clause a removal line carries.
    """
    flags = ("-uall", "--ignored=matching") if untracked else ("-uno",)
    out = git(path, "--no-optional-locks", "status", "--porcelain", "-z", *flags).stdout
    changed, ignored = status_split(out)
    return changed, f" deleting its git-ignored {', '.join(ignored)}" if ignored else ""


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


def stray(tree: str, modules: str, gitlinks: str) -> str | None:
    """Why a gitlink path in `tree` holds work outside every submodule repository, or None."""
    inner = embedded(tree, modules, gitlinks)
    if inner is not None:
        return f"{inner} holds a repository embedded in the tree"
    loose = loose_gitlink(tree, gitlinks)
    if loose is not None:
        return f"{loose} holds files no submodule repository tracks"
    return None


def unsaved(git: Git, path: str, git_dir: str, gitlinks: str, fetch: bool = True) -> str | None:
    """Why removing the worktree at `path` could lose a submodule's work, or None where it cannot.

    Every repository's commits are proved before any tree is read. A nested submodule's commit
    then names itself, rather than showing as a change in the tree that pins it.
    """
    modules = os.path.join(git_dir, "modules")
    why = stray(path, modules, gitlinks)
    if why is not None:
        return why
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
        why = stray(tree, os.path.join(repo, "modules"), git(tree, "ls-files", "-s", "-z").stdout)
        if why is not None:
            return why
    return None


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
            f" so once nothing holds them, delete {modules} and each submodule's .git link in"
            f' {path} by hand. Then run `git -C "{os.path.dirname(os.path.dirname(git_dir))}" worktree'
            f' remove "{path}"`, and run cleanup again'
        ) from exc
