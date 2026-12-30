"""The hub's `develop` tip as a second canonical, read where a carry may be ahead of `main`.

A repo registered on develop only is carried from develop, so a copy equal to the develop tip is no modification.
Only the tip is read, never develop's history, and every failure answers None so the caller keeps its `main`-only verdict.
"""

import functools
import subprocess
from pathlib import Path

REGULAR_FILE_MODES = ("100644", "100755")
ABSENT = "absent"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )


def fetch(root: Path, branch: str) -> tuple[str, None] | tuple[None, str]:
    """`(sha, error)` for `origin/<branch>`, fetched into its own remote-tracking ref and read from it, never from FETCH_HEAD.

    FETCH_HEAD is one file per checkout, so a concurrent fetch of another branch could replace it before it is read.
    """
    ref = f"refs/remotes/origin/{branch}"
    fetched = _git(root, "fetch", "-q", "origin", f"+refs/heads/{branch}:{ref}")
    if fetched.returncode != 0:
        return None, f"git fetch origin {branch} failed in {root}: {fetched.stderr.strip()}"
    resolved = _git(root, "rev-parse", "--verify", ref)
    if resolved.returncode != 0 or not resolved.stdout.strip():
        return None, f"git rev-parse {ref} failed in {root}: {resolved.stderr.strip()}"
    return resolved.stdout.strip(), None


def tree_blob(root: Path, rev: str, path: str) -> tuple[str, None] | tuple[None, str]:
    """`(sha, None)` for a regular file at `rev`, else `(None, reason)` where reason is ABSENT or says why it is unreadable.

    Read with ls-tree, since rev-parse would resolve a directory to a tree id as readily as a file to a blob id.
    """
    listed = _git(root, "ls-tree", rev, "--", path)
    if listed.returncode != 0:
        return None, f"unreadable ({listed.stderr.strip()})"
    entry = listed.stdout.strip()
    if not entry:
        return None, ABSENT
    mode, _, sha = entry.partition("\t")[0].split()
    return (
        (sha, None) if mode in REGULAR_FILE_MODES else (None, f"not a regular file (mode {mode})")
    )


@functools.cache
def rev(root: Path) -> str | None:
    """The `origin/develop` tip as a commit SHA, fetched once per run, or None where it cannot be fetched or resolved."""
    return fetch(root, "develop")[0]


@functools.cache
def blob_sha(root: Path, path: str) -> str | None:
    """The git blob identity of a regular file at the develop tip, or None where it is unreadable or absent."""
    tip = rev(root)
    return tree_blob(root, tip, path)[0] if tip else None


def absent(root: Path, path: str) -> bool:
    """True only where the develop tip was read and holds no such path, so a failed read never counts as a removal."""
    tip = rev(root)
    return tree_blob(root, tip, path)[1] == ABSENT if tip else False


@functools.cache
def text(root: Path, path: str) -> str | None:
    """The content of path at the develop tip, or None where it is unreadable or absent."""
    tip = rev(root)
    shown = _git(root, "show", f"{tip}:{path}") if tip else None
    return shown.stdout if shown and shown.returncode == 0 else None


def advisory(path: str, what: str = "matches the hub develop canonical") -> tuple[str, str]:
    """The ADVISORY finding for a carried file that is ahead of `main` because the hub's develop tip already differs."""
    return ("ADVISORY", f"{path} {what}, ahead of main - it clears at the next hub promotion")


def added_advisory(path: str) -> tuple[str, str]:
    """The ADVISORY for a target file the develop tip added under the source, so `main` does not hold it yet."""
    return advisory(path, "was added on hub develop")


def removed_advisory(path: str) -> tuple[str, str]:
    """The ADVISORY for a source file the develop tip removed, so `main` still holds it."""
    return advisory(path, "was removed on hub develop")
