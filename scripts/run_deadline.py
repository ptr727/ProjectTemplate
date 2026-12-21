"""A captured child run whose deadline holds on Windows, and the child stop the hub's scripts share.

This is a library module and has no command line. `subprocess.run` on Windows kills only the direct
child at its deadline, then waits with no bound for the pipes to close. A child of a launcher holds
them open, so that wait lasts as long as the stall. Git for Windows' `cmd\\git.exe` and an npm
`.cmd` shim are such launchers. Here the tree is killed and the final collection is bounded.

Output decodes here, in the caller's thread, because text mode decodes on a reader thread on
Windows. A decode failure there prints a traceback and never reaches the caller.

The signal handler belongs to the calling script, per CODESTYLE.md "Interrupts in Python". This
module holds a signal while a child starts and while it is stopped. So that handler's raise
neither loses a child nor skips its kill. `stop` is the one child stop the scripts beside this one
and the package-consume actions share. A script a carrying repository fetches alone cannot import
this module. So it keeps a copy of `hold_signals` and `stop`, which a test holds identical to these.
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
def hold_signals() -> Iterator[None]:
    """Hold SIGINT and SIGTERM for the block, then hand a held one to the caller's handler.

    A handler raising inside `Popen` unwinds past a child already started, so nothing kills it.
    One raising inside a stop skips the kill. So each runs inside this hold.
    Only a Python handler raises, so a signal ignored or left to its default action is not held.
    Only the main thread runs a Python handler, and only it may install one. So a call from any
    other thread holds nothing, and needs no hold. Each handler is put back even when a signal
    lands between two of the swaps. `signal.signal` runs a pending signal's handler before its
    swap, so a put-back that a raise there interrupts is made again. A put-back is skipped where
    the hold no longer stands, so a change the caller's handler made stands. A signal held in the
    block reaches its handler before any is put back. Where the caller's handlers share one
    record-first state, a later signal then finds the hold or a handler that has already recorded
    the first. One the hold records while they are put back reaches its handler once all are back.
    That handler's raise then replaces any exception already leaving the block.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    recorded: list[int] = []

    def hold(signum: int, frame: FrameType | None) -> None:
        """Record the first signal, returning at once from a later one, which can start in here."""
        if recorded or (frame is not None and frame.f_code is hold.__code__):
            return
        recorded.append(signum)

    def put_back(signum: int, handler: Callable[[int, FrameType | None], object]) -> None:
        """Put `handler` back where the hold still stands, again where a pending signal raised."""
        try:
            if signal.getsignal(signum) is hold:
                signal.signal(signum, handler)
        finally:
            if signal.getsignal(signum) is hold:
                signal.signal(signum, handler)

    handlers: dict[int, Callable[[int, FrameType | None], object]] = {}
    handed_off = False
    try:
        with contextlib.ExitStack() as restore:
            for signum in HELD_SIGNALS:
                handler = signal.getsignal(signum)
                if callable(handler):
                    handlers[signum] = handler
                    restore.callback(put_back, signum, handler)
                    signal.signal(signum, hold)
            try:
                yield
            finally:
                if recorded:
                    handed_off = True
                    handlers[recorded[0]](recorded[0], None)
    finally:
        if recorded and not handed_off:
            handlers[recorded[0]](recorded[0], None)


def stop(child: subprocess.Popen, timeout: float) -> None:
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


def kill_and_reap(process: subprocess.Popen, error: BaseException) -> None:
    """Kill `process` and what it started, then reap it, inside `hold_signals`.

    After a timeout the pipes are first collected for a bounded grace, as `subprocess.run` does.
    A process already reaped is left as it is, so the caller calls this twice, as it does `stop`.
    """
    with hold_signals():
        if process.returncode is None:
            kill_process_tree(process)
            if isinstance(error, subprocess.TimeoutExpired):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.communicate(timeout=KILL_GRACE_SECONDS)
            process.wait()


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
    child starts is held until `process` is bound, so the kill still reaches it. One landing while
    the child is killed is held until it is reaped, and then replaces the timeout.
    """
    popen.setdefault("stderr", subprocess.PIPE)
    process: subprocess.Popen | None = None
    try:
        with hold_signals():
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, **popen)
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException as error:
        if process is not None:
            try:
                kill_and_reap(process, error)
            finally:
                kill_and_reap(process, error)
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
