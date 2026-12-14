#!/usr/bin/env python3
"""Exercise the shared interrupt path that the hub scripts beside it run under.

The in-process cases reuse `test_hub_fetch_run.InterruptExitCases` against a stand-in script module.
The wiring cases read each consuming script's entry, so a script cannot drift back to a copy of its own.

Run as `python3 tests/test_interrupt.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import ast
import contextlib
import io
import signal
import sys
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from unittest import mock

from test_hub_fetch_run import InterruptExitCases
from test_signal_guard import ROOT, nest_inside

SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import interrupt

SHARED = (
    "backlog_metrics.py",
    "canonical_review.py",
    "pr_review.py",
    "package_consume_nuget_selftest.py",
    "package_consume_pypi_selftest.py",
    "secrets_sync.py",
)


def script_module(name: str) -> ModuleType:
    """A stand-in for a script's module, whose `run` is the shared one under `name`.

    Its `main` is replaced per case, as the cases replace a real script's.
    """
    shim = ModuleType(f"{Path(name).stem}_shared")

    def main(_argv: Sequence[str]) -> int:
        return 0

    def run(argv: Sequence[str]) -> int | signal.Signals:
        return interrupt.run(name, lambda: shim.main(argv))

    vars(shim).update(main=main, run=run, reraise=interrupt.reraise)
    return shim


class InterruptCase(unittest.TestCase):
    """Put back this suite's own handlers and the recorded signals, which `run` changes."""

    def setUp(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        interrupt.received.clear()
        self.addCleanup(interrupt.received.clear)


class SharedInterruptExitTests(InterruptExitCases, InterruptCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        super().setUp()
        self.module = script_module("demo.py")

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class RunTests(InterruptCase):
    def run_with(self, main: Callable[[], int]) -> tuple[int | signal.Signals, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return interrupt.run("demo.py", main), err.getvalue()

    def test_a_status_is_returned_with_nothing_printed(self) -> None:
        self.assertEqual((3, ""), self.run_with(lambda: 3))

    def test_a_keyboard_interrupt_prints_the_line_and_returns_the_signal(self) -> None:
        def raised() -> int:
            raise KeyboardInterrupt

        status, err = self.run_with(raised)
        self.assertIs(signal.SIGINT, status)
        self.assertEqual("demo.py: interrupted by SIGINT.\n", err)

    def test_the_first_recorded_signal_is_the_one_named(self) -> None:
        def recorded() -> int:
            interrupt.received.extend((signal.SIGTERM, signal.SIGINT))
            raise KeyboardInterrupt

        status, err = self.run_with(recorded)
        self.assertIs(signal.SIGTERM, status)
        self.assertEqual("demo.py: interrupted by SIGTERM.\n", err)

    def test_both_signals_take_the_shared_handler(self) -> None:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        self.run_with(lambda: 0)
        self.assertIs(interrupt.on_signal, signal.getsignal(signal.SIGTERM))
        self.assertIs(interrupt.on_signal, signal.getsignal(signal.SIGINT))

    def test_a_sigint_inherited_as_ignored_stays_ignored(self) -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        self.run_with(lambda: 0)
        self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGINT))
        self.assertIs(interrupt.on_signal, signal.getsignal(signal.SIGTERM))


class HandlerTests(InterruptCase):
    def test_the_first_signal_is_recorded_and_raised(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            interrupt.on_signal(signal.SIGTERM, None)
        self.assertEqual([signal.SIGTERM], interrupt.received)

    def test_a_later_signal_is_passed_over(self) -> None:
        interrupt.received.append(signal.SIGINT)
        interrupt.on_signal(signal.SIGTERM, None)
        self.assertEqual([signal.SIGINT], interrupt.received)

    def test_a_call_nested_in_the_handler_is_passed_over(self) -> None:
        nest_inside(interrupt.on_signal, signal.SIGINT, signal.SIGTERM)
        self.assertEqual([signal.SIGINT], interrupt.received)


class ExitWithTests(InterruptCase):
    def test_an_int_leaves_through_sys_exit_with_it(self) -> None:
        with (
            mock.patch.object(interrupt, "reraise") as reraise,
            self.assertRaises(SystemExit) as caught,
        ):
            interrupt.exit_with(3)
        self.assertEqual(3, caught.exception.code)
        reraise.assert_not_called()

    def test_a_signal_is_re_raised(self) -> None:
        with (
            mock.patch.object(interrupt, "reraise", side_effect=SystemExit(130)) as reraise,
            mock.patch.object(sys, "exit", side_effect=AssertionError("left through sys.exit")),
            self.assertRaises(SystemExit),
        ):
            interrupt.exit_with(signal.SIGTERM)
        reraise.assert_called_once_with(signal.SIGTERM)


class WiringTests(unittest.TestCase):
    def entry_calls(self, name: str) -> list[str]:
        """The dotted calls inside a script's `if __name__ == "__main__":` block."""
        tree = ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))
        blocks = [
            node
            for node in tree.body
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "__name__"
        ]
        self.assertEqual(1, len(blocks), name)
        return [
            ast.unparse(call.func) for call in ast.walk(blocks[0]) if isinstance(call, ast.Call)
        ]

    def test_each_script_enters_through_the_shared_module(self) -> None:
        for name in SHARED:
            with self.subTest(script=name):
                self.assertIn("interrupt.exit_with", self.entry_calls(name))

    def test_each_shared_script_runs_main_through_the_shared_run(self) -> None:
        for name in SHARED:
            with self.subTest(script=name):
                self.assertIn("interrupt.run", self.entry_calls(name))

    def test_no_shared_script_keeps_a_handler_of_its_own(self) -> None:
        for name in SHARED:
            with self.subTest(script=name):
                tree = ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))
                defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
                self.assertFalse(defined & {"on_signal", "reraise"}, name)


if __name__ == "__main__":
    unittest.main()
