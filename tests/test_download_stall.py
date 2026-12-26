#!/usr/bin/env python3
"""Tests that a download which starts and then stops moving ends, and that its retry is whole.

The server is local, and each script's own `fetch` reaches it through a real curl.
The stall time is shortened by the curl function the test puts in front of the real one.

Run as `python3 tests/test_download_stall.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import no_live_gh  # noqa: F401
from test_cli_usage import sourced_copy

HOST_SETUP = Path(__file__).resolve().parent.parent / "host-setup"
FETCHERS = ("install-tools.sh", "upgrade-host.sh", "setup-github.sh")
LIMIT = "--speed-limit 1 --speed-time 30"
BODY = b"first\nsecond\n"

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


class TestEveryFetchBoundsAStall(unittest.TestCase):
    def test_each_scripts_fetch_passes_the_stall_limit(self) -> None:
        scripts = [HOST_SETUP / "bootstrap.sh", *(HOST_SETUP / "linux" / s for s in FETCHERS)]
        for script in scripts:
            with self.subTest(script=script.name):
                text = script.read_text(encoding="utf-8")
                body = text.split("\nfetch() {\n", 1)[1].split("\n}\n", 1)[0]
                calls = [line for line in body.splitlines() if "curl -fsSL" in line]
                self.assertEqual(len(calls), 1, calls)
                self.assertIn(LIMIT, calls[0])


@unittest.skipUnless(sys.platform == "linux", "drives the Linux scripts' own functions")
@unittest.skipUnless(shutil.which("curl"), "needs curl")
class TestAStalledDownload(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        seen: Counter[str] = Counter()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            """Sends part of the first body for a path and then nothing, and all of each later one."""

            def do_GET(self) -> None:
                seen[self.path] += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                if seen[self.path] == 1:
                    self.wfile.write(BODY[:6])
                    self.wfile.flush()
                    release.wait(60)
                else:
                    self.wfile.write(BODY)

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        # Cleanups run last first, so the held handlers are released before the server closes.
        self.addCleanup(release.set)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.seen = seen

    def test_a_stall_is_cut_off_and_the_retry_yields_the_body_once(self) -> None:
        processes = {}
        for script in FETCHERS:
            case = self.dir / script
            case.mkdir()
            copy = sourced_copy(HOST_SETUP / "linux" / script, case)
            # One fetch writes to a pipe and one to a file, since a retry can truncate only the file.
            body = f"""source "{copy}"
{SHORT_STALL}
fetch "{self.base}/{script}/pipe" >"{case}/pipe"
fetch -o "{case}/file" "{self.base}/{script}/file"
"""
            processes[case] = subprocess.Popen(
                ["bash", "-c", body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(processes[case].kill)
        deadline = time.monotonic() + 60
        for case, process in processes.items():
            with self.subTest(script=case.name):
                _, err = process.communicate(timeout=max(1.0, deadline - time.monotonic()))
                self.assertEqual(process.returncode, 0, err)
                self.assertIn("Operation too slow", err)
                self.assertEqual((case / "pipe").read_bytes(), BODY)
                self.assertEqual((case / "file").read_bytes(), BODY)


if __name__ == "__main__":
    unittest.main()
