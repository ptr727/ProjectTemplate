#!/usr/bin/env python3
"""Exercise skills_install.py's materialization and staleness reporting, without touching the
real `claude` CLI state or the real ~/.agents directory.

Run as `python3 tests/test_skills_install.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401
from host_capability import requires_symlink, requires_unprivileged_root
from test_tooling_encoding import spawning_calls

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-setup" / "agent-safety"))
import global_rules
import run_deadline
import skills_install


class AgentsHomeCase(unittest.TestCase):
    def test_a_tilde_override_expands_to_the_real_home_directory(self) -> None:
        """AGENTS_HOME=~/tmp is a real thing a caller would type. A bare Path() treats "~" as a
        literal directory name rather than the shell-expanded home it looks like."""
        with mock.patch.dict("os.environ", {"AGENTS_HOME": "~/agents-test"}):
            home = skills_install.agents_home()
        self.assertNotIn("~", str(home))
        self.assertEqual(home, Path.home() / "agents-test")


class SourceRefCase(unittest.TestCase):
    """source_ref()'s dirty check must watch every path this installer actually reads from,
    not only .agents/skills/. Otherwise a modified marketplace.json/generated plugin would report
    dirty=False over bytes that were never installed. It names its untracked mode too, since
    copytree installs an untracked skill that status.showUntrackedFiles=no would hide."""

    def test_git_status_is_scoped_to_both_watched_paths(self) -> None:
        calls = []

        def fake_run(args: list[str], **kwargs: object) -> mock.Mock:
            calls.append(args)
            result = mock.Mock()
            result.returncode = 0
            result.stdout = "deadbeef\n" if "rev-parse" in args else ""
            return result

        with mock.patch("skills_install.run_with_deadline", side_effect=fake_run):
            skills_install.source_ref()

        status_call = next(c for c in calls if "status" in c)
        self.assertIn(
            str(skills_install.SKILLS_SRC.relative_to(skills_install.ROOT).as_posix()), status_call
        )
        self.assertIn(
            str(skills_install.CLAUDE_PLUGIN_DIR.relative_to(skills_install.ROOT).as_posix()),
            status_call,
        )
        self.assertIn("--untracked-files=all", status_call)
        self.assertLess(status_call.index("--untracked-files=all"), status_call.index("--"))

    def test_a_handed_in_commit_stands_in_where_git_cannot_answer(self) -> None:
        """A bootstrap runs the installer from a tarball tree with no .git, and hands in the commit
        it resolved before downloading. So the stamp stays checkable rather than permanently stale."""

        def no_git(args: list[str], **kwargs: object) -> mock.Mock:
            result = mock.Mock()
            result.returncode = 128
            result.stdout = ""
            return result

        with mock.patch("skills_install.run_with_deadline", side_effect=no_git):
            with mock.patch.dict("os.environ", {"SKILLS_SOURCE_COMMIT": "cafe1234"}):
                self.assertEqual(
                    skills_install.source_ref(),
                    {"vcs": "archive", "commit": "cafe1234", "dirty": False},
                )
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual(skills_install.source_ref(), {"vcs": "none"})

    def test_a_bootstrap_tree_is_never_asked_of_git(self) -> None:
        """A kept tree inside a home directory kept in git would otherwise stamp that repository's
        commit. It would also read dirty for every path it does not track."""
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        (tree / skills_install.BOOTSTRAP_COMMIT_MARKER).write_text("cafe1234\n", encoding="utf-8")
        with (
            mock.patch("skills_install.ROOT", tree),
            mock.patch("skills_install.git_in", side_effect=AssertionError("git was asked")),
            mock.patch.dict("os.environ", {}, clear=True),
        ):
            self.assertEqual(
                skills_install.source_ref(),
                {"vcs": "archive", "commit": "cafe1234", "dirty": False},
            )

    def test_a_bootstrap_tree_with_no_commit_is_an_archive_judged_by_nothing(self) -> None:
        """A loader whose resolve failed writes no commit, and the tree is still no checkout.
        So the intended revision must not be read from whatever repository encloses it."""
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        with (
            mock.patch("skills_install.ROOT", tree),
            mock.patch("skills_install.git_in", side_effect=AssertionError("git was asked")),
            mock.patch.dict("os.environ", {}, clear=True),
        ):
            self.assertEqual(
                skills_install.source_ref(), {"vcs": "archive", "commit": None, "dirty": False}
            )
            self.assertIsNone(skills_install.intended_commit()[0])

    def test_a_commit_read_from_the_marker_is_labelled_by_the_marker(self) -> None:
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        (tree / skills_install.BOOTSTRAP_COMMIT_MARKER).write_text("cafe1234\n", encoding="utf-8")
        with (
            mock.patch("skills_install.ROOT", tree),
            mock.patch.dict("os.environ", {}, clear=True),
        ):
            self.assertEqual(
                skills_install.intended_commit(),
                ("cafe1234", skills_install.BOOTSTRAP_COMMIT_MARKER),
            )

    def test_a_git_answer_outranks_a_handed_in_commit(self) -> None:
        """In a real checkout the environment variable is stray state, and the checkout is the truth."""

        def fake_run(args: list[str], **kwargs: object) -> mock.Mock:
            result = mock.Mock()
            result.returncode = 0
            result.stdout = "deadbeef\n" if "rev-parse" in args else ""
            return result

        with (
            mock.patch("skills_install.run_with_deadline", side_effect=fake_run),
            mock.patch.dict("os.environ", {"SKILLS_SOURCE_COMMIT": "cafe1234"}),
        ):
            self.assertEqual(skills_install.source_ref()["commit"], "deadbeef")


class MaterializeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.tmp / "src"
        self.addCleanup(self._restore, skills_install.SKILLS_SRC)
        skills_install.SKILLS_SRC = self.src

    def _restore(self, src: Path) -> None:
        skills_install.SKILLS_SRC = src

    def test_materializing_with_no_source_creates_an_empty_target(self) -> None:
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.iterdir()), [])

    def test_materializing_when_the_target_parent_does_not_exist_yet(self) -> None:
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("x", encoding="utf-8")
        target = self.tmp / "not-yet-created" / "skills"
        skills_install.materialize_global_skills(target)
        self.assertEqual((target / "foo" / "SKILL.md").read_text(encoding="utf-8"), "x")

    def test_materializing_over_a_stray_file_at_the_target_path(self) -> None:
        target = self.tmp / "target"
        target.write_text("not a directory", encoding="utf-8")
        skills_install.materialize_global_skills(target)
        self.assertTrue(target.is_dir())

    def test_materializing_copies_the_source_tree(self) -> None:
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("x", encoding="utf-8")
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        self.assertEqual((target / "foo" / "SKILL.md").read_text(encoding="utf-8"), "x")

    def test_re_materializing_replaces_stale_content(self) -> None:
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("v1", encoding="utf-8")
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        (self.src / "foo" / "SKILL.md").write_text("v2", encoding="utf-8")
        skills_install.materialize_global_skills(target)
        self.assertEqual((target / "foo" / "SKILL.md").read_text(encoding="utf-8"), "v2")

    def test_a_skill_from_another_source_already_in_target_is_left_alone(self) -> None:
        """~/.agents/skills/ is a shared convention, not this fleet's own directory. Installing
        this fleet's skills must never delete a skill some other tool or fleet put there."""
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("fleet content", encoding="utf-8")
        target = self.tmp / "target"
        target.mkdir(parents=True)
        (target / "someone-elses-skill").mkdir()
        (target / "someone-elses-skill" / "SKILL.md").write_text("not ours", encoding="utf-8")

        skills_install.materialize_global_skills(target)

        self.assertEqual((target / "foo" / "SKILL.md").read_text(encoding="utf-8"), "fleet content")
        self.assertEqual(
            (target / "someone-elses-skill" / "SKILL.md").read_text(encoding="utf-8"), "not ours"
        )

    def test_a_retired_fleet_skill_is_removed_on_the_next_install(self) -> None:
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("x", encoding="utf-8")
        (self.src / "bar").mkdir(parents=True)
        (self.src / "bar" / "SKILL.md").write_text("x", encoding="utf-8")
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        self.assertTrue((target / "bar").is_dir())

        shutil.rmtree(self.src / "bar")
        skills_install.materialize_global_skills(target)

        self.assertFalse((target / "bar").exists())
        self.assertTrue((target / "foo").is_dir())

    @requires_symlink
    def test_a_symlinked_directory_in_the_cleanup_scan_is_skipped_not_crashed_on(self) -> None:
        """is_dir() alone follows a symlink, and shutil.rmtree() refuses a top-level symlink
        with an uncaught OSError. A stray symlink under the shared target must be skipped rather
        than blow up the install. That holds even for one whose real target happens to carry the
        marker."""
        real = self.tmp / "elsewhere"
        real.mkdir()
        (real / skills_install.INSTALLED_MARKER).write_text("", encoding="utf-8")
        target = self.tmp / "target"
        target.mkdir(parents=True)
        (target / "retired-name").symlink_to(real)
        self.src.mkdir(parents=True)

        skills_install.materialize_global_skills(target)  # must not raise

        self.assertTrue((target / "retired-name").is_symlink())
        self.assertTrue((real / skills_install.INSTALLED_MARKER).is_file())

    def test_a_same_named_third_party_skill_is_never_removed_as_if_retired(self) -> None:
        """The marker, not the name, decides what this installer may remove. A third-party
        skill happening to share a name with something the fleet once published must survive.
        That holds even though a name-only check would read it as "our old content, now gone"."""
        target = self.tmp / "target"
        target.mkdir(parents=True)
        (target / "bar").mkdir()
        (target / "bar" / "SKILL.md").write_text("not ours, no marker", encoding="utf-8")
        self.src.mkdir(parents=True)

        skills_install.materialize_global_skills(target)

        self.assertEqual(
            (target / "bar" / "SKILL.md").read_text(encoding="utf-8"), "not ours, no marker"
        )

    def test_an_installed_skill_carries_the_marker(self) -> None:
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("x", encoding="utf-8")
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        self.assertTrue((target / "foo" / skills_install.INSTALLED_MARKER).is_file())

    def test_a_directory_without_skill_md_is_not_copied_as_a_skill(self) -> None:
        """Matches build_dist.skill_names()'s own definition of a skill, so a stray cache or
        scratch directory under .agents/skills/ is never treated as one here either."""
        (self.src / "not-a-skill").mkdir(parents=True)
        (self.src / "not-a-skill" / "notes.txt").write_text("wip", encoding="utf-8")
        target = self.tmp / "target"
        skills_install.materialize_global_skills(target)
        self.assertFalse((target / "not-a-skill").exists())

    @requires_symlink
    def test_a_symlink_in_a_skill_directory_is_rejected(self) -> None:
        """shutil.copytree() follows a symlink by default, which would silently pull content
        from outside .agents/skills/ into the shared, machine-wide skills directory."""
        (self.src / "foo").mkdir(parents=True)
        (self.src / "foo" / "SKILL.md").write_text("x", encoding="utf-8")
        (self.src / "foo" / "escape").symlink_to(self.tmp)
        target = self.tmp / "target"
        with self.assertRaises(ValueError):
            skills_install.materialize_global_skills(target)


class ReportCase(unittest.TestCase):
    """--report answers the snapshot copy and the live checkout separately.
    It exits on the snapshot's verdict alone, since the live channel following its checkout is the design."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stamp = self.tmp / "stamp.json"
        self.addCleanup(mock.patch.stopall)
        self.live = mock.patch(
            "skills_install.live_channel",
            return_value={"registered": True, "branch": "develop", "commit": "dev", "dirty": True},
        ).start()

    def write_stamp(self, source: object) -> None:
        self.stamp.write_text(
            json.dumps({"stampVersion": skills_install.STAMP_VERSION, "source": source}),
            encoding="utf-8",
        )

    def run_report(
        self,
        intended: tuple[str | None, str | None] = ("abc", "refs/remotes/origin/main"),
        intended_rev: str | None = None,
    ) -> tuple[int, str]:
        self.resolver = mock.patch("skills_install.intended_commit", return_value=intended).start()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exit_code = skills_install.report(self.stamp, intended_rev)
        return exit_code, out.getvalue()

    def test_no_stamp_reports_not_installed_and_still_answers_the_live_channel(self) -> None:
        """The live channel needs no stamp, and a machine with none is exactly where knowing what
        Claude Code loads matters."""
        exit_code, out = self.run_report()
        self.assertEqual(exit_code, 1)
        body: dict[str, Any] = json.loads(out)
        self.assertIn("no stamp found", body["snapshot"]["reason"])
        self.assertEqual(body["live"]["branch"], "develop")

    def test_a_copy_from_the_intended_revision_is_current_whatever_the_checkout_serves(
        self,
    ) -> None:
        """merge-and-release step 7 installs from main and step 8 returns the
        clone to develop. The copy is exactly right and the live channel serves develop, dirty
        even, and neither of those is the snapshot's fault."""
        self.write_stamp({"commit": "abc", "dirty": False})
        exit_code, out = self.run_report()
        self.assertEqual(exit_code, 0)
        body: dict[str, Any] = json.loads(out)
        self.assertTrue(body["snapshot"]["current"])
        self.assertEqual(body["snapshot"]["installedFrom"], "abc")
        self.assertEqual(body["snapshot"]["intendedRef"], "refs/remotes/origin/main")
        self.assertEqual(body["live"]["branch"], "develop")

    def test_a_copy_from_another_revision_is_not_current(self) -> None:
        self.write_stamp({"commit": "old", "dirty": False})
        exit_code, out = self.run_report()
        self.assertEqual(exit_code, 1)
        snapshot: dict[str, Any] = json.loads(out)["snapshot"]
        self.assertFalse(snapshot["current"])
        self.assertIn("does not record the intended revision", snapshot["reason"])

    def test_an_explicit_intended_revision_is_passed_through(self) -> None:
        self.write_stamp({"commit": "abc", "dirty": False})
        intended = mock.patch("skills_install.intended_commit", return_value=("abc", "v1")).start()
        with contextlib.redirect_stdout(io.StringIO()):
            skills_install.report(self.stamp, "v1")
        intended.assert_called_once_with("v1")

    def test_an_unresolvable_intended_revision_is_not_current_and_names_what_was_asked(
        self,
    ) -> None:
        self.write_stamp({"commit": "abc", "dirty": False})
        exit_code, out = self.run_report(intended=(None, None), intended_rev="nope")
        self.assertEqual(exit_code, 1)
        snapshot: dict[str, Any] = json.loads(out)["snapshot"]
        self.assertIsNone(snapshot["intended"])
        self.assertEqual(snapshot["intendedRef"], "nope")

    def test_no_intended_revision_at_all_is_not_current_rather_than_a_falsy_none(self) -> None:
        """A tarball tree has no main to resolve. A missing commit on both sides must not
        compare equal, None == None, and pass as current."""
        self.write_stamp({"commit": None})
        exit_code, out = self.run_report(intended=(None, None))
        self.assertEqual(exit_code, 1)
        self.assertIn("cannot be judged", json.loads(out)["snapshot"]["reason"])

    def test_a_copy_installed_from_a_dirty_checkout_is_never_current(self) -> None:
        """The stamp records dirty=True from install time, when the copied bytes matched no
        commit. The intended revision being that commit cannot make those bytes verifiable."""
        self.write_stamp({"commit": "abc", "dirty": True})
        exit_code, out = self.run_report()
        self.assertEqual(exit_code, 1)
        self.assertIn("records a dirty checkout", json.loads(out)["snapshot"]["reason"])

    def test_unreadable_stamp_reports_not_current_instead_of_crashing(self) -> None:
        self.stamp.write_text("not valid json {{{", encoding="utf-8")
        exit_code, _ = self.run_report()
        self.assertEqual(exit_code, 1)

    def test_a_valid_json_non_dict_stamp_reports_not_current_instead_of_crashing(self) -> None:
        self.stamp.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
        exit_code, _ = self.run_report()
        self.assertEqual(exit_code, 1)

    def test_a_dict_stamp_with_a_non_dict_source_reports_not_current_instead_of_crashing(
        self,
    ) -> None:
        self.write_stamp("oops")
        exit_code, _ = self.run_report()
        self.assertEqual(exit_code, 1)

    def test_every_cannot_read_path_emits_the_judged_snapshot_shape(self) -> None:
        """A parser reads one shape. So a missing, unreadable, or unrecognized stamp carries every
        key a judged snapshot does, null where the stamp would have said, and resolves intended."""
        keys = {"installedFrom", "installedDirty", "intended", "intendedRef", "current", "reason"}
        self.write_stamp({"commit": "abc"})
        judged: dict[str, Any] = json.loads(self.run_report()[1])["snapshot"]
        self.assertTrue(keys >= set(judged))
        cases: dict[str, Callable[[], object]] = {
            "missing": lambda: self.stamp.unlink(missing_ok=True),
            "unreadable": lambda: self.stamp.write_text("{{{", encoding="utf-8"),
            "unrecognized": lambda: self.stamp.write_text(
                json.dumps({"stampVersion": skills_install.STAMP_VERSION + 1}), encoding="utf-8"
            ),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                arrange()
                exit_code, out = self.run_report(intended_rev="v1")
                snapshot: dict[str, Any] = json.loads(out)["snapshot"]
                self.resolver.assert_called_once_with("v1")
                self.assertEqual(exit_code, 1)
                self.assertEqual(set(snapshot), keys)
                self.assertIsNone(snapshot["installedFrom"])
                self.assertIsNone(snapshot["installedDirty"])
                self.assertFalse(snapshot["current"])
                self.assertEqual(snapshot["intended"], "abc")
                self.assertEqual(snapshot["intendedRef"], "refs/remotes/origin/main")

    def test_an_unrecognized_stamp_version_reports_not_current(self) -> None:
        """A future format bump must not have an old-shaped stamp read as current."""
        self.stamp.write_text(
            json.dumps(
                {"stampVersion": skills_install.STAMP_VERSION + 1, "source": {"commit": "abc"}}
            ),
            encoding="utf-8",
        )
        exit_code, _ = self.run_report()
        self.assertEqual(exit_code, 1)


class GitInCase(unittest.TestCase):
    def test_a_stalled_git_reads_as_a_failure_rather_than_hanging(self) -> None:
        with mock.patch(
            "skills_install.run_with_deadline",
            side_effect=subprocess.TimeoutExpired(cmd="git", timeout=1),
        ):
            self.assertIsNone(skills_install.git_in(Path("."), "status"))

    def test_output_that_does_not_decode_is_raised_rather_than_read_as_no_answer(self) -> None:
        undecodable = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        with (
            mock.patch("skills_install.run_with_deadline", side_effect=undecodable),
            self.assertRaises(UnicodeDecodeError),
        ):
            skills_install.git_in(Path("."), "status", "--porcelain")


CHILD_ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}


def stalled_tree(pid_file: Path) -> list[str]:
    """A child that starts a pipe-holding grandchild, which writes its pid to `pid_file`.

    The child launches it with `close_fds=False`, since a default Windows launch inherits no handle.
    """
    grandchild = (
        "import os, pathlib, sys, time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
    )
    child = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}, sys.argv[1]], close_fds=False); "
        "time.sleep(30)"
    )
    return [sys.executable, "-c", child, str(pid_file)]


def reap_grandchild(pid_file: Path) -> None:
    """A POSIX grandchild outlives the kill by design, so a test ends it."""
    if os.name != "nt" and pid_file.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


class RunWithDeadlineCase(unittest.TestCase):
    """The deadline holds with a grandchild holding the pipes, which `subprocess.run` waits out on
    Windows. A real process tree is the only way to show that, since a mock holds no pipe.

    The child launches with `close_fds=False` because a default Windows launch inherits no handle.
    Only an inheriting grandchild holds the pipes, as a shim's child does. The real grace period
    stays, since it also bounds `taskkill`, and the sleep outlasts every budget."""

    def setUp(self) -> None:
        self.pid_file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pid"
        self.addCleanup(reap_grandchild, self.pid_file)

    def time_stalled(self, run: Callable[[list[str]], object]) -> float:
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            run(stalled_tree(self.pid_file))
        elapsed = time.monotonic() - started
        self.assertTrue(self.pid_file.exists(), "the grandchild did not start before the deadline")
        return elapsed

    def test_a_grandchild_holding_both_pipes_does_not_outlast_the_deadline(self) -> None:
        elapsed = self.time_stalled(
            lambda argv: run_deadline.run_with_deadline(argv, 3, encoding="utf-8")
        )
        self.assertLess(elapsed, 25)

    def test_the_report_run_holds_its_deadline(self) -> None:
        with mock.patch("skills_install.SUBPROCESS_TIMEOUT", 3):
            self.assertLess(self.time_stalled(skills_install.report_run), 25)

    @unittest.skipUnless(os.name == "nt", "only Windows kills the tree")
    def test_windows_kills_the_grandchild_too(self) -> None:
        self.time_stalled(lambda argv: run_deadline.run_with_deadline(argv, 3))
        pid = int(self.pid_file.read_text())
        listing = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            check=True,
        )
        self.assertNotIn(f'"{pid}"'.encode(), listing.stdout)

    def test_a_finished_child_returns_both_streams_as_text_mode_reads_them(self) -> None:
        child = (
            r"import sys; sys.stdout.buffer.write(b'out\r\n'); "
            r"sys.stderr.buffer.write(b'err'); sys.exit(3)"
        )
        result = run_deadline.run_with_deadline(
            [sys.executable, "-c", child], 60, encoding="utf-8", env=CHILD_ENV
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "out\n", "err"))

    def test_output_stays_bytes_where_no_decoding_is_asked_for(self) -> None:
        child = r"import sys; sys.stdout.buffer.write(b'\xff\r\n')"
        result = run_deadline.run_with_deadline([sys.executable, "-c", child], 60)
        self.assertEqual(result.stdout, b"\xff\r\n")

    def test_output_that_does_not_decode_is_raised(self) -> None:
        with self.assertRaises(UnicodeDecodeError):
            skills_install.report_run(
                [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'\xff')"]
            )

    def test_a_named_error_handler_decodes_what_strict_would_refuse(self) -> None:
        child = r"import sys; sys.stdout.buffer.write(b'\xff')"
        result = run_deadline.run_with_deadline(
            [sys.executable, "-c", child], 60, encoding="utf-8", errors="replace", env=CHILD_ENV
        )
        self.assertEqual(result.stdout, "\ufffd")

    def test_a_timeout_reaps_the_child_though_its_pipes_stay_open(self) -> None:
        process = mock.Mock(pid=1, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired("child", 1)
        process.wait.side_effect = lambda: setattr(process, "returncode", -9)
        with (
            mock.patch("run_deadline.subprocess.Popen", return_value=process),
            mock.patch("run_deadline.kill_process_tree") as kill,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            run_deadline.run_with_deadline(["child"], 1)
        kill.assert_called_once_with(process)
        process.wait.assert_called_once_with()

    def test_an_interrupt_kills_and_reaps_the_tree_and_propagates(self) -> None:
        process = mock.Mock(pid=1, returncode=None)
        process.communicate.side_effect = KeyboardInterrupt
        process.wait.side_effect = lambda: setattr(process, "returncode", -9)
        with (
            mock.patch("run_deadline.subprocess.Popen", return_value=process),
            mock.patch("run_deadline.kill_process_tree") as kill,
            self.assertRaises(KeyboardInterrupt),
        ):
            run_deadline.run_with_deadline(["child"], 60)
        kill.assert_called_once_with(process)
        process.wait.assert_called_once_with()

    def test_every_timed_captured_run_in_scripts_goes_through_the_helper(self) -> None:
        """A new site written the old way would outlast its deadline on Windows again.

        `docker_lint.py` is fetched with only its pin manifest beside it, so it cannot import the
        helper. The helper's own `taskkill` is a native binary that starts no child. The helper's
        own call is the floor,
        since a scan that matched nothing would read as a pass."""
        exempt = {"docker_lint.py", "run_deadline.py"}
        scripts = Path(skills_install.__file__).resolve().parent
        found = []
        for path in sorted(scripts.glob("*.py")):
            for spawn in spawning_calls(ast.parse(path.read_text(encoding="utf-8"))):
                call = spawn.call
                names = {k.arg for k in call.keywords}
                spawner: str = getattr(call.func, "attr", getattr(call.func, "id", ""))
                captured = names & {"capture_output", "stdout", "stderr"}
                if spawner == "run_with_deadline":
                    continue
                if "timeout" in names and (captured or spawner == "check_output"):
                    found.append(f"{path.name}:{call.lineno}")
        self.assertTrue(any(f.startswith("run_deadline.py:") for f in found), found)
        self.assertEqual([], [f for f in found if f.split(":")[0] not in exempt])


@unittest.skipUnless(os.name == "nt", "a .cmd shim is a Windows launcher")
class ClaudeCmdShimCase(unittest.TestCase):
    """An npm install puts `claude.cmd` on `PATH`, and each claude child has to reach it. The stub
    answers an empty listing and logs its arguments, so a call that missed it logs nothing."""

    def setUp(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = directory / "argv.log"
        (directory / "claude.cmd").write_bytes(
            f'@echo off\r\necho %*>>"{self.log}"\r\necho []\r\n'.encode()
        )
        system32 = Path(os.environ["SYSTEMROOT"]) / "System32"
        patcher = mock.patch.dict(os.environ, {"PATH": f"{directory};{system32}"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def logged(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def test_a_listing_reaches_the_shim(self) -> None:
        self.assertEqual(skills_install.claude_json("plugin", "list", "--json"), [])
        self.assertIn("plugin list --json", self.logged())

    def test_the_marketplace_registers_and_the_plugin_installs_through_the_shim(self) -> None:
        self.assertTrue(skills_install.register_claude_marketplace())
        self.assertIn("plugin marketplace add", self.logged())
        self.assertIn("plugin install", self.logged())


@unittest.skipIf(os.name == "nt", "WSL is a Linux, and its PATH is a posix one")
class WslClaudeLookupCase(unittest.TestCase):
    """Under WSL, a `claude` on a Windows drive counts as absent and is never run."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.windows = self.stub(self.tmp / "mnt" / "c" / "npm")
        self.linux = self.stub(self.tmp / "linux")
        self.empty = self.tmp / "empty"
        self.empty.mkdir()
        self.proc_version = self.tmp / "version"
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(skills_install, "PROC_VERSION", self.proc_version).start()
        self.mount_table = self.tmp / "mountinfo"
        self.mount_table.write_text(
            f"148 68 0:78 / {self.tmp}/mnt/c rw,noatime - 9p drvfs rw,aname=drvfs;path=C:\\;uid=1000\n",
            encoding="utf-8",
        )
        mock.patch.object(skills_install, "MOUNT_TABLE", self.mount_table).start()
        mock.patch.dict(os.environ, {"WSL_DISTRO_NAME": "Test"}).start()

    def stub(self, directory: Path) -> Path:
        directory.mkdir(parents=True)
        claude = directory / "claude"
        claude.write_text("#!/bin/sh\necho '[]'\n", encoding="utf-8")
        claude.chmod(0o755)
        return claude

    def path(self, *directories: Path) -> None:
        os.environ["PATH"] = os.pathsep.join(map(str, directories))

    def assert_absent(self) -> None:
        self.assertFalse(skills_install.claude_available())
        with self.assertRaises(FileNotFoundError):
            skills_install.claude_argv("plugin", "list")
        with mock.patch("skills_install.run_with_deadline") as runner:
            self.assertIsNone(skills_install.claude_json("plugin", "list"))
        runner.assert_not_called()

    def assert_linux(self) -> None:
        self.assertTrue(skills_install.claude_available())
        self.assertEqual(skills_install.claude_argv("plugin"), [str(self.linux), "plugin"])

    def test_a_windows_copy_alone_is_absent(self) -> None:
        self.path(self.windows.parent)
        self.assert_absent()

    def test_the_kernel_version_alone_says_wsl(self) -> None:
        del os.environ["WSL_DISTRO_NAME"]
        self.proc_version.write_text("Linux version 1.0-Microsoft-standard\n", encoding="utf-8")
        self.path(self.windows.parent)
        self.assert_absent()

    def test_a_linux_copy_alone_is_found(self) -> None:
        self.path(self.linux.parent)
        self.assert_linux()

    def test_the_linux_copy_is_found_in_either_order(self) -> None:
        for order in ((self.windows, self.linux), (self.linux, self.windows)):
            with self.subTest(first=order[0].parent.name):
                self.path(*(claude.parent for claude in order))
                self.assert_linux()

    def test_no_copy_is_absent(self) -> None:
        self.path(self.empty)
        self.assert_absent()

    def test_outside_wsl_a_folder_under_the_mount_root_is_searched(self) -> None:
        del os.environ["WSL_DISTRO_NAME"]
        self.proc_version.write_text("Linux version 1.0-generic\n", encoding="utf-8")
        self.path(self.windows.parent)
        self.assertEqual(skills_install.claude_argv(), [str(self.windows)])

    def test_a_folder_no_drive_is_mounted_on_is_searched(self) -> None:
        self.mount_table.unlink()
        self.path(self.windows.parent)
        self.assertEqual(skills_install.claude_argv(), [str(self.windows)])

    def test_an_install_skips_the_registration_for_a_windows_copy_alone(self) -> None:
        self.path(self.windows.parent)
        mock.patch("skills_install.agents_home", return_value=self.tmp / "agents").start()
        mock.patch("skills_install.materialize_global_skills").start()
        mock.patch("skills_install.build_stamp", return_value={}).start()
        register = mock.patch("skills_install.register_claude_marketplace").start()
        mock.patch("sys.argv", ["skills_install.py"]).start()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(skills_install.main(), 0)
        register.assert_not_called()

    def test_the_report_says_no_linux_copy_was_found(self) -> None:
        self.path(self.windows.parent)
        self.assertEqual(
            skills_install.marketplace_channel()["reason"],
            "no Linux `claude` found on PATH, and a Windows copy is not counted",
        )

    def test_an_install_says_no_linux_copy_was_found(self) -> None:
        self.path(self.windows.parent)
        mock.patch("skills_install.agents_home", return_value=self.tmp / "agents").start()
        mock.patch("skills_install.materialize_global_skills").start()
        mock.patch("skills_install.build_stamp", return_value={}).start()
        mock.patch("sys.argv", ["skills_install.py"]).start()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(skills_install.main(), 0)
        self.assertIn(
            "no Linux `claude` found on PATH, and a Windows copy is not counted, skipping",
            err.getvalue(),
        )

    def test_outside_wsl_the_message_names_no_linux_copy(self) -> None:
        del os.environ["WSL_DISTRO_NAME"]
        self.path(self.empty)
        self.assertEqual(
            skills_install.marketplace_channel()["reason"], "`claude` not found on PATH"
        )


# The mounts beside the drives, in the shape of the table in https://github.com/microsoft/WSL/issues/11074.
LINUX_MOUNTS = r"""68 60 8:32 / / rw,relatime - ext4 /dev/sdc rw,discard,errors=remount-ro
69 68 0:28 / /usr/lib/wsl/drivers ro,nosuid,nodev,noatime - 9p none ro,dirsync,aname=drivers;fmask=222;dmask=222,trans=fd
70 68 0:29 / /usr/lib/wsl/lib ro,nosuid,nodev,noatime - 9p lib ro,aname=lib;fmask=222;dmask=222,trans=fd
71 68 0:30 / /mnt/wsl rw,relatime shared:1 - tmpfs none rw
72 68 0:31 / /mnt/shared_memory rw,relatime - virtiofs wslg rw
"""
# A drive on WSL 2, where 9p names it in the options alone.
PLAN9 = "148 68 0:78 / {} rw,noatime shared:2 - 9p {} rw,dirsync,aname=drvfs;path={};uid=1000,trans=fd\n"
GUID = "0a1b2c3d-0000-4000-8000-0a1b2c3d4e5f"

# A name, the drive lines of a mount table or None for no table, the paths on a drive, and paths that are not.
MOUNT_CASES: list[tuple[str, str | None, list[str], list[str]]] = [
    (
        "the default root",
        PLAN9.format("/mnt/c", "C:\\134", "C:\\"),
        ["/mnt/c/npm"],
        ["/c/npm", "/usr/lib/wsl/drivers/x", "/usr/lib/wsl/lib", "/mnt/shared_memory/x"],
    ),
    (
        "root = /",
        PLAN9.format("/c", "drvfs", "C:\\") + PLAN9.format("/e", "drvfsa", "E:"),
        ["/c", "/c/", "/c/npm", "/e/tools/npm"],
        ["/d/npm", "/cache/bin", "/c2/npm", "/usr/c/npm", "/", "/C/npm", "c/npm"],
    ),
    (
        "a custom root",
        PLAN9.format("/windows/c", "C:\\134", "C:\\"),
        ["/windows/c", "/windows/c/npm"],
        ["/windows", "/windows/d/npm", "/windows/data/bin", "/c/npm"],
    ),
    (
        "WSL 1",
        (
            "9 2 0:7 / /c rw,noatime - drvfs C:\\134 rw,uid=0,gid=0,case=off\n"
            "10 2 0:8 / /win rw,noatime - drvfs d: rw,case=off\n"
            "11 2 0:9 / /work rw,noatime - drvfs C:\\134Work rw,case=off\n"
        ),
        ["/c/npm", "/win/npm"],
        ["/work/bin", "/windows/npm"],
    ),
    (
        "virtiofs",
        (
            "20 68 0:40 / /c rw,noatime - virtiofs drvfsC0 rw\n"
            f"21 68 0:41 / /win/d rw,noatime - virtiofs {GUID} rw\n"
            f"22 68 0:42 /{GUID} /e rw,noatime - virtiofs drvfsa rw\n"
            "23 68 0:42 / /run/wsl/virtiofs-mounts/drvfsa rw,relatime - virtiofs drvfsa rw\n"
            f"24 68 0:42 /{GUID}/Users /srv/u rw,noatime - virtiofs drvfsa rw\n"
        ),
        ["/c/npm", "/win/d/npm", "/e/npm"],
        ["/run/wsl/virtiofs-mounts/drvfsa/x", "/srv/u/bin"],
    ),
    (
        "a mount point the kernel escapes",
        PLAN9.format("/my\\0401\\043drive", "C:\\134", "C:\\")
        + PLAN9.format("/a\\134040b", "d:", "d:"),
        ["/my 1#drive/npm", "/a\\040b/npm"],
        ["/my/npm", "/my\\0401\\043drive/npm", "/a b/npm"],
    ),
    (
        "a folder of a drive, which can hold Linux tools",
        PLAN9.format("/work", "C:\\134Work", "C:\\Work")
        + PLAN9.format("/srv/test", "C:\\134", "C:\\").replace(" / /srv", " /Tools /srv"),
        [],
        ["/work/bin", "/srv/test/bin"],
    ),
    ("no mount table", None, [], ["/c/npm"]),
    ("a line cut short", "148 68 0:78 / /c rw\n\n- 9p\n", [], ["/c/npm"]),
]
# Counted with every table, the unreadable ones included.
ALWAYS_WINDOWS = ["/mnt/c", "/mnt/c/", "/mnt/d/tools/npm"]
NEVER_WINDOWS = ["", "/mnt", "/mnt/data/bin", "/mnt/wsl", "/mnt/C", "/usr/mnt/c", "mnt/c"]


class WindowsPathCase(unittest.TestCase):
    """The two Linux scripts and the two Python copies call the same paths Windows ones."""

    def setUp(self) -> None:
        self.table = Path(self.enterContext(tempfile.TemporaryDirectory())) / "mountinfo"

    def python_says(self, module: ModuleType, paths: list[str]) -> list[bool]:
        with mock.patch.object(module, "MOUNT_TABLE", self.table):
            drives: list[str] = module.windows_drives()
        return [module.is_windows_path(path, drives) for path in paths]

    def script_says(self, name: str, paths: list[str]) -> list[bool]:
        """What a copy of the script answers, with its run replaced by the question and its mount table by the test's."""
        text = (skills_install.ROOT / "host-setup" / "linux" / name).read_text(encoding="utf-8")
        self.assertIn("/proc/self/mountinfo", text)
        self.assertTrue(text.endswith('\nmain "$@"\n'))
        ask = 'read_windows_drives\nfor p; do is_windows_path "$p" && echo yes || echo no; done\n'
        copy = self.table.with_name(name)
        copy.write_text(
            text.replace("/proc/self/mountinfo", str(self.table)).removesuffix('main "$@"\n') + ask,
            encoding="utf-8",
        )
        result = subprocess.run(
            ["bash", str(copy), *paths],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
            env={"PATH": os.defpath, "LC_ALL": "C.UTF-8"},
        )  # fmt: skip
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return [answer == "yes" for answer in result.stdout.splitlines()]

    def check(self, windows: list[str], linux: list[str]) -> None:
        windows, linux = ALWAYS_WINDOWS + windows, NEVER_WINDOWS + linux
        expected = {**dict.fromkeys(windows, True), **dict.fromkeys(linux, False)}
        paths = list(expected)
        for module in (skills_install, global_rules):
            with self.subTest(script=f"{module.__name__}.py"):
                answers = self.python_says(module, paths)
                self.assertEqual(dict(zip(paths, answers, strict=True)), expected)
        if sys.platform != "linux":
            return
        for name in ("install-agents.sh", "install-safety-kit.sh"):
            with self.subTest(script=name):
                answers = self.script_says(name, paths)
                self.assertEqual(dict(zip(paths, answers, strict=True)), expected)

    def test_a_folder_on_a_mounted_drive_is_a_windows_one(self) -> None:
        for name, drives, windows, linux in MOUNT_CASES:
            with self.subTest(table=name):
                self.table.unlink(missing_ok=True)
                if drives is not None:
                    self.table.write_text(LINUX_MOUNTS + drives, encoding="utf-8", newline="\n")
                self.check(windows, linux)

    def test_a_table_that_cannot_be_read_leaves_the_default_root(self) -> None:
        # Opening a directory succeeds and reading it fails, for root as well.
        self.table.mkdir()
        self.check([], ["/c/npm"])


class IntendedCommitCase(unittest.TestCase):
    """The default intended revision is the promoted main, remote-tracking ref first."""

    def setUp(self) -> None:
        self.addCleanup(mock.patch.stopall)
        mock.patch(
            "skills_install.source_ref", return_value={"vcs": "git", "commit": "x", "dirty": False}
        ).start()

    def test_origin_main_is_preferred_over_a_local_main(self) -> None:
        answers = {
            "refs/remotes/origin/main^{commit}": "remote",
            "refs/heads/main^{commit}": "local",
        }
        with mock.patch("skills_install.git_in", side_effect=lambda _root, *a: answers.get(a[-1])):
            self.assertEqual(
                skills_install.intended_commit(), ("remote", "refs/remotes/origin/main")
            )

    def test_a_fetched_tarball_is_judged_against_the_commit_its_loader_resolved(self) -> None:
        """A bootstrap reports from a tarball tree with no git to ask, handing in the commit it
        resolved. Judging that host against a main it cannot resolve would fail every fresh host.
        And one bootstrapped from another ref would be judged against the wrong revision."""
        with (
            mock.patch(
                "skills_install.source_ref",
                return_value={"vcs": "archive", "commit": "handed", "dirty": False},
            ),
            mock.patch("skills_install.git_in", return_value=None),
            mock.patch.dict("os.environ", {"SKILLS_SOURCE_COMMIT": "handed"}),
        ):
            self.assertEqual(skills_install.intended_commit(), ("handed", "SKILLS_SOURCE_COMMIT"))

    def test_a_named_revision_is_not_replaced_by_a_tarball_commit(self) -> None:
        with (
            mock.patch(
                "skills_install.source_ref",
                return_value={"vcs": "archive", "commit": "handed", "dirty": False},
            ),
            mock.patch("skills_install.git_in", return_value=None),
        ):
            self.assertEqual(skills_install.intended_commit("v1"), (None, None))

    def test_a_local_main_is_the_fallback(self) -> None:
        answers = {"refs/heads/main^{commit}": "local"}
        with mock.patch("skills_install.git_in", side_effect=lambda _root, *a: answers.get(a[-1])):
            self.assertEqual(skills_install.intended_commit(), ("local", "refs/heads/main"))

    def test_a_named_revision_replaces_the_defaults_and_is_not_read_as_an_option(self) -> None:
        calls = []

        def fake(_root: Path, *args: str) -> None:
            calls.append(args)

        with mock.patch("skills_install.git_in", side_effect=fake):
            self.assertEqual(skills_install.intended_commit("--help"), (None, None))
        self.assertEqual(len(calls), 1)
        self.assertLess(calls[0].index("--end-of-options"), calls[0].index("--help^{commit}"))


class LiveChannelCase(unittest.TestCase):
    """The live channel is read from the checkout the marketplace names, which is not
    necessarily the checkout running the report."""

    def setUp(self) -> None:
        self.addCleanup(mock.patch.stopall)
        mock.patch("skills_install.in_wsl", return_value=False).start()
        mock.patch("skills_install.claude_available", return_value=True).start()
        mock.patch(
            "skills_install.plugin_state",
            return_value={"installed": True, "enabled": True},
        ).start()

    def listing(self, stdout: str, returncode: int = 0) -> None:
        result = mock.Mock(returncode=returncode, stdout=stdout)
        mock.patch("skills_install.run_with_deadline", return_value=result).start()

    def test_claude_absent_says_so(self) -> None:
        mock.patch("skills_install.claude_available", return_value=False).start()
        self.assertIsNone(skills_install.live_channel()["registered"])

    def test_an_unregistered_marketplace_reads_as_not_registered(self) -> None:
        self.listing(json.dumps([{"name": "someone-else", "installLocation": "/x"}]))
        self.assertEqual(skills_install.live_channel(), {"registered": False})

    def test_a_stalled_listing_is_not_read_as_unregistered(self) -> None:
        mock.patch(
            "skills_install.run_with_deadline",
            side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=1),
        ).start()
        self.assertIsNone(skills_install.live_channel()["registered"])

    def test_a_failed_listing_is_not_read_as_unregistered(self) -> None:
        self.listing("", returncode=1)
        self.assertIsNone(skills_install.live_channel()["registered"])

    def test_a_missing_registered_checkout_says_it_serves_nothing(self) -> None:
        """A bootstrap registers the tree it extracted and then removes it. Reporting null
        fields there would read like a checkout that merely could not be asked."""
        self.listing(
            json.dumps(
                [{"name": skills_install.MARKETPLACE_NAME, "installLocation": "/no/such/tree"}]
            )
        )
        live = skills_install.live_channel()
        self.assertIn("is not a directory", live["reason"])
        self.assertNotIn("commit", live)

    def test_a_file_at_the_registered_checkout_says_it_serves_nothing(self) -> None:
        stray = Path(self.enterContext(tempfile.TemporaryDirectory())) / "stray"
        stray.write_text("", encoding="utf-8")
        live = self.registered_live(stray)
        self.assertIn("is not a directory", str(live["reason"]))
        self.assertNotIn("commit", live)

    def test_a_registered_path_carrying_a_nul_byte_is_reported_rather_than_crashing(
        self,
    ) -> None:
        """Nothing mocks subprocess here, since it is subprocess itself that refuses the path."""
        entry = {
            "name": skills_install.MARKETPLACE_NAME,
            "source": "directory",
            "path": "/tmp/a\0b",
        }
        mock.patch("skills_install.marketplace_entry", return_value=entry).start()
        live = skills_install.live_channel()
        self.assertTrue(live["registered"])
        self.assertIsNone(live["commit"])
        self.assertIsNone(live["dirty"])

    def registered_live(self, location: Path) -> dict[str, object]:
        self.listing(
            json.dumps(
                [
                    {
                        "name": skills_install.MARKETPLACE_NAME,
                        "source": "directory",
                        "path": str(location),
                    }
                ]
            )
        )
        with mock.patch("skills_install.git_in", return_value=None):
            return skills_install.live_channel()

    def test_a_symlink_loop_is_judged_as_the_installer_judges_it(self) -> None:
        loop = Path(self.enterContext(tempfile.TemporaryDirectory())) / "loop"
        try:
            loop.symlink_to(loop)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertFalse(skills_install.directory_gone(loop))
        live = self.registered_live(loop)
        self.assertNotIn("reason", live)
        self.assertIsNone(live["commit"])

    @unittest.skipIf(
        sys.platform == "win32" or os.geteuid() == 0,
        "needs POSIX permissions that bind the running user",
    )
    def test_an_unreadable_registered_checkout_is_reported_rather_than_crashing(self) -> None:
        locked = Path(self.enterContext(tempfile.TemporaryDirectory())) / "locked"
        (locked / "checkout").mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        live = self.registered_live(locked / "checkout")
        self.assertTrue(live["registered"])
        self.assertNotIn("reason", live)
        self.assertIsNone(live["commit"])

    def test_the_registered_checkout_is_the_one_measured(self) -> None:
        self.listing(
            json.dumps(
                [{"name": skills_install.MARKETPLACE_NAME, "installLocation": "/hub/checkout"}]
            )
        )
        answers = {"symbolic-ref": "develop", "rev-parse": "dev", "status": ""}
        roots = []

        def fake(root: Path, *args: str) -> str | None:
            roots.append(root)
            return answers[args[0]]

        with (
            mock.patch("skills_install.git_in", side_effect=fake),
            mock.patch("skills_install.directory_gone", return_value=False),
        ):
            live = skills_install.live_channel()
        self.assertEqual(
            live,
            {
                "registered": True,
                "checkout": str(Path("/hub/checkout")),
                "branch": "develop",
                "commit": "dev",
                "dirty": False,
                "plugin": {"installed": True, "enabled": True},
            },
        )
        self.assertEqual(set(roots), {Path("/hub/checkout")})

    def test_the_dirty_check_counts_ignored_and_untracked_files(self) -> None:
        """Claude Code loads an ignored or untracked file under the plugin tree the same as a
        tracked one.
        So a status that hides either would call that content clean."""
        self.listing(
            json.dumps(
                [{"name": skills_install.MARKETPLACE_NAME, "installLocation": "/hub/checkout"}]
            )
        )
        calls = []

        def fake(_root: Path, *args: str) -> str:
            calls.append(args)
            return ""

        with (
            mock.patch("skills_install.git_in", side_effect=fake),
            mock.patch("skills_install.directory_gone", return_value=False),
        ):
            skills_install.live_channel()
        status = next(c for c in calls if c[0] == "status")
        self.assertIn("--ignored", status)
        self.assertIn("--untracked-files=all", status)

    def test_a_failed_status_reads_as_unknown_rather_than_clean(self) -> None:
        self.listing(
            json.dumps(
                [{"name": skills_install.MARKETPLACE_NAME, "installLocation": "/hub/checkout"}]
            )
        )
        answers = {"symbolic-ref": None, "rev-parse": "sha", "status": None}
        with (
            mock.patch("skills_install.git_in", side_effect=lambda _r, *a: answers[a[0]]),
            mock.patch("skills_install.directory_gone", return_value=False),
        ):
            live = skills_install.live_channel()
        self.assertIsNone(live["dirty"])
        self.assertIsNone(live["branch"])

    def test_a_tree_the_bootstrap_keeps_reads_its_commit_marker_rather_than_git(self) -> None:
        """A kept tree is a tarball, and git asked about it answers for whatever encloses it."""
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        (tree / skills_install.BOOTSTRAP_COMMIT_MARKER).write_text("cafe1234\n", encoding="utf-8")
        self.listing(
            json.dumps([{"name": skills_install.MARKETPLACE_NAME, "installLocation": str(tree)}])
        )
        with mock.patch("skills_install.git_in", side_effect=AssertionError("git was asked")):
            live = skills_install.live_channel()
        self.assertEqual(
            live,
            {
                "registered": True,
                "checkout": str(tree),
                "vcs": "archive",
                "branch": None,
                "commit": "cafe1234",
                "dirty": None,
                "plugin": {"installed": True, "enabled": True},
            },
        )

    def test_an_undecodable_commit_marker_names_no_commit_rather_than_crashing(self) -> None:
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_COMMIT_MARKER).write_bytes(b"\xff\xfe")
        self.assertIsNone(skills_install.bootstrap_tree_commit(tree))

    def test_a_kept_tree_with_no_commit_marker_names_no_commit(self) -> None:
        """A loader that could not resolve its ref writes no commit, which is not a checkout to ask."""
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        self.listing(
            json.dumps([{"name": skills_install.MARKETPLACE_NAME, "installLocation": str(tree)}])
        )
        with mock.patch("skills_install.git_in", side_effect=AssertionError("git was asked")):
            live = skills_install.live_channel()
        self.assertIsNone(live["commit"])
        self.assertEqual(live["vcs"], "archive")


class PluginStateCase(unittest.TestCase):
    """The marketplace listing proves the directory is registered, not that Claude Code loads
    its plugin. So the plugin's install and enabled state is read from `claude plugin list`."""

    def setUp(self) -> None:
        self.addCleanup(mock.patch.stopall)
        mock.patch("skills_install.in_wsl", return_value=False).start()

    def plugin_list(self, stdout: str, returncode: int = 0) -> None:
        result = mock.Mock(returncode=returncode, stdout=stdout)
        self.runner = mock.patch("skills_install.run_with_deadline", return_value=result).start()

    def plugin_id(self) -> str:
        return f"{skills_install.PLUGIN_NAME}@{skills_install.MARKETPLACE_NAME}"

    def test_an_installed_and_enabled_plugin_reads_as_both(self) -> None:
        self.plugin_list(json.dumps([{"id": self.plugin_id(), "scope": "user", "enabled": True}]))
        with mock.patch("shutil.which", return_value="/opt/claude.CMD"):
            self.assertEqual(skills_install.plugin_state(), {"installed": True, "enabled": True})
        self.assertEqual(
            self.runner.call_args.args[0], ["/opt/claude.CMD", "plugin", "list", "--json"]
        )

    def test_only_the_user_scope_install_counts(self) -> None:
        """A project install of the same id is not what the installer put in place."""
        self.plugin_list(
            json.dumps([{"id": self.plugin_id(), "scope": "project", "enabled": True}])
        )
        self.assertEqual(skills_install.plugin_state(), {"installed": False, "enabled": False})

    def test_an_installed_but_disabled_plugin_reads_as_not_enabled(self) -> None:
        self.plugin_list(json.dumps([{"id": self.plugin_id(), "scope": "user", "enabled": False}]))
        self.assertEqual(skills_install.plugin_state(), {"installed": True, "enabled": False})

    def test_a_plugin_absent_from_the_listing_reads_as_not_installed(self) -> None:
        self.plugin_list(json.dumps([{"id": "other@elsewhere", "scope": "user", "enabled": True}]))
        self.assertEqual(skills_install.plugin_state(), {"installed": False, "enabled": False})

    def test_an_unreadable_listing_is_unknown_rather_than_not_installed(self) -> None:
        unknown = {"installed": None, "enabled": None}
        self.plugin_list("", returncode=1)
        self.assertEqual(skills_install.plugin_state(), unknown)
        self.plugin_list("not json")
        self.assertEqual(skills_install.plugin_state(), unknown)
        self.plugin_list("{}")
        self.assertEqual(skills_install.plugin_state(), unknown)
        mock.patch("skills_install.run_with_deadline", side_effect=OSError).start()
        self.assertEqual(skills_install.plugin_state(), unknown)
        mock.patch(
            "skills_install.run_with_deadline",
            side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=1),
        ).start()
        self.assertEqual(skills_install.plugin_state(), {"installed": None, "enabled": None})

    def test_a_listing_that_does_not_decode_is_unknown(self) -> None:
        """A real child, since a decode failure is what the reader thread once swallowed."""
        with mock.patch("shutil.which", return_value=sys.executable):
            listing = skills_install.claude_json(
                "-c", "import sys; sys.stdout.buffer.write(bytes([255]))"
            )
        self.assertIsNone(listing)

    def test_the_live_channel_carries_the_state_only_where_registered(self) -> None:
        mock.patch("skills_install.claude_available", return_value=True).start()
        state = {"installed": True, "enabled": False}
        mock.patch("skills_install.plugin_state", return_value=state).start()
        mock.patch("skills_install.marketplace_channel", return_value={"registered": True}).start()
        self.assertEqual(skills_install.live_channel()["plugin"], state)
        mock.patch("skills_install.marketplace_channel", return_value={"registered": False}).start()
        self.assertNotIn("plugin", skills_install.live_channel())


class MainExitCodeCase(unittest.TestCase):
    """A caller scripting this installer needs the exit code to distinguish a real failure
    from an expected partial install. A real failure is claude present but registration failed.
    An expected partial install is no claude on this machine at all."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(mock.patch.stopall)
        mock.patch("skills_install.agents_home", return_value=self.tmp).start()
        mock.patch("skills_install.materialize_global_skills").start()
        mock.patch("sys.argv", ["skills_install.py"]).start()

    def test_claude_present_but_registration_fails_exits_nonzero(self) -> None:
        mock.patch("skills_install.claude_available", return_value=True).start()
        mock.patch("skills_install.register_claude_marketplace", return_value=False).start()
        self.assertEqual(skills_install.main(), 1)

    def test_claude_present_and_registration_succeeds_exits_zero(self) -> None:
        mock.patch("skills_install.claude_available", return_value=True).start()
        mock.patch("skills_install.register_claude_marketplace", return_value=True).start()
        self.assertEqual(skills_install.main(), 0)

    def test_claude_absent_is_a_partial_install_not_a_failure(self) -> None:
        mock.patch("skills_install.claude_available", return_value=False).start()
        self.assertEqual(skills_install.main(), 0)

    def test_skills_and_marketplace_outcomes_print_on_separate_lines(self) -> None:
        mock.patch("skills_install.claude_available", return_value=True).start()
        mock.patch("skills_install.register_claude_marketplace", return_value=True).start()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            skills_install.main()
        lines = out.getvalue().splitlines()
        self.assertIn(f"Skills materialized to {self.tmp / 'skills'}.", lines)
        self.assertIn("Claude Code marketplace registered: True.", lines)

    def test_snapshot_only_never_touches_the_claude_registration(self) -> None:
        mock.patch("sys.argv", ["skills_install.py", "--snapshot-only"]).start()
        mock.patch("skills_install.claude_available", return_value=True).start()
        register = mock.patch("skills_install.register_claude_marketplace").start()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(skills_install.main(), 0)
        register.assert_not_called()
        stamp: dict[str, Any] = json.loads(
            (self.tmp / "skills-install-stamp.json").read_text(encoding="utf-8")
        )
        self.assertIsNone(stamp["claudeRegistered"])

    def test_intended_without_report_is_refused_and_installs_nothing(self) -> None:
        mock.patch("sys.argv", ["skills_install.py", "--intended", "main"]).start()
        materialize = mock.patch("skills_install.materialize_global_skills").start()
        register = mock.patch("skills_install.register_claude_marketplace").start()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            skills_install.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--intended only applies with --report", err.getvalue())
        materialize.assert_not_called()
        register.assert_not_called()
        self.assertFalse((self.tmp / "skills-install-stamp.json").exists())

    def test_snapshot_only_is_refused_with_report(self) -> None:
        mock.patch("sys.argv", ["skills_install.py", "--snapshot-only", "--report"]).start()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            skills_install.main()
        self.assertEqual(caught.exception.code, 2)


class RegisterCase(unittest.TestCase):
    """`claude plugin marketplace add` moves an existing registration without failing, so the
    installer decides from the listing whether an add would move one."""

    def setUp(self) -> None:
        self.addCleanup(mock.patch.stopall)
        mock.patch("skills_install.in_wsl", return_value=False).start()
        self.elsewhere = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.calls: list[list[str]] = []
        self.entries: list[dict[str, str]] | None = []
        self.plugins: list[dict[str, object]] | None = []
        self.results: dict[str, tuple[int, str]] = {}

    def run_register(self) -> bool:
        def listing(entries: object) -> mock.Mock:
            if entries is None:
                return mock.Mock(returncode=1, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout=json.dumps(entries), stderr="")

        def fake_run(cmd: list[str], **_: object) -> mock.Mock:
            self.calls.append(cmd)
            if cmd[1:4] == ["plugin", "marketplace", "list"]:
                return listing(self.entries)
            if cmd[1:3] == ["plugin", "list"]:
                return listing(self.plugins)
            returncode, stderr = self.results.get(cmd[2], (0, ""))
            return mock.Mock(returncode=returncode, stdout="", stderr=stderr)

        mock.patch("subprocess.run", side_effect=fake_run).start()
        mock.patch("skills_install.run_with_deadline", side_effect=fake_run).start()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            result = skills_install.register_claude_marketplace()
        self.stderr = err.getvalue()
        return result

    def registered_at(self, location: Path) -> None:
        self.entries = [
            {"name": skills_install.MARKETPLACE_NAME, "source": "directory", "path": str(location)}
        ]

    def added(self) -> bool:
        return any(cmd[1:4] == ["plugin", "marketplace", "add"] for cmd in self.calls)

    def installed(self) -> bool:
        return any(cmd[1:3] == ["plugin", "install"] for cmd in self.calls)

    def test_an_unregistered_marketplace_is_added_and_installed(self) -> None:
        self.assertTrue(self.run_register())
        self.assertTrue(self.added())
        self.assertTrue(self.installed())

    def test_a_registration_from_this_checkout_is_installed_without_a_re_add(self) -> None:
        self.registered_at(skills_install.ROOT)
        self.assertTrue(self.run_register())
        self.assertFalse(self.added())
        self.assertTrue(self.installed())

    def test_a_failed_add_fails_whatever_its_message_says(self) -> None:
        """The exit status decides, so a message saying the marketplace exists is still a failure."""
        for stderr in ("Marketplace already exists", "network unreachable"):
            with self.subTest(stderr=stderr):
                self.calls.clear()
                self.results = {"marketplace": (1, stderr)}
                self.assertFalse(self.run_register())
                self.assertFalse(self.installed())
                self.assertIn(stderr, self.stderr)

    def test_a_plugin_the_listing_shows_installed_is_not_reinstalled(self) -> None:
        plugin_id = f"{skills_install.PLUGIN_NAME}@{skills_install.MARKETPLACE_NAME}"
        self.plugins = [{"id": plugin_id, "scope": "user", "enabled": True}]
        self.results = {"install": (1, "Plugin already installed")}
        self.assertTrue(self.run_register())
        self.assertFalse(self.installed())

    def test_a_failed_install_fails_whatever_its_message_says(self) -> None:
        """Where the listing shows no install, or cannot be read, the install's status decides."""
        listings: tuple[list[dict[str, object]] | None, ...] = ([], None)
        for plugins in listings:
            for stderr in ("Plugin already installed", "manifest invalid"):
                with self.subTest(plugins=plugins, stderr=stderr):
                    self.calls.clear()
                    self.plugins = plugins
                    self.results = {"install": (1, stderr)}
                    self.assertFalse(self.run_register())
                    self.assertTrue(self.installed())
                    self.assertIn(stderr, self.stderr)

    def test_a_registration_from_another_checkout_is_left_in_place(self) -> None:
        self.registered_at(self.elsewhere)
        self.assertTrue(self.run_register())
        self.assertFalse(self.added())
        self.assertTrue(self.installed())
        self.assertIn(str(self.elsewhere), self.stderr)
        self.assertIn("claude plugin marketplace add", self.stderr)

    def test_a_registration_whose_directory_is_gone_is_replaced_and_says_so(self) -> None:
        self.registered_at(self.elsewhere / "removed")
        self.assertTrue(self.run_register())
        self.assertTrue(self.added())
        self.assertIn(str(self.elsewhere / "removed"), self.stderr)
        self.assertIn("no longer a directory", self.stderr)

    @unittest.skipIf(
        sys.platform == "win32" or os.geteuid() == 0,
        "needs POSIX permissions that bind the running user",
    )
    def test_a_registration_whose_directory_cannot_be_read_is_left_in_place(self) -> None:
        locked = self.elsewhere / "locked"
        (locked / "checkout").mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.registered_at(locked / "checkout")
        self.assertTrue(self.run_register())
        self.assertFalse(self.added())

    def test_a_registration_on_a_symlink_loop_is_left_in_place(self) -> None:
        loop = self.elsewhere / "loop"
        try:
            loop.symlink_to(loop)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.registered_at(loop)
        self.assertTrue(self.run_register())
        self.assertFalse(self.added())

    def test_a_registration_naming_an_impossible_path_is_left_in_place(self) -> None:
        self.registered_at(self.elsewhere / "nul\0byte")
        self.assertTrue(self.run_register())
        self.assertFalse(self.added())

    def test_a_registration_on_a_file_is_replaced(self) -> None:
        stray = self.elsewhere / "stray"
        stray.write_text("", encoding="utf-8")
        self.registered_at(stray)
        self.assertTrue(self.run_register())
        self.assertTrue(self.added())
        self.assertIn("no longer a directory", self.stderr)

    def test_a_github_registration_is_left_in_place_whether_or_not_its_cache_exists(
        self,
    ) -> None:
        for location in (self.elsewhere, self.elsewhere / "cleared"):
            with self.subTest(location=location):
                self.calls.clear()
                self.entries = [
                    {
                        "name": skills_install.MARKETPLACE_NAME,
                        "source": "github",
                        "repo": "example/marketplace",
                        "installLocation": str(location),
                    }
                ]
                self.assertTrue(self.run_register())
                self.assertFalse(self.added())
                self.assertIn("github source", self.stderr)

    def test_no_listing_registers_nothing_and_fails(self) -> None:
        self.entries = None
        self.assertFalse(self.run_register())
        self.assertFalse(self.added())
        self.assertFalse(self.installed())


class IntendedInBootstrapTreeCase(unittest.TestCase):
    """A named revision is resolved by git, which inside a bootstrap tree answers for whatever
    repository encloses it. So the report would judge the copy against an unrelated commit."""

    def test_intended_is_refused_in_a_bootstrap_tree(self) -> None:
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tree / skills_install.BOOTSTRAP_OWNED_MARKER).write_text("", encoding="utf-8")
        err = io.StringIO()
        with (
            mock.patch("skills_install.ROOT", tree),
            mock.patch("skills_install.git_in", side_effect=AssertionError("git was asked")),
            mock.patch("sys.argv", ["skills_install.py", "--report", "--intended", "main"]),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as raised,
        ):
            skills_install.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("bootstrap tree", err.getvalue())


LINUX_WRAPPER = (
    Path(__file__).resolve().parent.parent / "host-setup" / "linux" / "install-skills.sh"
)


@requires_unprivileged_root
class LinuxWrapperSudoGuardCase(unittest.TestCase):
    """`install-skills.sh` refuses a sudo'd run rather than installing for root and exiting 0.

    Every case runs `--dry-run`, so the installer itself is never reached and nothing is written
    under any home. What is under test is which runs get past the guard at all.
    """

    def run_wrapper(self, root: bool, sudo_user: str | None) -> subprocess.CompletedProcess[str]:
        argv = ["unshare", "-r"] if root else []
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": os.environ.get("HOME", "")}
        if sudo_user is not None:
            env["SUDO_USER"] = sudo_user
        return subprocess.run(
            [*argv, str(LINUX_WRAPPER), "--dry-run"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
            env=env,
        )

    def test_a_sudo_run_is_refused_and_names_the_invoking_user(self) -> None:
        """The defect this guards: the run installed to /root/.agents/skills and exited 0."""
        r = self.run_wrapper(root=True, sudo_user="someone")
        self.assertEqual(r.returncode, 1)
        self.assertIn("someone", r.stderr)
        self.assertNotIn("[dry run]", r.stdout)

    def test_a_root_account_with_no_sudo_user_still_installs(self) -> None:
        """A container or a Proxmox node whose working account is root installs for root, which
        is correct there. So the guard reads SUDO_USER rather than EUID alone."""
        r = self.run_wrapper(root=True, sudo_user=None)
        self.assertEqual(r.returncode, 0)
        self.assertIn("[dry run]", r.stdout)

    def test_root_running_its_own_sudo_is_not_a_user_install_gone_wrong(self) -> None:
        """SUDO_USER=root names no user whose home was missed, so there is nothing to refuse."""
        r = self.run_wrapper(root=True, sudo_user="root")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[dry run]", r.stdout)

    def test_an_ordinary_user_with_sudo_user_set_is_not_refused(self) -> None:
        """SUDO_USER survives into a shell started under sudo -u, so reading it alone would refuse
        a run that is already targeting the right home."""
        r = self.run_wrapper(root=False, sudo_user="someone")
        self.assertEqual(r.returncode, 0)
        self.assertIn("[dry run]", r.stdout)

    def test_help_still_answers_under_sudo(self) -> None:
        """A refused run has to be able to say what to run instead, and --help is where that is."""
        r = subprocess.run(
            ["unshare", "-r", str(LINUX_WRAPPER), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
            env={"PATH": os.environ.get("PATH", os.defpath), "SUDO_USER": "someone"},
        )
        self.assertEqual(r.returncode, 0)
        self.assertIn("never under sudo", r.stdout)


if __name__ == "__main__":
    unittest.main()
