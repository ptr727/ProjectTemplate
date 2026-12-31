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
from typing import TYPE_CHECKING, Any, overload

if TYPE_CHECKING:
    from typing import Literal

KILL_GRACE_SECONDS = 5
HELD_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def kill_process_tree(process: subprocess.Popen[bytes]) -> None:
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


def kill_and_reap(process: subprocess.Popen[bytes], error: BaseException) -> None:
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


@overload
def run_with_deadline(
    argv: list[str],
    timeout: float | None,
    *,
    text: bool = False,
    encoding: str,
    errors: str | None = None,
    **popen: Any,
) -> subprocess.CompletedProcess[str]: ...
@overload
def run_with_deadline(
    argv: list[str],
    timeout: float | None,
    *,
    text: bool = False,
    encoding: str | None = None,
    errors: str,
    **popen: Any,
) -> subprocess.CompletedProcess[str]: ...
@overload
def run_with_deadline(
    argv: list[str],
    timeout: float | None,
    *,
    text: Literal[True],
    encoding: str | None = None,
    errors: str | None = None,
    **popen: Any,
) -> subprocess.CompletedProcess[str]: ...
@overload
def run_with_deadline(
    argv: list[str],
    timeout: float | None,
    *,
    text: Literal[False] = False,
    encoding: None = None,
    errors: None = None,
    **popen: Any,
) -> subprocess.CompletedProcess[bytes]: ...
def run_with_deadline(
    argv: list[str],
    timeout: float | None,
    *,
    text: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
    **popen: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run `argv` captured, raising `TimeoutExpired` close to `timeout` seconds, or never for None.

    `text`, `encoding`, and `errors` mean what they mean to `subprocess.run`, newline translation
    included, and with none of them the output stays bytes. Stderr is captured unless `popen` names
    another `stderr`. Every other keyword goes to `subprocess.Popen` as it is. A timeout or an
    interrupt kills and reaps the child, as `subprocess.run` does. An interrupt landing while the
    child starts is held until `process` is bound, so the kill still reaches it. One landing while
    the child is killed is held until it is reaped, and then replaces the timeout.
    """
    popen.setdefault("stderr", subprocess.PIPE)
    process: subprocess.Popen[bytes] | None = None
    stdout: bytes | None
    stderr: bytes | None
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
        out, err = (_decoded(s, encoding, errors) for s in (stdout, stderr))
        return subprocess.CompletedProcess(argv, process.returncode, out, err)
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _decoded(data: bytes | None, encoding: str | None, errors: str | None) -> str | None:
    """`data` as text mode would read it, None where the stream was not captured."""
    if data is None:
        return None
    decoded = data.decode(encoding or locale.getpreferredencoding(False), errors or "strict")
    return decoded.replace("\r\n", "\n").replace("\r", "\n")
