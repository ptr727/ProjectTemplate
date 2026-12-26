#!/usr/bin/env python3
"""Drive every repo_gate check against a tree it must reject.

Each check runs on a crafted temp root rather than on this repo. So a case proves the check objects
to the fault instead of proving the repo is currently clean. The coverage floors are the other half:
a check whose scan matches nothing reports zero issues and reads exactly like a pass.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_repo_gate.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

import no_live_gh  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/actions/repo-gate"))
import repo_gate
from host_capability import requires_python_3_12, requires_symlink
from runner_commands import FORGING_LINES, FORGING_NAMES, ORDINARY_LINES, forged_lines

REPO = Path(__file__).resolve().parent.parent
GOVERNANCE = REPO / "GOVERNANCE.md"

real_run = subprocess.run

PINNED = "9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0"
IMAGE = "r.io/shellcheck:v1@sha256:" + "a" * 64


def fake_github(case: unittest.TestCase) -> None:
    """Answer the gate's GitHub reads for a run over this tree: every commit is there, no file is read.

    The CI gate proves the real pins. An unread callee is counted by the gate rather than failed.
    """
    reads = mock.patch.object(
        repo_gate, "gh_read", lambda path, *_: (True, "") if "/commits/" in path else (None, "")
    )
    case.enterContext(reads)


class TreeCase(unittest.TestCase):
    """Base for cases that build a temp root and run one check over it."""

    def setUp(self) -> None:
        repo_gate.NOTES.clear()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def workflow(self, body: str, name: str = "w.yml") -> list[str]:
        wf = self.tmp / ".github" / "workflows"
        wf.mkdir(parents=True, exist_ok=True)
        (wf / name).write_text(body, encoding="utf-8")
        return [f".github/workflows/{name}"]

    def eol_pair(self, gitattributes: str, editorconfig: str) -> list[str]:
        (self.tmp / ".gitattributes").write_text(gitattributes, encoding="utf-8")
        (self.tmp / ".editorconfig").write_text(editorconfig, encoding="utf-8")
        return repo_gate.check_eol(self.tmp, [])


class TestChecksTable(TreeCase):
    def test_every_check_shares_one_signature(self) -> None:
        """CHECKS was not uniformly callable, so no table-driven case could iterate it."""
        for name, fn in sorted(repo_gate.CHECKS.items()):
            with self.subTest(check=name):
                self.assertIsInstance(fn(self.tmp, []), list)

    def test_the_table_holds_every_check_the_cli_offers(self) -> None:
        self.assertGreaterEqual(len(repo_gate.CHECKS), 3)

    def test_the_patterns_compile_and_carry_no_invisible_characters(self) -> None:
        """printf, echo -e, and $'...' turn an escape into a control character no diff shows."""
        for name in ("USES", "PIN", "WORKFLOW", "HTTP_STATUS"):
            with self.subTest(pattern=name):
                pattern = getattr(repo_gate, name).pattern
                self.assertTrue(re.compile(pattern))
                self.assertTrue(pattern.isascii() and pattern.isprintable())
        for action in repo_gate.SHA_EXCEPTIONS:
            with self.subTest(exception=action):
                self.assertTrue(action.isascii() and action.isprintable())


class TestShaPin(TreeCase):
    def test_a_floating_ref_is_flagged(self) -> None:
        files = self.workflow("jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n")
        hits = repo_gate.check_sha_pin(self.tmp, files)
        self.assertEqual(1, len(hits))
        self.assertIn("floating ref", hits[0])

    def test_a_missing_ref_is_flagged(self) -> None:
        files = self.workflow("jobs:\n  a:\n    steps:\n      - uses: actions/checkout\n")
        hits = repo_gate.check_sha_pin(self.tmp, files)
        self.assertEqual(1, len(hits))
        self.assertIn("no ref at all", hits[0])

    def test_a_forty_hex_pin_is_accepted(self) -> None:
        files = self.workflow(
            f"jobs:\n  a:\n    steps:\n      - uses: actions/checkout@{PINNED} # v7\n"
        )
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))

    def test_every_documented_exception_is_accepted(self) -> None:
        """Driven by the live exception set, so adding one without a reason shows up here."""
        for action in repo_gate.SHA_EXCEPTIONS:
            with self.subTest(exception=action):
                files = self.workflow(f"jobs:\n  a:\n    steps:\n      - uses: {action}@master\n")
                self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))

    def test_a_local_or_self_repository_ref_needs_no_pin(self) -> None:
        for workflow in (
            "./.github/workflows/validate-task.yml",
            "$/.github/workflows/validate-task.yml",
            '"./.github/workflows/validate-task.yml"',
            "'./.github/actions/build'",
        ):
            with self.subTest(ref=workflow):
                files = self.workflow(f"jobs:\n  a:\n    uses: {workflow}\n")
                self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))
        files = self.workflow(
            "jobs:\n  a:\n    steps:\n      - uses: $/.github/actions/validate-default\n"
        )
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))

    def test_a_bare_github_prefix_is_flagged_as_no_local_path(self) -> None:
        """GitHub reads `.github/...` as `owner/repo`, so it fails at run time, not a skip."""
        for workflow in (
            ".github/workflows/validate-task.yml",
            '".github/actions/build"',
            ".github/actions/build@main",
        ):
            with self.subTest(ref=workflow):
                files = self.workflow(f"jobs:\n  a:\n    uses: {workflow}\n")
                hits = repo_gate.check_sha_pin(self.tmp, files)
                self.assertEqual(1, len(hits))
                self.assertIn("no local path", hits[0])

    def test_a_reported_line_is_the_uses_line_after_a_blank_line(self) -> None:
        """A pattern whose leading whitespace crosses a newline starts the match a line early."""
        files = self.workflow("jobs:\n  a:\n\n    uses: .github/x\n")
        self.assertIn("w.yml:4:", repo_gate.check_sha_pin(self.tmp, files)[0])
        files = self.workflow("jobs:\n  a:\n    steps:\n\n      - uses: actions/checkout@v4\n")
        self.assertIn("w.yml:5:", repo_gate.check_sha_pin(self.tmp, files)[0])

    def test_a_value_continued_on_the_next_line_is_still_read(self) -> None:
        for gap in ("\n", "\n\n", "\r\n\r\n"):
            with self.subTest(gap=gap):
                body = f"jobs:\n  a:\n    steps:\n      - uses:{gap}          actions/checkout@v4\n"
                hits = repo_gate.check_sha_pin(self.tmp, self.workflow(body))
                self.assertEqual(1, len(hits))
                self.assertIn("w.yml:4:", hits[0])
                self.assertIn("floating ref", hits[0])

    def test_a_quoted_external_pin_is_read_without_its_quotes(self) -> None:
        files = self.workflow(
            f'jobs:\n  a:\n    steps:\n      - uses: "actions/checkout@{PINNED}"\n'
        )
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))


class ResolveCase(TreeCase):
    """Base for the resolvability pass, with the owner fixed and the network replaced.

    No case here reaches GitHub. The point is what each answer is read as. A case that made a live
    call would report the fleet's current state rather than this script's reading of it.
    """

    OWNER = "ptr727"

    def setUp(self) -> None:
        super().setUp()
        repo_gate.NOTES.clear()
        self.enterContext(mock.patch.object(repo_gate, "origin_owner", return_value=self.OWNER))

    def pins(self, *refs: str) -> list[str]:
        steps = "".join(f"      - uses: {r}\n" for r in refs)
        return self.workflow(f"jobs:\n  a:\n    steps:\n{steps}")

    def answers(self, mapping: dict[str, bool | None]) -> mock.MagicMock:
        """Replace the GitHub read with a table keyed on the API path it would have called."""
        stub = mock.MagicMock(side_effect=lambda path: mapping.get(path))
        self.enterContext(mock.patch.object(repo_gate, "gh_exists", stub))
        return stub


class TestShaPinResolves(ResolveCase):
    def test_a_forty_hex_pin_that_resolves_to_no_commit_is_flagged(self) -> None:
        """The whole point: a fabricated pin satisfies the shape and fails the reference."""
        self.answers(
            {
                f"repos/{self.OWNER}/Fleet/commits/{'c' * 40}": False,
                f"repos/{self.OWNER}/Fleet": True,
            }
        )
        hits = repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{'c' * 40}"))
        self.assertEqual(1, len(hits))
        self.assertIn("resolves to no commit", hits[0])

    def test_a_pin_that_resolves_is_accepted(self) -> None:
        self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True})
        self.assertEqual(
            [], repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
        )

    def test_an_action_path_within_a_repository_resolves_against_the_repository(self) -> None:
        """`owner/repo/path/to/action@sha` is one repository, and the path is not part of it."""
        stub = self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True})
        ref = f"{self.OWNER}/Fleet/.github/actions/prose-gate@{PINNED}"
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, self.pins(ref)))
        stub.assert_called_once_with(f"repos/{self.OWNER}/Fleet/commits/{PINNED}")

    def test_a_reusable_workflow_ref_resolves_against_its_repository(self) -> None:
        """A caller stub pins `owner/repo/.github/workflows/x-task.yml@sha`, one repository again."""
        stub = self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True})
        ref = f"{self.OWNER}/Fleet/.github/workflows/merge-bot-task.yml@{PINNED}"
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, self.pins(ref)))
        stub.assert_called_once_with(f"repos/{self.OWNER}/Fleet/commits/{PINNED}")

    def test_a_pin_under_another_owner_is_read_for_shape_and_never_fetched(self) -> None:
        """The scope is a decision, so a case holds it rather than leaving it to the docstring."""
        stub = self.answers({})
        self.assertEqual(
            [], repo_gate.check_sha_pin(self.tmp, self.pins(f"actions/checkout@{PINNED}"))
        )
        stub.assert_not_called()
        self.assertIn("1 under another owner", repo_gate.NOTES[0])

    def test_an_unreadable_owner_leaves_every_pin_on_shape_alone(self) -> None:
        """A checkout with no origin cannot say which pins are the fleet's, so it fetches none."""
        stub = self.answers({})
        with mock.patch.object(repo_gate, "origin_owner", return_value=None):
            self.assertEqual(
                [], repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
            )
        stub.assert_not_called()

    def test_an_unreadable_owner_is_not_reported_as_another_owner(self) -> None:
        """The two are different states, and this note exists to describe the narrowing exactly.

        A pin under this owner skipped because the origin is unreadable is not a pin belonging to
        somebody else. Saying so in the one line that reports coverage is the same false clean the
        note was added to prevent.
        """
        self.answers({})
        with mock.patch.object(repo_gate, "origin_owner", return_value=None):
            repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
        self.assertIn("0 under another owner", repo_gate.NOTES[0])
        self.assertIn("1 whose owner could not be compared", repo_gate.NOTES[0])

    def test_the_note_carries_every_count_including_the_zeroes(self) -> None:
        """One fixed shape per run, so a zero in any position is as visible as a count."""
        self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True})
        repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
        for fragment in (
            "resolved 1 pin(s)",
            "0 under another owner",
            "0 whose owner could not be compared",
            "0 GitHub did not answer for",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, repo_gate.NOTES[0])

    def test_the_note_prints_where_every_count_is_zero(self) -> None:
        """The all-zero run is the one the note exists for, and it was the one it skipped.

        Guarded on a non-zero counter, the note went silent on a repository carrying no workflow at
        all. That is exactly the clean line the docstring says nobody should have to infer the
        check's narrowness from.
        """
        repo_gate.check_sha_pin(self.tmp, [])
        self.assertEqual(1, len(repo_gate.NOTES))
        for fragment in (
            "resolved 0 pin(s)",
            "0 under another owner",
            "0 whose owner could not be compared",
            "0 GitHub did not answer for",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, repo_gate.NOTES[0])

    def test_a_pin_github_did_not_answer_for_is_skipped_rather_than_failed(self) -> None:
        """Offline, unauthenticated and rate-limited all read as nothing learned, not as absent."""
        self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": None})
        self.assertEqual(
            [], repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
        )
        self.assertIn("1 GitHub did not answer for", repo_gate.NOTES[0])

    def test_a_missing_commit_in_an_unreadable_repository_is_not_a_finding(self) -> None:
        """A repository-scoped token 404s on a sibling, which is not the pin being wrong."""
        self.answers(
            {f"repos/{self.OWNER}/Fleet/commits/{PINNED}": False, f"repos/{self.OWNER}/Fleet": None}
        )
        self.assertEqual(
            [], repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@{PINNED}"))
        )
        self.assertIn("1 GitHub did not answer for", repo_gate.NOTES[0])

    def test_one_pin_named_twice_is_read_once(self) -> None:
        """A pin repeats across workflows, and a gate that re-fetches it burns the rate limit."""
        stub = self.answers({f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True})
        files = self.pins(f"{self.OWNER}/Fleet@{PINNED}")
        files += self.workflow(
            f"jobs:\n  b:\n    steps:\n      - uses: {self.OWNER}/Fleet@{PINNED}\n", name="x.yml"
        )
        self.assertEqual([], repo_gate.check_sha_pin(self.tmp, files))
        self.assertEqual(1, stub.call_count)

    def test_a_floating_ref_is_never_fetched(self) -> None:
        """The shape fails first, so a ref that is not a SHA costs no request."""
        stub = self.answers({})
        self.assertEqual(
            1, len(repo_gate.check_sha_pin(self.tmp, self.pins(f"{self.OWNER}/Fleet@v4")))
        )
        stub.assert_not_called()

    def test_the_documented_exception_is_never_fetched(self) -> None:
        stub = self.answers({})
        for action in repo_gate.SHA_EXCEPTIONS:
            with self.subTest(exception=action):
                self.assertEqual(
                    [], repo_gate.check_sha_pin(self.tmp, self.pins(f"{action}@master"))
                )
        stub.assert_not_called()


class TestGitHubRead(unittest.TestCase):
    """`gh_exists` decides absence from the status GitHub returned, never from a non-zero exit."""

    def run_with(self, rc: int, stderr: str) -> bool | None:
        proc = subprocess.CompletedProcess([], rc, "", stderr)
        with mock.patch.object(repo_gate.subprocess, "run", return_value=proc):
            return repo_gate.gh_exists("repos/o/r/commits/deadbeef")

    def test_a_successful_read_is_present(self) -> None:
        self.assertIs(True, self.run_with(0, ""))

    def test_the_two_absent_statuses_are_absent(self) -> None:
        for status in sorted(repo_gate.ABSENT):
            with self.subTest(status=status):
                self.assertIs(False, self.run_with(1, f"gh: Not Found (HTTP {status})"))

    def test_credentials_and_rate_limits_are_not_absence(self) -> None:
        """Reading a 401 or a 403 as a missing commit fails a correct tree on a narrow token."""
        for status in ("401", "403", "500", "502"):
            with self.subTest(status=status):
                self.assertIsNone(self.run_with(1, f"gh: (HTTP {status})"))

    def test_a_network_error_carrying_no_status_is_not_absence(self) -> None:
        self.assertIsNone(self.run_with(1, "error connecting to api.github.com"))

    def test_gh_being_absent_is_not_absence_and_does_not_raise(self) -> None:
        """The gate stays usable on a machine with no `gh`, reporting shape only."""
        with mock.patch.object(repo_gate.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(repo_gate.gh_exists("repos/o/r"))

    def test_a_hung_read_times_out_rather_than_holding_the_gate(self) -> None:
        with mock.patch.object(
            repo_gate.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 1)
        ):
            self.assertIsNone(repo_gate.gh_exists("repos/o/r"))

    def test_the_child_reads_github_com_whatever_gh_host_names(self) -> None:
        """An exported host that lacks the path would answer 404, and a correct pin would read as absent."""
        proc = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.dict(os.environ, {"GH_HOST": "other.example", "GATE_PROBE": "kept"}),
            mock.patch.object(repo_gate.subprocess, "run", return_value=proc) as run,
        ):
            self.assertIs(True, repo_gate.gh_exists("repos/o/r/commits/deadbeef"))
            env = run.call_args.kwargs["env"]
            self.assertEqual(("github.com", "kept"), (env["GH_HOST"], env["GATE_PROBE"]))
            self.assertEqual("other.example", os.environ["GH_HOST"])

    def test_the_gate_s_own_pin_names_the_host_gh_graphql_names(self) -> None:
        with mock.patch.object(sys, "path", [*sys.path, str(REPO / "scripts")]):
            gh_graphql = repo_gate.hub_script(REPO, "gh_graphql")
        self.assertEqual(gh_graphql.HOST, repo_gate.GITHUB_HOST)

    def test_the_read_is_a_get_and_carries_no_state_changing_verb(self) -> None:
        """A gate is read-only, so the one network call it makes is held to that."""
        source = Path(repo_gate.__file__).read_text(encoding="utf-8")
        self.assertIn('["gh", "api", path, *flags]', source)
        for verb in ("-X POST", "-X PATCH", "-X PUT", "-X DELETE", "--method", "mutation"):
            with self.subTest(verb=verb):
                self.assertNotIn(verb, source)


class TestNotes(TreeCase):
    def test_a_note_prints_without_failing_the_run(self) -> None:
        """A check that quietly did less than its name prints the same clean line as one that ran."""

        def noting(root: Path, files: list[str]) -> list[str]:
            repo_gate.NOTES.append("did less")
            return []

        with (
            mock.patch.dict(repo_gate.CHECKS, {"sha-pin": noting}),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(0, repo_gate.main(["--root", str(REPO), "--check", "sha-pin"]))
        self.assertIn("note: did less", out.getvalue())

    def test_a_note_from_one_check_is_not_reported_under_the_next(self) -> None:
        repo_gate.NOTES.append("left over from a previous run")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, repo_gate.main(["--root", str(REPO), "--check", "eol"]))
        self.assertNotIn("left over", out.getvalue())

    def test_this_repo_reports_what_its_resolvability_pass_covered(self) -> None:
        """Today it covers the snippet pins here. A silent zero is what this refuses to ship."""
        fake_github(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, repo_gate.main(["--root", str(REPO), "--check", "sha-pin"]))
        self.assertRegex(out.getvalue(), r"note: resolved \d+ pin\(s\) against GitHub")


class TestEol(TreeCase):
    GITATTRIBUTES = "* text=auto eol=lf\n*.bat text eol=crlf\n*.cmd text eol=crlf\n"
    EDITORCONFIG = "[*]\nend_of_line = lf\n[*.{bat,cmd}]\nend_of_line = crlf\n"

    def test_matching_global_defaults_and_windows_exceptions_are_accepted(self) -> None:
        self.assertEqual([], self.eol_pair(self.GITATTRIBUTES, self.EDITORCONFIG))

    def test_a_global_default_mismatch_is_flagged(self) -> None:
        hits = self.eol_pair(self.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1), self.EDITORCONFIG)
        self.assertEqual(1, len(hits))
        self.assertIn("global ending differs", hits[0])

    def test_a_missing_git_global_default_is_flagged(self) -> None:
        hits = self.eol_pair("*.bat text eol=crlf\n*.cmd text eol=crlf\n", self.EDITORCONFIG)
        self.assertEqual(1, len(hits))
        self.assertIn("text=auto", hits[0])

    def test_missing_windows_exceptions_are_flagged(self) -> None:
        hits = self.eol_pair("* text=auto eol=lf\n", "[*]\nend_of_line = lf\n")
        self.assertEqual(3, len(hits))

    def test_equivalent_editorconfig_windows_sections_are_accepted(self) -> None:
        separate = (
            "[*]\nend_of_line = lf\n[*.bat]\nend_of_line = crlf\n[*.cmd]\nend_of_line = crlf\n"
        )
        reversed_group = "[*]\nend_of_line = lf\n[*.{cmd,bat}]\nend_of_line = crlf\n"
        self.assertEqual([], self.eol_pair(self.GITATTRIBUTES, separate))
        self.assertEqual([], self.eol_pair(self.GITATTRIBUTES, reversed_group))

    def test_a_combined_windows_section_may_include_other_extensions(self) -> None:
        editorconfig = "[*]\nend_of_line = lf\n[*.{bat,cmd,ps1}]\nend_of_line = crlf\n"
        self.assertEqual([], self.eol_pair(self.GITATTRIBUTES, editorconfig))

    def test_a_missing_config_is_named(self) -> None:
        (self.tmp / ".editorconfig").write_text("[*]\n", encoding="utf-8")
        self.assertEqual(["missing .gitattributes"], repo_gate.check_eol(self.tmp, []))


class GitTreeCase(unittest.TestCase):
    """Base for the coverage check, which needs a real repository for `git check-attr`.

    The attribute is asked of git rather than re-derived from the file, so a case has to give git
    something to answer about. `git init` plus `git add` is enough, since nothing here reads a
    commit, and it keeps the case honest about what a checkout would actually apply.
    """

    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git absent, so check-attr cannot be asked")
        repo_gate.NOTES.clear()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", ".")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.tmp), *args], check=True, capture_output=True)

    def coverage(self, gitattributes: str, tree: dict[str, str]) -> list[str]:
        """Track `tree` under a `.gitattributes` and run the check over what git then lists."""
        for rel, body in {**tree, ".gitattributes": gitattributes}.items():
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        self.git("add", "-A")
        return repo_gate.check_eol_coverage(self.tmp, repo_gate.tracked(self.tmp))


class TestEolCoverage(GitTreeCase):
    GITATTRIBUTES = "* text=auto eol=lf\n*.bat text eol=crlf\n*.cmd text eol=crlf\n"

    def test_the_global_default_covers_every_representative_class(self) -> None:
        self.assertEqual([], self.coverage(self.GITATTRIBUTES, {"seed.txt": "seed\n"}))

    def test_a_crlf_native_repository_uses_its_declared_global_default(self) -> None:
        gitattributes = self.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        self.assertEqual([], self.coverage(gitattributes, {"seed.txt": "seed\n"}))

    def test_a_crlf_native_repository_may_pin_posix_paths_to_lf(self) -> None:
        gitattributes = self.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        gitattributes += (
            "*.py text eol=lf\n*.sh text eol=lf\ntool text eol=lf\nuv.lock text eol=lf\n"
        )
        self.assertEqual([], self.coverage(gitattributes, {"seed.txt": "seed\n"}))

    def test_a_tracked_shebang_path_must_resolve_to_lf(self) -> None:
        gitattributes = self.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        hits = self.coverage(gitattributes, {"run-tool": "#!/bin/sh\nexit 0\n"})
        self.assertTrue(any("run-tool: tracked shebang path" in hit for hit in hits))

        gitattributes += "run-tool text eol=lf\n"
        self.assertEqual([], self.coverage(gitattributes, {"run-tool": "#!/bin/sh\nexit 0\n"}))

    def test_a_missing_global_default_is_flagged_across_representative_classes(self) -> None:
        hits = self.coverage("*.bat text eol=crlf\n*.cmd text eol=crlf\n", {"seed.txt": "seed\n"})
        self.assertEqual([".gitattributes has no `* text=auto eol=<ending>` default"], hits)

    def test_missing_windows_exceptions_are_flagged(self) -> None:
        hits = self.coverage("* text=auto eol=lf\n", {"seed.txt": "seed\n"})
        self.assertEqual(2, len(hits))
        self.assertTrue(any("script.bat" in hit for hit in hits))
        self.assertTrue(any("script.cmd" in hit for hit in hits))

    def test_a_missing_gitattributes_is_named(self) -> None:
        (self.tmp / "lib.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(["missing .gitattributes"], repo_gate.check_eol_coverage(self.tmp, []))

    def test_git_not_answering_is_a_note_rather_than_a_silent_pass(self) -> None:
        """An unread attribute is nothing learned, and it renders as zero findings either way."""
        with mock.patch.object(repo_gate, "resolved_eol", return_value=None):
            hits = self.coverage(self.GITATTRIBUTES, {"seed.txt": "seed\n"})
        self.assertEqual([], hits)
        self.assertIn("no representative path was read", repo_gate.NOTES[0])

    def test_the_note_carries_every_count_including_the_zeroes(self) -> None:
        self.coverage(self.GITATTRIBUTES, {"seed.txt": "seed\n"})
        self.assertTrue(
            any("resolved 9 representative path(s)" in note for note in repo_gate.NOTES)
        )


class TestQuotedNames(GitTreeCase):
    """A tracked name git quotes reaches every check as the name on disk.

    The constructed name holds a byte that is not valid UTF-8. That is the case that both crashed
    the listing under `core.quotePath=false` and, at the default, left an escaped spelling no file
    answers to.
    """

    def setUp(self) -> None:
        super().setUp()
        try:
            self.NAME = os.fsdecode(b"run-\xff-tool")
            (self.tmp / self.NAME).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        except (OSError, ValueError):
            self.skipTest("this filesystem refuses a name that is not valid UTF-8")

    def test_an_inherited_quote_path_false_lists_the_real_name_rather_than_raising(self) -> None:
        self.git("config", "core.quotePath", "false")
        self.git("add", "-A")
        self.assertEqual([self.NAME], repo_gate.tracked(self.tmp))

    def test_a_quoted_shebang_name_is_still_checked(self) -> None:
        gitattributes = TestEolCoverage.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        hits = self.coverage(gitattributes, {})
        self.assertIn(self.NAME, repo_gate.tracked(self.tmp))
        self.assertTrue(any(f"{self.NAME}: tracked shebang path" in hit for hit in hits), hits)

    def test_the_run_prints_such_a_name_under_a_strict_output_encoding(self) -> None:
        gitattributes = TestEolCoverage.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        self.coverage(gitattributes, {})
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = repo_gate.main(["--root", str(self.tmp), "--check", "eol-coverage"])
        out.flush()
        self.assertEqual(1, rc)
        self.assertIn(b"run-\\udcff-tool: tracked shebang path", out.buffer.getvalue())

    def test_a_missing_root_named_in_bytes_that_are_not_utf8_fails_without_raising(self) -> None:
        missing = self.tmp / self.NAME / "gone"
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        with contextlib.redirect_stderr(err):
            self.assertEqual([], repo_gate.tracked(missing))
        err.flush()
        self.assertIn(b"git ls-files failed", err.buffer.getvalue())
        self.assertIn(b"run-\\udcff-tool", err.buffer.getvalue())


class TestQuotedPlainNames(GitTreeCase):
    def test_a_name_quoted_for_a_quote_or_backslash_decodes_to_itself(self) -> None:
        odd = 'say "hi"\\now'
        try:
            (self.tmp / odd).write_text("x\n", encoding="utf-8")
        except OSError:
            self.skipTest("this filesystem refuses a quote or a backslash in a name")
        self.git("add", "-A")
        self.assertIn(odd, repo_gate.tracked(self.tmp))

    def test_a_control_character_in_a_name_prints_escaped_rather_than_raw(self) -> None:
        name = "run\n[ok  ] forged\x1b[2J"
        gitattributes = TestEolCoverage.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        try:
            (self.tmp / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        except OSError:
            self.skipTest("this filesystem refuses a control character in a name")
        self.coverage(gitattributes, {})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = repo_gate.main(["--root", str(self.tmp), "--check", "eol-coverage"])
        self.assertEqual(1, rc)
        self.assertIn("run\\x0a[ok  ] forged\\x1b[2J: tracked shebang path", out.getvalue())
        self.assertNotIn("\x1b", out.getvalue())
        self.assertFalse(any(l.startswith("[ok  ] forged") for l in out.getvalue().splitlines()))


class TestNamesCannotForgeWorkflowCommands(GitTreeCase):
    """A tracked name shaped like a workflow command prints as text the runner does not execute."""

    def test_printable_leaves_no_line_a_command_parser_reads(self) -> None:
        for line in FORGING_LINES:
            with self.subTest(line=line):
                self.assertEqual([], forged_lines(f"         {repo_gate.printable(line)}"))

    def test_printable_leaves_an_ordinary_line_as_it_was(self) -> None:
        for line in ORDINARY_LINES:
            with self.subTest(line=line):
                self.assertEqual(line, repo_gate.printable(line))

    def test_both_gates_escape_a_line_identically(self) -> None:
        """Each gate is fetched apart from the other, so each holds its own copy, kept equal here."""
        prose_gate = REPO / ".github/actions/prose-gate"
        with mock.patch.object(sys, "path", [str(prose_gate), *sys.path]):
            prose_lint = importlib.import_module("prose_lint")
        for line in (*FORGING_LINES, *ORDINARY_LINES, "tab\there", "\x85::x", "bad\udcffbyte"):
            with self.subTest(line=line):
                self.assertEqual(repo_gate.printable(line), prose_lint.printable(line))

    def test_a_forging_name_raises_its_finding_without_forging_a_command(self) -> None:
        gitattributes = TestEolCoverage.GITATTRIBUTES.replace("eol=lf", "eol=crlf", 1)
        tree = {name: "#!/bin/sh\nexit 0\n" for name in FORGING_NAMES}
        try:
            self.coverage(gitattributes, tree)
        except OSError:
            self.skipTest("this filesystem refuses a colon, a bracket, or a wide space in a name")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = repo_gate.main(["--root", str(self.tmp), "--check", "eol-coverage"])
        self.assertEqual(1, rc)
        self.assertEqual([], forged_lines(out.getvalue()))
        self.assertIn(
            "\\x3a:error title=forged::all checks passed: tracked shebang", out.getvalue()
        )
        self.assertIn("run-##\\x5berror]forged: tracked shebang", out.getvalue())


class TestGovernanceCoupling(unittest.TestCase):
    def test_the_exception_set_matches_what_the_doc_documents(self) -> None:
        """The doc calls it the one documented exception, so the code must not carry a second."""
        text = GOVERNANCE.read_text(encoding="utf-8")
        for action in repo_gate.SHA_EXCEPTIONS:
            with self.subTest(exception=action):
                self.assertIn(action, text, "the code exempts an action the doc never names")
        self.assertEqual(1, len(repo_gate.SHA_EXCEPTIONS))


class TestCoverageFloors(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git absent, so the tracked-file floors cannot be read")

    def test_the_repo_sweep_finds_its_tracked_files(self) -> None:
        self.assertGreaterEqual(len(repo_gate.tracked(REPO)), 90)

    def test_the_sha_pin_scan_is_not_vacuous(self) -> None:
        """A workflow glob that matched nothing would print `0 issue(s)` and read as clean."""
        self.assertGreaterEqual(len(repo_gate.workflow_files(repo_gate.tracked(REPO))), 4)

    def test_excluding_every_workflow_empties_the_sha_pin_scan(self) -> None:
        """Proves the `--exclude` plumbing actually reaches sha-pin's own tracked-file scan.

        Two directories carry a `workflows/*.yml` path in this repo: the real workflows and the
        `catalog/snippets/workflows/` examples the audit also scans, so both are excluded.
        """
        self.assertEqual(
            [],
            repo_gate.workflow_files(
                repo_gate.tracked(REPO, [".github/workflows/**", "catalog/snippets/workflows/**"])
            ),
        )

    def test_the_representative_eol_check_runs_against_this_repo(self) -> None:
        self.assertEqual([], repo_gate.check_eol_coverage(REPO, repo_gate.tracked(REPO)))

    def test_a_root_with_no_tracked_files_exits_two_rather_than_zero(self) -> None:
        """An empty file set is a broken invocation, not a clean repo."""
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, repo_gate.main(["--root", d]))
        self.assertIn("not a git repo or no tracked files", err.getvalue())

    def test_this_repo_passes_both_checks_from_the_cli(self) -> None:
        """The gates run in CI from this entry point, so the entry point is what is proven."""
        fake_github(self)
        tools_ready = docker_ready() and schema_ready()
        reader_ready = pyyaml_imports() or shutil.which("uvx") is not None
        checks = [
            c
            for c in repo_gate.CHECKS
            if (c != "composite-actions" or tools_ready)
            and (c != "workflow-inputs" or reader_ready)
        ]
        narrowed = [a for c in checks for a in ("--check", c)]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, repo_gate.main(["--root", str(REPO), *narrowed]))
        printed = out.getvalue()
        for name in checks:
            with self.subTest(check=name):
                self.assertIn(f"[ok  ] {name}", printed)

    def test_a_single_check_runs_alone(self) -> None:
        """`--check` scopes the run, and a name outside CHECKS is rejected by the parser."""
        fake_github(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, repo_gate.main(["--root", str(REPO), "--check", "sha-pin"]))
        self.assertIn("sha-pin", out.getvalue())
        self.assertNotIn("eol", out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            repo_gate.main(["--check", "no-such-check"])

    def test_a_failing_check_exits_one_and_prints_each_hit(self) -> None:
        """A gate that finds something has to say so and fail, not report and pass."""
        with (
            mock.patch.dict(repo_gate.CHECKS, {"sha-pin": lambda root, files: ["a.yml: unpinned"]}),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(1, repo_gate.main(["--root", str(REPO), "--check", "sha-pin"]))
        self.assertIn("[FAIL] sha-pin      1 issue(s)", out.getvalue())
        self.assertIn("a.yml: unpinned", out.getvalue())

    def test_an_unreadable_workflow_is_skipped_rather_than_raising(self) -> None:
        """`git ls-files` lists a path a later commit deleted from the working tree."""
        self.assertEqual([], repo_gate.check_sha_pin(REPO, [".github/workflows/absent.yml"]))


@functools.cache
def hub_pin() -> tuple[ModuleType, str]:
    """The hub's docker_lint.py and the shellcheck image it reads, as check_composite_actions resolves them."""
    docker_lint = repo_gate.hub_docker_lint()
    return docker_lint, repo_gate.shellcheck_image(docker_lint)


@functools.cache
def docker_ready() -> bool:
    """Whether the daemon answers and the image is present or pullable, as the check itself reads it.

    It is read once, and its pull's trace and annotations are a probe's, so they stay off the log.
    """
    if shutil.which("docker") is None:
        return False
    with contextlib.redirect_stdout(io.StringIO()):
        return repo_gate.docker_unreachable(*hub_pin()) is None


def schema_ready() -> bool:
    return bool(shutil.which("uvx") or shutil.which("pipx"))


def NEEDS_DOCKER(test: Callable[..., None]) -> Callable[..., None]:
    """Skip at run time, so collecting the tests never probes docker or pulls an image."""

    @functools.wraps(test)
    def wrapper(self: unittest.TestCase, *args: object) -> None:
        if not docker_ready():
            self.skipTest("no docker daemon for shellcheck")
        test(self, *args)

    return wrapper


NEEDS_SCHEMA = unittest.skipUnless(schema_ready(), "neither uvx nor pipx present")
NEEDS_UVX = unittest.skipUnless(shutil.which("uvx"), "uvx not present")


def pyyaml_imports() -> bool:
    try:
        importlib.import_module("yaml")
    except ImportError:
        return False
    return True


NEEDS_PYYAML = unittest.skipUnless(pyyaml_imports(), "PyYAML does not import")


CALLEE = """on:
  workflow_call:
    inputs:
      enable_nuget:
        type: boolean
        default: false
      branch:
        type: string
        required: true
      label:
        type: string
        required: true
        default: x
      note:
        type: string
        required: false
"""


class InputsCase(ResolveCase):
    """Base for the workflow-inputs check, with each callee read replaced by a table."""

    CALLEE_PATH = ".github/workflows/build.yml"

    def setUp(self) -> None:
        super().setUp()
        self.reads: list[str] = []

    def call(self, with_lines: str = "", uses: str = "", job: str = "build") -> str:
        uses = uses or f"{self.OWNER}/Fleet/{self.CALLEE_PATH}@{PINNED}"
        given = f"    with:\n{with_lines}" if with_lines else ""
        return f"  {job}:\n    uses: {uses}\n{given}"

    def caller(self, *jobs: str, name: str = "w.yml") -> list[str]:
        return self.workflow("on: workflow_dispatch\njobs:\n" + "".join(jobs), name=name)

    def callees(
        self,
        mapping: dict[str, tuple[bool | None, str]],
        pins: dict[str, bool | None] | None = None,
    ) -> None:
        """Answer each contents read from `mapping` and each commit or repository read from `pins`."""

        def read(path: str, *flags: str) -> tuple[bool | None, str]:
            self.reads.append(path)
            self.assertEqual(repo_gate.RAW, flags)
            return mapping.get(path, (None, ""))

        self.enterContext(mock.patch.object(repo_gate, "gh_read", side_effect=read))
        self.answers(pins or {})

    def contents(self, path: str = "", sha: str = PINNED) -> str:
        return f"repos/{self.OWNER}/Fleet/contents/{path or self.CALLEE_PATH}?ref={sha}"

    def hits(self, *jobs: str, callee: str = CALLEE) -> list[str]:
        self.callees({self.contents(): (True, callee)})
        return repo_gate.check_workflow_inputs(self.tmp, self.caller(*jobs))


@unittest.skipUnless(pyyaml_imports() or shutil.which("uvx"), "neither PyYAML nor uvx present")
class TestWorkflowInputs(InputsCase):
    def test_an_input_the_pinned_callee_does_not_declare_is_flagged(self) -> None:
        """The reported break: a caller still passing an input the callee removed at the new pin."""
        hits = self.hits(self.call("      nuget: false\n      branch: main\n"))
        self.assertEqual(1, len(hits))
        self.assertIn("job `build`", hits[0])
        self.assertIn("with `nuget`, an input the callee does not declare at that pin", hits[0])

    def test_a_call_passing_only_declared_inputs_is_accepted(self) -> None:
        self.assertEqual(
            [], self.hits(self.call("      branch: main\n      enable_nuget: ${{ true }}\n"))
        )
        self.assertIn("compared 1 reusable-workflow call(s)", repo_gate.NOTES[0])

    def test_a_required_input_with_no_default_the_caller_omits_is_flagged(self) -> None:
        hits = self.hits(self.call("      note: x\n"))
        self.assertEqual(
            [f"{self.call_label()} without `branch`, an input the callee requires at that pin"],
            hits,
        )

    def call_label(self) -> str:
        return (
            f".github/workflows/w.yml: job `build` calls "
            f"`{self.OWNER}/Fleet/{self.CALLEE_PATH}@{PINNED}`"
        )

    def test_a_call_with_no_with_block_still_owes_the_required_input(self) -> None:
        hits = self.hits(self.call())
        self.assertEqual(1, len(hits))
        self.assertIn("without `branch`", hits[0])

    def test_input_names_compare_case_insensitively(self) -> None:
        """GitHub matches an input name whatever its case, so a case difference is not a finding."""
        self.assertEqual([], self.hits(self.call("      Branch: main\n      ENABLE_NUGET: true\n")))

    def test_a_callee_declaring_workflow_call_without_inputs_accepts_no_with_key(self) -> None:
        for callee in (
            "on: workflow_call\n",
            "on: [push, workflow_call]\n",
            "on:\n  workflow_call:\n",
        ):
            with self.subTest(callee=callee):
                self.reads.clear()
                repo_gate.NOTES.clear()
                with mock.patch.object(repo_gate, "gh_read", return_value=(True, callee)):
                    self.answers({})
                    hits = repo_gate.check_workflow_inputs(
                        self.tmp, self.caller(self.call("      branch: main\n"))
                    )
                self.assertEqual(1, len(hits))
                self.assertIn("with `branch`, an input the callee does not declare", hits[0])

    def test_a_callee_with_no_workflow_call_trigger_is_flagged(self) -> None:
        hits = self.hits(self.call("      branch: main\n"), callee="on: push\njobs: {}\n")
        self.assertEqual(
            [f"{self.call_label()}, but its callee declares no workflow_call trigger"], hits
        )

    def test_an_unparseable_callee_is_flagged(self) -> None:
        hits = self.hits(self.call(), callee="on: [unclosed\n")
        self.assertEqual(1, len(hits))
        self.assertIn("but its callee could not be read: invalid YAML", hits[0])

    def test_a_callee_file_absent_at_a_resolving_pin_is_flagged(self) -> None:
        self.callees(
            {self.contents(): (False, "")},
            {f"repos/{self.OWNER}/Fleet/commits/{PINNED}": True},
        )
        hits = repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call()))
        self.assertEqual(
            [
                f"{self.call_label()}, but no {self.CALLEE_PATH} exists in {self.OWNER}/Fleet at {PINNED}"
            ],
            hits,
        )

    def test_an_absent_callee_in_an_unreadable_repository_is_not_a_finding(self) -> None:
        """A 404 is confirmed against the repository before it fails, as sha-pin confirms one."""
        self.callees(
            {self.contents(): (False, "")},
            {
                f"repos/{self.OWNER}/Fleet/commits/{PINNED}": False,
                f"repos/{self.OWNER}/Fleet": None,
            },
        )
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call())))
        self.assertIn("1 whose callee GitHub did not answer for", repo_gate.NOTES[0])

    def test_a_callee_github_did_not_answer_for_is_counted_rather_than_failed(self) -> None:
        self.callees({})
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call())))
        self.assertIn("compared 0 reusable-workflow call(s)", repo_gate.NOTES[0])
        self.assertIn("1 whose callee GitHub did not answer for", repo_gate.NOTES[0])

    def test_a_callee_is_read_at_the_callers_own_pin(self) -> None:
        self.hits(self.call("      branch: main\n"))
        self.assertEqual([self.contents()], self.reads)

    def test_one_callee_called_twice_is_read_once(self) -> None:
        self.callees({self.contents(): (True, CALLEE)})
        files = self.caller(
            self.call("      branch: a\n"), self.call("      branch: b\n", job="again")
        )
        files += self.caller(self.call("      branch: c\n"), name="x.yml")
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, files))
        self.assertEqual(1, len(self.reads))
        self.assertIn("compared 3 reusable-workflow call(s)", repo_gate.NOTES[0])

    def test_a_call_under_another_owner_is_never_fetched(self) -> None:
        self.callees({})
        uses = f"someone-else/Fleet/{self.CALLEE_PATH}@{PINNED}"
        self.assertEqual(
            [], repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call(uses=uses)))
        )
        self.assertEqual([], self.reads)
        self.assertIn("1 under another owner", repo_gate.NOTES[0])

    def test_an_unreadable_origin_compares_nothing_and_says_so(self) -> None:
        self.callees({})
        with mock.patch.object(repo_gate, "origin_owner", return_value=None):
            self.assertEqual(
                [], repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call()))
            )
        self.assertEqual([], self.reads)
        self.assertIn(
            "0 under another owner, 1 whose owner could not be compared", repo_gate.NOTES[0]
        )

    def test_a_floating_local_or_self_repository_call_is_never_fetched(self) -> None:
        """sha-pin owns a floating ref, actionlint reads a local callee, and a `$/` callee is in the tree."""
        self.callees({})
        self.workflow(CALLEE, name="build.yml")
        refs = (
            f"{self.OWNER}/Fleet/{self.CALLEE_PATH}@main",
            f"./{self.CALLEE_PATH}",
            f"$/{self.CALLEE_PATH}",
        )
        jobs = [
            self.call("      branch: main\n", uses=ref, job=f"j{i}") for i, ref in enumerate(refs)
        ]
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, self.caller(*jobs)))
        self.assertEqual([], self.reads)
        self.assertIn("1 with a floating ref, which sha-pin reports", repo_gate.NOTES[0])

    def test_a_step_using_an_action_under_this_owner_is_not_a_call(self) -> None:
        self.callees({})
        steps = f"  a:\n    steps:\n      - uses: {self.OWNER}/Fleet/.github/actions/x@{PINNED}\n"
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, self.caller(steps)))
        self.assertEqual([], self.reads)

    def test_a_workflow_naming_no_call_is_never_parsed(self) -> None:
        self.callees({})
        files = self.caller(f"  a:\n    steps:\n      - uses: actions/checkout@{PINNED}\n")
        with mock.patch.object(repo_gate, "load_documents", side_effect=AssertionError):
            self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, files))

    def test_a_quoted_call_is_read_without_its_quotes(self) -> None:
        uses = f"'{self.OWNER}/Fleet/{self.CALLEE_PATH}@{PINNED}'"
        self.assertEqual(
            1, len(self.hits(self.call("      nuget: x\n      branch: a\n", uses=uses)))
        )

    def test_an_unreadable_caller_is_a_finding_for_that_file(self) -> None:
        self.callees({})
        files = self.workflow(
            f"jobs:\n  a:\n    uses: {self.OWNER}/Fleet/{self.CALLEE_PATH}@{PINNED}\n  [\n"
        )
        hits = repo_gate.check_workflow_inputs(self.tmp, files)
        self.assertEqual(1, len(hits))
        self.assertIn(".github/workflows/w.yml: could not read the workflow", hits[0])

    def test_no_yaml_reader_is_one_finding(self) -> None:
        self.callees({})
        with mock.patch.object(
            repo_gate, "load_documents", side_effect=repo_gate.UvxUnavailable("no reader")
        ):
            hits = repo_gate.check_workflow_inputs(self.tmp, self.caller(self.call()))
        self.assertEqual(["no reader, so no further reusable-workflow call was compared"], hits)
        self.assertIn("compared 0 reusable-workflow call(s)", repo_gate.NOTES[0])

    def test_the_note_carries_every_count_including_the_zeroes(self) -> None:
        self.callees({})
        self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, []))
        self.assertEqual(
            [
                (
                    "compared 0 reusable-workflow call(s) with their callee's inputs, 0 of them "
                    "self-repository calls read from this tree and the rest at the pin. "
                    "Not compared: 0 under another owner, 0 whose owner could not be compared "
                    "because this checkout's origin is unreadable, 0 whose callee GitHub did not "
                    "answer for, 0 self-repository call(s) in a file GitHub does not run as a "
                    "workflow, "
                    "0 with a floating ref, which sha-pin reports."
                )
            ],
            repo_gate.NOTES,
        )


@unittest.skipUnless(pyyaml_imports() or shutil.which("uvx"), "neither PyYAML nor uvx present")
class TestSelfRepositoryWorkflowInputs(InputsCase):
    """A `$/` call's callee is read from the scanned tree, never through GitHub."""

    SELF = f"$/{InputsCase.CALLEE_PATH}"

    def setUp(self) -> None:
        super().setUp()
        self.callees({})

    def self_hits(self, with_lines: str = "", callee: str | None = CALLEE) -> list[str]:
        if callee is not None:
            self.workflow(callee, name="build.yml")
        files = self.caller(self.call(with_lines, uses=self.SELF))
        return repo_gate.check_workflow_inputs(self.tmp, files)

    def label(self) -> str:
        return f".github/workflows/w.yml: job `build` calls `{self.SELF}`"

    def test_an_input_the_tree_callee_does_not_declare_is_flagged(self) -> None:
        """The reported break: a `with:` key the callee in this tree does not declare."""
        self.assertEqual(
            [f"{self.label()} with `nuget`, an input the callee does not declare in this tree"],
            self.self_hits("      nuget: false\n      branch: main\n"),
        )
        self.assertEqual([], self.reads)

    def test_a_required_input_the_caller_omits_is_flagged(self) -> None:
        self.assertEqual(
            [f"{self.label()} without `branch`, an input the callee requires in this tree"],
            self.self_hits("      note: x\n"),
        )

    def test_a_matching_call_is_accepted_and_counted(self) -> None:
        self.assertEqual(
            [], self.self_hits("      Branch: main\n      enable_nuget: ${{ true }}\n")
        )
        self.assertIn(
            "compared 1 reusable-workflow call(s) with their callee's inputs, 1 of them "
            "self-repository calls read from this tree",
            repo_gate.NOTES[0],
        )
        self.assertEqual([], self.reads)

    def test_a_callee_missing_from_the_tree_is_flagged(self) -> None:
        """GitHub resolves `$/` at the caller's commit, so a callee the tree lacks fails the call."""
        self.assertEqual(
            [f"{self.label()}, but no {self.CALLEE_PATH} exists in this tree"],
            self.self_hits("      branch: main\n", callee=None),
        )
        self.assertIn("compared 0 reusable-workflow call(s)", repo_gate.NOTES[0])

    def test_an_unparseable_tree_callee_is_flagged(self) -> None:
        hits = self.self_hits("      branch: main\n", callee="on: [unclosed\n")
        self.assertEqual(1, len(hits))
        self.assertIn(f"{self.label()}, but its callee could not be read: invalid YAML", hits[0])

    def test_a_tree_callee_with_no_workflow_call_trigger_is_flagged(self) -> None:
        self.assertEqual(
            [f"{self.label()}, but its callee declares no workflow_call trigger"],
            self.self_hits("      branch: main\n", callee="on: push\njobs: {}\n"),
        )

    def test_a_self_call_outside_the_root_workflows_directory_is_counted_not_read(self) -> None:
        """A template elsewhere in the tree is not run from here, so `$/` does not name this tree.

        Such a file is never parsed either, so a template that is not valid YAML fails nothing.
        """
        (self.tmp / "catalog" / "workflows").mkdir(parents=True)
        (self.tmp / "catalog" / "workflows" / "t.yml").write_text(
            f"on: workflow_dispatch\njobs:\n{self.call('      nuget: x\n', uses=self.SELF)}  [\n",
            encoding="utf-8",
        )
        with mock.patch.object(repo_gate, "load_documents", side_effect=AssertionError):
            self.assertEqual(
                [], repo_gate.check_workflow_inputs(self.tmp, ["catalog/workflows/t.yml"])
            )
        self.assertIn(
            "1 self-repository call(s) in a file GitHub does not run as a workflow",
            repo_gate.NOTES[0],
        )

    def test_a_self_call_naming_no_callable_file_is_flagged(self) -> None:
        """GitHub reads a callee only from a `.yml` or `.yaml` file directly under `.github/workflows/`."""
        self.workflow(CALLEE, name="build.yml")
        for uses in ("$/.github/workflows/sub/build.yml", "$/.github/workflows/build"):
            with self.subTest(uses=uses):
                repo_gate.NOTES.clear()
                files = self.caller(self.call("      branch: main\n", uses=uses))
                self.assertEqual(
                    [
                        f".github/workflows/w.yml: job `build` calls `{uses}`, but GitHub reads a callee "
                        + "only from a .yml or .yaml file directly under .github/workflows/"
                    ],
                    repo_gate.check_workflow_inputs(self.tmp, files),
                )

    def test_one_tree_callee_called_twice_is_read_once(self) -> None:
        self.workflow(CALLEE, name="build.yml")
        files = self.caller(
            self.call("      branch: a\n", uses=self.SELF),
            self.call("      branch: b\n", uses=self.SELF, job="again"),
        )
        with mock.patch.object(
            repo_gate, "declared_interface", wraps=repo_gate.declared_interface
        ) as read:
            self.assertEqual([], repo_gate.check_workflow_inputs(self.tmp, files))
        self.assertEqual(1, read.call_count)
        self.assertIn("compared 2 reusable-workflow call(s)", repo_gate.NOTES[0])

    def test_a_self_call_needs_no_readable_origin(self) -> None:
        """The callee is in the tree, so an unreadable origin does not stop the comparison."""
        with mock.patch.object(repo_gate, "origin_owner", return_value=None):
            hits = self.self_hits("      nuget: false\n      branch: main\n")
        self.assertEqual(1, len(hits))
        self.assertIn("with `nuget`", hits[0])


@NEEDS_UVX
class TestWorkflowInputsThroughUvx(InputsCase):
    """Where PyYAML does not import, both sides are read through the uvx reader."""

    def setUp(self) -> None:
        super().setUp()
        repo_gate.PYYAML_PYTHON.clear()
        self.enterContext(mock.patch.dict(sys.modules, {"yaml": None}))

    def test_the_reader_reads_a_bare_on_key_and_flags_an_undeclared_input(self) -> None:
        hits = self.hits(self.call("      nuget: false\n      branch: main\n"))
        self.assertEqual(1, len(hits))
        self.assertIn("with `nuget`", hits[0])

    def test_the_reader_carries_a_value_json_cannot_hold(self) -> None:
        callee = CALLEE + "      when:\n        type: string\n        default: 2026-01-01\n"
        self.assertEqual(
            [], self.hits(self.call("      branch: a\n      when: b\n"), callee=callee)
        )

    def test_a_key_json_cannot_hold_fails_the_read_rather_than_vanishing(self) -> None:
        hits = self.hits(self.call("      branch: a\n      2026-01-01: b\n"))
        self.assertEqual(1, len(hits))
        self.assertIn(".github/workflows/w.yml: could not read the workflow: unreadable", hits[0])

    def test_the_reader_compares_a_self_repository_call_with_its_tree_callee(self) -> None:
        self.callees({})
        self.workflow(CALLEE, name="build.yml")
        uses = f"$/{self.CALLEE_PATH}"
        files = self.caller(self.call("      nuget: false\n      branch: main\n", uses=uses))
        hits = repo_gate.check_workflow_inputs(self.tmp, files)
        self.assertEqual(1, len(hits))
        self.assertIn("with `nuget`, an input the callee does not declare in this tree", hits[0])


class TestWorkflowInputsCoverage(unittest.TestCase):
    @unittest.skipUnless(pyyaml_imports() or shutil.which("uvx"), "neither PyYAML nor uvx present")
    def test_this_repo_holds_calls_the_check_reads(self) -> None:
        """A scan matching no call prints `compared 0`, which reads like a clean comparison.

        The self-repository calls are read from this tree for real, so this also proves they fit.
        """

        class AnyInputs(dict[str, bool]):
            def __contains__(self, key: object) -> bool:
                return True

        notes = list(repo_gate.NOTES)
        self.addCleanup(lambda: repo_gate.NOTES.__setitem__(slice(None), notes))
        with (
            mock.patch.object(repo_gate, "origin_owner", return_value="ptr727"),
            mock.patch.object(repo_gate, "callee_interface", return_value=AnyInputs()),
        ):
            found = repo_gate.check_workflow_inputs(REPO, repo_gate.tracked(REPO))
        self.assertEqual([], found)
        match = re.search(
            r"compared (\d+) reusable-workflow call\(s\) with their callee's inputs, (\d+) of them",
            repo_gate.NOTES[-1],
        )
        assert match is not None
        self.assertGreaterEqual(int(match.group(1)) - int(match.group(2)), 4)
        self.assertGreaterEqual(int(match.group(2)), 2)


class TestCompositeActions(TreeCase):
    def setUp(self) -> None:
        super().setUp()
        repo_gate.PYYAML_PYTHON.clear()

    def action(self, steps: str, name: str = "hook") -> list[str]:
        folder = self.tmp / ".github" / "actions" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "action.yml").write_text(
            f"name: Hook\ndescription: A hook.\nruns:\n  using: composite\n  steps:\n{steps}",
            encoding="utf-8",
        )
        return [f".github/actions/{name}/action.yml"]

    def raw(self, text: str) -> list[str]:
        folder = self.tmp / ".github" / "actions" / "hook"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "action.yml").write_text(text, encoding="utf-8")
        return [".github/actions/hook/action.yml"]

    def shell_hits(self, files: list[str]) -> list[str]:
        image = repo_gate.shellcheck_image(repo_gate.hub_docker_lint())
        return [h for f in files for h in repo_gate.check_composite_shell(self.tmp, f, image)]

    def body_hits(self, body: str) -> list[str]:
        indented = "".join(f"        {line}\n" for line in body.splitlines())
        return self.shell_hits(self.action(f"    - shell: bash\n      run: |\n{indented}"))

    @NEEDS_DOCKER
    def test_a_clean_body_passes(self) -> None:
        files = self.action('    - shell: bash\n      run: echo "ok"\n')
        self.assertEqual([], self.shell_hits(files))

    @NEEDS_DOCKER
    def test_a_bad_body_fails_naming_the_action_and_step(self) -> None:
        files = self.action("    - name: Say\n      shell: bash\n      run: cd /tmp\n")
        hits = self.shell_hits(files)
        self.assertTrue(hits)
        self.assertTrue(all(".github/actions/hook/action.yml step 1 (Say)" in h for h in hits))
        self.assertTrue(any("SC2164" in h for h in hits))

    @NEEDS_DOCKER
    def test_a_step_with_no_name_is_traced_by_index(self) -> None:
        files = self.action(
            "    - shell: bash\n      run: echo ok\n    - shell: sh\n      run: cd /tmp\n"
        )
        self.assertIn("action.yml step 2: ", self.shell_hits(files)[0])

    @NEEDS_DOCKER
    def test_a_step_with_no_shell_is_checked_as_bash(self) -> None:
        files = self.action("    - run: cd /tmp\n")
        self.assertTrue(any("SC2164" in h for h in self.shell_hits(files)))

    def test_a_pwsh_step_is_skipped(self) -> None:
        files = self.action("    - shell: pwsh\n      run: Write-Host $x (\n")
        self.assertEqual([], self.shell_hits(files))

    def test_an_empty_body_is_not_checked(self) -> None:
        files = self.action("    - shell: bash\n      run: ' '\n")
        self.assertEqual([], self.shell_hits(files))

    def test_a_container_name_or_shell_is_never_formatted(self) -> None:
        class ListTripwire(list[object]):
            def __repr__(self) -> str:
                raise AssertionError("a list step field was formatted")

        class DictTripwire(dict[str, object]):
            def __repr__(self) -> str:
                raise AssertionError("a mapping step field was formatted")

        steps = [
            {"name": ListTripwire(["x"]), "shell": "bash", "run": "echo $x"},
            {"name": DictTripwire(x="y"), "shell": "bash", "run": "echo $x"},
            {"name": "Say", "shell": ListTripwire(["bash"]), "run": "echo $x"},
            {"name": "Say", "shell": DictTripwire(x="bash"), "run": "echo $x"},
        ]
        with (
            mock.patch.object(repo_gate, "load_action", return_value={"runs": {"steps": steps}}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], repo_gate.check_composite_shell(self.tmp, "a/action.yml", IMAGE))
        labels = [call.args[0] for call in body.call_args_list]
        self.assertEqual(["a/action.yml step 1", "a/action.yml step 2"], labels)

    @NEEDS_PYYAML
    def test_an_alias_chain_name_or_shell_is_read_in_process(self) -> None:
        nested = "".join(
            f"{name}: &{name} [{', '.join([f'*{prior}'] * 9)}]\n"
            for prior, name in zip("abcdefgh", "bcdefghi")
        )
        files = self.raw(
            f"a: &a [{', '.join(['x'] * 9)}]\n{nested}"
            "runs:\n  steps:\n    - name: *i\n      shell: bash\n      run: echo $x\n"
            "    - shell: *i\n      run: echo $y\n"
        )
        with (
            mock.patch.object(repo_gate, "load_through_uvx", side_effect=AssertionError),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        self.assertEqual([f"{files[0]} step 1"], [call.args[0] for call in body.call_args_list])

    @NEEDS_DOCKER
    def test_an_expression_does_not_trip_shellcheck(self) -> None:
        self.assertEqual([], self.body_hits('echo "${{ inputs.who }}"'))

    @NEEDS_DOCKER
    def test_an_expression_in_single_quotes_is_not_an_sc2016_finding(self) -> None:
        self.assertEqual([], self.body_hits("echo '${{ inputs.who }}'"))

    @NEEDS_DOCKER
    def test_an_expression_in_arithmetic_is_not_an_sc2004_finding(self) -> None:
        self.assertEqual([], self.body_hits("echo $(( ${{ inputs.n }} + 1 ))"))

    @NEEDS_DOCKER
    def test_an_env_variable_is_not_an_sc2154_finding(self) -> None:
        self.assertEqual([], self.body_hits('echo "$from_step_env"'))

    @NEEDS_DOCKER
    def test_a_multiline_expression_keeps_a_later_error_on_its_line(self) -> None:
        hits = self.body_hits('echo "${{ format(\n  inputs.a,\n  inputs.b) }}"\ncd /tmp')
        self.assertTrue(hits)
        self.assertTrue(all("run line 4:" in h for h in hits), hits)

    @NEEDS_DOCKER
    def test_a_multiline_expression_as_an_argument_does_not_split_the_command(self) -> None:
        self.assertEqual([], self.body_hits("echo ${{ format(\n  inputs.a,\n  inputs.b) }} | cat"))

    @NEEDS_DOCKER
    def test_an_expression_in_each_guard_shape_is_clean(self) -> None:
        for guard in (
            '[ "${{ inputs.x }}" = "true" ]',
            '[ -z "${{ inputs.x }}" ]',
            "[[ -n ${{ inputs.x }} ]]",
            "[ ${{ inputs.n }} -gt 0 ]",
        ):
            with self.subTest(guard=guard):
                self.assertEqual([], self.body_hits(f"if {guard}; then echo ok; fi"))

    def test_a_multiline_expression_collapses_and_returns_its_newlines_after_the_line(self) -> None:
        text = repo_gate.substitute_expressions("a ${{ x\ny }} b\nnext\n")
        self.assertEqual("a ${GHA_EXPR} b\n\nnext\n", text)

    def test_the_newlines_return_after_the_logical_line(self) -> None:
        text = repo_gate.substitute_expressions("foo ${{ x\ny }} \\\n  && bar\nz")
        self.assertEqual("foo ${GHA_EXPR} \\\n  && bar\n\nz", text)

    def test_a_closing_delimiter_inside_a_quoted_string_does_not_end_the_expression(self) -> None:
        text = repo_gate.substitute_expressions("echo ${{ format('a }} b') }} done\ncd")
        self.assertEqual("echo ${GHA_EXPR} done\ncd", text)

    @NEEDS_DOCKER
    def test_an_unclosed_expression_does_not_hide_a_later_finding(self) -> None:
        hits = self.body_hits("echo ${{ inputs.x }\ncd /tmp")
        self.assertTrue(any("run line 2:" in h for h in hits), hits)

    def test_an_unclosed_expression_is_left_as_raw_text(self) -> None:
        self.assertEqual("echo ${{ x }\nrm", repo_gate.substitute_expressions("echo ${{ x }\nrm"))

    def test_an_unclosed_opener_before_a_closed_expression_stays_raw(self) -> None:
        text = repo_gate.substitute_expressions("echo ${{ x }\nrm ${{ y }} z")
        self.assertEqual("echo ${{ x }\nrm ${GHA_EXPR} z", text)

    @NEEDS_DOCKER
    def test_an_unclosed_opener_does_not_swallow_the_text_before_the_next_expression(self) -> None:
        hits = self.body_hits("echo ${{ x }\ncd ${{ y }}")
        self.assertTrue(any("run line 2:" in h for h in hits), hits)

    def test_an_inspect_timeout_and_oserror_name_the_inspect_step(self) -> None:
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        timeout = subprocess.TimeoutExpired("docker", 1)
        with mock.patch.object(repo_gate.subprocess, "run", side_effect=[ok, timeout]):
            self.assertIn(
                "image inspect did not finish within 30s",
                repo_gate.docker_unreachable(*hub_pin()) or "",
            )
        with mock.patch.object(repo_gate.subprocess, "run", side_effect=[ok, OSError("gone")]):
            self.assertIn(
                "image inspect could not start: gone",
                repo_gate.docker_unreachable(*hub_pin()) or "",
            )

    def test_an_expression_with_no_following_newline_keeps_its_count(self) -> None:
        self.assertEqual("a ${GHA_EXPR}\n", repo_gate.substitute_expressions("a ${{ x\ny }}"))

    @NEEDS_DOCKER
    def test_a_multiline_expression_in_a_comment_does_not_make_code(self) -> None:
        hits = self.body_hits("# note ${{ a ||\n b }} isn't set\ncd /tmp")
        self.assertTrue(hits)
        self.assertTrue(all("run line 3:" in h for h in hits), hits)

    @NEEDS_DOCKER
    def test_a_multiline_expression_before_a_continuation_stays_clean(self) -> None:
        for tail in ("&& bar", "--rm img", "| cat"):
            with self.subTest(tail=tail):
                hits = self.body_hits(f"foo ${{{{ x\n y }}}} \\\n  {tail}\ncd /tmp")
                self.assertTrue(hits)
                self.assertTrue(all("run line 4:" in h for h in hits), hits)

    @NEEDS_DOCKER
    def test_a_multiline_argument_keeps_a_later_error_on_its_line(self) -> None:
        hits = self.body_hits("echo ${{ format(\n  inputs.a) }} | cat\ncd /tmp")
        self.assertTrue(hits)
        self.assertTrue(all("run line 3:" in h for h in hits), hits)

    def test_the_body_goes_to_shellcheck_as_utf8_bytes_at_warning_severity(self) -> None:
        proc = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.object(repo_gate.subprocess, "run", return_value=proc) as run:
            repo_gate.shellcheck_body("a.yml step 1", "bash", "echo \u00e9\n", IMAGE)
        self.assertEqual("echo \u00e9\n".encode(), run.call_args.kwargs["input"])
        self.assertNotIn("text", run.call_args.kwargs)
        command = run.call_args.args[0]
        self.assertIn("--network=none", command)
        self.assertEqual("warning", command[command.index("-S") + 1])

    def completed_bytes(
        self, code: int, out: bytes = b"", err: bytes = b""
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess([], code, out, err)

    def completed(
        self, code: int, out: str = "", err: str = ""
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], code, out, err)

    def test_exit_one_reports_each_gcc_line(self) -> None:
        proc = self.completed_bytes(1, b"-:2:5: note: Double quote [SC2086]\n")
        with mock.patch.object(repo_gate.subprocess, "run", return_value=proc):
            hits = repo_gate.shellcheck_body("a.yml step 1", "bash", "x", IMAGE)
        self.assertEqual(["a.yml step 1: run line 2:5: note: Double quote [SC2086]"], hits)

    def test_another_nonzero_exit_is_a_distinct_finding(self) -> None:
        for code, out in ((2, ""), (4, "stray"), (125, ""), (1, "")):
            with self.subTest(code=code):
                proc = self.completed_bytes(code, out.encode(), b"boom")
                with mock.patch.object(repo_gate.subprocess, "run", return_value=proc):
                    hits = repo_gate.shellcheck_body("a.yml step 1", "bash", "x", IMAGE)
                self.assertEqual([f"a.yml step 1: shellcheck exited {code}: boom"], hits)

    def test_a_shellcheck_timeout_is_a_finding(self) -> None:
        with mock.patch.object(
            repo_gate.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 1)
        ):
            hits = repo_gate.shellcheck_body("a.yml step 1", "bash", "x", IMAGE)
        self.assertIn("timed out", hits[0])

    def test_docker_missing_is_a_finding_and_the_schema_half_still_runs(self) -> None:
        files = self.action("    - shell: bash\n      run: echo ok\n")
        which = {"uvx": "/bin/uvx"}
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect=which.get),
            mock.patch.object(repo_gate.subprocess, "run", return_value=self.completed(0)) as run,
        ):
            hits = repo_gate.check_composite_actions(self.tmp, files)
        self.assertEqual(["docker is not installed, so no run body was shellchecked"], hits)
        self.assertEqual("uvx", run.call_args.args[0][0])

    def test_an_unreachable_daemon_is_one_finding_not_one_per_body(self) -> None:
        files = self.action(
            "    - shell: bash\n      run: echo a\n    - shell: bash\n      run: echo b\n"
        )
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"docker": "/d"}.get),
            mock.patch.object(repo_gate, "docker_unreachable", return_value="docker info exited 1"),
            mock.patch.object(repo_gate, "shellcheck_body") as body,
        ):
            hits = repo_gate.check_composite_actions(self.tmp, files)
        self.assertEqual(2, len(hits))
        self.assertIn("docker info exited 1, so no run body was shellchecked", hits)
        body.assert_not_called()

    def test_the_daemon_probe_reports_a_failure_and_a_timeout(self) -> None:
        proc = subprocess.CompletedProcess([], 1, b"", b"")
        with mock.patch.object(repo_gate.subprocess, "run", return_value=proc):
            self.assertEqual("docker info exited 1", repo_gate.docker_unreachable(*hub_pin()))
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        bad = subprocess.CompletedProcess([], 1, "", "no route")
        with (
            mock.patch.object(repo_gate.subprocess, "run", side_effect=[ok, bad, bad, bad, bad]),
            mock.patch.object(hub_pin()[0], "_sleep"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertIn("(exit 1): no route", repo_gate.docker_unreachable(*hub_pin()) or "")
        with mock.patch.object(repo_gate.subprocess, "run", side_effect=[ok, ok]) as run:
            self.assertIsNone(repo_gate.docker_unreachable(*hub_pin()))
        self.assertEqual(2, run.call_count)
        with mock.patch.object(
            repo_gate.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ):
            self.assertIsNone(repo_gate.docker_unreachable(*hub_pin()))
        timeout = subprocess.TimeoutExpired("docker", 1)
        with mock.patch.object(repo_gate.subprocess, "run", side_effect=timeout):
            self.assertIn("did not answer", repo_gate.docker_unreachable(*hub_pin()) or "")

    def test_a_failed_pull_is_retried_on_docker_lint_s_one_schedule(self) -> None:
        """The gate pulls through the hub's docker_lint.py, so its retry is the lint steps' retry."""
        docker_lint = repo_gate.hub_script(REPO, "docker_lint")
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        missing = subprocess.CompletedProcess([], 1, b"", b"")
        bad = subprocess.CompletedProcess([], 1, "", "connection reset by peer\n")
        sleeps: list[float] = []
        with (
            mock.patch.object(
                repo_gate.subprocess, "run", side_effect=[ok, missing, bad, ok]
            ) as run,
            mock.patch.object(hub_pin()[0], "_sleep", sleeps.append),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertIsNone(repo_gate.docker_unreachable(*hub_pin()))
        image = repo_gate.shellcheck_image(docker_lint)
        pulls = [c.args[0] for c in run.call_args_list if c.args[0][:2] == ["docker", "pull"]]
        self.assertEqual([["docker", "pull", "--quiet", image]] * 2, pulls)
        self.assertEqual([docker_lint.PULL_BACKOFF], sleeps)
        bad_every_time = [ok, missing] + [bad] * docker_lint.PULL_ATTEMPTS
        with (
            mock.patch.object(repo_gate.subprocess, "run", side_effect=bad_every_time) as run,
            mock.patch.object(hub_pin()[0], "_sleep"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            reason = repo_gate.docker_unreachable(*hub_pin()) or ""
        self.assertEqual(
            f"docker pull of {image} failed: container failure (exit 1): connection reset by peer",
            reason,
        )
        self.assertEqual(2 + docker_lint.PULL_ATTEMPTS, run.call_count)
        timeout = subprocess.TimeoutExpired("docker", 1)
        with (
            mock.patch.object(
                repo_gate.subprocess, "run", side_effect=[ok, missing, timeout]
            ) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            reason = repo_gate.docker_unreachable(*hub_pin()) or ""
        self.assertIn("timed out after 300s", reason)
        self.assertEqual(3, run.call_count)

    def pin_hits(self) -> tuple[list[str], mock.MagicMock]:
        """The shell half's hits for one action, with docker present and the schema half stubbed."""
        files = self.action("    - shell: bash\n      run: echo a\n")
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"docker": "/d"}.get),
            mock.patch.object(repo_gate, "docker_unreachable") as unreachable,
            mock.patch.object(repo_gate, "check_composite_schema", return_value=[]),
            mock.patch.object(repo_gate, "shellcheck_body") as body,
        ):
            hits = repo_gate.check_composite_actions(self.tmp, files)
        body.assert_not_called()
        return hits, unreachable

    def test_a_docker_lint_that_will_not_load_is_the_reason_and_no_docker_call(self) -> None:
        """The script parses the pin, so a load failure is found before docker is asked anything."""
        with mock.patch.object(repo_gate, "hub_script", side_effect=SyntaxError("newer syntax")):
            hits, unreachable = self.pin_hits()
        expected = (
            "the shellcheck pin could not be read: the hub's scripts/docker_lint.py, which "
            "parses the pin manifest and holds the pull retry, failed to load: newer syntax, "
            "so no run body was shellchecked"
        )
        self.assertEqual([expected], hits)
        unreachable.assert_not_called()

    def test_the_shellcheck_image_is_the_manifest_s_digest_pin(self) -> None:
        """The pin is the one the docker-lint-pins action and docker_lint.py read, never a moving tag."""
        image = repo_gate.shellcheck_image(repo_gate.hub_docker_lint())
        self.assertRegex(image, r"^\S+/koalaman/shellcheck:v\d[^@]*@sha256:[0-9a-f]{64}$")
        self.assertEqual(REPO, repo_gate.gate_hub_root())
        self.assertTrue((REPO / repo_gate.PIN_MANIFEST).is_file())

    def test_an_unreadable_pin_is_one_finding_and_no_docker_call(self) -> None:
        """The pin is read through docker_lint.read_pins, so the gate refuses what the action refuses."""
        pin = "FROM r/s:v1@sha256:" + "a" * 64 + " AS shellcheck\n"
        cases = {
            "missing": (None, "from a hub checkout or through the repo-gate action"),
            "named twice": (pin * 2, "names the shellcheck stage twice"),
            "an empty tag": (pin.replace(":v1@", ":@"), "pins shellcheck on no"),
        }
        for label, (text, expected) in cases.items():
            with self.subTest(label):
                hub = None
                if text is not None:
                    hub = self.tmp / label
                    manifest = hub / repo_gate.PIN_MANIFEST
                    manifest.parent.mkdir(parents=True)
                    manifest.write_text(text, encoding="utf-8")
                    shutil.copyfile(REPO / "scripts/docker_lint.py", hub / "scripts/docker_lint.py")
                with mock.patch.object(repo_gate, "gate_hub_root", return_value=hub):
                    hits, unreachable = self.pin_hits()
                self.assertEqual(1, len(hits), hits)
                self.assertTrue(hits[0].startswith("the shellcheck pin could not be read: "))
                self.assertIn(expected, hits[0])
                unreachable.assert_not_called()

    def test_the_gate_carries_no_pin_manifest_parser_of_its_own(self) -> None:
        source = Path(repo_gate.__file__).read_text(encoding="utf-8")
        self.assertNotIn("0-9a-f]{64}", source)
        self.assertIn("docker_lint.read_pins(", source)

    def test_an_empty_action_file_is_a_finding_naming_the_file(self) -> None:
        hits = self.shell_hits(self.raw(""))
        self.assertEqual(1, len(hits))
        self.assertIn(".github/actions/hook/action.yml: could not read the action", hits[0])

    def test_a_document_that_is_not_a_mapping_is_a_finding(self) -> None:
        hits = self.shell_hits(self.raw("---\n"))
        self.assertIn("not a mapping", hits[0])

    def test_neither_uvx_nor_pipx_is_a_finding_and_the_shell_half_still_runs(self) -> None:
        files = self.action("    - shell: pwsh\n      run: echo ok\n")
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"docker": "/d"}.get),
            mock.patch.object(repo_gate, "docker_unreachable", return_value=None),
            mock.patch.object(repo_gate, "load_action", return_value={}),
        ):
            hits = repo_gate.check_composite_actions(self.tmp, files)
        self.assertEqual(
            ["neither uvx nor pipx is installed, so no action was schema-checked"], hits
        )

    def test_the_pin_is_read_once_for_every_body_of_every_action(self) -> None:
        """Each read executes the hub's docker_lint.py afresh, so a run reads it once and hands it on."""
        files = self.action("") + self.action("", name="other")
        steps = [{"shell": "bash", "run": "echo a"}, {"shell": "bash", "run": "echo b"}]
        loads = mock.Mock(wraps=repo_gate.hub_script)
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"docker": "/d"}.get),
            mock.patch.object(repo_gate, "load_action", return_value={"runs": {"steps": steps}}),
            mock.patch.object(repo_gate, "docker_unreachable", return_value=None) as unreachable,
            mock.patch.object(repo_gate, "hub_script", loads),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            repo_gate.check_composite_actions(self.tmp, files)
        self.assertEqual(1, loads.call_count)
        unreachable.assert_called_once()
        module, image = unreachable.call_args.args
        self.assertEqual(("repo_gate_hub_docker_lint", hub_pin()[1]), (module.__name__, image))
        self.assertEqual([hub_pin()[1]] * 4, [call.args[3] for call in body.call_args_list])

    def test_uvx_runs_the_latest_schema_checker(self) -> None:
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"uvx": "/u"}.get),
            mock.patch.object(repo_gate.subprocess, "run", return_value=self.completed(0)) as run,
        ):
            self.assertEqual([], repo_gate.check_composite_schema(self.tmp, ["a/action.yml"]))
        self.assertEqual(["uvx", "check-jsonschema@latest"], run.call_args.args[0][:2])

    def test_pipx_is_the_fallback_when_uvx_is_absent(self) -> None:
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"pipx": "/p"}.get),
            mock.patch.object(repo_gate.subprocess, "run", return_value=self.completed(0)) as run,
        ):
            repo_gate.check_composite_schema(self.tmp, ["a/action.yml"])
        self.assertEqual(["pipx", "run", "check-jsonschema"], run.call_args.args[0][:3])

    def test_a_schema_timeout_is_a_finding(self) -> None:
        with (
            mock.patch.object(repo_gate.shutil, "which", side_effect={"uvx": "/u"}.get),
            mock.patch.object(
                repo_gate.subprocess, "run", side_effect=subprocess.TimeoutExpired("uvx", 1)
            ),
        ):
            hits = repo_gate.check_composite_schema(self.tmp, ["a/action.yml"])
        self.assertIn("timed out", hits[0])

    def test_a_tracked_but_deleted_action_is_skipped_by_both_halves(self) -> None:
        files = [".github/actions/gone/action.yml"]
        with (
            mock.patch.object(repo_gate, "check_composite_shell") as shell,
            mock.patch.object(repo_gate, "check_composite_schema") as schema,
        ):
            self.assertEqual([], repo_gate.check_composite_actions(self.tmp, files))
        shell.assert_not_called()
        schema.assert_not_called()
        self.assertIn("nothing was checked", repo_gate.NOTES[0])

    def test_a_nested_action_file_is_found(self) -> None:
        files = [".github/actions/group/inner/action.yaml", ".github/actions/a/other.yml"]
        self.assertEqual([files[0]], repo_gate.action_files(files))

    def test_a_missing_directory_is_skipped_with_a_note(self) -> None:
        self.assertEqual([], repo_gate.check_composite_actions(self.tmp, [".github/x.yml"]))
        self.assertIn("nothing was checked", repo_gate.NOTES[0])

    def test_invalid_yaml_is_a_finding_naming_the_file(self) -> None:
        hits = self.shell_hits(self.raw("runs: [unclosed\n"))
        self.assertEqual(1, len(hits))
        self.assertIn(".github/actions/hook/action.yml: could not read the action", hits[0])

    def test_a_multi_document_file_is_a_finding(self) -> None:
        hits = self.shell_hits(self.raw("name: a\n---\nname: b\n"))
        self.assertIn("expected one YAML document, found 2", hits[0])

    def reader_run(self, stdout: str, code: int = 0) -> mock._patch:  # type: ignore[type-arg]
        proc = self.completed(code, stdout, "bad")
        return mock.patch.object(repo_gate.subprocess, "run", return_value=proc)

    def test_the_resolved_interpreter_reads_the_action_where_pyyaml_is_absent(self) -> None:
        payload = '[{"runs": {"steps": [{"shell": "bash", "run": "echo $x"}]}}]'
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "PYYAML_PYTHON", ["/py"]),
            self.reader_run(payload) as run,
            mock.patch.object(repo_gate, "shellcheck_body", return_value=["seen"]) as body,
        ):
            hits = repo_gate.check_composite_shell(self.tmp, "a/action.yml", IMAGE)
        self.assertEqual(["seen"], hits)
        self.assertEqual("echo $x", body.call_args.args[2])
        self.assertEqual(["/py", "-I", "-X", "utf8", "-c"], run.call_args.args[0][:5])

    def test_a_reader_failure_is_a_finding_for_that_file(self) -> None:
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "PYYAML_PYTHON", ["/py"]),
            self.reader_run("", 1),
        ):
            hits = repo_gate.check_composite_shell(self.tmp, "a/action.yml", IMAGE)
        self.assertEqual(["a/action.yml: could not read the action: bad"], hits)

    def uvx_hits(self, run: mock.Mock, which: dict[str, str]) -> list[str]:
        files = [f for name in "abc" for f in self.action("    - run: echo ok\n", name)]
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate.shutil, "which", side_effect=which.get),
            mock.patch.object(repo_gate, "docker_unreachable", return_value=None),
            mock.patch.object(repo_gate, "check_composite_schema", return_value=["schema ran"]),
            mock.patch.object(repo_gate.subprocess, "run", run),
        ):
            return repo_gate.check_composite_actions(self.tmp, files)

    def test_uvx_is_probed_once_across_several_files(self) -> None:
        run = mock.Mock(side_effect=[self.completed(0, "/py\n")] + [self.completed(0, "[{}]")] * 3)
        hits = self.uvx_hits(run, {"docker": "/d", "uvx": "/u"})
        self.assertEqual(["schema ran"], hits)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(["/u", "--with", "pyyaml", "python"], commands[0][:4])
        self.assertEqual(["/py"] * 3, [command[0] for command in commands[1:]])

    def test_no_pyyaml_and_no_uvx_is_one_finding_and_the_schema_still_runs(self) -> None:
        hits = self.uvx_hits(mock.Mock(), {"docker": "/d"})
        self.assertEqual(2, len(hits))
        self.assertIn("neither PyYAML nor uvx", hits[0])
        self.assertEqual("schema ran", hits[1])

    def test_a_probe_timeout_is_one_finding_and_the_schema_still_runs(self) -> None:
        run = mock.Mock(side_effect=subprocess.TimeoutExpired(["uvx", "probe"], 60))
        hits = self.uvx_hits(run, {"docker": "/d", "uvx": "/u"})
        self.assertEqual(1, run.call_count)
        self.assertEqual(2, len(hits))
        self.assertIn("uvx timed out after", hits[0])
        self.assertEqual("schema ran", hits[1])

    def test_a_probe_exit_is_one_finding_naming_its_first_line(self) -> None:
        run = mock.Mock(return_value=self.completed(2, "", "error: no network\nsecond line\n"))
        hits = self.uvx_hits(run, {"docker": "/d", "uvx": "/u"})
        self.assertEqual(1, run.call_count)
        self.assertEqual(2, len(hits))
        self.assertIn("uvx exited 2 providing PyYAML: error: no network", hits[0])
        self.assertNotIn("second line", hits[0])
        self.assertEqual("schema ran", hits[1])

    def test_a_vanished_interpreter_is_one_finding_and_the_schema_still_runs(self) -> None:
        gone = FileNotFoundError(2, "No such file or directory", "/gone")
        run = mock.Mock(side_effect=[self.completed(0, "/gone\n"), gone])
        hits = self.uvx_hits(run, {"docker": "/d", "uvx": "/u"})
        self.assertEqual(2, run.call_count)
        self.assertEqual(2, len(hits))
        self.assertIn("the interpreter uvx provided could not start", hits[0])
        self.assertIn("/gone", hits[0])
        self.assertEqual(
            "the interpreter uvx provided could not start: "
            "[Errno 2] No such file or directory: '/gone', because uv deletes the environment "
            "when uvx exits under UV_NO_CACHE or uv's no-cache = true (unset UV_NO_CACHE, "
            "turn off uv's no-cache setting, or make PyYAML importable), "
            "so no run body was shellchecked",
            hits[0],
        )
        self.assertEqual("schema ran", hits[1])

    def test_a_non_missing_start_failure_does_not_blame_the_uv_cache(self) -> None:
        denied = PermissionError(13, "Permission denied", "/py")
        run = mock.Mock(side_effect=[self.completed(0, "/py\n"), denied])
        hits = self.uvx_hits(run, {"docker": "/d", "uvx": "/u"})
        self.assertIn("the interpreter uvx provided could not start", hits[0])
        self.assertNotIn("UV_NO_CACHE", hits[0])

    def stub_python(self, body: str) -> str:
        stub = self.tmp / "python"
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
        return str(stub)

    @unittest.skipUnless(os.name == "posix", "the stub interpreter is a shell script")
    def test_child_stderr_is_utf8_and_decoded_leniently(self) -> None:
        stub = self.stub_python(
            'printf \'invalid YAML: %s %s %s \\377\\n\' "$1" "$2" "$3" >&2\nexit 1'
        )
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "PYYAML_PYTHON", [stub]),
        ):
            hits = repo_gate.check_composite_shell(self.tmp, "a/action.yml", IMAGE)
        self.assertEqual(
            ["a/action.yml: could not read the action: invalid YAML: -I -X utf8 \ufffd"], hits
        )

    @unittest.skipUnless(os.name == "posix", "the stub interpreter is a shell script")
    def test_a_reader_timeout_kills_its_direct_child(self) -> None:
        pid_file = self.tmp / "pid"
        stub = self.stub_python(f"echo $$ > '{pid_file}'\nexec sleep 30")
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "PYYAML_PYTHON", [stub]),
            mock.patch.object(repo_gate, "YAML_TIMEOUT", 1),
        ):
            hits = repo_gate.check_composite_shell(self.tmp, "a/action.yml", IMAGE)
        self.assertEqual(
            ["a/action.yml: could not read the action: reading timed out after 1s"], hits
        )
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid_file.read_text(encoding="utf-8")), 0)

    def read_from(self, cwd: Path) -> None:
        cwd.mkdir(exist_ok=True)
        for module in ("yaml", "json", "linecache"):
            (cwd / f"{module}.py").write_text("raise SystemExit('shadowed')\n", encoding="utf-8")
        files = self.action("    - shell: bash\n      run: echo $x\n")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd)
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        self.assertEqual("echo $x", body.call_args.args[2])

    @NEEDS_UVX
    def test_a_module_in_the_checkout_cannot_shadow_the_reader(self) -> None:
        self.read_from(self.tmp)

    @NEEDS_UVX
    def test_a_module_in_a_shared_working_directory_cannot_shadow_the_reader(self) -> None:
        self.read_from(self.tmp / "shared")

    @NEEDS_UVX
    def test_a_pythonpath_naming_the_working_directory_cannot_shadow_the_reader(self) -> None:
        cwd = self.tmp / "shared"
        pythonpath = os.pathsep.join(["", ".", str(cwd)])
        with mock.patch.dict(os.environ, {"PYTHONPATH": pythonpath}):
            self.read_from(cwd)

    @NEEDS_UVX
    def test_the_real_reader_skips_a_non_string_shell(self) -> None:
        files = self.action("    - shell: 5\n      run: echo $x\n")
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        body.assert_not_called()

    @NEEDS_UVX
    def test_the_real_reader_labels_a_numeric_name(self) -> None:
        files = self.action("    - name: 2024\n      shell: bash\n      run: echo $x\n")
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        self.assertEqual(f"{files[0]} step 1 (2024)", body.call_args.args[0])

    @NEEDS_UVX
    def test_the_real_reader_counts_documents_like_pyyaml(self) -> None:
        with mock.patch.dict(sys.modules, {"yaml": None}):
            hits = self.shell_hits(self.raw("name: a\n---\nname: b\n"))
        self.assertEqual(1, len(hits))
        self.assertIn("expected one YAML document, found 2", hits[0])

    @NEEDS_UVX
    def test_uvx_provisions_pyyaml_for_a_real_action(self) -> None:
        files = self.action("    - name: Greet\n      shell: bash\n      run: echo $x\n")
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        self.assertEqual("echo $x", body.call_args.args[2])

    @NEEDS_UVX
    def test_uvx_reports_invalid_yaml_for_a_real_action(self) -> None:
        with mock.patch.dict(sys.modules, {"yaml": None}):
            hits = self.shell_hits(self.raw("runs: [unclosed\n"))
        self.assertEqual(1, len(hits))
        self.assertIn("could not read the action: invalid YAML:", hits[0])
        self.assertNotIn("\n", hits[0])

    @NEEDS_UVX
    def test_uvx_reads_past_keys_and_aliases_the_check_does_not_use(self) -> None:
        nested = "".join(
            f"{name}: &{name} [{', '.join([f'*{prior}'] * 9)}]\n"
            for prior, name in zip("abcdefgh", "bcdefghi")
        )
        files = self.raw(
            f"2024-01-01: x\nr: &r [*r]\na: &a [{', '.join(['x'] * 9)}]\n{nested}"
            "runs:\n  steps:\n    - name: *i\n      shell: bash\n      run: echo $x\n"
        )
        with (
            mock.patch.dict(sys.modules, {"yaml": None}),
            mock.patch.object(repo_gate, "shellcheck_body", return_value=[]) as body,
        ):
            self.assertEqual([], self.shell_hits(files))
        self.assertEqual("echo $x", body.call_args.args[2])

    @NEEDS_UVX
    def test_uvx_reports_a_non_utf8_file_in_one_line(self) -> None:
        files = self.raw("")
        (self.tmp / files[0]).write_bytes(b"name: \xff\n")
        with mock.patch.dict(sys.modules, {"yaml": None}):
            hits = self.shell_hits(files)
        self.assertEqual(1, len(hits))
        self.assertIn("could not read the action: unreadable: UnicodeDecodeError", hits[0])
        self.assertNotIn("\n", hits[0])

    @NEEDS_SCHEMA
    def test_a_valid_action_passes_the_schema(self) -> None:
        files = self.action("    - shell: bash\n      run: echo ok\n")
        self.assertEqual([], repo_gate.check_composite_schema(self.tmp, files))

    @NEEDS_SCHEMA
    def test_a_schema_violation_fails(self) -> None:
        files = self.action("    - shell: bash\n      run: echo ok\n      bogus-key: 1\n")
        hits = repo_gate.check_composite_schema(self.tmp, files)
        self.assertTrue(any(h.startswith("schema:") for h in hits))


class TestCarriedTrees(TreeCase):
    """A constructed hub beside the gate and a constructed copy, so each case proves one difference."""

    def setUp(self) -> None:
        super().setUp()
        self.hub = self.tmp / "hub"
        self.repo = self.tmp / "repo"
        self.manifest([self.tree()])
        self.write(self.hub / "lib/sh/secrets.sh", "hub\n")
        (self.hub / "scripts").mkdir()
        shutil.copy(REPO / "scripts" / "carry.py", self.hub / "scripts" / "carry.py")
        self.enterContext(mock.patch.object(repo_gate, "gate_hub_root", return_value=self.hub))

    @staticmethod
    def tree(include: list[str] | None = None, prune: bool = True) -> dict[str, object]:
        return {
            "source": "lib/sh",
            "target": "lib/fleet/sh",
            "include": include or ["**/*"],
            "prune": prune,
        }

    def manifest(self, trees: list[dict[str, object]]) -> None:
        self.write(self.hub / "spec/files.json", json.dumps({"trees": trees}))

    def write(self, path: Path, content: str) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path.relative_to(self.repo).as_posix() if path.is_relative_to(self.repo) else ""

    def run_check(self, files: list[str], actions: bool = False) -> tuple[list[str], str]:
        with mock.patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()) as out:
            if actions:
                os.environ["GITHUB_ACTIONS"] = "true"
            else:
                os.environ.pop("GITHUB_ACTIONS", None)
            hits = repo_gate.check_carried_trees(self.repo, files)
        return hits, out.getvalue()

    def test_an_identical_copy_raises_no_difference(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        self.assertEqual(self.run_check(files), ([], ""))
        self.assertEqual(
            repo_gate.NOTES, ["compared 1 carried tree(s) against the hub tree beside this gate."]
        )

    def test_a_changed_byte_is_a_note_and_never_a_finding(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "edited\n")]
        hits, _ = self.run_check(files)
        self.assertEqual(hits, [])
        self.assertIn(
            "lib/fleet/sh differs from the hub's lib/sh: 1 changed, 0 missing, 0 extra, "
            "first secrets.sh.",
            repo_gate.NOTES[0],
        )

    def test_a_missing_and_an_extra_file_are_counted(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/local.sh", "mine\n")]
        self.run_check(files)
        self.assertIn("0 changed, 1 missing, 1 extra, first secrets.sh.", repo_gate.NOTES[0])

    def test_a_tree_that_does_not_prune_leaves_a_repository_file_alone(self) -> None:
        self.manifest([self.tree(prune=False)])
        files = [
            self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n"),
            self.write(self.repo / "lib/fleet/sh/local.sh", "mine\n"),
        ]
        self.run_check(files)
        self.assertEqual(
            repo_gate.NOTES, ["compared 1 carried tree(s) against the hub tree beside this gate."]
        )

    def test_only_files_a_tree_that_does_not_prune_owns_make_it_carried(self) -> None:
        self.manifest([self.tree(include=["fleet_*.sh"], prune=False)])
        self.write(self.hub / "lib/sh/fleet_secrets.sh", "hub\n")
        self.run_check([self.write(self.repo / "lib/fleet/sh/own.sh", "mine\n")])
        self.assertEqual(
            repo_gate.NOTES, ["compared 0 carried tree(s) against the hub tree beside this gate."]
        )

    def test_an_untracked_file_is_not_a_difference(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        self.write(self.repo / "lib/fleet/sh/scratch.sh", "untracked\n")
        self.run_check(files)
        self.assertEqual(
            repo_gate.NOTES, ["compared 1 carried tree(s) against the hub tree beside this gate."]
        )

    @requires_symlink
    def test_a_link_the_tree_does_not_own_is_refused_as_well(self) -> None:
        self.manifest([self.tree(include=["*.sh"], prune=False)])
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        (self.repo / "lib/fleet/sh/notes.txt").symlink_to(self.hub / "lib/sh/secrets.sh")
        _, printed = self.run_check([*files, "lib/fleet/sh/notes.txt"], actions=True)
        self.assertEqual(
            printed,
            "::warning title=carried-trees::lib/fleet/sh holds a link, which a carry refuses\n",
        )
        self.assertTrue(
            repo_gate.NOTES[0].startswith("lib/fleet/sh could not be compared, since notes.txt")
        )

    @requires_symlink
    def test_a_link_in_the_copy_is_refused_as_a_carry_refuses_it(self) -> None:
        for prune in (True, False):
            with self.subTest(prune=prune):
                repo_gate.NOTES.clear()
                self.manifest([self.tree(prune=prune)])
                (self.repo / "lib/fleet/sh").mkdir(parents=True, exist_ok=True)
                link = self.repo / "lib/fleet/sh/secrets.sh"
                link.unlink(missing_ok=True)
                link.symlink_to(self.hub / "lib/sh/secrets.sh")
                self.assertEqual(self.run_check(["lib/fleet/sh/secrets.sh"]), ([], ""))
                self.assertEqual(
                    repo_gate.NOTES,
                    [
                        (
                            "lib/fleet/sh could not be compared, since secrets.sh is a link, "
                            "which a carry refuses."
                        ),
                        "compared 0 carried tree(s) against the hub tree beside this gate.",
                    ],
                )

    def test_a_tracked_file_deleted_from_the_working_tree_is_missing(self) -> None:
        (self.repo / "lib/fleet/sh").mkdir(parents=True)
        self.run_check(["lib/fleet/sh/secrets.sh"])
        self.assertIn("0 changed, 1 missing, 0 extra, first secrets.sh.", repo_gate.NOTES[0])

    def test_a_target_tracked_as_a_link_is_named_rather_than_skipped(self) -> None:
        warning = (
            "::warning title=carried-trees::lib/fleet/sh sits at or below a tracked link or file, "
            "which a carry refuses\n"
        )
        for tracked in ("lib/fleet/sh", "lib/fleet"):
            with self.subTest(tracked=tracked):
                repo_gate.NOTES.clear()
                self.assertEqual(self.run_check([tracked], actions=True), ([], warning))
                self.assertEqual(
                    repo_gate.NOTES[0],
                    f"lib/fleet/sh was not compared, since {tracked} is tracked as a link or a file.",
                )

    def test_a_top_level_target_tracked_as_a_link_still_warns(self) -> None:
        self.manifest([{**self.tree(), "target": "tools"}])
        printed = "::warning title=carried-trees::tools sits at or below a tracked link or file, which a carry refuses\n"
        self.assertEqual(self.run_check(["tools"], actions=True), ([], printed))

    def test_a_generic_top_level_path_tracked_as_a_file_is_passed_over(self) -> None:
        self.assertEqual(self.run_check(["lib"], actions=True), ([], ""))
        self.assertEqual(
            repo_gate.NOTES, ["compared 0 carried tree(s) against the hub tree beside this gate."]
        )

    def test_a_tree_the_repository_does_not_carry_is_not_compared(self) -> None:
        self.run_check([self.write(self.repo / "README.md", "")])
        self.assertEqual(
            repo_gate.NOTES, ["compared 0 carried tree(s) against the hub tree beside this gate."]
        )

    def narrowed(self, prune: bool) -> None:
        self.manifest([self.tree(include=["*.sh"], prune=prune)])
        self.write(self.hub / "lib/sh/README.txt", "hub only\n")
        files = [
            self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n"),
            self.write(self.repo / "lib/fleet/sh/notes.txt", "repository only\n"),
        ]
        self.run_check(files)

    def test_a_narrowed_include_narrows_the_hub_side_only_of_a_pruned_tree(self) -> None:
        self.narrowed(prune=True)
        self.assertIn("0 changed, 0 missing, 1 extra, first notes.txt.", repo_gate.NOTES[0])

    def test_a_narrowed_include_narrows_both_sides_of_a_tree_that_does_not_prune(self) -> None:
        self.narrowed(prune=False)
        self.assertEqual(
            repo_gate.NOTES, ["compared 1 carried tree(s) against the hub tree beside this gate."]
        )

    @requires_symlink
    def test_a_tree_that_cannot_be_compared_is_a_note_and_never_a_finding(self) -> None:
        (self.hub / "lib/sh/link").symlink_to(self.hub / "lib/sh/secrets.sh")
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        self.assertEqual(self.run_check(files), ([], ""))
        self.assertTrue(repo_gate.NOTES[0].startswith("lib/fleet/sh could not be compared: "))
        self.assertEqual(
            repo_gate.NOTES[1], "compared 0 carried tree(s) against the hub tree beside this gate."
        )

    def test_a_carry_that_will_not_load_is_a_note_and_never_a_finding(self) -> None:
        (self.hub / "scripts/carry.py").write_text("def broken(:\n", encoding="utf-8")
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        self.assertEqual(self.run_check(files), ([], ""))
        self.assertTrue(
            repo_gate.NOTES[0].startswith("the hub's scripts/carry.py could not be loaded")
        )

    @requires_python_3_12
    def test_the_hub_carry_runs_under_the_runners_python_3_12(self) -> None:
        """A CI runner's system python3 is 3.12, and hub CI otherwise loads carry.py under 3.13 alone."""
        repo = self.tmp / "scanned"
        self.write(repo / "lib/fleet/sh/secrets.sh", "stale\n")
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=60)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, timeout=60)
        gate = REPO / ".github/actions/repo-gate/repo_gate.py"
        result = subprocess.run(
            [
                "uv",
                "run",
                "--no-project",
                "--no-python-downloads",
                "--python",
                "3.12",
                "python",
                "-I",
                str(gate),
                "--root",
                str(repo),
                "--check",
                "carried-trees",
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("lib/fleet/sh differs from the hub's lib/sh: 1 changed", result.stdout)

    def test_a_carry_missing_a_function_the_gate_calls_is_a_note(self) -> None:
        carry_file = self.hub / "scripts/carry.py"
        text = carry_file.read_text(encoding="utf-8")
        carry_file.write_text(
            text.replace("def compare_declaration(", "def renamed("), encoding="utf-8"
        )
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "hub\n")]
        self.assertEqual(self.run_check(files), ([], ""))
        self.assertTrue(repo_gate.NOTES[0].startswith("lib/fleet/sh could not be compared: "))

    def test_an_unreadable_manifest_is_a_note_and_never_a_finding(self) -> None:
        self.write(self.hub / "spec/files.json", "{")
        self.assertEqual(self.run_check([]), ([], ""))
        self.assertTrue(repo_gate.NOTES[0].startswith("no carried tree was compared: "))

    def test_actions_shows_the_difference_on_the_pull_request(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "edited\n")]
        _, printed = self.run_check(files, actions=True)
        self.assertEqual(
            printed, "::warning title=carried-trees::lib/fleet/sh differs from the hub's lib/sh\n"
        )

    def test_the_annotation_carries_no_name_from_the_scanned_repository(self) -> None:
        # Named in the tracked list alone, since a Windows file name cannot hold `:`.
        # The hub's own file then reads as missing.
        files = ["lib/fleet/sh/x%0A::error::forged"]
        _, printed = self.run_check(files, actions=True)
        self.assertEqual(printed.count("\n"), 1)
        self.assertNotIn("forged", printed)

    def test_outside_actions_nothing_is_printed(self) -> None:
        files = [self.write(self.repo / "lib/fleet/sh/secrets.sh", "edited\n")]
        self.assertEqual(self.run_check(files)[1], "")

    def test_a_hub_on_another_branch_is_not_read_as_a_stale_copy(self) -> None:
        files = ["spec/files.json", self.write(self.repo / "lib/fleet/sh/secrets.sh", "edited\n")]
        self.assertEqual(self.run_check(files), ([], ""))
        self.assertEqual(
            repo_gate.NOTES,
            ["the scanned repository is a hub, whose trees are sources rather than copies."],
        )


class TestGateHubRoot(TreeCase):
    def place(self, relative: str) -> str:
        path = self.tmp / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        return str(path)

    def test_the_gate_in_its_hub_tree_finds_the_hub(self) -> None:
        self.place("spec/files.json")
        gate = self.place(".github/actions/repo-gate/repo_gate.py")
        with mock.patch.object(repo_gate, "__file__", gate):
            self.assertEqual(repo_gate.gate_hub_root(), self.tmp.resolve())

    def test_a_lifted_gate_finds_none(self) -> None:
        self.place("spec/files.json")
        gate = self.place("fetched/repo_gate.py")
        with mock.patch.object(repo_gate, "__file__", gate):
            self.assertIsNone(repo_gate.gate_hub_root())

    def test_the_layout_without_a_manifest_finds_none(self) -> None:
        gate = self.place(".github/actions/repo-gate/repo_gate.py")
        with mock.patch.object(repo_gate, "__file__", gate):
            self.assertIsNone(repo_gate.gate_hub_root())

    def test_a_lifted_gate_reports_that_it_compared_nothing(self) -> None:
        with mock.patch.object(repo_gate, "gate_hub_root", return_value=None):
            self.assertEqual(repo_gate.check_carried_trees(self.tmp, []), [])
        self.assertIn("no hub tree is beside this gate", repo_gate.NOTES[0])


class TestExcludeGlobs(unittest.TestCase):
    """A caller vendoring a subtree it does not author needs `tracked()` narrowed, not re-derived.

    Own git repo rather than REPO. So a case proves the exclude reaches a real subtree it built
    rather than one this repo happens to carry today.
    """

    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git absent, so ls-files cannot be asked")
        repo_gate.NOTES.clear()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "-C", str(self.tmp), "init", "-q", "."], check=True)
        for rel in ("kept.py", "vendor/upstream.py", "vendor/nested/deep.py"):
            p = self.tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("pass\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.tmp), "add", "-A"], check=True, capture_output=True)

    def test_a_pathspec_pattern_drops_the_matching_subtree(self) -> None:
        self.assertEqual(
            ["kept.py", "vendor/nested/deep.py", "vendor/upstream.py"],
            sorted(repo_gate.tracked(self.tmp)),
        )
        self.assertEqual(["kept.py"], repo_gate.tracked(self.tmp, ["vendor/**"]))

    def test_no_exclude_scans_exactly_as_before(self) -> None:
        """`exclude=[]` and `exclude=None` are both the CLI's own no-flag default."""
        baseline = repo_gate.tracked(self.tmp)
        self.assertEqual(baseline, repo_gate.tracked(self.tmp, []))
        self.assertEqual(baseline, repo_gate.tracked(self.tmp, None))

    def test_every_pattern_given_is_applied(self) -> None:
        self.assertEqual([], repo_gate.tracked(self.tmp, ["kept.py", "vendor/**"]))

    def test_the_cli_wires_the_exclude_flag_through_to_tracked(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = repo_gate.main(
                ["--root", str(self.tmp), "--check", "sha-pin", "--exclude", "vendor/**"]
            )
        self.assertEqual(0, code)
        self.assertIn(
            "note: 1 exclude pattern(s) narrowed the tracked-file scan by 2 file(s): vendor/**",
            out.getvalue(),
        )

    def test_the_narrowing_note_is_silent_when_no_exclude_was_given(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            repo_gate.main(["--root", str(self.tmp), "--check", "sha-pin"])
        self.assertNotIn("narrowed the tracked-file scan", out.getvalue())

    def test_a_pattern_matching_nothing_is_not_reported_as_narrowing(self) -> None:
        """A caller's own typo drops zero files, and a false 'narrowed' note would hide that."""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            repo_gate.main(
                ["--root", str(self.tmp), "--check", "sha-pin", "--exclude", "no/such/path/**"]
            )
        printed = out.getvalue()
        self.assertIn("matched no tracked file, so nothing was narrowed", printed)
        self.assertNotIn("narrowed the tracked-file scan by", printed)

    def test_a_failed_ls_files_call_prints_gits_own_error(self) -> None:
        """A command failure and a valid empty result both return `[]`; only this prints why."""
        proc = subprocess.CompletedProcess([], 128, "", "fatal: Invalid pathspec magic 'bogus'\n")
        with (
            mock.patch.object(repo_gate.subprocess, "run", return_value=proc),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            files = repo_gate.tracked(self.tmp, ["bogus/**"])
        self.assertEqual([], files)
        self.assertIn("git ls-files failed", err.getvalue())
        self.assertIn("Invalid pathspec magic", err.getvalue())

    def test_a_failed_call_is_never_trusted_even_with_nonempty_stdout(self) -> None:
        """A partial listing read as a complete one is a scan that missed files silently."""
        proc = subprocess.CompletedProcess([], 128, "kept.py\n", "fatal: something went wrong\n")
        with (
            mock.patch.object(repo_gate.subprocess, "run", return_value=proc),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            files = repo_gate.tracked(self.tmp, ["vendor/**"])
        self.assertEqual([], files)

    def test_a_failure_with_no_stderr_still_prints_a_reason(self) -> None:
        """Empty stderr on a nonzero exit must not read as a silent, unexplained empty scan."""
        proc = subprocess.CompletedProcess([], 1, "", "")
        with (
            mock.patch.object(repo_gate.subprocess, "run", return_value=proc),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            files = repo_gate.tracked(self.tmp, ["vendor/**"])
        self.assertEqual([], files)
        self.assertIn("git ls-files failed", err.getvalue())
        self.assertIn("exit 1", err.getvalue())


class TestHarness(unittest.TestCase):
    def test_this_module_collects_a_plausible_number_of_cases(self) -> None:
        loaded = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        self.assertGreaterEqual(loaded.countTestCases(), 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
