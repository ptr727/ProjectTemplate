#!/usr/bin/env python3
"""Drive scripts/run_deadline.py's hold on a signal landing while the child starts.

A stand-in `Popen` takes the signal once it has a child to return, through whatever handler is
installed at that moment. The handler below stands in for a calling script's own, per CODESTYLE.md
"Interrupts in Python". The deadline and decoding cases live in tests/test_skills_install.py.

Run as `python3 tests/test_run_deadline.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import signal
import sys
import threading
import unittest
from pathlib import Path
from types import FrameType
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import run_deadline

received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """A calling script's handler: record the first signal and raise, passing over a later one."""
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


class StartWindowTests(unittest.TestCase):
    """A signal landing inside `Popen` is held until `process` is bound, so the kill reaches it."""

    def setUp(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        received.clear()
        self.addCleanup(received.clear)
        self.process = mock.Mock(pid=1)
        self.process.communicate.return_value = (b"", b"")
        self.process.returncode = 0

    def run_starting(self, start: mock.Mock) -> mock.Mock:
        """Run the helper with `start` as `Popen`, expecting the interrupt, and return the kill mock."""
        with (
            mock.patch.object(run_deadline.subprocess, "Popen", side_effect=start),
            mock.patch.object(run_deadline, "kill_process_tree") as kill,
            self.assertRaises(KeyboardInterrupt),
        ):
            run_deadline.run_with_deadline(["child"], 60)
        return kill

    def assert_handlers_restored(self, sigint: object) -> None:
        self.assertIs(on_signal, signal.getsignal(signal.SIGTERM))
        self.assertIs(sigint, signal.getsignal(signal.SIGINT))

    def test_a_signal_as_the_child_starts_still_kills_it(self) -> None:
        """Raised inside `Popen`, the signal would unwind with no `process` to kill.

        A SIGINT inherited as ignored is left ignored while the child starts.
        """
        signal.signal(signal.SIGINT, signal.SIG_IGN)

        def start(*_args: object, **_kwargs: object) -> mock.Mock:
            self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGINT))
            signal.raise_signal(signal.SIGTERM)
            return self.process

        kill = self.run_starting(mock.Mock(side_effect=start))
        kill.assert_called_once_with(self.process)
        self.process.wait.assert_called_once_with()
        self.process.communicate.assert_not_called()
        self.assertEqual([signal.SIGTERM], received)
        self.assert_handlers_restored(signal.SIG_IGN)

    def test_a_later_signal_starting_inside_the_hold_is_passed_over(self) -> None:
        """Python can run a later signal's handler at the first instruction of the first one's.

        The hold records the first signal, so that is the one the caller's handler is given.
        """

        def start(*_args: object, **_kwargs: object) -> mock.Mock:
            hold = signal.getsignal(signal.SIGTERM)
            assert callable(hold)

            def nest(frame: FrameType, event: str, _arg: object) -> None:
                if event == "call" and frame.f_code is hold.__code__:
                    sys.setprofile(None)
                    hold(signal.SIGINT, frame)

            sys.setprofile(nest)
            try:
                hold(signal.SIGTERM, None)
            finally:
                sys.setprofile(None)
            return self.process

        kill = self.run_starting(mock.Mock(side_effect=start))
        kill.assert_called_once_with(self.process)
        self.assertEqual([signal.SIGTERM], received)
        self.assert_handlers_restored(on_signal)

    def test_a_call_from_another_thread_holds_nothing_and_runs(self) -> None:
        """Only the main thread may install a handler, so a hold there would refuse the call."""
        seen: list[object] = []
        outcome: list[object] = []

        def start(*_args: object, **_kwargs: object) -> mock.Mock:
            seen.append(signal.getsignal(signal.SIGTERM))
            return self.process

        def call() -> None:
            try:
                outcome.append(run_deadline.run_with_deadline(["child"], 60).returncode)
            except ValueError as error:
                outcome.append(error)

        with mock.patch.object(run_deadline.subprocess, "Popen", side_effect=start):
            worker = threading.Thread(target=call)
            worker.start()
            worker.join(timeout=60)
        self.assertFalse(worker.is_alive(), "the call did not return")
        self.assertEqual([0], outcome)
        self.assertEqual([on_signal], seen)
        self.assert_handlers_restored(on_signal)


if __name__ == "__main__":
    unittest.main()
