"""A stand-in `Popen` child, and the delivery of a signal through whatever handler is installed.

The tests of each child stop share these, so a signal lands at a known point with no timing
involved. `WINDOWS` names the points in a stop where a test can deliver the first signal, in the
order the stop reaches them. This module changes no import path, so importing it shadows nothing.
"""

from __future__ import annotations

import contextlib
import signal
import subprocess
import sys
from collections.abc import Iterator
from types import CodeType, FrameType
from typing import Self

KILLED = -9
TERMINATED = -15
WINDOWS = ("terminate", "timed-wait", "kill-check", "kill", "reap")


def deliver(signum: int) -> None:
    """Run the handler installed for `signum` now, as Python would at its next check."""
    handler = signal.getsignal(signum)
    assert callable(handler)
    handler(signum, None)


@contextlib.contextmanager
def signal_as_called(code: CodeType, signum: int = signal.SIGTERM) -> Iterator[None]:
    """Deliver a first `signum` as the first call running `code` starts, before its first line.

    Python runs a pending signal's handler at a call's first instruction, before any `try` in it.
    A profile hook makes that call's `call` event the point, so the order is fixed, not raced.
    """

    def enter(frame: FrameType, event: str, _arg: object) -> None:
        if event == "call" and frame.f_code is code:
            sys.setprofile(None)
            deliver(signum)

    sys.setprofile(enter)
    try:
        yield
    finally:
        sys.setprofile(None)


class FakeChild:
    """A live `Popen` stand-in that ignores SIGTERM unless told otherwise, recording each call.

    Where `signal_at` names one of `WINDOWS`, a first `signum` is delivered as that point starts.
    The kill check is the read of `returncode` that follows the expired timed wait. The timed wait
    times out unless the child ends on SIGTERM, and the untimed wait reaps it. A `wait_error` is
    raised by the first untimed wait instead, as a run's own wait failing.
    """

    def __init__(
        self,
        signal_at: str | None = None,
        signum: int = signal.SIGINT,
        ends_on_sigterm: bool = False,
        communicate: BaseException | None = None,
        wait_error: BaseException | None = None,
    ) -> None:
        self.signal_at = signal_at
        self.signum = signum
        self.ends_on_sigterm = ends_on_sigterm
        self.communicate_error = communicate
        self.wait_error = wait_error
        self.calls: list[str] = []
        self.code: int | None = None
        self.args = ["child"]
        self.pid = 1

    def at(self, point: str) -> None:
        if point == self.signal_at:
            self.signal_at = None
            deliver(self.signum)

    @property
    def returncode(self) -> int | None:
        if self.calls[-1:] == ["timed-wait"]:
            self.at("kill-check")
        return self.code

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.at("terminate")
        self.calls.append("terminate")

    def kill(self) -> None:
        self.at("kill")
        self.calls.append("kill")

    def wait(self, timeout: float | None = None) -> int | None:
        if timeout is None and self.wait_error is not None:
            error, self.wait_error = self.wait_error, None
            self.calls.append("wait")
            raise error
        if timeout is None:
            self.at("reap")
            self.calls.append("reap")
            if self.code is None:
                self.code = KILLED
            return self.code
        self.at("timed-wait")
        self.calls.append("timed-wait")
        if self.ends_on_sigterm:
            self.code = TERMINATED
            return self.code
        raise subprocess.TimeoutExpired(self.args, timeout)

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        self.calls.append("communicate")
        if self.communicate_error is not None:
            raise self.communicate_error
        self.code = 0
        return "", ""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.calls.append("close")
