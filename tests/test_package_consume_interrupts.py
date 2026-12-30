#!/usr/bin/env python3
"""Interrupt the package consume check and its self-tests, as they run and in this process.

Each script is run under this interpreter directly, since `uv run` would exit with a status rather
than die by the signal. The tool it starts first is a stub ahead of the real one on PATH. The stub
marks itself started and then holds the run open, so the signal lands mid-call. Nothing here runs
dotnet or uv. The in-process cases reuse `test_hub_fetch_run.InterruptExitCases`.

Run as `python3 tests/test_package_consume_interrupts.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from unittest import mock

import no_live_gh  # noqa: F401
from fake_child import FakeChild, deliver, signal_as_called
from test_hub_fetch_run import InterruptExitCases
from test_pre_commit_hook import (
    WAIT_SECONDS,
    assert_group_ended,
    end_group,
    wait_until_started,
    write_executable,
)
from test_signal_guard import ROOT, load

ACTION = ".github/actions/package-consume-nuget/package_consume_nuget.py"
NUGET_SELFTEST = "scripts/package_consume_nuget_selftest.py"
PYPI_ACTION = ".github/actions/package-consume-pypi/package_consume_pypi.py"
PYPI_SELFTEST = "scripts/package_consume_pypi_selftest.py"
FIRST_TOOL = {
    ACTION: "dotnet",
    NUGET_SELFTEST: "dotnet",
    PYPI_ACTION: "uv",
    PYPI_SELFTEST: "uv",
}
HELD_TOOL = f'#!/bin/sh\n: > "$STUB_READY"\nexec sleep {5 * WAIT_SECONDS}\n'


def signal_mid_run(
    argv: Sequence[str],
    env: dict[str, str],
    ready: Path,
    sig: signal.Signals,
    dead_stderr: bool,
    cwd: Path | None = None,
) -> tuple[subprocess.Popen[str], str]:
    """Start `argv` in a process group of its own, signal it once `ready` exists, and return it ended.

    With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C ends
    `tee` too. The interrupt line then meets a dead pipe, so the returned text is empty.
    It fails where anything in the group outlived the script.
    """
    reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
    try:
        script = subprocess.Popen(
            list(argv),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=writer,
            text=True,
            encoding="utf-8",
            env=env,
            start_new_session=True,
        )
    finally:
        if dead_stderr:
            os.close(writer)
    try:
        wait_until_started(script, ready)
        if dead_stderr:
            os.close(reader)
            reader = -1
        script.send_signal(sig)
        _, stderr = script.communicate(timeout=60)
        assert_group_ended(script.pid)
    finally:
        if reader != -1:
            os.close(reader)
        end_group(script)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(script.pid, signal.SIGKILL)
    return script, stderr or ""


def entry_as_run(module: ModuleType) -> ModuleType:
    """`module` as the shared cases call it, with `entry` as `run`, since its own `run` runs a command."""
    shim = ModuleType(f"{module.__name__}_entry")

    def run(argv: Sequence[str]) -> int:
        with mock.patch.object(module, "main", shim.main):
            code: int = module.entry(argv)
            return code

    vars(shim).update(main=module.main, run=run, reraise=module.reraise)
    return shim


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class SignalMidRunTests(unittest.TestCase):
    """A signal mid-run stops the tool and ends the script by it, and a self-test removes its tree.

    Each script leads a process group of its own, so the harness can read whether the stub
    outlived it. Only the two self-tests make a temporary tree, under a root of this test's own, so
    only they are read for one left behind. The two actions make none, so they are read for the
    exit status and the group alone.
    """

    def interrupted(
        self, relative: str, sig: signal.Signals, dead_stderr: bool
    ) -> tuple[subprocess.Popen[str], str, Path]:
        """Signal the script once its stub blocks, returning the process, its stderr, and its temp root."""
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bin_dir, temp_root, packages = scratch / "bin", scratch / "tmp", scratch / "packages"
        for each in (bin_dir, temp_root, packages):
            each.mkdir()
        write_executable(bin_dir / FIRST_TOOL[relative], HELD_TOOL)
        project = scratch / "project"
        (project / "dist").mkdir(parents=True)
        (project / "pyproject.toml").write_text('[project]\nname = "contoso-widget"\n', "utf-8")
        for name in (
            "uv.lock",
            "dist/contoso_widget-1.0-py3-none-any.whl",
            "dist/contoso-widget-1.0.tar.gz",
        ):
            (project / name).write_text("", "utf-8")
        ready = scratch / "started"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "STUB_READY": str(ready),
            "TMPDIR": str(temp_root),
            "PYTHONIOENCODING": "utf-8",
            "PACKAGE_CONSUME_MODE": "plan",
            "PROJECT_FILE": "Contoso.Widget.csproj",
            "PACKAGE_DIR": str(packages),
            "PROJECT_DIR": str(project),
            "PYPI_VERSION": "1.0",
            "PYTHON_VERSIONS": '["3.13"]',
            "WORK_DIR": str(scratch / "work"),
        }
        argv = [sys.executable, str(ROOT / relative)]
        script, stderr = signal_mid_run(argv, env, ready, sig, dead_stderr, cwd=scratch)
        return script, stderr, temp_root

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "each script keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_signal_mid_run_ends_each_script_by_it(self) -> None:
        """The dead pipe is `script 2>&1 | tee`, whose `tee` the same Ctrl-C ends.

        The interrupt line meets that dead pipe, and the script still dies by the signal.
        The stub outlasts every wait here, so a stub the script failed to stop fails the case.
        """
        for relative in FIRST_TOOL:
            for sig in (signal.SIGINT, signal.SIGTERM):
                for dead_stderr in (False, True):
                    with self.subTest(site=relative, signal=sig.name, dead_stderr=dead_stderr):
                        script, stderr, temp_root = self.interrupted(relative, sig, dead_stderr)
                        self.assertEqual(-sig, script.returncode, stderr)
                        if relative in (NUGET_SELFTEST, PYPI_SELFTEST):
                            self.assertEqual([], sorted(p.name for p in temp_root.iterdir()))
                        if not dead_stderr:
                            name = Path(relative).name
                            self.assertEqual(f"{name}: interrupted by {sig.name}.\n", stderr)


class StartWindowTests(unittest.TestCase):
    """A signal landing while `Popen` starts a tool is held until it is bound, so the stop reaches it.

    The stand-in `Popen` takes the signal once it has a child to return. Raised there, the signal
    would unwind with no child bound, and the msbuild or dotnet it started would run on. Each
    signal goes through the handler installed at that moment, so the stop's hold takes it there.
    Every window of the stop itself is driven in tests/test_run_deadline.py.
    """

    def setUp(self) -> None:
        self.module = load(ACTION)
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, self.module.on_signal)
        self.module.received.clear()
        self.addCleanup(self.module.received.clear)

    def run_child(self, child: FakeChild) -> None:
        with mock.patch.object(self.module.subprocess, "Popen", return_value=child):
            self.module.run_child(["dotnet", "build"])

    def interrupted(self, call: Callable[[], object]) -> FakeChild:
        """Run `call` with a SIGTERM landing inside `Popen`, returning the child it was handed."""
        self.module.received.clear()
        child = FakeChild()

        def start(*_args: object, **_kwargs: object) -> FakeChild:
            deliver(signal.SIGTERM)
            return child

        with (
            mock.patch.object(self.module.subprocess, "Popen", side_effect=start),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            call()
        return child

    def test_each_tool_run_stops_its_child_and_then_raises(self) -> None:
        calls: dict[str, Callable[[], object]] = {
            "project_properties": lambda: self.module.project_properties("Contoso.Widget.csproj"),
            "run": lambda: self.module.run(["dotnet", "build"], Path("."), {}),
        }
        for name, call in calls.items():
            with self.subTest(site=name):
                child = self.interrupted(call)
                self.assertEqual(["terminate", "timed-wait", "kill", "reap", "close"], child.calls)
                self.assertEqual([signal.SIGTERM], self.module.received)
                self.assertEqual([], self.module.held)

    def test_a_signal_held_by_a_failed_start_is_still_raised(self) -> None:
        def start(*_args: object, **_kwargs: object) -> None:
            deliver(signal.SIGTERM)
            raise FileNotFoundError("dotnet")

        with (
            mock.patch.object(self.module.subprocess, "Popen", side_effect=start),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.module.run_child(["dotnet", "build"])
        self.assertEqual([signal.SIGTERM], self.module.received)
        self.assertEqual([], self.module.held)

    def test_a_timed_out_tool_is_stopped_before_the_timeout_is_raised(self) -> None:
        child = FakeChild(
            communicate=subprocess.TimeoutExpired(["dotnet"], 900), ends_on_sigterm=True
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_child(child)
        self.assertEqual(["communicate", "terminate", "timed-wait", "close"], child.calls)
        self.assertEqual([], self.module.received)

    def test_a_first_signal_as_the_stop_wait_expires_still_kills_and_reaps_the_tool(self) -> None:
        """The tool outlasts the bound and ignores SIGTERM, and the first signal lands at the kill.

        Raised there, the signal would skip the kill, and the tool would run on after the script.
        Held, it replaces the timeout once the tool is reaped.
        """
        child = FakeChild(
            signal_at="kill-check",
            signum=signal.SIGTERM,
            communicate=subprocess.TimeoutExpired(["dotnet"], 900),
        )
        with self.assertRaises(KeyboardInterrupt) as caught:
            self.run_child(child)
        self.assertIsInstance(caught.exception.__context__, subprocess.TimeoutExpired)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], self.module.received)

    def test_a_tool_outlasting_sigterm_is_killed_and_the_first_error_kept(self) -> None:
        """With no signal, the tool still running after the stop's wait is killed and reaped.

        The wait's own timeout is suppressed, so the caller sees the error that started the stop.
        """
        original = subprocess.TimeoutExpired(["dotnet"], 900)
        child = FakeChild(communicate=original)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_child(child)
        self.assertIs(original, caught.exception)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )

    def test_a_first_signal_as_the_first_stop_starts_leaves_the_second_call_to_stop(self) -> None:
        """Raised before the first stop's hold, the signal leaves the second call to stop the tool whole.

        Deleting that second call leaves the tool running, which this case fails on.
        """
        child = FakeChild(communicate=subprocess.TimeoutExpired(["dotnet"], 900))
        with (
            signal_as_called(self.module.run_deadline.stop.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_child(child)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], self.module.received)

    def test_a_finished_tool_is_not_stopped(self) -> None:
        child = FakeChild()
        self.run_child(child)
        self.assertEqual(["communicate", "close"], child.calls)


class InterruptExitBase(InterruptExitCases):
    """The interrupt line's writes and the exit after them, for one script driven in this process."""

    site: str
    addCleanup: Callable[..., None]

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `entry` installs its handler for SIGINT and SIGTERM."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        self.module = entry_as_run(load(self.site))

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class ActionInterruptExitTests(InterruptExitBase, unittest.TestCase):
    site = ACTION


if __name__ == "__main__":
    unittest.main()
