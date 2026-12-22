#!/usr/bin/env python3
"""Drive scripts/run_deadline.py's signal hold, as a child starts and as one is stopped or killed.

A stand-in child takes the signal from inside one of its own calls. It goes through whatever
handler is installed at that moment, so it lands at a known point with no timing involved. The
handlers below stand in for a calling script's own, per CODESTYLE.md "Interrupts in Python".
The deadline and decoding cases live in tests/test_skills_install.py.

Run as `python3 tests/test_run_deadline.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import ast
import signal
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import interrupt
import run_deadline
from fake_child import KILLED, TERMINATED, WINDOWS, FakeChild, deliver, signal_as_called

COPIES = (
    ".github/actions/prose-gate/prose_lint.py",
    "scripts/toc_lint.py",
    "scripts/enable_hooks.py",
)
COPIED = ("HELD_SIGNALS", "hold_signals", "stop")
STOP_SECONDS = 0.01

received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """A calling script's handler: record the first signal and raise, passing over a later one."""
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


def stop_as_a_caller_does(child: FakeChild) -> None:
    """The stop each caller's `finally` makes, called again from a `finally` of its own."""
    try:
        run_deadline.stop(child, STOP_SECONDS)  # type: ignore[arg-type]  # a stand-in child
    finally:
        run_deadline.stop(child, STOP_SECONDS)  # type: ignore[arg-type]  # a stand-in child


def definitions(relative: str) -> dict[str, str]:
    """The exact source of each copied definition in `relative`, its decorators included."""
    text = (ROOT / relative).read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    found: dict[str, str] = {}
    for node in ast.parse(text).body:
        names: list[str] = []
        if isinstance(node, ast.FunctionDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        for name in names:
            if name in COPIED:
                decorators = getattr(node, "decorator_list", [])
                start = min([node.lineno, *(d.lineno for d in decorators)])
                found[name] = "".join(lines[start - 1 : node.end_lineno])
    return found


class HandlerCase(unittest.TestCase):
    """Install `on_signal` for both signals, restoring what was there and clearing what it recorded."""

    def setUp(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        self.use(on_signal)
        for recorded in (received, interrupt.received):
            recorded.clear()
            self.addCleanup(recorded.clear)

    def use(self, handler: Callable[[int, FrameType | None], None]) -> None:
        self.handler = handler
        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    def assert_handlers_restored(self, sigint: object | None = None) -> None:
        self.assertIs(self.handler, signal.getsignal(signal.SIGTERM))
        self.assertIs(sigint or self.handler, signal.getsignal(signal.SIGINT))


class StartWindowTests(HandlerCase):
    """A signal landing inside `Popen` is held until `process` is bound, so the kill reaches it."""

    def setUp(self) -> None:
        super().setUp()
        self.process = mock.Mock(pid=1, returncode=None)

        def communicate(timeout: float | None = None) -> tuple[bytes, bytes]:
            self.process.returncode = 0
            return b"", b""

        def wait(timeout: float | None = None) -> int:
            self.process.returncode = KILLED
            return KILLED

        self.process.communicate.side_effect = communicate
        self.process.wait.side_effect = wait

    def run_starting(self, start: mock.Mock) -> mock.Mock:
        """Run the helper with `start` as `Popen`, expecting the interrupt, and return the kill mock."""
        with (
            mock.patch.object(run_deadline.subprocess, "Popen", side_effect=start),
            mock.patch.object(run_deadline, "kill_process_tree") as kill,
            self.assertRaises(KeyboardInterrupt),
        ):
            run_deadline.run_with_deadline(["child"], 60)
        return kill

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
        self.assert_handlers_restored()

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
        self.assert_handlers_restored()


class KillWindowTests(HandlerCase):
    """A first signal landing while a timed-out child is killed is held until the child is reaped."""

    def test_a_first_signal_as_the_first_kill_starts_leaves_the_second_call_to_kill(self) -> None:
        """Raised before the first call's hold, the signal leaves `run_with_deadline`'s second call.

        That call kills and reaps the timed-out child, and the signal still ends the run.
        """
        process = mock.Mock(pid=1, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired(["child"], 60)

        def wait(timeout: float | None = None) -> int:
            process.returncode = KILLED
            return KILLED

        process.wait.side_effect = wait
        with (
            mock.patch.object(run_deadline.subprocess, "Popen", return_value=process),
            mock.patch.object(run_deadline, "kill_process_tree") as kill,
            signal_as_called(run_deadline.kill_and_reap.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            run_deadline.run_with_deadline(["child"], 60)
        kill.assert_called_once_with(process)
        process.wait.assert_called_once_with()
        self.assertEqual([signal.SIGTERM], received)
        self.assert_handlers_restored()

    def test_a_first_signal_in_the_kill_is_raised_once_the_child_is_reaped(self) -> None:
        """Raised in the kill, the signal would leave the timed-out child unkilled and unreaped.

        Held, it reaches the caller once the child is reaped and replaces the timeout.
        """
        process = mock.Mock(pid=1, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired(["child"], 60)

        def wait(timeout: float | None = None) -> int:
            process.returncode = KILLED
            return KILLED

        process.wait.side_effect = wait
        for handler in (on_signal, interrupt.on_signal):
            with self.subTest(handler=handler.__module__):
                self.use(handler)
                received.clear()
                interrupt.received.clear()
                process.reset_mock(return_value=False, side_effect=False)
                process.returncode = None
                with (
                    mock.patch.object(run_deadline.subprocess, "Popen", return_value=process),
                    mock.patch.object(
                        run_deadline,
                        "kill_process_tree",
                        side_effect=lambda _process: deliver(signal.SIGINT),
                    ) as kill,
                    self.assertRaises(KeyboardInterrupt) as caught,
                ):
                    run_deadline.run_with_deadline(["child"], 60)
                kill.assert_called_once_with(process)
                process.wait.assert_called_once_with()
                self.assertIsInstance(caught.exception.__context__, subprocess.TimeoutExpired)
                recorded = received if handler is on_signal else interrupt.received
                self.assertEqual([signal.SIGINT], recorded)
                self.assert_handlers_restored()


class StopTests(HandlerCase):
    """A first signal landing anywhere in a stop still leaves the child killed and reaped.

    Each case runs under this file's handler and under `interrupt.on_signal`, the library route's.
    """

    def handlers(self) -> list[tuple[Callable[[int, FrameType | None], None], list[int]]]:
        return [(on_signal, received), (interrupt.on_signal, interrupt.received)]

    def test_a_first_signal_in_each_window_is_raised_once_the_child_is_reaped(self) -> None:
        """A raise in the kill check, after the timed wait expired, would skip the kill outright."""
        for handler, recorded in self.handlers():
            for window in WINDOWS:
                with self.subTest(handler=handler.__module__, window=window):
                    self.use(handler)
                    recorded.clear()
                    child = FakeChild(signal_at=window)
                    with self.assertRaises(KeyboardInterrupt):
                        stop_as_a_caller_does(child)
                    self.assertEqual(["terminate", "timed-wait", "kill", "reap"], child.calls)
                    self.assertEqual(KILLED, child.code)
                    self.assertEqual([signal.SIGINT], recorded)
                    self.assert_handlers_restored()

    def test_a_first_signal_as_the_hold_is_installed_leaves_the_second_call_to_stop(self) -> None:
        """The SIGTERM lands after SIGINT is swapped and before SIGTERM is, so the caller raises."""
        real = run_deadline.signal.signal
        swaps: list[int] = []

        def swap(signum: int, handler: object) -> object:
            previous = real(signum, handler)  # type: ignore[arg-type]  # passed through as given
            swaps.append(signum)
            if len(swaps) == 1:
                deliver(signal.SIGTERM)
            return previous

        child = FakeChild()
        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            self.assertRaises(KeyboardInterrupt),
        ):
            stop_as_a_caller_does(child)
        self.assertEqual(["terminate", "timed-wait", "kill", "reap"], child.calls)
        self.assertEqual([signal.SIGTERM], received)
        self.assert_handlers_restored()

    def test_a_first_signal_as_the_first_call_starts_leaves_the_second_call_to_stop(self) -> None:
        """Python runs a pending signal's handler at a call's first instruction, before any `try`."""
        child = FakeChild()
        with (
            signal_as_called(run_deadline.stop.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            stop_as_a_caller_does(child)
        self.assertEqual(["terminate", "timed-wait", "kill", "reap"], child.calls)
        self.assertEqual([signal.SIGTERM], received)
        self.assert_handlers_restored()

    def test_a_signal_held_by_a_stop_under_another_error_replaces_that_error(self) -> None:
        """The signal decides how the script ends, and the error it replaced stays its context."""
        child = FakeChild(signal_at="kill-check")
        with self.assertRaises(KeyboardInterrupt) as caught:
            try:
                raise RuntimeError("the run failed")
            finally:
                stop_as_a_caller_does(child)
        self.assertIsInstance(caught.exception.__context__, RuntimeError)
        self.assertEqual(KILLED, child.code)
        self.assert_handlers_restored()

    def test_a_later_signal_in_a_stop_on_the_interrupt_unwind_is_passed_over(self) -> None:
        """A stop the first signal started finishes whole, and that signal's exception goes on."""
        first = KeyboardInterrupt()
        child = FakeChild(signal_at="timed-wait", signum=signal.SIGTERM)
        with self.assertRaises(KeyboardInterrupt) as caught:
            try:
                received.append(signal.SIGINT)
                raise first
            finally:
                stop_as_a_caller_does(child)
        self.assertIs(first, caught.exception)
        self.assertEqual(["terminate", "timed-wait", "kill", "reap"], child.calls)
        self.assertEqual([signal.SIGINT], received)
        self.assert_handlers_restored()

    def test_with_no_signal_a_child_ending_on_sigterm_is_not_killed(self) -> None:
        child = FakeChild(ends_on_sigterm=True)
        stop_as_a_caller_does(child)
        self.assertEqual(["terminate", "timed-wait"], child.calls)
        self.assertEqual(TERMINATED, child.code)
        self.assertEqual([], received)
        self.assert_handlers_restored()

    def test_with_no_signal_a_child_outlasting_sigterm_is_killed_and_nothing_raised(self) -> None:
        child = FakeChild()
        stop_as_a_caller_does(child)
        self.assertEqual(["terminate", "timed-wait", "kill", "reap"], child.calls)
        self.assertEqual([], received)
        self.assert_handlers_restored()

    def test_a_reaped_child_is_left_as_it_is(self) -> None:
        child = FakeChild()
        child.code = 0
        stop_as_a_caller_does(child)
        self.assertEqual([], child.calls)

    @unittest.skipIf(sys.platform == "win32", "Windows cannot ignore SIGTERM in a child")
    def test_a_real_child_ignoring_sigterm_is_killed_when_the_signal_follows_the_wait(self) -> None:
        """The child says it is ready only once it ignores SIGTERM, so the timed wait must expire."""
        ignore = (
            "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "sys.stdout.write('ready\\n'); sys.stdout.flush(); time.sleep(600)"
        )
        child = subprocess.Popen([sys.executable, "-c", ignore], stdout=subprocess.PIPE)
        self.addCleanup(child.kill)
        with child:
            assert child.stdout is not None
            self.assertEqual(b"ready\n", child.stdout.readline())
            real_wait = child.wait

            def wait(timeout: float | None = None) -> int:
                try:
                    return real_wait(timeout)
                except subprocess.TimeoutExpired:
                    signal.raise_signal(signal.SIGINT)
                    raise

            with (
                mock.patch.object(child, "wait", side_effect=wait),
                self.assertRaises(KeyboardInterrupt),
            ):
                try:
                    run_deadline.stop(child, 0.2)
                finally:
                    run_deadline.stop(child, 0.2)
        self.assertEqual(-signal.SIGKILL, child.returncode)
        self.assertEqual([signal.SIGINT], received)
        self.assert_handlers_restored()


class HoldTests(HandlerCase):
    """The first signal the hold records is the one the caller's handler is given.

    Most cases deliver a signal as the hold or a caller's handler is swapped in, through a stand-in swap.
    """

    def hold_with_signal_as_put_back(self, signum: int, held: int | None) -> None:
        """A swap delivering `signum` as a handler is put back, after `held` lands in the block."""
        real = run_deadline.signal.signal

        def swap(swapped: int, handler: object) -> object:
            previous = real(swapped, handler)  # type: ignore[arg-type]  # passed through as given
            if handler is self.handler:
                deliver(signum)
            return previous

        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            if held is not None:
                deliver(held)

    def test_a_later_signal_as_the_handlers_are_put_back_leaves_the_first_reported(self) -> None:
        """The held SIGINT reaches the caller's handler before any is put back.

        A SIGTERM then finds either the hold or a handler that has already recorded the SIGINT. One
        is the SIGTERM that `uv run` forwards to a process group a Ctrl-C already reached.
        """
        for handler, recorded in [(on_signal, received), (interrupt.on_signal, interrupt.received)]:
            with self.subTest(handler=handler.__module__):
                self.use(handler)
                recorded.clear()
                with self.assertRaises(KeyboardInterrupt):
                    self.hold_with_signal_as_put_back(signal.SIGTERM, signal.SIGINT)
                self.assertEqual([signal.SIGINT], recorded)
                self.assert_handlers_restored()

    def two_signals_as_swapped(self, fired: list[int], *, installing: bool) -> None:
        """Run an empty block, delivering two signals at the first swap that installs or puts back.

        Right after that swap, the signal swapped and the other one stand on different handlers.
        The one on the hold is delivered first, then the one on the caller's handler, and `fired`
        notes the first.
        """
        real = run_deadline.signal.signal

        def swap(swapped: int, handler: object) -> object:
            previous = real(swapped, handler)  # type: ignore[arg-type]  # passed through as given
            if (handler is not self.handler) is installing and not fired:
                other = signal.SIGTERM if swapped == signal.SIGINT else signal.SIGINT
                first, later = (swapped, other) if installing else (other, swapped)
                fired.append(first)
                try:
                    deliver(first)
                finally:
                    deliver(later)
            return previous

        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            self.assertFalse(installing, "the block ran though the install raised")

    def test_a_first_signal_as_the_hold_is_installed_is_reported_over_a_later_one(self) -> None:
        """One signal has the hold and the other the caller's handler, and the first reaches it.

        The hold hands its signal on at once, so the raise unwinds the install, every swap made is
        put back, and the block never runs. The later signal, on the caller's handler, is passed over.
        """
        for handler, recorded in [(on_signal, received), (interrupt.on_signal, interrupt.received)]:
            with self.subTest(handler=handler.__module__):
                self.use(handler)
                recorded.clear()
                fired: list[int] = []
                with self.assertRaises(KeyboardInterrupt):
                    self.two_signals_as_swapped(fired, installing=True)
                self.assertEqual(fired, recorded)
                self.assert_handlers_restored()

    def test_a_first_signal_as_the_handlers_are_put_back_is_reported_over_a_later_one(
        self,
    ) -> None:
        """With nothing held in the block, a signal the hold takes as the handlers are put back wins.

        One signal's handler is back and the other's is still the hold. The hold hands its signal on
        at once, and its raise lands inside the put-backs, which still all complete. A later
        signal, on the handler already back, is passed over.
        """
        for handler, recorded in [(on_signal, received), (interrupt.on_signal, interrupt.received)]:
            with self.subTest(handler=handler.__module__):
                self.use(handler)
                recorded.clear()
                fired: list[int] = []
                with self.assertRaises(KeyboardInterrupt):
                    self.two_signals_as_swapped(fired, installing=False)
                self.assertEqual(fired, recorded)
                self.assert_handlers_restored()

    def signal_inside_the_caller_as_swapped(self, fired: list[int], *, installing: bool) -> None:
        """Run an empty block, landing the hold's signal inside the caller's at the first such swap.

        Right after that swap, one signal has the caller's handler and the other has the hold. The
        caller's is delivered first, and `fired` notes it. The hold's lands as the caller's handler
        starts, before it records anything, given that handler's frame as Python gives it.
        """
        real = run_deadline.signal.signal
        later: list[int] = []

        def enter(frame: FrameType, event: str, _arg: object) -> None:
            if event == "call" and frame.f_code is getattr(self.handler, "__code__", None):
                sys.setprofile(None)
                hold = signal.getsignal(later[0])
                assert callable(hold)
                hold(later[0], frame)

        def swap(swapped: int, handler: object) -> object:
            previous = real(swapped, handler)  # type: ignore[arg-type]  # passed through as given
            if (handler is not self.handler) is installing and not fired:
                other = signal.SIGTERM if swapped == signal.SIGINT else signal.SIGINT
                first, on_hold = (other, swapped) if installing else (swapped, other)
                fired.append(first)
                later.append(on_hold)
                sys.setprofile(enter)
                try:
                    deliver(first)
                finally:
                    sys.setprofile(None)
            return previous

        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            pass

    def test_a_signal_the_hold_takes_inside_the_caller_s_handler_is_passed_over(self) -> None:
        """The hold hands its signal on with the frame it interrupted, so the caller's check holds.

        A signal reaching the caller's handler first is the one reported, in both windows. Given no
        frame, the handler would record the hold's later signal before its own.
        """
        for installing in (True, False):
            for handler, recorded in [
                (on_signal, received),
                (interrupt.on_signal, interrupt.received),
            ]:
                with self.subTest(installing=installing, handler=handler.__module__):
                    self.use(handler)
                    recorded.clear()
                    fired: list[int] = []
                    with self.assertRaises(KeyboardInterrupt):
                        self.signal_inside_the_caller_as_swapped(fired, installing=installing)
                    self.assertEqual(fired, recorded)
                    self.assert_handlers_restored()

    def signal_as_the_hold_hands_on(self, fired: list[int], *, installing: bool) -> None:
        """Run an empty block, landing the caller's signal in the hold's hand-off at the first such swap.

        The hold's signal is delivered first, and `fired` notes it. The other lands at the
        first call the hold makes, whichever that is, given the frame Python would give.
        """
        real = run_deadline.signal.signal
        later: list[int] = []

        def enter(frame: FrameType, event: str, _arg: object) -> None:
            caller = frame.f_back if event == "call" else frame if event == "c_call" else None
            if caller is not None and caller.f_code.co_name == "hold":
                sys.setprofile(None)
                handler = signal.getsignal(later[0])
                assert callable(handler)
                fired.append(later[0])
                handler(later[0], frame)

        def swap(swapped: int, handler: object) -> object:
            previous = real(swapped, handler)  # type: ignore[arg-type]  # passed through as given
            if (handler is not self.handler) is installing and not fired:
                other = signal.SIGTERM if swapped == signal.SIGINT else signal.SIGINT
                first, on_caller = (swapped, other) if installing else (other, swapped)
                fired.append(first)
                later.append(on_caller)
                sys.setprofile(enter)
                try:
                    deliver(first)
                finally:
                    sys.setprofile(None)
            return previous

        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            pass

    def test_a_signal_on_the_caller_s_handler_as_the_hold_hands_on_is_passed_over(self) -> None:
        """The hold calls the caller's handler itself, so no later signal is recorded in between."""
        for installing in (True, False):
            for handler, recorded in [
                (on_signal, received),
                (interrupt.on_signal, interrupt.received),
            ]:
                with self.subTest(installing=installing, handler=handler.__module__):
                    self.use(handler)
                    recorded.clear()
                    fired: list[int] = []
                    with self.assertRaises(KeyboardInterrupt):
                        self.signal_as_the_hold_hands_on(fired, installing=installing)
                    self.assertEqual(2, len(fired))
                    self.assertEqual(fired[:1], recorded)
                    self.assert_handlers_restored()

    def test_a_put_back_a_pending_signal_interrupts_is_made_again(self) -> None:
        """`signal.signal` runs a pending signal's handler before its swap, and that one can raise.

        A stand-in swap raises as SIGINT's handler is first put back, before swapping it.
        """
        real = run_deadline.signal.signal
        raised: list[int] = []

        def swap(swapped: int, handler: object) -> object:
            if handler is self.handler and swapped == signal.SIGINT and not raised:
                raised.append(swapped)
                raise KeyboardInterrupt
            return real(swapped, handler)  # type: ignore[arg-type]  # passed through as given

        with (
            self.assertRaises(KeyboardInterrupt),
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            pass
        self.assertEqual([signal.SIGINT], raised)
        self.assert_handlers_restored()

    def test_a_disposition_the_handler_changes_on_the_held_signal_stands(self) -> None:
        """A handler that has a later Ctrl-C ignored keeps that change, though it ran in the hold."""

        def ignore_later(signum: int, frame: FrameType | None) -> None:
            received.append(signum)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            raise KeyboardInterrupt

        self.use(ignore_later)
        with self.assertRaises(KeyboardInterrupt), run_deadline.hold_signals():
            deliver(signal.SIGINT)
        self.assertEqual([signal.SIGINT], received)
        self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGINT))
        self.assertIs(ignore_later, signal.getsignal(signal.SIGTERM))

    def test_a_disposition_a_returning_handler_changes_as_its_signal_is_put_back_stands(
        self,
    ) -> None:
        """`signal.signal` runs a pending signal's handler before its swap, here the hold's.

        The hold hands SIGINT on at once, and the handler has a later Ctrl-C ignored and returns.
        The put-back's swap then replaces that change, so it puts the change back.
        """
        real = run_deadline.signal.signal
        pending: list[int] = []

        def ignore_later(signum: int, frame: FrameType | None) -> None:
            received.append(signum)
            signal.signal(signal.SIGINT, signal.SIG_IGN)

        def swap(swapped: int, handler: object) -> object:
            if handler is self.handler and swapped == signal.SIGINT and not pending:
                pending.append(swapped)
                deliver(signal.SIGINT)
            return real(swapped, handler)  # type: ignore[arg-type]  # passed through as given

        self.use(ignore_later)
        with (
            mock.patch.object(run_deadline.signal, "signal", side_effect=swap),
            run_deadline.hold_signals(),
        ):
            pass
        self.assertEqual([signal.SIGINT], received)
        self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGINT))
        self.assertIs(ignore_later, signal.getsignal(signal.SIGTERM))

    def test_a_handler_that_returns_is_given_the_first_signal_and_the_block_ends_normally(
        self,
    ) -> None:
        """A saved handler need not raise, and every handler is still put back."""
        given: list[int] = []
        calls: list[int] = []

        def record(signum: int, frame: FrameType | None) -> None:
            calls.append(signum)
            if not given:
                given.append(signum)

        self.use(record)
        self.hold_with_signal_as_put_back(signal.SIGTERM, signal.SIGINT)
        self.assertEqual([signal.SIGINT], given)
        self.assertEqual(1, calls.count(signal.SIGINT))
        self.assert_handlers_restored()


class CopyTests(unittest.TestCase):
    def test_each_copy_of_the_hold_and_the_stop_matches_this_module_exactly(self) -> None:
        """A script a carrying repository fetches alone cannot import this module, so it keeps a copy."""
        canonical = definitions("scripts/run_deadline.py")
        self.assertEqual(set(COPIED), set(canonical))
        for relative in COPIES:
            with self.subTest(copy=relative):
                self.assertEqual(canonical, definitions(relative))


if __name__ == "__main__":
    unittest.main()
