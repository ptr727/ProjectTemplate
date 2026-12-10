"""The hub's `develop` tip as a second canonical, read where a carry may be ahead of `main`.

A repo registered on develop only is carried from develop, so a copy equal to the develop tip is no modification.
Only the tip is read, never develop's history, and every failure answers None so the caller keeps its `main`-only verdict.
"""

import functools
import subprocess

REGULAR_FILE_MODES = ("100644", "100755")


def _git(root, *args):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        check=False,
    )


@functools.cache
def rev(root):
    """The `origin/develop` tip as a commit SHA, fetched once per run, or None where it cannot be fetched or resolved."""
    if _git(root, "fetch", "-q", "origin", "develop").returncode != 0:
        return None
    resolved = _git(root, "rev-parse", "FETCH_HEAD")
    return (resolved.stdout.strip() or None) if resolved.returncode == 0 else None


@functools.cache
def blob_sha(root, path):
    """The git blob identity of a regular file at the develop tip, or None where it is unreadable or absent."""
    tip = rev(root)
    listed = _git(root, "ls-tree", tip, "--", path) if tip else None
    entry = listed.stdout.strip() if listed and listed.returncode == 0 else ""
    if not entry:
        return None
    mode, _, sha = entry.partition("\t")[0].split()
    return sha if mode in REGULAR_FILE_MODES else None


@functools.cache
def text(root, path):
    """The content of path at the develop tip, or None where it is unreadable or absent."""
    tip = rev(root)
    shown = _git(root, "show", f"{tip}:{path}") if tip else None
    return shown.stdout if shown and shown.returncode == 0 else None


def advisory(path):
    """The ADVISORY finding for a carried file that matches the develop canonical ahead of `main`."""
    return (
        "ADVISORY",
        f"{path} matches the hub develop canonical, ahead of main - it clears at the next hub promotion",
    )
