#!/usr/bin/env python3
"""Tests for the Windows setup and status commands the `update-host` Skill gives.

Each command is read out of the Skill and run as printed, with one change. Its download address
becomes a loopback server that answers with a stub loader. So no case reaches the network, runs the
real bootstrap, or changes this host. On Windows the shell is Windows PowerShell 5.1. Elsewhere it is
pwsh, which a link named `powershell` also gives the command.

Run as `python3 tests/test_update_host_commands.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import http.server
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Iterator
from pathlib import Path

import no_live_gh  # noqa: F401
from host_capability import RUNNING_AS_ROOT
from test_pre_commit_hook import WAIT_SECONDS, wait_until_started
from test_release_guards import fenced_blocks

SKILL = Path(__file__).resolve().parent.parent / ".agents/skills/update-host/SKILL.md"
WINDOWS = sys.platform == "win32"
SHELL = shutil.which("powershell.exe" if WINDOWS else "pwsh")
DOWNLOAD = re.compile(r"https://raw\.githubusercontent\.com/\S+/host-setup/bootstrap\.ps1")
SWITCHES = ("-AgentSetup -Yes", "-AgentStatus")
LOADER_EXIT = 7

STUB_LOADER = f"""param([switch]$AgentSetup, [switch]$Yes, [switch]$AgentStatus)
$given = @($PSBoundParameters.Keys | Sort-Object | ForEach-Object {{ '-' + $_ }}) -join ' '
[IO.File]::WriteAllText($env:STUB_STARTED + '.part', $PSCommandPath + '|' + $given)
[IO.File]::Move($env:STUB_STARTED + '.part', $env:STUB_STARTED)
$limit = (Get-Date).AddSeconds({WAIT_SECONDS})
while (-not (Test-Path -LiteralPath $env:STUB_RELEASE)) {{
    if ((Get-Date) -gt $limit) {{ exit 90 }}
    Start-Sleep -Milliseconds 50
}}
exit $env:STUB_EXIT
"""


def windows_commands() -> list[str]:
    """Each line of the Skill's one PowerShell block."""
    blocks = [b for b in fenced_blocks(SKILL.read_text("utf-8")) if b.label == "powershell"]
    if len(blocks) != 1:
        raise AssertionError(f"expected one PowerShell block in {SKILL}, found {len(blocks)}")
    return blocks[0].body.splitlines()


class StubDownload(http.server.BaseHTTPRequestHandler):
    """Answers the loader's own path with the stub, and any other path with a 404."""

    def do_GET(self) -> None:
        body = STUB_LOADER.encode() if self.path == "/bootstrap.ps1" else b""
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keeps the request log out of the test output."""


@dataclasses.dataclass
class Run:
    """One started command, with the files that hold its output and its stub loader's progress."""

    process: subprocess.Popen[str]
    output: Path
    started: Path
    release: Path

    def wait_for_loader(self) -> tuple[Path, str]:
        """The path the loader runs from and the switches it was given, once it has started."""
        try:
            wait_until_started(self.process, self.started)
        except AssertionError as error:
            error.add_note(self.text())
            raise
        path, _, switches = self.started.read_text("utf-8").partition("|")
        return Path(path), switches

    def finish(self) -> int:
        self.release.touch()
        return self.process.wait(timeout=WAIT_SECONDS)

    def text(self) -> str:
        return " ".join(self.output.read_text("utf-8", errors="replace").split())

    def end(self) -> None:
        if self.process.poll() is None:
            self.release.touch()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(timeout=10)
            self.process.kill()
            self.process.wait()


class TestTheCommandText(unittest.TestCase):
    def test_each_command_is_one_quoted_body(self) -> None:
        commands = windows_commands()
        self.assertEqual(len(commands), len(SWITCHES))
        for command, switches in zip(commands, SWITCHES, strict=True):
            with self.subTest(switches=switches):
                body = re.fullmatch(r"powershell [^']* -Command '([^'\"]*)'", command)
                self.assertIsNotNone(body, command)
                self.assertEqual(len(DOWNLOAD.findall(command)), 1)
                self.assertIn(f"-File $f {switches};", command)


@unittest.skipUnless(SHELL, "needs Windows PowerShell 5.1 on Windows, or pwsh elsewhere")
class TestTheCommandsRun(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.unrelated = self.temp / "bootstrap.ps1"
        self.unrelated.write_text("unrelated\n", encoding="utf-8")
        server = self.enterContext(http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubDownload))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}"
        self.env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        self.env["TEMP"] = str(self.temp)
        if not WINDOWS:
            assert SHELL is not None
            (self.state / "powershell").symlink_to(SHELL)
            self.env["PATH"] = os.pathsep.join([str(self.state), self.env["PATH"]])

    def start(
        self, command: str, download: str = "bootstrap.ps1", loader_exit: int = LOADER_EXIT
    ) -> Run:
        line, replaced = DOWNLOAD.subn(f"{self.address}/{download}", command)
        self.assertEqual(replaced, 1)
        self.assertNotIn("https://", line)
        assert SHELL is not None
        state = Path(tempfile.mkdtemp(dir=self.state))
        script = state / "console.ps1"
        script.write_text(f"{line}\nexit $LASTEXITCODE\n", encoding="utf-8")
        started, release, output = state / "started", state / "release", state / "output"
        with output.open("wb") as stream:
            process = subprocess.Popen(
                [SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                env={
                    **self.env,
                    "STUB_STARTED": str(started),
                    "STUB_RELEASE": str(release),
                    "STUB_EXIT": str(loader_exit),
                },
            )
        run = Run(process, output, started, release)
        self.addCleanup(run.end)
        return run

    def assert_only_the_unrelated_file_is_left(self) -> None:
        self.assertEqual(list(self.temp.iterdir()), [self.unrelated])
        self.assertEqual(self.unrelated.read_text("utf-8"), "unrelated\n")

    @contextlib.contextmanager
    def held(self, loader: Path) -> Iterator[None]:
        """Makes the loader's removal fail, by an open handle on Windows and by folder mode elsewhere."""
        if WINDOWS:
            with loader.open("rb"):
                yield
            return
        loader.parent.chmod(0o555)
        try:
            yield
        finally:
            loader.parent.chmod(0o755)

    def test_each_command_runs_the_loader_and_removes_its_folder(self) -> None:
        cases = itertools.product(zip(windows_commands(), SWITCHES, strict=True), (0, LOADER_EXIT))
        for (command, switches), loader_exit in cases:
            with self.subTest(switches=switches, loader_exit=loader_exit):
                run = self.start(command, loader_exit=loader_exit)
                loader, given = run.wait_for_loader()
                self.assertEqual(given, switches)
                self.assertTrue(loader.parent.parent.samefile(self.temp), loader)
                self.assertEqual(run.finish(), loader_exit, run.text())
                self.assertNotIn("Could not remove", run.text())
                self.assert_only_the_unrelated_file_is_left()

    def test_a_failed_download_runs_nothing_and_leaves_nothing(self) -> None:
        for command, switches in zip(windows_commands(), SWITCHES, strict=True):
            with self.subTest(switches=switches):
                run = self.start(command, download="missing.ps1")
                self.assertEqual(run.finish(), 1, run.text())
                self.assertIn("404", run.text())
                self.assertFalse(run.started.exists())
                self.assert_only_the_unrelated_file_is_left()

    def test_a_folder_that_cannot_be_made_stops_the_run(self) -> None:
        self.env["TEMP"] = str(self.unrelated)
        for command, switches in zip(windows_commands(), SWITCHES, strict=True):
            with self.subTest(switches=switches):
                run = self.start(command)
                self.assertEqual(run.finish(), 1, run.text())
                self.assertNotIn("Could not remove", run.text())
                self.assertFalse(run.started.exists())
                self.assert_only_the_unrelated_file_is_left()

    def test_a_run_that_ends_first_leaves_the_other_its_loader(self) -> None:
        setup, status = (self.start(command) for command in windows_commands())
        setup_loader, _ = setup.wait_for_loader()
        status_loader, _ = status.wait_for_loader()
        self.assertNotEqual(setup_loader.parent, status_loader.parent)
        self.assertEqual(status.finish(), LOADER_EXIT, status.text())
        self.assertFalse(status_loader.parent.exists())
        self.assertTrue(setup_loader.is_file())
        self.assertEqual(setup.finish(), LOADER_EXIT, setup.text())
        self.assert_only_the_unrelated_file_is_left()

    @unittest.skipIf(RUNNING_AS_ROOT, "root removes a file from a folder it cannot write")
    def test_a_failed_removal_is_reported_and_keeps_the_exit_code(self) -> None:
        for command, switches in zip(windows_commands(), SWITCHES, strict=True):
            with self.subTest(switches=switches):
                run = self.start(command)
                loader, _ = run.wait_for_loader()
                with self.held(loader):
                    self.assertEqual(run.finish(), LOADER_EXIT, run.text())
                self.assertTrue(loader.is_file())
                folder = re.escape(loader.parent.name)
                self.assertRegex(
                    run.text(), rf"Could not remove the loader folder \S*{folder} - \S"
                )


if __name__ == "__main__":
    unittest.main()
