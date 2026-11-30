"""Whether a submodule repository holds a commit, or state, that no remote of its own has.

This is a library module and has no command line. `pr_cleanup_modules.py` asks it of each
submodule repository a worktree's `modules` directory holds, before that directory is deleted. A
repository holding a stash, a paused operation, or a linked worktree of its own refuses. So does
one with a commit only it holds. That is a commit its `HEAD`, that reflog, or its refs reach,
which no remote-tracking ref of its own remotes contains after a fetch. A tag its remote also
has is the remote's own.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable

from pr_cleanup_tree import ANY_EXIT_CODE, paused

Git = Callable[..., subprocess.CompletedProcess[str]]


def repo_read(git: Git, repo: str, *args: str, **kw: object) -> subprocess.CompletedProcess[str]:
    """One git call on the repository `repo` alone, its `core.worktree` overridden.

    A branch that removed the submodule leaves that setting naming a directory that is gone, and
    git then refuses every call that would honor it.
    """
    return git(repo, "--git-dir", repo, "--work-tree", repo, *args, **kw)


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


def own_commits(git: Git, repo: str, tags: list[str]) -> tuple[list[str], list[str]]:
    """The commits `repo` itself could hold, read before a fetch can prune any ref.

    The first list is every ref but the remote-tracking ones and the tags, and the tags in
    `tags`. The second is each commit its `HEAD` reflog names, which git keeps until the reflog
    expires.
    """
    fmt = "--format=%(objectname) %(refname)"
    refs = (r.partition(" ") for r in repo_read(git, repo, "for-each-ref", fmt).stdout.splitlines())
    local = set(tags)
    own = [
        oid
        for oid, _, ref in refs
        if not ref.startswith(("refs/remotes/", "refs/tags/"))
        or ref.removeprefix("refs/tags/") in local
    ]
    head = repo_read(git, repo, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).stdout
    if head.strip():
        own.append(head.strip())
    reflog = repo_read(git, repo, "rev-list", "-g", "HEAD").stdout.split() if head.strip() else []
    return list(dict.fromkeys(own)), list(dict.fromkeys(reflog))


def first_lost(git: Git, repo: str, own: list[str], tags: list[str]) -> str:
    """The first of `own`'s commits no remote-tracking ref or remote-held tag reaches, or empty.

    The commits go in on standard input, since a long reflog would pass Windows' limit on the
    length of a command line. The options stay on it, since git before 2.42 takes none there.
    """
    theirs = ["--remotes", *(f"--exclude={t}" for t in tags), "--tags"]
    with tempfile.TemporaryFile("w+", encoding="utf-8") as listing:
        listing.write("".join(f"{oid}\n" for oid in own))
        listing.seek(0)
        args = ("rev-list", "-n1", "--stdin", "--not", *theirs)
        return repo_read(git, repo, *args, stdin=listing).stdout.strip()


def tracked(git: Git, repo: str, remote: str) -> list[str]:
    """A refspec for each branch of `remote` that `repo` already tracks."""
    prefix = f"refs/remotes/{remote}/"
    refs = repo_read(git, repo, "for-each-ref", "--format=%(refname)", prefix).stdout.split()
    names = (r.removeprefix(prefix) for r in refs if r != f"{prefix}HEAD")
    return [f"+refs/heads/{n}:{prefix}{n}" for n in names]


def holder(git: Git, repo: str, lost: str) -> str:
    """The ref of `repo` that reaches the commit `lost`, or its `HEAD` where no ref does.

    Every ref but a remote-tracking one counts, a note or a replacement among them.
    """
    refs = repo_read(git, repo, "for-each-ref", "--contains", lost, "--format=%(refname)").stdout
    own = (r for r in refs.splitlines() if not r.startswith("refs/remotes/"))
    return next((r.removeprefix("refs/heads/").removeprefix("refs/tags/") for r in own), "HEAD")


def unsaved_commit(git: Git, repo: str, name: str, fetch: bool) -> str | None:
    """Why the submodule repository `repo` could hold a commit no remote has, or None.

    A tag its remote holds counts as the remote's. Without `fetch` it reads the remote-tracking
    refs an earlier proof fetched and trusts the tags that proof read. A shallow repository fetches
    only the branches it already tracks, which connects their new commits to the history it holds
    without downloading another branch's. The fetch names each
    remote's branches itself, so a refspec writing into `refs/tags` prunes nothing local. It
    leaves nested submodules alone, since each is fetched on its own turn after its snapshot.
    """
    remotes = repo_read(git, repo, "remote").stdout.split()
    if not remotes:
        return f"submodule {name} has no remote to prove its commits against"
    if repo_read(git, repo, "for-each-ref", "refs/stash").stdout.strip():
        return f"submodule {name} holds a stash"
    if paused(repo):
        return f"submodule {name} has a rebase, am, merge, cherry-pick, revert, or bisect paused"
    linked = os.path.join(repo, "worktrees")
    if os.path.isdir(linked) and os.listdir(linked):
        return f"submodule {name} has linked worktrees of its own"
    tags: list[str] = []
    if fetch:
        read = local_tags(git, repo, remotes)
        if read is None:
            return f"submodule {name} could not be fetched, its remotes' tags unread"
        tags = read
    own, reflog = own_commits(git, repo, tags)
    shallow = repo_read(git, repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    for remote in remotes if fetch else []:
        off = ("-c", "fetch.pruneTags=false", "-c", f"remote.{remote}.pruneTags=false")
        specs = tracked(git, repo, remote) if shallow else []
        specs = specs or [f"+refs/heads/*:refs/remotes/{remote}/*"]
        args = ("fetch", "--prune", "--quiet", "--no-recurse-submodules", remote, *specs)
        proc = remote_read(git, repo, *off, *args)
        if proc.returncode != 0:
            return f"submodule {name} could not be fetched: {proc.stderr.strip()}"
    lost = first_lost(git, repo, own, tags)
    reach = f"from {holder(git, repo, lost)}" if lost else ""
    if not lost:
        lost = first_lost(git, repo, reflog, tags)
        reach = "only from its HEAD reflog"
    if not lost:
        return None
    if shallow:
        return f"submodule {name} is shallow, so git cannot show that its remote holds {lost}"
    return f"submodule {name} holds {lost}, reached {reach}, which no remote-tracking ref contains"
