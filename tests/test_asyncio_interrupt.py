#!/usr/bin/env python3
"""Drive a reference runner for the asyncio route of CODESTYLE.md "Interrupts in Python".

No hub script runs an event loop, so this runner is the code that route's text is proven on. Its
handler is installed before `asyncio.run`, so asyncio adds none of its own. While the loop runs an
unfinished main task, the first signal cancels that task through `loop.call_soon_threadsafe`.
Once `asyncio.run` returns or raises, the runner raises `KeyboardInterrupt` whenever a signal was
recorded. A cancel scheduled as the task finishes does nothing, so no `CancelledError` comes out.
Each signal is delivered from inside the main task, so it lands at a known point.

Run as `python3 tests/test_asyncio_interrupt.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import asyncio
import signal
import unittest
from collections.abc import Awaitable, Callable
from types import FrameType

from fake_child import deliver

received: list[int] = []
running: list[tuple[asyncio.AbstractEventLoop, asyncio.Task[object]]] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the first signal, then cancel the unfinished main task, or raise where there is none."""
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    if running and not running[0][1].done():
        loop, task = running[0]
        loop.call_soon_threadsafe(task.cancel)
        return
    raise KeyboardInterrupt


def run(main: Callable[[], Awaitable[object]]) -> object:
    """Run `main` as the loop's main task, raising `KeyboardInterrupt` where a signal was recorded."""

    async def task() -> object:
        current = asyncio.current_task()
        assert current is not None
        running.append((asyncio.get_running_loop(), current))
        try:
            return await main()
        finally:
            running.clear()

    try:
        return asyncio.run(task())
    finally:
        if received:
            raise KeyboardInterrupt


class AsyncioRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
            signal.signal(signum, on_signal)
        for state in (received, running):
            state.clear()
            self.addCleanup(state.clear)

    def test_a_signal_in_the_main_tasks_last_step_is_raised_once_the_run_returns(self) -> None:
        """The cancel lands after the task returned, so only the recorded signal can end the run."""
        finished: list[bool] = []

        async def main() -> int:
            await asyncio.sleep(0)
            deliver(signal.SIGTERM)
            finished.append(True)
            return 0

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertEqual([True], finished)
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual([signal.SIGTERM], received)

    def test_a_signal_before_the_task_fails_on_its_own_replaces_that_error(self) -> None:
        async def main() -> int:
            deliver(signal.SIGINT)
            raise RuntimeError("the task failed")

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertIsInstance(caught.exception.__context__, RuntimeError)
        self.assertEqual([signal.SIGINT], received)

    def test_a_signal_before_an_await_cancels_the_task_once_and_its_cleanup_runs(self) -> None:
        """A later signal is passed over, so the cancelled task's cleanup runs whole."""
        cleaned: list[bool] = []

        async def main() -> int:
            try:
                deliver(signal.SIGINT)
                deliver(signal.SIGTERM)
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0)
                cleaned.append(True)
            return 0

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertEqual([True], cleaned)
        self.assertIsInstance(caught.exception.__context__, asyncio.CancelledError)
        self.assertEqual([signal.SIGINT], received)

    def test_with_no_signal_the_run_returns_the_tasks_result(self) -> None:
        async def main() -> int:
            await asyncio.sleep(0)
            return 7

        self.assertEqual(7, run(main))
        self.assertEqual([], received)


if __name__ == "__main__":
    unittest.main()
