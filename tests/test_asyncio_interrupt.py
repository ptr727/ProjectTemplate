#!/usr/bin/env python3
"""Drive a reference runner for the asyncio route of CODESTYLE.md "Interrupts in Python".

No hub script runs an event loop, so this runner is the code that route's text is proven on. Its
handler is installed before `asyncio.run`, so asyncio adds none of its own. While the loop runs an
unfinished main task, the first signal cancels that task through `loop.call_soon_threadsafe`.
Once `asyncio.run` returns or raises, the runner raises `KeyboardInterrupt` whenever a signal was
recorded. A cancel scheduled as the task finishes does nothing, so no `CancelledError` comes out.
Each signal is delivered from inside a task, so it lands at a known point.

Run as `python3 tests/test_asyncio_interrupt.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import asyncio
import functools
import signal
import threading
import unittest
from collections.abc import Awaitable, Callable
from types import FrameType

import no_live_gh  # noqa: F401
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

    def test_a_blocking_call_in_a_coroutine_holds_back_the_cancel_until_it_returns(self) -> None:
        steps: list[str] = []

        async def main() -> int:
            deliver(signal.SIGINT)
            threading.Event().wait(0.05)
            steps.append("the blocking call returned")
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                steps.append("cancelled")
                raise
            return 0

        with self.assertRaises(KeyboardInterrupt):
            run(main)
        self.assertEqual(["the blocking call returned", "cancelled"], steps)

    def test_a_swallowed_cancel_leaves_the_main_task_running(self) -> None:
        steps: list[str] = []

        async def main() -> int:
            deliver(signal.SIGINT)
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                steps.append("swallowed")
            await asyncio.sleep(0.01)
            steps.append("still running")
            return 0

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertEqual(["swallowed", "still running"], steps)
        self.assertIsNone(caught.exception.__context__)

    def test_the_run_waits_for_a_default_executor_thread_the_cancel_did_not_stop(self) -> None:
        started, release = threading.Event(), threading.Event()
        finished: list[bool] = []
        timer = threading.Timer(0.2, release.set)
        self.addCleanup(timer.cancel)

        def blocking() -> None:
            started.set()
            release.wait(10)
            finished.append(release.is_set())

        async def main() -> int:
            call = asyncio.get_running_loop().run_in_executor(None, blocking)
            self.assertTrue(started.wait(10))
            deliver(signal.SIGINT)
            try:
                await call
            finally:
                self.assertEqual([], finished)
                timer.start()
            return 0

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertEqual([True], finished)
        self.assertIsInstance(caught.exception.__context__, asyncio.CancelledError)

    def cancelled_cleanup(
        self, collect: Callable[[asyncio.Task[None]], Awaitable[object]]
    ) -> list[str]:
        """Interrupt a task whose cleanup cancels a sub-task, then waits for it through `collect`."""
        steps: list[str] = []

        async def main() -> int:
            sub_task = asyncio.create_task(asyncio.sleep(60))
            await asyncio.sleep(0)
            try:
                deliver(signal.SIGINT)
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                sub_task.cancel()
                try:
                    await collect(sub_task)
                except asyncio.CancelledError:
                    steps.append("raised")
                    raise
                steps.append(f"rest of the cleanup, cancelled={sub_task.cancelled()}")
                raise
            return 0

        with self.assertRaises(KeyboardInterrupt) as caught:
            run(main)
        self.assertIsInstance(caught.exception.__context__, asyncio.CancelledError)
        return steps

    def test_waiting_for_a_cancelled_sub_task_leaves_an_interrupted_cleanup_whole(self) -> None:
        self.assertEqual(
            ["rest of the cleanup, cancelled=True"],
            self.cancelled_cleanup(lambda sub_task: asyncio.wait({sub_task})),
        )

    def test_a_plain_await_of_a_cancelled_sub_task_skips_the_rest_of_the_cleanup(self) -> None:
        self.assertEqual(["raised"], self.cancelled_cleanup(lambda sub_task: sub_task))

    def test_waiting_for_a_cancelled_sub_task_raises_the_tasks_own_cancel(self) -> None:
        """The signal lands before the wait, or as the sub-task ends, and the wait raises either way."""
        for as_it_ends in (False, True):
            with self.subTest(as_it_ends=as_it_ends):
                received.clear()
                steps: list[str] = []

                async def sub(as_it_ends: bool = as_it_ends) -> None:
                    try:
                        await asyncio.sleep(60)
                    finally:
                        if as_it_ends:
                            deliver(signal.SIGINT)

                async def main(as_it_ends: bool = as_it_ends, steps: list[str] = steps) -> int:
                    sub_task = asyncio.create_task(sub())
                    await asyncio.sleep(0)
                    sub_task.cancel()
                    if not as_it_ends:
                        deliver(signal.SIGINT)
                    try:
                        await asyncio.wait({sub_task})
                    except asyncio.CancelledError:
                        steps.append("raised")
                        raise
                    steps.append("returned")
                    return 0

                with self.assertRaises(KeyboardInterrupt):
                    run(main)
                self.assertEqual(["raised"], steps)

    def test_a_failed_sub_task_is_read_after_the_wait_and_replaces_no_cancel(self) -> None:
        """The wait raises no failure, so the coroutine reads it, and raises it with no cancel held."""

        async def sub(fails_first: bool) -> None:
            try:
                await asyncio.sleep(0 if fails_first else 60)
            finally:
                raise RuntimeError("the sub-task failed")

        async def main(fails_first: bool, interrupted: bool, failures: list[str]) -> int:
            sub_task = asyncio.create_task(sub(fails_first))
            for _ in range(3):
                await asyncio.sleep(0)
            self.assertEqual(fails_first, sub_task.done())
            try:
                if interrupted:
                    deliver(signal.SIGINT)
                    await asyncio.sleep(60)
            finally:
                sub_task.cancel()
                await asyncio.wait({sub_task})
                self.assertFalse(sub_task.cancelled())
                failures.append(str(sub_task.exception()))
            sub_task.result()
            return 0

        for fails_first in (False, True):
            for interrupted in (False, True):
                with self.subTest(fails_first=fails_first, interrupted=interrupted):
                    received.clear()
                    failures: list[str] = []
                    with self.assertRaises(
                        KeyboardInterrupt if interrupted else RuntimeError
                    ) as caught:
                        run(functools.partial(main, fails_first, interrupted, failures))
                    self.assertEqual(["the sub-task failed"], failures)
                    if interrupted:
                        context = caught.exception.__context__
                        self.assertIsInstance(context, asyncio.CancelledError)

    def test_with_no_signal_the_run_returns_the_tasks_result(self) -> None:
        async def main() -> int:
            await asyncio.sleep(0)
            return 7

        self.assertEqual(7, run(main))
        self.assertEqual([], received)


if __name__ == "__main__":
    unittest.main()
