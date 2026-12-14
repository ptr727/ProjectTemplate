"""The shared SIGINT and SIGTERM path for the scripts beside this one, per CODESTYLE.md "Interrupts in Python".

This is a library module and has no command line. A script calls `run` with its name and its main, then
passes the result to `exit_with`. A script whose handler must differ keeps its own `on_signal`, and
uses `announce` and `exit_with` here. `docker_lint.py`, `enable_hooks.py`, and `toc_lint.py` keep
their own copies, since a carrying repository fetches each of them with no sibling beside it.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
from collections.abc import Callable
from types import FrameType
from typing import NoReturn

received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal in `received` and raise KeyboardInterrupt, so both unwind one path.

    A later signal is passed over, since it would cut the unwinding short. One is the SIGTERM that
    `uv run` forwards to a process group the terminal's SIGINT already reached.
    A later signal can start inside this handler, so a call from this frame returns too.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


def announce(name: str, recorded: list[int]) -> signal.Signals:
    """Print the one interrupt line for the first signal in `recorded`, and return that signal.

    A KeyboardInterrupt with nothing recorded is a SIGINT the default handler raised.
    Each interrupt write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signum = signal.Signals(recorded[0] if recorded else signal.SIGINT)
    with contextlib.suppress(OSError):
        sys.stdout.flush()
    with contextlib.suppress(OSError):
        print(f"{name}: interrupted by {signum.name}.", file=sys.stderr)
    with contextlib.suppress(OSError):
        sys.stderr.flush()
    return signum


def run(name: str, main: Callable[[], int]) -> int | signal.Signals:
    """Run `main`, returning its status, or the signal that interrupted it once the unwind ran.

    The unwind runs every `finally` the script holds, such as a child's stop or a lock's release.
    A SIGINT inherited as ignored, as a background child's is, stays ignored.
    The interrupt line names the script by `name`.
    """
    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main()
    except KeyboardInterrupt:
        return announce(name, received)


def reraise(signum: signal.Signals) -> NoReturn:
    """End this process by `signum`, so a caller sees the signal rather than an exit status.

    Where the signal does not end it, as on Windows or as PID 1, it leaves through `os._exit`.
    A normal exit's shutdown flush would retry a write `run` gave up on, and exit 120.
    """
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


def exit_with(status: int | signal.Signals) -> NoReturn:
    """End the process by the signal that `run` returned, or exit with its status."""
    if isinstance(status, signal.Signals):
        reraise(status)
    sys.exit(status)
