"""Tests for scripts/gh_graphql.py, the shared GraphQL transport and cursor walker."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gh_graphql
from test_pre_commit_hook import WAIT_SECONDS, assert_group_ended


def answering(code: int, payload: object, stderr: str = "") -> gh_graphql.Runner:
    """A runner standing in for `gh`, answering `payload` as JSON."""
    return lambda argv: (code, json.dumps(payload), stderr)


class RequestCase(unittest.TestCase):
    def test_a_clean_response_returns_its_data(self) -> None:
        got = gh_graphql.request("q", {}, run=answering(0, {"data": {"a": 1}}))
        self.assertEqual(got.data, {"a": 1})
        self.assertEqual(got.tolerated, [])

    def test_the_failures_raise_and_never_exit(self) -> None:
        for label, run in (
            ("nonzero without errors", answering(1, {"data": {}}, "denied")),
            ("not json", lambda argv: (0, "nope", "")),
            ("not an object", answering(0, ["x"])),
            ("errors", answering(0, {"data": {"a": 1}, "errors": [{"path": ["a"]}]})),
            ("null data", answering(0, {"data": None})),
            ("data not an object", answering(0, {"data": []})),
        ):
            with self.subTest(label=label), self.assertRaises(gh_graphql.GraphQLError):
                gh_graphql.request("q", {}, run=run)

    def test_a_null_node_raises_naming_where_it_sat(self) -> None:
        data = {"repo": {"issues": {"nodes": [{"labels": {"nodes": [None, {"name": "x"}]}}]}}}
        with self.assertRaises(gh_graphql.NullNodeError) as caught:
            gh_graphql.request("q", {}, run=answering(0, {"data": data}))
        self.assertIsInstance(caught.exception, gh_graphql.GraphQLError)
        self.assertEqual("repo.issues.nodes.labels", caught.exception.where)

    def test_a_response_without_a_null_node_has_none_to_name(self) -> None:
        data = {"a": {"nodes": [{"b": {"nodes": []}}]}, "c": [1, None]}
        self.assertIsNone(gh_graphql.null_node(data))

    def test_a_bare_nodes_list_holding_a_null_is_named_nodes(self) -> None:
        self.assertEqual("nodes", gh_graphql.null_node({"nodes": [None]}))

    def test_a_failed_launch_raises_graphql_error(self) -> None:
        with (
            unittest.mock.patch("subprocess.Popen", side_effect=OSError("no gh")),
            self.assertRaises(gh_graphql.GraphQLError) as caught,
        ):
            gh_graphql.run_subprocess(["gh"])
        self.assertIn("could not run gh", str(caught.exception))

    def test_the_detail_is_bounded(self) -> None:
        with self.assertRaises(gh_graphql.GraphQLError) as caught:
            gh_graphql.request("q", {}, run=answering(1, None, "x" * 5000))
        self.assertEqual(len(caught.exception.detail), gh_graphql.DETAIL_CAP)

    def test_only_errors_the_caller_names_are_tolerated(self) -> None:
        payload = {"data": {"a": 1}, "errors": [{"path": ["x"]}]}
        got = gh_graphql.request("q", {}, run=answering(1, payload), tolerate=lambda e: True)
        self.assertEqual(got.tolerated, payload["errors"])
        with self.assertRaises(gh_graphql.GraphQLError):
            gh_graphql.request("q", {}, run=answering(1, payload), tolerate=lambda e: False)

    def test_tolerated_errors_with_null_data_still_raise(self) -> None:
        payload = {"data": None, "errors": [{"path": ["x"]}]}
        with self.assertRaises(gh_graphql.GraphQLError):
            gh_graphql.request("q", {}, run=answering(1, payload), tolerate=lambda e: True)


class ArgvCase(unittest.TestCase):
    def test_types_and_lists(self) -> None:
        argv = gh_graphql.build_argv("Q", {"s": "123", "n": 5, "xs": ["a", "b"]})
        self.assertEqual(
            argv,
            ["gh", "api", "graphql", "-f", "query=Q", "-f", "s=123", "-F", "n=5"]
            + ["-f", "xs[]=a", "-f", "xs[]=b"],
        )


def pages(
    *cursors: tuple[bool, str | None],
) -> tuple[Callable[[str | None], dict[str, Any]], list[str | None]]:
    """A fetch returning one page per call under `a.b`, each page shaped by `cursors`."""
    calls: list[str | None] = []

    def fetch(after: str | None) -> dict[str, Any]:
        calls.append(after)
        more, cursor = cursors[len(calls) - 1]
        return {
            "a": {"tag": len(calls), "b": {"pageInfo": {"hasNextPage": more, "endCursor": cursor}}}
        }

    return fetch, calls


class WalkCase(unittest.TestCase):
    def test_follows_every_page_and_yields_the_parent(self) -> None:
        fetch, calls = pages((True, "c1"), (True, "c2"), (False, None))
        got = list(gh_graphql.walk(fetch, ("a", "b")))
        self.assertEqual([p["tag"] for p in got], [1, 2, 3])
        self.assertEqual(calls, [None, "c1", "c2"])

    def test_starts_after_the_cursor_given(self) -> None:
        fetch, calls = pages((False, None))
        list(gh_graphql.walk(fetch, ("a", "b"), "start"))
        self.assertEqual(calls, ["start"])

    def test_the_path_is_a_parameter_at_any_depth(self) -> None:
        def fetch(after: str | None) -> dict[str, Any]:
            return {"x": {"page": {"pageInfo": {"hasNextPage": False}}}}

        self.assertEqual(len(list(gh_graphql.walk(fetch, ("x", "page")))), 1)
        self.assertEqual(len(list(gh_graphql.walk(lambda a: {"page": {}}, ("page",)))), 1)

    def test_a_cursor_that_does_not_advance_raises(self) -> None:
        for cursor in (None, "", "start"):
            with self.subTest(cursor=cursor):
                fetch, calls = pages((True, cursor), (True, cursor), (True, cursor))
                with self.assertRaises(gh_graphql.GraphQLError):
                    list(gh_graphql.walk(fetch, ("a", "b"), "start"))
                self.assertLessEqual(len(calls), 1)

    def test_a_missing_connection_raises(self) -> None:
        for data in ({}, {"a": None}, {"a": {"b": None}}):
            with self.subTest(data=data), self.assertRaises(gh_graphql.GraphQLError):
                list(gh_graphql.walk(lambda after, d=data: d, ("a", "b")))  # type: ignore[misc]

    def test_a_strict_walk_refuses_a_page_without_page_info(self) -> None:
        for page in (None, {}, {"endCursor": "c"}):
            with self.subTest(page=page):
                data = {"a": {"b": {"pageInfo": page}}}

                def fetch(after: str | None, data: Any = data) -> Any:
                    return data

                self.assertEqual(len(list(gh_graphql.walk(fetch, ("a", "b")))), 1)
                with self.assertRaises(gh_graphql.GraphQLError):
                    list(gh_graphql.walk(fetch, ("a", "b"), strict_page=True))

    def test_stopping_early_reads_no_further_page(self) -> None:
        fetch, calls = pages((True, "c1"), (True, "c2"))
        next(gh_graphql.walk(fetch, ("a", "b")))
        self.assertEqual(calls, [None])


class OriginSlugCase(unittest.TestCase):
    def test_every_url_form_yields_the_lowercase_slug(self) -> None:
        for url in (
            "https://github.com/Acme/Widget.git",
            "https://github.com/acme/widget",
            "https://github.com/acme/widget/",
            "git@github.com:ACME/widget.git",
            "ssh://git@github.com/acme/widget.git",
        ):
            with self.subTest(url=url):
                self.assertEqual(gh_graphql.origin_slug(url), "acme/widget")
        self.assertIsNone(gh_graphql.origin_slug("widget"))


class TransportRetryCase(unittest.TestCase):
    """A read is run again after a transport failure, and nothing else is ever sent twice."""

    RESET = "stream error: stream ID 1; CANCEL; received from peer"

    def scripted(self, *answers: tuple[int, str, str]) -> tuple[gh_graphql.Runner, list[list[str]]]:
        calls: list[list[str]] = []
        queue = list(answers)

        def run(argv: list[str]) -> tuple[int, str, str]:
            calls.append(argv)
            return queue.pop(0)

        return run, calls

    def test_each_transport_marker_is_read_again_until_it_answers(self) -> None:
        for stderr in (
            self.RESET,
            "read: connection reset by peer",
            "wsarecv: An existing connection was forcibly closed by the remote host.",
            "wsarecv: An established connection was aborted by the software in your host machine.",
            "http2: server sent GOAWAY and closed the connection; LastStreamID=1",
            "http2: client connection lost",
            "unexpected EOF",
            'Post "https://api.github.com/graphql": EOF',
            "gh: Bad Gateway (HTTP 502)",
            "HTTP 503: Service Unavailable",
            "gh: Gateway Timeout (HTTP 504)",
        ):
            with self.subTest(stderr=stderr):
                run, calls = self.scripted((1, "", stderr), (0, "[]", ""))
                waits: list[float] = []
                got = gh_graphql.run_read(["gh", "api", "x"], run=run, sleep=waits.append)
                self.assertEqual(got, (0, "[]", ""))
                self.assertEqual(len(calls), 2)
                self.assertEqual(waits, [gh_graphql.TRANSPORT_RETRY_DELAYS[0]])

    def test_a_failure_outlasting_the_delays_returns_the_last_attempt(self) -> None:
        attempts = len(gh_graphql.TRANSPORT_RETRY_DELAYS) + 1
        run, calls = self.scripted(*[(1, "", f"{self.RESET} {n}") for n in range(attempts)])
        waits: list[float] = []
        got = gh_graphql.run_read(["gh"], run=run, sleep=waits.append)
        self.assertEqual(got, (1, "", f"{self.RESET} {attempts - 1}"))
        self.assertEqual(len(calls), attempts)
        self.assertEqual(tuple(waits), gh_graphql.TRANSPORT_RETRY_DELAYS)

    def test_an_answer_is_never_read_again(self) -> None:
        for answer in (
            (1, "", "gh: Not Found (HTTP 404)"),
            (1, "", "gh: Server Error (HTTP 500)"),
            (1, "", "HTTP 5020 is not a status"),
            (1, "", "denied"),
            (1, "", "Field 'eof' doesn't exist on type 'Query'"),
            (0, "not json", ""),
            (0, "[]", self.RESET),
        ):
            with self.subTest(answer=answer):
                run, calls = self.scripted(answer)
                got = gh_graphql.run_read(["gh"], run=run, sleep=self.fail)
                self.assertEqual((got, len(calls)), (answer, 1))

    def test_a_query_is_read_again_and_a_mutation_is_sent_once(self) -> None:
        failed = subprocess.CompletedProcess([], 1, "", self.RESET)
        answered = subprocess.CompletedProcess([], 0, json.dumps({"data": {"a": 1}}), "")
        for query, sends in (
            ("query { viewer { login } }", 2),
            ("  { viewer { login } }", 2),
            ("query($n:Int!){ x }", 2),
            ("mutation($id:ID!){ x }", 1),
            ("queryish { x }", 1),
        ):
            with (
                self.subTest(query=query),
                unittest.mock.patch.object(
                    gh_graphql, "run_with_deadline", side_effect=[failed, answered]
                ) as run,
                unittest.mock.patch.object(time, "sleep") as sleep,
            ):
                try:
                    gh_graphql.request(query, {})
                except gh_graphql.GraphQLError:
                    self.assertEqual(sends, 1)
                self.assertEqual(run.call_count, sends)
                self.assertEqual(sleep.call_count, sends - 1)

    def test_an_explicit_runner_is_used_as_given(self) -> None:
        run, calls = self.scripted((1, "", self.RESET))
        with self.assertRaises(gh_graphql.GraphQLError):
            gh_graphql.request("query { x }", {}, run=run)
        self.assertEqual(len(calls), 1)


OTHER_HOST = "ghe.example.invalid"


class HostPinCase(unittest.TestCase):
    """An exported GH_HOST naming another host never reaches a child, since `gh` would follow it."""

    def test_a_child_runs_on_github_com_whatever_host_the_caller_exported(self) -> None:
        """A real child reads the GH_HOST it was given, which is the host `gh` would target."""
        argv = [sys.executable, "-c", "import os; print(os.environ['GH_HOST'])"]
        with unittest.mock.patch.dict(os.environ, {"GH_HOST": OTHER_HOST}):
            code, out, err = gh_graphql.run_subprocess(argv)
        self.assertEqual((code, out.strip()), (0, "github.com"), err)

    def test_the_pin_keeps_the_rest_of_the_environment(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"GH_HOST": OTHER_HOST, "PIN_PROBE": "kept"}):
            env = gh_graphql.pinned_env()
        self.assertEqual((env["GH_HOST"], env["PIN_PROBE"]), ("github.com", "kept"))

    def test_a_graphql_request_runs_on_github_com(self) -> None:
        envs: list[dict[str, str]] = []

        def run(argv: list[str], timeout: None, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            envs.append(kwargs["env"])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"data": {}}), "")

        with (
            unittest.mock.patch.dict(os.environ, {"GH_HOST": OTHER_HOST}),
            unittest.mock.patch.object(gh_graphql, "run_with_deadline", run),
        ):
            gh_graphql.request("query { viewer { login } }", {})
        self.assertEqual([env["GH_HOST"] for env in envs], ["github.com"])


# A run of `run_subprocess` whose signal arrives before `Popen` has returned the child to its caller.
SIGNAL_IN_POPEN = """
import signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
import gh_graphql, interrupt

start = subprocess.Popen.__init__

def started_then_signalled(self, *args, **kwargs):
    start(self, *args, **kwargs)
    signal.raise_signal(signal.Signals(int(sys.argv[2])))

subprocess.Popen.__init__ = started_then_signalled
held = [sys.executable, "-c", "import time; time.sleep(int(__import__('sys').argv[1]))", sys.argv[3]]
interrupt.exit_with(interrupt.run("probe", lambda: gh_graphql.run_subprocess(held)[0]))
"""


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver either signal for a script")
class InterruptCase(unittest.TestCase):
    @unittest.skipIf(
        signal.getsignal(signal.SIGINT) is signal.SIG_IGN,
        "the script keeps a SIGINT it inherits as ignored, as a background job's is",
    )
    def test_a_signal_while_the_child_starts_leaves_no_child(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                process = subprocess.Popen(
                    [sys.executable, "-c", SIGNAL_IN_POPEN, str(SCRIPTS), str(int(sig))]
                    + [str(5 * WAIT_SECONDS)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                try:
                    self.assertEqual(process.wait(timeout=WAIT_SECONDS), -sig)
                    assert_group_ended(process.pid)
                finally:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


class SiblingImportCase(unittest.TestCase):
    """A script run by path from another directory still finds the module beside it."""

    def test_both_scripts_run_from_elsewhere(self) -> None:
        with tempfile.TemporaryDirectory() as elsewhere:
            for script in ("handoff.py", "pr_review.py"):
                with self.subTest(script=script):
                    r = subprocess.run(
                        [sys.executable, str(SCRIPTS / script), "--help"],
                        cwd=elsewhere,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                        check=False,
                    )
                    self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
