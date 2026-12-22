"""The live processes standing in a worktree, which `pr_cleanup.py` keeps while one is there.

This is a library module and has no command line.
"""

from __future__ import annotations

import os
from pathlib import Path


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
