#!/usr/bin/env python3
"""Tests for how the hub's downloads ride out a short outage of the server they download from.

The Linux host scripts, the Linux bootstrap, and hub_fetch_run.py face a server that refuses or stalls.
The server is local, and the shell scripts reach it through a real curl.

Run as `python3 tests/test_download_retry.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import os
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from collections import Counter
from email.message import Message
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401
from test_cli_usage import sourced_copy
from test_hub_fetch_run import SNIPPET, hub
from test_pre_commit_hook import (
    WAIT_SECONDS,
    assert_group_ended,
    end_group,
    wait_until_started,
)

LINUX = Path(__file__).resolve().parent.parent / "host-setup" / "linux"
BOOTSTRAP = LINUX.parent / "bootstrap.sh"
STALL_LIMIT = "--speed-limit 1 --speed-time 30"
FETCHERS = ("install-tools.sh", "upgrade-host.sh", "setup-github.sh")
BODY = b"first\nsecond\n"
MTIME_SCRIPT = b'#!/usr/bin/env python3\n__version__ = "2.0"\n'

# The scripts name their hosts over https, so a curl function points each request at the local server.
CURL_SHIM = """
curl() {
    local -a args=("${@/#https:\\/\\/*.com\\//$BASE/}")
    command curl "${args[@]/#=https/=http}"
}
"""

# A curl speed check averages over a few seconds, so even a two second limit takes several to trip.
SHORT_STALL = """
curl() {
    local -a args=("$@")
    local i
    for i in "${!args[@]}"; do
        [[ ${args[i]} != --speed-time ]] || args[i + 1]=2
    done
    command curl "${args[@]}"
}
"""

# A run of a whole script takes this curl on PATH, which reaches the local server and nothing over https.
CURL_STUB = """#!/usr/bin/env bash
args=("${@/#https:\\/\\/*.com\\//$BASE/}")
exec "$REAL_CURL" --proto =http "${args[@]}"
"""

# Runs hub_fetch_run.py as `__main__`, its downloads sent to the local server.
FETCH_LAUNCHER = """
import os, pathlib, runpy, sys, time, urllib.request

real_sleep = time.sleep

def sleep(seconds):
    pathlib.Path(os.environ["SLEEPING"]).touch()
    real_sleep(seconds)

time.sleep = sleep

real, base = urllib.request.urlopen, sys.argv[2]

def urlopen(url, timeout=None):
    return real(url.replace("https://raw.githubusercontent.com", base), timeout=timeout)

urllib.request.urlopen = urlopen
sys.argv = [sys.argv[1], *sys.argv[3:]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class Handler(BaseHTTPRequestHandler):
    """Answers by the path's last part.

    `burst` refuses three times first. `reset` resets its first connection, and `short` cuts its first
    body off, and `stall` stops moving part way through its first body. `down`, `later`, `wait`, `missing`, and `cut` never succeed.
    """

    seen: Counter[str]

    def do_GET(self) -> None:
        self.seen[self.path] += 1
        name = self.path.rsplit("/", 1)[-1]
        if name == "latest":
            self.send_response(302)
            self.send_header("Location", f"{self.path.removesuffix('latest')}tag/v2.0")
            self.end_headers()
            return
        if name == "reset" and self.seen[self.path] == 1:
            # A linger of zero makes the close send a reset in place of an orderly end.
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.connection.close()
            return
        if name == "stall" and self.seen[self.path] == 1:
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY[:6])
            self.wfile.flush()
            time.sleep(30)
            return
        if name == "cut" or (name == "short" and self.seen[self.path] == 1):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(BODY)
            return
        asked = {"later": "600", "wait": "30"}.get(name)
        refused = asked or name == "down" or (name == "burst" and self.seen[self.path] <= 3)
        body = b"refused" if refused else MTIME_SCRIPT if name == "git-restore-mtime" else BODY
        self.send_response(404 if name == "missing" else 503 if refused else 200)
        if asked:
            self.send_header("Retry-After", asked)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, format: str, *args: object) -> None:
        pass


class ServerCase(unittest.TestCase):
    """A case with a local server and a directory to download into."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.seen: Counter[str] = Counter()
        handler = type("CaseHandler", (Handler,), {"seen": self.seen})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def requests(self, name: str) -> int:
        return sum(count for path, count in self.seen.items() if path.rsplit("/", 1)[-1] == name)

    def wait_for_request(self, process: subprocess.Popen[str], name: str) -> None:
        deadline = time.monotonic() + WAIT_SECONDS
        while not self.requests(name):
            if process.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(f"no request for {name} arrived")
            time.sleep(0.05)

    def assert_stopped_by(
        self,
        process: subprocess.Popen[str],
        sig: signal.Signals,
        group: bool,
        script: str,
        sleeping: Path | None = None,
    ) -> None:
        """Signal a script waiting to retry, and hold it to ending by that signal well inside the wait.

        `sleeping` is the file a script writes as its wait starts. Without one, the signal follows the
        refused request.
        """
        if sleeping is None:
            self.wait_for_request(process, "wait")
        else:
            wait_until_started(process, sleeping)
        (os.killpg if group else os.kill)(process.pid, sig)
        _, err = process.communicate(timeout=15)
        assert_group_ended(process.pid)
        self.assertEqual(process.returncode, -sig, err)
        self.assertIn(f"{script}: interrupted by {sig.name}.", err)
        self.assertNotIn("Traceback", err)


@unittest.skipUnless(sys.platform == "linux", "drives the Linux scripts' own functions")
@unittest.skipUnless(shutil.which("curl"), "needs curl")
class DownloadCase(ServerCase):
    """A case that runs a shell script's own functions against the server."""

    def start(self, script: str, body: str) -> subprocess.Popen[str]:
        copy = sourced_copy(LINUX / script, self.dir)
        temporary = self.dir / "tmp"
        temporary.mkdir(exist_ok=True)
        process = subprocess.Popen(
            ["bash", "-c", f'source "{copy}"\n{CURL_SHIM}\n{body}\n', script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "BASE": self.base, "OUT": str(self.dir), "TMPDIR": str(temporary)},
            start_new_session=True,
        )
        self.addCleanup(end_group, process)
        return process

    def run_body(self, script: str, body: str) -> subprocess.CompletedProcess[str]:
        process = self.start(script, body)
        out, err = process.communicate(timeout=40)
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)


class TestEveryDownloadBoundsAStall(unittest.TestCase):
    def test_each_scripts_curl_call_passes_the_stall_limit(self) -> None:
        linux = (LINUX / name for name in (*FETCHERS, "install-agents.sh"))
        for script in (BOOTSTRAP, *linux):
            with self.subTest(script=script.name):
                lines = script.read_text(encoding="utf-8").splitlines()
                calls = [li for li in lines if "curl -fsSL" in li and "--connect-timeout" in li]
                self.assertEqual(len(calls), 1, calls)
                self.assertIn(STALL_LIMIT, calls[0])


class TestFetch(DownloadCase):
    """`fetch`, which three of the scripts carry a copy of."""

    def test_a_burst_of_refusals_is_ridden_out(self) -> None:
        body = 'fetch "$BASE/$0/burst" & fetch -o "$OUT/$0.out" "$BASE/$0/file/burst"; wait "$!"'
        running = {script: self.start(script, body) for script in FETCHERS}
        for script, process in running.items():
            with self.subTest(script=script):
                out, err = process.communicate(timeout=40)
                self.assertEqual((process.returncode, out), (0, BODY.decode()), err)
                self.assertEqual((self.dir / f"{script}.out").read_bytes(), BODY)

    def test_a_stall_is_cut_off_and_the_retry_yields_the_body_once(self) -> None:
        body = f"""{SHORT_STALL}
fetch "$BASE/$0/stall" && fetch -o "$OUT/$0.out" "$BASE/$0/file/stall"
"""
        running = {script: self.start(script, body) for script in FETCHERS}
        for script, process in running.items():
            with self.subTest(script=script):
                out, err = process.communicate(timeout=60)
                self.assertEqual((process.returncode, out), (0, BODY.decode()), err)
                self.assertIn("Operation too slow", err)
                self.assertEqual((self.dir / f"{script}.out").read_bytes(), BODY)

    def test_a_wait_past_the_limit_fails_the_download(self) -> None:
        body = 'fetch "$BASE/later" && printf "taken as an answer"'
        for script in FETCHERS:
            with self.subTest(script=script):
                result = self.run_body(script, body)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_a_server_that_outlasted_the_retries_gets_one_try(self) -> None:
        body = """
trap 'SECONDS=$((SECONDS + 60))' USR1
curl() { printf '%s\\n' "$*" >>"$OUT/$0.calls"; kill -s USR1 "$$"; return 22; }
fetch https://one.example/a || :
fetch -o "$OUT/file" https://one.example/b || :
fetch https://two.example/a || :
"""
        for script in FETCHERS:
            with self.subTest(script=script):
                result = self.run_body(script, body)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = (self.dir / f"{script}.calls").read_text(encoding="utf-8").splitlines()
                self.assertEqual(["--retry 6" in call for call in calls], [True, False, True])


class TestInstallTools(DownloadCase):
    """What `install-tools.sh` does with a download that failed."""

    def test_a_refused_tag_lookup_names_no_version(self) -> None:
        shim = 'curl() { command curl "${@/#https:*/$BASE/later}"; }\n'
        result = self.run_body("install-tools.sh", shim + "github_latest_tag owner/tool")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_a_tag_lookup_reads_the_redirect(self) -> None:
        result = self.run_body("install-tools.sh", "github_latest_tag owner/tool")
        self.assertEqual((result.returncode, result.stdout), (0, "v2.0"), result.stderr)

    def test_a_cut_off_download_is_not_installed(self) -> None:
        body = """
apt_install() { :; }
run_root() { printf 'ran %s\\n' "$*"; }
curl() { command curl "${@/#https:\\/\\/raw*/$BASE/cut}"; }
github_latest_tag() { printf 'v2.0'; }
git_restore_mtime_target || printf 'no target\\n'
git_restore_mtime_install || printf 'install failed\\n'
"""
        result = self.run_body("install-tools.sh", body)
        self.assertEqual(result.stdout, "no target\ninstall failed\n", result.stderr)

    def test_a_failed_download_fails_the_tool_and_not_the_run(self) -> None:
        body = """
run_root() { printf 'ran %s\\n' "$*"; }
fetch() { return 1; }
ARCH=amd64
for tool in jq uv; do
    if ! "${tool}_install"; then printf '%s failed\\n' "$tool"; fi
done
"""
        result = self.run_body("install-tools.sh", body)
        self.assertEqual((result.returncode, result.stdout), (0, "jq failed\nuv failed\n"))

    def test_an_installed_download_is_left_alone_when_upstream_cannot_be_read(self) -> None:
        body = """
MODE=upgrade
tool_unshadow() { printf 'unshadowed %s\\n' "$1"; }
for tool in jq uv git-restore-mtime docker; do
    name=${tool//-/_}
    eval "${name}_version() { printf '1.0'; }; ${name}_target() { return 1; }"
    eval "${name}_install() { printf 'installed %s\\n' $tool; }"
done
tool_configured() { return 0; }
for tool in jq uv git-restore-mtime docker; do apply_tool "$tool"; done
printf 'failed: %s\\n' "${FAILED[*]}"
"""
        result = self.run_body("install-tools.sh", body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [line for line in result.stdout.splitlines() if line.startswith(("installed", "unsh"))],
            ["unshadowed docker", "installed docker"],
        )
        self.assertIn("failed: \n", result.stdout)
        for tool in ("jq", "uv", "git-restore-mtime"):
            self.assertIn(f"{tool}: at 1.0", result.stderr)


class TestDebianNextRelease(DownloadCase):
    """`debian_next_codename` in `upgrade-host.sh`, over suites that could not all be read."""

    def test_an_unread_suite_never_skips_a_release_or_reads_as_current(self) -> None:
        body = """
debian_suite_codename() {
    [[ $1 != "$refused" && $refused != all ]] || return 1
    case $1 in oldoldstable) printf one ;; oldstable) printf two ;; stable) printf three ;; esac
}
for refused in none oldoldstable oldstable stable all; do
    for current in one two three; do
        status=0
        next=$(debian_next_codename "$current") || status=$?
        printf '%s %s %s\\n' "$refused" "$current" "${next:-$status}"
    done
done
"""
        result = self.run_body("upgrade-host.sh", body)
        self.assertEqual(result.returncode, 0, result.stderr)
        answers: dict[str, list[str]] = {}
        for line in result.stdout.splitlines():
            refused, _, answer = line.split()
            answers.setdefault(refused, []).append(answer)
        self.assertEqual(
            answers,
            {
                "none": ["two", "three", "1"],
                "oldoldstable": ["2", "three", "1"],
                "oldstable": ["2", "2", "1"],
                "stable": ["two", "2", "2"],
                "all": ["2", "2", "2"],
            },
        )


class TestInstallAgents(DownloadCase):
    """The installer download in `install-agents.sh`, which runs what it fetched."""

    def test_a_refused_installer_is_never_run(self) -> None:
        result = self.run_body("install-agents.sh", 'run_installer "https://example.com/later" cat')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("No such file", result.stderr)

    def test_a_burst_of_refusals_is_ridden_out(self) -> None:
        result = self.run_body("install-agents.sh", 'run_installer "https://example.com/burst" cat')
        self.assertEqual((result.returncode, result.stdout), (0, BODY.decode()), result.stderr)


class TestBootstrap(DownloadCase):
    """The commit lookup and the tree download in `bootstrap.sh`."""

    PREAMBLE = 'MODE=report DIR="$OUT/dir"; mkdir -p "$DIR"; tar() { :; }\n'

    def bootstrap(self, body: str) -> subprocess.CompletedProcess[str]:
        return self.run_body("../bootstrap.sh", self.PREAMBLE + body)

    def test_a_burst_of_refusals_is_ridden_out(self) -> None:
        bodies = {
            "lookup": 'REF=burst; resolve_ref; printf "%s" "$RESOLVED"',
            "download": 'REF=burst; download_tree >/dev/null; printf "%s" "$TREE"',
        }
        running = {
            name: self.start("../bootstrap.sh", self.PREAMBLE.replace("/dir", f"/{name}") + body)
            for name, body in bodies.items()
        }
        answers: dict[str, str] = {}
        for name, process in running.items():
            out, err = process.communicate(timeout=40)
            self.assertEqual(process.returncode, 0, err)
            answers[name] = out
        self.assertEqual(
            answers,
            {"lookup": BODY.decode().rstrip("\n"), "download": f"{self.dir}/download/tree"},
        )
        self.assertEqual(self.requests("burst"), 8)

    def test_a_refusal_no_retry_can_fix_fails_the_download_at_once(self) -> None:
        for ref, status in (("later", "503"), ("missing", "404")):
            with self.subTest(ref=ref):
                result = self.bootstrap(f"REF={ref}; download_tree")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"(HTTP {status})", result.stderr)
                self.assertEqual(self.requests(ref), 1)

    def test_a_lookup_that_fails_names_the_status_and_runs_on(self) -> None:
        result = self.bootstrap('REF=later; resolve_ref; printf "%s." "$RESOLVED"')
        self.assertEqual((result.returncode, result.stdout), (0, "."), result.stderr)
        self.assertIn("(HTTP 503)", result.stderr)

    def test_a_server_that_never_answers_is_not_named_as_a_status(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as closed:
            port = closed.getsockname()[1]
        result = self.bootstrap(
            f"RETRY_SECONDS=1; BASE=http://127.0.0.1:{port}; REF=main; resolve_ref; download_tree"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr.count("(no HTTP answer)"), 2, result.stderr)
        self.assertNotIn("HTTP 000", result.stderr)

    def test_the_downloads_of_a_run_share_one_limit(self) -> None:
        result = self.bootstrap(
            'RETRY_SECONDS=3\nfetch -o "$OUT/file" "$BASE/down" || :\nfetch -o "$OUT/file" "$BASE/burst"'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertGreater(self.requests("down"), 1)
        self.assertEqual(self.requests("burst"), 1)

    def test_a_lookup_that_outlasts_its_share_leaves_the_download_its_retries(self) -> None:
        result = self.bootstrap(
            'RETRY_SECONDS=6; REF=down; resolve_ref\nfetch -o "$OUT/file" "$BASE/burst"'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertGreater(self.requests("burst"), 1)

    def test_a_signal_during_a_retry_wait_ends_the_run_and_removes_its_files(self) -> None:
        stubs, directory = self.dir / "bin", self.dir / "dir"
        stubs.mkdir()
        curl = stubs / "curl"
        curl.write_text(CURL_STUB, encoding="utf-8")
        curl.chmod(0o755)
        real_curl = shutil.which("curl")
        assert real_curl is not None
        env = {
            **os.environ,
            "BASE": self.base,
            "REAL_CURL": real_curl,
            "HOME": str(self.dir),
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        }
        command = ["bash", str(BOOTSTRAP), "--report", "--ref", "wait", "--dir", str(directory)]
        for sig in (signal.SIGINT, signal.SIGTERM):
            for group in (False, True):
                with self.subTest(signal=sig.name, group=group):
                    self.seen.clear()
                    process = subprocess.Popen(
                        command,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        env=env,
                        start_new_session=True,
                    )
                    self.addCleanup(end_group, process)
                    self.assert_stopped_by(process, sig, group, "bootstrap.sh")
                    self.assertEqual([p.name for p in directory.iterdir()], ["tree.lock"])


class TestHubFetchRun(ServerCase):
    """The downloads in `hub_fetch_run.py`, with its waits recorded rather than slept."""

    def setUp(self) -> None:
        super().setUp()
        self.waits: list[float] = []
        for patched in (
            mock.patch.object(hub, "HUB_RAW_BASE", self.base),
            mock.patch.object(hub.time, "sleep", self.waits.append),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def fetch(self, *paths: str) -> dict[str, bytes]:
        return hub.fetch_all("main", paths, hub.Budget())

    def test_a_burst_of_refusals_is_ridden_out(self) -> None:
        self.assertEqual(self.fetch("a/burst", "b/burst"), {"a/burst": BODY, "b/burst": BODY})
        self.assertEqual(self.waits, [1, 2, 4, 1, 2, 4])

    def test_a_refusal_no_retry_can_fix_fails_the_download_at_once(self) -> None:
        for name, cause in (
            ("later", "HTTP Error 503"),
            ("missing", "HTTP Error 404"),
        ):
            with self.subTest(name=name):
                with self.assertRaises(hub.FetchError) as caught:
                    self.fetch(f"a/{name}")
                self.assertIn(cause, repr(caught.exception.cause) + str(caught.exception.cause))
                self.assertEqual((self.requests(name), self.waits), (1, []))

    def test_a_reset_or_cut_off_download_is_fetched_again(self) -> None:
        for name in ("reset", "short"):
            with self.subTest(name=name):
                self.waits.clear()
                self.assertEqual(self.fetch(f"a/{name}"), {f"a/{name}": BODY})
                self.assertEqual((self.requests(name), self.waits), (2, [1]))

    def test_a_download_cut_off_every_time_ends_with_the_limit(self) -> None:
        with self.assertRaises(hub.FetchError) as caught:
            self.fetch("a/cut")
        self.assertIsInstance(caught.exception.cause, http.client.IncompleteRead)
        self.assertGreater(self.requests("cut"), 1)
        self.assertLessEqual(sum(self.waits), hub.RETRY_SECONDS)

    def test_a_refused_connection_is_tried_again(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            # Bound but not listening, so the port refuses and no other process can take it.
            with self.assertRaises(urllib.error.URLError) as caught:
                hub.fetch(f"http://127.0.0.1:{port}/a", hub.Budget())
        self.assertIsInstance(caught.exception.reason, ConnectionRefusedError)
        self.assertEqual(self.waits[:3], [1, 2, 4])

    def test_the_status_reaches_the_message_of_a_run(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch.object(hub.shutil, "which", return_value="uv"),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(hub.main(["scripts/later"]), 1)
        self.assertIn("HTTP Error 503", stderr.getvalue())

    def test_the_files_of_a_run_share_one_limit(self) -> None:
        with self.assertRaises(hub.FetchError) as caught:
            self.fetch("a/burst", "b/down")
        self.assertTrue(caught.exception.url.endswith("/b/down"))
        # The time the refused attempts took comes out of the limit beside the waits.
        self.assertLessEqual(sum(self.waits), hub.RETRY_SECONDS)
        self.assertGreater(sum(self.waits), hub.RETRY_SECONDS - 5)

    def test_a_stall_once_the_limit_is_spent_gets_the_short_timeout(self) -> None:
        for name, last_try_succeeds in (("the last try", False), ("the next file", True)):
            with self.subTest(stalls=name):
                self.assertEqual(self.stalled_run(last_try_succeeds), (30, 5, 65))

    def stalled_run(self, last_try_succeeds: bool) -> tuple[float, float, float]:
        """The first and last timeouts, and the length, of a run refused until its limit is spent."""
        clock = [0.0]
        timeouts: list[float] = []

        def answer(url: str, timeout: float) -> io.BytesIO:
            timeouts.append(timeout)
            if clock[0] < hub.RETRY_SECONDS:
                raise urllib.error.HTTPError(url, 503, "busy", Message(), None)
            if last_try_succeeds and url.endswith("/first"):
                return io.BytesIO(BODY)
            clock[0] += timeout
            raise TimeoutError

        def sleep(seconds: float) -> None:
            clock[0] += seconds

        with (
            mock.patch.object(hub.urllib.request, "urlopen", answer),
            mock.patch.object(hub.time, "monotonic", lambda: clock[0]),
            mock.patch.object(hub.time, "sleep", sleep),
            self.assertRaises(hub.FetchError),
        ):
            self.fetch("first", "second")
        return timeouts[0], timeouts[-1], clock[0]

    def test_a_wait_the_server_asks_for_is_taken_while_it_fits(self) -> None:
        with self.assertRaises(hub.FetchError):
            self.fetch("a/wait")
        self.assertEqual((self.waits, self.requests("wait")), ([30], 2))

    def test_a_retry_after_date_is_read(self) -> None:
        headers = Message()
        headers["Retry-After"] = formatdate(time.time() + 120, usegmt=True)
        asked = hub.retry_after(urllib.error.HTTPError("u", 503, "busy", headers, None))
        self.assertTrue(100 < asked <= 120, asked)

    def test_only_a_failure_a_later_try_can_get_past_is_transient(self) -> None:
        for exc, transient in (
            (TimeoutError(), True),
            (urllib.error.URLError(TimeoutError()), True),
            (urllib.error.URLError(socket.gaierror()), True),
            (urllib.error.URLError(ConnectionRefusedError()), True),
            (ConnectionResetError(), True),
            (http.client.RemoteDisconnected(""), True),
            (http.client.IncompleteRead(b""), True),
            (ssl.SSLEOFError(), True),
            (urllib.error.URLError(ssl.SSLEOFError()), True),
            (ssl.SSLZeroReturnError(), True),
            (urllib.error.URLError(ssl.SSLZeroReturnError()), True),
            (http.client.BadStatusLine(""), False),
            (ssl.SSLError(), False),
            (urllib.error.URLError(ssl.SSLError()), False),
            (ssl.SSLCertVerificationError(), False),
            (urllib.error.URLError(ssl.SSLCertVerificationError()), False),
            (urllib.error.URLError(OSError()), False),
        ):
            with self.subTest(exc=repr(exc)):
                self.assertIs(hub.is_transient(exc), transient)

    @unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
    def test_a_signal_during_a_retry_wait_ends_the_run_and_removes_the_tree(self) -> None:
        stubs = self.dir / "bin"
        stubs.mkdir()
        uv = stubs / "uv"
        uv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        uv.chmod(0o755)
        command = [sys.executable, "-c", FETCH_LAUNCHER, str(SNIPPET), self.base, "scripts/wait"]
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                self.seen.clear()
                # Each signal has its own, so one run's failure cannot fail the next.
                scratch, sleeping = self.dir / f"tmp-{sig.name}", self.dir / f"sleeping-{sig.name}"
                scratch.mkdir()
                env = {
                    **os.environ,
                    "TMPDIR": str(scratch),
                    "SLEEPING": str(sleeping),
                    "PYTHONIOENCODING": "utf-8",
                    "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                }
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    start_new_session=True,
                )
                self.addCleanup(end_group, process)
                self.assert_stopped_by(process, sig, False, "hub_fetch_run", sleeping)
                self.assertEqual(list(scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
