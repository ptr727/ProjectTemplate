#!/usr/bin/env python3
"""Tests for host-setup/agent-safety/global_rules.py, the writer of Codex's and opencode's global rules.

Every case points CODEX_HOME, XDG_CONFIG_HOME, and the host-local file at a throwaway directory.
It also withholds the real CLIs from PATH.
The WSL cases also stand in for the two /proc files the writer reads.
No case therefore reads or writes the invoking user's own files.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

import no_live_gh

ROOT = Path(__file__).resolve().parent.parent
AGENT_SAFETY = ROOT / "host-setup" / "agent-safety"
SCRIPT = AGENT_SAFETY / "global_rules.py"
CLAUDE_INSTALL = AGENT_SAFETY / "claude" / "install.py"

sys.path.insert(0, str(AGENT_SAFETY))
import global_rules
from test_hub_fetch_run import InterruptExitCases

# Either wording, since a subprocess case on a WSL host reads that host's own /proc/version.
CODEX_DIR_ONLY = r"\(config directory present, no (codex CLI on PATH\)|Linux `codex` found on PATH, and a Windows)"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.codex = self.root / "codex"
        self.xdg = self.root / "xdg"
        self.opencode = self.xdg / "opencode"
        self.local = self.root / "local.md"
        self.empty_bin = self.root / "bin"
        self.empty_bin.mkdir()
        self.env = {
            **os.environ,
            "PYTHONIOENCODING": "utf-8",
            "CODEX_HOME": str(self.codex),
            "XDG_CONFIG_HOME": str(self.xdg),
            "AGENT_FLEET_LOCAL_INSTRUCTIONS": str(self.local),
            # No codex or opencode CLI is on this PATH, so presence is decided by the directories alone.
            "PATH": str(self.empty_bin),
            "HOME": str(self.root / "home"),
            # Path.home() reads USERPROFILE on Windows rather than HOME.
            "USERPROFILE": str(self.root / "home"),
        }
        self.env.pop("WSL_DISTRO_NAME", None)

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=self.env,
            timeout=60,
        )

    def install_both(self) -> None:
        self.codex.mkdir()
        self.opencode.mkdir(parents=True)


class TestPresence(Case):
    def test_a_missing_agent_is_skipped_and_nothing_is_created(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("not installed, skipped"), 2)
        self.assertFalse(self.codex.exists())
        self.assertFalse(self.xdg.exists())

    def test_a_report_with_no_agent_present_exits_zero(self) -> None:
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_config_directory_makes_an_agent_present(self) -> None:
        self.codex.mkdir()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.codex / "AGENTS.md").is_file())
        self.assertFalse(self.opencode.exists())

    def test_a_cli_on_path_makes_an_agent_present_and_creates_its_directory(self) -> None:
        # Windows finds a command on PATH only through a PATHEXT extension.
        cli = self.empty_bin / ("opencode.cmd" if os.name == "nt" else "opencode")
        cli.write_text("#!/bin/sh\n", encoding="utf-8")
        cli.chmod(0o755)
        result = self.run_script("--agent", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.opencode / "AGENTS.md").is_file())

    def test_a_relative_xdg_config_home_is_treated_as_unset(self) -> None:
        self.env["XDG_CONFIG_HOME"] = "relative/config"
        home_config = Path(self.env["HOME"]) / ".config" / "opencode"
        home_config.mkdir(parents=True)
        result = self.run_script("--agent", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((home_config / "AGENTS.md").is_file())
        self.assertFalse((Path.cwd() / "relative").exists())

    def test_codex_home_defaults_to_the_users_codex_directory(self) -> None:
        del self.env["CODEX_HOME"]
        (Path(self.env["HOME"]) / ".codex").mkdir(parents=True)
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((Path(self.env["HOME"]) / ".codex" / "AGENTS.md").is_file())


class TestContent(Case):
    def test_the_file_is_the_kits_rendering_with_only_the_header_changed(self) -> None:
        self.install_both()
        self.local.write_text("A constructed host note.\n", encoding="utf-8")
        self.assertEqual(self.run_script().returncode, 0)
        kit = global_rules.load_kit()
        with mock.patch.dict(os.environ, {"AGENT_FLEET_LOCAL_INSTRUCTIONS": str(self.local)}):
            kit_render: str = kit.render_instructions(self.local, "A constructed host note.")
        written = (self.codex / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(
            written.split("\n\n", 2)[2],
            kit_render.split("\n\n", 1)[1],
            "the body must match the kit",
        )
        self.assertIn("global_rules.py", written.split("\n", 1)[0])
        self.assertNotIn("global_rules.py", kit_render)
        self.assertEqual(written, (self.opencode / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn("A constructed host note.", written)

    def test_a_local_file_carrying_a_kit_marker_stops_the_run(self) -> None:
        self.install_both()
        self.local.write_text("<!-- agent-safety v1 start -->\n", encoding="utf-8")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Nothing was written", result.stderr)
        self.assertFalse((self.codex / "AGENTS.md").exists())


class TestPresenceReason(Case):
    def test_a_config_directory_alone_says_so_in_the_report_and_the_setup(self) -> None:
        self.codex.mkdir()
        setup = self.run_script("--agent", "codex")
        self.assertRegex(setup.stdout, CODEX_DIR_ONLY)
        report = self.run_script("--report", "--agent", "codex")
        self.assertIn("CURRENT", report.stdout)
        self.assertRegex(report.stdout, CODEX_DIR_ONLY)

    def test_a_dry_run_says_it_too(self) -> None:
        self.codex.mkdir()
        result = self.run_script("--dry-run", "--agent", "codex")
        self.assertRegex(result.stdout, CODEX_DIR_ONLY)

    @unittest.skipUnless(
        shutil.which("pwsh") and os.name != "nt", "drives the PowerShell wrapper on Linux"
    )
    def test_the_powershell_wrapper_reports_the_same_reason(self) -> None:
        pwsh = shutil.which("pwsh")
        assert pwsh is not None
        (self.empty_bin / "python3").symlink_to(sys.executable)
        self.codex.mkdir()
        script = ROOT / "host-setup" / "windows" / "install-global-rules.ps1"
        result = subprocess.run(
            [pwsh, "-NoProfile", "-File", str(script), "-Report"],
            capture_output=True, text=True, encoding="utf-8", check=False, env=self.env, timeout=120,
        )  # fmt: skip
        self.assertRegex(result.stdout, CODEX_DIR_ONLY)

    def test_a_cli_on_path_prints_no_suffix(self) -> None:
        # Windows finds a command on PATH only through a PATHEXT extension.
        cli = self.empty_bin / ("codex.cmd" if os.name == "nt" else "codex")
        cli.write_text("#!/bin/sh\n", encoding="utf-8")
        cli.chmod(0o755)
        self.codex.mkdir()
        for args in ((), ("--report",)):
            result = self.run_script("--agent", "codex", *args)
            self.assertNotIn("config directory present", result.stdout)


@unittest.skipIf(os.name == "nt", "WSL is Linux, and the mount table names POSIX paths")
class TestWindowsCopyUnderWsl(Case):
    """Under WSL a CLI on a Windows drive is not the Linux one."""

    def setUp(self) -> None:
        super().setUp()
        self.drive = self.root / "windows-c"
        self.linux_bin = self.root / "linux-bin"
        for folder in (self.drive, self.linux_bin):
            folder.mkdir()
        self.proc_version = self.root / "version"
        self.mounts = self.root / "mountinfo"
        self.mounts.write_text(
            f"148 68 0:78 / {self.drive} rw - 9p C:\\134 rw,aname=drvfs;path=C:\\;uid=1000\n",
            encoding="utf-8",
        )
        self.kernel("Linux version 6.6.0-microsoft-standard-WSL2")
        for command in ("codex", "opencode"):
            self.stub(self.drive, command)

    def kernel(self, version: str) -> None:
        self.proc_version.write_text(version + "\n", encoding="utf-8")

    def stub(self, folder: Path, command: str) -> None:
        cli = folder / command
        cli.write_text("#!/bin/sh\n", encoding="utf-8")
        cli.chmod(0o755)

    def dry_run(self, *folders: Path, distro: str = "") -> str:
        env = {**self.env, "PATH": os.pathsep.join(str(f) for f in folders)}
        if distro:
            env["WSL_DISTRO_NAME"] = distro
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(global_rules, "PROC_VERSION", self.proc_version),
            mock.patch.object(global_rules, "MOUNT_TABLE", self.mounts),
            contextlib.redirect_stdout(out),
        ):
            args = global_rules.build_parser().parse_args(["--dry-run"])
            self.assertEqual(global_rules.run(args), 0)
        return out.getvalue()

    def test_a_windows_only_copy_is_skipped_and_the_reason_is_said(self) -> None:
        out = self.dry_run(self.drive)
        for command in ("codex", "opencode"):
            self.assertIn(
                f"{command}: not installed, skipped (no Linux `{command}` found on PATH, "
                "and a Windows copy is not counted)",
                out,
            )

    def test_the_distro_name_alone_marks_wsl(self) -> None:
        self.kernel("Linux version 6.6.0-generic")
        out = self.dry_run(self.drive, distro="Debian")
        self.assertEqual(out.count("not installed, skipped"), 2)

    def test_a_linux_copy_later_on_path_is_found(self) -> None:
        for command in ("codex", "opencode"):
            self.stub(self.linux_bin, command)
        out = self.dry_run(self.drive, self.linux_bin)
        self.assertEqual(out.count("would be written"), 2)
        self.assertNotIn("config directory present", out)

    def test_a_linux_config_directory_still_counts(self) -> None:
        self.codex.mkdir()
        out = self.dry_run(self.drive)
        self.assertIn(
            "AGENTS.md would be written (config directory present, no Linux `codex` found on PATH, "
            "and a Windows copy is not counted)",
            out,
        )

    def test_outside_wsl_the_same_folder_counts_and_the_note_is_unchanged(self) -> None:
        self.kernel("Linux version 6.6.0-generic")
        self.assertEqual(self.dry_run(self.drive).count("would be written"), 2)
        self.codex.mkdir()
        out = self.dry_run(self.linux_bin)
        self.assertIn("(config directory present, no codex CLI on PATH)", out)
        self.assertIn("opencode: not installed, skipped\n", out)

    def test_native_windows_is_never_wsl(self) -> None:
        with (
            mock.patch.dict(os.environ, {"WSL_DISTRO_NAME": "Debian"}),
            mock.patch.object(os, "name", "nt"),
        ):
            answer = global_rules.in_wsl()
        self.assertFalse(answer)


class TestNote(Case):
    def test_both_files_carry_the_no_hook_note_directly_under_the_header(self) -> None:
        self.install_both()
        self.assertEqual(self.run_script().returncode, 0)
        for path in (self.codex / "AGENTS.md", self.opencode / "AGENTS.md"):
            with self.subTest(path=path.parent.name):
                lines = path.read_text(encoding="utf-8").split("\n")
                self.assertTrue(lines[0].startswith("<!-- Written by ProjectTemplate"))
                self.assertEqual(lines[1], "")
                self.assertEqual(lines[2], global_rules.NOTE)
                self.assertIn("no hook guards its sessions yet", lines[2])
                self.assertIn("describe Claude Code only", lines[2])
                self.assertNotIn("#781", lines[2])

    def test_the_block_text_is_not_edited(self) -> None:
        self.install_both()
        self.run_script()
        kit = global_rules.load_kit()
        with mock.patch.dict(os.environ, {"AGENT_FLEET_LOCAL_INSTRUCTIONS": str(self.local)}):
            claude: str = kit.render_instructions(self.local, "")
        written = (self.codex / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(written.split("\n\n", 2)[2], claude.split("\n\n", 1)[1])

    def test_the_claude_render_is_byte_unchanged(self) -> None:
        kit = global_rules.load_kit()
        with mock.patch.dict(os.environ, {"AGENT_FLEET_LOCAL_INSTRUCTIONS": str(self.local)}):
            claude: str = kit.render_instructions(self.local, "")
        self.assertTrue(
            claude.startswith("<!-- Written by ProjectTemplate host-setup/agent-safety, which")
        )
        self.assertNotIn(global_rules.NOTE, claude)
        self.assertNotIn("global_rules.py", claude)


class TestOldPython(Case):
    """An interpreter below 3.11 is simulated by removing datetime.UTC before the script runs."""

    def run_old(self, *args: str) -> subprocess.CompletedProcess[str]:
        driver = (
            "import datetime, sys, runpy\n"
            "del datetime.UTC\n"
            f"sys.argv = [{str(SCRIPT)!r}, *{list(args)!r}]\n"
            f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n"
        )
        return subprocess.run(
            [sys.executable, "-c", driver],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=self.env,
            timeout=60,
        )

    def test_with_no_agent_present_it_skips_and_exits_zero(self) -> None:
        for flag in ((), ("--report",)):
            with self.subTest(flag=flag):
                result = self.run_old(*flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.count("not installed, skipped"), 2)

    def test_with_an_agent_present_it_exits_non_zero_naming_the_floor(self) -> None:
        self.codex.mkdir()
        result = self.run_old()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Python 3.11+", result.stderr)
        self.assertFalse((self.codex / "AGENTS.md").exists())


@unittest.skipIf(
    os.name == "nt",
    "the stub interpreters are extension-less shell scripts, which Windows cannot start",
)
class TestWrapperInterpreterChoice(Case):
    """The wrappers prefer a Python 3.11 or newer and fall back to any Python 3 only when none is."""

    PROBE_STUB = """#!/bin/sh
case "$*" in
*">= 11"*) exit {modern} ;;
*"[0] == 3"*) exit 0 ;;
esac
echo "ran-{name}"
"""

    def stub(self, name: str, modern: bool) -> None:
        path = self.empty_bin / name
        path.write_text(
            self.PROBE_STUB.format(name=name, modern=0 if modern else 1), encoding="utf-8"
        )
        path.chmod(0o755)

    def run_wrapper(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        env["PATH"] = os.pathsep.join(
            [str(self.empty_bin), no_live_gh.STUB_DIR, "/usr/bin", "/bin"]
        )
        env.pop("SUDO_USER", None)
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
            timeout=60,
        )

    def wrappers(self) -> list[tuple[str, list[str]]]:
        found = [("bash", ["bash", str(ROOT / "host-setup" / "linux" / "install-global-rules.sh")])]
        pwsh = shutil.which("pwsh")
        if pwsh:
            script = ROOT / "host-setup" / "windows" / "install-global-rules.ps1"
            found.append(("pwsh", [pwsh, "-NoProfile", "-File", str(script)]))
        return found

    def test_a_modern_later_candidate_is_preferred_over_an_older_earlier_one(self) -> None:
        self.stub("python3", modern=False)
        self.stub("python", modern=True)
        for label, command in self.wrappers():
            with self.subTest(wrapper=label):
                result = self.run_wrapper(command)
                self.assertIn("ran-python\n", result.stdout + "\n", result.stderr)
                self.assertNotIn("ran-python3", result.stdout)

    def test_with_no_modern_candidate_the_first_python_3_is_used(self) -> None:
        self.stub("python3", modern=False)
        self.stub("python", modern=False)
        for label, command in self.wrappers():
            with self.subTest(wrapper=label):
                result = self.run_wrapper(command)
                self.assertIn("ran-python3", result.stdout, result.stderr)


class TestKitWrapperReport(Case):
    @unittest.skipUnless(sys.platform != "win32", "runs the Linux wrapper")
    def test_a_report_under_a_dry_run_runs_the_installer_for_real(self) -> None:
        wrapper = ROOT / "host-setup" / "linux" / "install-safety-kit.sh"
        claude_home = self.root / "claude"
        claude_home.mkdir()
        env = {**os.environ, "CLAUDE_HOME": str(claude_home), "HOME": self.env["HOME"]}
        env.pop("SUDO_USER", None)
        report = subprocess.run(
            ["bash", str(wrapper), "--report", "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", check=False, env=env, timeout=60,
        )  # fmt: skip
        self.assertNotIn("[dry run]", report.stdout)
        self.assertIn("NOT INSTALLED", report.stdout)
        install = subprocess.run(
            ["bash", str(wrapper), "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", check=False, env=env, timeout=60,
        )  # fmt: skip
        self.assertIn("[dry run]", install.stdout)
        self.assertEqual(list(claude_home.iterdir()), [])


@unittest.skipIf(sys.platform == "win32", "runs the Linux wrapper")
class TestKitWrapperUnderWsl(Case):
    """A copy of the wrapper reads a kernel version file and a mount table in the test's own directory."""

    def setUp(self) -> None:
        super().setUp()
        text = (ROOT / "host-setup" / "linux" / "install-safety-kit.sh").read_text(encoding="utf-8")
        self.assertIn("/proc/self/mountinfo", text)
        self.assertIn("/proc/version", text)
        self.proc_version = self.root / "version"
        self.mount_table = self.root / "mountinfo"
        self.mount_table.write_text(
            f"148 68 0:78 / {self.root}/mnt/c rw,noatime - 9p drvfs rw,aname=drvfs;path=C:\\;uid=1000\n",
            encoding="utf-8",
        )
        tree = self.root / "tree" / "host-setup"
        self.wrapper = tree / "linux" / "install-safety-kit.sh"
        self.wrapper.parent.mkdir(parents=True)
        self.wrapper.write_text(
            text.replace("/proc/self/mountinfo", str(self.mount_table)).replace(
                "/proc/version", str(self.proc_version)
            ),
            encoding="utf-8",
        )
        installer = tree / "agent-safety" / "claude" / "install.sh"
        installer.parent.mkdir(parents=True)
        installer.write_text("exit 1\n", encoding="utf-8")
        # Only what the wrapper calls, so a claude installed on this host is never on PATH.
        self.tools = self.root / "tools"
        self.tools.mkdir()
        for name in ("dirname", "grep"):
            found = shutil.which(name)
            assert found is not None
            (self.tools / name).symlink_to(found)
        self.windows = self.stub(self.root / "mnt" / "c" / "npm")
        self.linux = self.stub(self.root / "linux")

    def stub(self, directory: Path) -> Path:
        directory.mkdir(parents=True)
        (directory / "claude").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (directory / "claude").chmod(0o755)
        return directory

    def installs(self, *path: Path, distro: str = "Test") -> bool:
        bash = shutil.which("bash")
        assert bash is not None
        env = {
            "PATH": os.pathsep.join(map(str, [*path, self.tools])),
            "HOME": self.env["HOME"],
            "CLAUDE_HOME": str(self.root / "claude-home"),
            "WSL_DISTRO_NAME": distro,
        }
        result = subprocess.run(
            [bash, str(self.wrapper), "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", check=False, env=env, timeout=60,
        )  # fmt: skip
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual("[dry run]" in result.stdout, "is skipped" in result.stdout)
        return "[dry run]" in result.stdout

    def test_a_windows_copy_alone_is_skipped(self) -> None:
        self.assertFalse(self.installs(self.windows))

    def test_the_kernel_version_alone_says_wsl(self) -> None:
        self.proc_version.write_text("Linux version 1.0-Microsoft-standard\n", encoding="utf-8")
        self.assertFalse(self.installs(self.windows, distro=""))

    def test_a_linux_copy_counts_alone_and_in_either_order(self) -> None:
        for order in ((self.linux,), (self.windows, self.linux), (self.linux, self.windows)):
            with self.subTest(order=[p.name for p in order]):
                self.assertTrue(self.installs(*order))

    def test_no_copy_is_skipped(self) -> None:
        self.assertFalse(self.installs())

    def test_outside_wsl_a_folder_under_the_mount_root_is_searched(self) -> None:
        self.assertTrue(self.installs(self.windows, distro=""))

    def test_a_folder_no_drive_is_mounted_on_is_searched(self) -> None:
        self.mount_table.unlink()
        self.assertTrue(self.installs(self.windows))

    def test_a_claude_directory_still_counts(self) -> None:
        (self.root / "claude-home").mkdir()
        self.assertTrue(self.installs(self.windows))


class TestWriting(Case):
    def setUp(self) -> None:
        super().setUp()
        self.install_both()

    def test_a_second_run_changes_nothing(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        before = (self.codex / "AGENTS.md").read_bytes()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("already current"), 2)
        self.assertEqual((self.codex / "AGENTS.md").read_bytes(), before)
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_a_prior_file_this_script_did_not_write_is_backed_up(self) -> None:
        target = self.codex / "AGENTS.md"
        target.write_text("A constructed hand-written note.\n", encoding="utf-8")
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        backups = list(self.codex.glob("AGENTS.md.*.bak"))
        self.assertEqual(len(backups), 1, result.stdout)
        self.assertEqual(
            backups[0].read_text(encoding="utf-8"), "A constructed hand-written note.\n"
        )
        self.assertIn("global_rules.py", target.read_text(encoding="utf-8"))
        self.assertIn("backed up", result.stdout)

    def test_an_unedited_file_whose_rules_changed_is_rewritten_without_a_backup(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        self.local.write_text("A constructed new note.\n", encoding="utf-8")
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.codex.glob("*.bak")), [])
        self.assertIn(
            "A constructed new note.", (self.codex / "AGENTS.md").read_text(encoding="utf-8")
        )

    def test_a_hand_edit_below_the_header_is_backed_up_and_rewritten(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        target = self.codex / "AGENTS.md"
        edited = target.read_text(encoding="utf-8") + "\nA constructed hand edit.\n"
        target.write_text(edited, encoding="utf-8")
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        backups = list(self.codex.glob("AGENTS.md.*.bak"))
        self.assertEqual(len(backups), 1, result.stdout)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), edited)
        self.assertNotIn("hand edit", target.read_text(encoding="utf-8"))

    def test_a_file_from_a_release_with_no_digest_is_an_edit_only_if_its_body_differs(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        target = self.codex / "AGENTS.md"
        text = target.read_text(encoding="utf-8")
        first, rest = text.split("\n", 1)
        stripped = first.replace(" Edits below the note are backed up first.", "")
        stripped = stripped[: stripped.index(" body=")] + " -->"
        target.write_text(stripped + "\n" + rest, encoding="utf-8")
        same_body = self.run_script("--agent", "codex")
        self.assertEqual(same_body.returncode, 0, same_body.stderr)
        self.assertEqual(list(self.codex.glob("*.bak")), [])
        target.write_text(stripped + "\n" + rest + "\nA constructed edit.\n", encoding="utf-8")
        self.assertEqual(self.run_script("--agent", "codex").returncode, 0)
        self.assertEqual(len(list(self.codex.glob("AGENTS.md.*.bak"))), 1)

    def test_a_dry_run_says_an_edited_file_would_be_backed_up_and_changes_nothing(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        target = self.codex / "AGENTS.md"
        target.write_text(target.read_text(encoding="utf-8") + "edit\n", encoding="utf-8")
        before = target.read_bytes()
        result = self.run_script("--dry-run", "--agent", "codex")
        self.assertIn("the prior file backed up first", result.stdout)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_a_crlf_file_keeps_its_line_endings(self) -> None:
        target = self.codex / "AGENTS.md"
        target.write_bytes(
            b"<!-- Written by ProjectTemplate host-setup/agent-safety/global_rules.py\r\nold\r\n"
        )
        self.assertEqual(self.run_script("--agent", "codex").returncode, 0)
        raw = target.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_a_directory_at_the_target_is_refused_and_named(self) -> None:
        (self.codex / "AGENTS.md").mkdir()
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a regular file", result.stderr)

    def test_one_agent_failing_does_not_stop_the_other(self) -> None:
        (self.codex / "AGENTS.md").mkdir()
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertTrue((self.opencode / "AGENTS.md").is_file())

    def test_a_symlinked_target_stays_a_link_and_its_destination_takes_the_content(self) -> None:
        destination = self.root / "dotfiles-agents.md"
        destination.write_text("", encoding="utf-8")
        try:
            (self.codex / "AGENTS.md").symlink_to(destination)
        except OSError as error:
            self.skipTest(f"this host refuses to create a symlink for this user ({error})")
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.codex / "AGENTS.md").is_symlink())
        self.assertIn("global_rules.py", destination.read_text(encoding="utf-8"))
        self.assertEqual(list(self.root.glob(".*.tmp")), [])
        self.assertEqual(list(self.codex.glob(".*.tmp")), [])


class TestInterruptedWrite(Case):
    """An interrupt inside the kit's write, raised in process, leaves the prior file and no temporary file."""

    PRIOR = b"A constructed prior file.\n"

    def setUp(self) -> None:
        super().setUp()
        self.install_both()
        self.kit = global_rules.load_kit()
        self.target = self.codex / "AGENTS.md"
        self.agent = global_rules.Agent("codex", "codex", self.codex, self.target)

    def interrupted_write(self) -> None:
        real_write_all: Callable[[int, bytes], None] = self.kit._write_all

        def cut(fd: int, data: bytes) -> None:
            real_write_all(fd, data[:7])
            raise KeyboardInterrupt

        with (
            mock.patch.object(self.kit, "_write_all", side_effect=cut),
            self.assertRaises(KeyboardInterrupt),
        ):
            global_rules.write_agent(
                self.kit, self.agent, "A constructed new file.\n", self.PRIOR, "STALE", False
            )

    def test_the_prior_file_is_intact_with_no_backup_or_temporary_file(self) -> None:
        self.target.write_bytes(self.PRIOR)
        self.interrupted_write()
        self.assertEqual(self.target.read_bytes(), self.PRIOR)
        self.assertEqual(list(self.codex.glob("*.bak")), [])
        self.assertEqual(list(self.codex.glob(".*.tmp")), [])

    def test_a_symlinked_target_keeps_its_link_and_its_destination(self) -> None:
        destination = self.root / "dotfiles-agents.md"
        destination.write_bytes(self.PRIOR)
        try:
            self.target.symlink_to(destination)
        except OSError as error:
            self.skipTest(f"this host refuses to create a symlink for this user ({error})")
        self.interrupted_write()
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(self.target.resolve(), destination.resolve())
        self.assertEqual(destination.read_bytes(), self.PRIOR)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])
        self.assertEqual(list(self.codex.glob(".*.tmp")), [])


class TestDigest(Case):
    def test_the_digest_in_the_header_round_trips_to_the_body(self) -> None:
        self.install_both()
        self.assertEqual(self.run_script().returncode, 0)
        kit = global_rules.load_kit()
        text = (self.codex / "AGENTS.md").read_text(encoding="utf-8")
        held = global_rules.DIGEST_FIELD.search(text.split("\n", 1)[0])
        self.assertIsNotNone(held)
        body = global_rules.body_of(text)
        assert held is not None and body is not None
        self.assertEqual(held.group(1), kit.text_digest(body))

    def test_the_claude_render_is_unchanged_by_the_digest(self) -> None:
        kit = global_rules.load_kit()
        with mock.patch.dict(os.environ, {"AGENT_FLEET_LOCAL_INSTRUCTIONS": str(self.local)}):
            claude: str = kit.render_instructions(self.local, "")
        self.assertNotIn("body=", claude)


class TestShadowedByOverride(Case):
    def setUp(self) -> None:
        super().setUp()
        self.install_both()
        self.override = self.codex / "AGENTS.override.md"

    def test_the_report_calls_a_current_file_shadowed_and_not_current(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        self.override.write_text("A constructed override.\n", encoding="utf-8")
        result = self.run_script("--report", "--agent", "codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("CURRENT", result.stdout)
        self.assertIn(
            "SHADOWED: AGENTS.override.md takes precedence, so Codex does not read these rules",
            result.stdout,
        )

    def test_the_setup_writes_agents_md_warns_and_leaves_the_override_alone(self) -> None:
        self.override.write_text("A constructed override.\n", encoding="utf-8")
        result = self.run_script("--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.codex / "AGENTS.md").is_file())
        self.assertIn("SHADOWED: AGENTS.override.md takes precedence", result.stdout)
        self.assertEqual(self.override.read_text(encoding="utf-8"), "A constructed override.\n")

    def test_opencode_is_never_shadowed(self) -> None:
        (self.opencode / "AGENTS.override.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.run_script("--agent", "opencode").returncode, 0)
        result = self.run_script("--report", "--agent", "opencode")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("SHADOWED", result.stdout)

    def test_a_blank_override_shadows_nothing(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        self.override.write_text("  \n\n", encoding="utf-8")
        result = self.run_script("--report", "--agent", "codex")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("SHADOWED", result.stdout)

    def test_no_override_means_no_warning(self) -> None:
        result = self.run_script("--agent", "codex")
        self.assertNotIn("SHADOWED", result.stdout)


class TestDryRun(Case):
    def setUp(self) -> None:
        super().setUp()
        self.install_both()

    def test_a_dry_run_writes_and_backs_up_nothing(self) -> None:
        (self.codex / "AGENTS.md").write_text("A constructed note.\n", encoding="utf-8")
        result = self.run_script("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would be updated, the prior file backed up first", result.stdout)
        self.assertIn("would be written", result.stdout)
        self.assertEqual(
            (self.codex / "AGENTS.md").read_text(encoding="utf-8"), "A constructed note.\n"
        )
        self.assertFalse((self.opencode / "AGENTS.md").exists())
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_a_dry_run_with_report_is_refused(self) -> None:
        result = self.run_script("--dry-run", "--report")
        self.assertNotEqual(result.returncode, 0)


class TestReport(Case):
    def setUp(self) -> None:
        super().setUp()
        self.install_both()

    def test_an_absent_file_reports_absent_and_exits_non_zero(self) -> None:
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.count("ABSENT"), 2)
        self.assertFalse((self.codex / "AGENTS.md").exists())

    def test_a_current_file_reports_current_and_exits_zero(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout.count("CURRENT"), 2)

    def test_a_changed_host_local_file_reports_stale(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        self.local.write_text("A constructed new note.\n", encoding="utf-8")
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.count("STALE"), 2)

    def test_a_hand_written_file_reports_stale_and_says_a_write_backs_it_up(self) -> None:
        (self.codex / "AGENTS.md").write_text("A constructed note.\n", encoding="utf-8")
        result = self.run_script("--report", "--agent", "codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("STALE", result.stdout)
        self.assertIn("backs it up first", result.stdout)

    def test_a_hand_edit_reports_edited_not_the_false_rules_changed_reason(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        target = self.codex / "AGENTS.md"
        target.write_text(target.read_text(encoding="utf-8") + "edit\n", encoding="utf-8")
        result = self.run_script("--report", "--agent", "codex")
        self.assertEqual(result.returncode, 1)
        self.assertIn("EDITED", result.stdout)
        self.assertIn("changed since this script wrote it, the next run backs it up", result.stdout)
        self.assertNotIn("the rules or the host-local file have changed", result.stdout)

    def test_one_stale_agent_fails_the_report_even_when_the_other_is_current(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        (self.opencode / "AGENTS.md").write_text("edited\n", encoding="utf-8")
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 1)
        self.assertIn("CURRENT", result.stdout)

    def test_a_report_changes_nothing(self) -> None:
        self.run_script("--report")
        self.assertFalse((self.codex / "AGENTS.md").exists())


class TestArguments(Case):
    def test_help_prints_usage_and_exits_zero(self) -> None:
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith("usage:"))

    def test_an_unknown_flag_is_refused_by_name(self) -> None:
        result = self.run_script("--bogus-flag")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unrecognized arguments: --bogus-flag", result.stderr)

    def test_an_unknown_agent_is_refused(self) -> None:
        result = self.run_script("--agent", "claude")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid choice", result.stderr)


@unittest.skipIf(sys.platform == "win32", "Windows cannot deliver SIGINT or SIGTERM to a script")
class TestInterrupt(Case):
    """The script holds only a write's temporary path, so a signal mid-write must also leave it gone."""

    PRIOR = b"A constructed prior file.\n"

    SLOW_WRITE = (
        "real_load_kit = module.load_kit\n"
        "def slow_load_kit():\n"
        "    kit = real_load_kit()\n"
        "    real_write_all = kit._write_all\n"
        "    def slow_write_all(fd, data):\n"
        "        real_write_all(fd, data[:7])\n"
        "        print('ready', flush=True)\n"
        "        time.sleep(30)\n"
        "    kit._write_all = slow_write_all\n"
        "    return kit\n"
        "module.load_kit = slow_load_kit\n"
    )

    SLOW_RUN = (
        "def slow_run(args):\n"
        "    try:\n"
        "        time.sleep(30)\n"
        "    finally:\n"
        "        if second:\n"
        "            os.kill(os.getpid(), signal.SIGTERM)\n"
        "            time.sleep(0.5)\n"
        "        print('cleaned', flush=True)\n"
    )

    def interrupted(
        self,
        signum: int,
        *,
        second: bool = False,
        mid_write: bool = False,
        dead_stderr: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Starts the real entry point with the run replaced by a sleep, then signals it mid-run.

        With `second`, the run's cleanup signals the script again with SIGTERM, then prints a line once it completes.
        With `mid_write`, the run is real and the sleep sits inside the write of a prior Codex file.
        With `dead_stderr`, its stderr is a pipe whose reader is already gone, so every write there fails.
        """
        self.install_both()
        if mid_write:
            (self.codex / "AGENTS.md").write_bytes(self.PRIOR)
            stub = self.SLOW_WRITE
        else:
            stub = f"{self.SLOW_RUN}module.run = slow_run\nprint('ready', flush=True)\n"
        driver = (
            "import importlib.util, os, signal, sys, time\n"
            f"second = {second!r}\n"
            f"sys.argv = [{str(SCRIPT)!r}]\n"
            f"spec = importlib.util.spec_from_file_location('gr', {str(SCRIPT)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "sys.modules['gr'] = module\n"
            "spec.loader.exec_module(module)\n"
            f"{stub}"
            "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
            "status = module.main()\n"
            "if isinstance(status, signal.Signals):\n"
            "    module.reraise(status)\n"
            "sys.exit(status)\n"
        )
        stderr_target: int = subprocess.PIPE
        if dead_stderr:
            reader, stderr_target = os.pipe()
            os.close(reader)
        try:
            process = subprocess.Popen(
                [sys.executable, "-c", driver],
                env=self.env,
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
            if process.stdout.readline().strip() != "ready":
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

    def test_sigint_dies_by_sigint_with_one_line_and_no_traceback(self) -> None:
        result = self.interrupted(signal.SIGINT)
        self.assertEqual(result.returncode, -signal.SIGINT, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("SIGINT", result.stderr)

    def test_sigterm_dies_by_sigterm_with_one_line_and_no_traceback(self) -> None:
        result = self.interrupted(signal.SIGTERM)
        self.assertEqual(result.returncode, -signal.SIGTERM, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("SIGTERM", result.stderr)

    def test_a_later_signal_does_not_cut_the_cleanup_short(self) -> None:
        """A SIGTERM after the first SIGINT, as `uv run` forwards one, is passed over."""
        result = self.interrupted(signal.SIGINT, second=True)
        self.assertEqual(result.returncode, -signal.SIGINT, result.stderr)
        self.assertIn("cleaned", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertIn("SIGINT", result.stderr)

    def test_a_sigint_inherited_as_ignored_stays_ignored(self) -> None:
        previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
        for signum, handler in previous.items():
            self.addCleanup(signal.signal, signum, handler)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        with (
            mock.patch.object(sys, "argv", [str(SCRIPT), "--report"]),
            mock.patch.object(global_rules, "run", return_value=0),
        ):
            self.assertEqual(global_rules.main(), 0)
        self.assertIs(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
        self.assertIs(signal.getsignal(signal.SIGTERM), global_rules.on_signal)

    def test_no_stray_file_is_left_behind(self) -> None:
        self.interrupted(signal.SIGTERM)
        self.assertFalse((self.codex / "AGENTS.md").exists())

    def assert_mid_write_signal_leaves_the_prior_file(self, signum: int) -> None:
        result = self.interrupted(signum, mid_write=True)
        self.assertEqual(result.returncode, -signum, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)
        self.assertEqual((self.codex / "AGENTS.md").read_bytes(), self.PRIOR)
        self.assertEqual(list(self.codex.glob(".*.tmp")), [])
        self.assertEqual(list(self.codex.glob("*.bak")), [])

    def test_a_sigint_mid_write_leaves_the_prior_file_and_no_temporary_file(self) -> None:
        self.assert_mid_write_signal_leaves_the_prior_file(signal.SIGINT)

    def test_a_sigterm_mid_write_leaves_the_prior_file_and_no_temporary_file(self) -> None:
        self.assert_mid_write_signal_leaves_the_prior_file(signal.SIGTERM)

    def assert_dead_stderr_still_ends_by_the_signal(self, signum: int) -> None:
        """A Ctrl-C that also ended the reader of `2>&1 | tee log` fails the interrupt line's write.

        Unsuppressed, that write raises out of the handler, and the script exits with a status rather than by the signal.
        """
        result = self.interrupted(signum, dead_stderr=True)
        self.assertEqual(result.returncode, -signum, result.stdout)

    def test_a_sigint_with_a_dead_stderr_pipe_still_dies_by_sigint(self) -> None:
        self.assert_dead_stderr_still_ends_by_the_signal(signal.SIGINT)

    def test_a_sigterm_with_a_dead_stderr_pipe_still_dies_by_sigterm(self) -> None:
        self.assert_dead_stderr_still_ends_by_the_signal(signal.SIGTERM)


def main_as_run(module: ModuleType) -> ModuleType:
    """`module` as the shared cases call it, since its entry point is `main` and the work that wraps is `run`."""
    shim = ModuleType(f"{module.__name__}_main")

    def run(argv: list[str]) -> int | signal.Signals:
        with (
            mock.patch.object(module, "run", shim.main),
            mock.patch.object(sys, "argv", [str(SCRIPT), *argv]),
        ):
            code: int | signal.Signals = module.main()
            return code

    vars(shim).update(main=module.run, run=run, reraise=module.reraise)
    return shim


class TestInterruptExit(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `main` installs its handler for both signals."""
        for signum in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        global_rules.received.clear()
        self.addCleanup(global_rules.received.clear)
        self.module = main_as_run(global_rules)

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class TestKitIsReusedNotCopied(unittest.TestCase):
    def test_the_script_defines_none_of_the_kits_render_or_write_helpers(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        for name in (
            "render_instructions",
            "local_instructions_path",
            "read_local_instructions",
            "write_regular_file",
            "write_backup",
        ):
            with self.subTest(name=name):
                self.assertNotIn(f"def {name}", source)
                self.assertIn(f"kit.{name}", source)

    def test_the_kit_exists_where_the_script_loads_it(self) -> None:
        self.assertTrue(CLAUDE_INSTALL.is_file())


if __name__ == "__main__":
    unittest.main(verbosity=1)
