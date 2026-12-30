"""Build the throwaway repositories a submodule test needs, a library and the add of it.

Every git call inherits the caller's environment, so keeping the host's git configuration out stays
with the caller. The `file://` allowance rides the one command given it, and nothing is written to
the host's configuration.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

ALLOW_FILE = ("-c", "protocol.file.allow=always")
"""The git arguments that let one command clone or fetch a submodule from a local path."""


def _git(repo: str | os.PathLike[str], *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", os.fspath(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
    except subprocess.CalledProcessError as failed:
        failed.add_note(failed.stderr.strip())
        raise
    return done.stdout.strip()


def init_repository(path: str | os.PathLike[str]) -> None:
    """A new repository on `develop`, with a local identity and commit signing off."""
    subprocess.run(["git", "init", "-q", "-b", "develop", os.fspath(path)], check=True)
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "commit.gpgsign", "false")


def library_repository(path: str | os.PathLike[str], files: Mapping[str, str] | None = None) -> str:
    """A new repository holding `files` in one commit, to add as a submodule, returning that commit."""
    init_repository(path)
    for name, body in (files or {}).items():
        Path(path, name).write_text(body, encoding="utf-8")
        _git(path, "add", "--", name)
    _git(path, "commit", "-q", "--allow-empty", "-m", "library seed")
    return _git(path, "rev-parse", "HEAD")


def add_submodule(
    repo: str | os.PathLike[str], url: str | os.PathLike[str], path: str, *options: str
) -> None:
    """Run `git submodule add` of `url` at `path` in `repo`, raising with git's stderr on failure."""
    _git(repo, *ALLOW_FILE, "submodule", "add", *options, os.fspath(url), path)
