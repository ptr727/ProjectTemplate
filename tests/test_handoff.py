#!/usr/bin/env python3
"""Exercise handoff.py's chain model, refusals, and write ordering against a stubbed `gh`.

Every case here drives the real subcommands through a fake `gh` holding an in-memory repository.
That is because the properties under test are about what the script decides and in what order it
writes, not about GitHub. The one thing a stub cannot prove is that `gh` accepts these argument lists.
So each write case asserts the argv it produced rather than only its effect.

Two refusals earn cases of their own because the chain exists to fix them. An ambiguous track is
never resolved by picking. A fleet repository missing the label refuses rather than reporting
an empty chain, which is the silent failure the `decision` label already demonstrated fleet-wide.
A repository outside the fleet warns instead. Its cases prove the warning path never writes
anything but the one label `new --create-label` asks for.

Run as `python3 tests/test_handoff.py`, or under
`python3 -m unittest discover -s tests`.
"""

import argparse
import contextlib
import copy
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from collections.abc import Callable
from pathlib import Path
from typing import Any

import no_live_gh  # noqa: F401

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import handoff

REAL_REGISTRY = handoff.registry


def setUpModule() -> None:
    """Read `o/r` as a fleet repository unless a case says otherwise.

    The write scope reads the registry before every write, and the real one lists no `o`.
    So without this every write case would test the scope refusal instead of what it names.
    """
    patcher = unittest.mock.patch.object(handoff, "registry", lambda: ("o", {"r"}))
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def marked(body: str, track: str, round_: int, previous: int | None) -> str:
    return handoff.with_marker(body, track, round_, previous)


def read_marker(body: str, number: int) -> dict[str, str]:
    """The metadata block a case expects to be there, asserted rather than assumed."""
    marker = handoff.parse_marker(body, number)
    assert marker is not None, f"#{number} carries no handoff metadata block"
    return marker


def subcommands() -> dict[str, argparse.ArgumentParser]:
    """The declared subcommands, read off the parser rather than restated here."""
    for action in handoff.build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    raise AssertionError("handoff.build_parser declares no subcommands")


def projected(row: dict[str, Any], argv: list[str]) -> dict[str, Any]:
    """`row` cut down to the fields `--json` asked for, the way real `gh` answers.

    A fake returning every field regardless is a fake that models a superset of the tool.
    A caller reading a field it never asked for then passes here and raises against `gh`. That is
    exactly what happened. `open_handoffs` did not request `state`, and `cmd_new` read it. 65
    green cases said nothing because this stub handed the field over anyway.
    """
    if "--json" not in argv:
        return dict(row)
    wanted = argv[argv.index("--json") + 1].split(",")
    return {field: row[field] for field in wanted if field in row}


def fields(argv: list[str]) -> dict[str, list[str]]:
    """Every `-f`/`-F` field of a `gh api` call, keyed by name, each value a list in call order."""
    out: dict[str, list[str]] = {}
    for flag, pair in itertools.pairwise(argv):
        if flag in ("-f", "-F"):
            key, _, value = pair.partition("=")
            out.setdefault(key.removesuffix("[]"), []).append(value)
    return out


def connection(
    rows: list[Any], more: bool = False, cursor: str | None = None, *, enabled: bool = True
) -> str:
    """`rows` as one page of the issue connection `handoff.LIST_QUERY` reads."""
    page = {"hasNextPage": more, "endCursor": cursor}
    issues = {"pageInfo": page, "nodes": rows}
    return json.dumps({"data": {"repository": {"hasIssuesEnabled": enabled, "issues": issues}}})


class FakeGh:
    """An in-memory repository `handoff.gh` reads and writes, recording every argv it is given.

    It honors `--json`, `--state`, `--label`, and `--limit`, and the GraphQL list's labels,
    states, page size, cursor, and node selection. A stub looser than the tool it stands in for is
    a stub that green-lights a crash.

    It also refuses any call carrying no `--repo`, apart from `repo view`.
    That call names its repository positionally and is refused instead where that name is no OWNER/NAME. Real `gh`
    would answer a call missing its repository by resolving it from the working directory's
    remote. That is the failure this whole script is built against. Without this the argument
    could be dropped from any call site with every case still green. The GraphQL list names its
    repository as `owner` and `name` instead, and is refused alike.
    """

    def __init__(
        self,
        issues: dict[int, dict[str, Any]] | None = None,
        *,
        label: bool = True,
        issues_on: bool = True,
        fork: bool = True,
    ) -> None:
        self.issues = issues or {}
        self.label = label
        self.issues_on = issues_on
        self.fork = fork
        self.refuse_label = False
        self.calls: list[list[str]] = []
        self.next_number = 1001
        self.comment_id = 0
        # A close that reports success and leaves the issue open.
        # That is the state the read-back after every close exists to catch.
        self.refuse_close = False

    def __call__(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:2] == ["repo", "view"]:
            if "/" not in argv[2]:
                raise AssertionError(f"{' '.join(argv)} names no OWNER/NAME repository")
            flags = {"hasIssuesEnabled": self.issues_on, "isFork": self.fork}
            return json.dumps(projected(flags, argv))
        if argv[:2] == ["api", "graphql"]:
            return self._graphql(argv)
        if "--repo" not in argv:
            raise AssertionError(
                f"{' '.join(argv)} carries no --repo, so real gh would resolve the repository "
                "from the working directory instead of the one named"
            )
        head = (argv[0], argv[1])
        if head == ("label", "list"):
            return json.dumps([{"name": handoff.LABEL}] if self.label else [{"name": "bug"}])
        if head == ("label", "create"):
            if not self.refuse_label:
                self.label = argv[2] == handoff.LABEL
            return ""
        if head == ("issue", "list"):
            return json.dumps([projected(row, argv) for row in self._list(argv)])
        if head == ("issue", "view"):
            # An issue this repository does not hold is what `gh` exits non-zero on.
            # `run_gh` turns that into an Execution, so the fake stands in for the same thing.
            # Raising a KeyError instead would model a failure no caller has a reader for.
            if int(argv[2]) not in self.issues:
                raise handoff.Execution(f"gh issue view failed rc=1 for #{argv[2]}")
            return json.dumps(projected(self.issues[int(argv[2])], argv))
        if head == ("issue", "create"):
            return self._create(argv)
        if head == ("issue", "comment"):
            return self._comment(argv)
        if head == ("issue", "close"):
            if not self.refuse_close:
                self.issues[int(argv[2])]["state"] = "CLOSED"
            return f"Closed issue #{argv[2]}\n"
        if head == ("issue", "edit"):
            return self._edit(argv)
        raise AssertionError(f"the fake was given an unmodeled call: {argv}")

    def _list(self, argv: list[str]) -> list[dict[str, Any]]:
        state = argv[argv.index("--state") + 1].upper()
        rows = [
            row
            for row in self.issues.values()
            if row["state"] == state
            and ("--label" not in argv or self._labeled(row, argv[argv.index("--label") + 1]))
        ]
        limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else len(rows)
        return rows[:limit]

    def _graphql(self, argv: list[str]) -> str:
        """One page of `handoff.LIST_QUERY`, newest first, its cursor the offset of the next row.

        The owner and name stand in for `--repo`, so a call naming no repository is refused here too.
        """
        f = fields(argv)
        if (
            len(f.get("owner", [])) != 1
            or len(f.get("name", [])) != 1
            or not all((*f["owner"], *f["name"]))
        ):
            raise AssertionError(f"{' '.join(argv)} names no OWNER/NAME repository")
        rows = sorted(
            (
                row
                for row in self.issues.values()
                if row["state"] in f["states"]
                and all(self._labeled(row, name) for name in f["labels"])
            ),
            key=lambda row: row["number"],
            reverse=True,
        )
        query = f["query"][0]
        declared: dict[str, str] = dict(re.findall(r"\$(\w+):\s*([\w\[\]!]+)", query))
        passed = set(f) - {"query"}
        required = {k for k, kind in declared.items() if kind.endswith("!")}
        if not passed <= set(declared) or not required <= passed:
            raise AssertionError(f"passed {sorted(passed)} against declared {sorted(declared)}")
        if not any(a == "-F" and b.startswith("first=") for a, b in itertools.pairwise(argv)):
            raise AssertionError("first must go through -F, or GitHub reads it as a string")
        first = int(f["first"][0])
        if not 1 <= first <= 100:
            raise AssertionError(f"first={first} is outside GitHub's 1 to 100")
        selected = re.search(r"nodes\s*\{([^}]*)\}", query)
        if selected is None:
            raise AssertionError("the query selects no nodes")
        node = selected.group(1).split()
        nested = "labels(" in selected.group(1)
        start = int(f.get("after", ["0"])[0])
        end = start + first
        nodes = [{k: row[k] for k in node if k in row} for row in rows[start:end]]
        if nested:
            for shaped, row in zip(nodes, rows[start:end], strict=True):
                shaped["labels"] = {"nodes": list(row.get("labels") or [])}
        return connection(nodes, end < len(rows), str(end), enabled=self.issues_on)

    @staticmethod
    def _labeled(row: dict[str, Any], name: str) -> bool:
        return any(label["name"] == name for label in row.get("labels") or [])

    def _create(self, argv: list[str]) -> str:
        number = self.next_number
        self.next_number += 1
        body = Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8")
        # The labels come from argv rather than from a constant.
        # That is `projected`'s reason applied to a write.
        # A fake labeling an issue the call never asked to label proves nothing.
        # An unlabeled handoff is invisible to every read the script makes.
        labels = [{"name": argv[i + 1]} for i, arg in enumerate(argv) if arg == "--label"]
        self.issues[number] = {
            "number": number,
            "title": argv[argv.index("--title") + 1],
            "body": body,
            "state": "OPEN",
            "createdAt": "2026-09-09T00:00:00Z",
            "updatedAt": "2026-09-09T00:00:00Z",
            "closedAt": None,
            "url": f"https://github.com/o/r/issues/{number}",
            "labels": labels,
            "comments": [],
        }
        return f"https://github.com/o/r/issues/{number}\n"

    def _comment(self, argv: list[str]) -> str:
        """Append one comment, its URL carrying an id that is unique in this repository."""
        self.comment_id += 1
        url = f"https://github.com/o/r/issues/{argv[2]}#issuecomment-{self.comment_id}"
        row = self.issues.get(int(argv[2]))
        if row is not None:
            text = Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8")
            row.setdefault("comments", []).append(note(text, url))
        return f"{url}\n"

    def _edit(self, argv: list[str]) -> str:
        row = self.issues[int(argv[2])]
        if "--body-file" in argv:
            row["body"] = Path(argv[argv.index("--body-file") + 1]).read_text(encoding="utf-8")
        if "--title" in argv:
            row["title"] = argv[argv.index("--title") + 1]
        return f"https://github.com/o/r/issues/{argv[2]}\n"


def note(body: str, url: str = "u", association: str = "OWNER", **over: object) -> dict[str, Any]:
    """One issue comment as `gh issue view --json comments` renders it."""
    return {
        "body": body,
        "url": url,
        "authorAssociation": association,
        "isMinimized": False,
        **over,
    }


def doubled(track: str) -> str:
    """A body carrying two metadata blocks, which is the shape a hand edit produces."""
    return f"{handoff.render_marker(track, 1, None)}\n{handoff.render_marker(track, 2, None)}\n"


def link(
    number: int, track: str, round_: int, previous: int | None, **over: object
) -> dict[str, Any]:
    """One handoff issue as `gh` renders it, marked unless a case overrides the body."""
    row = {
        "number": number,
        "title": handoff.TITLE.format(track=track, subject=f"round {round_}"),
        "body": marked(f"body of round {round_}", track, round_, previous),
        "state": "OPEN",
        "createdAt": "2026-09-01T00:00:00Z",
        "updatedAt": "2026-09-01T00:00:00Z",
        "closedAt": None,
        "url": f"https://github.com/o/r/issues/{number}",
        "labels": [{"name": handoff.LABEL}],
        "comments": [],
    }
    row.update(over)
    return row


def body_file(case: unittest.TestCase, text: str) -> str:
    """A handoff body on disk, removed when the case that asked for it finishes."""
    directory = tempfile.mkdtemp()
    path = Path(directory) / "handoff.md"
    path.write_text(text, encoding="utf-8")
    case.addCleanup(shutil.rmtree, directory)
    return str(path)


def run(fake: FakeGh, *argv: str) -> tuple[int, str, str]:
    """One `main` call against the fake, returning its code and both streams."""
    return run_with(fake, *argv)


def run_with(transport: Callable[[list[str]], str], *argv: str) -> tuple[int, str, str]:
    """One `main` call against any `run_gh` stand-in, so a case can wrap the fake."""
    out, err = io.StringIO(), io.StringIO()
    with (
        unittest.mock.patch.object(handoff, "run_gh", transport),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = handoff.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class MarkerCase(unittest.TestCase):
    """The chain is read from the metadata block, so a body edit never breaks it."""

    def test_the_block_is_the_last_line(self) -> None:
        body = marked("first\n\nsecond", "default", 3, 12)
        self.assertTrue(body.rstrip().endswith("previous=12 -->"))
        self.assertIn("second", body)

    def test_rewriting_replaces_rather_than_appends(self) -> None:
        once = marked("text", "lane", 1, None)
        twice = marked(once, "lane", 2, 9)
        self.assertEqual(len(handoff.MARKER.findall(twice)), 1)
        self.assertEqual(
            handoff.parse_marker(twice, 1),
            {
                "track": "lane",
                "round": "2",
                "previous": "9",
            },
        )

    def test_a_body_with_no_block_reads_as_none(self) -> None:
        self.assertIsNone(handoff.parse_marker("nothing here", 1))

    def test_a_crlf_body_still_chains(self) -> None:
        """GitHub returns CRLF for anything typed in its web UI, and one Edit must not unchain."""
        body = "notes\r\n\r\n<!-- handoff: v1 track=default round=2 previous=11 -->\r\n"
        self.assertEqual(
            read_marker(body, 12), {"track": "default", "round": "2", "previous": "11"}
        )

    def test_a_track_outside_the_slug_grammar_reads_as_no_block(self) -> None:
        """A lane no command can address must refuse rather than list as current."""
        for track in ("Lane", "lane_two", "lane.two", "-lane"):
            with self.subTest(track=track):
                body = f"<!-- handoff: v1 track={track} round=1 previous=none -->\n"
                self.assertIsNone(handoff.parse_marker(body, 1))

    def test_two_blocks_refuse_rather_than_pick(self) -> None:
        body = f"{handoff.render_marker('a', 1, None)}\n{handoff.render_marker('b', 2, None)}\n"
        with self.assertRaises(handoff.Refusal) as caught:
            handoff.parse_marker(body, 7)
        self.assertIn("#7", str(caught.exception))

    def test_a_retitled_issue_still_chains(self) -> None:
        """Nothing parses the title, which is what lets it carry a human subject."""
        row = link(20, "default", 2, 19, title="Something a maintainer renamed it to")
        self.assertEqual(read_marker(row["body"], 20)["track"], "default")


def fleet(case: unittest.TestCase, member: bool = True) -> None:
    """Pin a registry owned by `o` that lists `o/r` or not, for the rest of the case."""
    names = {"r"} if member else set()
    patcher = unittest.mock.patch.object(handoff, "registry", lambda: ("o", names))
    patcher.start()
    case.addCleanup(patcher.stop)


class LabelCase(unittest.TestCase):
    """A fleet repository missing the label refuses rather than reporting an empty chain."""

    def setUp(self) -> None:
        fleet(self)

    def test_a_missing_label_refuses_and_names_the_fix(self) -> None:
        code, _, err = run(FakeGh(label=False), "current", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("configure.sh apply", err)
        self.assertIn(handoff.LABEL, err)

    def test_create_label_is_refused_on_a_fleet_repository(self) -> None:
        """There the fleet label set is the fix, and one label alone would hide the drift."""
        fake = FakeGh(label=False)
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
            "--create-label",
        )
        self.assertEqual(code, 1)
        self.assertIn("unregistered fork", err)
        self.assertIn("configure.sh apply", err)
        self.assertEqual([c[:2] for c in fake.calls], [["label", "list"]])

    def test_a_full_label_window_refuses_rather_than_reporting_the_label_absent(self) -> None:
        """Otherwise the caller is sent to re-apply a set that may already be applied."""

        def crowded(argv: list[str]) -> str:
            if argv[:2] == ["label", "list"]:
                return json.dumps([{"name": f"l{n}"} for n in range(handoff.WINDOW)])
            raise AssertionError("should not get past the label read")

        err = io.StringIO()
        with (
            unittest.mock.patch.object(handoff, "run_gh", crowded),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            code = handoff.main(["current", "--repo", "o/r"])
        self.assertEqual(code, 1)
        self.assertIn("fills the read window", err.getvalue())

    def test_the_label_is_checked_before_every_subcommand(self) -> None:
        """Every one of them, read off the parser, rather than the two that are easy to drive."""
        extra = {
            "resume": [],
            "chain": [],
            "new": ["--title", "T", "--body-file", body_file(self, "w")],
            "close": ["--body-file", body_file(self, "w")],
        }
        names = set(subcommands())
        self.assertGreaterEqual(len(names), 6)
        for cmd in sorted(names):
            with self.subTest(cmd=cmd):
                fake = FakeGh(label=False)
                argv = [cmd, *extra.get(cmd, [])]
                self.assertEqual(run(fake, *argv, "--repo", "o/r")[0], 1)
                self.assertEqual(fake.calls[0][:2], ["label", "list"])


class OutsideFleetLabelCase(unittest.TestCase):
    """An unregistered fork with no label warns, and writes only the label it is asked to."""

    def setUp(self) -> None:
        fleet(self, member=False)

    def new(self, fake: FakeGh, *extra: str) -> tuple[int, str, str]:
        return run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
            *extra,
        )

    def test_a_read_warns_and_answers_as_an_empty_chain(self) -> None:
        for cmd in ("current", "resume", "chain"):
            with self.subTest(cmd=cmd):
                fake = FakeGh(label=False)
                code, _, err = run(fake, cmd, "--repo", "o/r")
                self.assertEqual(code, 1)
                self.assertIn("warning:", err)
                self.assertIn(f"gh label create {handoff.LABEL} --repo o/r", err)
                self.assertIn("no handoff on track", err)
                self.assertNotIn("configure.sh", err)
                self.assertEqual([c[:2] for c in fake.calls], [["label", "list"], ["repo", "view"]])

    def test_json_on_a_fork_without_the_label_is_an_empty_array(self) -> None:
        code, out, err = run(FakeGh(label=False), "tracks", "--repo", "o/r", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("warning:", err)

    def test_tracks_warns_and_lists_nothing(self) -> None:
        code, out, err = run(FakeGh(label=False), "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("(no open", out)
        self.assertIn("warning:", err)

    def test_new_without_the_flag_refuses_and_names_it(self) -> None:
        fake = FakeGh(label=False)
        code, _, err = self.new(fake)
        self.assertEqual(code, 1)
        self.assertIn("--create-label", err)
        self.assertNotIn("configure.sh", err)
        self.assertFalse(any(c[:2] == ["label", "create"] for c in fake.calls))
        self.assertFalse(any(c[:2] == ["issue", "create"] for c in fake.calls))

    def test_new_with_the_flag_creates_the_label_then_the_first_link(self) -> None:
        """The label is confirmed before the issue that needs it, and no chain read is made."""
        fake = FakeGh(label=False)
        code, out, _ = self.new(fake, "--create-label")
        self.assertEqual(code, 0, out)
        self.assertEqual(
            [c[:2] for c in fake.calls],
            [
                ["repo", "view"],
                ["label", "list"],
                ["label", "create"],
                ["label", "list"],
                ["issue", "create"],
            ],
        )
        self.assertEqual(fake.calls[2][2], handoff.LABEL)
        filed = fake.issues[1001]
        self.assertEqual([label["name"] for label in filed["labels"]], [handoff.LABEL])
        marker = read_marker(filed["body"], 1001)
        self.assertEqual((marker["round"], marker["previous"]), ("1", "none"))

    def test_a_dry_run_with_the_flag_writes_nothing(self) -> None:
        fake = FakeGh(label=False)
        code, out, _ = self.new(fake, "--create-label", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn(f"would run: gh label create {handoff.LABEL}", out)
        self.assertIn("would run: gh issue create", out)
        self.assertEqual([c[:2] for c in fake.calls], [["repo", "view"], ["label", "list"]])
        self.assertFalse(fake.label)

    def test_a_body_new_would_refuse_creates_no_label(self) -> None:
        """Otherwise the refusal comes after a write, which leaves the fork half-changed."""
        fake = FakeGh(label=False)
        missing = str(Path(tempfile.mkdtemp()) / "absent.md")
        self.addCleanup(shutil.rmtree, Path(missing).parent)
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "T",
            "--body-file",
            missing,
            "--create-label",
        )
        self.assertEqual(code, 1)
        self.assertIn("could not read the body file", err)
        self.assertFalse(any(c[:2] == ["label", "create"] for c in fake.calls))

    def test_the_body_is_read_once_and_that_read_is_filed(self) -> None:
        """A second read could see a changed file after the label exists, and warns twice."""
        fake = FakeGh(label=False)
        path = body_file(self, "x" * (handoff.WARN_BYTES + 1))
        reads: list[Path] = []
        real = handoff.body_from

        def counted(p: Path) -> str:
            reads.append(p)
            return real(p)

        with unittest.mock.patch.object(handoff, "body_from", counted):
            code, out, err = run(
                fake,
                "new",
                "--repo",
                "o/r",
                "--title",
                "T",
                "--body-file",
                path,
                "--create-label",
            )
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(reads), 1)

    def test_an_unconfirmed_label_create_fails_before_filing(self) -> None:
        fake = FakeGh(label=False)
        fake.refuse_label = True
        code, _, err = self.new(fake, "--create-label")
        self.assertEqual(code, 2)
        self.assertIn("not confirmed", err)
        self.assertFalse(any(c[:2] == ["issue", "create"] for c in fake.calls))

    def test_issues_turned_off_are_named_and_stop_the_label_create(self) -> None:
        code, _, err = run(FakeGh(label=False, issues_on=False), "current", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("gh repo edit o/r --enable-issues", err)
        fake = FakeGh(label=False, issues_on=False)
        code, _, err = self.new(fake, "--create-label")
        self.assertEqual(code, 1)
        self.assertIn("--enable-issues", err)
        self.assertFalse(any(c[:2] == ["label", "create"] for c in fake.calls))

    def test_a_repository_under_another_owner_refuses_before_any_other_call(self) -> None:
        """A mistyped owner would otherwise put a label on a stranger's repository, then an issue."""
        for argv in (("current",), ("tracks",)):
            with self.subTest(argv=argv):
                fake = FakeGh(label=False)
                code, _, err = run(fake, *argv, "--repo", "stranger/r")
                self.assertEqual(code, 1)
                self.assertIn("not under o", err)
                self.assertEqual([c[:2] for c in fake.calls], [["label", "list"]])
        fake = FakeGh(label=False)
        code, _, _ = run(
            fake,
            "new",
            "--repo",
            "stranger/r",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
            "--create-label",
        )
        self.assertEqual(code, 1)
        self.assertEqual([c[:2] for c in fake.calls], [])

    def test_an_unregistered_repository_that_is_not_a_fork_is_drift(self) -> None:
        """It belongs in the registry, so it refuses as drift rather than taking a lone label."""
        fake = FakeGh(label=False, fork=False)
        code, _, err = run(fake, "tracks", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("registry drift", err)
        self.assertIn("configure.sh apply", err)
        fake = FakeGh(label=False, fork=False)
        code, _, _ = self.new(fake, "--create-label")
        self.assertEqual(code, 1)
        self.assertEqual([c[:2] for c in fake.calls], [["repo", "view"]])

    def test_the_label_created_is_the_fleet_set_s_own_definition(self) -> None:
        rows: list[dict[str, Any]] = json.loads(handoff.LABELS.read_text(encoding="utf-8"))
        want = next(row for row in rows if row["name"] == handoff.LABEL)
        fake = FakeGh(label=False)
        self.assertEqual(self.new(fake, "--create-label")[0], 0)
        argv = next(c for c in fake.calls if c[:2] == ["label", "create"])
        self.assertEqual(argv[argv.index("--color") + 1], want["color"])
        self.assertEqual(argv[argv.index("--description") + 1], want["description"])

    def test_close_refuses_without_the_label(self) -> None:
        fake = FakeGh(label=False)
        code, _, err = run(fake, "close", "--repo", "o/r", "--body-file", body_file(self, "w"))
        self.assertEqual(code, 1)
        self.assertIn("no handoff on track 'default' to close", err)
        self.assertEqual([c[:2] for c in fake.calls], [["repo", "view"], ["label", "list"]])


class WriteScopeCase(unittest.TestCase):
    """The writes are bounded whatever the label state, since a label opens no write by itself."""

    def setUp(self) -> None:
        fleet(self, member=False)

    def new(self, fake: FakeGh, repo: str) -> tuple[int, str, str]:
        return run(fake, "new", "--repo", repo, "--title", "T", "--body-file", body_file(self, "w"))

    def test_a_labeled_repository_under_another_owner_takes_no_call_and_no_write(self) -> None:
        fake = FakeGh()
        code, _, err = self.new(fake, "stranger/r")
        self.assertEqual(code, 1)
        self.assertIn("writes nothing there", err)
        self.assertEqual(fake.calls, [])
        fake = FakeGh()
        args = ("--body-file", body_file(self, "w"))
        code, _, _ = run(fake, "close", "--repo", "stranger/r", *args)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, [])

    def test_a_labeled_unregistered_repository_that_is_not_a_fork_takes_no_write(self) -> None:
        fake = FakeGh(fork=False)
        code, _, err = self.new(fake, "o/r")
        self.assertEqual(code, 1)
        self.assertIn("registry drift", err)
        self.assertEqual([c[:2] for c in fake.calls], [["repo", "view"]])
        fake = FakeGh(fork=False)
        code, _, _ = run(fake, "close", "--repo", "o/r", "--body-file", body_file(self, "w"))
        self.assertEqual(code, 1)
        self.assertEqual([c[:2] for c in fake.calls], [["repo", "view"]])

    def test_a_labeled_unregistered_fork_files_and_asks_once_whether_it_is_one(self) -> None:
        fake = FakeGh()
        code, out, err = self.new(fake, "o/r")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(sum(c[:2] == ["repo", "view"] for c in fake.calls), 1)
        self.assertTrue(any(c[:2] == ["issue", "create"] for c in fake.calls))

    def test_a_read_of_a_labeled_repository_under_another_owner_stays_open(self) -> None:
        fake = FakeGh()
        code, out, _ = run(fake, "tracks", "--repo", "stranger/r")
        self.assertEqual(code, 0)
        self.assertIn("(no open", out)

    def test_a_registered_repository_costs_no_extra_request(self) -> None:
        fleet(self)
        fake = FakeGh()
        self.assertEqual(self.new(fake, "o/r")[0], 0)
        self.assertFalse(any(c[:2] == ["repo", "view"] for c in fake.calls))


class FleetRegistryCase(unittest.TestCase):
    """Membership is read from the hub's registry, and an unreadable one is not an empty one."""

    def test_the_registry_reads_lowercased_with_the_hub_in_it(self) -> None:
        owner, names = REAL_REGISTRY()
        self.assertEqual(owner, "ptr727")
        self.assertIn("projecttemplate", names)

    def test_membership_is_compared_case_insensitively_on_the_live_path(self) -> None:
        """A mixed-case registered repository is drift on the fleet path, never a fork's warning."""
        fleet(self)
        for repo in ("O/R", "o/R"):
            with self.subTest(repo=repo):
                fake = FakeGh(label=False)
                code, _, err = run(fake, "tracks", "--repo", repo)
                self.assertEqual(code, 1)
                self.assertIn("configure.sh apply", err)
                self.assertEqual([c[:2] for c in fake.calls], [["label", "list"]])

    def test_an_unreadable_registry_fails_rather_than_reading_as_empty(self) -> None:
        missing = Path(tempfile.mkdtemp()) / "repos.json"
        self.addCleanup(shutil.rmtree, missing.parent)
        with (
            unittest.mock.patch.object(handoff, "REGISTRY", missing),
            self.assertRaises(handoff.Execution),
        ):
            REAL_REGISTRY()

    def test_a_malformed_registry_fails_rather_than_reading_as_empty(self) -> None:
        bad = Path(tempfile.mkdtemp()) / "repos.json"
        self.addCleanup(shutil.rmtree, bad.parent)
        for data in ({"owner": "o", "repos": [{"name": 7}]}, {"owner": 7, "repos": []}):
            with self.subTest(data=data):
                bad.write_text(json.dumps(data), encoding="utf-8")
                with (
                    unittest.mock.patch.object(handoff, "REGISTRY", bad),
                    self.assertRaises(handoff.Execution) as caught,
                ):
                    REAL_REGISTRY()
                self.assertIn("could not read the fleet registry", str(caught.exception))


class CurrentCase(unittest.TestCase):
    """Exactly one open handoff per track, and anything else is reported rather than resolved."""

    def test_no_open_handoff_is_a_refusal_naming_the_track(self) -> None:
        code, _, err = run(FakeGh(), "current", "--repo", "o/r", "--track", "lane")
        self.assertEqual(code, 1)
        self.assertIn("'lane'", err)

    def test_two_on_one_track_refuses_and_names_both(self) -> None:
        fake = FakeGh({4: link(4, "lane", 1, None), 5: link(5, "lane", 2, 4)})
        code, _, err = run(fake, "current", "--repo", "o/r", "--track", "lane")
        self.assertEqual(code, 1)
        self.assertIn("#4", err)
        self.assertIn("#5", err)

    def test_an_unmarked_open_handoff_refuses_and_says_how_to_settle_it(self) -> None:
        fake = FakeGh({6: link(6, "lane", 1, None, body="hand-written, no block")})
        code, _, err = run(fake, "current", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("#6", err)
        self.assertIn("by hand", err)

    def test_one_on_the_track_prints_number_and_url(self) -> None:
        fake = FakeGh({8: link(8, "default", 4, 7)})
        code, out, _ = run(fake, "current", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#8", out)
        self.assertIn("https://github.com/o/r/issues/8", out)
        self.assertIn("round=4", out)

    def test_a_sibling_track_does_not_answer_for_this_one(self) -> None:
        """Parallel lanes each close their own predecessor, so neither reads the other's state."""
        fake = FakeGh({9: link(9, "other", 1, None)})
        self.assertEqual(run(fake, "current", "--repo", "o/r", "--track", "lane")[0], 1)


class NullLabelNodeCase(unittest.TestCase):
    """A null label node reports as a read that did not run, where it once raised TypeError."""

    def test_a_null_label_node_is_an_execution_failure(self) -> None:
        body = {
            "repository": {
                "hasIssuesEnabled": True,
                "issues": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [{"number": 1, "labels": {"nodes": [None, {"name": "handoff"}]}}],
                },
            }
        }
        with (
            unittest.mock.patch.object(
                handoff, "gh_runner", lambda argv: (0, json.dumps({"data": body}), "")
            ),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.labeled("o/r", "OPEN", 10, "open handoffs")
        self.assertIn("null node", str(caught.exception))


class ExitCodeCase(unittest.TestCase):
    """A finding and the check not having run never share a code."""

    def test_an_execution_failure_is_two(self) -> None:
        def boom(argv: list[str]) -> str:
            raise handoff.Execution("gh issue list failed rc=1")

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(handoff, "run_gh", boom),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = handoff.main(["current", "--repo", "o/r"])
        self.assertEqual(code, 2)
        self.assertIn("failed", err.getvalue())

    def test_a_full_read_window_refuses_rather_than_undercounting(self) -> None:
        rows = {n: link(n, f"lane-{n}", 1, None) for n in range(1, handoff.WINDOW + 1)}
        code, _, err = run(FakeGh(rows), "tracks", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("window", err)

    def test_a_long_unreadable_list_is_cut_the_way_gh_stderr_is(self) -> None:
        """A refusal nobody can read is a refusal that does not land."""
        rows = {
            n: link(n, "lane", 1, None, state="CLOSED", body=f"no block on issue number {n}")
            for n in range(1, 400)
        }
        code, _, err = run(FakeGh(rows), "chain", "--repo", "o/r", "--track", "lane")
        self.assertEqual(code, 1)
        self.assertIn("more character(s) not shown", err)
        self.assertLess(len(err), handoff.STDERR_CAP + 500)

    def test_a_full_closed_window_refuses_only_where_no_link_was_found(self) -> None:
        """A closed link past the window reads as a track that never had one, which orphans it."""
        rows = {
            n: link(n, f"lane-{n}", 1, None, state="CLOSED")
            for n in range(1, handoff.CLOSED_WINDOW + 1)
        }
        code, _, err = run(FakeGh(rows), "chain", "--repo", "o/r", "--track", "absent-lane")
        self.assertEqual(code, 1)
        self.assertIn("fills the read window", err)
        self.assertIn("second chain beside the first", err)

    def test_a_full_closed_window_does_not_block_a_track_it_did_contain(self) -> None:
        """Closed links accumulate one per round, so refusing on a full page alone is a wall."""
        rows = {
            n: link(n, f"lane-{n}", 1, None, state="CLOSED")
            for n in range(1, handoff.CLOSED_WINDOW + 1)
        }
        code, out, _ = run(FakeGh(rows), "chain", "--repo", "o/r", "--track", "lane-7")
        self.assertEqual(code, 0)
        self.assertIn("#7", out)

    def test_a_closed_head_reads_the_closed_list_once_per_command(self) -> None:
        """A second read would let the head and its doubts come from two snapshots."""
        rows = {1: link(1, "lane", 1, None, state="CLOSED")}
        gh = FakeGh(rows)
        code, _, _ = run(gh, "chain", "--repo", "o/r", "--track", "lane")
        self.assertEqual(code, 0)
        reads = [c for c in gh.calls if c[:2] == ["api", "graphql"] and "states[]=CLOSED" in c]
        self.assertEqual(len(reads), 1)

    def test_a_usage_error_refuses_at_one_rather_than_sharing_argparse_s_two(self) -> None:
        """Two is the command not having run, so a mistyped flag must not land on it."""
        err = io.StringIO()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(err):
            handoff.main(["current", "--repo", "justaname"])
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("refused:", err.getvalue())

    def test_a_round_below_one_never_reaches_the_block(self) -> None:
        """`round=0` parses nowhere, so writing it labels an issue no read can ever see again."""
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            handoff.main(["chain", "--repo", "o/r", "--track", "lane", "--limit", "0"])

    def test_a_history_or_limit_below_one_is_a_usage_error(self) -> None:
        for flag, cmd in (("--history", "resume"), ("--limit", "chain")):
            with (
                self.subTest(flag=flag),
                self.assertRaises(SystemExit),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                handoff.main([cmd, "--repo", "o/r", flag, "0"])

    def test_a_three_part_repo_is_a_usage_error(self) -> None:
        """OWNER/NAME has one slash, and `o/r/x` is the near-miss a bare check still admits."""
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            handoff.main(["current", "--repo", "o/r/x"])

    def test_an_unknown_flag_refuses_at_one_too(self) -> None:
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            handoff.main(["current", "--repo", "o/r", "--nonsense"])
        self.assertEqual(caught.exception.code, 1)

    def test_an_unmodeled_exception_is_two_rather_than_cpython_s_one(self) -> None:
        """CPython exits 1 on an uncaught exception, which would read as a refusal."""

        def wrong_shape(argv: list[str]) -> str:
            if argv[:2] == ["label", "list"]:
                return json.dumps([{"name": handoff.LABEL}])
            # A row of the right shape carrying a timestamp `gh` would never emit.
            # No reader validates that, because none could name every field's own grammar.
            return connection([{"number": 1, "updatedAt": None, "title": "t", "body": ""}])

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(handoff, "run_gh", wrong_shape),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = handoff.main(["tracks", "--repo", "o/r"])
        self.assertEqual(code, 2)
        self.assertIn("unmodeled", err.getvalue())

    def test_a_track_that_is_not_a_slug_is_a_usage_error(self) -> None:
        for track in ("Not A Slug", "sess\n", "lane\ttwo"):
            with (
                self.subTest(track=track),
                self.assertRaises(SystemExit),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                handoff.main(["current", "--repo", "o/r", "--track", track])


class DeafEdit(FakeGh):
    """A repository that reports an edit as done and keeps the old body."""

    def _edit(self, argv: list[str]) -> str:
        return f"https://github.com/o/r/issues/{argv[2]}\n"


WRITES = (["issue", "create"], ["issue", "comment"], ["issue", "edit"], ["issue", "close"])


def writes_of(fake: FakeGh) -> list[list[str]]:
    """The write calls a run made, in order, each cut to its subcommand."""
    return [c[:2] for c in fake.calls if c[:2] in WRITES]


class NewCase(unittest.TestCase):
    """Archive the outgoing round, then replace the body, so a failure loses no round."""

    def body_file(self, text: str) -> str:
        return body_file(self, text)

    def test_an_open_head_is_archived_then_replaced_in_place(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, 29)})
        code, out, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "comment"], ["issue", "edit"]])
        self.assertEqual(fake.issues[30]["state"], "OPEN")
        self.assertNotIn(1001, fake.issues)
        self.assertEqual(handoff.round_text(fake.issues[30]["body"]), "work")
        self.assertEqual(fake.issues[30]["title"], "Session Handoff [default]: Next")
        archived = fake.issues[30]["comments"][0]["body"]
        self.assertTrue(
            archived.startswith(
                "## Round 2, closed 2026-09-01: Session Handoff [default]: round 2\n"
            )
        )
        self.assertIn("body of round 2", archived)
        self.assertIn("track=default round=2 closed=2026-09-01", archived)
        self.assertEqual(out.splitlines()[-1], "#30")

    def test_an_archived_round_goes_through_a_file_rather_than_the_command_line(self) -> None:
        """A round near the body cap exceeds a Windows command line, and a dry run prints it."""
        fake = FakeGh({30: link(30, "default", 2, None)})
        args = ("--title", "N", "--body-file", self.body_file("w"))
        code, out, _ = run(fake, "new", "--repo", "o/r", *args, "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("gh issue comment 30 --repo o/r --body-file <body-file>", out)
        self.assertNotIn("body of round 2", out)

    def test_a_round_mark_from_an_account_without_write_access_is_no_round(self) -> None:
        """Anyone can comment on a public issue, so an outsider's mark neither blocks nor fakes."""
        row = link(30, "default", 2, None)
        row["comments"] = [
            note(handoff.archive("planted", "default", 2, "2026-09-01", "x"), association="NONE"),
            note(handoff.archive("hidden", "default", 2, "2026-09-01", "x"), isMinimized=True),
        ]
        fake = FakeGh({30: row})
        code, _, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "comment"], ["issue", "edit"]])
        code, out, _ = run(fake, "chain", "--repo", "o/r", "--grep", "planted|hidden")
        self.assertIn("0 of 2 rounds walked match", out)

    def test_a_writer_s_comment_quoting_a_round_mark_is_no_round(self) -> None:
        """An answer quoting an example mark on a line of its own stays an ordinary comment.

        Read as a round, a quote naming the outgoing round would refuse `new` as a second text for
        it. And `chain` would list the answer as round history.
        """
        row = link(30, "default", 2, None)
        mark = handoff.archive("x", "default", 2, "2026-09-01", "t").splitlines()[-1]
        archived = handoff.archive("quoted answer", "default", 2, "2026-09-01", "t")
        row["comments"] = [
            note(f"Answer: take option 1. The mark reads\n\n{mark}\n\nonce archived.", "u1"),
            note(f"{mark}\n\nThat line is the mark to look for.", "u2"),
            note(f"Quoting the mark at the end:\n\n{mark}", "u3"),
            note(archived.replace("## Round 2,", "## Round 3,"), "u4"),
        ]
        self.assertEqual(handoff.rounds_of(row["comments"], "default"), [])
        fake = FakeGh({30: row})
        code, _, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "comment"], ["issue", "edit"]])
        self.assertEqual(
            [r["url"] for r in handoff.rounds_of(fake.issues[30]["comments"], "default")],
            [fake.issues[30]["comments"][-1]["url"]],
        )

    def test_an_archived_round_edited_below_its_mark_is_still_a_round(self) -> None:
        """A writer's correction added under the mark keeps the round in the track's history."""
        edited = handoff.archive("tried a pin", "default", 2, "2026-09-01", "t") + "\nFixed a typo."
        rounds = handoff.rounds_of([note(edited)], "default")
        self.assertEqual([(r["mark"]["round"], r["title"]) for r in rounds], [("2", "t")])

    def test_a_round_archived_with_other_line_endings_counts_as_the_same_text(self) -> None:
        row = link(30, "default", 2, None)
        crlf = handoff.archive(row["body"], "default", 2, "2026-09-01", "round 2")
        row["comments"] = [note(crlf.replace("\n", "\r\n"))]
        fake = FakeGh({30: row})
        code, _, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "edit"]])

    def test_a_round_archived_twice_refuses(self) -> None:
        """Two copies of one round would each read as a round and duplicate the history."""
        row = link(30, "default", 2, None)
        copy_ = handoff.archive(row["body"], "default", 2, "2026-09-01", "t")
        row["comments"] = [note(copy_, "u1"), note(copy_, "u2")]
        fake = FakeGh({30: row})
        code, _, err = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 1)
        self.assertIn("more than once", err)
        self.assertEqual(writes_of(fake), [])

    def test_the_close_date_is_the_outgoing_round_s_last_edit(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None, lastEditedAt="2026-09-05T10:00:00Z")})
        run(fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("w"))
        self.assertIn("closed=2026-09-05", fake.issues[30]["comments"][0]["body"])

    def test_a_rerun_after_the_archive_landed_does_not_archive_again(self) -> None:
        """The interrupted run: the comment landed and the body edit did not."""
        row = link(30, "default", 2, None)
        row["comments"] = [
            note(handoff.archive(row["body"], "default", 2, "2026-09-01", "round 2"))
        ]
        fake = FakeGh({30: row})
        code, out, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "edit"]])
        self.assertEqual(len(fake.issues[30]["comments"]), 1)
        self.assertEqual(read_marker(fake.issues[30]["body"], 30)["round"], "3")
        self.assertIn("already archived", out)

    def test_a_rerun_after_everything_landed_writes_nothing(self) -> None:
        fake = FakeGh({30: link(30, "default", 3, None, body=marked("work", "default", 3, None))})
        code, out, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [])
        self.assertIn("already holds this body", out)

    def test_an_archived_round_whose_text_differs_from_the_body_refuses(self) -> None:
        row = link(30, "default", 2, None)
        row["comments"] = [
            note(handoff.archive("other text", "default", 2, "2026-09-01", "round 2"))
        ]
        fake = FakeGh({30: row})
        code, _, err = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 1)
        self.assertIn("differs from its body", err)
        self.assertEqual(writes_of(fake), [])

    def test_a_body_edited_between_the_archive_and_the_write_refuses(self) -> None:
        """Replacing the whole body from a copy read before the edit discards the edit."""
        fake = FakeGh({30: link(30, "default", 2, None)})

        def racing(argv: list[str]) -> str:
            out = fake(argv)
            if argv[:2] == ["issue", "comment"]:
                fake.issues[30]["body"] = marked("an edit nobody here saw", "default", 2, None)
            return out

        code, _, err = run_with(
            racing, "new", "--repo", "o/r", "--title", "N", "--body-file", self.body_file("w")
        )
        self.assertEqual(code, 1)
        self.assertIn("changed since this run archived it", err)
        self.assertNotIn(["issue", "edit"], writes_of(fake))

    def test_an_edit_that_does_not_read_back_is_not_confirmed(self) -> None:
        fake = DeafEdit({30: link(30, "default", 2, None)})
        code, _, err = run(
            fake, "new", "--repo", "o/r", "--title", "N", "--body-file", self.body_file("w")
        )
        self.assertEqual(code, 2)
        self.assertIn("not confirmed", err)

    def test_a_body_edited_after_the_track_was_listed_refuses(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})

        def moved(argv: list[str]) -> str:
            if argv[:2] == ["issue", "view"]:
                fake.issues[30]["body"] = marked("moved", "other", 2, None)
            return fake(argv)

        code, _, err = run_with(
            moved, "new", "--repo", "o/r", "--title", "N", "--body-file", self.body_file("w")
        )
        self.assertEqual(code, 1)
        self.assertIn("changed since this run listed the track", err)
        self.assertEqual(writes_of(fake), [])

    def test_new_onto_a_closed_head_reads_the_closed_list_once(self) -> None:
        """`new` shares `chain`'s head resolution, so it holds the same single read."""
        rows = {1: link(1, "lane", 1, None, state="CLOSED")}
        gh = FakeGh(rows)
        code, _, _ = run(
            gh,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "t",
            "--body-file",
            self.body_file("work"),
            "--dry-run",
        )
        self.assertEqual(code, 0)
        reads = [c for c in gh.calls if c[:2] == ["api", "graphql"] and "states[]=CLOSED" in c]
        self.assertEqual(len(reads), 1)

    def test_the_round_increments_from_the_previous_link(self) -> None:
        fake = FakeGh({30: link(30, "default", 7, 29)})
        run(fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work"))
        self.assertEqual(read_marker(fake.issues[30]["body"], 30)["round"], "8")
        self.assertEqual(read_marker(fake.issues[30]["body"], 30)["previous"], "29")

    def test_a_closed_out_lane_chains_on_rather_than_starting_a_second_chain(self) -> None:
        """The orphan case: no open handoff on a track is not the same as no handoff at all.

        Reading the second as the first files round 1 with `previous=none` beside a chain that
        already exists. That is exactly the lost history the chain replaces a file to avoid.
        """
        fake = FakeGh({30: link(30, "default", 4, 29, state="CLOSED")})
        code, out, _ = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        marker = read_marker(fake.issues[1001]["body"], 1001)
        self.assertEqual(marker["round"], "5")
        self.assertEqual(marker["previous"], "30")
        self.assertEqual(out.splitlines()[-1], "#1001")

    def test_reopening_a_closed_out_lane_writes_nothing_to_the_closed_issue(self) -> None:
        fake = FakeGh({30: link(30, "default", 1, None, state="CLOSED")})
        run(fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work"))
        self.assertEqual(writes_of(fake), [["issue", "create"]])

    def test_a_closed_lane_on_another_track_does_not_chain_this_one(self) -> None:
        fake = FakeGh({30: link(30, "other", 4, 29, state="CLOSED")})
        run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "First",
            "--body-file",
            self.body_file("work"),
        )
        marker = read_marker(fake.issues[1001]["body"], 1001)
        self.assertEqual(marker, {"track": "lane", "round": "1", "previous": "none"})

    def test_the_first_handoff_on_a_track_closes_nothing(self) -> None:
        fake = FakeGh()
        code, out, _ = run(
            fake, "new", "--repo", "o/r", "--title", "First", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "create"]])
        self.assertEqual(out.splitlines()[-1], "#1001")
        self.assertEqual(read_marker(fake.issues[1001]["body"], 1001)["previous"], "none")

    def test_new_refuses_an_open_head_that_already_has_a_successor(self) -> None:
        """The open head takes precedence over the closed side, and it can still be succeeded.

        A closed link naming the open head as its predecessor is the reachable shape. Filing onto
        that head again would put two links at one round and leave the closed one unreachable.
        """
        fake = FakeGh(
            {
                20: link(20, "lane", 2, None),
                21: link(21, "lane", 3, 20, state="CLOSED"),
            }
        )
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "T",
            "--body-file",
            self.body_file("w"),
        )
        self.assertEqual(code, 1)
        self.assertIn("#21 already succeeds #20", err)
        self.assertEqual(writes_of(fake), [])

    def test_new_refuses_over_a_bare_closed_row(self) -> None:
        """An open head keeps `newest_closed` from ever running, so nothing else reads the bare row.

        `on_track` takes precedence unconditionally, and the closed side is scanned only when it
        returns nothing. So the head check is the one read that meets a bare closed row on this
        path. Reading it as "nothing succeeds the open head" is the guess that forks the lane.
        """
        fake = FakeGh(
            {
                10: link(10, "lane", 1, None, state="CLOSED"),
                11: link(11, "lane", 2, 10),
                50: link(50, "lane", 3, 11, state="CLOSED", body="the block was edited out"),
            }
        )
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "T",
            "--body-file",
            self.body_file("w"),
        )
        self.assertEqual(code, 1)
        self.assertIn("#50", err)
        self.assertIn("no metadata block", err)
        self.assertNotIn(1001, fake.issues)

    def test_new_files_onto_a_head_nothing_succeeds(self) -> None:
        """The guard must not refuse the ordinary case it sits in front of."""
        fake = FakeGh(
            {
                10: link(10, "lane", 1, None, state="CLOSED"),
                11: link(11, "lane", 2, 10, state="CLOSED"),
                12: link(12, "lane", 3, 11, state="CLOSED"),
                13: link(13, "lane", 4, 11, state="CLOSED"),
            }
        )
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "T",
            "--body-file",
            self.body_file("w"),
        )
        self.assertEqual(code, 0)
        # The head is round 4, and nothing succeeds it, so this files onto it.
        self.assertEqual(read_marker(fake.issues[1001]["body"], 1001)["previous"], "13")
        self.assertEqual(err, "")

    def test_the_new_issue_carries_the_handoff_it_was_given(self) -> None:
        """A write that keeps the marker and drops the prose files an empty handoff."""
        fake = FakeGh()
        run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "First",
            "--body-file",
            self.body_file("## Next steps\n\nthe actual handoff\n"),
        )
        self.assertIn("the actual handoff", fake.issues[1001]["body"])
        self.assertIn("## Next steps", fake.issues[1001]["body"])

    def test_a_body_whose_marker_line_the_grammar_rejects_files_one_block(self) -> None:
        """The line a `resume` prints, pasted back with a stray character on the end."""
        fake = FakeGh()
        quoted = "notes\n\n" + handoff.render_marker("lane", 4, 900) + "\u00a0\n"
        code, _, _ = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "T",
            "--body-file",
            self.body_file(quoted),
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(handoff.MARKER.findall(fake.issues[1001]["body"])), 1)

    def test_the_new_issue_carries_the_label(self) -> None:
        """An unlabeled handoff is invisible to every read this script makes."""
        fake = FakeGh()
        run(fake, "new", "--repo", "o/r", "--title", "First", "--body-file", self.body_file("w"))
        self.assertEqual(fake.issues[1001]["labels"], [{"name": handoff.LABEL}])

    def test_the_title_carries_the_track_and_the_subject(self) -> None:
        fake = FakeGh()
        run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "A subject",
            "--body-file",
            self.body_file("work"),
        )
        self.assertEqual(fake.issues[1001]["title"], "Session Handoff [lane]: A subject")

    def test_a_body_over_the_hard_cap_refuses(self) -> None:
        fake = FakeGh()
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "Big",
            "--body-file",
            self.body_file("x" * (handoff.MAX_BYTES + 1)),
        )
        self.assertEqual(code, 1)
        self.assertIn(str(handoff.MAX_BYTES), err)
        self.assertNotIn(["issue", "create"], [c[:2] for c in fake.calls])

    def test_a_body_over_the_guidance_warns_and_still_files(self) -> None:
        fake = FakeGh()
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "Padded",
            "--body-file",
            self.body_file("x" * (handoff.WARN_BYTES + 1)),
        )
        self.assertEqual(code, 0)
        self.assertIn("warning:", err)

    def test_a_body_carrying_its_own_block_refuses(self) -> None:
        fake = FakeGh()
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--title",
            "Doubled",
            "--body-file",
            self.body_file(marked("work", "default", 1, None)),
        )
        self.assertEqual(code, 1)
        self.assertIn("metadata block", err)

    def test_dry_run_writes_nothing(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, 29)})
        code, out, _ = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--dry-run",
            "--title",
            "Next",
            "--body-file",
            self.body_file("work"),
        )
        self.assertEqual(code, 0)
        self.assertIn("would run: gh issue comment 30", out)
        self.assertIn("would run: gh issue edit 30", out)
        self.assertEqual(fake.issues[30]["body"], link(30, "default", 2, 29)["body"])
        self.assertEqual(fake.issues[30]["comments"], [])
        self.assertEqual(writes_of(fake), [])
        self.assertIn("--body-file <body-file>", out)

    def test_dry_run_on_a_new_track_writes_nothing(self) -> None:
        fake = FakeGh()
        args = ("--title", "First", "--body-file", self.body_file("w"), "--dry-run")
        code, out, _ = run(fake, "new", "--repo", "o/r", *args)
        self.assertEqual(code, 0)
        self.assertIn("would run: gh issue create", out)
        self.assertIn("no issue number yet", out)
        self.assertEqual(writes_of(fake), [])

    def test_an_unmarked_open_issue_refuses_before_any_write(self) -> None:
        """`require_marked` guards `new` as well as the read side, and only the read side was
        covered."""
        fake = FakeGh({10: link(10, "lane", 1, None, body="bare, labeled, and open")})
        code, _, err = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("w")
        )
        self.assertEqual(code, 1)
        self.assertIn("#10", err)
        self.assertNotIn(["issue", "create"], [c[:2] for c in fake.calls])

    def test_an_ambiguous_track_refuses_before_any_write(self) -> None:
        fake = FakeGh({4: link(4, "default", 1, None), 5: link(5, "default", 2, 4)})
        code, _, err = run(
            fake, "new", "--repo", "o/r", "--title", "Next", "--body-file", self.body_file("work")
        )
        self.assertEqual(code, 1)
        self.assertIn("#4", err)
        self.assertNotIn(["issue", "create"], [c[:2] for c in fake.calls])


class CloseCase(unittest.TestCase):
    """A track ends by its outcome commented on its issue, then the issue closed."""

    def close(
        self, fake: FakeGh, text: str = "merged the fix", *extra: str
    ) -> tuple[int, str, str]:
        return run(fake, "close", "--repo", "o/r", "--body-file", body_file(self, text), *extra)

    def test_the_outcome_is_commented_then_the_issue_closed(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})
        code, out, _ = self.close(fake)
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "comment"], ["issue", "close"]])
        self.assertEqual(fake.issues[30]["state"], "CLOSED")
        self.assertEqual(fake.issues[30]["comments"][-1]["body"], "merged the fix")
        self.assertEqual(out.splitlines()[-1], "#30")

    def test_a_track_with_no_open_issue_refuses_without_a_write(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None, state="CLOSED")})
        code, _, err = self.close(fake)
        self.assertEqual(code, 1)
        self.assertIn("no open handoff on track 'default'", err)
        self.assertEqual(writes_of(fake), [])

    def test_a_rerun_after_the_comment_landed_only_closes(self) -> None:
        row = link(30, "default", 2, None, comments=[note("merged the fix")])
        fake = FakeGh({30: row})
        code, _, _ = self.close(fake)
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "close"]])
        self.assertEqual(len(fake.issues[30]["comments"]), 1)

    def test_a_rerun_reads_the_newest_comment_rather_than_an_earlier_one(self) -> None:
        row = link(
            30, "default", 2, None, comments=[note("a parking note"), note("merged the fix")]
        )
        fake = FakeGh({30: row})
        code, _, _ = self.close(fake)
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "close"]])

    def test_an_outsider_s_copy_of_the_outcome_does_not_stand_in_for_it(self) -> None:
        row = link(30, "default", 2, None, comments=[note("merged the fix", association="NONE")])
        fake = FakeGh({30: row})
        code, _, _ = self.close(fake)
        self.assertEqual(code, 0)
        self.assertEqual(writes_of(fake), [["issue", "comment"], ["issue", "close"]])

    def test_a_close_that_does_not_read_back_is_not_confirmed(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})
        fake.refuse_close = True
        code, _, err = self.close(fake)
        self.assertEqual(code, 2)
        self.assertIn("not confirmed", err)

    def test_dry_run_writes_nothing(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})
        code, out, _ = self.close(fake, "merged the fix", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would run: gh issue comment 30", out)
        self.assertIn("would run: gh issue close 30", out)
        self.assertEqual(writes_of(fake), [])
        self.assertEqual(fake.issues[30]["state"], "OPEN")

    def test_only_the_named_track_closes(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None), 31: link(31, "lane", 1, None)})
        code, _, _ = self.close(fake, "done", "--track", "lane")
        self.assertEqual(code, 0)
        self.assertEqual(fake.issues[31]["state"], "CLOSED")
        self.assertEqual(fake.issues[30]["state"], "OPEN")

    def test_an_outcome_is_not_read_as_a_handoff_body(self) -> None:
        """No block is written on close, so a block in the outcome is no reason to refuse."""
        fake = FakeGh({30: link(30, "default", 2, None)})
        code, _, err = self.close(fake, "done\n" + handoff.render_marker("default", 2, None))
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_an_outcome_carrying_a_round_mark_refuses(self) -> None:
        """Posted by a writer, such a line would read as an archived round of the closed track."""
        fake = FakeGh({30: link(30, "default", 2, None)})
        mark = handoff.archive("x", "default", 2, "2026-09-01", "t").splitlines()[-1]
        code, _, err = self.close(fake, f"done\n{mark}")
        self.assertEqual(code, 1)
        self.assertIn("round mark", err)
        self.assertEqual(writes_of(fake), [])

    def test_an_empty_outcome_refuses(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})
        code, _, err = self.close(fake, "  \n")
        self.assertEqual(code, 1)
        self.assertIn("empty", err)
        self.assertEqual(writes_of(fake), [])

    def test_a_closed_track_reopens_from_where_it_ended(self) -> None:
        fake = FakeGh({30: link(30, "default", 2, None)})
        self.assertEqual(self.close(fake)[0], 0)
        args = ("--title", "T", "--body-file", body_file(self, "again"))
        self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        marker = read_marker(fake.issues[1001]["body"], 1001)
        self.assertEqual((marker["round"], marker["previous"]), ("3", "30"))


class ChainCase(unittest.TestCase):
    """Walking `previous=` is how a session answers whether a path has already been tried."""

    def repo(self) -> FakeGh:
        return FakeGh(
            {
                11: link(
                    11,
                    "default",
                    1,
                    None,
                    state="CLOSED",
                    body=marked("tried the vendored copy, it went stale", "default", 1, None),
                ),
                12: link(
                    12,
                    "default",
                    2,
                    11,
                    state="CLOSED",
                    body=marked("ordinary round", "default", 2, 11),
                ),
                13: link(13, "default", 3, 12, body=marked("current round", "default", 3, 12)),
            }
        )

    def test_the_walk_reaches_every_link(self) -> None:
        code, out, _ = run(self.repo(), "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        for number in ("#11", "#12", "#13"):
            self.assertIn(number, out)

    def test_each_link_prints_its_own_track(self) -> None:
        """A `previous=` pointing at another lane is visible rather than silently walked past."""
        fake = self.repo()
        fake.issues[11]["body"] = marked("a stray lane", "other", 1, None)
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("other round 1", out)
        self.assertIn("default round 3", out)

    def test_grep_finds_a_string_only_in_a_closed_link_two_back(self) -> None:
        """The repeated-work failure this whole mechanism exists to fix, demonstrated."""
        code, out, _ = run(self.repo(), "chain", "--repo", "o/r", "--grep", "vendored copy")
        self.assertEqual(code, 0)
        self.assertIn("#11", out)
        self.assertNotIn("#12", out)
        self.assertIn("1 of 3 rounds walked match", out)

    def standing(self) -> FakeGh:
        """One standing issue at round 3, its earlier rounds archived beside an ordinary comment."""
        comments = [
            note(handoff.archive("tried the vendored copy", "default", 1, "2026-09-02", "first")),
            note("a parking note, which is no round"),
            note(handoff.archive("ordinary round", "default", 2, "2026-09-03", "second")),
        ]
        return FakeGh({20: link(20, "default", 3, None, comments=comments)})

    def test_archived_rounds_list_newest_first_after_the_body(self) -> None:
        code, out, _ = run(self.standing(), "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("default round 3", lines[0])
        self.assertIn("ROUND  2026-09-03  default round 2", lines[1])
        self.assertIn("ROUND  2026-09-02  default round 1", lines[2])

    def test_grep_finds_a_string_only_in_an_archived_round(self) -> None:
        code, out, _ = run(self.standing(), "chain", "--repo", "o/r", "--grep", "vendored")
        self.assertEqual(code, 0)
        self.assertIn("default round 1", out)
        self.assertNotIn("default round 2", out)
        self.assertIn("1 of 3 rounds walked match", out)

    def test_each_archived_round_prints_its_own_subject(self) -> None:
        """`new` replaces the title every round, so the current title names only the newest."""
        lines = run(self.standing(), "chain", "--repo", "o/r")[1].splitlines()
        self.assertTrue(lines[1].endswith("second"))
        self.assertTrue(lines[2].endswith("first"))

    def test_a_cap_inside_the_archived_rounds_names_the_round_it_stopped_at(self) -> None:
        code, out, _ = run(self.standing(), "chain", "--repo", "o/r", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertIn("--limit cap of 2, with round 1 of #20", out)

    def test_a_migrated_lane_reads_on_into_the_issues_filed_per_session(self) -> None:
        """The first `new` on a pre-change head keeps it, and the walk still reaches behind it."""
        fake = FakeGh(
            {
                11: link(
                    11, "lane", 1, None, state="CLOSED", body=marked("token11", "lane", 1, None)
                ),
                12: link(12, "lane", 2, 11),
            }
        )
        args = ("--track", "lane", "--title", "T", "--body-file", body_file(self, "w"))
        self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        self.assertNotIn(1001, fake.issues)
        self.assertEqual(read_marker(fake.issues[12]["body"], 12)["previous"], "11")
        code, out, _ = run(fake, "chain", "--repo", "o/r", "--track", "lane", "--grep", "token11")
        self.assertEqual(code, 0)
        self.assertIn("#11", out)
        self.assertIn("1 of 3 rounds walked match", out)

    def test_a_capped_walk_says_it_stopped_short(self) -> None:
        """A truncated search reading like an exhaustive one is the false "not tried yet"."""
        code, out, _ = run(self.repo(), "chain", "--repo", "o/r", "--limit", "2")
        self.assertEqual(code, 0)
        self.assertIn("--limit cap of 2", out)
        self.assertIn("not a search over the chain", out)

    def test_each_subcommand_names_its_own_cap_flag(self) -> None:
        """`resume` caps with --history and rejects --limit, so naming --limit misdirects."""
        fake = FakeGh(
            {
                11: link(11, "default", 1, None, state="CLOSED"),
                12: link(12, "default", 2, 11, state="CLOSED"),
                13: link(13, "default", 3, 12),
            }
        )
        code, out, _ = run(fake, "resume", "--repo", "o/r", "--history", "1")
        self.assertEqual(code, 0)
        self.assertIn("--history cap of 1", out)
        self.assertNotIn("--limit", out)

    def test_an_exhaustive_walk_says_nothing_about_stopping(self) -> None:
        code, out, _ = run(self.repo(), "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertNotIn("the walk stopped at", out)

    def test_a_link_with_no_block_ends_the_walk_and_says_so(self) -> None:
        """The cap is not the only early end, and the other one used to return silence."""
        fake = self.repo()
        fake.issues[12]["body"] = "a link somebody edited the block out of"
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("carries no metadata block", out)
        self.assertIn("the walk stopped at", out)

    def test_grep_filters_the_listing_and_never_the_notices(self) -> None:
        """A stop the filter hid is a stopped search that reads as an exhaustive one."""
        fake = self.repo()
        fake.issues[12]["body"] = "a link somebody edited the block out of"
        code, out, _ = run(fake, "chain", "--repo", "o/r", "--grep", "current round")
        self.assertEqual(code, 0)
        self.assertNotIn("#12  ", out)
        self.assertIn("the walk stopped at", out)

    def test_a_walk_that_left_the_track_says_so_even_under_grep(self) -> None:
        fake = self.repo()
        fake.issues[11]["body"] = marked("a stray lane", "other", 1, None)
        code, out, _ = run(fake, "chain", "--repo", "o/r", "--grep", "current round")
        self.assertEqual(code, 0)
        self.assertIn("left track 'default'", out)
        self.assertIn("#11 on other", out)

    def test_a_cycle_ends_the_walk_and_says_so(self) -> None:
        fake = FakeGh(
            {
                21: link(21, "default", 1, 22),
                22: link(22, "default", 2, 21, state="CLOSED"),
            }
        )
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("a cycle back to", out)

    def test_an_invalid_pattern_refuses_rather_than_matching_nothing(self) -> None:
        code, _, err = run(self.repo(), "chain", "--repo", "o/r", "--grep", "(unclosed")
        self.assertEqual(code, 1)
        self.assertIn("--grep", err)

    def test_a_closed_out_lane_still_walks_from_its_newest_link(self) -> None:
        fake = self.repo()
        fake.issues[13]["state"] = "CLOSED"
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#13", out)

    def test_an_unmarked_open_issue_refuses_the_walk_too(self) -> None:
        fake = FakeGh({10: link(10, "lane", 1, None, body="bare, labeled, and open")})
        code, _, err = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 1)
        self.assertIn("#10", err)

    def test_a_track_with_no_link_at_all_refuses(self) -> None:
        code, _, err = run(self.repo(), "chain", "--repo", "o/r", "--track", "absent")
        self.assertEqual(code, 1)
        self.assertIn("absent", err)


class ResumeCase(unittest.TestCase):
    """The read side of the repeated-work problem: the body, then what came before it."""

    def test_the_body_and_the_history_both_print(self) -> None:
        fake = FakeGh(
            {
                11: link(11, "default", 1, None, state="CLOSED"),
                12: link(12, "default", 2, 11),
            }
        )
        code, out, _ = run(fake, "resume", "--repo", "o/r", "--history", "3")
        self.assertEqual(code, 0)
        self.assertIn("body of round 2", out)
        self.assertIn("#11", out)

    def test_a_first_round_says_so_rather_than_printing_an_empty_index(self) -> None:
        code, out, _ = run(FakeGh({12: link(12, "default", 1, None)}), "resume", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("first round on this track", out)

    def test_archived_rounds_index_newest_first_and_the_body_is_not_repeated(self) -> None:
        fake = FakeGh({12: link(12, "default", 1, None)})
        for text in ("second round", "third round"):
            args = ("--title", "T", "--body-file", body_file(self, text))
            self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        code, out, _ = run(fake, "resume", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("third round", out)
        index = out.split("## Earlier rounds", 1)[1].splitlines()[1:]
        self.assertEqual(len(index), 2)
        self.assertIn("default round 2", index[0])
        self.assertIn("default round 1", index[1])


class HeadCheckCase(unittest.TestCase):
    """A read resolving a head the chain has moved past says so, rather than answering over it.

    Each state is one `new` refuses over and the reads once answered silently:

    - a successor closed by hand while its predecessor stayed open
    - an open head below the closed side's round
    - two links at one round

    The text a search is for sits in the link the head does not reach.
    """

    def successor_closed_by_hand(self) -> FakeGh:
        return FakeGh(
            {
                1001: link(1001, "t", 1, None),
                1002: link(
                    1002, "t", 2, 1001, state="CLOSED", body=marked("vendored copy", "t", 2, 1001)
                ),
            }
        )

    def open_head_below_the_closed_side(self) -> FakeGh:
        return FakeGh(
            {
                10: link(10, "t", 1, None, state="CLOSED"),
                11: link(11, "t", 2, 10, state="CLOSED"),
                12: link(12, "t", 3, 11, state="CLOSED", body=marked("vendored copy", "t", 3, 11)),
                99: link(99, "t", 1, None),
            }
        )

    def tie_at_one_round(self, head_state: str) -> FakeGh:
        return FakeGh(
            {
                10: link(10, "t", 1, None, state="CLOSED"),
                11: link(11, "t", 2, 10, state="CLOSED", body=marked("vendored copy", "t", 2, 10)),
                12: link(12, "t", 2, None, state=head_state),
            }
        )

    def assert_noticed(self, fake: FakeGh, head: str, reason: str) -> None:
        for argv in (("current",), ("resume",), ("chain", "--grep", "vendored copy")):
            with self.subTest(command=argv[0]):
                code, out, _ = run(fake, *argv, "--repo", "o/r", "--track", "t")
                self.assertEqual(code, 0)
                self.assertIn(f"{head} may not be the head of track 't'", out)
                self.assertIn(reason, out)

    def test_a_successor_closed_by_hand_is_noticed(self) -> None:
        self.assert_noticed(
            self.successor_closed_by_hand(), "#1001", "#1002 already succeeds #1001"
        )

    def test_an_open_head_below_the_closed_side_is_noticed(self) -> None:
        self.assert_noticed(
            self.open_head_below_the_closed_side(), "#99", "#12 holds round 3, above #99's 1"
        )

    def test_a_tie_at_one_round_is_noticed(self) -> None:
        self.assert_noticed(self.tie_at_one_round("OPEN"), "#12", "#11 also holds round 2")

    def test_a_closed_tie_is_noticed_by_the_walk_from_the_closed_side(self) -> None:
        """The issue's own form of the tie, every link closed, which only `chain` reads."""
        code, out, _ = run(
            self.tie_at_one_round("CLOSED"),
            "chain",
            "--repo",
            "o/r",
            "--track",
            "t",
            "--grep",
            "vendored copy",
        )
        self.assertEqual(code, 0)
        self.assertIn("0 of 1 rounds walked match", out)
        self.assertIn("#11 also holds round 2", out)

    def test_no_match_names_every_link_the_walk_did_not_reach(self) -> None:
        """A fork below a sound head is the case no head check sees, so the walk names it."""
        fake = FakeGh(
            {
                10: link(10, "t", 1, None, state="CLOSED"),
                11: link(11, "t", 2, 10, state="CLOSED"),
                12: link(12, "t", 3, 11, state="CLOSED", body=marked("vendored copy", "t", 3, 11)),
                13: link(13, "t", 4, 11),
            }
        )
        code, out, _ = run(fake, "chain", "--repo", "o/r", "--track", "t", "--grep", "vendored")
        self.assertEqual(code, 0)
        self.assertIn("0 of 3 rounds walked match", out)
        self.assertIn("the walk did not reach #12", out)
        self.assertNotIn("may not be the head", out)

    def test_a_sound_chain_prints_no_notice(self) -> None:
        """The check must stay quiet on the ordinary lane it sits over."""
        fake = FakeGh(
            {
                10: link(10, "t", 1, None, state="CLOSED"),
                11: link(11, "t", 2, 10),
                20: link(20, "other", 5, None, state="CLOSED"),
            }
        )
        for argv in (("current",), ("resume",), ("chain",)):
            with self.subTest(command=argv[0]):
                code, out, _ = run(fake, *argv, "--repo", "o/r", "--track", "t")
                self.assertEqual(code, 0)
                self.assertNotIn("may not be the head", out)
                self.assertNotIn("did not reach", out)

    def test_new_refuses_onto_an_open_head_below_the_closed_side(self) -> None:
        fake = self.open_head_below_the_closed_side()
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "t",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
        )
        self.assertEqual(code, 1)
        self.assertIn("#12 holds round 3", err)
        self.assertNotIn(1001, fake.issues)

    def test_a_full_closed_window_is_noticed_and_refused(self) -> None:
        """A successor past the window is unseen, so the check says it could not look."""
        rows = {
            n: link(n, f"filler-{n}", 1, None, state="CLOSED")
            for n in range(1, handoff.CLOSED_WINDOW + 1)
        }
        rows[9099] = link(9099, "t", 1, None)
        code, out, _ = run(FakeGh(rows), "current", "--repo", "o/r", "--track", "t")
        self.assertEqual(code, 0)
        self.assertIn("fill the read window", out)
        fake = FakeGh(rows)
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "t",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
        )
        self.assertEqual(code, 1)
        self.assertIn("fill the read window", err)
        self.assertNotIn(1001, fake.issues)

    def test_new_refuses_onto_a_head_that_ties_another_link(self) -> None:
        fake = self.tie_at_one_round("CLOSED")
        code, _, err = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "t",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
        )
        self.assertEqual(code, 1)
        self.assertIn("#11 also holds round 2", err)
        self.assertNotIn(1001, fake.issues)


class TracksCase(unittest.TestCase):
    """An abandoned lane is visible rather than silently current."""

    def test_every_open_handoff_is_listed_with_its_track(self) -> None:
        fake = FakeGh({4: link(4, "lane-a", 1, None), 5: link(5, "lane-b", 1, None)})
        code, out, _ = run(fake, "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("lane-a", out)
        self.assertIn("lane-b", out)
        self.assertIn("updated", out)

    def test_the_open_read_is_filtered_to_the_label(self) -> None:
        """Without the filter every open issue in the repository reads as a handoff."""
        fake = FakeGh(
            {
                4: link(4, "lane", 1, None),
                5: link(5, "lane", 1, None, labels=[], body="an ordinary issue"),
            }
        )
        code, out, _ = run(fake, "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#4", out)
        self.assertNotIn("#5", out)

    def test_an_unmarked_issue_is_surveyed_rather_than_refused(self) -> None:
        """`tracks` is the survey, so it reports what every other subcommand refuses over."""
        fake = FakeGh({6: link(6, "lane", 1, None, body="hand-written")})
        code, out, _ = run(fake, "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("(unmarked)", out)

    def test_an_empty_repository_says_so(self) -> None:
        code, out, _ = run(FakeGh(), "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("no open", out)

    def test_json_carries_what_a_picker_ranks_by(self) -> None:
        """The picker reads labels and update times from here, not from the search index."""
        fake = FakeGh(
            {
                4: link(
                    4,
                    "auto-9",
                    1,
                    None,
                    updatedAt="2026-09-03T04:05:06Z",
                    labels=[{"name": handoff.LABEL}, {"name": "blocked"}],
                ),
                5: link(5, "lane-b", 1, None, body="hand-written"),
            }
        )
        code, out, _ = run(fake, "tracks", "--repo", "o/r", "--json")
        self.assertEqual(code, 0)
        listed: list[dict[str, Any]] = json.loads(out)
        rows = {row["number"]: row for row in listed}
        self.assertEqual(set(rows), {4, 5})
        self.assertEqual(rows[4]["track"], "auto-9")
        self.assertEqual(rows[4]["labels"], [handoff.LABEL, "blocked"])
        self.assertEqual(rows[4]["updatedAt"], "2026-09-03T04:05:06Z")
        self.assertEqual(rows[4]["title"], fake.issues[4]["title"])
        self.assertIsNone(rows[5]["track"])
        self.assertEqual(rows[5]["labels"], [handoff.LABEL])

    def test_json_on_an_empty_repository_is_an_empty_array(self) -> None:
        code, out, _ = run(FakeGh(), "tracks", "--repo", "o/r", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    def test_json_reads_the_connection_never_the_search_index(self) -> None:
        fake = FakeGh({4: link(4, "lane", 1, None)})
        run(fake, "tracks", "--repo", "o/r", "--json")
        self.assertFalse(any(call[:2] == ["issue", "list"] for call in fake.calls))
        self.assertTrue(any(call[:2] == ["api", "graphql"] for call in fake.calls))

    def test_json_refuses_a_filled_window_rather_than_printing_a_partial_array(self) -> None:
        fake = FakeGh({n: link(n, f"lane-{n}", 1, None) for n in range(1, handoff.WINDOW + 1)})
        code, out, err = run(fake, "tracks", "--repo", "o/r", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "")
        self.assertIn("read window", err)


class GhBoundaryCase(unittest.TestCase):
    """`run_gh` and the write confirmations, which patching `run_gh` wholesale never executes.

    Every other case here replaces `run_gh`. So its own body, and the confirmations the write
    helpers make on top of it, ran in no test at all. Four guards could be deleted outright with
    the suite green, one of them the close read-back `GOVERNANCE.md` "Repository Boundaries and
    Write Safety" requires.
    """

    def completed(self, code: int, out: str = "", err: str = "") -> object:
        return subprocess.CompletedProcess(args=["gh"], returncode=code, stdout=out, stderr=err)

    def test_a_nonzero_gh_exit_raises_rather_than_returning_a_blank(self) -> None:
        err = io.StringIO()
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline",
                return_value=self.completed(1, "", "gh: bad credentials"),
            ),
            contextlib.redirect_stderr(err),
            self.assertRaises(handoff.Execution),
        ):
            handoff.run_gh(["issue", "list"])
        self.assertIn("gh: bad credentials", err.getvalue())

    def test_a_long_gh_error_says_how_much_it_left(self) -> None:
        long = "x" * (handoff.STDERR_CAP + 50)
        err = io.StringIO()
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline", return_value=self.completed(1, "", long)
            ),
            contextlib.redirect_stderr(err),
            self.assertRaises(handoff.Execution),
        ):
            handoff.run_gh(["issue", "list"])
        self.assertIn("50 more character(s) not shown", err.getvalue())
        self.assertTrue(err.getvalue().endswith("\n"))

    def test_a_read_is_read_again_after_a_transport_reset_and_a_write_is_not(self) -> None:
        reset = self.completed(1, "", "stream error: stream ID 1; CANCEL")
        answered = self.completed(0, "[]", "")
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline", side_effect=[reset, answered]
            ) as run,
            unittest.mock.patch("time.sleep") as sleep,
        ):
            self.assertEqual(handoff.run_gh(["label", "list"]), "[]")
        self.assertEqual((run.call_count, sleep.call_count), (2, 1))
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline", side_effect=[reset, answered]
            ) as run,
            unittest.mock.patch("time.sleep") as sleep,
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(handoff.Execution),
        ):
            handoff.run_gh(["issue", "comment", "1", "--body-file", "x"])
        self.assertEqual((run.call_count, sleep.call_count), (1, 0))

    def test_only_a_read_is_classed_as_one(self) -> None:
        for argv, read in (
            (["issue", "view", "1"], True),
            (["label", "list"], True),
            (["api", "graphql", "-f", "query=query { viewer }"], True),
            (["api", "graphql", "-f", "query=mutation { noop }"], False),
            (["api", "graphql", "--input", "body.json"], False),
            (["issue", "create"], False),
            (["issue", "comment", "1"], False),
            (["issue", "close", "1"], False),
            (["label", "create", "x"], False),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(handoff.is_read(argv), read)

    def test_the_issue_list_runner_reads_again_after_a_transport_reset(self) -> None:
        reset = self.completed(1, "", "connection reset by peer")
        answered = self.completed(0, "{}", "")
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline", side_effect=[reset, answered]
            ) as run,
            unittest.mock.patch("time.sleep"),
        ):
            self.assertEqual(
                handoff.gh_runner(["gh", "api", "graphql", "-f", "query=query { viewer }"]),
                (0, "{}", ""),
            )
        self.assertEqual(run.call_count, 2)

    def test_gh_missing_from_the_path_is_an_execution_failure(self) -> None:
        with (
            unittest.mock.patch("gh_graphql.run_with_deadline", side_effect=OSError("no gh")),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.run_gh(["issue", "list"])
        self.assertIn("could not run gh", str(caught.exception))

    def test_output_that_is_not_json_raises_rather_than_reading_as_empty(self) -> None:
        """A degraded empty answer is the failure the label refusal exists to prevent."""
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: "not json"),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.gh_json(["issue", "list"])
        self.assertIn("not JSON", str(caught.exception))

    def test_a_comment_returning_no_url_is_not_taken_as_posted(self) -> None:
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: ""),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.comment("o/r", 5, "body", dry_run=False)
        self.assertIn("nothing confirms it", str(caught.exception))

    def test_a_close_that_did_not_take_is_reported_rather_than_assumed(self) -> None:
        """A write that appears to have failed is verified, never assumed harmless."""
        fake = FakeGh({5: link(5, "default", 1, None)})
        fake.refuse_close = True
        with (
            unittest.mock.patch.object(handoff, "run_gh", fake),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.close("o/r", 5, dry_run=False)
        self.assertIn("not confirmed", str(caught.exception))

    def test_a_row_missing_the_field_its_reader_asked_for_is_named(self) -> None:
        """Reaching the blind catch reports exit 2 without saying what `gh` returned."""
        for argv_head, payload, phrase in (
            (["label", "list"], [{"no": "name"}], "label list"),
            (["api", "graphql"], [{"no": "number"}], "handoff list"),
        ):
            with self.subTest(phrase=phrase):

                def shaped(
                    argv: list[str], head: list[str] = argv_head, rows: Any = payload
                ) -> str:
                    if argv[:2] == ["label", "list"] and head != ["label", "list"]:
                        return json.dumps([{"name": handoff.LABEL}])
                    return connection(rows) if head == ["api", "graphql"] else json.dumps(rows)

                err = io.StringIO()
                with (
                    unittest.mock.patch.object(handoff, "run_gh", shaped),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(err),
                ):
                    code = handoff.main(["tracks", "--repo", "o/r"])
                self.assertEqual(code, 2)
                self.assertIn(phrase, err.getvalue())
                self.assertIn("carrying no", err.getvalue())
                self.assertNotIn("unmodeled", err.getvalue())

    def test_a_row_that_is_not_an_object_is_named_too(self) -> None:
        """Three rows, each reaching the type check by a different route, so none is redundant.

        `["name"]` holds the field name without being an object. `"name"` is a plain string that
        happens to equal it. `7` is not a container at all, so the membership test itself raises.
        Every one of them passes or bypasses the `field not in row` half, which is why removing
        the type check fails all three rather than none.
        """
        for row in (["name"], "name", 7):
            with self.subTest(row=row):
                with (
                    unittest.mock.patch.object(
                        handoff, "run_gh", lambda argv, r=row: json.dumps([r])
                    ),
                    self.assertRaises(handoff.Execution) as caught,
                ):
                    handoff.label_present("o/r")
                self.assertIn("carrying no name", str(caught.exception))

    def test_a_label_list_that_is_not_an_array_is_an_execution_failure(self) -> None:
        """Reading a non-array as empty would report the label absent, the degraded answer."""
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: '{"not": "an array"}'),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.label_present("o/r")
        self.assertIn("did not read as an array", str(caught.exception))

    def test_an_unreadable_body_file_refuses_rather_than_filing_an_empty_handoff(self) -> None:
        code, _, err = run(
            FakeGh(), "new", "--repo", "o/r", "--title", "T", "--body-file", "/no/such/path.md"
        )
        self.assertEqual(code, 1)
        self.assertIn("could not read the body file", err)

    def test_the_create_url_is_read_from_the_end_of_the_output(self) -> None:
        """An unanchored match would take an issue number out of any URL gh happened to print."""
        noise = (
            "see https://github.com/o/r/issues/99 for context\nhttps://github.com/o/r/issues/7\n"
        )
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: noise),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(handoff.create("o/r", "t", "b", dry_run=False), 7)

    def test_a_long_gh_error_is_actually_cut(self) -> None:
        """Asserting only the notice lets an uncut dump carrying that notice pass."""
        long = "x" * (handoff.STDERR_CAP + 50)
        err = io.StringIO()
        with (
            unittest.mock.patch(
                "gh_graphql.run_with_deadline", return_value=self.completed(1, "", long)
            ),
            contextlib.redirect_stderr(err),
            self.assertRaises(handoff.Execution),
        ):
            handoff.run_gh(["issue", "list"])
        self.assertEqual(err.getvalue().count("x"), handoff.STDERR_CAP)

    def test_gh_runs_on_github_com_whatever_host_was_exported(self) -> None:
        """GH_HOST would move a read or a write to a host the registry never named."""
        with (
            unittest.mock.patch.dict(os.environ, {"GH_HOST": "ghe.example.invalid"}),
            unittest.mock.patch("gh_graphql.run_with_deadline") as ran,
        ):
            ran.return_value = self.completed(0, "ok")
            handoff.run_gh(["issue", "list", "--repo", "o/r"])
        self.assertEqual(ran.call_args.kwargs["env"]["GH_HOST"], "github.com")

    def test_gh_output_is_decoded_as_utf8_rather_than_the_platform_locale(self) -> None:
        """A Windows console locale is cp1252, and `gh` emits UTF-8 on every platform."""
        with unittest.mock.patch("gh_graphql.run_with_deadline") as ran:
            ran.return_value = self.completed(0, "ok")
            handoff.run_gh(["issue", "list", "--repo", "o/r"])
        self.assertEqual(ran.call_args.kwargs["encoding"], "utf-8")

    def test_a_body_file_is_written_with_lf_whatever_the_platform_does(self) -> None:
        """Text mode translates LF to CRLF on Windows, and the marker would stop parsing.

        The newline argument is asserted rather than the bytes. That is because on Linux the two are
        identical, and the check would pass without the argument on the only platform CI runs.
        """
        with (
            unittest.mock.patch.object(Path, "write_text") as wrote,
            handoff.body_arg("one\ntwo\n", dry_run=False),
        ):
            pass
        self.assertEqual(wrote.call_args.kwargs.get("newline"), "\n")
        with handoff.body_arg("one\ntwo\n", dry_run=False) as path:
            self.assertEqual(Path(path).read_bytes(), b"one\ntwo\n")

    def test_a_view_that_is_not_an_object_is_an_execution_failure(self) -> None:
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: "[]"),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.issue("o/r", 5)
        self.assertIn("did not read as an object", str(caught.exception))

    def test_a_list_that_is_not_an_array_is_an_execution_failure(self) -> None:
        for reader, phrase in (
            (handoff.open_handoffs, "handoff list"),
            (lambda repo: handoff.newest_closed(repo, "lane"), "closed handoff list"),
        ):
            with self.subTest(phrase=phrase):
                with (
                    unittest.mock.patch.object(handoff, "run_gh", lambda argv: '{"a": 1}'),
                    self.assertRaises(handoff.Execution) as caught,
                ):
                    reader("o/r")
                self.assertIn(phrase, str(caught.exception))

    def test_a_create_returning_no_url_is_not_taken_as_filed(self) -> None:
        with (
            unittest.mock.patch.object(handoff, "run_gh", lambda argv: "queued\n"),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(handoff.Execution) as caught,
        ):
            handoff.create("o/r", "t", "b", dry_run=False)
        self.assertIn("no issue URL", str(caught.exception))


class MalformedCase(unittest.TestCase):
    """One unreadable block must not take down the lanes that have nothing to do with it."""

    def test_tracks_surveys_a_doubled_block_rather_than_dying_on_it(self) -> None:
        fake = FakeGh({50: link(50, "foo", 1, None, body=doubled("foo"))})
        code, out, _ = run(fake, "tracks", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("(malformed)", out)

    def test_a_long_malformed_list_is_cut_too(self) -> None:
        """The sibling refusal one function away was left uncut."""
        rows = {n: link(n, "lane", 1, None, body=doubled("lane")) for n in range(1, 90)}
        code, _, err = run(FakeGh(rows), "current", "--repo", "o/r", "--track", "lane")
        self.assertEqual(code, 1)
        self.assertIn("more character(s) not shown", err)
        self.assertLess(len(err), handoff.STDERR_CAP + 500)

    def test_a_reader_refuses_over_a_doubled_block_rather_than_guessing(self) -> None:
        fake = FakeGh({50: link(50, "foo", 1, None, body=doubled("foo"))})
        code, _, err = run(fake, "current", "--repo", "o/r", "--track", "foo")
        self.assertEqual(code, 1)
        self.assertIn("2 handoff metadata blocks", err)

    def test_a_doubled_block_mid_chain_ends_the_walk_with_a_phrase(self) -> None:
        """`walk` promises a stop phrase for every early end, so this is not an exception."""
        fake = FakeGh(
            {
                60: link(60, "default", 1, None, state="CLOSED", body=doubled("default")),
                61: link(61, "default", 2, 60),
            }
        )
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#61", out)
        self.assertIn("cannot be read", out)

    def test_an_ancestor_that_cannot_be_read_ends_the_walk_with_a_phrase(self) -> None:
        """The fifth early end, which used to discard every link already walked."""
        fake = FakeGh({61: link(61, "default", 2, 60)})
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#61", out)
        self.assertIn("could not be read", out)

    def test_a_carriage_return_before_a_space_is_not_revived_either(self) -> None:
        """`MARKER`'s tail is an ordered suffix, so stripping any character it may hold revives."""
        quoted = handoff.render_marker("lane", 4, 900) + "\r "
        self.assertIsNone(handoff.parse_marker(quoted, 1))
        written = handoff.with_marker(quoted, "lane", 5, 901)
        self.assertEqual(len(handoff.MARKER.findall(written)), 1)

    def test_a_marker_line_the_grammar_rejects_is_not_revived_by_the_strip(self) -> None:
        """`str.rstrip()` removes 25 whitespace characters where `MARKER` tolerates three.

        Stripping wider turns a line the grammar counts as ordinary text back into a block. That block
        then sits beside the one `with_marker` appends and leaves a body no command can read.
        """
        quoted = handoff.render_marker("lane", 4, 900) + "\u00a0"
        self.assertIsNone(handoff.parse_marker(quoted, 1))
        written = handoff.with_marker(quoted, "lane", 5, 901)
        self.assertEqual(len(handoff.MARKER.findall(written)), 1)
        self.assertEqual(
            read_marker(written, 1), {"track": "lane", "round": "5", "previous": "901"}
        )

    def test_a_link_with_no_label_ends_the_walk_with_a_phrase(self) -> None:
        """The chain is label-indexed, so the walk must not reach what the list reads cannot."""
        fake = FakeGh(
            {
                60: link(60, "default", 1, None, state="CLOSED", labels=[]),
                61: link(61, "default", 2, 60),
            }
        )
        code, out, _ = run(fake, "chain", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#61", out)
        self.assertIn("carries no `handoff` label", out)
        self.assertIn("the walk stopped at", out)

    def test_an_unreadable_closed_link_refuses_the_head_read_outright(self) -> None:
        """A head is the highest round, and an unreadable link's round compares with nothing.

        The old test ordered by issue number and let a higher-numbered readable match through.
        That proxy was the defect: a lower-numbered issue can hold a higher round, so an
        unreadable link can outrank the match whatever their numbers are.
        """
        # The two classes need different remedies, so each carries its own.
        # Telling the owner of a body with two blocks to add a block gives it three.
        for body, remedy in (
            (doubled("foo"), "Leave exactly one"),
            ("the block edited out", "by hand"),
        ):
            with self.subTest(body=body[:20]):
                fake = FakeGh(
                    {
                        50: link(50, "foo", 1, None, state="CLOSED", body=body),
                        51: link(51, "bar", 4, None, state="CLOSED"),
                    }
                )
                code, _, err = run(fake, "chain", "--repo", "o/r", "--track", "bar")
                self.assertEqual(code, 1)
                self.assertIn("#50", err)
                self.assertIn("cannot be read", err)
                self.assertIn(remedy, err)
        # A body with two blocks must not be told to add one.
        fake = FakeGh(
            {
                50: link(50, "foo", 1, None, state="CLOSED", body=doubled("foo")),
                51: link(51, "bar", 4, None, state="CLOSED"),
            }
        )
        self.assertNotIn("by hand", run(fake, "chain", "--repo", "o/r", "--track", "bar")[2])

    def test_a_readable_closed_side_names_the_highest_round_as_the_head(self) -> None:
        """Everything else orders by round, and issue number only agrees where filing was in
        order.

        They disagree wherever a lower-numbered issue joined the lane later, and picking by number
        there hands `new` a predecessor that is not the head.
        """
        fake = FakeGh(
            {
                10: link(10, "lane", 1, None, state="CLOSED"),
                56: link(56, "lane", 2, 10, state="CLOSED"),
                3: link(3, "lane", 6, 56, state="CLOSED"),
            }
        )
        code, _, _ = run(
            fake,
            "new",
            "--repo",
            "o/r",
            "--track",
            "lane",
            "--title",
            "T",
            "--body-file",
            body_file(self, "w"),
        )
        self.assertEqual(code, 0)
        marker = read_marker(fake.issues[1001]["body"], 1001)
        self.assertEqual(marker, {"track": "lane", "round": "7", "previous": "3"})

    def test_a_zero_predecessor_is_not_a_block_at_all(self) -> None:
        """Zero is no issue number, and reaching gh with it exits 2 for a fixable block."""
        self.assertIsNone(
            handoff.parse_marker("<!-- handoff: v1 track=a round=1 previous=0 -->\n", 1)
        )
        self.assertIsNone(
            handoff.parse_marker("<!-- handoff: v1 track=a round=0 previous=none -->\n", 1)
        )


class StaleSearch(FakeGh):
    """A repository whose label search answers from a snapshot taken before any write.

    That is how `gh issue list --label` behaves straight after a write, since it reads the search
    index and the index lags the write. A reader taking its chain from that list reads the link
    `new` has just closed as still open.
    """

    def __init__(self, issues: dict[int, dict[str, Any]]) -> None:
        super().__init__(issues)
        self.snapshot = copy.deepcopy(self.issues)

    def _list(self, argv: list[str]) -> list[dict[str, Any]]:
        live, self.issues = self.issues, self.snapshot
        try:
            return super()._list(argv)
        finally:
            self.issues = live


class ConsistentReadCase(unittest.TestCase):
    """The chain is read from the repository itself, so a read straight after a write sees it."""

    def test_current_straight_after_new_names_the_new_round(self) -> None:
        fake = StaleSearch({5: link(5, "default", 1, None)})
        args = ("--title", "T", "--body-file", body_file(self, "w"))
        self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        code, out, _ = run(fake, "current", "--repo", "o/r")
        self.assertEqual(code, 0)
        self.assertIn("#5", out)
        self.assertIn("round=2", out)

    def test_a_second_new_archives_the_round_the_first_wrote(self) -> None:
        """A stale read here archives round 1 twice and writes round 2 twice."""
        fake = StaleSearch({5: link(5, "default", 1, None)})
        for text in ("first round", "second round"):
            args = ("--title", "T", "--body-file", body_file(self, text))
            self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        self.assertEqual(
            fake.issues[5]["body"].splitlines()[-1], handoff.render_marker("default", 3, None)
        )
        rounds = handoff.rounds_of(fake.issues[5]["comments"], "default")
        self.assertEqual([row["mark"]["round"] for row in rounds], ["2", "1"])
        self.assertEqual(handoff.archived_text(rounds[0]["body"]), "first round")
        self.assertNotIn(1001, fake.issues)

    def test_no_read_goes_through_the_search_backed_list(self) -> None:
        fake = FakeGh({5: link(5, "default", 1, None)})
        for argv in (("tracks",), ("current",), ("resume",), ("chain",)):
            with self.subTest(argv=argv):
                self.assertEqual(run(fake, *argv, "--repo", "o/r")[0], 0)
        self.assertFalse([c for c in fake.calls if c[:2] == ["issue", "list"]])

    def test_the_closed_side_pages_past_one_graphql_page(self) -> None:
        """Newer links on another track fill the first page, so the track's head is on the second."""
        rows = {1: link(1, "default", 1, None, state="CLOSED")}
        for n in range(2, handoff.PAGE + 22):
            rows[n] = link(n, "other", n - 1, n - 1 if n > 2 else None, state="CLOSED")
        fake = FakeGh(rows)
        args = ("--title", "T", "--body-file", body_file(self, "w"))
        self.assertEqual(run(fake, "new", "--repo", "o/r", *args)[0], 0)
        tail = fake.issues[1001]["body"].splitlines()[-1]
        self.assertEqual(tail, handoff.render_marker("default", 2, 1))
        pages = [fields(c) for c in fake.calls if c[:2] == ["api", "graphql"]]
        self.assertTrue(all(int(f["first"][0]) <= handoff.PAGE for f in pages))
        self.assertTrue(any("after" in f for f in pages))

    def test_a_repository_with_issues_turned_off_refuses_rather_than_reading_empty(self) -> None:
        """GitHub answers the connection empty there, which would read as a chain never started."""
        fake = FakeGh({5: link(5, "default", 1, None)}, issues_on=False)
        for argv in (("tracks",), ("current",)):
            with self.subTest(argv=argv):
                code, _, err = run(fake, *argv, "--repo", "o/r")
                self.assertEqual(code, 1)
                self.assertIn("issues turned off", err)
                self.assertIn("--enable-issues", err)

    def test_a_cursor_that_does_not_advance_fails_rather_than_looping(self) -> None:
        """An empty page claiming more with a stuck cursor would otherwise be re-read forever."""
        for cursor in (None, "same"):
            with self.subTest(cursor=cursor):
                calls: list[list[str]] = []

                def stuck(
                    argv: list[str], cursor: Any = cursor, calls: list[list[str]] = calls
                ) -> str:
                    if argv[:2] == ["label", "list"]:
                        return json.dumps([{"name": handoff.LABEL}])
                    calls.append(argv)
                    if len(calls) > 5:
                        raise AssertionError(
                            "the read kept re-requesting a page that never advanced"
                        )
                    return connection([], more=True, cursor=cursor)

                err = io.StringIO()
                with (
                    unittest.mock.patch.object(handoff, "run_gh", stuck),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(err),
                ):
                    code = handoff.main(["tracks", "--repo", "o/r"])
                self.assertEqual(code, 2)
                self.assertIn("cursor that advances", err.getvalue())
                self.assertLessEqual(len(calls), 2)

    def test_a_response_that_is_no_issue_connection_is_an_execution_failure(self) -> None:
        def broken(argv: list[str]) -> str:
            if argv[:2] == ["label", "list"]:
                return json.dumps([{"name": handoff.LABEL}])
            return json.dumps({"data": {"repository": None}})

        err = io.StringIO()
        with (
            unittest.mock.patch.object(handoff, "run_gh", broken),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            code = handoff.main(["tracks", "--repo", "o/r"])
        self.assertEqual(code, 2)
        self.assertIn("issue connection", err.getvalue())
        self.assertNotIn("unmodeled", err.getvalue())

    def test_a_graphql_transport_failure_is_exit_2_never_a_refusal(self) -> None:
        """A read that did not run reports 2, where 1 is the refusal a caller can act on.

        The response carries a page of rows beside an `errors` set, so a reader ignoring the
        errors would answer from the rows and exit 0. The shared transport raises instead, and
        this script maps what it raises to the exit for a command that did not run.
        """
        for label, payload in (
            ("errors beside rows", {"data": json.loads(connection([]))["data"], "errors": [{}]}),
            ("no data", {"errors": [{"message": "boom"}]}),
            ("not an object", ["data"]),
            ("issues null", {"data": {"repository": {"hasIssuesEnabled": True, "issues": None}}}),
            ("no issues flag", {"data": {"repository": {"issues": {"nodes": []}}}}),
            (
                "no page info",
                {"data": {"repository": {"hasIssuesEnabled": True, "issues": {"nodes": []}}}},
            ),
        ):
            with self.subTest(label=label):

                def failing(argv: list[str], payload: Any = payload) -> str:
                    if argv[:2] == ["label", "list"]:
                        return json.dumps([{"name": handoff.LABEL}])
                    return json.dumps(payload)

                err = io.StringIO()
                with (
                    unittest.mock.patch.object(handoff, "run_gh", failing),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(err),
                ):
                    code = handoff.main(["tracks", "--repo", "o/r"])
                self.assertEqual(code, 2)
                self.assertNotIn("unmodeled", err.getvalue())


class SurfaceCase(unittest.TestCase):
    """A floor on what a healthy run reaches, since a shrunken table reports what a whole one does."""

    def test_every_subcommand_has_a_handler(self) -> None:
        declared = set(subcommands())
        self.assertEqual(declared, set(handoff.HANDLERS))
        self.assertGreaterEqual(len(declared), 6)

    def test_the_writing_subcommands_all_take_a_dry_run(self) -> None:
        choices = subcommands()
        for name in ("new", "close"):
            flags = {s for action in choices[name]._actions for s in action.option_strings}
            self.assertIn("--dry-run", flags, f"{name} can write and takes no --dry-run")

    def test_every_subcommand_requires_a_repo(self) -> None:
        for name, sub in subcommands().items():
            flags = {s for action in sub._actions for s in action.option_strings}
            self.assertIn("--repo", flags, f"{name} takes no --repo, so it resolves anywhere")


if __name__ == "__main__":
    unittest.main(verbosity=2)
