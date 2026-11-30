"""Whether a worktree git keeps for a submodule can go with nothing lost, and its clearing.

This is a library module and has no command line. git's own `worktree remove` refuses a worktree
whose git directory holds a `modules` directory, and `git submodule deinit` keeps that directory.
So `pr_cleanup.py` proves each repository under it can go before it removes the worktree. A
repository can go once its working tree is clean, untracked files included, with no stash and no
paused operation. Every commit its `HEAD` and its refs reach must also sit in a remote-tracking
ref of one of its own remotes, read after a fetch. A tag its remote also has is the remote's own.
A gitlink whose `.git` entry is not a submodule's link into that directory is an embedded
repository, and it always refuses, at any depth.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Callable

from pr_cleanup_rest import CleanupUnread
from pr_cleanup_tree import (
    ANY_EXIT_CODE,
    IN_PROGRESS,
    cleanup_admin,
    gitlink_entries,
    status_split,
)

Git = Callable[..., subprocess.CompletedProcess[str]]


def repositories(git_dir: str) -> list[str]:
    """Every submodule repository under the worktree's `modules`, nested ones after their parent."""
    found: list[str] = []
    for top, dirs, files in os.walk(os.path.join(git_dir, "modules")):
        if "HEAD" in files and "objects" in dirs:
            found.append(top)
            dirs[:] = ["modules"] if "modules" in dirs else []
    return found


def repo_read(git: Git, repo: str, *args: str, **kw: object) -> subprocess.CompletedProcess[str]:
    """One git call on the repository `repo` alone, its `core.worktree` overridden.

    A branch that removed the submodule leaves that setting naming a directory that is gone, and
    git then refuses every call that would honor it.
    """
    return git(repo, "--git-dir", repo, "--work-tree", repo, *args, **kw)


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


def remote_read(git: Git, repo: str, *args: str) -> subprocess.CompletedProcess[str]:
    """One git call in `repo` that reaches its remotes, failing rather than asking for a login."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return repo_read(git, repo, *args, ok=ANY_EXIT_CODE, env=env)


def local_tags(git: Git, repo: str, remotes: list[str]) -> list[str] | None:
    """The names of the tags of `repo` none of its remotes holds at the same object.

    None means a remote's tags could not be read.
    """
    held: set[str] = set()
    for remote in remotes:
        proc = remote_read(git, repo, "ls-remote", "--tags", remote)
        if proc.returncode != 0:
            return None
        held.update(line.replace("\t", " ") for line in proc.stdout.splitlines())
    fmt = "--format=%(objectname) %(refname)"
    tags = repo_read(git, repo, "for-each-ref", fmt, "refs/tags").stdout.splitlines()
    return [t.partition(" ")[2].removeprefix("refs/tags/") for t in tags if t not in held]


def unsaved_commit(git: Git, repo: str, name: str, fetch: bool) -> str | None:
    """Why the submodule repository `repo` could hold a commit no remote has, or None.

    A tag its remote holds counts as the remote's on both sides. Without `fetch` it reads the
    remote-tracking refs an earlier proof fetched and trusts the tags that proof read.
    """
    remotes = repo_read(git, repo, "remote").stdout.split()
    if not remotes:
        return f"submodule {name} has no remote to prove its commits against"
    tags: list[str] = []
    if fetch:
        proc = remote_read(git, repo, "fetch", "--all", "--prune", "--quiet")
        if proc.returncode != 0:
            return f"submodule {name} could not be fetched: {proc.stderr.strip()}"
        read = local_tags(git, repo, remotes)
        if read is None:
            return f"submodule {name} could not list its remotes' tags"
        tags = read
    if repo_read(git, repo, "for-each-ref", "refs/stash").stdout.strip():
        return f"submodule {name} holds a stash"
    if any(os.path.exists(os.path.join(repo, n)) for n in IN_PROGRESS):
        return f"submodule {name} has a rebase, am, merge, cherry-pick, revert, or bisect paused"
    mine = ("--exclude=refs/tags/*", "--all", *(f"refs/tags/{t}" for t in tags))
    theirs = ("--remotes", *(f"--exclude={t}" for t in tags), "--tags")
    lost = repo_read(git, repo, "rev-list", "-n1", *mine, "--not", *theirs).stdout.strip()
    if lost:
        return f"submodule {name} holds {lost}, which no remote-tracking ref contains"
    return None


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
        why = unsaved_commit(git, repo, os.path.relpath(repo, modules).replace(os.sep, "/"), fetch)
        if why is not None:
            return why
    for repo in repos:
        tree = working_tree(git, repo)
        if tree is None:
            continue
        flags = ("-uall", "--ignored=matching", "--ignore-submodules=none")
        if status_split(git(tree, "status", "--porcelain", "-z", *flags).stdout)[0]:
            name = os.path.relpath(repo, modules).replace(os.sep, "/")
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
