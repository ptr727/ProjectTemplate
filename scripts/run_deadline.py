"""A captured child run whose deadline holds on Windows, for the scripts beside this one.

This is a library module and has no command line. `subprocess.run` on Windows kills only the direct
child at its deadline, then waits with no bound for the pipes to close. A child of a launcher holds
them open, so that wait lasts as long as the stall. Git for Windows' `cmd\\git.exe` and an npm
`.cmd` shim are such launchers. Here the tree is killed and the final collection is bounded.

Output decodes here, in the caller's thread, because text mode decodes on a reader thread on
Windows. A decode failure there prints a traceback and never reaches the caller.

The signal handler belongs to the calling script, per CODESTYLE.md "Interrupts in Python". This
module only holds a signal while the child starts, so that handler's raise reaches a bound child.
"""

from __future__ import annotations

import contextlib
import locale
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Iterator
from types import FrameType

KILL_GRACE_SECONDS = 5
HELD_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def kill_process_tree(process: subprocess.Popen) -> None:
    """Kill `process` and, on Windows, what it started, since a launcher's child outlives it alone."""
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
                timeout=KILL_GRACE_SECONDS,
            )
    process.kill()


@contextlib.contextmanager
def start_window() -> Iterator[None]:
    """Hold SIGINT and SIGTERM while a child starts, then hand a held one to the caller's handler.

    A handler that raises inside `Popen` unwinds past a child already started, so nothing kills it.
    Only a Python handler raises, so a signal ignored or left to its default action is not held.
    Only the main thread runs a Python handler, and only it may install one. So a call from any
    other thread holds nothing, and needs no hold. Each handler is put back even when a signal
    lands between two of the swaps. A held signal reaches its handler only once all are back.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    held: list[int] = []

    def hold(signum: int, frame: FrameType | None) -> None:
        """Record the first signal, returning at once from a later one, which can start in here."""
        if held or (frame is not None and frame.f_code is hold.__code__):
            return
        held.append(signum)

    handlers: dict[int, Callable[[int, FrameType | None], object]] = {}
    try:
        with contextlib.ExitStack() as restore:
            for signum in HELD_SIGNALS:
                handler = signal.getsignal(signum)
                if callable(handler):
                    handlers[signum] = handler
                    restore.callback(signal.signal, signum, handler)
                    signal.signal(signum, hold)
            yield
    finally:
        if held:
            handlers[held[0]](held[0], None)


def run_with_deadline(
    argv: list[str],
    timeout: float,
    *,
    text: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
    **popen,
) -> subprocess.CompletedProcess:
    """Run `argv` captured, raising `TimeoutExpired` close to `timeout` seconds.

    `text`, `encoding`, and `errors` mean what they mean to `subprocess.run`, newline translation
    included, and with none of them the output stays bytes. Stderr is captured unless `popen` names
    another `stderr`. Every other keyword goes to `subprocess.Popen` as it is. A timeout or an
    interrupt kills and reaps the child, as `subprocess.run` does. An interrupt landing while the
    child starts is held until `process` is bound, so the kill still reaches it.
    """
    popen.setdefault("stderr", subprocess.PIPE)
    process: subprocess.Popen | None = None
    try:
        with start_window():
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, **popen)
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException as error:
        if process is not None:
            kill_process_tree(process)
            if isinstance(error, subprocess.TimeoutExpired):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.communicate(timeout=KILL_GRACE_SECONDS)
            process.wait()
        raise
    if text or encoding is not None or errors is not None:
        stdout, stderr = (_decoded(s, encoding, errors) for s in (stdout, stderr))
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _decoded(data: bytes | None, encoding: str | None, errors: str | None) -> str | None:
    """`data` as text mode would read it, None where the stream was not captured."""
    if data is None:
        return None
    decoded = data.decode(encoding or locale.getpreferredencoding(False), errors or "strict")
    return decoded.replace("\r\n", "\n").replace("\r", "\n")
