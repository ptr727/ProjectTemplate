#!/usr/bin/env python3
"""Drive hub_fetch_run.py's commit lookup, provenance, uv run, and interrupt handling.

The network is stubbed, so nothing here reaches GitHub.

Run as `python3 tests/test_hub_fetch_run.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, Self
from unittest import mock

import no_live_gh  # noqa: F401
from test_pre_commit_hook import WAIT_SECONDS, assert_group_ended, end_group, wait_until_started

ROOT = Path(__file__).resolve().parent.parent
SNIPPET = ROOT / "catalog" / "snippets" / "hub_fetch_run.py"
TIMEOUT = 30
HELD_SECONDS = 5 * WAIT_SECONDS
SHA = "0123456789abcdef0123456789abcdef01234567"
GIT_SHA = "fedcba9876543210fedcba9876543210fedcba98"


def load_snippet() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hub_fetch_run", SNIPPET)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hub = load_snippet()


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=TIMEOUT,
    )


@contextlib.contextmanager
def in_dir(path: Path) -> Iterator[None]:
    old = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


SHA_BODY = SHA.encode()
PROSE_PATH: str = hub.PROSE_GATE_PATH
RESOLVED = f"ptr727/ProjectTemplate@{SHA} (hub_fetch_run.py main)"
UNRESOLVED = "ptr727/ProjectTemplate@main (hub_fetch_run.py, commit unresolved)"
RECORD = (
    b"import os, sys\n"
    b"with open(sys.argv[1], 'w') as out:\n"
    b"    out.write(os.environ.get('PROSE_GATE_PROVENANCE', '<unset>'))\n"
)
RAISE = b"raise RuntimeError('gate crashed')\n"
DATA_PATH = ".github/actions/prose-gate/prose-gate.json"
TOC_PATH = ".github/actions/prose-gate/markdown_toc.py"
RATE_LIMITED = urllib.error.HTTPError("u", 403, "rate limit", {}, None)  # type: ignore[arg-type]
ENV_KEYS = ("PROSE_GATE_PROVENANCE", "GH_TOKEN", "GITHUB_TOKEN")


class ProvenanceTests(unittest.TestCase):
    # These stand uv in with a stub, so they run on the host lacking it, the one they are about.
    STUBBED = frozenset(
        {
            "test_the_script_runs_through_uv_with_no_project",
            "test_a_missing_uv_is_the_gate_not_running",
            "test_moving_main_between_fetches_refuses_a_mixed_pair",
        }
    )

    def setUp(self) -> None:
        if shutil.which("uv") is None and self._testMethodName not in self.STUBBED:
            self.skipTest("the fetched script runs through uv")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "seen.txt"
        self.requests: list[urllib.request.Request | str] = []
        self.timeouts: list[float | None] = []
        self.stderr = io.StringIO()
        self.git = mock.Mock(return_value=(None, "exit 128"))
        patcher = mock.patch.object(hub, "lookup_via_git", self.git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def urls(self) -> list[str]:
        return [r if isinstance(r, str) else r.full_url for r in self.requests]

    def lookup_requests(self) -> list[urllib.request.Request]:
        return [
            r
            for r in self.requests
            if isinstance(r, urllib.request.Request) and r.full_url == hub.HUB_MAIN_SHA_URL
        ]

    def opener(self, lookup: bytes | Exception, script: bytes) -> Callable[..., FakeResponse]:
        def urlopen(
            target: str | urllib.request.Request, timeout: float | None = None
        ) -> FakeResponse:
            self.requests.append(target)
            self.timeouts.append(timeout)
            url = target if isinstance(target, str) else target.full_url
            if url != hub.HUB_MAIN_SHA_URL:
                return FakeResponse(script)
            if isinstance(lookup, Exception):
                raise lookup
            return FakeResponse(lookup)

        return urlopen

    @contextlib.contextmanager
    def environment(self, env: dict[str, str] | None = None) -> Iterator[None]:
        """Patch a clean environment so an exported variable in the shell cannot leak in."""
        scrubbed = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
        scrubbed.update(env or {})
        with mock.patch.dict(os.environ, scrubbed, clear=True):
            yield

    def run_main(
        self,
        lookup: bytes | Exception = SHA_BODY,
        env: dict[str, str] | None = None,
        path: str = PROSE_PATH,
        script: bytes = RECORD,
    ) -> str:
        """Run main() and return what the fetched script saw, checking the env right after."""
        before = None
        with (
            self.environment(env),
            mock.patch.object(urllib.request, "urlopen", self.opener(lookup, script)),
            contextlib.redirect_stderr(self.stderr),
        ):
            before = os.environ.get("PROSE_GATE_PROVENANCE")
            self.assertEqual(hub.main([path, str(self.out)]), 0)
            self.assertEqual(os.environ.get("PROSE_GATE_PROVENANCE"), before)
        return self.out.read_text()

    def test_resolved_commit_names_the_fetched_copy(self) -> None:
        self.assertEqual(self.run_main(), RESOLVED)
        self.assertTrue(self.urls()[-1].endswith(f"/{SHA}/{PROSE_PATH}"))

    def test_value_does_not_look_like_a_ci_pin(self) -> None:
        self.assertNotRegex(self.run_main(), r"^[^ ]+@[^ ]+$")

    def test_lookup_only_for_the_prose_gate(self) -> None:
        seen = self.run_main(path=".github/actions/repo-gate/repo_gate.py")
        self.assertEqual(seen, "<unset>")
        self.assertEqual(self.lookup_requests(), [])
        self.git.assert_not_called()
        self.assertTrue(self.urls()[-1].endswith("/main/.github/actions/repo-gate/repo_gate.py"))

    def test_fallback_causes_print_a_line_and_the_gate_still_runs(self) -> None:
        cases: dict[str, bytes | Exception] = {
            "HTTP 403": urllib.error.HTTPError("u", 403, "rate limit", {}, None),  # type: ignore[arg-type]
            "HTTP 429": urllib.error.HTTPError("u", 429, "slow down", {}, None),  # type: ignore[arg-type]
            "URLError": urllib.error.URLError("offline"),
            "IncompleteRead": http.client.IncompleteRead(b"ab"),
            "UnicodeDecodeError": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
            "unexpected response body": b"\xff not a hash",
        }
        pairs = list(cases.items())
        for bad in (SHA[:8], SHA + SHA[:24], SHA + "a", SHA.upper(), f"{SHA}\n{SHA}"):
            pairs.append(("unexpected response body", bad.encode()))
        for cause, lookup in pairs:
            with self.subTest(cause=cause):
                self.stderr.seek(0)
                self.stderr.truncate()
                self.requests.clear()
                self.assertEqual(self.run_main(lookup), UNRESOLVED)
                line = self.stderr.getvalue()
                self.assertIn(cause, line)
                self.assertIn("git ls-remote exit 128", line)
                self.assertEqual(line.count("\n"), 1, line)
                self.assertTrue(self.urls()[-3].endswith(f"/main/{DATA_PATH}"), self.urls())
                self.assertTrue(self.urls()[-2].endswith(f"/main/{TOC_PATH}"), self.urls())
                self.assertTrue(self.urls()[-1].endswith(f"/main/{PROSE_PATH}"), self.urls())
                self.assertEqual(len(self.urls()), 7, self.urls())

    def test_git_fallback_pins_the_script_and_its_data_to_one_commit(self) -> None:
        """A rate-limited API lookup still fetches both files at one commit, so they pair."""
        self.git.return_value = (GIT_SHA, "")
        seen = self.run_main(RATE_LIMITED)
        self.assertEqual(seen, f"ptr727/ProjectTemplate@{GIT_SHA} (hub_fetch_run.py main)")
        fetched = [u for u in self.urls() if u != hub.HUB_MAIN_SHA_URL]
        self.assertEqual(
            fetched,
            [
                f"{hub.HUB_RAW_BASE}/{GIT_SHA}/{DATA_PATH}",
                f"{hub.HUB_RAW_BASE}/{GIT_SHA}/{TOC_PATH}",
                f"{hub.HUB_RAW_BASE}/{GIT_SHA}/{PROSE_PATH}",
            ],
        )
        self.assertEqual(self.stderr.getvalue(), "")

    def test_moving_main_between_fetches_refuses_a_mixed_pair(self) -> None:
        """Without a commit, a push landing mid-fetch changes a file between the two reads."""
        counts: dict[str, int] = {}

        def urlopen(
            target: str | urllib.request.Request, timeout: float | None = None
        ) -> FakeResponse:
            url = target if isinstance(target, str) else target.full_url
            if url == hub.HUB_MAIN_SHA_URL:
                raise RATE_LIMITED
            counts[url] = counts.get(url, 0) + 1
            return FakeResponse(RECORD + b"#" * (counts[url] if url.endswith(".json") else 0))

        with (
            self.environment(),
            mock.patch.object(urllib.request, "urlopen", urlopen),
            mock.patch.object(hub.subprocess, "Popen") as popen,
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            contextlib.redirect_stderr(self.stderr),
        ):
            self.assertEqual(1, hub.main([PROSE_PATH, str(self.out)]))
        popen.assert_not_called()
        self.assertIn("mixed pair was refused", self.stderr.getvalue())

    def test_a_pinned_commit_is_fetched_once(self) -> None:
        self.run_main()
        fetched = [u for u in self.urls() if u != hub.HUB_MAIN_SHA_URL]
        self.assertEqual(len(fetched), 3)

    def test_git_fallback_is_not_run_when_the_api_resolves(self) -> None:
        self.assertEqual(self.run_main(), RESOLVED)
        self.git.assert_not_called()

    def test_token_header_sent_only_when_set(self) -> None:
        self.run_main()
        self.assertIsNone(self.lookup_requests()[-1].get_header("Authorization"))
        self.assertEqual(
            self.lookup_requests()[-1].get_header("Accept"), "application/vnd.github.sha"
        )
        self.run_main(env={"GH_TOKEN": "tok-one"})
        self.assertEqual(self.lookup_requests()[-1].get_header("Authorization"), "Bearer tok-one")
        self.run_main(env={"GITHUB_TOKEN": "tok-two"})
        self.assertEqual(self.lookup_requests()[-1].get_header("Authorization"), "Bearer tok-two")

    def test_token_is_never_printed(self) -> None:
        self.run_main(urllib.error.URLError("offline"), env={"GH_TOKEN": "tok-secret"})
        self.assertNotIn("tok-secret", self.stderr.getvalue())

    def test_caller_value_survives(self) -> None:
        seen = self.run_main(env={"PROSE_GATE_PROVENANCE": "reproducing x@y"})
        self.assertEqual(seen, "reproducing x@y")

    def test_whitespace_only_caller_value_is_overwritten(self) -> None:
        self.assertEqual(self.run_main(env={"PROSE_GATE_PROVENANCE": "  "}), RESOLVED)

    def test_a_failing_script_passes_its_exit_code_through(self) -> None:
        """The script runs in its own process, so this one's environment is never touched."""
        for caller, expected in (("  ", "  "), (None, None)):
            with self.subTest(caller=caller):
                env = {} if caller is None else {"PROSE_GATE_PROVENANCE": caller}
                with (
                    self.environment(env),
                    mock.patch.object(urllib.request, "urlopen", self.opener(SHA_BODY, RAISE)),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(1, hub.main([PROSE_PATH]))
                    self.assertEqual(os.environ.get("PROSE_GATE_PROVENANCE"), expected)

    def test_the_gate_data_file_is_fetched_from_the_same_commit(self) -> None:
        """The gate reads its data file beside itself, so a single-file fetch cannot run it."""
        self.run_main()
        data = ".github/actions/prose-gate/prose-gate.json"
        self.assertTrue(self.urls()[-3].endswith(f"/{SHA}/{data}"), self.urls())
        self.assertTrue(self.urls()[-2].endswith(f"/{SHA}/{TOC_PATH}"), self.urls())

    def test_the_script_runs_through_uv_with_no_project(self) -> None:
        """A project sync would write a lock file and an environment into the caller's tree."""
        child = mock.Mock()
        child.wait.return_value = 3
        with (
            self.environment(),
            mock.patch.object(urllib.request, "urlopen", self.opener(SHA_BODY, RECORD)),
            mock.patch.object(hub.subprocess, "Popen", return_value=child) as popen,
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            contextlib.redirect_stderr(self.stderr),
        ):
            self.assertEqual(3, hub.main([".github/actions/repo-gate/repo_gate.py", "--x"]))
        cmd: list[str] = popen.call_args.args[0]
        self.assertEqual(["run", "--no-project", "--script"], cmd[1:4])
        self.assertEqual(["--x"], cmd[5:])

    def test_a_missing_uv_is_the_gate_not_running(self) -> None:
        with (
            self.environment(),
            mock.patch.object(urllib.request, "urlopen", self.opener(SHA_BODY, RECORD)),
            mock.patch.object(hub.shutil, "which", return_value=None),
            contextlib.redirect_stderr(self.stderr),
        ):
            self.assertEqual(1, hub.main([PROSE_PATH]))
        self.assertIn("uv is not on PATH, so the gate did not run", self.stderr.getvalue())

    def test_lookup_and_fetch_use_separate_timeouts(self) -> None:
        self.run_main()
        self.assertEqual(self.timeouts[0], hub.LOOKUP_TIMEOUT)
        self.assertLess(hub.LOOKUP_TIMEOUT, self.timeouts[1])

    def test_token_header_is_unredirected(self) -> None:
        self.run_main(env={"GH_TOKEN": "tok-one"})
        request = self.lookup_requests()[-1]
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual(request.unredirected_hdrs.get("Authorization"), "Bearer tok-one")


# Runs the snippet as `__main__` with the network stubbed, so its own re-raise is what ends it.
INTERRUPT_LAUNCHER = """
import runpy, sys, urllib.request

class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def read(self):
        return self.body

def urlopen(target, timeout=None):
    url = target if isinstance(target, str) else target.full_url
    return Response(SHA if url.endswith("/commits/main") else b"print('gate')\\n")

SHA = sys.argv[2].encode()
urllib.request.urlopen = urlopen
sys.argv = [sys.argv[1], *sys.argv[3:]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class InterruptTests(unittest.TestCase):
    """A signal mid-run stops the script, removes the fetched tree, and ends the helper by it.

    The script is a stub uv that marks itself started and then sleeps, so the signal lands while
    the helper holds both. The stub sleeps well past the wait that checks the group, so a stub the
    helper failed to stop fails the case. The helper runs under its interpreter directly, since `uv run` would
    exit with a status rather than die by the signal.
    """

    def interrupt(
        self,
        sigs: tuple[signal.Signals, ...],
        group: bool,
        trap: str = "",
        sleep: int = HELD_SECONDS,
        dead_stderr: bool = False,
    ) -> tuple[int, str, list[str]]:
        """Signal the helper mid-run, returning its status, its stderr, and what it left behind.

        With `dead_stderr`, its stderr is a pipe whose reader is already gone, so every write fails.
        """
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        ready, stubs, scratch = outside / "started", outside / "bin", outside / "tmp"
        stubs.mkdir()
        scratch.mkdir()
        uv = stubs / "uv"
        uv.write_text(f'#!/bin/sh\n{trap}: >"{ready}"\nexec sleep {sleep}\n', encoding="utf-8")
        uv.chmod(0o755)
        launcher = outside / "launch.py"
        launcher.write_text(INTERRUPT_LAUNCHER, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
        env.update(
            TMPDIR=str(scratch),
            PYTHONIOENCODING="utf-8",
            PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}",
        )
        cmd = [sys.executable, str(launcher), str(SNIPPET), SHA, PROSE_PATH, "."]
        stderr_target: int = subprocess.PIPE
        if dead_stderr:
            reader, stderr_target = os.pipe()
            os.close(reader)
        try:
            helper = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=stderr_target,
                text=True,
                encoding="utf-8",
                start_new_session=True,
            )
        finally:
            if dead_stderr:
                os.close(stderr_target)
        try:
            wait_until_started(helper, ready)
            self.assertNotEqual([], list(scratch.iterdir()), "the helper holds no fetched tree")
            for sig in sigs:
                (os.killpg if group else os.kill)(helper.pid, sig)
            _, stderr = helper.communicate(timeout=TIMEOUT)
            assert_group_ended(helper.pid)
        finally:
            end_group(helper)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(helper.pid, signal.SIGKILL)
        return helper.returncode, stderr or "", [p.name for p in scratch.iterdir()]

    def test_a_signal_mid_run_stops_the_script_and_removes_the_tree(self) -> None:
        """A SIGTERM straight after a SIGINT is the one `uv run` forwards, and the SIGINT decides."""
        for sigs in ((signal.SIGINT,), (signal.SIGTERM,), (signal.SIGINT, signal.SIGTERM)):
            sig = sigs[0]
            for group in (False, True):
                with self.subTest(signals=[s.name for s in sigs], group=group):
                    status, stderr, left = self.interrupt(sigs, group)
                    self.assertEqual(-sig, status, stderr)
                    self.assertIn(f"hub_fetch_run: interrupted by {sig.name}.", stderr)
                    self.assertNotIn("Traceback", stderr)
                    self.assertEqual([], left)

    def test_a_uv_ignoring_sigterm_is_killed_once_the_stop_times_out(self) -> None:
        """The stub uv ignores SIGTERM and outlives the group wait, so an unbounded wait fails the case."""
        self.assertLess(hub.STOP_TIMEOUT, TIMEOUT)
        status, stderr, left = self.interrupt((signal.SIGTERM,), False, "trap '' TERM\n")
        self.assertEqual(-signal.SIGTERM, status, stderr)
        self.assertIn("hub_fetch_run: interrupted by SIGTERM.", stderr)
        self.assertEqual([], left)

    def test_a_dead_stderr_pipe_still_ends_the_helper_by_the_signal(self) -> None:
        """A Ctrl-C that also ended the reader of `2>&1 | tee log` fails the interrupt line's write.

        Unsuppressed, that write raises out of the handler, and the helper exits 120, not by the signal.
        """
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                status, _, left = self.interrupt((sig,), True, dead_stderr=True)
                self.assertEqual(-sig, status)
                self.assertEqual([], left)


class Exited(Exception):
    """Stands in for `os._exit`, which would end the test process."""


class Stream:
    """A stream logging each write and flush to a shared log, failing those named in `broken`."""

    def __init__(self, name: str, log: list[str], broken: tuple[str, ...] = ()) -> None:
        self.name, self.log, self.broken = name, log, broken

    def act(self, action: str) -> None:
        self.log.append(f"{self.name}.{action}")
        if action in self.broken:
            raise BrokenPipeError(32, "Broken pipe")

    def write(self, text: str) -> int:
        self.act("write")
        return len(text)

    def flush(self) -> None:
        self.act("flush")


class InterruptExitCases:
    """The interrupt line's writes and the exit after them, for a script loaded as `self.module`.

    A test class mixes this in beside `unittest.TestCase`, and patches its script's Windows switch in `windows`.
    """

    module: ModuleType
    assertEqual: Callable[..., None]
    subTest: Callable[..., contextlib.AbstractContextManager[None]]

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        raise NotImplementedError

    def test_each_interrupt_write_runs_whichever_others_fail(self) -> None:
        """Standard output is flushed first, so a merged log shows the line after the last output."""
        order = ["stdout.flush", "stderr.write", "stderr.flush"]
        cases = {
            "nothing fails": ((), ()),
            "stderr is a dead pipe": ((), ("write", "flush")),
            "stdout is a dead pipe": (("flush",), ()),
            "both are dead pipes": (("flush",), ("write", "flush")),
        }
        for name, (stdout, stderr) in cases.items():
            log: list[str] = []
            with (
                self.subTest(name),
                mock.patch.object(self.module, "main", side_effect=KeyboardInterrupt),
                mock.patch.object(sys, "stdout", Stream("stdout", log, stdout)),
                mock.patch.object(sys, "stderr", Stream("stderr", log, stderr)),
            ):
                self.assertEqual(signal.SIGINT, self.module.run([]))
                self.assertEqual(order, list(dict.fromkeys(log)))

    def leave(self, windows: bool, signum: signal.Signals) -> tuple[mock.Mock, mock.Mock, int]:
        """Call reraise where the signal does not end this process, returning what it called.

        That is the `os.kill` mock, the `signal.signal` mock, and the status `os._exit` was given.
        """
        with (
            self.windows(windows),
            mock.patch.object(signal, "signal") as handler,
            mock.patch.object(os, "kill") as kill,
            mock.patch.object(os, "_exit", side_effect=Exited) as leave,
            mock.patch.object(sys, "exit", side_effect=AssertionError("left through sys.exit")),
            contextlib.suppress(Exited),
        ):
            self.module.reraise(signum)
        leave.assert_called_once()
        return kill, handler, leave.call_args.args[0]

    def test_a_signal_that_does_not_end_the_process_leaves_through_os_exit(self) -> None:
        """PID 1 in a container outlives the re-sent signal, and a normal exit there exits 120."""
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                kill, handler, status = self.leave(False, signum)
                handler.assert_called_once_with(signum, signal.SIG_DFL)
                kill.assert_called_once_with(os.getpid(), signum)
                self.assertEqual(128 + signum, status)

    def test_windows_leaves_through_os_exit_with_130(self) -> None:
        """On Windows `os.kill` would exit with the signal number as the status, so 130 stands in."""
        kill, handler, status = self.leave(True, signal.SIGINT)
        kill.assert_not_called()
        handler.assert_not_called()
        self.assertEqual(130, status)


class InterruptExitTests(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `run` installs its handler for both signals."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        hub.received.clear()
        self.addCleanup(hub.received.clear)
        hub.held.clear()
        self.addCleanup(hub.held.clear)
        self.module = hub

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")

    def test_a_signal_as_the_child_starts_still_stops_it(self) -> None:
        """A signal landing inside `Popen` is held until `child` is set, so the stop reaches it.

        The stand-in `Popen` takes the signal once it has a child to return. Raised there, the
        signal would unwind with no `child` to stop, and the `uv run` it started would run on.
        """
        child = mock.Mock()

        def start(cmd: list[str], env: dict[str, str]) -> mock.Mock:
            hub.on_signal(signal.SIGTERM, None)
            return child

        with (
            mock.patch.object(hub, "fetch_all", return_value={"scripts/x.py": b""}),
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            mock.patch.object(hub.subprocess, "Popen", side_effect=start),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertIs(signal.SIGTERM, hub.run(["scripts/x.py"]))
        child.terminate.assert_called_once_with()
        self.assertNotIn(mock.call(), child.wait.call_args_list, "main waited on a stopped run")
        self.assertEqual([], hub.held)

    def test_a_signal_held_while_the_child_fails_to_start_is_still_raised(self) -> None:
        """A signal recorded inside a `Popen` that then raises ends the run by that signal.

        The stand-in `Popen` takes the signal and then fails, so no child is bound to stop.
        The held signal must still reach `run`, rather than the startup error replacing it.
        """

        def start(cmd: list[str], env: dict[str, str]) -> mock.Mock:
            hub.on_signal(signal.SIGTERM, None)
            raise FileNotFoundError(cmd[0])

        stderr = io.StringIO()
        with (
            mock.patch.object(hub, "fetch_all", return_value={"scripts/x.py": b""}),
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            mock.patch.object(hub.subprocess, "Popen", side_effect=start),
            mock.patch.object(hub, "stop") as stop,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertIs(signal.SIGTERM, hub.run(["scripts/x.py"]))
        stop.assert_not_called()
        self.assertIn("interrupted by SIGTERM", stderr.getvalue())
        self.assertEqual([], hub.held)


STOPPED_CHILD = """
import pathlib, signal, sys, time
if sys.argv[3] == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).touch()
time.sleep(float(sys.argv[2]))
"""


@unittest.skipIf(sys.platform == "win32", "Windows has no SIGTERM for a child to ignore")
class StopTests(unittest.TestCase):
    """The stop terminates a child, and kills one that outlasts SIGTERM, so it always ends."""

    def stopped(self, ignore_term: bool, bound: float) -> tuple[int, float]:
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ready = outside / "started"
        mode = "ignore" if ignore_term else "honor"
        child = subprocess.Popen(
            [sys.executable, "-c", STOPPED_CHILD, str(ready), str(TIMEOUT), mode],
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            text=True,
            encoding="utf-8",
            start_new_session=True,
        )
        try:
            wait_until_started(child, ready)
            started = time.monotonic()
            with mock.patch.object(hub, "STOP_TIMEOUT", bound):
                hub.stop(child)
            elapsed = time.monotonic() - started
            assert_group_ended(child.pid)
        finally:
            end_group(child)
        assert child.returncode is not None
        return child.returncode, elapsed

    def test_a_child_that_honors_sigterm_ends_by_it(self) -> None:
        status, _ = self.stopped(ignore_term=False, bound=hub.STOP_TIMEOUT)
        self.assertEqual(-signal.SIGTERM, status)

    def test_a_child_ignoring_sigterm_is_killed_after_the_timeout(self) -> None:
        status, elapsed = self.stopped(ignore_term=True, bound=0.5)
        self.assertEqual(-signal.SIGKILL, status)
        self.assertGreaterEqual(elapsed, 0.5)
        self.assertLess(elapsed, TIMEOUT)


class GitLookupTests(unittest.TestCase):
    """lookup_via_git reads one `git ls-remote` line, and every other shape is a named cause."""

    def lookup(self, run: mock.Mock) -> tuple[str | None, str]:
        with mock.patch.object(hub.subprocess, "run", run):
            found: tuple[str | None, str] = hub.lookup_via_git()
            return found

    def test_one_main_line_is_its_commit(self) -> None:
        done = subprocess.CompletedProcess([], 0, f"{GIT_SHA}\trefs/heads/main\n", "")
        run = mock.Mock(return_value=done)
        self.assertEqual(self.lookup(run), (GIT_SHA, ""))
        args: tuple[list[str], ...]
        kwargs: dict[str, Any]
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["git", "ls-remote", hub.HUB_GIT_URL, "refs/heads/main"])
        self.assertEqual(kwargs["timeout"], hub.LOOKUP_TIMEOUT)
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)

    def test_every_other_shape_names_its_cause(self) -> None:
        line = f"{GIT_SHA}\trefs/heads/main\n"
        cases: list[tuple[str, mock.Mock]] = [
            ("exit 128", mock.Mock(return_value=subprocess.CompletedProcess([], 128, "", "x"))),
            ("FileNotFoundError", mock.Mock(side_effect=FileNotFoundError("git"))),
            ("timed out", mock.Mock(side_effect=subprocess.TimeoutExpired("git", 5))),
        ]
        for out in (
            "",
            GIT_SHA[:8] + "\trefs/heads/main\n",
            line + line,
            GIT_SHA.upper() + line[40:],
        ):
            done = subprocess.CompletedProcess([], 0, out, "")
            cases.append(("unexpected output", mock.Mock(return_value=done)))
        for cause, run in cases:
            with self.subTest(cause=cause, run=run):
                self.assertEqual(self.lookup(run), (None, cause))


DOCKER_LINT = "scripts/docker_lint.py"
DOCKER_LINT_PINS = "scripts/docker-lint-pins/Dockerfile"
LINT_TASKS = {
    "Lint: EditorConfig": "editorconfig-checker",
    "Lint: Workflows": "actionlint",
    "Lint: Markdown": "markdownlint",
    "Lint: Spelling": "cspell",
    "Lint: ShellCheck": "shellcheck",
    "Lint: shfmt": "shfmt",
}
HELPER = "${workspaceFolder}/hub_fetch_run.py"
TASK_SNIPPETS = ("vscode-tasks.json", "vscode-tasks-python.json")
HUSKY_HOOK = ROOT / "catalog" / "snippets" / "husky" / "pre-commit"
PRE_COMMIT_CONFIG = ROOT / "catalog" / "snippets" / "pre-commit" / ".pre-commit-config.yaml"
PYPI_BUILD_ACTION = ROOT / ".github" / "actions" / "pypi-build-default" / "action.yml"
RUFF_EXCLUDE = ("--extend-exclude", "./hub_fetch_run.py", "--force-exclude")


def snippet_tasks(name: str) -> dict[str, dict[str, Any]]:
    """The named snippet's tasks by label. Its only JSONC is a comment on a line of its own."""
    text = (ROOT / "catalog" / "snippets" / "configs" / name).read_text(encoding="utf-8")
    plain = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    tasks: list[dict[str, Any]] = json.loads(plain)["tasks"]
    return {task["label"]: task for task in tasks}


class LintTaskTests(unittest.TestCase):
    def forms(self, task: dict[str, Any]) -> list[list[str]]:
        """Each command line a task can run, its Windows override included where it has one."""
        forms = [[task["command"], *task["args"]]]
        if "windows" in task:
            forms.append([task["windows"]["command"], *task["windows"]["args"]])
        return forms

    def test_each_docker_lint_task_runs_the_wrapper_through_the_helper(self) -> None:
        for name in TASK_SNIPPETS:
            tasks = snippet_tasks(name)
            for label, linter in LINT_TASKS.items():
                for form in self.forms(tasks[label]):
                    with self.subTest(snippet=name, task=label, command=form[0]):
                        self.assertIn(HELPER, form)
                        self.assertEqual(form[-3:], [DOCKER_LINT, "--linter", linter])

    def test_lint_all_runs_every_wrapper_task_and_eol_before_prose(self) -> None:
        """A sequence stops at its first failure, so the whole-repo prose run goes last."""
        for name in TASK_SNIPPETS:
            order = snippet_tasks(name)["Lint: All"]["dependsOn"]
            with self.subTest(snippet=name):
                self.assertLessEqual(set(LINT_TASKS), set(order))
                self.assertEqual(order[-2:], ["Lint: EOL", "Lint: Prose"])

    def test_every_helper_reference_names_the_root_copy(self) -> None:
        """A task naming the helper anywhere but the root fails in a repo that keeps it there."""
        for name in TASK_SNIPPETS:
            for label, task in snippet_tasks(name).items():
                for form in self.forms(task) if "command" in task else []:
                    for prev, arg in zip(["", *form], form, strict=False):
                        if arg.endswith("hub_fetch_run.py") and prev != "--extend-exclude":
                            with self.subTest(snippet=name, task=label, arg=arg):
                                self.assertEqual(arg, HELPER)

    def test_every_carried_ruff_call_skips_the_root_helper(self) -> None:
        """A carrying repo's own ruff config may be stricter than the hub's, so each call excludes the helper itself."""
        tasks = snippet_tasks("vscode-tasks-python.json")
        calls = [" ".join(tasks[label]["args"]) for label in ("ruff format", "ruff check")]
        for path in (HUSKY_HOOK, PRE_COMMIT_CONFIG, PYPI_BUILD_ACTION):
            text = path.read_text(encoding="utf-8")
            calls += [
                line
                for line in text.splitlines()
                if re.search(r"\bruff(@\S+)? (check|format)\b", line)
                and not line.lstrip().startswith(("#", "name:"))
            ]
        self.assertEqual(len(calls), 8)
        for call in calls:
            with self.subTest(call=call):
                self.assertIn(" ".join(RUFF_EXCLUDE), call)

    def test_husky_hook_calls_the_root_copy_after_moving_to_the_top_level(self) -> None:
        """The hook resolves the helper from the repo root, so the move to the top level comes first."""
        lines = HUSKY_HOOK.read_text(encoding="utf-8").splitlines()
        cd = lines.index('cd "$(git rev-parse --show-toplevel)" || exit 1')
        helper = lines.index('hub_fetch_run="$PWD/hub_fetch_run.py"')
        self.assertLess(cd, helper)

    def test_ruff_tasks_take_the_tool_s_own_casing(self) -> None:
        """A carrying repository copies these labels, so a capitalized one is a finding there."""
        hub_tasks: list[dict[str, Any]] = json.loads(
            (ROOT / ".vscode" / "tasks.json").read_text(encoding="utf-8")
        )["tasks"]
        sources = {
            "vscode-tasks-python.json": list(snippet_tasks("vscode-tasks-python.json").values()),
            ".vscode/tasks.json": hub_tasks,
        }
        for source, tasks in sources.items():
            names = [task["label"] for task in tasks]
            names += [name for task in tasks for name in task.get("dependsOn", [])]
            with self.subTest(source=source):
                self.assertLessEqual({"ruff format", "ruff check"}, set(names))
                self.assertEqual(
                    [
                        name
                        for name in names
                        if name.lower().startswith("ruff") and not name.startswith("ruff")
                    ],
                    [],
                )

    def test_no_task_binds_the_live_tree_into_a_container(self) -> None:
        """The wrapper's snapshot is the only mount, so no task may call Docker itself."""
        for name in TASK_SNIPPETS:
            for label, task in snippet_tasks(name).items():
                if "command" in task:
                    with self.subTest(snippet=name, task=label):
                        self.assertNotEqual(task["command"], "docker")


RUFF_PINS = ROOT / ".github" / "actions" / "python-tool-pins" / "requirements.txt"


@unittest.skipUnless(shutil.which("uvx"), "the check runs ruff through uvx")
class CarriedFormatTests(unittest.TestCase):
    """The carried helper is clean under ruff's default rules, import sort, and format.

    `--isolated` reads no config, so these runs pin ruff's built-in defaults and nothing more. A
    carrier keeps its own ruff runs off the helper with its root ruff config or the hook flags. The
    hub's own `ruff format --check` holds it at this repository's line length too.
    """

    def ruff(self, *args: str) -> subprocess.CompletedProcess[str]:
        ruff = ["uvx", "--with-requirements", str(RUFF_PINS), "ruff"]
        return subprocess.run(
            [*ruff, *args, "--isolated", str(SNIPPET)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    def test_default_format_leaves_the_helper_unchanged(self) -> None:
        result = self.ruff("format", "--diff")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_default_import_sort_leaves_the_helper_unchanged(self) -> None:
        result = self.ruff("check", "--select", "I")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_default_lint_rules_pass_the_helper(self) -> None:
        result = self.ruff("check")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


class FetchedWrapperTests(unittest.TestCase):
    """Run the hub's real wrapper from where the helper fetches it, which is outside the tree."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.urls: list[str] = []
        self.real_popen = subprocess.Popen
        self.stdout = ""
        self.stderr = io.StringIO()
        self.commit: str | None = SHA

    def urlopen(self, target: str, timeout: float | None = None) -> FakeResponse:
        self.urls.append(target)
        _, _, path = target.partition(f"{hub.HUB_RAW_BASE}/{self.commit or 'main'}/")
        return FakeResponse((ROOT / path).read_bytes())

    def uv_as_python(self, cmd: list[str], env: dict[str, str]) -> subprocess.Popen[str]:
        """Stand in for `uv run --no-project --script`, with nothing from this tree importable.

        The real Popen is held from before the patch, since the patch replaces it module-wide.
        """
        clean = {k: v for k, v in env.items() if k != "PYTHONPATH"}
        clean["PYTHONIOENCODING"] = "utf-8"
        child = self.real_popen(
            [sys.executable, *cmd[4:]],
            env=clean,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            cwd=self.tmp,
        )
        out, err = child.communicate(timeout=TIMEOUT)
        self.stdout = out + err
        return child

    def run_wrapper(self, *args: str) -> int:
        with (
            mock.patch.object(urllib.request, "urlopen", self.urlopen),
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            mock.patch.object(hub.subprocess, "Popen", self.uv_as_python),
            mock.patch.object(hub, "resolve_main_commit", return_value=self.commit),
            contextlib.redirect_stderr(self.stderr),
        ):
            status: int = hub.main([DOCKER_LINT, *(args or ("--help",))])
            return status

    def test_the_wrapper_runs_with_only_its_pin_manifest_beside_it(self) -> None:
        self.assertEqual(self.run_wrapper(), 0, self.stdout)

    def test_the_wrapper_reads_the_pin_manifest_fetched_beside_it(self) -> None:
        """Zero targets reads the manifest and then stops short of any Docker call."""
        repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=TIMEOUT)
        code = self.run_wrapper("--root", str(repo), "--linter", "shellcheck")
        self.assertEqual(code, 0, self.stdout)
        self.assertIn("COMPLETE lint: zero applicable linters", self.stdout)

    def test_every_companion_is_a_hub_file(self) -> None:
        """A companion path naming no file fails every caller's fetch rather than one test."""
        table: dict[str, tuple[str, ...]] = hub.COMPANIONS
        for script, companions in table.items():
            for path in (script, *companions):
                with self.subTest(path=path):
                    self.assertTrue((ROOT / path).is_file())
        self.assertIn(DOCKER_LINT_PINS, hub.COMPANIONS[DOCKER_LINT])

    def test_the_wrapper_offers_every_linter_a_task_names(self) -> None:
        self.assertEqual(self.run_wrapper(), 0, self.stdout)
        choices = re.search(r"--linter \{([^}]+)\}", self.stdout)
        assert choices is not None, self.stdout
        self.assertLessEqual(set(LINT_TASKS.values()), set(choices.group(1).split(",")))

    def fetched(self, ref: str) -> list[str]:
        return [f"{hub.HUB_RAW_BASE}/{ref}/{path}" for path in (DOCKER_LINT_PINS, DOCKER_LINT)]

    def test_the_wrapper_and_its_manifest_come_from_the_resolved_commit(self) -> None:
        self.assertEqual(self.run_wrapper(), 0, self.stdout)
        self.assertEqual(self.urls, self.fetched(SHA))

    def test_the_run_names_the_hub_commit_it_ran_from(self) -> None:
        """A lint result names its hub commit, so two runs that disagree can be attributed."""
        self.assertEqual(self.run_wrapper(), 0, self.stdout)
        self.assertIn(f"ptr727/ProjectTemplate@{SHA}", self.stderr.getvalue())

    def test_an_unresolved_commit_reads_main_twice_and_says_so(self) -> None:
        """The wrapper and its manifest form a pair, so a second read guards against a mixed one."""
        self.commit = None
        self.assertEqual(self.run_wrapper(), 0, self.stdout)
        self.assertEqual(self.urls, self.fetched("main") * 2)
        self.assertIn("ptr727/ProjectTemplate@main", self.stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
