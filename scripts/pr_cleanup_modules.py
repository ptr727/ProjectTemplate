"""Whether a worktree git keeps for a submodule can go with nothing lost, and its clearing.

This is a library module and has no command line. git's own `worktree remove` refuses a worktree
whose git directory holds a `modules` directory, and `git submodule deinit` keeps that directory.
So `pr_cleanup.py` proves each repository under it can go before it removes the worktree. A
repository can go once its working tree is clean, untracked files included. A remote-tracking ref
of one of its own remotes, read after a fetch, must also contain its `HEAD` and every branch. A
stash refuses as well. A gitlink whose `.git` entry is not a submodule's link into that directory
is an embedded repository, and it always refuses.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from pr_cleanup_rest import CleanupUnread

Git = Callable[..., subprocess.CompletedProcess[str]]


def repositories(git_dir: str) -> list[str]:
    """Every submodule repository under the worktree's `modules`, nested ones after their parent."""
    found: list[str] = []
    for top, dirs, files in os.walk(os.path.join(git_dir, "modules")):
        if "HEAD" in files and "objects" in dirs:
            found.append(top)
            dirs[:] = ["modules"] if "modules" in dirs else []
    return found


def linked_repository(entry: str) -> str | None:
    """The real path of the repository a `.git` link file names, or None where it is not one."""
    try:
        text = Path(entry).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    return os.path.realpath(
        os.path.join(os.path.dirname(entry), text.removeprefix("gitdir:").strip())
    )


def working_tree(git: Git, repo: str) -> str | None:
    """The populated working tree of the submodule repository `repo`, or None where it has none."""
    proc = git(repo, "--git-dir", repo, "config", "--get", "core.worktree", ok=(0, 1))
    tree = proc.stdout.strip()
    if not tree:
        return None
    tree = os.path.realpath(os.path.join(repo, tree))
    linked = linked_repository(os.path.join(tree, ".git"))
    return tree if linked == os.path.realpath(repo) else None


def ignored(git: Git, tree: str) -> tuple[bool, list[str]]:
    """Whether the submodule tree has changes, untracked files included, and its ignored entries."""
    out = git(tree, "status", "--porcelain", "-z", "-uall", "--ignored=matching").stdout
    entries = [e for e in out.split("\0") if e]
    named = [e[3:] for e in entries if e.startswith("!! ")]
    return len(named) < len(entries), named


def gitlink_entries(path: str, gitlinks: str) -> list[str]:
    """The `.git` entry at each gitlink path in the index listing `gitlinks`, where one exists."""
    paths = (e.partition("\t")[2] for e in gitlinks.split("\0") if e.startswith("160000 "))
    return [p for p in (os.path.join(path, g, ".git") for g in paths) if os.path.exists(p)]


def resolves(git: Git, repo: str, ref: str) -> bool:
    """Whether `ref` names a commit in the repository `repo`, an unborn `HEAD` naming none."""
    proc = git(repo, "--git-dir", repo, "rev-parse", "--verify", "--quiet", ref, ok=(0, 1))
    return bool(proc.stdout.strip())


def unsaved(git: Git, path: str, git_dir: str, gitlinks: str, fetch: bool = True) -> str | None:
    """Why removing the worktree at `path` could lose a submodule's work, or None where it cannot."""
    modules = os.path.realpath(os.path.join(git_dir, "modules"))
    for entry in gitlink_entries(path, gitlinks):
        linked = linked_repository(entry)
        if linked is None or not linked.startswith(modules + os.sep):
            return f"{os.path.dirname(entry)} holds a repository embedded in the tree"
    for repo in repositories(git_dir):
        name = os.path.relpath(repo, modules).replace(os.sep, "/")
        if not git(repo, "--git-dir", repo, "remote").stdout.split():
            return f"submodule {name} has no remote to prove its commits against"
        if fetch:
            proc = git(
                repo,
                "--git-dir",
                repo,
                "fetch",
                "--all",
                "--prune",
                "--quiet",
                ok=tuple(range(256)),
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            if proc.returncode != 0:
                return f"submodule {name} could not be fetched: {proc.stderr.strip()}"
        if resolves(git, repo, "refs/stash"):
            return f"submodule {name} holds a stash"
        refs = ["--branches", *(["HEAD"] if resolves(git, repo, "HEAD") else [])]
        lost = git(repo, "--git-dir", repo, "rev-list", "-n1", *refs, "--not", "--remotes").stdout
        if lost.strip():
            return f"submodule {name} holds {lost.strip()}, which no remote-tracking ref contains"
        tree = working_tree(git, repo)
        if tree is not None and ignored(git, tree)[0]:
            return f"submodule {name} has uncommitted changes, untracked files included"
    return None


def unlink_read_only(func: Callable[..., object], path: str, exc: BaseException) -> None:
    """Remove a read-only file rmtree could not, as git's objects are on Windows, else re-raise."""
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
        named = ignored(git, tree)[1] if tree is not None else []
        note = f", deleting its git-ignored {', '.join(named)}" if named else ""
        name = os.path.relpath(repo, modules).replace(os.sep, "/")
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
