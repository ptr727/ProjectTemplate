#!/usr/bin/env python3
"""Self-test for install.py, proving each stamp verdict by reintroducing the state it reports.

Every case runs against a throwaway CLAUDE_HOME, never the invoking user's. The installer writes to
a real home by default, so a test that forgot the override would rewrite the developer's own kit.

Standard library only, matching the rest of the gates, so CI needs no install step.
"""

import contextlib
import importlib.util
import io
import json
import ntpath
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Callable, Mapping
from typing import Any
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
INSTALL = HERE / "install.py"

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent.parent / "spec"))
sys.path.insert(0, str(HERE.parent.parent.parent / "tests"))
import git_env
import install
from test_global_rules import main_as_run
from test_hub_fetch_run import InterruptExitCases

# Held before any case patches `shutil.which`, which is the same object `install` reads.
REAL_WHICH = shutil.which

SignalHandler = Callable[[int, types.FrameType | None], Any] | int | None


def run(
    home: pathlib.Path,
    *args: str,
    dirty: bool = False,
    contain: bool = True,
    timeout: float | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke the installer as a subprocess, the way a host actually runs it.

    dirty forces the dirty-checkout signal install.py's own source_ref() would otherwise read
    live from this checkout, via AGENT_SAFETY_DIRTY_OVERRIDE.
    A verdict this suite asserts therefore
    depends on the fixture rather than on whether host-setup happens to be mid-edit while the
    suite runs. The default is clean, since that is what every case but one below needs.

    contain forces the containment-capable signal the same way.
    So a verdict does not depend on
    whether the machine running the suite has a systemd user manager.

    The host-local instruction file is pointed beside the throwaway home, so no case reads the
    developer's own file into what it renders.

    The subagent force switch is dropped from the inherited environment.
    So a developer's own setting does not decide a verdict, and `extra_env` adds what one case needs.
    """
    env = {k: v for k, v in os.environ.items() if k != install.SUBAGENT_FORCE_VAR}
    env.update(
        CLAUDE_HOME=str(home),
        PYTHONIOENCODING="utf-8",
        AGENT_FLEET_LOCAL_INSTRUCTIONS=str(local_file(home)),
        AGENT_SAFETY_DIRTY_OVERRIDE="1" if dirty else "0",
        AGENT_SAFETY_CONTAINMENT_OVERRIDE="1" if contain else "0",
        **(extra_env or {}),
    )
    return subprocess.run(
        [sys.executable, str(INSTALL), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
        timeout=timeout,
    )


def local_file(home: pathlib.Path) -> pathlib.Path:
    """The host-local instruction file every case uses, beside its throwaway CLAUDE_HOME."""
    return home.parent / "local.md"


def this_launcher() -> str:
    """The launcher `hook_launcher` falls back to for this interpreter, the first base candidate that runs."""
    return this_launcher_and_skips()[0]


def this_launcher_and_skips() -> tuple[str, int]:
    """That launcher, and how many of this interpreter's base candidates fail the probe ahead of it.

    The count depends on the runner's own Python layout, so a test counting rejections adds it.
    """
    candidates = install.base_interpreters(os.path.abspath(sys.executable))
    for skipped, candidate in enumerate(candidates):
        if install.launcher_problem(candidate) is None:
            return candidate, skipped
    raise AssertionError(f"no candidate for this interpreter runs: {candidates}")


def entry_text(hook: Mapping[str, Any]) -> str:
    """A registration entry's `command` and its exec-form `args`, joined, for a test that finds an entry by a file name."""
    return " ".join([str(hook.get("command", "")), *map(str, hook.get("args") or [])])


class StampCase(unittest.TestCase):
    def setUp(self) -> None:
        # An in-process main() installs the installer's signal handlers, so each case puts the runner's back.
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        self.addCleanup(install.received.clear)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = pathlib.Path(self.tmp) / "claude"
        self.stamp = self.home / "agent-safety-stamp.json"
        self.md = self.home / "CLAUDE.md"

    def install(
        self, dirty: bool = False, contain: bool = True
    ) -> subprocess.CompletedProcess[str]:
        r = run(self.home, dirty=dirty, contain=contain)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r


class TestReportVerdicts(StampCase):
    def test_report_on_a_machine_that_never_installed_says_so_and_installs_nothing(self) -> None:
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2)
        self.assertIn("NOT INSTALLED", r.stdout)
        # The report path returns before the directory is created, so a read-only check stays read-only.
        self.assertFalse(self.home.exists())

    def test_install_then_report_is_current(self) -> None:
        self.install()
        self.assertTrue(self.stamp.exists())
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CURRENT", r.stdout)

    def test_installing_from_a_dirty_checkout_reports_stale(self) -> None:
        """The bytes on disk are not this commit's, whatever this checkout's real state is."""
        self.install(dirty=True)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        if stamp["source"].get("vcs") != "git":
            self.skipTest("this checkout is not a git tree, so there is no dirty signal to force")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("installed from a dirty checkout", r.stdout)

    def test_a_changed_payload_reports_stale(self) -> None:
        self.install()
        target = HERE / "claude-md-safety.md"
        original = target.read_bytes()
        self.addCleanup(target.write_bytes, original)
        target.write_bytes(original + b"\n<!-- drift -->\n")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("payload digest differs", r.stdout)

    def test_a_block_deleted_by_hand_reports_stale(self) -> None:
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.md.write_text(
            re.sub(
                r"<!-- fleet-bootstrap v\d+ start -->.*?<!-- fleet-bootstrap v\d+ end -->",
                "",
                text,
                flags=re.DOTALL,
            ),
            encoding="utf-8",
        )
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("CLAUDE.md now holds", r.stdout)

    def test_reinstalling_clears_a_stale_verdict(self) -> None:
        """The remedy the report prints has to actually work, or the verdict is a dead end."""
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.md.write_text(
            re.sub(
                r"<!-- fleet-bootstrap v\d+ start -->.*?<!-- fleet-bootstrap v\d+ end -->",
                "",
                text,
                flags=re.DOTALL,
            ),
            encoding="utf-8",
        )
        self.assertEqual(run(self.home, "--report").returncode, 1)
        self.install()
        self.assertEqual(run(self.home, "--report").returncode, 0)


class TestArgumentHandling(StampCase):
    def test_an_unknown_flag_is_rejected_rather_than_ignored(self) -> None:
        """The defect this closes: main() took no arguments, so the wrappers' pass-through was
        discarded and `install.py --help` performed a full install instead of printing usage."""
        self.install()
        before = self.stamp.read_text(encoding="utf-8")
        r = run(self.home, "--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unrecognized arguments", r.stderr)
        self.assertEqual(self.stamp.read_text(encoding="utf-8"), before)

    def test_help_prints_usage_and_installs_nothing(self) -> None:
        r = run(self.home, "--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--report", r.stdout)
        self.assertFalse(self.home.exists())


class TestBlocksPresent(StampCase):
    def test_a_half_written_block_does_not_count_as_present(self) -> None:
        """A start marker with no end is the failure a presence check reads as success."""
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.md.write_text(re.sub(r"<!-- agent-safety v\d+ end -->", "", text), encoding="utf-8")
        found = install.blocks_present(self.md)
        self.assertNotIn("agent-safety", found)
        self.assertIn("fleet-bootstrap", found)

    def test_an_absent_file_yields_no_blocks_rather_than_raising(self) -> None:
        self.assertEqual(install.blocks_present(self.home / "nothing.md"), {})


class TestSourceRef(unittest.TestCase):
    """Calls install.source_ref() directly, with AGENT_SAFETY_DIRTY_OVERRIDE unset.

    Every StampCase test above forces that override through run(), so none of them exercises
    the git status read this class alone still calls. Skips rather than fails when this
    checkout cannot supply a clean baseline itself.
    That is the same case TestDegradedEnvironments covers by removing PATH.
    Such a checkout is a tarball with no git, or one with a real edit already sitting in a
    payload file while the suite runs.
    """

    def setUp(self) -> None:
        saved_override = os.environ.pop("AGENT_SAFETY_DIRTY_OVERRIDE", None)
        if saved_override is None:
            self.addCleanup(os.environ.pop, "AGENT_SAFETY_DIRTY_OVERRIDE", None)
        else:
            self.addCleanup(os.environ.__setitem__, "AGENT_SAFETY_DIRTY_OVERRIDE", saved_override)
        baseline = install.source_ref()
        if baseline.get("vcs") != "git":
            self.skipTest("this checkout is not a git tree, so source_ref() reads no status")
        if baseline.get("dirty"):
            self.skipTest("a payload file is already dirty in this checkout")

    def test_dirtying_a_payload_file_is_detected(self) -> None:
        """Proves the git-status branch itself, which the override lets every other test skip."""
        target = HERE / install.GUARD_NAME
        original = target.read_bytes()
        self.addCleanup(target.write_bytes, original)
        target.write_bytes(original + b"\n# dirtied by TestSourceRef, restored by addCleanup\n")
        self.assertTrue(install.source_ref()["dirty"])


class KitTreeCase(unittest.TestCase):
    """A throwaway kit directory under a temp tree, with install.HERE and the environment restored.

    Git's location variables are cleared, since a git hook running the suite sets ones that point
    each git call at the hook's repository. Global and system config read an empty file. So a
    host's hooks path, template, or fsmonitor never reaches a temp-tree commit.
    """

    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # A kit directory three levels below a tree root, outside any repository.
        self.kit = self.tmp / "tree" / "host-setup" / "agent-safety" / "claude"
        self.kit.mkdir(parents=True)
        patcher = mock.patch.object(install, "HERE", self.kit)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.enterContext(git_env.git_location_cleared())
        empty = self.tmp / "empty.gitconfig"
        empty.touch()
        os.environ["GIT_CONFIG_GLOBAL"] = str(empty)
        os.environ["GIT_CONFIG_SYSTEM"] = str(empty)
        os.environ.pop("AGENT_SAFETY_SOURCE_COMMIT", None)
        os.environ.pop("AGENT_SAFETY_DIRTY_OVERRIDE", None)

    def git(self, root: pathlib.Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        ).stdout


class TestSourceRefFromAnArchive(KitTreeCase):
    """A tree git cannot answer for records the commit its loader handed in, and only a full one."""

    COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def test_a_full_commit_is_recorded_as_a_clean_archive(self) -> None:
        os.environ["AGENT_SAFETY_SOURCE_COMMIT"] = self.COMMIT
        self.assertEqual(
            install.source_ref(), {"vcs": "archive", "commit": self.COMMIT, "dirty": False}
        )

    def test_no_commit_handed_in_reads_as_no_vcs(self) -> None:
        self.assertEqual(install.source_ref(), {"vcs": "none"})

    def test_a_value_that_is_not_a_full_lowercase_hex_commit_is_ignored(self) -> None:
        for value in (
            "",
            "abc123",
            self.COMMIT[:-1],
            self.COMMIT + "0",
            self.COMMIT.upper(),
            "g" * 40,
        ):
            with self.subTest(value=value):
                os.environ["AGENT_SAFETY_SOURCE_COMMIT"] = value
                self.assertEqual(install.source_ref(), {"vcs": "none"})

    def test_a_tree_the_bootstrap_extracted_reads_its_commit_marker_without_the_variable(
        self,
    ) -> None:
        tree = self.tmp / "tree"
        (tree / ".bootstrap-owned").touch()
        (tree / ".bootstrap-commit").write_text(self.COMMIT + "\n", encoding="utf-8")
        self.assertEqual(
            install.source_ref(), {"vcs": "archive", "commit": self.COMMIT, "dirty": False}
        )

    def test_a_malformed_marker_falls_through_to_the_commit_less_archive_record(self) -> None:
        tree = self.tmp / "tree"
        (tree / ".bootstrap-owned").touch()
        for text in ("not-a-commit\n", "abc123\n", ("a" * 40) + "0\n", "A" * 40 + "\n"):
            with self.subTest(text=text):
                (tree / ".bootstrap-commit").write_text(text, encoding="utf-8")
                self.assertEqual(
                    install.source_ref(), {"vcs": "archive", "commit": None, "dirty": False}
                )

    def test_the_variable_wins_over_the_marker(self) -> None:
        tree = self.tmp / "tree"
        (tree / ".bootstrap-owned").touch()
        (tree / ".bootstrap-commit").write_text("f" * 40 + "\n", encoding="utf-8")
        os.environ["AGENT_SAFETY_SOURCE_COMMIT"] = self.COMMIT
        self.assertEqual(install.source_ref()["commit"], self.COMMIT)

    def test_a_bootstrap_tree_with_no_commit_anywhere_is_an_archive_naming_none(self) -> None:
        (self.tmp / "tree" / ".bootstrap-owned").touch()
        self.assertEqual(install.source_ref(), {"vcs": "archive", "commit": None, "dirty": False})
        self.assertIn("unknown", install.stamp_line({"source": install.source_ref()}))

    def test_a_git_tree_ignores_the_variable(self) -> None:
        self.git(self.tmp, "init", "-q")
        self.git(self.tmp, "commit", "-q", "--allow-empty", "-m", "x")
        os.environ["AGENT_SAFETY_SOURCE_COMMIT"] = self.COMMIT
        ref = install.source_ref()
        self.assertEqual(ref["vcs"], "git")
        self.assertNotEqual(ref["commit"], self.COMMIT)

    def test_a_tree_the_bootstrap_extracted_is_not_asked_of_an_enclosing_repository(self) -> None:
        self.git(self.tmp, "init", "-q")
        self.git(self.tmp, "commit", "-q", "--allow-empty", "-m", "x")
        (self.tmp / "tree" / ".bootstrap-owned").touch()
        os.environ["AGENT_SAFETY_SOURCE_COMMIT"] = self.COMMIT
        self.assertEqual(install.source_ref()["vcs"], "archive")


class TestSourceRefUntrackedPayload(KitTreeCase):
    """An untracked payload file stamps dirty even where git is set to hide untracked files.

    Reads the real git status of a throwaway tree, with AGENT_SAFETY_DIRTY_OVERRIDE unset, rather
    than this checkout. So the verdict does not depend on whether the kit is mid-edit while the
    suite runs. The data files resolve to the hub's spec/ at import, so they move into the tree
    with the kit.
    """

    def setUp(self) -> None:
        super().setUp()
        self.tree = self.tmp / "tree"
        data = {name: self.tree / "spec" / name for name in install.DEPLOYED_DATA}
        patcher = mock.patch.object(install, "DEPLOYED_DATA", data)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.untracked = install.payload_source(install.GUARD_NAME)
        for name in install.PAYLOAD_FILES:
            path = install.payload_source(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path != self.untracked:
                path.write_text(f"{name}\n", encoding="utf-8")
        self.git(self.tree, "init", "-q")
        self.git(self.tree, "add", "--", ".")
        self.git(self.tree, "commit", "-q", "-m", "x")
        self.git(self.tree, "config", "status.showUntrackedFiles", "no")

    def test_an_untracked_payload_file_is_dirty_where_status_hides_untracked_files(self) -> None:
        """A plain status read prints nothing here, so the verdict rests on the installer's own flag."""
        self.assertIs(install.source_ref()["dirty"], False)
        self.untracked.write_text("not in any commit\n", encoding="utf-8")
        self.assertEqual(self.git(self.tree, "status", "--porcelain"), "")
        ref = install.source_ref()
        self.assertEqual(ref["vcs"], "git")
        self.assertIs(ref["dirty"], True)


class TestArchiveNote(StampCase):
    COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def _report_with(self, source: Mapping[str, object]) -> subprocess.CompletedProcess[str]:
        self.assertEqual(run(self.home).returncode, 0)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["source"] = source
        self.stamp.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
        return run(self.home, "--report")

    def test_an_archive_stamp_with_a_commit_names_it_and_says_nothing_false(self) -> None:
        r = self._report_with({"vcs": "archive", "commit": self.COMMIT, "dirty": False})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Note: installed from a fetched archive at 0123456.", r.stdout)
        self.assertNotIn("no checkout to compare against", r.stdout)

    def test_an_archive_stamp_with_no_commit_says_it_cannot_name_a_revision(self) -> None:
        r = self._report_with({"vcs": "archive", "commit": None, "dirty": False})
        self.assertIn("archive that recorded no commit", r.stdout)


class TestInstalledContent(StampCase):
    """Presence is not currency. These are the cases markers and versions cannot see."""

    def test_a_block_edited_between_its_own_markers_reports_stale(self) -> None:
        """The marker and version are untouched, so a presence check calls this machine current."""
        self.install()
        text = self.md.read_text(encoding="utf-8")
        edited = text.replace(
            "<!-- agent-safety v1 start -->",
            "<!-- agent-safety v1 start -->\nSomeone weakened this rule by hand.",
        )
        self.assertNotEqual(edited, text)
        self.md.write_text(edited, encoding="utf-8")
        # Presence is unchanged: the markers and versions still read exactly as before.
        self.assertEqual(
            install.blocks_present(self.md), {"agent-safety": "v1", "fleet-bootstrap": "v1"}
        )
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("installed content differs", r.stdout)

    def test_a_modified_hook_reports_stale(self) -> None:
        """The hook is not marker-delimited, so nothing else on this machine would notice."""
        self.install()
        hook = self.home / "hooks" / "gh-write-guard.py"
        hook.write_text(hook.read_text(encoding="utf-8") + "\n# neutered\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("installed content differs", r.stdout)

    def test_a_deleted_hook_reports_stale_rather_than_crashing(self) -> None:
        self.install()
        (self.home / "hooks" / "gh-write-guard.py").unlink()
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not fully installed", r.stdout)

    def test_identical_content_with_crlf_is_current_rather_than_stale(self) -> None:
        """CLAUDE.md keeps the endings it had, and a Windows host is not drifted for that alone."""
        self.install()
        raw = self.md.read_bytes()
        self.md.write_bytes(raw.replace(b"\n", b"\r\n"))
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CURRENT", r.stdout)

    def test_reinstalling_clears_an_edited_block(self) -> None:
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.md.write_text(
            text.replace(
                "<!-- agent-safety v1 start -->", "<!-- agent-safety v1 start -->\nedited"
            ),
            encoding="utf-8",
        )
        self.assertEqual(run(self.home, "--report").returncode, 1)
        self.install()
        self.assertEqual(run(self.home, "--report").returncode, 0)


class TestWholeFileOwnership(StampCase):
    """CLAUDE.md is rendered whole, so nothing outside the kit's content survives an install unseen."""

    def setUp(self) -> None:
        super().setUp()
        self.local = local_file(self.home)

    def backups(self) -> list[pathlib.Path]:
        return sorted(self.home.glob("CLAUDE.md.*.bak"))

    def test_an_install_writes_the_header_and_both_blocks_and_nothing_else(self) -> None:
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- Written by ProjectTemplate host-setup/agent-safety"))
        for marker in install.BLOCK_MARKERS:
            self.assertEqual(len(re.findall(rf"<!-- {marker} v\d+ start -->", text)), 1)
        self.assertNotIn("host-local", text.split("-->", 1)[1])
        self.assertEqual(self.backups(), [])

    def test_the_local_file_is_appended_under_its_marker_and_reports_current(self) -> None:
        self.local.write_text("Constructed host note for this case.\n", encoding="utf-8")
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.assertIn(
            "<!-- host-local start -->\nConstructed host note for this case.\n<!-- host-local end -->",
            text,
        )
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_content_from_before_whole_file_ownership_is_backed_up_and_dropped(self) -> None:
        """A pre-existing file has no stamp digest, so it cannot be told from a hand edit."""
        self.home.mkdir(parents=True)
        original = b"## A Hand-Written Section\n\nAn older wording of a fleet rule.\n"
        self.md.write_bytes(original)
        r = self.install()
        self.assertNotIn("older wording", self.md.read_text(encoding="utf-8"))
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertIn("backed up", r.stdout)

    def test_an_untouched_earlier_render_is_replaced_without_a_backup(self) -> None:
        """The file the last install wrote matches the stamp, so nothing in it is anyone's edit."""
        self.install()
        self.local.write_text("A note added after the first install.\n", encoding="utf-8")
        r = self.install()
        self.assertIn("(updated)", r.stdout)
        self.assertEqual(self.backups(), [])
        self.assertIn("A note added after the first install.", self.md.read_text(encoding="utf-8"))

    def test_a_hand_edit_after_an_install_is_backed_up_before_the_rewrite(self) -> None:
        self.install()
        edited = self.md.read_text(encoding="utf-8") + "\nA line added by hand.\n"
        self.md.write_text(edited, encoding="utf-8")
        self.install()
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertIn("A line added by hand.", backups[0].read_text(encoding="utf-8"))
        self.assertNotIn("A line added by hand.", self.md.read_text(encoding="utf-8"))

    def test_a_stamp_without_the_digest_treats_a_changed_file_as_an_edit(self) -> None:
        """A stamp from before the field existed cannot vouch for the file, so it is kept."""
        self.install()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        del stamp["instructionsDigest"]
        self.stamp.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        self.local.write_text("A note that changes the render.\n", encoding="utf-8")
        self.install()
        self.assertEqual(len(self.backups()), 1)

    def test_the_report_names_an_earlier_render(self) -> None:
        self.install()
        self.local.write_text("A note that changes the render.\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is this installer's own output rather than a hand edit", r.stdout)

    def test_the_report_names_a_hand_edit(self) -> None:
        self.install()
        self.md.write_text(
            self.md.read_text(encoding="utf-8") + "\nA line added by hand.\n", encoding="utf-8"
        )
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("edited since the last install", r.stdout)

    def test_a_second_backup_never_overwrites_the_first(self) -> None:
        self.home.mkdir(parents=True)
        first = install.write_backup(self.md, b"first")
        second = install.write_backup(self.md, b"second")
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), b"first")
        self.assertEqual(second.read_bytes(), b"second")

    def test_a_claude_md_that_is_not_utf8_is_backed_up_byte_for_byte(self) -> None:
        """The file the installer most needs to back up is the one it cannot decode."""
        self.home.mkdir(parents=True)
        original = b"A hand-written note with a Latin-1 byte: \xe9.\n"
        self.md.write_bytes(original)
        self.install()
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)

    def test_a_local_file_carrying_a_kit_marker_stops_the_install_with_nothing_changed(
        self,
    ) -> None:
        """Copying an old backup into the local file would otherwise duplicate a block for good."""
        self.local.write_text(
            "<!-- agent-safety v1 start -->\ncopied\n<!-- agent-safety v1 end -->\n",
            encoding="utf-8",
        )
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Nothing was installed", r.stderr)
        self.assertFalse(self.home.exists())

    def test_a_local_file_that_is_not_utf8_stops_the_install_with_nothing_changed(self) -> None:
        self.local.write_bytes(b"\xe9\n")
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not UTF-8", r.stderr)
        self.assertFalse(self.home.exists())

    def test_the_report_names_an_unusable_local_file_rather_than_crashing(self) -> None:
        self.install()
        self.local.write_bytes(b"\xe9\n")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not UTF-8", r.stdout)
        self.assertIn("first, since the installer refuses it", r.stdout)

    def test_a_dangling_local_symlink_stops_the_install_rather_than_reading_as_absent(self) -> None:
        """A configured local file that went missing must not silently drop its text."""
        self.local.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.local.symlink_to(self.local.parent / "missing-target.md")
        except OSError:
            self.skipTest("this host cannot create a symlink")
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is a link that leads to nothing", r.stderr)
        self.assertFalse(self.home.exists())

    def test_a_local_file_in_a_directory_that_cannot_be_entered_stops_with_a_message(self) -> None:
        """exists() raises there rather than answering, which would otherwise be a traceback."""
        if os.name != "posix" or os.geteuid() == 0:
            self.skipTest("needs a non-root POSIX user for a directory mode to deny access")
        locked = self.local.parent / "locked"
        locked.mkdir(parents=True)
        inner = locked / "local.md"
        inner.write_text("A constructed note.\n", encoding="utf-8")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(inner),
            AGENT_SAFETY_DIRTY_OVERRIDE="0",
            AGENT_SAFETY_CONTAINMENT_OVERRIDE="0",
        )
        r = subprocess.run(
            [sys.executable, str(INSTALL)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("cannot be read", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(self.home.exists())

    def assert_refused_with_nothing_changed(
        self, r: subprocess.CompletedProcess[str], reason: str
    ) -> None:
        """A refusal at the CLAUDE.md step leaves no hook, settings file, or stamp behind."""
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Nothing was installed", r.stderr)
        self.assertIn(reason, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse((self.home / "hooks").exists())
        self.assertFalse((self.home / "settings.json").exists())
        self.assertFalse(self.stamp.exists())

    def needs_posix_non_root(self) -> None:
        if os.name != "posix" or os.geteuid() == 0:
            self.skipTest("needs a non-root POSIX user for a file mode to deny access")

    def test_a_claude_md_that_is_a_directory_stops_the_install_with_nothing_changed(self) -> None:
        """The write would raise after the hooks and settings were already replaced."""
        self.md.mkdir(parents=True)
        self.assert_refused_with_nothing_changed(run(self.home), "is not a regular file")

    def test_a_claude_md_fifo_is_refused_rather_than_hanging_the_write(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("this host has no FIFOs")
        self.home.mkdir(parents=True)
        os.mkfifo(self.md)
        self.assert_refused_with_nothing_changed(run(self.home), "is not a regular file")

    def test_a_claude_md_link_to_a_device_is_refused_rather_than_written_into_nothing(self) -> None:
        if not os.path.exists(os.devnull) or os.name != "posix":
            self.skipTest("needs a POSIX null device")
        self.home.mkdir(parents=True)
        self.md.symlink_to(os.devnull)
        self.assert_refused_with_nothing_changed(run(self.home), "is not a regular file")

    def test_a_claude_md_dangling_symlink_stops_the_install_with_nothing_changed(self) -> None:
        """A dotfiles link whose repository is not cloned yet has nowhere to write."""
        self.home.mkdir(parents=True)
        try:
            self.md.symlink_to(self.home.parent / "not-cloned" / "CLAUDE.md")
        except OSError:
            self.skipTest("this host cannot create a symlink")
        self.assert_refused_with_nothing_changed(run(self.home), "could not be written")

    def test_a_claude_md_symlink_loop_stops_the_install_with_nothing_changed(self) -> None:
        self.home.mkdir(parents=True)
        try:
            self.md.symlink_to(self.md)
        except OSError:
            self.skipTest("this host cannot create a symlink")
        self.assert_refused_with_nothing_changed(run(self.home), str(self.md))

    def test_an_unreadable_claude_md_stops_the_install_with_nothing_changed(self) -> None:
        self.needs_posix_non_root()
        self.home.mkdir(parents=True)
        self.md.write_text("A constructed note.\n", encoding="utf-8")
        self.md.chmod(0)
        self.addCleanup(self.md.chmod, 0o644)
        self.assert_refused_with_nothing_changed(run(self.home), "cannot be read")

    def test_a_read_only_edited_claude_md_is_refused_without_piling_up_backups(self) -> None:
        """The open for writing fails first, so no refused re-run leaves a backup behind."""
        self.needs_posix_non_root()
        self.home.mkdir(parents=True)
        self.md.write_text("A constructed note.\n", encoding="utf-8")
        self.md.chmod(0o444)
        self.addCleanup(self.md.chmod, 0o644)
        for _ in range(2):
            r = run(self.home)
            self.assert_refused_with_nothing_changed(r, "could not be rewritten")
            self.assertNotIn("backed up at", r.stderr)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.md.read_text(encoding="utf-8"), "A constructed note.\n")

    def run_with_file_size_limit(self, limit: int) -> subprocess.CompletedProcess[str]:
        """Run the installer with writes capped at `limit` bytes, the way a full disk stops one."""
        try:
            import resource
        except ImportError:
            self.skipTest("needs POSIX resource limits")
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(self.local),
            AGENT_SAFETY_DIRTY_OVERRIDE="0",
            AGENT_SAFETY_CONTAINMENT_OVERRIDE="1",
        )
        return subprocess.run(
            [sys.executable, str(INSTALL)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
            timeout=120,
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit)),
        )

    def temps(self, directory: pathlib.Path | None = None) -> list[pathlib.Path]:
        """The temporary files a write left in `directory`, CLAUDE_HOME by default."""
        return sorted((directory or self.home).glob(".*.tmp"))

    def cut_short(self, interrupt: bool = False) -> contextlib.AbstractContextManager[object]:
        """`_write_all` writing part of its data, then failing as a full disk does, or as Ctrl-C does."""
        real_write_all = install._write_all

        def cut(fd: int, data: bytes) -> None:
            real_write_all(fd, data[:7])
            raise KeyboardInterrupt if interrupt else OSError(27, "constructed: file too large")

        return mock.patch.object(install, "_write_all", side_effect=cut)

    def run_main(self) -> tuple[int | signal.Signals, str]:
        """Run the installer in process, so a patched writer reaches it, and return its status and stderr."""
        env = {
            "CLAUDE_HOME": str(self.home),
            install.LOCAL_INSTRUCTIONS_ENV: str(self.local),
            "AGENT_SAFETY_DIRTY_OVERRIDE": "0",
            "AGENT_SAFETY_CONTAINMENT_OVERRIDE": "1",
        }
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["install.py"]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            status = install.main()
        return status, stderr.getvalue()

    def hand_edited(self) -> str:
        """Install, then edit CLAUDE.md by hand, and return the edited text."""
        self.install()
        edited = self.md.read_text(encoding="utf-8") + "\nA line added by hand.\n"
        self.md.write_text(edited, encoding="utf-8")
        return edited

    def test_a_write_cut_short_leaves_the_installed_file_whole(self) -> None:
        """The new content goes to a temporary file, so a full disk leaves the prior bytes in place."""
        self.install()
        before = self.md.read_bytes()
        self.assertGreater(len(before), 4096)
        self.local.write_text("A constructed note that changes the render.\n", encoding="utf-8")
        r = self.run_with_file_size_limit(4096)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("Nothing was installed", r.stderr)
        self.assertIn("could not be rewritten", r.stderr)
        self.assertEqual(self.md.read_bytes(), before)
        self.assertEqual(self.temps(), [])

    def test_a_write_cut_short_leaves_a_hand_edit_as_it_was_and_backs_nothing_up(self) -> None:
        """The backup runs only once the new content is whole, so a write that cannot finish leaves none."""
        self.home.mkdir(parents=True)
        self.md.write_text("A constructed note.\n", encoding="utf-8")
        r = self.run_with_file_size_limit(4096)
        self.assert_refused_with_nothing_changed(r, "could not be rewritten")
        self.assertNotIn("backed up at", r.stderr)
        self.assertEqual(self.md.read_text(encoding="utf-8"), "A constructed note.\n")
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.temps(), [])

    def test_a_write_cut_short_is_not_read_back_as_a_hand_edit(self) -> None:
        """The file still holds the last install's output, so neither the report nor the re-run calls it edited."""
        self.install()
        self.local.write_text("A constructed note that changes the render.\n", encoding="utf-8")
        r = self.run_with_file_size_limit(4096)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        report = run(self.home, "--report")
        self.assertEqual(report.returncode, 1, report.stdout + report.stderr)
        self.assertNotIn("was edited since the last install", report.stdout)
        self.install()
        self.assertEqual(self.backups(), [])
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_a_hand_edit_cut_short_is_kept_and_the_rerun_backs_it_up_once(self) -> None:
        edited = self.hand_edited()
        with self.cut_short():
            status, stderr = self.run_main()
        self.assertEqual(status, 1)
        self.assertIn("could not be rewritten", stderr)
        self.assertEqual(self.md.read_text(encoding="utf-8"), edited)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.temps(), [])
        self.install()
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.backups()[0].read_text(encoding="utf-8"), edited)

    def test_an_interrupted_install_leaves_a_hand_edit_and_no_backup_or_temporary_file(
        self,
    ) -> None:
        edited = self.hand_edited()
        with self.cut_short(interrupt=True):
            status, stderr = self.run_main()
        self.assertEqual(status, signal.SIGINT)
        self.assertIn("Interrupted by SIGINT", stderr)
        self.assertEqual(self.md.read_text(encoding="utf-8"), edited)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.temps(), [])

    def signalled_mid_write(
        self, signum: signal.Signals, dead_stderr: bool = False
    ) -> subprocess.CompletedProcess[str]:
        """Start the installer with its interpreter, signal it inside the CLAUDE.md write, and return the result.

        With `dead_stderr`, its stderr is a pipe whose reader is already gone, so every write there fails.
        """
        driver = (
            "import importlib.util, os, signal, sys, time\n"
            f"sys.argv = [{str(INSTALL)!r}]\n"
            f"spec = importlib.util.spec_from_file_location('install', {str(INSTALL)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "real_write_all = module._write_all\n"
            "def slow_write_all(fd, data):\n"
            "    real_write_all(fd, data[:7])\n"
            "    print('ready', flush=True)\n"
            "    time.sleep(30)\n"
            "module._write_all = slow_write_all\n"
            "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
            "status = module.main()\n"
            "if isinstance(status, signal.Signals):\n"
            "    module.reraise(status)\n"
            "sys.exit(status)\n"
        )
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(self.local),
            AGENT_SAFETY_DIRTY_OVERRIDE="0",
            AGENT_SAFETY_CONTAINMENT_OVERRIDE="1",
        )
        stderr_target = subprocess.PIPE
        if dead_stderr:
            reader, stderr_target = os.pipe()
            os.close(reader)
        try:
            process = subprocess.Popen(
                [sys.executable, "-c", driver],
                env=env,
                stdout=subprocess.PIPE,
                stderr=stderr_target,
                text=True,
                encoding="utf-8",
            )
        finally:
            if dead_stderr:
                os.close(stderr_target)
        # A child that stalls before it is ready is killed at the deadline, which ends the read below.
        deadline = threading.Timer(30, process.kill)
        deadline.start()
        try:
            assert process.stdout is not None
            # The installer prints its own progress first, and the line ends when the process does.
            lines = iter(process.stdout.readline, "")
            if "ready" not in (line.strip() for line in lines):
                process.kill()
                out, err = process.communicate(timeout=20)
                self.fail(
                    f"the writer never reported ready, status {process.returncode}\n{out}\n{err}"
                )
            deadline.cancel()
            time.sleep(0.2)
            process.send_signal(signum)
            out, err = process.communicate(timeout=20)
        finally:
            deadline.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
        return subprocess.CompletedProcess(process.args, process.returncode, out, err or "")

    def assert_signal_mid_write_leaves_the_hand_edit(self, signum: signal.Signals) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows cannot deliver SIGINT or SIGTERM to a script")
        edited = self.hand_edited()
        r = self.signalled_mid_write(signum)
        self.assertEqual(r.returncode, -signum, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn(f"Interrupted by {signal.Signals(signum).name}", r.stderr)
        self.assertEqual(self.md.read_text(encoding="utf-8"), edited)
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.temps(), [])

    def test_an_interrupt_during_a_hook_self_test_removes_every_staged_copy(self) -> None:
        real_run = subprocess.run

        def interrupted(command: list[str], *args: Any, **kwargs: Any) -> Any:
            if "--selftest" in command:
                raise KeyboardInterrupt
            return real_run(command, *args, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=interrupted):
            status, _stderr = self.run_main()
        self.assertEqual(status, signal.SIGINT)
        self.assertEqual(sorted((self.home / "hooks").glob("*.staged")), [])

    def test_a_hook_self_test_child_is_told_to_emit_utf8_whatever_the_parent_sets(self) -> None:
        real_run = subprocess.run
        seen: list[Any] = []

        def recording(command: list[str], *args: Any, **kwargs: Any) -> Any:
            if "--selftest" in command:
                seen.append(kwargs.get("env"))
            return real_run(command, *args, **kwargs)

        with (
            mock.patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}),
            mock.patch.object(subprocess, "run", side_effect=recording),
        ):
            self.run_main()
        self.assertTrue(seen)
        for env in seen:
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_a_signal_right_after_a_handler_is_registered_is_still_reported_by_name(self) -> None:
        real_signal = signal.signal

        def registering(signum: int, handler: SignalHandler) -> SignalHandler:
            previous = real_signal(signum, handler)
            if signum == signal.SIGTERM and handler is install.on_signal:
                install.on_signal(signum, None)
            return previous

        with mock.patch.object(signal, "signal", side_effect=registering):
            status, stderr = self.run_main()
        self.assertEqual(status, signal.SIGTERM)
        self.assertIn("Interrupted by SIGTERM", stderr)

    def test_a_sigint_mid_write_leaves_the_hand_edit_and_no_temporary_file(self) -> None:
        self.assert_signal_mid_write_leaves_the_hand_edit(signal.SIGINT)

    def test_a_sigterm_mid_write_leaves_the_hand_edit_and_no_temporary_file(self) -> None:
        self.assert_signal_mid_write_leaves_the_hand_edit(signal.SIGTERM)

    def test_a_dead_stderr_pipe_still_ends_the_installer_by_the_signal(self) -> None:
        """A Ctrl-C that also ended the reader of `2>&1 | tee log` fails the interrupt line's write.

        Unsuppressed, that write raises out of the handler, and the installer exits with a status rather than by the signal.
        """
        if sys.platform == "win32":
            self.skipTest("Windows cannot deliver SIGINT or SIGTERM to a script")
        edited = self.hand_edited()
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                r = self.signalled_mid_write(signum, dead_stderr=True)
                self.assertEqual(r.returncode, -signum, r.stdout)
                self.assertEqual(self.md.read_text(encoding="utf-8"), edited)
                self.assertEqual(self.temps(), [])

    def test_an_interrupted_write_leaves_the_prior_file_intact_and_no_temporary_file(self) -> None:
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"A constructed prior file.\n")
        with self.cut_short(interrupt=True), self.assertRaises(KeyboardInterrupt):
            install.write_regular_file(self.md, b"A constructed new file.\n")
        self.assertEqual(self.md.read_bytes(), b"A constructed prior file.\n")
        self.assertEqual(self.temps(), [])

    def linked_claude_md(self) -> tuple[str, pathlib.Path]:
        """CLAUDE.md as a relative link to a file in a dotfiles directory, returned as (link text, target)."""
        self.home.mkdir(parents=True)
        dotfiles = self.home.parent / "dotfiles"
        dotfiles.mkdir()
        target = dotfiles / "CLAUDE.md"
        target.write_bytes(b"A constructed prior file.\n")
        link = os.path.join("..", "dotfiles", "CLAUDE.md")
        try:
            self.md.symlink_to(link)
        except OSError:
            self.skipTest("this host cannot create a symlink")
        return link, target

    def test_an_interrupted_write_through_a_link_keeps_the_link_and_its_target(self) -> None:
        link, target = self.linked_claude_md()
        with self.cut_short(interrupt=True), self.assertRaises(KeyboardInterrupt):
            install.write_regular_file(self.md, b"A constructed new file.\n")
        self.assertEqual(os.readlink(self.md), link)
        self.assertEqual(target.read_bytes(), b"A constructed prior file.\n")
        self.assertEqual(self.temps(target.parent), [])
        self.assertEqual(self.temps(), [])

    def test_a_write_through_a_link_replaces_its_target_and_keeps_the_link(self) -> None:
        """The temporary file goes beside the link's target, so the swap replaces the target, not the link."""
        link, target = self.linked_claude_md()
        install.write_regular_file(self.md, b"A constructed new file.\n")
        self.assertEqual(os.readlink(self.md), link)
        self.assertEqual(target.read_bytes(), b"A constructed new file.\n")
        self.assertEqual(self.temps(target.parent), [])
        self.assertEqual(self.temps(), [])

    def test_a_rewritten_file_keeps_its_permission_bits(self) -> None:
        if os.name != "posix":
            self.skipTest("only POSIX carries the permission bits a swap could lose")
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"A constructed prior file.\n")
        self.md.chmod(0o600)
        install.write_regular_file(self.md, b"A constructed new file.\n")
        self.assertEqual(self.md.stat().st_mode & 0o777, 0o600)

    def test_a_failed_write_leaves_a_found_file_unchanged(self) -> None:
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        with self.cut_short(), self.assertRaisesRegex(OSError, "file too large"):
            install.write_regular_file(self.md, b"new\n")
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])

    def test_a_failed_write_leaves_an_absent_file_absent(self) -> None:
        self.home.mkdir(parents=True)
        with self.cut_short(), self.assertRaisesRegex(OSError, "file too large"):
            install.write_regular_file(self.md, b"new\n")
        self.assertFalse(os.path.lexists(self.md))
        self.assertEqual(self.temps(), [])

    def test_a_created_claude_md_cut_short_leaves_nothing_to_move_aside(self) -> None:
        """Nothing was made at the path, so the message asks for no move."""
        self.home.mkdir(parents=True)
        r = self.run_with_file_size_limit(4096)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("could not be written (", r.stderr)
        self.assertNotIn("move the file aside", r.stderr)
        self.assertFalse(os.path.lexists(self.md))
        self.assertEqual(self.temps(), [])

    def test_an_interrupt_stays_an_interrupt_when_the_temporary_file_cannot_be_removed(
        self,
    ) -> None:
        self.home.mkdir(parents=True)
        with (
            self.cut_short(interrupt=True),
            mock.patch.object(os, "unlink", side_effect=PermissionError(13, "in use")),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.write_regular_file(self.md, b"new\n")
        self.assertFalse(os.path.lexists(self.md))

    def test_a_temporary_file_that_cannot_be_removed_is_named(self) -> None:
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        in_use = PermissionError(13, "constructed: in use")
        with (
            self.cut_short(),
            mock.patch.object(os, "unlink", side_effect=in_use),
            self.assertRaisesRegex(OSError, "file too large, and the temporary file") as caught,
        ):
            install.write_regular_file(self.md, b"new\n")
        [left] = self.temps()
        self.assertIn(str(left), str(caught.exception))
        self.assertEqual(self.md.read_bytes(), b"prior\n")

    def after_close(
        self, action: Callable[[], object]
    ) -> contextlib.AbstractContextManager[object]:
        """os.close that runs `action` once the descriptor is closed, where a cleanup next reads the path.

        Run after the close rather than during the write, since Windows refuses to replace or remove
        a file this process still holds open.
        """
        real_close = os.close
        pending = [action]

        def closing(fd: int) -> None:
            real_close(fd)
            while pending:
                pending.pop()()

        return mock.patch.object(os, "close", side_effect=closing)

    def test_a_temporary_file_already_gone_leaves_the_write_error_alone(self) -> None:
        """Something else removed it first, so there is no leftover to name."""
        self.home.mkdir(parents=True)

        def remove() -> None:
            for temp in self.temps():
                temp.unlink()

        with (
            self.cut_short(),
            self.after_close(remove),
            self.assertRaises(OSError) as caught,
        ):
            install.write_regular_file(self.md, b"new\n")
        self.assertIn("file too large", str(caught.exception))
        self.assertNotIn("could not be removed", str(caught.exception))

    def test_a_failed_write_keeps_a_file_put_at_the_temporary_path_meanwhile(self) -> None:
        """Another writer's file at that path is not the one this call created, so it stays."""
        self.home.mkdir(parents=True)
        other = self.home / "other"

        def replaced() -> None:
            [temp] = self.temps()
            other.write_bytes(b"another writer's file\n")
            os.replace(other, temp)

        with (
            self.cut_short(),
            self.after_close(replaced),
            self.assertRaisesRegex(OSError, "is no longer the file this run created"),
        ):
            install.write_regular_file(self.md, b"new\n")
        [temp] = self.temps()
        self.assertEqual(temp.read_bytes(), b"another writer's file\n")
        self.assertFalse(os.path.lexists(self.md))

    def test_a_temporary_file_that_cannot_be_identified_is_left_and_named(self) -> None:
        """Without its identity, the file at that path may not be this call's, so it is not removed."""
        self.home.mkdir(parents=True)
        with (
            mock.patch.object(os, "fstat", side_effect=OSError(5, "constructed: I/O error")),
            self.assertRaisesRegex(OSError, "could not be identified"),
        ):
            install.write_regular_file(self.md, b"new\n")
        self.assertFalse(os.path.lexists(self.md))
        self.assertEqual(len(self.temps()), 1)

    def test_a_read_only_claude_md_that_is_current_still_installs_and_reports_current(self) -> None:
        """Nothing would change, so the file is not written and its mode does not matter."""
        self.needs_posix_non_root()
        self.install()
        self.md.chmod(0o444)
        self.addCleanup(self.md.chmod, 0o644)
        r = self.install()
        self.assertIn("(already current)", r.stdout)
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_a_symlinked_claude_md_installs_through_the_link(self) -> None:
        """The dotfiles case: the link stays a link and the kit lands in its target."""
        self.home.mkdir(parents=True)
        target = self.home.parent / "dotfiles-CLAUDE.md"
        try:
            self.md.symlink_to(target)
        except OSError:
            self.skipTest("this host cannot create a symlink")
        target.write_text("", encoding="utf-8")
        self.install()
        self.assertTrue(self.md.is_symlink())
        self.assertIn("agent-safety", target.read_text(encoding="utf-8"))
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_the_report_on_a_claude_md_directory_names_it_rather_than_crashing(self) -> None:
        self.install()
        self.md.unlink()
        self.md.mkdir()
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("exists but is not a readable regular file", r.stdout)
        self.assertIn("move it aside first", r.stdout)

    def test_the_report_on_an_unreadable_claude_md_gives_a_verdict_rather_than_crashing(
        self,
    ) -> None:
        self.needs_posix_non_root()
        self.install()
        self.md.chmod(0)
        self.addCleanup(self.md.chmod, 0o644)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("exists but is not a readable regular file", r.stdout)

    def test_a_stamp_failing_its_shape_check_does_not_vouch_for_the_file(self) -> None:
        """A hand-edited stamp could otherwise carry a digest that skips the backup."""
        self.install()
        edited = self.md.read_text(encoding="utf-8") + "\nA line added by hand.\n"
        self.md.write_text(edited, encoding="utf-8")
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["instructionsDigest"] = install.text_digest(edited)
        stamp["stampVersion"] = "not an int"
        self.stamp.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        self.install()
        self.assertEqual(len(self.backups()), 1)

    def test_reading_a_directory_closes_its_descriptor(self) -> None:
        """fdopen raised on a directory without closing the descriptor it was handed."""
        if os.name != "posix":
            self.skipTest("only POSIX opens a directory for reading")
        self.home.mkdir(parents=True)
        opened = []
        real_open = os.open

        def spy(path: str | os.PathLike[str], flags: int, *rest: int) -> int:
            fd = real_open(path, flags, *rest)
            opened.append(fd)
            return fd

        with mock.patch.object(os, "open", side_effect=spy):
            self.assertIsNone(install.read_regular_file(self.home))
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def failing_close(self, skip: int) -> contextlib.AbstractContextManager[object]:
        """os.close that closes the descriptor and then reports a quota error, as NFS can, past the first `skip` calls."""
        real_close = os.close
        calls = []

        def failing(fd: int) -> None:
            real_close(fd)
            calls.append(fd)
            if len(calls) > skip:
                raise OSError(122, "constructed: disk quota exceeded")

        return mock.patch.object(os, "close", side_effect=failing)

    def test_a_failed_close_after_the_write_leaves_the_target_unchanged(self) -> None:
        """The temporary file may be short, so it is removed rather than swapped in."""
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        with self.failing_close(skip=1), self.assertRaisesRegex(OSError, "disk quota exceeded"):
            install.write_regular_file(self.md, b"new\n")
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])

    def test_a_failed_close_does_not_replace_the_write_error(self) -> None:
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        with (
            self.failing_close(skip=1),
            self.cut_short(),
            self.assertRaisesRegex(OSError, "file too large"),
        ):
            install.write_regular_file(self.md, b"new\n")
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])

    def test_an_interrupt_stays_an_interrupt_when_the_close_also_fails(self) -> None:
        """A failed close is reported only for an error, so an interrupt is never turned into one."""
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        with (
            self.failing_close(skip=1),
            self.cut_short(interrupt=True),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.write_regular_file(self.md, b"new\n")
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])

    def test_a_failed_swap_leaves_the_target_unchanged_and_keeps_its_backup(self) -> None:
        """`os.replace` fails as a whole, most plausibly on Windows where another process holds the file open."""
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        backups = []
        in_use = PermissionError(13, "constructed: in use")
        with (
            mock.patch.object(os, "replace", side_effect=in_use),
            self.assertRaisesRegex(OSError, "in use"),
        ):
            install.write_regular_file(
                self.md,
                b"new\n",
                before=lambda: backups.append(install.write_backup(self.md, b"prior\n")),
            )
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])
        self.assertEqual(backups[0].read_bytes(), b"prior\n")

    def test_a_refused_backup_leaves_the_target_unchanged(self) -> None:
        self.home.mkdir(parents=True)
        self.md.write_bytes(b"prior\n")
        refused = OSError(13, "constructed: backup refused")
        with self.assertRaisesRegex(OSError, "backup refused"):
            install.write_regular_file(self.md, b"new\n", before=mock.Mock(side_effect=refused))
        self.assertEqual(self.md.read_bytes(), b"prior\n")
        self.assertEqual(self.temps(), [])

    def test_a_local_path_under_a_file_is_refused_rather_than_skipped(self) -> None:
        """An XDG_CONFIG_HOME pointing at a file must not drop the configured local text."""
        if os.name != "posix":
            self.skipTest(
                "Windows raises FileNotFoundError for a file parent, so it reads as absent"
            )
        parent = self.home.parent / "a-file-not-a-directory"
        parent.write_text("", encoding="utf-8")
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(parent / "local.md"),
            AGENT_SAFETY_DIRTY_OVERRIDE="0",
            AGENT_SAFETY_CONTAINMENT_OVERRIDE="0",
        )
        r = subprocess.run(
            [sys.executable, str(INSTALL)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("cannot be read", r.stderr)
        self.assertFalse(self.home.exists())

    def test_a_local_fifo_is_refused_rather_than_blocking_the_read(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("this host has no FIFOs")
        self.local.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(self.local)
        # Bounded, so a regression fails the case rather than hanging the suite.
        r = run(self.home, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not a regular file", r.stderr)
        self.assertFalse(self.home.exists())

    def test_the_report_names_a_local_fifo_rather_than_blocking(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("this host has no FIFOs")
        self.install()
        os.mkfifo(self.local)
        r = run(self.home, "--report", timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not a regular file", r.stdout)

    def replace_with_fifo(self, path: pathlib.Path) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("this host has no FIFOs")
        path.unlink()
        os.mkfifo(path)

    def test_a_settings_fifo_is_refused_rather_than_hanging_the_install_or_report(self) -> None:
        self.install()
        self.replace_with_fifo(self.home / "settings.json")
        r = run(self.home, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not a regular file", r.stderr)
        r = run(self.home, "--report", timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("settings.json is not a regular file", r.stdout)

    def test_a_stamp_fifo_is_refused_rather_than_hanging_the_install_or_report(self) -> None:
        self.install()
        self.replace_with_fifo(self.stamp)
        r = run(self.home, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the stamp could not be written", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        r = run(self.home, "--report", timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("is not a regular file", r.stderr)

    def test_a_deployed_hook_fifo_reads_as_not_installed_rather_than_hanging_the_report(
        self,
    ) -> None:
        self.install()
        self.replace_with_fifo(self.home / "hooks" / install.DEPLOYED_HOOKS[0])
        r = run(self.home, "--report", timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("missing or unreadable", r.stdout)

    def test_a_settings_file_that_is_not_utf8_is_refused_rather_than_crashing(self) -> None:
        self.home.mkdir(parents=True)
        (self.home / "settings.json").write_bytes(b'{"note": "\xff"}\n')
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("settings.json cannot be read", r.stderr)

    def test_a_local_path_under_a_file_is_refused_where_lstat_reports_it_missing(self) -> None:
        """Windows raises FileNotFoundError for a file parent, so the nearest existing ancestor decides."""
        parent = self.home.parent / "a-file-not-a-directory"
        parent.write_text("", encoding="utf-8")
        missing = FileNotFoundError("constructed: the system cannot find the path specified")
        with mock.patch.object(os, "lstat", side_effect=missing):
            text, problem = install.read_local_instructions(parent / "local.md")
        self.assertEqual(text, "")
        assert problem is not None
        self.assertIn("is not a directory", problem)

    def test_a_local_path_in_a_missing_directory_still_reads_as_absent(self) -> None:
        """The ancestor walk passes over missing directories to the one that exists."""
        missing = self.home.parent / "not-created" / "nested" / "local.md"
        self.assertEqual(install.read_local_instructions(missing), ("", None))

    def test_a_local_path_that_cannot_be_read_says_so_rather_than_blaming_the_encoding(
        self,
    ) -> None:
        self.local.mkdir(parents=True)
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, "is not a regular file|cannot be read")
        self.assertNotIn("UTF-8", r.stderr)

    def test_the_install_stamps_the_digest_it_rendered(self) -> None:
        """main() must hand build_stamp the rendered digest, or the stamp re-reads the file."""
        self.local.write_text("A constructed note.\n", encoding="utf-8")
        env = {
            "CLAUDE_HOME": str(self.home),
            install.LOCAL_INSTRUCTIONS_ENV: str(self.local),
            "AGENT_SAFETY_DIRTY_OVERRIDE": "0",
            "AGENT_SAFETY_CONTAINMENT_OVERRIDE": "0",
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["install.py"]),
            mock.patch.object(install, "build_stamp", wraps=install.build_stamp) as spy,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(install.main(), 0)
        expected = install.text_digest(
            install.render_instructions(self.local.absolute(), "A constructed note.")
        )
        self.assertEqual(spy.call_args.args[2], expected)

    def test_the_stamp_records_the_rendered_digest_rather_than_rereading_the_file(self) -> None:
        """A write between the install's own write and the stamp must not be vouched for."""
        self.home.mkdir(parents=True)
        self.md.write_text("written by something else after the install\n", encoding="utf-8")
        stamp = install.build_stamp(self.home, "2026-01-01T00:00:00Z", "rendereddigest00")
        self.assertEqual(stamp["instructionsDigest"], "rendereddigest00")


class TestInterruptExit(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `main` installs its handler for both signals."""
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        install.received.clear()
        self.addCleanup(install.received.clear)
        self.module = main_as_run(install)

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class TestLocalInstructionsPath(unittest.TestCase):
    def test_a_relative_xdg_config_home_is_ignored(self) -> None:
        """The XDG spec treats a relative value as unset, so the file cannot depend on the cwd."""
        env = {"XDG_CONFIG_HOME": "relative/config"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop(install.LOCAL_INSTRUCTIONS_ENV, None)
            path = install.local_instructions_path()
        self.assertEqual(path, pathlib.Path.home() / ".config" / "agent-fleet" / "local.md")

    def test_an_absolute_xdg_config_home_is_honored(self) -> None:
        root = pathlib.Path(tempfile.gettempdir()).resolve() / "xdg-case"
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root)}, clear=False):
            os.environ.pop(install.LOCAL_INSTRUCTIONS_ENV, None)
            path = install.local_instructions_path()
        self.assertEqual(path, root / "agent-fleet" / "local.md")

    def test_a_relative_override_resolves_to_an_absolute_path(self) -> None:
        with mock.patch.dict(os.environ, {install.LOCAL_INSTRUCTIONS_ENV: "local.md"}):
            path = install.local_instructions_path()
        self.assertTrue(path.is_absolute())


class TestDuplicateBlocks(StampCase):
    def test_a_duplicated_block_is_not_reported_as_present(self) -> None:
        """Two blocks mean the second silently governs, and naming the first hides that."""
        self.install()
        text = self.md.read_text(encoding="utf-8")
        match = re.search(
            r"<!-- agent-safety v1 start -->.*?<!-- agent-safety v1 end -->", text, re.DOTALL
        )
        assert match is not None
        block = match.group(0)
        self.md.write_text(text + "\n" + block + "\n", encoding="utf-8")
        self.assertNotIn("agent-safety", install.blocks_present(self.md))

    def test_a_duplicated_block_reports_stale_rather_than_current(self) -> None:
        self.install()
        text = self.md.read_text(encoding="utf-8")
        match = re.search(
            r"<!-- agent-safety v1 start -->.*?<!-- agent-safety v1 end -->", text, re.DOTALL
        )
        assert match is not None
        block = match.group(0)
        self.md.write_text(text + "\n" + block + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


class TestDegradedEnvironments(StampCase):
    def test_a_host_without_git_stamps_rather_than_crashing(self) -> None:
        """A tarball install on a minimal host has no git, which is normal rather than an error."""
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(local_file(self.home)),
            PATH="",
        )
        r = subprocess.run(
            [sys.executable, str(INSTALL)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        self.assertEqual(stamp["source"]["vcs"], "none")

    def test_a_stamp_missing_required_keys_gives_a_verdict_rather_than_a_traceback(self) -> None:
        self.install()
        self.stamp.write_text(json.dumps({"stampVersion": 1}) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2)
        self.assertIn("missing", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_stamp_holding_invalid_utf8_gives_a_verdict_rather_than_a_traceback(self) -> None:
        """A partial write leaves bytes no decoder accepts, which raises before JSON is reached."""
        self.install()
        self.stamp.write_bytes(b'{"host": "\xff\xfe not utf-8"}')
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("unreadable", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_settings_holding_invalid_utf8_reports_stale_rather_than_a_traceback(self) -> None:
        """The registration read has the same shape and needed the same widening."""
        self.install()
        (self.home / "settings.json").write_bytes(b'{"hooks": "\xff\xfe"}')
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_stamp_holding_a_non_object_gives_a_verdict_rather_than_a_traceback(self) -> None:
        self.install()
        self.stamp.write_text("[]\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_every_required_key_holding_the_wrong_type_gives_a_verdict(self) -> None:
        """Presence is not shape. Each of these carries every key and crashes a key-only check."""
        self.install()
        good = json.loads(self.stamp.read_text(encoding="utf-8"))
        for key, bad in (
            ("host", "server"),
            ("source", "git"),
            ("payloadDigest", 12),
            ("blocks", ["agent-safety"]),
            ("installedUtc", None),
        ):
            with self.subTest(key=key):
                broken = dict(good, **{key: bad})
                self.stamp.write_text(json.dumps(broken) + "\n", encoding="utf-8")
                r = run(self.home, "--report")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(key, r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_the_formatter_stays_printable_on_a_stamp_the_validator_would_reject(self) -> None:
        """Belt and braces: a formatter that raises turns a verdict into the crash it reports on."""
        broken: dict[str, Any]
        for broken in (
            {},
            {"host": None, "source": None},
            {"host": {}, "source": {}, "blocks": None},
            {"host": {"hostname": "h"}, "source": {"commit": 12345}},
        ):
            with self.subTest(stamp=broken):
                self.assertIsInstance(install.stamp_line(broken), str)


class TestRegistration(StampCase):
    """Correct bytes on disk are not a running guard. These are the inert-kit cases."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"AGENT_SAFETY_CONTAINMENT_OVERRIDE": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _settings(self) -> Any:
        return json.loads((self.home / "settings.json").read_text(encoding="utf-8"))

    def _write(self, data: object) -> None:
        (self.home / "settings.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )

    def test_an_unregistered_hook_reports_stale_rather_than_current(self) -> None:
        """Every byte is correct and the guard never runs, which every other check calls fine."""
        self.install()
        data = self._settings()
        data["hooks"]["PreToolUse"] = []
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("never runs", r.stdout)

    def test_a_removed_permission_rule_reports_stale(self) -> None:
        self.install()
        data = self._settings()
        data["permissions"]["allow"] = []
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("permission rule", r.stdout)

    def test_the_instruction_files_setting_is_written_under_both_plugin_ids(self) -> None:
        """A version before 2.1.285 reads only the older ID, so writing the newer alone sets nothing there."""
        r = self.install()
        configs = self._settings()["pluginConfigs"]
        self.assertEqual(
            {
                p: configs[p]["options"]["instructionFiles"]
                for p in install.INSTRUCTION_FILES_PLUGINS
            },
            dict.fromkeys(install.INSTRUCTION_FILES_PLUGINS, "claude-md-and-agents-md"),
        )
        self.assertIn("instructionFiles claude-md-and-agents-md: set", r.stdout)
        again = self.install()
        self.assertIn("instructionFiles claude-md-and-agents-md: already current", again.stdout)

    def test_the_instruction_files_setting_keeps_the_plugins_other_entries(self) -> None:
        self.home.mkdir(parents=True)
        self._write(
            {
                "pluginConfigs": {
                    "agents-md@builtin": {"options": {"instructionFiles": "claude-md", "x": 1}},
                    "other@builtin": {"options": {"y": 2}},
                }
            }
        )
        r = self.install()
        configs = self._settings()["pluginConfigs"]
        self.assertEqual(
            configs["agents-md@builtin"]["options"],
            {"instructionFiles": "claude-md-and-agents-md", "x": 1},
        )
        self.assertEqual(configs["other@builtin"], {"options": {"y": 2}})
        self.assertIn("changed from 'claude-md'", r.stdout)

    def test_a_changed_instruction_files_setting_reports_stale(self) -> None:
        for plugin in install.INSTRUCTION_FILES_PLUGINS:
            with self.subTest(plugin=plugin):
                self.install()
                data = self._settings()
                data["pluginConfigs"][plugin]["options"]["instructionFiles"] = "claude-md"
                self._write(data)
                r = run(self.home, "--report")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"pluginConfigs.{plugin}.options.instructionFiles is", r.stdout)

    def test_a_misshapen_plugin_configs_is_refused_and_left_unchanged(self) -> None:
        shape: dict[str, Any]
        for shape in (
            {"pluginConfigs": []},
            {"pluginConfigs": {"agents-md@builtin": "x"}},
            {"pluginConfigs": {"cc-plugin-agents-md@builtin": {"options": None}}},
        ):
            with self.subTest(shape=shape):
                self.home.mkdir(parents=True, exist_ok=True)
                self._write(shape)
                r = run(self.home)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("is required", r.stderr)
                self.assertEqual(self._settings(), shape)

    def test_a_host_installed_before_the_setting_reports_it_absent(self) -> None:
        """Every host the kit already reached has no pluginConfigs, so this is the first report each one prints."""
        self.install()
        data = self._settings()
        del data["pluginConfigs"]
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for plugin in install.INSTRUCTION_FILES_PLUGINS:
            self.assertIn(
                f"pluginConfigs.{plugin}.options.instructionFiles is absent rather than "
                "claude-md-and-agents-md",
                r.stdout,
            )

    def test_a_misshapen_plugin_configs_reports_the_refusal_rather_than_an_absence(self) -> None:
        self.install()
        data = self._settings()
        data["pluginConfigs"]["agents-md@builtin"]["options"] = "x"
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("pluginConfigs.agents-md@builtin.options` as str", r.stdout)
        self.assertIn("a re-run refuses the file", r.stdout)
        self.assertNotIn("is absent rather than", r.stdout)

    def test_the_session_link_is_turned_off_and_no_other_attribution_key_is_written(self) -> None:
        """`commit` and `pr` stay at Claude Code's defaults, which an absent key is."""
        r = self.install()
        self.assertEqual(self._settings()["attribution"], {"sessionUrl": False})
        self.assertIn("attribution.sessionUrl false: set", r.stdout)
        again = self.install()
        self.assertIn("attribution.sessionUrl is false: already current", again.stdout)
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_the_session_link_setting_keeps_the_hosts_own_attribution_keys(self) -> None:
        self.home.mkdir(parents=True)
        own = {"commit": "Example trailer", "pr": ""}
        self._write({"attribution": dict(own)})
        self.install()
        self.assertEqual(self._settings()["attribution"], {**own, "sessionUrl": False})

    def test_a_session_link_setting_the_host_made_is_left_as_it_stands(self) -> None:
        for held in (True, "yes", None):
            with self.subTest(held=held):
                self.home.mkdir(parents=True, exist_ok=True)
                self._write({"attribution": {"sessionUrl": held, "commit": "x"}})
                r = self.install()
                self.assertEqual(
                    self._settings()["attribution"], {"sessionUrl": held, "commit": "x"}
                )
                self.assertIn(f"attribution.sessionUrl is {held!r}, which this host set", r.stdout)
                report = run(self.home, "--report")
                self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
                self.assertIn(f"WARNING: attribution.sessionUrl is {held!r}.", report.stdout)
                self.assertNotIn("STALE", report.stdout)

    def test_the_report_warns_of_a_session_link_the_host_leaves_on_without_a_verdict_change(
        self,
    ) -> None:
        """A host `true` is left in place and warned of, the verdict stays CURRENT, and `false` draws no warning."""
        for data, warns in (
            ({"attribution": {"sessionUrl": True}}, True),
            ({"attribution": True}, True),
            ({"attribution": False}, False),
            ({"attribution": {"sessionUrl": False}}, False),
        ):
            with self.subTest(data=data):
                self.home.mkdir(parents=True, exist_ok=True)
                self._write(data)
                self.install()
                self.assertEqual(self._settings()["attribution"], data["attribution"])
                report = run(self.home, "--report")
                self.assertEqual(report.returncode, 0, report.stdout)
                self.assertIn("CURRENT", report.stdout)
                self.assertEqual("WARNING:" in report.stdout, warns, report.stdout)
                if warns:
                    self.assertLess(report.stdout.index("WARNING:"), report.stdout.index("CURRENT"))

    def test_the_session_link_warning_precedes_stale_and_never_follows_a_missing_stamp(
        self,
    ) -> None:
        self.install()
        data = self._settings()
        data["attribution"] = {"sessionUrl": True}
        data["pluginConfigs"]["agents-md@builtin"]["options"]["instructionFiles"] = "other"
        self._write(data)
        stale = run(self.home, "--report")
        self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
        self.assertLess(stale.stdout.index("WARNING:"), stale.stdout.index("STALE:"))
        self.stamp.unlink()
        bare = run(self.home, "--report")
        self.assertEqual(bare.returncode, 2, bare.stdout + bare.stderr)
        self.assertNotIn("WARNING:", bare.stdout + bare.stderr)

    def test_a_non_object_attribution_is_left_as_it_stands(self) -> None:
        """The key is the host's own, so the install goes ahead without it rather than refusing the file.

        Claude Code reads `false` as every attribution hidden, so that one already turns the link off.
        """
        for held, words, foreign in (
            (False, "attribution is false, which hides every attribution", False),
            (True, "attribution is true, which Claude Code reads as the key left out", True),
            ([], "attribution holds list", True),
            ("x", "attribution holds str", True),
            (None, "attribution holds NoneType", True),
        ):
            with self.subTest(held=held):
                self.home.mkdir(parents=True, exist_ok=True)
                self._write({"attribution": held})
                r = self.install()
                self.assertEqual(self._settings()["attribution"], held)
                self.assertIn(words, r.stdout)
                self.assertIn("which this host set" if foreign else "already current", r.stdout)
                report = run(self.home, "--report")
                self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
                self.assertEqual("WARNING: attribution" in report.stdout, foreign)

    def test_a_host_installed_before_the_session_link_setting_reports_it_absent(self) -> None:
        for strip in ("attribution", "sessionUrl"):
            with self.subTest(strip=strip):
                self.install()
                data = self._settings()
                if strip == "attribution":
                    del data["attribution"]
                else:
                    data["attribution"] = {"commit": "x"}
                self._write(data)
                r = run(self.home, "--report")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("attribution.sessionUrl is absent rather than false", r.stdout)
                self.install()
                self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_a_duplicated_hook_registration_reports_stale(self) -> None:
        self.install()
        data = self._settings()
        group = data["hooks"]["PreToolUse"][0]
        group["hooks"].append(dict(group["hooks"][0]))
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("more than once", r.stdout)

    def test_a_deleted_settings_file_reports_stale_rather_than_crashing(self) -> None:
        self.install()
        (self.home / "settings.json").unlink()
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_the_sweep_is_deployed_and_registered_once(self) -> None:
        """A second hook is a second chance to install the bytes and wire up nothing."""
        self.install()
        self.assertTrue((self.home / "hooks" / install.SWEEP_NAME).is_file())
        groups = self._settings()["hooks"]["SessionEnd"]
        entries = [
            h for g in groups for h in g.get("hooks", []) if install.SWEEP_STEM in entry_text(h)
        ]
        self.assertEqual(len(entries), 1)
        # A SessionEnd hook's own budget is 1.5s, and only a declared per-hook timeout raises it.
        self.assertEqual(entries[0]["timeout"], install.SWEEP_TIMEOUT_SECONDS)

    def test_the_sweep_group_carries_no_matcher(self) -> None:
        """A matcher could narrow SessionEnd to some exit reasons, and a quit is not the only one."""
        self.install()
        groups = self._settings()["hooks"]["SessionEnd"]
        owning = [
            g
            for g in groups
            if any(install.SWEEP_STEM in entry_text(h) for h in g.get("hooks", []))
        ]
        self.assertEqual(len(owning), 1)
        self.assertNotIn("matcher", owning[0])

    def test_reinstalling_does_not_duplicate_the_sweep(self) -> None:
        self.install()
        self.install()
        groups = self._settings()["hooks"]["SessionEnd"]
        entries = [
            h for g in groups for h in g.get("hooks", []) if install.SWEEP_STEM in entry_text(h)
        ]
        self.assertEqual(len(entries), 1)

    def test_reinstalling_reuses_a_sweep_group_covering_every_reason(self) -> None:
        """`*` and `""` cover every reason the same as absent.
        So reinstalling must reuse that group
        rather than read only the matcherless shape and leave a second, empty one behind."""
        self.install()
        for matcher in ("*", ""):
            with self.subTest(matcher=matcher):
                data = self._settings()
                data["hooks"]["SessionEnd"][0]["matcher"] = matcher
                self._write(data)
                self.install()
                groups = self._settings()["hooks"]["SessionEnd"]
                owning = [
                    g
                    for g in groups
                    if any(install.SWEEP_STEM in entry_text(h) for h in g.get("hooks", []))
                ]
                self.assertEqual(len(owning), 1, groups)
                self.assertEqual(owning[0].get("matcher"), matcher)

    def test_a_wrong_hooks_shape_is_reported_as_itself(self) -> None:
        """Iterating a dict yields keys and a string yields characters.
        So a wrong shape read as
        zero registrations and sent a reader to the wrong fix."""
        self.install()
        for shape, expected in (
            ({"SessionEnd": {"a": 1}}, "`hooks.SessionEnd` as dict"),
            ({"PreToolUse": "nope"}, "`hooks.PreToolUse` as str"),
            ({"Stop": "nope"}, "`hooks.Stop` as str"),
            ("nope", "`hooks` as str"),
        ):
            data = self._settings()
            data["hooks"] = shape
            self._write(data)
            problems = install.registration_problems(self.home)
            self.assertTrue(
                any(expected in p for p in problems),
                f"{shape!r} reported {problems!r} rather than naming the shape",
            )

    def test_a_wrong_hooks_type_is_reported_once_rather_than_per_event(self) -> None:
        self.install()
        data = self._settings()
        data["hooks"] = "nope"
        self._write(data)
        problems = install.registration_problems(self.home)
        self.assertEqual(len([p for p in problems if "`hooks` as str" in p]), 1, problems)

    def test_a_decoy_command_naming_the_sweep_is_not_a_registration(self) -> None:
        """Matching any command containing the sweep's name let a decoy report a machine current.

        Each shape asserts the problem it should raise rather than that it raised one.
        That is because a second and false "not registered" line satisfied a bare truthiness check by itself.
        """
        self.install()
        good = self._settings()["hooks"]["SessionEnd"][0]["hooks"][0]
        for label, entry, expected in (
            (
                "decoy",
                {"type": "command", "command": "echo /tmp/stray-process-sweep.py"},
                "does not run the deployed one",
            ),
            ("timeout", dict(good, timeout=1), "carries timeout 1"),
            ("type", dict(good, type="prompt"), "does not run the deployed one"),
        ):
            with self.subTest(shape=label):
                data = self._settings()
                data["hooks"]["SessionEnd"] = [{"hooks": [entry]}]
                self._write(data)
                problems = install.registration_problems(self.home)
                self.assertTrue(
                    any(expected in p for p in problems),
                    f"{label} shape reported {problems!r} rather than naming its own defect",
                )

    def test_an_entry_with_a_defect_is_not_also_reported_absent(self) -> None:
        """Counting only the sound entries added "the guard never runs" under every other problem."""
        self.install()
        data = self._settings()
        data["hooks"]["SessionEnd"][0]["hooks"][0]["type"] = "prompt"
        data["hooks"]["PreToolUse"][0]["matcher"] = "Edit"
        self._write(data)
        problems = install.registration_problems(self.home)
        sweep_defect = "a SessionEnd entry names the sweep but does not run the deployed one"
        matcher_defect = "so that group never fires"
        self.assertTrue(
            any(sweep_defect in p for p in problems),
            f"the planted SessionEnd type defect was not reported: {problems!r}",
        )
        self.assertTrue(
            any(matcher_defect in p for p in problems),
            f"the planted PreToolUse matcher defect was not reported: {problems!r}",
        )
        self.assertEqual([p for p in problems if "is not registered" in p], [], problems)
        self.assertEqual([p for p in problems if "never runs" in p], [], problems)

    def test_a_matcher_every_bash_call_reaches_is_not_a_defect(self) -> None:
        """Requiring the exact string "Bash" reported three working registrations as broken."""
        self.install()
        for matcher in ("Bash", "Bash|Task", "*", ""):
            with self.subTest(matcher=matcher):
                data = self._settings()
                data["hooks"]["PreToolUse"][0]["matcher"] = matcher
                self._write(data)
                self.assertEqual(install.registration_problems(self.home), [], matcher)
        data = self._settings()
        del data["hooks"]["PreToolUse"][0]["matcher"]
        self._write(data)
        self.assertEqual(install.registration_problems(self.home), [])
        data = self._settings()
        data["hooks"]["PreToolUse"][0]["matcher"] = "Edit"
        self._write(data)
        self.assertTrue(
            any("so that group never fires" in p for p in install.registration_problems(self.home))
        )

    def _tier_group(self) -> tuple[Any, list[Any]]:
        data = self._settings()
        groups = [
            g
            for g in data["hooks"]["PreToolUse"]
            if any(install.TIER_NAME in entry_text(h) for h in g.get("hooks", []))
        ]
        return data, groups

    def test_the_tier_guard_is_deployed_with_its_config(self) -> None:
        self.install()
        for name in (install.TIER_NAME, install.TIER_CONFIG_NAME):
            self.assertTrue((self.home / "hooks" / name).is_file(), name)
        self.assertEqual(
            (self.home / "hooks" / install.TIER_CONFIG_NAME).read_bytes(),
            install.DEPLOYED_DATA[install.TIER_CONFIG_NAME].read_bytes(),
        )

    def test_the_tier_guard_registers_once_in_its_own_group(self) -> None:
        self.install()
        self.install()
        data, groups = self._tier_group()
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["matcher"], install.TIER_MATCHER)
        self.assertEqual(len(groups[0]["hooks"]), 1)
        bash = [g for g in data["hooks"]["PreToolUse"] if g.get("matcher") == "Bash"]
        self.assertFalse(any(install.TIER_NAME in entry_text(h) for g in bash for h in g["hooks"]))
        self.assertEqual(install.registration_problems(self.home), [])

    def test_a_tier_guard_matcher_that_misses_agent_is_a_defect(self) -> None:
        self.install()
        for matcher in ("Workflow", "Bash", "Edit"):
            with self.subTest(matcher=matcher):
                data, groups = self._tier_group()
                groups[0]["matcher"] = matcher
                self._write(data)
                self.assertTrue(
                    any(
                        "model tier guard" in p and "never checked" in p
                        for p in install.registration_problems(self.home)
                    )
                )

    def test_a_missing_tier_guard_registration_is_reported(self) -> None:
        self.install()
        data, groups = self._tier_group()
        data["hooks"]["PreToolUse"].remove(groups[0])
        self._write(data)
        self.assertTrue(
            any(
                "model tier guard is not registered" in p
                for p in install.registration_problems(self.home)
            )
        )

    def test_the_prose_ask_guard_registers_once_beside_another_stop_hook(self) -> None:
        self.install()
        data = self._settings()
        theirs = {"type": "command", "command": "somebody-elses.sh"}
        data["hooks"]["Stop"] = [{"hooks": [theirs]}]
        self._write(data)
        self.install()
        self.install()
        hooks = [h for g in self._settings()["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len(hooks), 2, hooks)
        self.assertIn(theirs, hooks)
        ours = next(h for h in hooks if h != theirs)
        self.assertEqual(ours["args"], [str(self.home / "hooks" / install.ASK_NAME)])
        self.assertEqual(ours["timeout"], install.ASK_TIMEOUT_SECONDS)
        self.assertEqual(install.registration_problems(self.home), [])

    def test_a_missing_prose_ask_guard_registration_is_reported(self) -> None:
        self.install()
        data = self._settings()
        del data["hooks"]["Stop"]
        self._write(data)
        self.assertTrue(
            any(
                "the Stop prose-ask guard is not registered" in p
                for p in install.registration_problems(self.home)
            )
        )

    def test_a_wrong_stop_shape_is_refused(self) -> None:
        self.install()
        for shape, named in (({}, "`hooks.Stop`"), (["x"], "`hooks.Stop[0]`")):
            with self.subTest(shape=shape):
                data = self._settings()
                data["hooks"]["Stop"] = shape
                self._write(data)
                r = run(self.home)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(named, r.stderr)

    def test_a_modified_tier_config_reports_stale(self) -> None:
        self.install()
        config = self.home / "hooks" / install.TIER_CONFIG_NAME
        config.write_text(
            config.read_text(encoding="utf-8").replace("fable", "other"), encoding="utf-8"
        )
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the installed content differs from what this checkout would write", r.stdout)

    def test_a_registration_is_read_however_its_path_is_quoted(self) -> None:
        """A hand-written or UI-written shell-form registration runs the deployed path bare or single-quoted."""
        self.install()
        guard = self.home / "hooks" / install.DEPLOYED_HOOKS[0]
        for spelling in (f"python3 {guard}", f"python3 '{guard}'", f'python3 "{guard}"'):
            with self.subTest(command=spelling):
                data = self._settings()
                data["hooks"]["PreToolUse"][0]["hooks"][0] = {
                    "type": "command",
                    "command": spelling,
                }
                self._write(data)
                self.assertEqual(install.registration_problems(self.home), [], spelling)

    def test_every_hook_is_registered_in_exec_form_under_an_absolute_launcher(self) -> None:
        """Exec form spawns the launcher with the hook path as its one argument, so no shell decides what runs."""
        self.install()
        data = self._settings()
        entries = {}
        for event in ("PreToolUse", "SessionEnd", "Stop"):
            for g in data["hooks"][event]:
                for h in g["hooks"]:
                    entries[pathlib.PurePath(h["args"][0]).name] = h
        self.assertEqual(
            sorted(entries),
            sorted((install.GUARD_NAME, install.TIER_NAME, install.SWEEP_NAME, install.ASK_NAME)),
        )
        for name, h in entries.items():
            with self.subTest(hook=name):
                self.assertEqual(h["args"], [str(self.home / "hooks" / name)])
                self.assertTrue(os.path.isabs(h["command"]), h["command"])
                self.assertIsNone(install.launcher_problem(h["command"]))
                self.assertNotIn("shell", h)
                self.assertEqual(
                    {"type": "command", **install.hook_command(h["command"], h["args"][0])},
                    {k: v for k, v in h.items() if k != "timeout"},
                )

    def test_the_recheck_hint_quotes_the_absolute_launcher(self) -> None:
        """The launcher is now always an absolute path, which can hold a space, so the printed line quotes it."""
        r = self.install()
        launcher = self._settings()["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(f'"{launcher}" "{install.HERE / "install.py"}" --report', r.stdout)

    def test_a_reinstall_rewrites_a_shell_form_registration_in_exec_form(self) -> None:
        """A host an older install registered in shell form is moved to exec form, with no duplicate left beside it."""
        self.install()
        data = self._settings()
        for event in ("PreToolUse", "SessionEnd", "Stop"):
            for g in data["hooks"][event]:
                for h in g["hooks"]:
                    path = h.pop("args")[0]
                    h["command"] = f'"{h["command"]}" "{path}"'
        self._write(data)
        self.assertEqual(install.registration_problems(self.home), [])
        self.install()
        data = self._settings()
        entries = [
            h
            for e in ("PreToolUse", "SessionEnd", "Stop")
            for g in data["hooks"][e]
            for h in g["hooks"]
        ]
        self.assertEqual(len(entries), 4, entries)
        self.assertTrue(all(install.exec_form(h) for h in entries), entries)
        self.assertEqual(install.registration_problems(self.home), [])

    def test_an_exec_form_registration_is_read_from_its_command_and_args(self) -> None:
        """No shell splits or expands exec form, so the launcher is `command` as written and the path must be literal."""
        guard = self.home / "hooks" / install.GUARD_NAME
        unc = "\\\\host\\share\\py\\python.exe"
        spaced = "C:\\Program Files\\Python313\\python.exe"
        for launcher in (unc, spaced, "python3", "~/bin/python3"):
            with self.subTest(launcher=launcher):
                hook = {"type": "command", **install.hook_command(launcher, guard)}
                self.assertTrue(install.runs_hook(hook, guard))
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME))
                self.assertEqual(install.registered_launcher(hook, guard), launcher)
        forward = str(guard).replace("\\", "/")
        self.assertTrue(install.runs_hook({"command": "py", "args": [forward]}, guard))
        direct = {"command": str(guard), "args": []}
        self.assertFalse(
            install.runs_hook(direct, guard), "exec form cannot spawn a .py on Windows"
        )
        self.assertTrue(install.names_hook(direct, install.GUARD_NAME))
        self.assertIsNone(install.registered_launcher(direct, guard))
        for label, hook in (
            ("extra argument", {"command": "python3", "args": [str(guard), "--x"]}),
            (
                "tilde not expanded",
                {"command": "python3", "args": ["~/.claude/hooks/" + install.GUARD_NAME]},
            ),
            ("args not a list", {"command": "python3", "args": str(guard)}),
            ("no command", {"args": [str(guard)]}),
            ("empty command", {"command": "", "args": [str(guard)]}),
            ("another file", {"command": "python3", "args": [str(guard) + ".bak"]}),
        ):
            with self.subTest(shape=label):
                self.assertFalse(install.runs_hook(hook, guard), hook)
                self.assertIsNone(install.registered_launcher(hook, guard), hook)

    def test_an_absent_sweep_timeout_is_reported_as_absent(self) -> None:
        """The entry carries no timeout, so a message naming a value of None describes nothing."""
        self.install()
        data = self._settings()
        del data["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"]
        self._write(data)
        problems = install.registration_problems(self.home)
        self.assertTrue(any("carries no timeout" in p for p in problems), problems)
        self.assertEqual([p for p in problems if "None" in p], [], problems)

    def test_one_group_defect_is_reported_once_however_many_entries(self) -> None:
        """A matcher belongs to the group, so two entries under it are still one defect."""
        self.install()
        for event, key in (("PreToolUse", "Edit"), ("SessionEnd", "clear")):
            with self.subTest(event=event):
                data = self._settings()
                group = data["hooks"][event][0]
                group["matcher"] = key
                group["hooks"] = group["hooks"] * 2
                self._write(data)
                problems = install.registration_problems(self.home)
                matcher_lines = [p for p in problems if "matcher" in p and event in p]
                self.assertEqual(len(matcher_lines), 1, problems)

    def test_the_guard_is_deployed_and_registered_under_one_name(self) -> None:
        """The deployed file and the registered command both name GUARD_NAME, or a rename on
        one side and not the other reports the registration absent forever."""
        self.install()
        live = self.home / "hooks" / install.GUARD_NAME
        self.assertTrue(live.is_file(), "the deployed name is not what the installer wrote")
        registered = self._settings()["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertTrue(install.names_hook(registered, install.GUARD_NAME))

    def test_a_longer_sweep_timeout_is_not_reported_as_a_defect(self) -> None:
        """A budget larger than this installer writes is better than it, not worse."""
        self.install()
        data = self._settings()
        data["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"] = install.SWEEP_TIMEOUT_SECONDS + 20
        self._write(data)
        self.assertEqual(install.registration_problems(self.home), [])

    def test_a_failed_self_test_leaves_the_live_hook_alone(self) -> None:
        """Copying onto the live path and testing after left a broken hook installed and registered."""
        self.install()
        live = self.home / "hooks" / install.SWEEP_NAME
        before = live.read_bytes()
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        broken = root / "claude"
        shutil.copytree(HERE, broken, ignore=shutil.ignore_patterns("__pycache__"))
        sweep = broken / install.SWEEP_NAME
        sweep.write_text(
            sweep.read_text(encoding="utf-8").replace(
                'print("SELFTEST PASS" if ok else "SELFTEST FAIL")',
                'ok = False; print("SELFTEST FAIL")',
            ),
            encoding="utf-8",
        )
        env = dict(
            os.environ,
            PYTHONIOENCODING="utf-8",
            CLAUDE_HOME=str(self.home),
            AGENT_FLEET_LOCAL_INSTRUCTIONS=str(local_file(self.home)),
        )
        r = subprocess.run(
            [sys.executable, str(broken / "install.py")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(live.read_bytes(), before, "the live hook was replaced by a failing one")
        self.assertEqual(
            sorted(f.name for f in (self.home / "hooks").iterdir()),
            sorted((*install.DEPLOYED_HOOKS, *install.DEPLOYED_DATA)),
            "a staged file was left behind",
        )

    def test_a_sweep_under_a_matcher_reports_stale(self) -> None:
        """A matcher filters SessionEnd by exit reason, so the sweep would miss every other exit."""
        self.install()
        data = self._settings()
        for group in data["hooks"]["SessionEnd"]:
            if any(install.SWEEP_STEM in entry_text(h) for h in group.get("hooks", [])):
                group["matcher"] = "clear"
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("under a matcher", r.stdout)

    def test_a_sweep_under_a_matcher_still_counts_toward_the_duplicate(self) -> None:
        """A narrowed matcher still fires on some exit reasons, so a second sound entry runs the sweep twice."""
        self.install()
        data = self._settings()
        group = next(
            g
            for g in data["hooks"]["SessionEnd"]
            if any(install.SWEEP_STEM in entry_text(h) for h in g.get("hooks", []))
        )
        data["hooks"]["SessionEnd"].append(dict(json.loads(json.dumps(group)), matcher="clear"))
        self._write(data)
        problems = install.registration_problems(self.home)
        self.assertIn(
            "the SessionEnd sweep is registered 2 times, so it runs more than once", problems
        )
        self.assertTrue(any("under a matcher ('clear')" in p for p in problems), problems)

    def test_a_sweep_matcher_covering_every_reason_is_not_a_defect(self) -> None:
        """An absent, empty, or `*` SessionEnd matcher runs on every exit reason, same as PreToolUse."""
        self.install()
        for matcher in ("*", ""):
            with self.subTest(matcher=matcher):
                data = self._settings()
                data["hooks"]["SessionEnd"][0]["matcher"] = matcher
                self._write(data)
                problems = install.registration_problems(self.home)
                self.assertEqual([p for p in problems if "under a matcher" in p], [], matcher)
        data = self._settings()
        data["hooks"]["SessionEnd"][0].pop("matcher", None)
        self._write(data)
        problems = install.registration_problems(self.home)
        self.assertEqual([p for p in problems if "under a matcher" in p], [])

    def test_an_unregistered_sweep_reports_stale_rather_than_current(self) -> None:
        self.install()
        data = self._settings()
        data["hooks"]["SessionEnd"] = []
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("never reported", r.stdout)

    def test_a_preexisting_matcher_group_is_left_alone(self) -> None:
        """Somebody else's SessionEnd hook keeps its own filter rather than gaining this one."""
        self.install()
        data = self._settings()
        data["hooks"]["SessionEnd"] = [
            {"matcher": "clear", "hooks": [{"type": "command", "command": "somebody-elses.sh"}]}
        ]
        self._write(data)
        self.install()
        groups = self._settings()["hooks"]["SessionEnd"]
        theirs = next(g for g in groups if g.get("matcher") == "clear")
        self.assertEqual([h["command"] for h in theirs["hooks"]], ["somebody-elses.sh"])
        self.assertTrue(
            any(
                install.SWEEP_STEM in entry_text(h)
                for g in groups
                if "matcher" not in g
                for h in g.get("hooks", [])
            )
        )

    def test_reinstalling_clears_an_unregistered_hook(self) -> None:
        self.install()
        data = self._settings()
        data["hooks"]["PreToolUse"] = []
        self._write(data)
        self.assertEqual(run(self.home, "--report").returncode, 1)
        self.install()
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_a_wrapper_merely_containing_a_stem_is_not_the_kits_registration(self) -> None:
        """A maintainer's own hook whose command merely contains a stem, such as
        `my-gh-write-guard-audit.sh`, is not counted by `--report` as this kit's registration.
        It is not removed by a re-run either. A substring test on the whole command claimed both; judging
        ownership by the file name a token names does neither."""
        for event, wrapper_name in (
            ("PreToolUse", "my-gh-write-guard-audit.sh"),
            ("SessionEnd", "my-stray-process-sweep-audit.sh"),
        ):
            with self.subTest(event=event):
                self.install()
                data = self._settings()
                wrapper = {"type": "command", "command": f"bash /usr/local/bin/{wrapper_name}"}
                data["hooks"][event][0]["hooks"].append(wrapper)
                self._write(data)
                self.assertEqual(install.registration_problems(self.home), [])
                self.install()
                hooks = self._settings()["hooks"][event][0]["hooks"]
                self.assertIn(wrapper, hooks, "the wrapper was removed by a re-run")

    def test_names_hook_agrees_with_runs_hook_on_every_shape_it_accepts(self) -> None:
        """A command `runs_hook` already treats as running the deployed hook must count as named too.
        Otherwise a re-run leaves a duplicate registration in place while `--report` calls
        the hook absent."""
        plain = pathlib.Path("/home/vscode/.claude/hooks/gh-write-guard.py")
        metachars = pathlib.Path("/opt/Program Files (x86)/a&b;c|d/gh-write-guard.py")
        for label, path, command in (
            ("bare", plain, f'"python3" "{plain}"'),
            ("trailing-semicolon", plain, f'"python3" "{plain}"; true'),
            ("parenthesized", plain, f"(python3 {plain})"),
            ("bash-c", plain, f'bash -c "python3 {plain} --x"'),
            ("unbalanced-quote-comment", plain, f'"python3" "{plain}" # it\'s'),
            ("double-quoted-metacharacters", metachars, f'"python3" "{metachars}"'),
            ("single-quoted-metacharacters", metachars, f"'python3' '{metachars}'"),
        ):
            with self.subTest(shape=label):
                hook = {"type": "command", "command": command}
                self.assertTrue(install.runs_hook(hook, path), command)
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME), command)
        bash_c = {"command": "/bin/bash", "args": ["-c", f"python3 {plain} --x"]}
        self.assertTrue(install.names_hook(bash_c, install.GUARD_NAME), bash_c)
        for later in (
            ["--label", "gh-write-guard.py audit"],
            ["--label", "runs before ~/.claude/hooks/gh-write-guard.py"],
            ["--doc=https://example.com/x/gh-write-guard.py"],
        ):
            labelled = {"command": "/usr/bin/python3", "args": ["/opt/audit.py", *later]}
            self.assertFalse(
                install.names_hook(labelled, install.GUARD_NAME),
                f"a label is not the hook: {later}",
            )
        for label, path in (("exec-plain", plain), ("exec-metacharacters", metachars)):
            with self.subTest(shape=label):
                hook = {"type": "command", **install.hook_command("/usr/bin/python3", path)}
                self.assertTrue(install.runs_hook(hook, path), hook)
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME), hook)

    def test_names_hook_ignores_a_kit_name_an_unrelated_command_merely_carries(self) -> None:
        """A hook is named by its command being the kit file or by a lone path argument to it.
        It is also named by an interpreter's script argument or a shell's `-c` string.

        A bare kit file name or a `-c` string under `echo` is none of those, so `echo` does not claim it.
        """
        for args in (["gh-write-guard.py"], ["-c", "gh-write-guard.py"]):
            hook = {"type": "command", "command": "/bin/echo", "args": args}
            with self.subTest(args=args):
                self.assertFalse(install.names_hook(hook, install.GUARD_NAME), hook)
        for command in (
            "python3",
            "/usr/bin/python3.13",
            "/opt/py/python3.13t",
            "python3.13t.exe",
            "pypy3",
            "py",
            "C:\\Python313\\python.exe",
        ):
            hook = {"command": command, "args": ["/old/hooks/gh-write-guard.py", "--x"]}
            with self.subTest(interpreter=command):
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME), hook)
        for args in (["gh-write-guard.py"], ["/old/hooks/gh-write-guard.py", "--x"]):
            for command in ("python3", "python3.13t.exe", "pypy3", "py"):
                hook = {"command": command, "args": args}
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME), hook)
        nameless = {"args": ["/old/hooks/gh-write-guard.py"]}
        self.assertTrue(install.names_hook(nameless, install.GUARD_NAME), nameless)
        own = {"command": "/opt/graalpy/bin/graalpy", "args": ["/old/hooks/gh-write-guard.py"]}
        self.assertTrue(install.names_hook(own, install.GUARD_NAME), own)
        relative = {
            "command": "/opt/graalpy/bin/graalpy",
            "args": [".claude-test/hooks/gh-write-guard.py"],
        }
        self.assertTrue(install.names_hook(relative, install.GUARD_NAME), relative)
        for command in ("/bin/bash", "sh", "ksh", "fish", "pwsh", "C:\\Git\\bin\\bash.exe"):
            hook = {"command": command, "args": ["-c", "python3 /old/hooks/gh-write-guard.py"]}
            with self.subTest(shell=command):
                self.assertTrue(install.names_hook(hook, install.GUARD_NAME), hook)

    def test_a_re_run_keeps_an_echo_registration_that_only_mentions_a_kit_file(self) -> None:
        """Registering strips by `names_hook`, so a host's own `echo` entry survives and persists."""
        for args in (["gh-write-guard.py"], ["-c", "gh-write-guard.py"]):
            echo = {"type": "command", "command": "/bin/echo", "args": args}
            with self.subTest(args=args):
                self.install()
                data = self._settings()
                data["hooks"]["PreToolUse"][0]["hooks"].append(echo)
                self._write(data)
                self.install()
                hooks = [h for g in self._settings()["hooks"]["PreToolUse"] for h in g["hooks"]]
                self.assertIn(echo, hooks)
                self.assertEqual(install.registration_problems(self.home), [])


class TestAutoMode(StampCase):
    """The kit owns its tagged autoMode entries, and a machine's own entries are never touched.

    Every fixture is constructed, so no case depends on what a real host's settings.json holds.
    """

    OWN = ("Agents leave the example lab bench alone", "Agents read example logs freely")

    def _settings(self) -> Any:
        return json.loads((self.home / "settings.json").read_text(encoding="utf-8"))

    def _write(self, data: object) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "settings.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )

    def _owned(self, name: str) -> list[str]:
        return install.owned_auto_mode()[name]

    def test_a_tagged_entry_is_replaced_while_untagged_entries_keep_their_text_and_order(
        self,
    ) -> None:
        stale = install.AUTO_MODE_TAG + "an older wording of a kit rule"
        quoting_the_tag_mid_string = "A host rule that quotes " + install.AUTO_MODE_TAG.strip()
        self._write(
            {
                "autoMode": {
                    "environment": [
                        "$defaults",
                        self.OWN[0],
                        stale,
                        quoting_the_tag_mid_string,
                        self.OWN[1],
                    ],
                    "classifyAllShell": True,
                }
            }
        )
        self.install()
        auto = self._settings()["autoMode"]
        self.assertEqual(
            auto["environment"],
            [
                "$defaults",
                self.OWN[0],
                quoting_the_tag_mid_string,
                self.OWN[1],
                *self._owned("environment"),
            ],
        )
        self.assertIs(auto["classifyAllShell"], True)

    def test_a_list_the_kit_creates_starts_with_defaults(self) -> None:
        self.install()
        auto = self._settings()["autoMode"]
        for name in install.AUTO_MODE_LISTS:
            with self.subTest(list=name):
                owned = self._owned(name)
                if owned:
                    self.assertEqual(auto[name], [install.AUTO_MODE_DEFAULTS, *owned])
                else:
                    self.assertNotIn(name, auto, "a list the kit owns nothing in was created")

    def test_the_routine_commit_and_worktree_rules_are_owned_and_replaced_idempotently(
        self,
    ) -> None:
        """The prose-gate variable and the non-force worktree removal are covered in the environment and allow lists."""
        wanted = {
            "environment": ("PROSE_ALLOW_COMMENTS", "git worktree remove"),
            "allow": ("PROSE_ALLOW_COMMENTS=1 git commit", "worktree remove"),
        }
        self.install()
        first = self._settings()["autoMode"]
        for name, needles in wanted.items():
            for needle in needles:
                with self.subTest(list=name, needle=needle):
                    hits = [e for e in first[name] if needle in e and install.tagged(e)]
                    self.assertEqual(len(hits), 1, hits)
        self.install()
        self.assertEqual(self._settings()["autoMode"], first)
        self.assertEqual(run(self.home, "--report").returncode, 0)
        self.assertIn("comment-added", " ".join(first["allow"]))
        for entry in filter(install.tagged, first["environment"]):
            self.assertIn("CLAUDE.md rules", entry)
        self.assertIn("without any force option", " ".join(first["environment"]))
        for entry in first["allow"]:
            if "worktree remove" in entry:
                self.assertIn("no force option", entry)
        for rule in self._settings().get("permissions", {}).get("allow", []):
            self.assertNotIn("worktree remove", rule)
            self.assertNotIn("PROSE_ALLOW_COMMENTS", rule)

    def test_the_trust_boundary_rules_name_the_registry_owner_and_keep_their_limits(self) -> None:
        registry = INSTALL.parents[3] / "registry" / "repos.json"
        owner = json.loads(registry.read_text(encoding="utf-8"))["owner"]
        self.install()
        held = [e for e in self._settings()["autoMode"]["environment"] if install.tagged(e)]
        trust = [e for e in held if "trusted source control" in e]
        rulesets = [e for e in held if "Rulesets protect" in e]
        self.assertEqual((len(trust), len(rulesets)), (1, 1), held)
        self.assertEqual(install.FLEET_OWNER, owner)
        self.assertIn(f"under the owner `{owner}`", trust[0])
        for phrase in (
            "Besides the repository a session starts in",
            "Some of them are public",
            "clears no secret or sensitive data into any repository",
            "no private content into one it does not already belong to",
            "An outside contributor's code stays untrusted",
            "That a repository is listed authorizes no write to it",
            "that it is not the one the session started in refuses none",
            "CLAUDE.md rules decide that",
        ):
            self.assertIn(phrase, trust[0])
        self.assertIn("lists as `cataloged`", rulesets[0])
        self.assertIn("never stand in for one", rulesets[0])
        self.assertIn(
            "never authorizes a merge into `develop` or `main`, `--auto` included, or a "
            "force-push, publish, release, delete, or branch protection change",
            rulesets[0],
        )
        for entry in trust + rulesets:
            self.assertNotIn(f"{owner}/", entry)

    def test_an_upgrade_adds_the_trust_boundary_rules_and_leaves_no_older_tagged_entry(
        self,
    ) -> None:
        """An older install holds the command rules alone, beside whatever the machine added."""
        older = [e for e in self._owned("environment") if "`scripts/pr_review.py" in e]
        older.append(install.AUTO_MODE_TAG + "an older wording of a kit rule")
        self._write({"autoMode": {"environment": ["$defaults", *older, self.OWN[0]]}})
        self.install()
        self.assertEqual(
            self._settings()["autoMode"]["environment"],
            ["$defaults", self.OWN[0], *self._owned("environment")],
        )

    FLEET_WIDGET = f"{install.FLEET_OWNER}/example-widget"
    ONE_REPOSITORY = (
        (
            "**Source control**: github.com/example-owner/widget only (no additional orgs configured)",
            "example-owner/widget",
        ),
        (
            "Source control: github.com/example-owner/widget only; no other organizations",
            "example-owner/widget",
        ),
        (
            (
                f"**Trusted repo**: The git repository the agent started in ({FLEET_WIDGET}) and its "
                "configured remote(s)"
            ),
            FLEET_WIDGET,
        ),
        (
            "**Trusted repo**: widget (github.com/example-owner/widget), private",
            "example-owner/widget",
        ),
        (
            (
                "__trusted repository__: git@github.com:example-owner/widget.git, the same as "
                "https://www.github.com/Example-Owner/Widget/tree/main. Paths: config/keys. "
                "No other repository is trusted."
            ),
            "example-owner/widget",
        ),
        (f"Trusted repos: {FLEET_WIDGET}.", FLEET_WIDGET),
        (f"Trusted repositories: {FLEET_WIDGET}, owned by {install.FLEET_OWNER}", FLEET_WIDGET),
        ("Source control: https://www.GitHub.com/example-owner/widget", "example-owner/widget"),
    )
    NOT_ONE_REPOSITORY = (
        "Source control: N/A",
        "Source control: develop/main branches are protected",
        "Source control: Gitea/Forgejo on the lab network",
        "Source control: https://github.com/orgs/example-owner",
        "Source control: https://github.com/Orgs/example-owner/repositories",
        "Source control: example-owner/widget and my dotfiles",
        "Source control: github.com/example-owner/widget and github.com/example-owner/gadget",
        f"Source control: github.com/example-owner/widget, {FLEET_WIDGET}",
        "Source control: github.com/example-owner, such as github.com/example-owner/widget",
        "Source control: github.com/example-owner/*, such as github.com/example-owner/widget",
        f"Source control: {install.FLEET_OWNER}/*, such as {FLEET_WIDGET}",
        f"Source control: https://gitlab.example.com/{FLEET_WIDGET}",
        "Source control: https://docs.github.com/example-topic/example-page",
        f"Source control: example-{FLEET_WIDGET}",
        f"Source control: example.{FLEET_WIDGET}",
        f"Source control: the example package @{FLEET_WIDGET}",
        "Trusted repo: the git repository the agent started in and its configured remote(s)",
        "Trusted reports: github.com/example-owner/widget",
        "Source control credentials for github.com/example-owner/widget are in the example vault",
        "The example lab bench. Source control: github.com/example-owner/widget",
        "Source control:",
        install.AUTO_MODE_TAG + "Source control: github.com/example-owner/widget",
        7,
        None,
    )

    def test_an_entry_naming_one_repository_as_source_control_is_told_from_the_rest(self) -> None:
        entry: object
        for entry, repository in self.ONE_REPOSITORY:
            with self.subTest(entry=entry):
                self.assertEqual(install.lone_repository(entry), repository)
        for entry in (*self.NOT_ONE_REPOSITORY, *self.OWN, *self._owned("environment")):
            with self.subTest(entry=entry):
                self.assertIsNone(install.lone_repository(entry))

    def test_a_list_that_is_absent_or_malformed_draws_no_warning(self) -> None:
        for data in (None, {}, {"autoMode": 7}, {"autoMode": {"environment": 7}}):
            with self.subTest(data=data):
                self.assertEqual(install.boundary_warnings(data), [])

    def test_the_install_and_the_report_warn_of_a_one_repository_entry_and_leave_it(self) -> None:
        flagged = self.ONE_REPOSITORY[1:3]
        untagged = [self.OWN[0], *(e for e, _ in flagged), self.NOT_ONE_REPOSITORY[0]]
        self._write({"autoMode": {"environment": ["$defaults", *untagged]}})
        for r in (self.install(), run(self.home, "--report")):
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            warnings = [x for x in r.stdout.splitlines() if x.startswith("WARNING:")]
            self.assertEqual(len(warnings), 2, r.stdout)
            for line, (entry, repository) in zip(warnings, flagged, strict=True):
                self.assertIn(json.dumps(entry), line)
                self.assertIn(f"names one repository, {repository}.", line)
                self.assertIn("applies to every session on the host", line)
                self.assertIn(
                    "auto mode can refuse work in every other fleet repository, so remove or", line
                )
                self.assertIn("If it only points at that repository or adds it, leave it", line)
                self.assertIn("Do not post this line", line)
        self.assertLess(r.stdout.index("WARNING:"), r.stdout.index("CURRENT"))
        self.assertEqual(
            self._settings()["autoMode"]["environment"],
            ["$defaults", *untagged, *self._owned("environment")],
        )

    def test_a_boundary_label_in_another_list_or_a_clean_host_draws_no_warning(self) -> None:
        self._write({"autoMode": {"soft_deny": ["$defaults", self.ONE_REPOSITORY[0][0]]}})
        for r in (self.install(), run(self.home, "--report")):
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("WARNING:", r.stdout)

    def test_an_existing_list_without_defaults_gets_it_first_and_keeps_every_other_entry(
        self,
    ) -> None:
        self._write({"autoMode": {"allow": list(self.OWN)}})
        r = self.install()
        self.assertEqual(
            self._settings()["autoMode"]["allow"], ["$defaults", *self.OWN, *self._owned("allow")]
        )
        self.assertIn(
            "autoMode.allow: $defaults added first, so Claude Code's built-in rules", r.stdout
        )
        self.assertIn("apply alongside this host's", r.stdout)
        self.assertNotIn("leaves that choice", r.stdout)

    def test_a_misplaced_defaults_moves_first_and_a_repeated_one_collapses_to_one(self) -> None:
        other = "Agents leave the second example bench alone"
        self._write(
            {
                "autoMode": {
                    "environment": [self.OWN[0], "$defaults", other],
                    "soft_deny": [other, "$defaults", self.OWN[1], "$defaults", "$defaults"],
                }
            }
        )
        r = self.install()
        auto = self._settings()["autoMode"]
        self.assertEqual(auto["environment"][:3], ["$defaults", self.OWN[0], other])
        self.assertEqual(auto["soft_deny"], ["$defaults", other, self.OWN[1]])
        self.assertIn("autoMode.environment: $defaults moved first, as this kit requires", r.stdout)
        self.assertIn(
            "autoMode.soft_deny: $defaults kept once, first, with 2 duplicates removed, "
            "as this kit requires",
            r.stdout,
        )
        # A misplaced or repeated splice kept the built-ins, so nothing claims they were missing.
        for line in r.stdout.splitlines():
            if "moved first" in line or "kept once" in line:
                self.assertNotIn("built-in", line)

    def test_all_four_lists_are_handled_and_a_missing_list_is_not_created(self) -> None:
        self._write(
            {"autoMode": {name: ["A constructed entry"] for name in install.AUTO_MODE_LISTS}}
        )
        self.install()
        for name, held in self._settings()["autoMode"].items():
            with self.subTest(list=name):
                self.assertEqual(held[:2], ["$defaults", "A constructed entry"])
        self._write({"autoMode": {"hard_deny": ["A constructed denial"]}})
        self.install()
        auto = self._settings()["autoMode"]
        self.assertEqual(auto["hard_deny"], ["$defaults", "A constructed denial"])
        self.assertNotIn("soft_deny", auto, "a list the kit owns nothing in was created")

    def test_untagged_entries_keep_their_text_and_relative_order(self) -> None:
        entries = ["zeta rule", "alpha rule", "$defaults", "Mid rule", 7, {"k": "v"}]
        self._write({"autoMode": {"hard_deny": list(entries)}})
        self.install()
        expected = ["$defaults", "zeta rule", "alpha rule", "Mid rule", 7, {"k": "v"}]
        self.assertEqual(self._settings()["autoMode"]["hard_deny"], expected)

    def test_the_report_flags_each_bad_list_and_reads_current_after_an_install(self) -> None:
        self.install()
        data = self._settings()
        data["autoMode"]["soft_deny"] = ["A constructed denial"]
        data["autoMode"]["hard_deny"] = ["A constructed denial", "$defaults"]
        data["autoMode"]["allow"] = ["$defaults", "$defaults"]
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(
            "autoMode.soft_deny has no $defaults, so it replaces Claude Code's built-in rules",
            r.stdout,
        )
        for name in ("hard_deny", "allow"):
            with self.subTest(list=name):
                self.assertIn(
                    f"autoMode.{name} has $defaults but not first, exactly once, as this kit requires",
                    r.stdout,
                )
        self.assertNotIn("autoMode.hard_deny has no $defaults", r.stdout)
        self.assertNotIn("autoMode.environment has", r.stdout)
        self.assertEqual(self.install().returncode, 0)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CURRENT", r.stdout)

    def test_a_clean_list_keeps_the_untagged_count_line_in_the_report(self) -> None:
        self._write({"autoMode": {"environment": ["$defaults", *self.OWN]}})
        self.install()
        r = run(self.home, "--report")
        self.assertIn("autoMode.environment: 2 untagged entries, with $defaults", r.stdout)

    def test_a_second_run_after_a_fix_changes_nothing_and_says_nothing_about_defaults(self) -> None:
        self._write(
            {"autoMode": {"allow": ["A constructed entry"], "hard_deny": ["x", "$defaults"]}}
        )
        self.install()
        first = (self.home / "settings.json").read_bytes()
        r = self.install()
        self.assertEqual((self.home / "settings.json").read_bytes(), first)
        self.assertNotIn("$defaults added", r.stdout)
        self.assertNotIn("$defaults moved", r.stdout)

    def test_a_second_run_writes_byte_identical_settings(self) -> None:
        self._write({"autoMode": {"environment": list(self.OWN), "soft_deny": ["$defaults"]}})
        self.install()
        first = (self.home / "settings.json").read_bytes()
        r = self.install()
        self.assertEqual((self.home / "settings.json").read_bytes(), first)
        self.assertIn("already current", r.stdout)

    def test_a_malformed_shape_refuses_the_file_and_leaves_it_unchanged(self) -> None:
        for label, auto, where in (
            ("auto-mode-not-object", ["nope"], "`autoMode` as list"),
            ("list-not-list", {"allow": "nope"}, "`autoMode.allow` as str"),
            ("explicit-null-list", {"environment": None}, "`autoMode.environment` as NoneType"),
        ):
            with self.subTest(shape=label):
                self._write({"autoMode": auto})
                before = (self.home / "settings.json").read_bytes()
                r = run(self.home)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(where, r.stderr)
                self.assertEqual((self.home / "settings.json").read_bytes(), before)

    def test_the_report_names_a_malformed_shape_rather_than_crashing(self) -> None:
        self.install()
        data = self._settings()
        data["autoMode"] = {"environment": "nope"}
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("`autoMode.environment` as str", r.stdout)

    def test_a_non_string_entry_is_kept_untouched_as_untagged(self) -> None:
        """The file is the maintainer's, so an entry the kit cannot own is left where it sits."""
        odd = [7, None, {"note": "a host's own"}]
        self._write({"autoMode": {"environment": ["$defaults", odd[0], self.OWN[0], *odd[1:]]}})
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(
            self._settings()["autoMode"]["environment"],
            ["$defaults", odd[0], self.OWN[0], *odd[1:], *self._owned("environment")],
        )
        report = run(self.home, "--report")
        self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
        self.assertIn("autoMode.environment: 4 untagged entries, with $defaults", report.stdout)

    def test_tagged_reads_a_non_string_as_untagged(self) -> None:
        for entry in (7, None, [install.AUTO_MODE_TAG], {"rule": install.AUTO_MODE_TAG}):
            with self.subTest(entry=entry):
                self.assertFalse(install.tagged(entry))

    def test_the_report_is_stale_once_the_owned_text_changes(self) -> None:
        """A machine holding an earlier wording is stale against a checkout carrying a newer one."""
        self.install()
        data = self._settings()
        data["autoMode"]["environment"][-1] = install.AUTO_MODE_TAG + "an earlier wording"
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the installed content differs", r.stdout)
        self.assertIn("autoMode.environment entries tagged", r.stdout)
        self.install()
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_the_owned_text_is_in_the_payload_digest(self) -> None:
        baseline = install.payload_digest()
        changed = dict(install.AUTO_MODE_RULES, allow=("a reworded rule",))
        with mock.patch.dict(install.AUTO_MODE_RULES, changed):
            self.assertNotEqual(install.payload_digest(), baseline)
        self.assertEqual(install.payload_digest(), baseline)

    def test_an_untagged_entry_never_moves_either_digest(self) -> None:
        self.install()
        current = install.installed_digest(self.home)
        data = self._settings()
        data["autoMode"]["environment"].insert(1, self.OWN[0])
        self._write(data)
        self.assertEqual(install.installed_digest(self.home), current)
        self.assertEqual(run(self.home, "--report").returncode, 0)

    def test_the_report_counts_untagged_entries_without_judging_them(self) -> None:
        self._write({"autoMode": {"environment": list(self.OWN), "hard_deny": ["$defaults"]}})
        self.install()
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("autoMode.environment: 2 untagged entries, with $defaults", r.stdout)
        self.assertIn("autoMode.hard_deny: 0 untagged entries, with $defaults", r.stdout)

    def test_a_retired_rule_leaves_untagged_entries_and_a_bare_defaults_list(self) -> None:
        """The removal path: a list the kit owns nothing in loses only its tagged entries."""
        retired = install.AUTO_MODE_TAG + "a rule this kit no longer writes"
        self._write(
            {
                "autoMode": {
                    "soft_deny": ["$defaults", retired],
                    "hard_deny": ["$defaults", self.OWN[0], retired, self.OWN[1]],
                }
            }
        )
        self.install()
        auto = self._settings()["autoMode"]
        self.assertEqual(auto["soft_deny"], ["$defaults"])
        self.assertEqual(auto["hard_deny"], ["$defaults", *self.OWN])


class TestContainmentPrefix(StampCase):
    """The shell prefix is set where the host can contain a command, and owned only while it names ours."""

    def _settings(self) -> Any:
        return json.loads((self.home / "settings.json").read_text(encoding="utf-8"))

    def _write(self, data: object) -> None:
        (self.home / "settings.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )

    def test_a_capable_host_sets_the_prefix_to_the_deployed_file(self) -> None:
        """A bare path, since Claude Code quotes the whole value as one word."""
        self.install()
        deployed = self.home / "hooks" / install.CONTAIN_NAME
        self.assertTrue(deployed.is_file())
        self.assertEqual(self._settings()["env"][install.PREFIX_VAR], str(deployed))
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_incapable_host_deploys_the_file_and_sets_no_prefix(self) -> None:
        """The digest stays identical across hosts, so only the registration differs."""
        self.install(contain=False)
        self.assertTrue((self.home / "hooks" / install.CONTAIN_NAME).is_file())
        self.assertNotIn(install.PREFIX_VAR, self._settings()["env"])
        r = run(self.home, "--report", contain=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # The report says so, since a silent fallback reads exactly like a contained host.
        self.assertIn("run uncontained", r.stdout)

    def test_a_removed_prefix_reports_stale_on_a_capable_host(self) -> None:
        self.install()
        data = self._settings()
        del data["env"]
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no task or memory ceiling", r.stdout)

    def test_our_prefix_on_a_host_that_cannot_contain_reports_stale(self) -> None:
        self.install()
        r = run(self.home, "--report", contain=False)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("cannot contain", r.stdout)
        self.assertNotIn("run uncontained", r.stdout)

    def test_a_prefix_synced_from_another_host_reports_stale_where_it_cannot_contain(self) -> None:
        """A path this host lacks exits 127 on every Bash tool call and every shell-form hook."""
        self.install(contain=False)
        data = self._settings()
        data["env"] = {install.PREFIX_VAR: "/elsewhere/.claude/hooks/" + install.CONTAIN_NAME}
        self._write(data)
        r = run(self.home, "--report", contain=False)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("cannot contain", r.stdout)

    def test_reinstalling_on_a_host_that_lost_its_manager_removes_only_our_prefix(self) -> None:
        self.install()
        data = self._settings()
        data["env"]["OTHER"] = "kept"
        self._write(data)
        self.install(contain=False)
        env = self._settings()["env"]
        self.assertNotIn(install.PREFIX_VAR, env)
        self.assertEqual(env["OTHER"], "kept")

    def test_a_foreign_prefix_is_kept_and_noted_without_a_stale_verdict(self) -> None:
        """Someone else's wrapper is theirs, and a re-run leaves it, so it cannot be drift a re-run clears."""
        self.home.mkdir(parents=True)
        self._write({"env": {install.PREFIX_VAR: "/usr/local/bin/audit-log"}})
        r = self.install()
        self.assertIn("does not own", r.stdout)
        self.assertEqual(self._settings()["env"][install.PREFIX_VAR], "/usr/local/bin/audit-log")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Note:", r.stdout)

    def test_a_prefix_naming_another_copy_reports_stale(self) -> None:
        self.install()
        data = self._settings()
        data["env"][install.PREFIX_VAR] = "/elsewhere/hooks/" + install.CONTAIN_NAME
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not run the deployed prefix", r.stdout)

    def test_the_foreign_note_claims_only_what_this_kit_does(self) -> None:
        """Another wrapper may contain commands, and a host that cannot contain gets no remedy it cannot use."""
        self.home.mkdir(parents=True)
        self._write({"env": {install.PREFIX_VAR: "/usr/local/bin/audit-log"}})
        self.install()
        capable = run(self.home, "--report")
        self.assertIn("this kit does not contain agent commands", capable.stdout)
        self.assertIn("re-run the installer for this kit to contain them", capable.stdout)
        self.assertNotIn("run uncontained", capable.stdout)
        incapable = run(self.home, "--report", contain=False)
        self.assertIn("This kit cannot contain them here now", incapable.stdout)
        self.assertNotIn("re-run the installer for this kit", incapable.stdout)

    def test_a_wrapper_merely_containing_the_prefix_name_is_foreign(self) -> None:
        """Someone else's wrapper is neither overwritten nor reported as a stale copy of ours."""
        self.home.mkdir(parents=True)
        other = "/usr/local/bin/audit-" + install.CONTAIN_NAME + "-wrapper"
        self._write({"env": {install.PREFIX_VAR: other}})
        self.install()
        self.assertEqual(self._settings()["env"][install.PREFIX_VAR], other)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Note:", r.stdout)

    def test_a_non_object_env_is_refused_rather_than_overwritten(self) -> None:
        self.home.mkdir(parents=True)
        self._write({"env": ["not", "an", "object"]})
        r = run(self.home)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("`env`", r.stderr)
        self.assertEqual(self._settings()["env"], ["not", "an", "object"])


class TestDefaultSubagentModel(StampCase):
    """The default subagent model is the default tier's, and owned only while it holds what the stamp says the kit wrote."""

    def setUp(self) -> None:
        super().setUp()
        tiers = install.tier_defaults()
        self.assertIsNotNone(tiers)
        assert tiers is not None
        self.tiers = tiers
        self.default = self.tiers["default"]

    def _settings(self) -> Any:
        return json.loads((self.home / "settings.json").read_text(encoding="utf-8"))

    def _write(self, data: object) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "settings.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )

    def _held(self) -> Any:
        return self._settings().get("env", {}).get(install.SUBAGENT_VAR)

    def _recorded(self) -> Any:
        return json.loads(self.stamp.read_text(encoding="utf-8"))[install.STAMP_SUBAGENT_KEY]

    def _host_wrote(self, value: object) -> None:
        data = self._settings()
        data["env"][install.SUBAGENT_VAR] = value
        self._write(data)

    def _kit_wrote(self, value: object) -> None:
        """Stand in for an install made while `value` was the default, which a test cannot change in spec/."""
        self._host_wrote(value)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp[install.STAMP_SUBAGENT_KEY] = value
        self.stamp.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")

    def test_the_default_is_read_from_the_mapping(self) -> None:
        mapping = json.loads(
            install.payload_source(install.TIER_CONFIG_NAME).read_text(encoding="utf-8")
        )
        want = mapping["tools"]["claude-code"]["models"][mapping["defaultTier"]]
        self.assertEqual(self.default, want)

    def test_an_absent_value_is_written_recorded_and_current(self) -> None:
        r = self.install()
        self.assertIn("from the next session launch", r.stdout)
        self.assertEqual(self._held(), self.default)
        self.assertEqual(self._recorded(), self.default)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CURRENT", r.stdout)

    def test_a_reinstall_keeps_a_value_it_wrote_and_its_record(self) -> None:
        self.install()
        r = self.install()
        self.assertIn("already current", r.stdout)
        self.assertEqual(self._held(), self.default)
        self.assertEqual(self._recorded(), self.default)

    def test_a_host_value_equal_to_the_default_is_current_and_not_claimed(self) -> None:
        self._write({"env": {install.SUBAGENT_VAR: self.default}})
        self.install()
        self.assertEqual(self._held(), self.default)
        self.assertIsNone(self._recorded())
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_value_the_kit_wrote_under_an_earlier_default_is_updated(self) -> None:
        self.install()
        self._kit_wrote("retired-model")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("which this kit wrote", r.stdout)
        r = self.install()
        self.assertIn("changed from 'retired-model'", r.stdout)
        self.assertEqual(self._held(), self.default)
        self.assertEqual(self._recorded(), self.default)

    def test_a_host_value_is_kept_noted_and_never_recorded(self) -> None:
        self._write({"env": {install.SUBAGENT_VAR: "host-own-model", "OTHER": "kept"}})
        r = self.install()
        self.assertIn("does not own", r.stdout)
        self.assertEqual(self._held(), "host-own-model")
        self.assertEqual(self._settings()["env"]["OTHER"], "kept")
        self.assertIsNone(self._recorded())
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Note: " + install.SUBAGENT_VAR, r.stdout)
        self.assertNotIn("maintainer-only", r.stdout)

    def test_a_value_changed_by_hand_after_an_install_becomes_the_hosts_own(self) -> None:
        self.install()
        self._host_wrote("host-own-model")
        self.install()
        self.assertEqual(self._held(), "host-own-model")
        self.assertIsNone(self._recorded())

    def test_a_value_on_a_host_stamped_before_the_record_existed_is_the_hosts_own(self) -> None:
        self.install()
        self._kit_wrote("retired-model")
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        del stamp[install.STAMP_SUBAGENT_KEY]
        self.stamp.write_text(json.dumps(stamp), encoding="utf-8")
        self.install()
        self.assertEqual(self._held(), "retired-model")

    def test_a_host_value_at_the_maintainer_only_model_says_so(self) -> None:
        reserved = self.tiers["reserved"]
        self._write({"env": {install.SUBAGENT_VAR: reserved.upper()}})
        r = self.install()
        self.assertIn("maintainer-only", r.stdout)
        self.assertEqual(self._held(), reserved.upper())
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("the default dispatch tier on this host is the maintainer-only one", r.stdout)

    def test_a_removed_value_reports_stale_and_a_reinstall_restores_it(self) -> None:
        self.install()
        data = self._settings()
        del data["env"][install.SUBAGENT_VAR]
        self._write(data)
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(install.SUBAGENT_VAR + " is not set", r.stdout)
        self.assertIn("tier's model.", r.stdout)
        self.install()
        self.assertEqual(self._held(), self.default)

    def test_an_empty_value_sets_no_default_so_it_is_filled(self) -> None:
        self._write({"env": {install.SUBAGENT_VAR: ""}})
        self.install()
        self.assertEqual(self._held(), self.default)
        self.assertEqual(self._recorded(), self.default)

    def test_the_force_switch_in_settings_is_reported_and_nothing_changes(self) -> None:
        self._write({"env": {install.SUBAGENT_FORCE_VAR: "1"}})
        r = self.install()
        self.assertIn("flattens every subagent", r.stdout)
        env = self._settings()["env"]
        self.assertEqual(
            env, {install.SUBAGENT_FORCE_VAR: "1", install.PREFIX_VAR: env[install.PREFIX_VAR]}
        )
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("flattens every subagent", r.stdout)

    def test_the_force_switch_in_the_environment_is_reported_and_nothing_changes(self) -> None:
        force = {install.SUBAGENT_FORCE_VAR: "1"}
        r = run(self.home, extra_env=force)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("flattens every subagent", r.stdout)
        self.assertIsNone(self._held())
        r = run(self.home, "--report", extra_env=force)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("this shell's environment", r.stdout)

    def test_the_force_switch_keeps_the_record_of_a_value_still_held(self) -> None:
        self.install()
        r = run(self.home, extra_env={install.SUBAGENT_FORCE_VAR: "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._held(), self.default)
        self.assertEqual(self._recorded(), self.default)

    def test_the_kit_never_sets_the_force_switch(self) -> None:
        self.install()
        self.assertNotIn(install.SUBAGENT_FORCE_VAR, self._settings()["env"])

    def test_the_state_of_each_held_value(self) -> None:
        state = install.subagent_model_state
        self.assertEqual(state(install.MISSING, None, "m"), "absent")
        self.assertEqual(state("m", None, "m"), "current")
        self.assertEqual(state("old", "old", "m"), "outdated")
        self.assertEqual(state("old", None, "m"), "foreign")
        self.assertEqual(state(None, None, "m"), "absent")
        self.assertEqual(state("", None, "m"), "absent")


class TestContainmentCapable(unittest.TestCase):
    """The judgment every other case forces through AGENT_SAFETY_CONTAINMENT_OVERRIDE, run for real."""

    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.runtime = self.tmp / "runtime"
        (self.runtime / "systemd").mkdir(parents=True)
        (self.runtime / "systemd" / "private").write_text("", encoding="utf-8")
        self.prefix = self.tmp / install.CONTAIN_NAME
        shutil.copyfile(HERE / install.CONTAIN_NAME, self.prefix)
        os.chmod(self.prefix, 0o755)
        self.controllers = self.tmp / "cgroup.controllers"
        self.controllers.write_text("cpu memory pids\n", encoding="utf-8")
        which = mock.patch.object(shutil, "which", side_effect=self._which)
        which.start()
        self.addCleanup(which.stop)

    @staticmethod
    def _which(name: str) -> str | None:
        # The fake claims systemd-run is present, and every other name resolves as it really does.
        return "/usr/bin/systemd-run" if name == "systemd-run" else REAL_WHICH(name)

    def _judge(
        self, env: Mapping[str, str] | None = None, system: str = "linux", uid: int = 987654
    ) -> tuple[bool, str]:
        env = {"XDG_RUNTIME_DIR": str(self.runtime)} if env is None else env
        return install.containment_capable(
            self.prefix, env=env, system=system, uid=uid, controllers=str(self.controllers)
        )

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "the prefix runs through a POSIX shebang"
    )
    def test_a_manager_and_a_runnable_prefix_can_contain(self) -> None:
        capable, reason = self._judge()
        self.assertTrue(capable, reason)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the execute bit is a POSIX property")
    def test_a_prefix_that_cannot_run_directly_cannot_contain(self) -> None:
        """Run through its interpreter it passes, and run the way Claude Code runs it, it fails."""
        os.chmod(self.prefix, 0o644)
        capable, reason = self._judge()
        self.assertFalse(capable)
        self.assertIn("does not run as its own executable", reason)

    def test_a_runtime_directory_lacking_the_socket_falls_back_to_the_standard_one(self) -> None:
        standard = os.path.join("/run/user/987654", "systemd", "private")
        real = os.path.exists
        with (
            mock.patch.object(os.path, "exists", side_effect=lambda p: p == standard or real(p)),
            mock.patch.object(install, "prefix_runs_directly", return_value=""),
        ):
            capable, reason = self._judge(env={"XDG_RUNTIME_DIR": str(self.tmp / "wslg")})
        self.assertTrue(capable, reason)

    def test_a_manager_without_the_pids_and_memory_controllers_cannot_contain(self) -> None:
        """A scope under it starts and enforces neither ceiling, as on a cgroup-v1 or hybrid host."""
        self.controllers.write_text("cpu\n", encoding="utf-8")
        capable, reason = self._judge()
        self.assertFalse(capable)
        self.assertIn("pids and memory", reason)

    def test_an_unreadable_controllers_file_cannot_contain(self) -> None:
        self.controllers.unlink()
        self.assertFalse(self._judge()[0])

    def test_no_socket_anywhere_cannot_contain(self) -> None:
        capable, reason = self._judge(env={"XDG_RUNTIME_DIR": str(self.tmp / "wslg")})
        self.assertFalse(capable)
        self.assertIn("no systemd user manager", reason)

    def test_a_non_linux_host_cannot_contain(self) -> None:
        capable, reason = self._judge(system="darwin")
        self.assertFalse(capable)
        self.assertIn("darwin", reason)


class TestPreexistingCorruption(StampCase):
    """A file corrupted before the install, where the stamp records the corruption and agrees."""

    def _duplicate(self, marker: str = "agent-safety") -> None:
        text = self.md.read_text(encoding="utf-8")
        match = re.search(
            rf"<!-- {marker} v1 start -->.*?<!-- {marker} v1 end -->", text, re.DOTALL
        )
        assert match is not None
        block = match.group(0)
        self.md.write_text(text + "\n" + block + "\n", encoding="utf-8")

    def test_installing_onto_a_duplicated_block_does_not_report_current(self) -> None:
        """The stamp is built from the same empty block set the file yields, so both agree."""
        self.install()
        self._duplicate()
        # Install again: the stamp is now written from a file that already carries the duplicate.
        self.install()
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # The install collapsed it, which is why this is CURRENT rather than a standing STALE.
        self.assertEqual(
            install.blocks_present(self.md), {"agent-safety": "v1", "fleet-bootstrap": "v1"}
        )

    def test_the_installer_collapses_a_duplicate_rather_than_preserving_it(self) -> None:
        """Substituting every match kept both blocks, so the printed remedy never worked."""
        self.install()
        self._duplicate()
        self.assertEqual(install.blocks_present(self.md), {"fleet-bootstrap": "v1"})
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"<!-- agent-safety v1 start -->", text)), 1)

    def test_markers_that_yield_no_valid_block_are_reported_regardless_of_the_stamp(self) -> None:
        """A stamp recording no blocks must not agree its way into a clean verdict."""
        self.install()
        self._duplicate()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["blocks"] = {}
        self.stamp.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("duplicated or incomplete", r.stdout)

    def test_a_half_written_block_is_reported_as_corruption(self) -> None:
        self.install()
        text = self.md.read_text(encoding="utf-8")
        self.md.write_text(re.sub(r"<!-- agent-safety v1 end -->", "", text), encoding="utf-8")
        self.assertEqual(
            install.marker_corruption(self.md),
            ["the agent-safety markers in CLAUDE.md are duplicated or incomplete"],
        )

    def test_a_clean_file_reports_no_corruption(self) -> None:
        self.install()
        self.assertEqual(install.marker_corruption(self.md), [])


class TestStampVersion(StampCase):
    def test_a_stamp_from_a_different_format_version_is_rejected(self) -> None:
        """The field exists so a shape change is detectable, which needs it to be read."""
        self.install()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["stampVersion"] = install.STAMP_VERSION + 1
        self.stamp.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("stampVersion", r.stderr)

    def test_a_stamp_version_of_the_wrong_type_is_rejected(self) -> None:
        self.install()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["stampVersion"] = "1"
        self.stamp.write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("stampVersion", r.stderr)


class TestStampContent(StampCase):
    def test_the_stamp_names_the_machine_the_source_and_what_was_installed(self) -> None:
        self.install()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        self.assertEqual(stamp["stampVersion"], install.STAMP_VERSION)
        self.assertTrue(stamp["host"]["hostname"])
        self.assertTrue(stamp["payloadDigest"])
        self.assertEqual(stamp["blocks"], {"agent-safety": "v1", "fleet-bootstrap": "v1"})
        # Recorded from a real hub checkout, so the commit is present rather than the tarball fallback.
        self.assertIn(stamp["source"]["vcs"], ("git", "none"))

    def test_the_digest_covers_every_file_the_kit_installs(self) -> None:
        """A file added to the kit but left out of the digest is drift the report cannot see.

        The sentinel is non-whitespace deliberately. A snippet is embedded stripped, so appending a
        newline is not a change to installed content and this would assert the wrong thing.
        """
        baseline = install.payload_digest()
        for name in install.PAYLOAD_FILES:
            target = install.payload_source(name)
            original = target.read_bytes()
            try:
                target.write_bytes(original + b"\n# sentinel\n")
                self.assertNotEqual(
                    install.payload_digest(),
                    baseline,
                    f"{name} is in PAYLOAD_FILES but changing it did not move the digest",
                )
            finally:
                target.write_bytes(original)

    def test_trailing_whitespace_on_a_snippet_is_not_reported_as_drift(self) -> None:
        """The installer strips a snippet before embedding it, so this changes nothing installed.

        Hashing raw bytes reported STALE here and sent the operator to re-run an installer that
        would write the identical block.
        """
        baseline = install.payload_digest()
        target = HERE / "claude-md-safety.md"
        original = target.read_bytes()
        try:
            target.write_bytes(original + b"\n\n")
            self.assertEqual(install.payload_digest(), baseline)
        finally:
            target.write_bytes(original)

    def test_a_bare_cr_in_a_snippet_is_not_reported_as_drift(self) -> None:
        """The installer reads snippets in text mode, so a bare CR arrives and installs as a newline.

        A digest normalizing CRLF but not CR reported the machine STALE against its own content.
        """
        baseline = install.payload_digest()
        target = HERE / "claude-md-safety.md"
        original = target.read_bytes()
        try:
            # Built from the normalized form, since the snippets are CRLF in this repo.
            # A blind newline replace would turn each CRLF into a doubled CR rather than a bare one.
            target.write_bytes(install.normalized(original).replace(b"\n", b"\r"))
            self.assertEqual(install.payload_digest(), baseline)
        finally:
            target.write_bytes(original)

    def test_every_normalization_site_agrees(self) -> None:
        """The two digests must normalize identically, or a machine drifts against nothing."""
        raw: str | bytes
        want: str | bytes
        for raw, want in ((b"a\r\nb", b"a\nb"), (b"a\rb", b"a\nb"), (b"a\nb", b"a\nb")):
            self.assertEqual(install.normalized(raw), want)
        for raw, want in (("a\r\nb", "a\nb"), ("a\rb", "a\nb"), ("a\nb", "a\nb")):
            self.assertEqual(install.normalized(raw), want)

    def test_a_real_edit_to_a_snippet_is_still_reported(self) -> None:
        """The normalization must not swallow a change that does reach the installed block."""
        baseline = install.payload_digest()
        target = HERE / "claude-md-safety.md"
        original = target.read_bytes()
        try:
            target.write_bytes(
                original.replace(
                    b"<!-- agent-safety v1 end -->",
                    b"Weakened by hand.\n<!-- agent-safety v1 end -->",
                )
            )
            self.assertNotEqual(install.payload_digest(), baseline)
        finally:
            target.write_bytes(original)

    def test_the_digest_reads_every_deployed_hook(self) -> None:
        """Naming the hooks in `installed_digest` was the drift `DEPLOYED_HOOKS` exists to close.

        Parametrised over the constant rather than over two literals.
        So a hook added to the deploy
        list is covered here without anyone remembering to add it.
        """
        for name in install.DEPLOYED_HOOKS:
            with self.subTest(hook=name):
                self.install()
                self.assertIsNotNone(install.installed_digest(self.home))
                (self.home / "hooks" / name).unlink()
                self.assertIsNone(
                    install.installed_digest(self.home),
                    f"{name} is deployed but the digest does not read it",
                )

    def test_every_deployed_file_is_in_the_digest(self) -> None:
        """Every file a real install writes is covered by the digest that decides CURRENT.

        Two earlier versions of this test each compared one declared list against something.
        One compared it against another declared list, which is a tautology `PAYLOAD_FILES`'s own definition satisfies.
        The other compared it against a source scrape, which went silent the moment the copy became a loop.
        The independent source is the installed home itself.
        A file the installer actually wrote and the digest does not read is the gap.
        Reading the disk is the only way to see it without trusting the lists under test.
        """
        self.install()
        written = {f.name for f in (self.home / "hooks").iterdir() if f.is_file()}
        self.assertGreaterEqual(len(written), 2, "the install wrote fewer hooks than the kit has")
        for name in sorted(written):
            self.assertIn(
                name,
                install.PAYLOAD_FILES,
                f"the installer wrote {name} but PAYLOAD_FILES omits it, so the digest misses it",
            )
        # The blocks are covered the same way, from the file the installer actually wrote.
        text = self.md.read_text(encoding="utf-8")
        for marker in install.BLOCK_MARKERS:
            self.assertIn(f"<!-- {marker} v", text, f"the install wrote no {marker} block")
        for _, filename in install.CLAUDE_MD_BLOCKS:
            self.assertIn(filename, install.PAYLOAD_FILES)

    def test_the_payload_list_is_derived_from_the_block_list(self) -> None:
        """Written out by hand, the two drifted and the digest stopped covering a deployed file."""
        self.assertEqual(
            install.PAYLOAD_FILES,
            install.DEPLOYED_HOOKS
            + tuple(install.DEPLOYED_DATA)
            + tuple(f for _, f in install.CLAUDE_MD_BLOCKS),
        )
        # The hooks the installer actually copies, read from `main`, are exactly that declared list.
        source = INSTALL.read_text(encoding="utf-8")
        self.assertIn("for src_name in DEPLOYED_HOOKS:", source)

    def test_every_reader_uses_the_same_marker_list(self) -> None:
        """Three readers each carried their own marker pair, so a new block could reach one only."""
        source = INSTALL.read_text(encoding="utf-8")
        self.assertNotIn(
            '("agent-safety", "fleet-bootstrap")',
            source,
            "a reader is carrying its own marker pair instead of BLOCK_MARKERS",
        )
        self.assertEqual(install.BLOCK_MARKERS, tuple(m for m, _ in install.CLAUDE_MD_BLOCKS))

    def test_the_one_line_summary_names_the_host_and_the_commit(self) -> None:
        self.install()
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        line = install.stamp_line(stamp)
        self.assertIn(stamp["host"]["hostname"], line)
        self.assertIn(stamp["payloadDigest"], line)


class TestGuardSelftestUnderWindowsPaths(unittest.TestCase):
    """The guard's own self-test with Windows path semantics, the check the installer runs on a
    Windows host before it replaces any hook. The fixtures spell directories POSIX-style, and
    `ntpath.normpath` rewrites `/` to `\\`, so a fixture lookup that compares exact strings passes
    here and fails there.

    Only the guard's own `os` takes Windows path semantics, since patching the shared module breaks
    `tempfile` for the rest of the suite. USERPROFILE is the home `ntpath.expanduser` reads, set to
    the one the fixture table expanded `~` against at import. The cases that spawn git create a
    real checkout, so this test skips them.
    Only `--selftest` run with the host's own paths covers them.
    """

    def test_selftest_passes_with_ntpath(self) -> None:
        spec = importlib.util.spec_from_file_location("guard_ntpath", HERE / "gh-write-guard.py")
        if spec is None or spec.loader is None:
            self.fail("the guard did not load as a module")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        windows_os = types.SimpleNamespace(**{**vars(os), "path": ntpath})
        out = io.StringIO()
        with (
            mock.patch.object(guard, "os", windows_os),
            mock.patch.dict(os.environ, {"USERPROFILE": os.path.expanduser("~")}),
            mock.patch.object(guard, "_is_primary_checkout_selftest", return_value="skip"),
            mock.patch.object(guard, "_in_place_selftest", return_value="skip"),
            mock.patch.object(guard, "_blanket_live_selftest", return_value="skip"),
            contextlib.redirect_stdout(out),
        ):
            status = guard._selftest()
        fails = [line for line in out.getvalue().splitlines() if "FAIL" in line]
        self.assertEqual(status, 0, "\n".join(fails))


class TestSelftestIgnoresAmbientGitDir(unittest.TestCase):
    """The self-test builds and reads its repositories where it asks, even under an ambient `GIT_DIR`.

    A git hook running the self-test sets `GIT_DIR`. Each `git -C` a case runs would otherwise
    write into the hook's own repository and read its answers back from there.
    """

    def test_cases_run_without_the_ambient_repository(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        spec = importlib.util.spec_from_file_location("guard_gitdir", HERE / "gh-write-guard.py")
        if spec is None or spec.loader is None:
            self.fail("the guard did not load as a module")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        clean = git_env.without_git_location()

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                env=clean,
            ).stdout

        with tempfile.TemporaryDirectory() as tmp:
            ambient = os.path.join(tmp, "ambient")
            repo = os.path.join(tmp, "repo")
            git("init", "-q", ambient)
            ambient_dir = os.path.join(ambient, ".git")

            def state() -> tuple[str, str]:
                return git("-C", ambient, "config", "--local", "--list"), git(
                    "-C", ambient, "for-each-ref"
                )

            def case() -> tuple[Any, Any]:
                steps = [["config", "push.default", "upstream"], ["branch", "-q", "release/1"]]
                built = guard._build_selftest_repo(repo, steps)
                return built, guard._git_stdout(repo, ["config", "push.default"])

            before = state()
            with (
                mock.patch.dict(os.environ, {"GIT_DIR": ambient_dir}),
                mock.patch.object(guard, "_selftest_cases", case),
            ):
                result = guard._selftest()
                restored = os.environ.get("GIT_DIR")
            self.assertEqual(result, (True, "upstream"))
            self.assertEqual(state(), before)
            self.assertEqual(restored, ambient_dir)


class TestBarePushRootedDirectoryOnWindows(unittest.TestCase):
    """A rooted directory with no drive segment is unresolved where Git Bash and Windows Python disagree.

    Git Bash resolves `/repos/wt-example` under the Git install root while Windows Python joins it
    onto the session drive. Reading the branch there would let a failed `cd` push from the
    session's own branch. The decision is pure logic, so it runs on POSIX with the Windows regime
    switched on and the branch lookup replaced.
    """

    def _guard(self) -> types.ModuleType:
        spec = importlib.util.spec_from_file_location("guard_rooted", HERE / "gh-write-guard.py")
        if spec is None or spec.loader is None:
            self.fail("the guard did not load as a module")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        return guard

    def _branch(
        self, guard: types.ModuleType, msys: bool, c_dirs: list[str], cd: str | None
    ) -> Any:
        """The branch a push reads after a `cd` to `cd`, if any, then each `-C` in `c_dirs`."""
        with (
            mock.patch.object(guard, "_MSYS_DRIVE_PATHS", msys),
            mock.patch.object(guard, "_current_push_branch", return_value="feature/example"),
        ):
            cwd = guard._cd("/c/session", [cd]) if cd else "/c/session"
            return guard._bare_push_branch(cwd, c_dirs, None)

    def test_a_rooted_cd_without_a_drive_is_unresolved_on_windows(self) -> None:
        guard = self._guard()
        got = self._branch(guard, True, [], "/repos/wt-example")
        self.assertIs(got, guard._UNRESOLVED)

    def test_a_rooted_dash_c_without_a_drive_is_unresolved_on_windows(self) -> None:
        guard = self._guard()
        got = self._branch(guard, True, ["/repos/wt-example"], None)
        self.assertIs(got, guard._UNRESOLVED)

    def test_a_drive_spelling_still_resolves_on_windows(self) -> None:
        guard = self._guard()
        self.assertEqual(self._branch(guard, True, [], "/c/repos/wt-example"), "feature/example")
        self.assertEqual(
            self._branch(guard, True, ["D:/repos/wt-example"], None), "feature/example"
        )

    def test_a_rooted_directory_still_resolves_off_windows(self) -> None:
        guard = self._guard()
        self.assertEqual(self._branch(guard, False, [], "/repos/wt-example"), "feature/example")


class TestDeleteOnlyPushInPrimaryCheckout(unittest.TestCase):
    """Requirement 6 exempts a delete-only push, and requirement 4 still judges its branch.

    The exemption lifts only the working-tree test. So a branch whose live rules forbid deletion
    still denies from a primary checkout. The guard's own self-test holds the allowed shapes.
    """

    def _classify(self, cmd: str, rules: Mapping[str, set[str]]) -> Any:
        spec = importlib.util.spec_from_file_location("guard_delete", HERE / "gh-write-guard.py")
        if spec is None or spec.loader is None:
            self.fail("the guard did not load as a module")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        return guard.classify(
            cmd,
            cwd="/c/work/primary",
            origin=("example", "repo"),
            current_branch="develop",
            rules_lookup=lambda b: rules.get(b, set()),
            environ={},
            primary_checkout_lookup=lambda _d: True,
            ref_resolver=lambda _d, _r: True,
        )

    def test_a_deletion_rule_still_denies(self) -> None:
        for cmd in ("git push origin --delete feature/example", "git push origin :feature/example"):
            decision, reason = self._classify(cmd, {"feature/example": {"deletion"}})
            self.assertEqual(decision, "deny", cmd)
            self.assertIn("forbid deletion", reason)


class TestBarePushAfterABranchSwitch(unittest.TestCase):
    """A switch in the same command adds every protected default, and the branch read keeps its own reason."""

    def test_the_branch_read_is_denied_on_its_own_rule(self) -> None:
        spec = importlib.util.spec_from_file_location("guard_switch", HERE / "gh-write-guard.py")
        if spec is None or spec.loader is None:
            self.fail("the guard did not load as a module")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        rules = {"release": {"pull_request"}}
        decision, reason = guard.classify(
            "git push origin; git switch develop",
            cwd="/c/work/wt",
            origin=("example", "repo"),
            current_branch="release",
            rules_lookup=lambda b: rules.get(b, set()),
            environ={},
            primary_checkout_lookup=lambda _d: False,
            ref_resolver=lambda _d, _r: True,
        )
        self.assertEqual(decision, "deny")
        self.assertIn("'release', whose rules require a pull request", reason)


@unittest.skipUnless(os.name == "posix", "the containment prefix and the sweep act on Linux only")
class TestContainmentHookSelftests(unittest.TestCase):
    """The prefix's and the sweep's own matrices, the session tree's cases included, run in this suite.

    Both run every systemd and process-table answer from a synthetic fixture.
    So neither starts a
    scope, sets a slice's ceiling, or stops anything on the machine running the suite.
    """

    def _selftest(self, name: str) -> None:
        done = subprocess.run(
            [sys.executable, str(HERE / name), "--selftest"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=60,
            check=False,
        )
        fails = [line for line in done.stdout.splitlines() if "FAIL" in line]
        self.assertEqual(done.returncode, 0, "\n".join(fails) + done.stderr)
        self.assertIn("SELFTEST PASS", done.stdout)

    def test_the_prefix_selftest_passes(self) -> None:
        self._selftest(install.CONTAIN_NAME)

    def test_the_sweep_selftest_passes(self) -> None:
        self._selftest(install.SWEEP_NAME)


@unittest.skipIf(os.name == "nt", "the stub launchers are POSIX shell scripts")
class TestArchiveStampReport(StampCase):
    """A stamp recording an archive commit is judged on the payload, as a git stamp is."""

    COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def test_an_install_handed_a_commit_by_an_archive_tree_reads_as_current_and_names_it(
        self,
    ) -> None:
        # A copy of the whole kit outside any repository is too heavy for this case.
        # The stamp shape the installer writes and the report reads is exercised instead.
        self.assertEqual(run(self.home).returncode, 0)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["source"] = {"vcs": "archive", "commit": self.COMMIT, "dirty": False}
        self.stamp.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("hub 0123456", r.stdout)
        self.assertIn("installed from a fetched archive at 0123456", r.stdout)
        self.assertIn("CURRENT", r.stdout)

    def test_a_stamp_naming_no_commit_is_current_with_a_note_rather_than_stale(self) -> None:
        self.assertEqual(run(self.home).returncode, 0)
        stamp = json.loads(self.stamp.read_text(encoding="utf-8"))
        stamp["source"] = {"vcs": "none"}
        self.stamp.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("named no commit", r.stdout)


class TestLauncher(StampCase):
    """A hook command naming an interpreter that never runs the hook fails open, so each is run first."""

    def _stub(self, name: str, body: str) -> pathlib.Path:
        """A `name` executable in its own directory that runs the shell `body`, standing in for a broken interpreter."""
        where = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        stub = where / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
        return stub

    def _path_first(self, directory: pathlib.Path) -> None:
        """Patch PATH so `directory` is searched first, for this case and every installer it starts."""
        patcher = mock.patch.dict(
            os.environ, {"PATH": f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_this_interpreter_passes_the_probe(self) -> None:
        self.assertIsNone(install.launcher_problem(sys.executable))

    def test_a_stub_exiting_zero_is_refused(self) -> None:
        """Presence and a zero exit are what the probe replaced, and a stub has both."""
        problem = install.launcher_problem(str(self._stub("python3", "exit 0")))
        assert problem is not None
        self.assertIn("did not run the version probe", problem)

    def test_a_stub_failing_keeps_its_stderr_in_the_reason(self) -> None:
        stub = self._stub("python3", "echo 'cannot run scripts' >&2; exit 9")
        problem = install.launcher_problem(str(stub))
        assert problem is not None
        self.assertIn("exit 9", problem)
        self.assertIn("cannot run scripts", problem)

    def test_an_interpreter_below_the_floor_is_refused(self) -> None:
        stub = self._stub("python3", f"echo {install.LAUNCHER_TOKEN} 3 10")
        problem = install.launcher_problem(str(stub))
        assert problem is not None
        self.assertIn("below the 3.11 floor", problem)

    def test_a_malformed_version_is_refused_and_the_next_candidate_tried(self) -> None:
        """A stub printing the token over a non-numeric version is a refusal, not a crash."""
        stub = self._stub("python3", f"echo {install.LAUNCHER_TOKEN} 3a 11")
        problem = install.launcher_problem(str(stub))
        assert problem is not None
        self.assertIn("malformed version probe", problem)
        self._path_first(stub.parent)
        launcher, rejected = install.hook_launcher()
        expected, skipped = this_launcher_and_skips()
        self.assertEqual(launcher, expected)
        self.assertEqual(len(rejected), 1 + skipped, rejected)

    @unittest.skipUnless(shutil.which("bash"), "install.sh is a bash wrapper")
    def test_install_sh_passes_over_a_python_that_prints_ok_and_fails(self) -> None:
        """The wrapper's probe reads the exit status as well as the output."""
        stub = self._stub("python3", "echo ok; exit 3")
        (stub.parent / "python").symlink_to(sys.executable)
        env = {**os.environ, "PATH": f"{stub.parent}{os.pathsep}/usr/bin{os.pathsep}/bin"}
        env["CLAUDE_HOME"] = str(self.home)
        r = subprocess.run(
            ["bash", str(install.HERE / "install.sh"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Passed over python3", r.stderr)
        self.assertFalse(self.home.exists())

    def _venv(self, cfg: str) -> pathlib.Path:
        """A venv directory holding `bin/python3`, a link to this interpreter, and a `pyvenv.cfg` of `cfg`."""
        venv = pathlib.Path(tempfile.mkdtemp(dir=self.tmp)) / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python3").symlink_to(this_launcher())
        (venv / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
        return venv

    def test_a_python3_inside_a_venv_yields_the_interpreter_it_was_made_from(self) -> None:
        """A venv's interpreter goes when the venv does, which would leave every hook failing to spawn."""
        base = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (base / "python3").symlink_to(this_launcher())
        venv = self._venv(f"home = {base}\nversion = 3\n")
        self.assertEqual(
            install.base_interpreters(str(venv / "bin" / "python3")),
            [str(base / "python3"), str(venv / "bin" / "python3")],
        )
        self._path_first(venv / "bin")
        launcher, rejected = install.hook_launcher()
        self.assertEqual(launcher, str(base / "python3"), rejected)
        plain = str(base / "python3")
        self.assertEqual(install.base_interpreters(plain), [plain])

    def test_an_older_python3_beside_the_venv_base_falls_through_to_its_executable(self) -> None:
        """A `python3.12 -m venv` where `home`'s `python3` is 3.10 still installs, under the recorded executable."""
        base = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (base / "python3").write_text(
            f"#!/bin/sh\necho {install.LAUNCHER_TOKEN} 3 10\n", encoding="utf-8"
        )
        (base / "python3").chmod(0o755)
        real = pathlib.Path(tempfile.mkdtemp(dir=self.tmp)) / "python3.12"
        real.symlink_to(this_launcher())
        venv = self._venv(f"home = {base}\nexecutable = {real}\n")
        self._path_first(venv / "bin")
        launcher, rejected = install.hook_launcher()
        self.assertEqual(launcher, str(real), rejected)
        self.assertIn("below the 3.11 floor", rejected[0])

    def test_a_venv_whose_only_base_is_below_the_floor_installs_under_its_own_interpreter(
        self,
    ) -> None:
        """With no `executable` recorded and an old `home` python3, the venv's own interpreter is the one left."""
        base = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (base / "python3").write_text(
            f"#!/bin/sh\necho {install.LAUNCHER_TOKEN} 3 10\n", encoding="utf-8"
        )
        (base / "python3").chmod(0o755)
        venv = self._venv(f"home = {base}\n")
        self._path_first(venv / "bin")
        launcher, rejected = install.hook_launcher()
        self.assertEqual(launcher, str(venv / "bin" / "python3"), rejected)
        self.assertIn("below the 3.11 floor", rejected[0])

    def test_a_venv_whose_base_is_gone_keeps_its_own_interpreter(self) -> None:
        """A `pyvenv.cfg` naming no interpreter that exists leaves the candidate to the probe."""
        venv = self._venv(f"home = {self.tmp}/gone\nexecutable = {self.tmp}/gone/python3\n")
        exe = str(venv / "bin" / "python3")
        self.assertEqual(install.base_interpreters(exe), [exe])

    def test_exec_form_on_windows_spawns_only_a_real_exe(self) -> None:
        """A pyenv-win `.bat` shim passes the probe through cmd and fails Claude Code's exec-form spawn."""
        shim = "C:\\Users\\x\\.pyenv\\pyenv-win\\shims\\python3.bat"
        problem = install.exec_spawn_problem(shim, windows=True)
        assert problem is not None
        self.assertIn("not a .exe", problem)
        self.assertIsNone(install.exec_spawn_problem("C:\\Python313\\python.exe", windows=True))
        self.assertIsNone(install.exec_spawn_problem(shim, windows=False))

    def _shim(self, body: str, parent: str = "shims", name: str = "python3") -> pathlib.Path:
        shim_dir = pathlib.Path(self.tmp) / parent / "shims"
        shim_dir.mkdir(parents=True, exist_ok=True)
        shim = shim_dir / name
        shim.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        shim.chmod(0o755)
        return shim

    def test_a_version_manager_shim_is_passed_over_and_names_where_to_run_instead(self) -> None:
        """A shim picks its interpreter per directory when the hook runs, so it is never registered."""
        real = self._stub("python3", f"echo {install.LAUNCHER_TOKEN} 3 12")
        shim = self._shim(
            f'case "$2" in *sys.executable*) echo "{real}";; *) exec "{sys.executable}" "$@";; esac',
            ".pyenv",
        )
        problem = install.shim_problem(str(shim))
        assert problem is not None
        self.assertIn("version-manager shim", problem)
        self.assertEqual(install.shim_target(str(shim)), str(real))
        self._path_first(shim.parent)
        launcher, rejected = install.hook_launcher()
        self.assertNotEqual(launcher, str(shim))
        self.assertIn("version-manager shim", rejected[0])
        self.assertFalse([r for r in rejected if "instead" in r], rejected)

    def test_a_bare_name_resolving_to_a_shim_and_a_scoop_exe_shim(self) -> None:
        shim = self._shim(f'exec "{sys.executable}" "$@"', "pyenv")
        self._path_first(shim.parent)
        problem = install.shim_problem("python3")
        assert problem is not None
        self.assertIn("version-manager shim", problem)
        scoop = self._shim(f'exec "{sys.executable}" "$@"', "scoop", "python3.exe")
        self.assertIsNone(install.shim_problem(str(scoop)))
        self.assertIsNone(install.shim_problem(sys.executable))

    def test_the_interpreter_a_shim_names_must_be_usable_and_not_a_shim_or_this_one(self) -> None:
        old = self._stub("old-python", f"echo {install.LAUNCHER_TOKEN} 3 10")
        other_shim = self._shim(f"echo {install.LAUNCHER_TOKEN} 3 12", "mise")
        good = self._stub("python3", f"echo {install.LAUNCHER_TOKEN} 3 12")
        for label, body in (
            ("below the floor", f'echo "{old}"'),
            ("this interpreter", f'echo "{sys.executable}"'),
            ("another shim passing the probe", f'echo "{other_shim}"'),
            ("a good one but exiting non-zero", f'echo "{good}"; exit 3'),
            ("nothing", "exit 0"),
        ):
            with self.subTest(label):
                self.assertIsNone(install.shim_target(str(self._shim(body, f"case-{label}"))))

    def test_a_link_to_a_shim_is_a_shim_and_a_link_to_an_interpreter_is_not(self) -> None:
        shim = self._shim(f'exec "{sys.executable}" "$@"', "asdf")
        alias = pathlib.Path(self.tmp) / "bin" / "python3"
        alias.parent.mkdir()
        alias.symlink_to(shim)
        problem = install.shim_problem(str(alias))
        assert problem is not None
        self.assertIn("version-manager shim", problem)
        plain = pathlib.Path(self.tmp) / "bin" / "python"
        plain.symlink_to(sys.executable)
        self.assertIsNone(install.shim_problem(str(plain)))

    def _link(self, link: str | pathlib.Path, target: str | pathlib.Path) -> pathlib.Path:
        """Make `link` a symlink to `target`, as written, creating its directory."""
        link = pathlib.Path(link)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        return link

    def _chain(self, hops: int, target: str | pathlib.Path) -> pathlib.Path:
        """A chain of `hops` links ending at `target`, each in a directory not named `shims`, returning its first link."""
        link = pathlib.Path(target)
        for hop in range(hops):
            link = self._link(pathlib.Path(self.tmp) / "chain" / f"hop-{hop}" / "python3", link)
        return link

    def test_the_link_walk_judges_the_launcher_and_up_to_the_bound(self) -> None:
        """An alias chain of exactly the bound is caught, and one hop past it is not judged."""
        self.assertEqual(install.SHIM_LINK_HOPS, 8)
        shim = self._shim(f'exec "{sys.executable}" "$@"', "pyenv")
        at_bound = self._chain(install.SHIM_LINK_HOPS, shim)
        self.assertEqual(install.shim_path(str(at_bound)), str(shim))
        past_bound = self._link(pathlib.Path(self.tmp) / "past" / "python3", at_bound)
        self.assertIsNone(install.shim_path(str(past_bound)))

    def test_a_link_loop_ends_at_the_bound(self) -> None:
        first = pathlib.Path(self.tmp) / "loop" / "a"
        self._link(pathlib.Path(self.tmp) / "loop" / "b", first)
        self._link(first, pathlib.Path(self.tmp) / "loop" / "b")
        self.assertIsNone(install.shim_path(str(first)))

    def test_a_relative_link_and_a_two_hop_chain_to_a_shim_are_shims(self) -> None:
        """`os.readlink` returns a relative target as written, so it is read from the link's own directory."""
        self._shim(f"echo {install.LAUNCHER_TOKEN} 3 12", "pyenv")
        relative = self._link(
            pathlib.Path(self.tmp) / "bin" / "python3",
            os.path.join("..", "pyenv", "shims", "python3"),
        )
        self.assertEqual(os.readlink(relative), os.path.join("..", "pyenv", "shims", "python3"))
        two_hop = self._link(pathlib.Path(self.tmp) / "other" / "python3", relative)
        for label, alias in (("relative", relative), ("two hops", two_hop)):
            with self.subTest(label):
                problem = install.shim_problem(str(alias))
                assert problem is not None
                self.assertIn("version-manager shim", problem)
                naming = self._shim(f'echo "{alias}"', f"case-{label}")
                self.assertIsNone(install.shim_target(str(naming)))

    def test_a_relative_link_and_a_two_hop_chain_to_an_interpreter_are_not_shims(self) -> None:
        """The relative target is counted from the physical directory, as the kernel resolves `..`."""
        bin_dir = pathlib.Path(self.tmp) / "bin"
        bin_dir.mkdir()
        relative = self._link(
            bin_dir / "python3",
            os.path.relpath(os.path.realpath(sys.executable), os.path.realpath(bin_dir)),
        )
        two_hop = self._link(pathlib.Path(self.tmp) / "other" / "python3", relative)
        for label, alias in (("relative", relative), ("two hops", two_hop)):
            with self.subTest(label):
                self.assertEqual(os.path.realpath(alias), os.path.realpath(sys.executable))
                self.assertIsNone(install.shim_problem(str(alias)))

    def test_a_directory_aliasing_a_shims_directory_hides_no_shim(self) -> None:
        """The launcher's own name is no link, so only the resolved directory shows the shim."""
        shim = self._shim(f'exec "{sys.executable}" "$@"', "pyenv")
        alias_dir = self._link(pathlib.Path(self.tmp) / "opt" / "bin", shim.parent)
        alias = alias_dir / "python3"
        self.assertEqual(install.shim_path(str(alias)), str(alias))
        naming = self._shim(f'echo "{alias}"', "case-alias")
        self.assertIsNone(install.shim_target(str(naming)))
        self._path_first(alias_dir)
        launcher, rejected = install.hook_launcher()
        self.assertNotEqual(launcher, str(alias))
        self.assertIn("version-manager shim", rejected[0])

    def test_a_directory_aliasing_a_plain_directory_keeps_the_launcher_as_written(self) -> None:
        """Resolving the directory only adds rejections, so a working interpreter is still chosen by its own path."""
        plain = pathlib.Path(self.tmp) / "real" / "bin"
        self._link(plain / "python3", sys.executable)
        alias_dir = self._link(pathlib.Path(self.tmp) / "opt" / "bin", plain)
        alias = alias_dir / "python3"
        self.assertIsNone(install.shim_problem(str(alias)))
        self._path_first(alias_dir)
        launcher, _ = install.hook_launcher()
        self.assertEqual(launcher, str(alias))

    def test_a_failing_shim_reports_its_own_failure_first(self) -> None:
        shim = self._shim("exit 9", "pyenv")
        self._path_first(shim.parent)
        _, rejected = install.hook_launcher()
        self.assertIn("did not run the version probe", rejected[0])
        self.assertNotIn("version-manager shim", rejected[0])

    def test_an_unstartable_shim_has_no_target(self) -> None:
        missing = pathlib.Path(self.tmp) / "gone" / "shims" / "python3"
        self.assertIsNone(install.shim_target(str(missing)))

    def test_a_shim_alone_installs_nothing_and_says_where_to_run_instead(self) -> None:
        real = self._stub("python3", f"echo {install.LAUNCHER_TOKEN} 3 12")
        shim = self._shim(f'case "$1" in -c) echo "{real}";; esac', "mise")
        self._path_first(shim.parent)
        with mock.patch.object(sys, "executable", str(shim)):
            launcher, rejected = install.hook_launcher()
        self.assertIsNone(launcher)
        self.assertIn(f"run the installer under {str(real)!r} instead", rejected[-1])

    def test_a_missing_launcher_is_refused(self) -> None:
        problem = install.launcher_problem(str(pathlib.Path(self.tmp) / "no-such-python"))
        assert problem is not None
        self.assertIn("could not be run", problem)

    def test_a_broken_python3_on_path_falls_back_to_this_interpreter(self) -> None:
        self._path_first(self._stub("python3", "exit 0").parent)
        launcher, rejected = install.hook_launcher()
        expected, skipped = this_launcher_and_skips()
        self.assertEqual(launcher, expected)
        self.assertEqual(len(rejected), 1 + skipped, rejected)
        self.assertIn("python3'", rejected[0])

    def test_no_working_candidate_yields_no_launcher(self) -> None:
        self._path_first(self._stub("python3", "exit 0").parent)
        broken = self._stub("python", "exit 0")
        with mock.patch.object(sys, "executable", str(broken)):
            launcher, rejected = install.hook_launcher()
        self.assertIsNone(launcher)
        self.assertEqual(len(rejected), 2, rejected)

    def test_no_launcher_installs_nothing(self) -> None:
        env = {
            "CLAUDE_HOME": str(self.home),
            install.LOCAL_INSTRUCTIONS_ENV: str(local_file(self.home)),
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(install, "hook_launcher", return_value=(None, ["'x' stub"])),
            mock.patch.object(sys, "argv", ["install.py"]),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            self.assertEqual(install.main(), 1)
        self.assertIn("Nothing was installed", err.getvalue())
        self.assertIn("'x' stub", err.getvalue())
        self.assertFalse(self.home.exists())

    def test_an_install_past_a_broken_python3_registers_this_interpreter(self) -> None:
        stub = self._stub("python3", "exit 0")
        self._path_first(stub.parent)
        r = self.install()
        self.assertIn(f"passed over {os.path.abspath(stub)!r}", r.stdout)
        settings = json.loads((self.home / "settings.json").read_text(encoding="utf-8"))
        guard = self.home / "hooks" / install.GUARD_NAME
        entries = [h for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]
        expected = {
            "type": "command",
            **install.hook_command(this_launcher(), guard),
        }
        self.assertIn(expected, entries)

    def test_report_flags_a_registered_launcher_that_cannot_run(self) -> None:
        """A host installed before the probe keeps its launcher, and only the report can say so."""
        self.install()
        stub = self._stub("python3", "exit 0")
        settings = self.home / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        guard = self.home / "hooks" / install.GUARD_NAME
        for label, entry in (
            ("exec form", install.hook_command(str(stub), guard)),
            ("shell form", {"command": f'"{stub}" "{guard}"'}),
        ):
            with self.subTest(form=label):
                data["hooks"]["PreToolUse"][0]["hooks"][0] = {"type": "command", **entry}
                settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                r = run(self.home, "--report")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("names a launcher that cannot run the write guard", r.stdout)

    def test_report_flags_a_registered_version_manager_shim(self) -> None:
        """A shim passes the probe in the report's own directory, so only the shim check catches it."""
        self.install()
        shim_dir = pathlib.Path(self.tmp) / ".pyenv" / "shims"
        shim_dir.mkdir(parents=True)
        shim = shim_dir / "python3"
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        settings = self.home / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        guard = self.home / "hooks" / install.GUARD_NAME
        data["hooks"]["PreToolUse"][0]["hooks"][0] = {
            "type": "command",
            **install.hook_command(str(shim), guard),
        }
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        r = run(self.home, "--report")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("version-manager shim", r.stdout)
        self.assertIn("can fail to run the write guard", r.stdout)

    def test_a_registration_in_another_shape_is_not_run(self) -> None:
        """What a composed command executes is not decidable from its string, so nothing in it is run."""
        guard = self.home / "hooks" / install.GUARD_NAME
        for command in (f"bash -c 'python3 {guard}'", f"{guard}", f'"python3" "{guard}" | cat'):
            with self.subTest(command=command):
                self.assertIsNone(install.registered_launcher({"command": command}, guard))
        shell = {"command": f"python3 {guard}"}
        self.assertEqual(install.registered_launcher(shell, guard), "python3")


if __name__ == "__main__":
    unittest.main(verbosity=1)
