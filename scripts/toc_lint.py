#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2"]
# ///
"""Check or regenerate Markdown Tables of Contents, byte-for-byte as the VS Code extension does.

Measures the repository in the current working directory, not the hub this script lives in.
With no path it reads each tracked `*.md` file that carries a Table of Contents heading.
It reads the root README.md as well, whether that carries one or not.

- `--check` prints `path:line: message` for each finding and exits 1 when there is one.
- `--fix` rewrites the omit markers and the first list of in-page links under the heading in place.
  It removes a later such list and keeps the file's line endings and byte order mark.
  It exits 1 when a finding remains.

The levels listed come from `markdown.extension.toc.levels` in the root `*.code-workspace` file,
`2..3` where it sets none.

It needs markdown-it-py, so under a plain `python3` without it the run re-executes itself through
`uv run --no-project --script`. Help and an unknown argument are answered before that.

On SIGINT or SIGTERM it stops, prints one line naming the signal, and ends by that signal.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType, ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from markdown_toc import Finding, Heading

CORE = (
    Path(__file__).resolve().parents[1] / ".github" / "actions" / "prose-gate" / "markdown_toc.py"
)
STOP_TIMEOUT = 10
HELD_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def load_core() -> ModuleType:
    """The action-owned core, loaded by path since the prose-gate action directory is not on `sys.path`."""
    spec = importlib.util.spec_from_file_location("markdown_toc_core", CORE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {CORE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def hold_signals() -> Iterator[None]:
    """Hold SIGINT and SIGTERM for the block, then hand a held one to the caller's handler.

    A handler raising inside `Popen` unwinds past a child already started, so nothing kills it.
    One raising inside a stop skips the kill. So each runs inside this hold.
    Only a Python handler raises, so a signal ignored or left to its default action is not held.
    Only the main thread runs a Python handler, and only it may install one. So a call from any
    other thread holds nothing, and needs no hold. The hold keeps the first signal it takes. One
    taken in the block reaches its handler once the block ends, before any handler is put back.
    One taken while the hold is swapped in, or while the handlers are put back, reaches it at once,
    with the frame it interrupted. The handler's raise replaces any exception already leaving the
    block. Its raise can land in a put-back, or between two. So the put-backs run a second time
    once the first run ends, by a raise or not. A record-first handler raises once, so the second
    run completes. A put-back is skipped where the hold no longer stands. A pending signal's
    handler runs before the swap, so a put-back whose swap replaced something other than the hold
    puts that back. So a change the caller's handler made stands.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    recorded: list[int] = []
    handlers: dict[int, Callable[[int, FrameType | None], object]] = {}
    passing = True
    taken = False

    def hold(signum: int, frame: FrameType | None) -> None:
        """Take the first signal, handing it on outside the block, and return from a later one."""
        nonlocal taken
        if taken or (frame is not None and frame.f_code is hold.__code__):
            return
        taken = True
        if passing:
            handlers[signum](signum, frame)
        else:
            recorded.append(signum)

    def put_back() -> None:
        """Put each handler back where the hold still stands, keeping a change made as it swaps."""
        for signum, handler in handlers.items():
            if signal.getsignal(signum) is hold:
                replaced = signal.signal(signum, handler)
                if replaced is not hold:
                    signal.signal(signum, replaced)

    try:
        for signum in HELD_SIGNALS:
            handler = signal.getsignal(signum)
            if callable(handler):
                handlers[signum] = handler
                signal.signal(signum, hold)
        passing = False
        try:
            yield
        finally:
            passing = True
            if recorded:
                handlers[recorded[0]](recorded[0], None)
    finally:
        try:
            put_back()
        finally:
            put_back()


def stop(child: subprocess.Popen[str] | subprocess.Popen[bytes], timeout: float) -> None:
    """Stop `child` with SIGTERM, kill it if it outlasts `timeout` seconds, and reap it.

    The stop runs inside `hold_signals`, so a first signal landing in it skips neither the kill nor
    the last wait. That signal reaches the caller's handler once the child is reaped. Its
    `KeyboardInterrupt` then replaces any exception the stop ran under. A child already reaped is
    left as it is. So a caller's `finally` calls this from a `try` whose own `finally` calls it
    again. A first signal raised as the first call starts, before its hold, leaves the second call
    to stop the child whole. That relies on the caller's record-first handler passing over every
    later signal.
    """
    with hold_signals():
        try:
            if child.returncode is None:
                child.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=timeout)
        finally:
            if child.returncode is None:
                child.kill()
                child.wait()


def run_child(cmd: list[str], capture: bool = True) -> subprocess.CompletedProcess[bytes]:
    """Run `cmd` to its end, capturing its output as bytes unless `capture` is off.

    While `Popen` starts the child, the handler only records a signal. It is raised once `child` is
    bound, or once `Popen` has failed. Raised inside `Popen`, it would unwind past a child already
    started, which nothing would stop.
    """
    pipe = subprocess.PIPE if capture else None
    child: subprocess.Popen[bytes] | None = None
    try:
        held.append(True)
        child = subprocess.Popen(cmd, stdout=pipe, stderr=pipe)
        held.clear()
        if received:
            raise KeyboardInterrupt
        stdout, stderr = child.communicate()
    finally:
        if child is None:
            held.clear()
            if received:
                raise KeyboardInterrupt
        else:
            try:
                stop(child, STOP_TIMEOUT)
            finally:
                with child:
                    stop(child, STOP_TIMEOUT)
    return subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)


def git_fields(*args: str) -> list[str]:
    """Output of a git command in the working directory split on NUL, raising where it fails.

    A name is decoded with surrogateescape, so a byte that is not UTF-8 still round-trips.
    """
    done = run_child(["git", *args])
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip() or f"exit {done.returncode}"
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return done.stdout.decode("utf-8", "surrogateescape").split("\0")[:-1]


def toplevel() -> Path | None:
    """The root of the repository the working directory is in, or None outside one."""
    done = run_child(["git", "rev-parse", "--show-toplevel"])
    if done.returncode != 0:
        return None
    return Path(done.stdout.decode("utf-8").strip()).resolve()


def rerun_under_uv(argv: list[str]) -> int:
    """Run this script again with its declared packages, for a host whose python3 lacks them."""
    uv = shutil.which("uv")
    if uv is None:
        print(
            "toc_lint.py: markdown-it-py and uv are both missing, so nothing ran.", file=sys.stderr
        )
        return 2
    script = str(Path(__file__).resolve())
    return run_child(
        [uv, "run", "--no-project", "--script", script, *argv], capture=False
    ).returncode


def shown_path(real: Path) -> str:
    """A resolved path relative to the resolved working directory, absolute where there is no relation."""
    try:
        return os.path.relpath(real, Path.cwd().resolve())
    except ValueError:
        return str(real)


def write_atomic(path: Path, data: bytes) -> None:
    """Replace a file's bytes through a sibling temporary file, so an interrupt never leaves it partial."""
    target = path.resolve()
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="toc_lint.py",
        description="Check or regenerate Markdown Tables of Contents in the current repository.",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report findings, the default")
    mode.add_argument(
        "--fix", action="store_true", help="rewrite omit markers and the stale list in place"
    )
    ap.add_argument("paths", nargs="*", help="files to read, default every tracked *.md file")
    return ap


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    if importlib.util.find_spec("markdown_it") is None:
        return rerun_under_uv(argv)
    core = load_core()
    root = toplevel()
    if root is None:
        print("toc_lint.py: not inside a git repository.", file=sys.stderr)
        return 2
    levels: tuple[int, int] = core.repo_levels(root)
    named: list[str] = args.paths
    if named:
        paths = [Path(p) for p in named]
    else:
        try:
            listed = git_fields("ls-files", "-z", "--full-name", "--", ":(top)*.md")
        except RuntimeError as exc:
            print(f"toc_lint.py: {exc}", file=sys.stderr)
            return 2
        paths = [root / p for p in listed if (root / p).is_file()]
        readme = root / "README.md"
        # An untracked root README is read too, since the root README owes a Table of Contents.
        if readme.is_file() and readme not in paths:
            paths.append(readme)
    status = 0
    for path in paths:
        try:
            data = path.read_bytes()
            data.removeprefix(core.BOM).decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"{path}: cannot read: {exc}", file=sys.stderr)
            status = 2
            continue
        real = Path(os.path.realpath(path.parent)) / path.name
        require = real == root / "README.md"
        lines: list[str] = core.split(data)[0]
        found: list[Heading] = core.headings(lines)
        has_toc: bool = core.toc_index(found) is not None
        if not has_toc and not require and not named:
            continue
        if args.fix:
            fixed: bytes = core.fix(data, levels)
            if fixed != data:
                try:
                    write_atomic(path, fixed)
                except OSError as exc:
                    print(f"{path}: cannot write: {exc}", file=sys.stderr)
                    status = 2
                    continue
                data = fixed
        shown = shown_path(real)
        findings: list[Finding] = core.check(data, levels, require)
        for finding in findings:
            print(f"{shown}:{finding.line}: {finding.message}")
            status = status or 1
    return status


held: list[bool] = []
received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so both signals unwind one path.

    A later signal is passed over, since it would cut the unwinding short.
    While `held` is set the signal is only recorded, and `run_child` raises it once the child is bound.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    if not held:
        raise KeyboardInterrupt


def run(argv: list[str]) -> int | signal.Signals:
    """Run main, returning its status, or the signal that interrupted it.

    Each interrupt write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signal.signal(signal.SIGTERM, on_signal)
    # A SIGINT inherited as ignored, as a background child's is, stays ignored.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main(argv)
    except KeyboardInterrupt:
        signum = signal.Signals(received[0] if received else signal.SIGINT)
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        with contextlib.suppress(OSError):
            print(f"toc_lint.py: interrupted by {signum.name}.", file=sys.stderr)
        with contextlib.suppress(OSError):
            sys.stderr.flush()
        return signum


def reraise(signum: signal.Signals) -> None:
    """End this process by `signum`, so a caller sees the signal rather than an exit status.

    Where the signal does not end it, as on Windows or as PID 1, it leaves through `os._exit`.
    A normal exit's shutdown flush would retry a write `run` gave up on, and exit 120.
    """
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


if __name__ == "__main__":
    status_code = run(sys.argv[1:])
    if isinstance(status_code, signal.Signals):
        reraise(status_code)
    sys.exit(status_code)
