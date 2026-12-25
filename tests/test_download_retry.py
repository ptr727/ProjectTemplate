#!/usr/bin/env python3
"""Tests for how the Linux host scripts ride out a short outage of the server they download from.

Each script's own functions run against a real curl and a local server that refuses on purpose.

Run as `python3 tests/test_download_retry.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LINUX = Path(__file__).resolve().parent.parent / "host-setup" / "linux"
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


class Handler(BaseHTTPRequestHandler):
    """Answers by path: `burst` refuses three times first, and `down`, `later`, and `cut` never succeed."""

    seen: Counter[str]

    def do_GET(self) -> None:
        self.seen[self.path] += 1
        name = self.path.rsplit("/", 1)[-1]
        if name == "latest":
            self.send_response(302)
            self.send_header("Location", f"{self.path.removesuffix('latest')}tag/v2.0")
            self.end_headers()
            return
        if name == "cut":
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(BODY)
            return
        refused = name in ("down", "later") or (name == "burst" and self.seen[self.path] <= 3)
        body = b"refused" if refused else MTIME_SCRIPT if name == "git-restore-mtime" else BODY
        self.send_response(503 if refused else 200)
        if name == "later":
            self.send_header("Retry-After", "600")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, format: str, *args: object) -> None:
        pass


@unittest.skipUnless(sys.platform == "linux", "drives the Linux scripts' own functions")
@unittest.skipUnless(shutil.which("curl"), "needs curl")
class DownloadCase(unittest.TestCase):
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

    def start(self, script: str, body: str) -> subprocess.Popen[str]:
        lines = (LINUX / script).read_text(encoding="utf-8").rstrip("\n").split("\n")
        self.assertEqual(lines[-1], 'main "$@"', f"{script} no longer ends with its main call")
        program = self.dir / script
        program.write_text("\n".join([*lines[:-1], CURL_SHIM, body, ""]), encoding="utf-8")
        temporary = self.dir / "tmp"
        temporary.mkdir(exist_ok=True)
        return subprocess.Popen(
            ["bash", str(program)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "BASE": self.base, "OUT": str(self.dir), "TMPDIR": str(temporary)},
            start_new_session=True,
        )

    def run_body(self, script: str, body: str) -> subprocess.CompletedProcess[str]:
        process = self.start(script, body)
        try:
            out, err = process.communicate(timeout=40)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)


class TestFetch(DownloadCase):
    """`fetch`, which three of the scripts carry a copy of."""

    def test_a_burst_of_refusals_is_ridden_out(self) -> None:
        body = 'fetch "$BASE/$0/burst" & fetch -o "$0.out" "$BASE/$0/file/burst"; wait "$!"'
        running = {script: self.start(script, body) for script in FETCHERS}
        for script, process in running.items():
            with self.subTest(script=script):
                out, err = process.communicate(timeout=40)
                self.assertEqual((process.returncode, out), (0, BODY.decode()), err)
                self.assertEqual((self.dir / f"{script}.out").read_bytes(), BODY)

    def test_a_wait_past_the_limit_fails_the_download(self) -> None:
        body = 'fetch "$BASE/later" && printf "taken as an answer"'
        for script in FETCHERS:
            with self.subTest(script=script):
                result = self.run_body(script, body)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_a_stop_mid_download_ends_by_the_signal_and_leaves_nothing(self) -> None:
        for script in FETCHERS:
            for signum in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(script=script, signal=signum.name):
                    self.seen.clear()
                    process = self.start(script, 'fetch "$BASE/down"')
                    try:
                        deadline = time.monotonic() + 10
                        while not self.seen["/down"] and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue(self.seen["/down"], "the download never started")
                        os.killpg(process.pid, signum)
                        _, err = process.communicate(timeout=10)
                    finally:
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.communicate()
                    self.assertEqual(process.returncode, -signum, err)
                    self.assertIn(f"interrupted by {signum.name}", err)
                    self.assertEqual(list((self.dir / "tmp").iterdir()), [])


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

    def test_later_downloads_try_once_after_one_spent_its_retries(self) -> None:
        body = """
trap 'SECONDS=$((SECONDS + 60))' USR1
curl() { printf '%s\\n' "$*" >>"$OUT/calls"; kill -s USR1 "$$"; return 22; }
fetch "$BASE/down" || :
fetch "$BASE/down" || :
"""
        result = self.run_body("install-tools.sh", body)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = (self.dir / "calls").read_text(encoding="utf-8").splitlines()
        self.assertIn("--retry 6", first)
        self.assertNotIn("--retry", second)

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


if __name__ == "__main__":
    unittest.main()
