#!/usr/bin/env python3
"""Check or regenerate Markdown Tables of Contents, byte-for-byte as the VS Code extension does.

Measures the repository in the current working directory, not the hub this script lives in.
With no path it reads each tracked `*.md` file that carries a Table of Contents heading.
It reads the root README.md as well, whether that carries one or not.

- `--check` prints `path:line: message` for each finding and exits 1 when there is one.
- `--fix` rewrites the omit markers and each stale list in place, keeping the file's line endings
  and byte order mark. It exits 1 when a finding remains.

The levels listed come from `markdown.extension.toc.levels` in the root `*.code-workspace` file,
`2..3` where it sets none.

On SIGINT or SIGTERM it stops, prints one line naming the signal, and ends by that signal.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import FrameType, ModuleType

CORE = (
    Path(__file__).resolve().parents[1] / ".github" / "actions" / "prose-gate" / "markdown_toc.py"
)


def load_core() -> ModuleType:
    """The action-owned core, loaded by path since this script shares its module name."""
    spec = importlib.util.spec_from_file_location("markdown_toc_core", CORE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {CORE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git_lines(*args: str) -> list[str] | None:
    """Output lines of a git command in the working directory, or None where it fails."""
    done = subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", check=False
    )
    return done.stdout.split("\n")[:-1] if done.returncode == 0 else None


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="markdown_toc.py",
        description="Check or regenerate Markdown Tables of Contents in the current repository.",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report findings, the default")
    mode.add_argument(
        "--fix", action="store_true", help="rewrite omit markers and stale lists in place"
    )
    ap.add_argument("paths", nargs="*", help="files to read, default every tracked *.md file")
    return ap


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    core = load_core()
    top = git_lines("rev-parse", "--show-toplevel")
    if not top:
        print("markdown_toc.py: not inside a git repository.", file=sys.stderr)
        return 2
    root = Path(top[0]).resolve()
    levels = core.repo_levels(root)
    if args.paths:
        paths = [Path(p) for p in args.paths]
    else:
        listed = git_lines("ls-files", "--full-name", "*.md") or []
        paths = [root / p for p in listed if (root / p).is_file()]
    status = 0
    for path in paths:
        try:
            data = path.read_bytes()
            data.removeprefix(core.BOM).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"{path}: cannot read: {exc}", file=sys.stderr)
            status = 2
            continue
        require = path.resolve() == root / "README.md"
        has_toc = core.toc_index(core.headings(core.split(data)[0])) is not None
        if not has_toc and not require and not args.paths:
            continue
        if args.fix:
            fixed = core.fix(data, levels)
            if fixed != data:
                path.write_bytes(fixed)
                data = fixed
        shown = os.path.relpath(path)
        for finding in core.check(data, levels, require):
            print(f"{shown}:{finding.line}: {finding.message}")
            status = status or 1
    return status


received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so both signals unwind one path.

    A later signal is passed over, since it would cut the unwinding short.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


def run(argv: list[str]) -> int | signal.Signals:
    """Run main, returning its status, or the signal that interrupted it."""
    signal.signal(signal.SIGTERM, on_signal)
    # A SIGINT inherited as ignored, as a background child's is, stays ignored.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main(argv)
    except KeyboardInterrupt:
        signum = signal.Signals(received[0] if received else signal.SIGINT)
        print(f"markdown_toc.py: interrupted by {signum.name}.", file=sys.stderr)
        return signum


def reraise(signum: signal.Signals) -> None:
    """End this process by `signum`, so a caller sees the signal rather than an exit status."""
    with contextlib.suppress(OSError):
        sys.stdout.flush()
        sys.stderr.flush()
    if sys.platform == "win32":
        sys.exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    sys.exit(128 + signum)


if __name__ == "__main__":
    status_code = run(sys.argv[1:])
    if isinstance(status_code, signal.Signals):
        reraise(status_code)
    sys.exit(status_code)
