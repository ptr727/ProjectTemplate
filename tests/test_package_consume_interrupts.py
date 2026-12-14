#!/usr/bin/env python3
"""Interrupt the package consume check and its two self-tests, as they run and in this process.

Each script is run under this interpreter directly, since `uv run` would exit with a status rather
than die by the signal. The tool it starts first is a stub ahead of the real one on PATH. The stub
marks itself started and then holds the run open, so the signal lands mid-call. Nothing here runs
dotnet or uv. The in-process cases reuse `test_hub_fetch_run.InterruptExitCases`.

Run as `python3 tests/test_package_consume_interrupts.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from test_hub_fetch_run import InterruptExitCases
from test_pre_commit_hook import assert_group_ended, end_group, wait_until_started

ACTION = ".github/actions/package-consume-nuget/package_consume_nuget.py"
NUGET_SELFTEST = "scripts/package_consume_nuget_selftest.py"
PYPI_SELFTEST = "scripts/package_consume_pypi_selftest.py"
FIRST_TOOL = {ACTION: "dotnet", NUGET_SELFTEST: "dotnet", PYPI_SELFTEST: "uv"}
HELD_TOOL = '#!/bin/sh\n: > "$STUB_READY"\nexec sleep 60\n'


def load(relative: str) -> ModuleType:
    """Load a script under a name of its own, so no other suite's copy of it is touched.

    It is registered under that name first, since a dataclass reads its module from `sys.modules`.
    """
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(f"interrupts_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class SignalMidRunTests(unittest.TestCase):
    """A signal mid-run stops the tool, removes the temporary tree, and ends the script by it.

    Each script leads a process group of its own, so the harness can read whether the stub
    outlived it. Its temporary root is a directory of this test's own, so a tree it left is seen.
    """

    def interrupted(
        self, relative: str, sig: signal.Signals, dead_stderr: bool
    ) -> tuple[subprocess.Popen[str], str, Path]:
        """Signal the script once its stub blocks, returning the process, its stderr, and its temp root.

        With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C
        ends `tee` too. The interrupt line then meets a dead pipe, so the returned text is empty.
        """
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bin_dir, temp_root, packages = scratch / "bin", scratch / "tmp", scratch / "packages"
        for each in (bin_dir, temp_root, packages):
            each.mkdir()
        stub = bin_dir / FIRST_TOOL[relative]
        stub.write_text(HELD_TOOL, encoding="utf-8")
        stub.chmod(0o755)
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
        }
        reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
        try:
            script = subprocess.Popen(
                [sys.executable, str(ROOT / relative)],
                cwd=scratch,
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
        finally:
            if reader != -1:
                os.close(reader)
            end_group(script)
        assert_group_ended(script.pid)
        return script, stderr or "", temp_root

    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "each script keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_signal_mid_run_ends_each_script_by_it(self) -> None:
        """The dead pipe is `script 2>&1 | tee`, whose `tee` the same Ctrl-C ends.

        The interrupt line was once unsuppressed, so on a dead pipe it raised before the re-sent
        signal. The script then exited with a status rather than dying by the signal.
        """
        for relative in FIRST_TOOL:
            for sig in (signal.SIGINT, signal.SIGTERM):
                for dead_stderr in (False, True):
                    with self.subTest(site=relative, signal=sig.name, dead_stderr=dead_stderr):
                        script, stderr, temp_root = self.interrupted(relative, sig, dead_stderr)
                        self.assertEqual(-sig, script.returncode, stderr)
                        self.assertEqual([], sorted(p.name for p in temp_root.iterdir()))
                        if not dead_stderr:
                            name = Path(relative).name
                            self.assertEqual(f"{name}: interrupted by {sig.name}.\n", stderr)


class InterruptExitBase(InterruptExitCases):
    """The interrupt line's writes and the exit after them, for one script driven in this process.

    The shared cases call the entry point `run`, which here is `entry`. Each of these scripts
    already has a `run` that starts a command, so the cases see `entry` under that name instead.
    """

    site: str

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `entry` installs its handler for both signals."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))  # type: ignore[attr-defined]
        module = load(self.site)
        self.enterContext(mock.patch.object(module, "run", module.entry))  # type: ignore[attr-defined]
        self.module = module

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class ActionInterruptExitTests(InterruptExitBase, unittest.TestCase):
    site = ACTION


class NugetSelftestInterruptExitTests(InterruptExitBase, unittest.TestCase):
    site = NUGET_SELFTEST


class PypiSelftestInterruptExitTests(InterruptExitBase, unittest.TestCase):
    site = PYPI_SELFTEST


if __name__ == "__main__":
    unittest.main()
