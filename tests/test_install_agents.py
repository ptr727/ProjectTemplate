#!/usr/bin/env python3
"""Tests for `host-setup/linux/install-agents.sh`, the per-user agent tool updater.

The contract under test is the one a nightly run relies on:

- an upgrade drives only the tools already installed
- a tool a package manager owns is left to that manager
- nothing is installed unless it is named
- herdr's integrations and restart state reach the output

Each tool is a stub on a PATH of the test's own that records how it was called.
This is because the real tools update over the network and would change the host running the test.

Run as `python3 tests/test_install_agents.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import no_live_gh

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "host-setup" / "linux" / "install-agents.sh"

# The manager calls that only read, which the tests do not count as a change.
READS = {
    "npm root -g",
    "npm prefix -g",
    "mise ls --json",
    "mise which opencode",
    "mise which codex",
    "mise which herdr",
}

AWKWARD = 'a "quoted" back\\slash\ttab\nnewline\rreturn \x01\x1f é end'

# A stub answers --version with a banner shaped like its tool's own, records every call, and answers herdr's status reads from files the test writes.
STUB = """#!/bin/bash
printf '%s %s\\n' "$(basename "$0")" "$*" >>"$CALLS"
case "$*" in
--version) printf '%s\\n' "$BANNER" ;;
"integration status --outdated-only") cat "$STUB_DIR/outdated" 2>/dev/null || true ;;
"status --json") cat "$STUB_DIR/status.json" ;;
"root -g") cat "$STUB_DIR/npm_root" 2>/dev/null || true ;;
"prefix -g") cat "$STUB_DIR/npm_prefix" 2>/dev/null || true ;;
"ls --json") cat "$STUB_DIR/mise_ls.json" 2>/dev/null || true ;;
"which opencode"|"which codex"|"which herdr") cat "$STUB_DIR/mise_which" 2>/dev/null || true ;;
esac
exit 0
"""


# A curl that records the URL it was asked for and writes a no-op installer to the -o target.
# The script fetches each installer to a file before running it, so the target must exist.
CURL = """#!/bin/bash
printf 'curl %s\n' "${@: -3:1}" >>"$CALLS"
if [[ -f $STUB_DIR/installer.sh ]]; then
    cp "$STUB_DIR/installer.sh" "${@: -1}"
else
    printf '#!/bin/bash\nexit 0\n' >"${@: -1}"
fi
printf 200
exit 0
"""

# An installer that lays the managed opencode down, so the report of the new version has something to read.
MANAGED_INSTALLER = """#!/bin/bash
mkdir -p "$HOME/.opencode/bin"
printf '#!/bin/bash\\nprintf "2.0.0\\\\n"\\n' >"$HOME/.opencode/bin/opencode"
chmod +x "$HOME/.opencode/bin/opencode"
"""


# A stub whose updater installs a newer copy into a directory ahead of it on PATH, as an updater that relocates its binary does.
RELOCATING_STUB = """#!/bin/bash
printf '%s %s\\n' "$(basename "$0")" "$*" >>"$CALLS"
case "$*" in
--version) printf '%s\\n' '2.1.0 (Claude Code)' ;;
update)
    mkdir -p "$STUB_DIR/front"
    printf '#!/bin/bash\\nprintf "2.2.0 (Claude Code)\\\\n"\\n' >"$STUB_DIR/front/claude"
    chmod +x "$STUB_DIR/front/claude"
    ;;
esac
exit 0
"""


RELOCATING_FAILING_STUB = RELOCATING_STUB.replace(
    "    ;;\nesac\nexit 0\n", "    exit 1\n    ;;\nesac\nexit 0\n"
)


# A real file a package manager would own, for a copy that links to it.
# The script takes a file for apt's only under /usr and outside /usr/local, and some distributions link env elsewhere.
SYSTEM_ENV = "/usr/bin/env"
needs_a_packaged_file = unittest.skipUnless(
    str(Path(SYSTEM_ENV).resolve()).startswith("/usr/")
    and not str(Path(SYSTEM_ENV).resolve()).startswith("/usr/local/"),
    "env resolves to a file apt could not own",
)

# Links to the host's own commands, without the tools and managers a test stands in for, so none installed there is found.
SYSTEM_BIN = ""
STOOD_IN = {"claude", "codex", "opencode", "herdr", "cswap", "npm", "bun", "brew", "mise", "gh"}


def setUpModule() -> None:
    global SYSTEM_BIN
    SYSTEM_BIN = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    if sys.platform == "win32":
        return
    for command in [c for folder in ("/usr/bin", "/bin") for c in Path(folder).iterdir()]:
        link = Path(SYSTEM_BIN) / command.name
        if command.name not in STOOD_IN and not link.is_symlink():
            link.symlink_to(command)


@unittest.skipUnless(sys.platform == "linux", "runs the Linux updater")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "the updater refuses root by design")
class TestInstallAgents(unittest.TestCase):
    """`install-agents.sh`, run whole against stub tools."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.dir / "home"
        self.home.mkdir()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.calls = self.dir / "calls.log"
        self.calls.touch()
        # A copy that reads these files for the kernel's, so a WSL host runs the plain Linux cases as any other does.
        self.script = self.dir / "install-agents.sh"
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn(" /proc/version ", text)
        self.assertIn("</proc/self/mountinfo ", text)
        self.mount_table = self.dir / "mountinfo"
        self.script.write_text(
            text.replace("/proc/version", f"{self.dir}/proc_version").replace(
                "/proc/self/mountinfo", str(self.mount_table)
            ),
            encoding="utf-8",
        )
        shutil.copymode(SCRIPT, self.script)
        (self.dir / "status.json").write_text(
            '{"server":{"restart_needed":false},"update":{"restart_needed":false,"server_binary_stale":false}}',
            encoding="utf-8",
        )

    def stub(self, name: str, banner: str, where: Path | None = None) -> Path:
        directory = where or self.bin
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        text = STUB.replace("$BANNER", banner.replace("'", ""))
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        if where is not None:
            (self.bin / name).symlink_to(path)
        return path

    def run_script(
        self, *arguments: str, pane: bool = False, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.dir / 'front'}:{self.bin}:{no_live_gh.STUB_DIR}:{SYSTEM_BIN}",
            "HOME": str(self.home),
            "CALLS": str(self.calls),
            "STUB_DIR": str(self.dir),
            "LC_ALL": "C.UTF-8",
        }
        if pane:
            env["HERDR_PANE_ID"] = "test-pane"
        env.update(extra_env or {})
        return subprocess.run(
            [str(self.script), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=60,
        )

    def called(self) -> list[str]:
        return [
            line
            for line in self.calls.read_text(encoding="utf-8").splitlines()
            if not line.endswith("--version") and line not in READS
        ]

    def report(self) -> dict[str, dict[str, Any]]:
        result = self.run_script("--report", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows: list[dict[str, Any]] = json.loads(result.stdout)["tools"]
        return {row["tool"]: row for row in rows}

    def managed_opencode(self) -> Path:
        # Written without a link into self.bin, so a stray linked there comes first on PATH.
        path = self.home / ".opencode" / "bin" / "opencode"
        path.parent.mkdir(parents=True)
        path.write_text(STUB.replace("$BANNER", "2.0.0"), encoding="utf-8")
        path.chmod(0o755)
        return path

    def native(self, name: str, banner: str) -> Path:
        """The managed copy of claude or codex, from its native installer in ~/.local/bin and linked onto PATH."""
        return self.stub(name, banner, where=self.home / ".local" / "bin")

    def native_text(self, name: str, text: str) -> Path:
        path = self.home / ".local" / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        (self.bin / name).symlink_to(path)
        return path

    def assert_stray(self, tool: str, removal: str | None = None) -> None:
        """An upgrade runs nothing for the tool and names its hand fix."""
        result = self.run_script("--upgrade", "--yes", tool)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand", result.stderr)
        self.assertIn(f"then run: install-agents.sh --install {tool}", result.stderr)
        if removal is not None:
            self.assertIn(removal, result.stderr)

    def curl(self) -> None:
        path = self.bin / "curl"
        path.write_text(CURL, encoding="utf-8")
        path.chmod(0o755)

    def stray_npm_opencode(self) -> Path:
        node_modules = self.dir / "lib" / "node_modules"
        self.stub("opencode", "1.0.0", where=node_modules / "opencode-ai" / "bin")
        (self.dir / "npm_root").write_text(str(node_modules), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        return self.bin / "opencode"

    def test_the_report_names_how_to_fix_a_stray_opencode_by_hand(self) -> None:
        self.stray_npm_opencode()
        self.curl()
        notes = " ".join(self.report()["opencode"]["notes"])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", notes)
        self.assertIn("then run: install-agents.sh --install opencode", notes)

    def test_upgrade_with_a_stray_opencode_and_no_managed_copy_removes_nothing(self) -> None:
        self.stray_npm_opencode()
        self.curl()
        result = self.run_script("--upgrade", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", result.stderr)

    def test_upgrade_leaves_opencode_alone_while_a_stray_sits_ahead_of_the_managed_copy(
        self,
    ) -> None:
        self.managed_opencode()
        self.stray_npm_opencode()
        self.curl()
        result = self.run_script("--upgrade", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("then run: install-agents.sh --install opencode", result.stderr)

    def test_install_leaves_a_stray_opencode_and_names_its_fix(self) -> None:
        self.stray_npm_opencode()
        self.curl()
        result = self.run_script("--install", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", result.stderr)

    def test_a_stray_opencode_no_manager_owns_is_fixed_by_deleting_it(self) -> None:
        self.stub("opencode", "1.0.0")
        self.curl()
        result = self.run_script("--upgrade", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("so remove it by hand: rm ", result.stderr)
        self.assertEqual(self.called(), [])

    def test_install_puts_the_managed_opencode_down_where_none_exists(self) -> None:
        self.curl()
        (self.dir / "installer.sh").write_text(MANAGED_INSTALLER, encoding="utf-8")
        result = self.run_script("--install", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["curl https://opencode.ai/v2/install"])
        self.assertIn("opencode - -> 2.0.0", result.stdout)

    def test_a_removal_npm_cannot_resolve_names_the_package_in_the_path(self) -> None:
        # An npm stub with no root file answers, so only the node_modules segment names the package.
        self.stub(
            "opencode", "1.0.0", where=self.dir / "lib" / "node_modules" / "opencode-ai" / "bin"
        )
        self.stub("npm", "npm 10.0.0")
        self.curl()
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "did not report where it installs, so run: npm uninstall -g opencode-ai", result.stdout
        )
        self.assertNotIn("npm uninstall -g @opencode/cli", result.stdout)

    def npm_copy(self, package: str) -> Path:
        """A claude for a PATH directory behind the native one, in the package directory given."""
        directory = self.dir / package / "bin"
        self.second_claude(directory)
        return directory

    def assert_no_package_command(self, note: str, copy: Path) -> None:
        self.assertIn(str(copy), note)
        self.assertIn("remove it where it was installed", note)
        for command in ("npm uninstall", "bun remove"):
            self.assertNotIn(command, note)

    def test_a_copy_npm_cannot_confirm_gets_a_command_only_for_the_package_its_path_shows(
        self,
    ) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        own = self.npm_copy("own/lib/node_modules/@anthropic-ai/claude-code")
        others = (
            self.npm_copy("fork/lib/node_modules/claude-fork"),
            self.npm_copy(
                "nested/lib/node_modules/claude-fork/node_modules/@anthropic-ai/claude-code"
            ),
            # A project's own node_modules is no global root, so npm uninstall -g would not reach it.
            self.npm_copy("project/node_modules/@anthropic-ai/claude-code"),
        )
        for state in ("npm is not on PATH", "npm on PATH did not report where it installs"):
            with self.subTest(state=state):
                notes = self.behind_notes(own, *others)
                self.assertEqual(len(notes), 4, notes)
                self.assertIn(
                    f"{state}, so run: npm uninstall -g @anthropic-ai/claude-code", notes[0]
                )
                for note, directory in zip(notes[1:], others, strict=True):
                    self.assert_no_package_command(note, directory / "claude")
            # An npm stub with no root file answers nothing.
            self.stub("npm", "npm 10.0.0")

    def test_a_bun_copy_gets_a_command_only_for_a_package_in_buns_global_directory(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        modules = ".bun/install/global/node_modules"
        own = self.npm_copy(f"home/{modules}/@anthropic-ai/claude-code")
        others = (
            self.npm_copy(f"home/{modules}/claude-fork"),
            self.npm_copy(f"other/{modules}/@anthropic-ai/claude-code"),
        )
        # With no bun on PATH the command is one to run by hand, and it is still named only for the first.
        notes = self.behind_notes(own, *others)
        self.assertEqual(len(notes), 3, notes)
        self.assertIn(
            "bun is not on PATH, so run: bun remove -g @anthropic-ai/claude-code", notes[0]
        )
        self.assert_no_package_command(notes[1], Path(f"~/{modules}/claude-fork/bin/claude"))
        self.assert_no_package_command(notes[2], others[1] / "claude")

    def test_a_managed_opencode_alone_is_upgraded_by_its_installer(self) -> None:
        self.stub("opencode", "2.0.0", where=self.home / ".opencode" / "bin")
        self.curl()
        result = self.run_script("--upgrade", "--yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["curl https://opencode.ai/v2/install"])

    def test_a_native_codex_alone_is_upgraded_by_its_own_updater(self) -> None:
        self.native("codex", "codex-cli 0.149.1")
        result = self.run_script("--upgrade", "--yes", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["codex update"])
        self.assertEqual(self.report()["codex"]["notes"], [])

    def test_codex_in_the_install_directory_the_installer_honors_is_the_managed_copy(self) -> None:
        directory = self.dir / "codex-bin"
        self.stub("codex", "codex-cli 0.149.1", where=directory)
        result = self.run_script(
            "--upgrade", "--yes", "codex", extra_env={"CODEX_INSTALL_DIR": str(directory)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["codex update"])

    def test_an_npm_copy_ahead_of_the_native_one_is_reported_and_neither_runs(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        (self.bin / "claude").unlink()
        root = self.dir / "lib" / "node_modules"
        self.stub("claude", "2.1.0", where=root / "@anthropic-ai" / "claude-code" / "bin")
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        notes = " ".join(self.report()["claude"]["notes"])
        self.assertIn("remove it by hand: npm uninstall -g @anthropic-ai/claude-code", notes)
        self.assertIn("then run: install-agents.sh --install claude", notes)
        self.assert_stray("claude", "npm uninstall -g @anthropic-ai/claude-code")

    def test_an_npm_copy_linked_into_the_managed_directory_is_still_a_stray(self) -> None:
        root = self.dir / "lib" / "node_modules"
        real = self.stub("claude", "2.1.300", where=root / "@anthropic-ai" / "claude-code" / "bin")
        (self.bin / "claude").unlink()
        link = self.home / ".local" / "bin" / "claude"
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        (self.bin / "claude").symlink_to(link)
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("claude", "npm uninstall -g @anthropic-ai/claude-code")

    def test_install_leaves_a_stray_codex_and_names_its_fix(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        self.curl()
        result = self.run_script("--install", "--yes", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)

    def test_a_stray_no_manager_owns_is_fixed_by_deleting_it(self) -> None:
        self.stub("claude", "2.1.300 (Claude Code)")
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("so remove it by hand: rm ", result.stderr)
        self.assertEqual(self.called(), [])

    def test_upgrade_drives_only_the_tools_present(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        self.stub("cswap", "cswap 0.27.1")
        result = self.run_script("--upgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["claude update", "cswap upgrade"])
        self.assertIn("codex: not installed, leaving it absent", result.stdout)

    def test_upgrade_reports_the_version_now_first_on_path(self) -> None:
        self.native_text("claude", RELOCATING_STUB)
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("claude 2.1.0 -> 2.2.0", result.stdout)

    def test_a_failed_upgrade_that_moved_the_version_is_still_listed_as_changed(self) -> None:
        self.native_text("claude", RELOCATING_FAILING_STUB)
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("claude: its updater failed", result.stderr)
        self.assertIn("Changed:\n  claude 2.1.0 -> 2.2.0", result.stdout)

    def codex_in_npm(self) -> Path:
        node_modules = self.dir / "lib" / "node_modules"
        self.stub("codex", "codex-cli 0.149.1", where=node_modules / "@openai" / "codex" / "bin")
        (self.dir / "npm_root").write_text(str(node_modules), encoding="utf-8")
        return node_modules

    def test_a_codex_outside_the_npm_global_root_is_a_stray_no_npm_command_removes(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        (self.dir / "npm_root").write_text(
            str(self.dir / "elsewhere" / "node_modules"), encoding="utf-8"
        )
        self.assert_stray(
            "codex", "did not report where it installs, so run: npm uninstall -g @openai/codex"
        )

    def test_a_codex_under_an_npm_that_cannot_say_its_root_is_a_stray(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        (self.dir / "npm_root").unlink()
        self.assert_stray("codex")

    def test_an_npm_codex_is_a_stray_and_is_never_upgraded_through_npm(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("codex", "npm uninstall -g @openai/codex")
        self.assertEqual(self.report()["codex"]["manager"], "npm")

    def test_a_dry_run_names_the_hand_fix_for_a_stray_and_runs_nothing(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("--upgrade", "--yes", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)
        self.assertNotIn("[dry run]", result.stdout)
        self.assertEqual(self.called(), [])

    def test_the_report_names_the_removal_and_the_install_for_a_stray_codex(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        notes = self.report()["codex"]["notes"]
        self.assertEqual(len(notes), 1)
        self.assertIn("is the npm copy rather than the managed ~/.local/bin/codex", notes[0])
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", notes[0])
        self.assertIn("then run: install-agents.sh --install codex", notes[0])

    def test_a_stray_in_an_unwritable_npm_directory_is_reported_and_not_run(self) -> None:
        node_modules = self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        node_modules.chmod(0o555)
        self.addCleanup(node_modules.chmod, 0o755)
        self.assert_stray("codex")
        self.assertNotIn("sudo", self.run_script("--report").stdout)

    def test_a_stray_fails_nothing_and_the_other_tools_still_run(self) -> None:
        self.codex_in_npm()
        self.stub("npm", "npm 10.0.0")
        self.native("claude", "2.1.300 (Claude Code)")
        result = self.run_script("--upgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)
        self.assertNotIn("Failed:", result.stderr)
        self.assertEqual(self.called(), ["claude update"])

    def test_a_tool_bun_owns_is_reported_and_never_upgraded_through_bun(self) -> None:
        self.stub(
            "herdr",
            "herdr 0.9.0",
            where=self.home / ".bun" / "install" / "global" / "node_modules" / "herdr" / "bin",
        )
        self.stub("bun", "1.1.0")
        result = self.run_script("--upgrade", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn(
            "no managed tool is upgraded through bun, so upgrade herdr with bun by hand",
            result.stdout,
        )

    def test_a_bun_codex_is_a_stray_and_is_never_upgraded_through_bun(self) -> None:
        self.stub(
            "codex",
            "1.18.18",
            where=self.home
            / ".bun"
            / "install"
            / "global"
            / "node_modules"
            / "@openai"
            / "codex"
            / "bin",
        )
        self.stub("bun", "1.1.0")
        self.assert_stray("codex", "bun remove -g @openai/codex")

    def test_homebrew_formula_and_cask_strays_are_removed_by_the_name_in_their_path(self) -> None:
        self.stub(
            "codex",
            "1.0.0",
            where=self.dir / "linuxbrew" / "Cellar" / "codex" / "1.0.0" / "bin",
        )
        self.stub(
            "claude",
            "2.1.300",
            where=self.dir / "opt" / "homebrew" / "Caskroom" / "claude-code" / "2.0.0",
        )
        self.stub("brew", "Homebrew 4.0.0")
        result = self.run_script("--upgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand: brew uninstall codex", result.stderr)
        self.assertIn("remove it by hand: brew uninstall --cask claude-code", result.stderr)

    def second_claude(self, directory: Path, target: Path | None = None) -> Path:
        """A claude in a PATH directory behind the native one, a stub or a link to `target`."""
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "claude"
        if target is None:
            path.write_text(STUB.replace("$BANNER", "2.0.0"), encoding="utf-8")
            path.chmod(0o755)
        else:
            path.symlink_to(target)
        return path

    def run_behind(self, *directories: Path | str, arguments: tuple[str, ...]) -> str:
        parts = [self.bin, *directories, no_live_gh.STUB_DIR, SYSTEM_BIN]
        result = self.run_script(*arguments, extra_env={"PATH": ":".join(map(str, parts))})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout + result.stderr

    def behind_notes(self, *directories: Path | str) -> list[str]:
        output = self.run_behind(*directories, arguments=("--report", "--json", "claude"))
        notes: list[str] = json.loads(output)["tools"][0]["notes"]
        return [note for note in notes if "second copy" in note]

    def test_a_homebrew_cask_behind_the_native_claude_is_reported_with_its_removal(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        cask = self.dir / "opt" / "homebrew" / "Caskroom" / "claude-code" / "2.0.0"
        self.second_claude(cask)
        self.stub("brew", "Homebrew 4.0.0")
        notes = self.behind_notes(cask)
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("this run's PATH reaches claude at "), notes[0])
        self.assertIn(f"behind it at {cask / 'claude'}, the brew copy", notes[0])
        self.assertIn("remove it by hand: brew uninstall --cask claude-code", notes[0])
        self.assertEqual(self.called(), [])

    @needs_a_packaged_file
    def test_an_apt_claude_behind_the_native_one_is_reported_with_its_removal(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        dpkg = self.bin / "dpkg"
        dpkg.write_text('#!/bin/bash\nprintf "claude-code: %s\\n" "$2"\n', encoding="utf-8")
        dpkg.chmod(0o755)
        # A link to a system file stands for apt's copy, since the test writes nothing under /usr.
        system = self.dir / "system"
        self.second_claude(system, target=Path(SYSTEM_ENV))
        notes = self.behind_notes(system)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("the apt copy", notes[0])
        self.assertIn("as root, apt remove claude-code", notes[0])

    @needs_a_packaged_file
    def test_a_copy_in_a_package_that_is_not_the_tools_gets_no_removal_command(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        dpkg = self.bin / "dpkg"
        dpkg.write_text('#!/bin/bash\nprintf "coreutils: %s\\n" "$2"\n', encoding="utf-8")
        dpkg.chmod(0o755)
        system = self.dir / "system"
        self.second_claude(system, target=Path(SYSTEM_ENV))
        cellar = self.dir / "linuxbrew" / "Cellar" / "coreutils" / "9.0" / "bin"
        self.second_claude(cellar)
        self.stub("brew", "Homebrew 4.0.0")
        notes = self.behind_notes(system, cellar)
        self.assertEqual(len(notes), 2, notes)
        # Some distributions link env into another directory, and the note names the file reached.
        reached = Path(SYSTEM_ENV).resolve()
        self.assertIn(f"{reached} belongs to the package coreutils", notes[0])
        self.assertIn(f"{cellar / 'claude'} belongs to the package coreutils", notes[1])
        for note in notes:
            self.assertNotIn("apt remove", note)
            self.assertNotIn("brew uninstall", note)

    def snap(self, *links: tuple[str, str]) -> Path:
        """A snap/bin directory whose commands link, as snapd lays them out, to one shared binary."""
        snapd = self.dir / "usr" / "bin" / "snap"
        snapd.parent.mkdir(parents=True)
        snapd.write_text(STUB.replace("$BANNER", "2.0.0"), encoding="utf-8")
        snapd.chmod(0o755)
        directory = self.dir / "snap" / "bin"
        directory.mkdir(parents=True)
        for name, target in links:
            (directory / name).symlink_to(snapd if target == "snapd" else target)
        return directory

    def test_a_snap_claude_behind_the_native_one_is_removed_by_its_snap_name(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        directory = self.snap(("claude-code.claude", "snapd"), ("claude", "claude-code.claude"))
        dpkg = self.bin / "dpkg"
        dpkg.write_text('#!/bin/bash\nprintf "snapd: %s\\n" "$2"\n', encoding="utf-8")
        dpkg.chmod(0o755)
        notes = self.behind_notes(directory, f"{directory}/")
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("the snap copy", notes[0])
        self.assertIn("as root, snap remove claude-code", notes[0])
        self.assertNotIn("apt remove", notes[0])

    def test_a_snap_codex_ahead_is_removed_as_a_snap_and_not_as_snapd(self) -> None:
        directory = self.snap(("codex", "snapd"))
        (self.bin / "codex").symlink_to(directory / "codex")
        self.assert_stray("codex", "as root, snap remove codex")

    def brew_stray(self, tool: str, kind: str, package: str) -> None:
        self.stub(tool, "1.0.0", where=self.dir / "linuxbrew" / kind / package / "1.0.0" / "bin")
        self.stub("brew", "Homebrew 4.0.0")

    def test_the_latest_cask_of_claude_is_removed_by_its_own_name(self) -> None:
        self.brew_stray("claude", "Caskroom", "claude-code@latest")
        self.assert_stray("claude", "brew uninstall --cask claude-code@latest")

    def test_the_opencode_formula_is_removed_by_its_own_name(self) -> None:
        self.brew_stray("opencode", "Cellar", "opencode")
        self.assert_stray("opencode", "brew uninstall opencode,")

    def test_the_opencode_v2_formula_is_removed_by_its_own_name(self) -> None:
        self.brew_stray("opencode", "Cellar", "opencode-v2")
        self.assert_stray("opencode", "brew uninstall opencode-v2,")

    @needs_a_packaged_file
    def test_an_apt_package_named_with_its_architecture_is_still_the_tools_own(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        dpkg = self.bin / "dpkg"
        dpkg.write_text('#!/bin/bash\nprintf "claude-code:amd64: %s\\n" "$2"\n', encoding="utf-8")
        dpkg.chmod(0o755)
        system = self.dir / "system"
        self.second_claude(system, target=Path(SYSTEM_ENV))
        self.assertIn("as root, apt remove claude-code", self.behind_notes(system)[0])

    def test_a_snap_that_is_not_the_tools_own_gets_no_removal_command(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        directory = self.snap(("some-ide.claude", "snapd"), ("claude", "some-ide.claude"))
        notes = self.behind_notes(directory)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn(
            "belongs to the package some-ide, which is not the package of claude", notes[0]
        )
        self.assertNotIn("snap remove", notes[0])

    def test_a_tool_a_snap_owns_is_left_to_snapd(self) -> None:
        directory = self.snap(("herdr", "snapd"))
        (self.bin / "herdr").symlink_to(directory / "herdr")
        self.assertIn(
            "snap owns it and snapd refreshes it itself", " ".join(self.report()["herdr"]["notes"])
        )

    def test_a_mise_entry_that_is_not_the_tools_own_is_never_removed(self) -> None:
        install = self.dir / "mise" / "installs" / "volta" / "2.0.0"
        self.stub("codex", "1.0.0", where=install / "bin")
        (self.dir / "mise_ls.json").write_text(
            json.dumps({"volta": [{"install_path": str(install)}]}), encoding="utf-8"
        )
        self.stub("mise", "mise 2024.1.1")
        result = self.run_script("--upgrade", "--yes", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("belongs to the package volta", result.stderr)
        self.assertNotIn("mise unuse", result.stderr)

    def wsl_mount(self) -> Path:
        """A claude on a Windows drive, which the mount table puts in the test's own directory."""
        self.mount_table.write_text(
            f"148 68 0:78 / {self.dir}/mnt/c rw,noatime - 9p drvfs rw,aname=drvfs;path=C:\\;uid=1000\n",
            encoding="utf-8",
        )
        windows = self.dir / "mnt" / "c" / "npm"
        windows.mkdir(parents=True)
        (windows / "claude").write_text(
            '#!/bin/bash\nprintf "windows %s\\n" "$*" >>"$CALLS"\nprintf "2.0.0\\n"\n',
            encoding="utf-8",
        )
        (windows / "claude").chmod(0o755)
        return windows

    def run_wsl(
        self, windows: Path, *arguments: str, linux_first: bool = False
    ) -> subprocess.CompletedProcess[str]:
        order = [self.bin, windows] if linux_first else [windows, self.bin]
        parts = ":".join(map(str, [*order, no_live_gh.STUB_DIR, SYSTEM_BIN]))
        return self.run_script(*arguments, extra_env={"PATH": parts, "WSL_DISTRO_NAME": "Test"})

    def test_a_wsl_host_with_only_a_windows_claude_is_a_host_with_none(self) -> None:
        windows = self.wsl_mount()
        self.curl()
        (self.dir / "installer.sh").write_text(
            '#!/bin/bash\nmkdir -p "$HOME/.local/bin"\n'
            "printf '#!/bin/bash\\necho 2.1.300\\n' >\"$HOME/.local/bin/claude\"\n"
            'chmod +x "$HOME/.local/bin/claude"\n',
            encoding="utf-8",
        )
        report = self.run_wsl(windows, "--report", "--json", "claude")
        row: dict[str, Any] = json.loads(report.stdout)["tools"][0]
        self.assertEqual((row["status"], row["path"]), ("absent", None))
        upgrade = self.run_wsl(windows, "--upgrade", "--yes", "claude")
        self.assertIn("claude: not installed, leaving it absent", upgrade.stdout)
        install = self.run_wsl(windows, "--install", "--yes", "claude")
        self.assertIn("Changed:", install.stdout)
        for result in (report, upgrade, install):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("remove", result.stdout + result.stderr)
        # With no Linux copy no PATH order helps, so the note waits for the install to put one there.
        self.assertEqual(row["notes"], [])
        self.assertNotIn("comes first on", upgrade.stdout + upgrade.stderr)
        self.assertIn("comes first on the PATH this run was started with", install.stderr)
        self.assertIn("ahead of the Windows ones", install.stderr)
        self.assertTrue((self.home / ".local" / "bin" / "claude").exists())
        self.assertNotIn("windows update", self.called())

    def test_a_wsl_host_with_both_claudes_acts_on_the_linux_one(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        windows = self.wsl_mount()
        report = self.run_wsl(windows, "--report", "--json", "claude")
        row: dict[str, Any] = json.loads(report.stdout)["tools"][0]
        self.assertEqual(row["path"], str(self.bin / "claude"))
        self.assertEqual(len(row["notes"]), 1, row["notes"])
        for action, carried_on in (("--upgrade", "running its updater"), ("--install", "already")):
            result = self.run_wsl(windows, action, "--yes", "claude")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(carried_on, result.stdout)
            self.assertIn("comes first on the PATH this run was started with", result.stderr)
            self.assertNotIn("remove", result.stdout + result.stderr)
        self.assertEqual(self.called(), ["claude update"])

    def test_a_wsl_folder_no_drive_is_mounted_on_is_a_linux_one(self) -> None:
        folder = self.wsl_mount()
        self.mount_table.unlink()
        report = self.run_wsl(folder, "--report", "--json", "claude")
        row: dict[str, Any] = json.loads(report.stdout)["tools"][0]
        self.assertEqual((row["status"], row["path"]), ("present", str(folder / "claude")))

    def test_a_wsl_host_with_the_linux_claude_first_draws_no_note(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        windows = self.wsl_mount()
        report = self.run_wsl(windows, "--report", "--json", "claude", linux_first=True)
        self.assertEqual(json.loads(report.stdout)["tools"][0]["notes"], [])
        for action in ("--upgrade", "--install"):
            result = self.run_wsl(windows, action, "--yes", "claude", linux_first=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Windows", result.stdout + result.stderr)

    def test_a_wsl_host_names_the_path_each_note_reads_its_order_from(self) -> None:
        # A Windows copy, a Linux copy that is no managed one, and the native copy, in that order.
        self.native("claude", "2.1.300 (Claude Code)")
        windows = self.wsl_mount()
        second = self.dir / "second"
        self.second_claude(second)
        trimmed = "this run's PATH without its Windows folders"
        for order, second_note in (
            ([windows, second, self.bin], f"{second / 'claude'}, first on {trimmed}, is the self"),
            (
                [windows, self.bin, second],
                f"{trimmed} reaches claude at {self.bin / 'claude'}, and",
            ),
        ):
            with self.subTest(order=order):
                parts = ":".join(map(str, [*order, no_live_gh.STUB_DIR, SYSTEM_BIN]))
                env = {"PATH": parts, "WSL_DISTRO_NAME": "Test"}
                result = self.run_script("--report", "--json", "claude", extra_env=env)
                notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
                self.assertIn("comes first on the PATH this run was started with", notes[0])
                self.assertIn(second_note, notes[1])
                self.assertNotRegex(" ".join(notes), "this run's PATH(?! without its Windows)")

    def wsl_removal(self, manager: str, copy: Path, linux: Path | None) -> str:
        """The note for a copy behind the native one, where a Windows manager comes first in the person's shell."""
        windows = self.dir / "mnt" / "c" / "npm"
        shutil.copy(windows / "claude", windows / manager)
        folders = [windows, self.bin, copy, *([linux] if linux else [])]
        parts = ":".join(map(str, [*folders, no_live_gh.STUB_DIR, SYSTEM_BIN]))
        env = {"PATH": parts, "WSL_DISTRO_NAME": "Test"}
        result = self.run_script("--report", "--json", "claude", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        return next(note for note in notes if "second copy" in note)

    def linux_manager(self, name: str) -> Path:
        """A manager in a folder of its own, whose name a shell needs quoted."""
        directory = self.dir / "linux tools"
        self.stub(name, "1.0.0", where=directory)
        (self.bin / name).unlink()
        return directory

    def test_a_wsl_command_never_reaches_a_windows_manager(self) -> None:
        # The run drops the Windows folders, and the shell the command is pasted into does not.
        self.native("claude", "2.1.300 (Claude Code)")
        self.wsl_mount()
        npm = "npm uninstall -g @anthropic-ai/claude-code"
        bun = "bun remove -g @anthropic-ai/claude-code"
        brew = "brew uninstall --cask claude-code"
        root = self.dir / "lib" / "node_modules"
        for manager, command, package in (
            ("npm", npm, "lib/node_modules/@anthropic-ai/claude-code"),
            ("bun", bun, "home/.bun/install/global/node_modules/@anthropic-ai/claude-code"),
            ("brew", brew, "opt/Caskroom/claude-code"),
        ):
            with self.subTest(manager=manager):
                copy = self.npm_copy(package)
                note = self.wsl_removal(manager, copy, None)
                self.assertIn(f"the only {manager} on PATH is a Windows one", note)
                shown = str(copy / "claude").replace(str(self.home), "~")
                self.assertIn(f"does not own {shown}, so remove it where it was", note)
                self.assertNotIn(command, note)
                linux = self.linux_manager(manager)
                if manager == "npm":
                    note = self.wsl_removal(manager, copy, linux)
                    self.assertIn(f"so run: {self.dir}/linux\\ tools/{command}", note)
                    (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
                note = self.wsl_removal(manager, copy, linux)
                self.assertIn(f"by hand: {self.dir}/linux\\ tools/{command}", note)

    def test_a_wsl_mise_command_names_the_linux_mise(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        self.wsl_mount()
        install = self.dir / "mise" / "installs" / "claude" / "2.0.0"
        self.second_claude(install / "bin")
        (self.dir / "mise_ls.json").write_text(
            json.dumps({"claude": [{"install_path": str(install)}]}), encoding="utf-8"
        )
        note = self.wsl_removal("mise", install / "bin", self.linux_manager("mise"))
        self.assertIn(f"by hand: {self.dir}/linux\\ tools/mise unuse -g claude", note)

    def test_a_kernel_that_names_microsoft_is_a_wsl_host(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        windows = self.wsl_mount()
        (self.dir / "proc_version").write_text("Linux 6.0-microsoft-standard", encoding="utf-8")
        parts = ":".join(map(str, [windows, self.bin, no_live_gh.STUB_DIR, SYSTEM_BIN]))
        result = self.run_script("--report", "claude", extra_env={"PATH": parts})
        self.assertIn("the Windows copy at", result.stdout)

    def test_a_plain_linux_host_keeps_the_rm_command_for_its_own_copy_under_mnt(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        mounted = self.wsl_mount()
        parts = f"{self.bin}:{mounted}:{no_live_gh.STUB_DIR}:{SYSTEM_BIN}"
        result = self.run_script("--report", "claude", extra_env={"PATH": parts})
        self.assertIn(f"remove it by hand: rm {mounted / 'claude'}", result.stdout)
        self.assertNotIn("Windows", result.stdout)

    def test_a_copy_under_the_home_directory_keeps_a_tilde_a_shell_expands(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        second = self.home / "other"
        self.second_claude(second)
        self.assertIn("remove it by hand: rm ~/other/claude", self.behind_notes(second)[0])

    def test_a_parallel_snap_instance_is_removed_by_its_instance_name(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        directory = self.snap(
            ("claude-code_beta.claude", "snapd"), ("claude", "claude-code_beta.claude")
        )
        self.assertIn("as root, snap remove claude-code_beta", self.behind_notes(directory)[0])

    def test_a_homebrew_copy_whose_package_cannot_be_read_gets_no_command(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        directory = self.dir / "linuxbrew" / "bin"
        self.second_claude(directory)
        note = self.behind_notes(directory)[0]
        self.assertIn("Homebrew's name for the package holding", note)
        self.assertNotIn("brew uninstall", note)

    def test_each_mise_key_of_a_tool_is_removed_through_mise(self) -> None:
        keys = {
            "claude": (
                "claude",
                "claude-code",
                "http:claude",
                "aqua:anthropics/claude-code",
                "npm:@anthropic-ai/claude-code",
            ),
            "opencode": (
                "opencode",
                "github:anomalyco/opencode",
                "aqua:anomalyco/opencode",
                "npm:@opencode/cli",
                "npm:opencode-ai",
            ),
        }
        self.stub("mise", "mise 2024.1.1")
        for tool, names in keys.items():
            install = self.dir / "mise" / "installs" / tool / "1.0.0"
            self.stub(tool, "1.0.0", where=install / "bin")
            for name in names:
                with self.subTest(name=name):
                    (self.dir / "mise_ls.json").write_text(
                        json.dumps({name: [{"install_path": str(install)}]}), encoding="utf-8"
                    )
                    result = self.run_script("--upgrade", "--yes", tool)
                    self.assertIn(f"mise unuse -g {name},", result.stderr)

    def test_a_path_holding_a_space_is_quoted_in_the_rm_command(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        second = self.dir / "second copy dir"
        self.second_claude(second)
        notes = self.behind_notes(second)
        quoted = str(second / "claude").replace(" ", "\\ ")
        self.assertIn(f"remove it by hand: rm {quoted}", notes[0])

    def test_only_claude_draws_a_note_for_a_copy_behind_the_managed_one(self) -> None:
        self.native("codex", "1.0.0")
        second = self.dir / "second"
        second.mkdir()
        (second / "codex").write_text(STUB.replace("$BANNER", "0.9.0"), encoding="utf-8")
        (second / "codex").chmod(0o755)
        output = self.run_behind(second, arguments=("--report", "codex"))
        self.assertNotIn("second copy", output)

    def test_upgrade_and_install_carry_on_past_a_copy_behind_the_native_claude(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        second = self.dir / "second"
        self.second_claude(second)
        upgraded = self.run_behind(second, arguments=("--upgrade", "--yes", "claude"))
        self.assertIn("a second copy sits behind it", upgraded)
        self.assertIn(f"rm {second / 'claude'}", upgraded)
        self.assertEqual(self.called(), ["claude update"])
        installed = self.run_behind(second, arguments=("--install", "--yes", "claude"))
        self.assertIn("a second copy sits behind it", installed)
        self.assertIn("already installed", installed)
        self.assertTrue((second / "claude").exists())

    def test_the_native_claude_reached_twice_is_not_a_second_copy(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        link = self.dir / "linked"
        self.second_claude(link, target=native)
        self.assertEqual(self.behind_notes(native.parent, link, self.bin, f"{self.bin}/"), [])

    def test_a_second_copy_reached_twice_is_reported_once(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        second = self.dir / "second"
        path = self.second_claude(second)
        link = self.dir / "linked"
        self.second_claude(link, target=path)
        self.assertEqual(len(self.behind_notes(second, link, second, f"{second}/")), 1)

    def test_a_copy_ahead_of_the_native_claude_says_which_copy_runs(self) -> None:
        self.native_text("claude", STUB.replace("$BANNER", "2.1.300"))
        front = self.dir / "front"
        self.second_claude(front)
        notes = " ".join(self.report()["claude"]["notes"])
        self.assertIn("front/claude, first on this run's PATH, is the self copy", notes)
        self.assertNotIn("second copy", notes)

    def test_an_npm_global_under_a_mise_node_is_removed_through_npm_and_not_mise(self) -> None:
        root = self.dir / "mise" / "installs" / "node" / "20.1.0" / "lib" / "node_modules"
        self.stub(
            "claude", "2.1.300 (Claude Code)", where=root / "@anthropic-ai" / "claude-code" / "bin"
        )
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        self.stub("mise", "mise 2024.1.1")
        self.assert_stray("claude", "npm uninstall -g @anthropic-ai/claude-code")
        self.assertEqual(self.report()["claude"]["manager"], "npm")

    def test_an_npm_global_under_a_keg_only_node_is_removed_through_npm_and_not_brew(self) -> None:
        root = self.dir / "linuxbrew" / "Cellar" / "node@20" / "20.1.0" / "lib" / "node_modules"
        self.stub("codex", "codex-cli 0.149.1", where=root / "@openai" / "codex" / "bin")
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        self.stub("brew", "Homebrew 4.0.0")
        self.assert_stray("codex", "npm uninstall -g @openai/codex")

    def test_a_fork_with_the_same_command_under_the_npm_root_is_a_stray_npm_does_not_remove(
        self,
    ) -> None:
        root = self.dir / "lib" / "node_modules"
        self.stub("codex", "codex-cli 9.9.9", where=root / "codex-fork" / "bin")
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("codex", "are not under the npm package @openai/codex")

    def test_a_fork_under_bun_is_a_stray_bun_does_not_remove(self) -> None:
        self.stub(
            "codex",
            "1.0.0",
            where=self.home / ".bun" / "install" / "global" / "node_modules" / "codex-fork" / "bin",
        )
        self.stub("bun", "1.1.0")
        self.assert_stray("codex", "not under bun's global package @openai/codex")

    def test_an_agent_inside_a_homebrew_node_the_npm_does_not_own_is_a_stray_left_alone(
        self,
    ) -> None:
        self.stub(
            "codex",
            "1.0.0",
            where=self.dir
            / "linuxbrew"
            / "Cellar"
            / "node@20"
            / "20.1.0"
            / "lib"
            / "node_modules"
            / "@openai"
            / "codex"
            / "bin",
        )
        self.stub("brew", "Homebrew 4.0.0")
        self.assert_stray(
            "codex", "it sits inside Homebrew's Node, and the npm on PATH does not own it"
        )

    def test_an_agent_inside_a_mise_node_the_npm_does_not_own_is_a_stray_left_alone(self) -> None:
        install = self.dir / "mise" / "installs" / "node" / "20.1.0"
        self.stub(
            "codex", "1.0.0", where=install / "lib" / "node_modules" / "@openai" / "codex" / "bin"
        )
        (self.dir / "mise_ls.json").write_text(
            json.dumps({"core:node": [{"install_path": str(install)}]}), encoding="utf-8"
        )
        self.stub("mise", "mise 2024.1.1")
        self.assert_stray(
            "codex", "it sits inside mise's Node, and the npm on PATH does not own it"
        )

    def test_a_stray_inside_a_mise_node_is_never_fixed_by_removing_that_node(self) -> None:
        install = self.dir / "mise" / "installs" / "node" / "20.1.0"
        self.stub(
            "opencode", "1.0.0", where=install / "lib" / "node_modules" / "opencode-ai" / "bin"
        )
        (self.dir / "mise_ls.json").write_text(
            json.dumps({"core:node": [{"install_path": str(install)}]}), encoding="utf-8"
        )
        self.stub("mise", "mise 2024.1.1")
        result = self.run_script("--report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("mise unuse", result.stdout)

    def test_bun_honors_its_global_dir_variable_and_not_bunfig(self) -> None:
        custom = self.dir / "custom-global"
        self.stub("codex", "1.0.0", where=custom / "node_modules" / "@openai" / "codex" / "bin")
        self.stub("bun", "1.1.0")
        (self.home / "bunfig.toml").write_text(
            '[install]\nglobalDir = "/elsewhere"\n', encoding="utf-8"
        )
        result = self.run_script(
            "--upgrade", "--yes", "codex", extra_env={"BUN_INSTALL_GLOBAL_DIR": str(custom)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn("remove it by hand: bun remove -g @openai/codex", result.stderr)

    def mise_shim(self, resolves: bool) -> None:
        """A mise shim, a symlink to the mise executable that Homebrew keeps in its Cellar."""
        cellar = self.dir / "linuxbrew" / "Cellar" / "mise" / "2024.1.1" / "bin"
        mise = self.stub("mise", "mise 2024.1.1", where=cellar)
        install = self.dir / "mise" / "installs" / "npm-openai-codex" / "1.0.0"
        real = install / "lib" / "node_modules" / "@openai" / "codex" / "bin" / "codex"
        real.parent.mkdir(parents=True)
        real.write_text("#!/bin/bash\necho 1.0.0\n", encoding="utf-8")
        real.chmod(0o755)
        (self.bin / "codex").symlink_to(mise)
        (self.dir / "mise_ls.json").write_text(
            json.dumps({"npm:@openai/codex": [{"install_path": str(install)}]}), encoding="utf-8"
        )
        if resolves:
            (self.dir / "mise_which").write_text(str(real), encoding="utf-8")
        self.stub("brew", "Homebrew 4.0.0")

    def test_a_mise_shim_is_resolved_through_mise_which_and_never_removes_mise_itself(
        self,
    ) -> None:
        self.mise_shim(resolves=True)
        self.assert_stray("codex", "mise unuse -g npm:@openai/codex")
        self.assertNotIn("brew", " ".join(self.called()))

    def test_a_mise_shim_mise_cannot_resolve_is_reported_and_nothing_runs(self) -> None:
        self.mise_shim(resolves=False)
        self.assert_stray("codex", "mise which could not resolve its shim")

    def test_the_report_names_outdated_integrations_for_a_manager_owned_herdr(self) -> None:
        self.stub(
            "herdr",
            "herdr 0.9.4",
            where=self.dir / "linuxbrew" / "Cellar" / "herdr" / "0.9.4" / "bin",
        )
        self.stub("brew", "Homebrew 4.0.0")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        notes = self.report()["herdr"]["notes"]
        self.assertIn("integrations outdated: claude, --upgrade reinstalls them", notes)
        self.assertTrue(any("--upgrade runs: brew upgrade herdr" in n for n in notes))

    def test_the_report_makes_no_post_step_promise_for_a_herdr_the_manager_will_not_run(
        self,
    ) -> None:
        self.stub("herdr", "herdr 0.9.4", where=self.dir / "lib" / "node_modules" / "herdr" / "bin")
        self.stub("npm", "npm 10.0.0")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        notes = " ".join(self.report()["herdr"]["notes"])
        self.assertNotIn("integrations outdated", notes)

    def test_herdr_upgraded_by_a_manager_gets_the_same_post_step(self) -> None:
        self.stub(
            "herdr",
            "herdr 0.9.4",
            where=self.dir / "linuxbrew" / "Cellar" / "herdr" / "0.9.4" / "bin",
        )
        self.stub("brew", "Homebrew 4.0.0")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        result = self.run_script("--upgrade", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.called()
        self.assertEqual(calls[0], "brew upgrade herdr")
        self.assertIn("herdr integration install claude", calls)

    def mise_layout(self, listed: bool = True) -> Path:
        """A tool laid out as mise does, a bin inside its install directory, and mise's listing of it."""
        install = self.dir / "mise" / "installs" / "github-example-herdr" / "1.0.0"
        self.stub("herdr", "1.0.0", where=install / "bin")
        other = self.dir / "mise" / "installs" / "aqua-example-herdr" / "0.9.0"
        entries = {"aqua:example/herdr": [{"install_path": str(other)}]}
        if listed:
            entries["github:example/herdr"] = [{"install_path": str(install)}]
        (self.dir / "mise_ls.json").write_text(json.dumps(entries), encoding="utf-8")
        self.stub("mise", "mise 2024.1.1")
        return install

    def test_mise_upgrades_the_key_its_listing_gives_for_the_install_path(self) -> None:
        self.mise_layout()
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("--upgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called()[0], "mise upgrade github:example/herdr")
        self.assertEqual(self.report()["herdr"]["manager"], "mise")

    def test_a_report_reads_mises_listing_once_for_a_mise_tool(self) -> None:
        self.mise_layout()
        self.calls.write_text("", encoding="utf-8")
        self.assertEqual(self.report()["herdr"]["manager"], "mise")
        self.assertEqual(self.calls.read_text(encoding="utf-8").count("mise ls --json"), 1)

    def test_a_report_reads_mises_listing_once_for_a_tool_it_does_not_list(self) -> None:
        self.mise_layout(listed=False)
        (self.bin / "herdr").unlink()
        self.stub("codex", "codex-cli 1.0.0", where=self.home / ".local" / "bin")
        self.calls.write_text("", encoding="utf-8")
        row = self.report()["codex"]
        self.assertEqual((row["manager"], row["notes"]), ("self", []))
        self.assertEqual(self.calls.read_text(encoding="utf-8").count("mise ls --json"), 1)

    def test_a_mise_tool_the_listing_does_not_hold_is_reported_and_not_run(self) -> None:
        self.mise_layout(listed=False)
        result = self.run_script("--upgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("mise upgrade", " ".join(self.called()))
        self.assertIn("upgrade it with mise by hand", result.stdout)

    def test_a_relocated_mise_tool_is_read_from_mises_listing_not_its_path(self) -> None:
        # MISE_DATA_DIR moved: no /mise/installs/ segment, and a plain binary that would otherwise read as self.
        install = self.dir / "agent-tools" / "installs" / "codex" / "1.0.0"
        self.stub("herdr", "1.0.0", where=install / "bin")
        listing = {"herdr": [{"install_path": str(install)}]}
        (self.dir / "mise_ls.json").write_text(json.dumps(listing), encoding="utf-8")
        self.stub("mise", "mise 2024.1.1")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("--upgrade", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called()[0], "mise upgrade herdr")
        self.assertEqual(self.report()["herdr"]["manager"], "mise")

    def test_a_tool_npm_owns_is_reported_and_never_upgraded_through_npm(self) -> None:
        self.stub("herdr", "herdr 0.9.0", where=self.dir / "lib" / "node_modules" / "herdr" / "bin")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("--upgrade", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertIn(
            "no managed tool is upgraded through npm, so upgrade herdr with npm by hand",
            result.stdout,
        )

    def plan(self, tool: str, path: str, manager: str) -> str:
        """Runs the script's own manager_plan, with the final call to main cut off so it can be sourced."""
        body = SCRIPT.read_text(encoding="utf-8").rsplit('\nmain "$@"', 1)[0]
        harness = self.dir / "plan.sh"
        harness.write_text(
            body
            + f'\nmanager_plan {tool} {path} {manager}\nprintf "%s|%s" "${{PLAN_CMD[*]}}" "$PLAN_WHY"\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            ["bash", str(harness)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
            env={"PATH": f"{no_live_gh.STUB_DIR}:{SYSTEM_BIN}", "HOME": str(self.home)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_apt_is_left_to_upgrade_host_and_nix_is_reported_not_run(self) -> None:
        self.assertEqual(
            self.plan("codex", "/usr/bin/codex", "apt"),
            "|apt owns it and upgrade-host.sh upgrades it",
        )
        nix = self.plan("codex", "/nix/store/x/bin/codex", "nix")
        self.assertTrue(nix.startswith("|Nix is declarative, so update it where it is declared"))

    def classify(self, path: str, npm_root: str, env: dict[str, str] | None = None) -> str:
        """Runs the script's own tool_manager, with npm's global root fixed and main cut off so it can be sourced."""
        body = SCRIPT.read_text(encoding="utf-8").rsplit('\nmain "$@"', 1)[0]
        harness = self.dir / "classify.sh"
        harness.write_text(
            body + f"\nnpm_root() {{ printf '%s' '{npm_root}'; }}\ntool_manager '{path}'\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            ["bash", str(harness)],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=30,
            env={
                "PATH": f"{no_live_gh.STUB_DIR}:{SYSTEM_BIN}",
                "HOME": str(self.home),
                **(env or {}),
            },
        )  # fmt: skip
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_a_bun_moved_by_bun_install_alone_is_buns_and_not_npms(self) -> None:
        bun_install = f"{self.dir}/bunhome"
        path = f"{bun_install}/install/global/node_modules/opencode-ai/bin/opencode"
        manager = self.classify(path, "/usr/lib/node_modules", {"BUN_INSTALL": bun_install})
        self.assertEqual(manager, "bun")

    def test_an_npm_root_under_a_bun_directory_is_npms_and_not_buns(self) -> None:
        root = "/opt/tools/.bun/npm/lib/node_modules"
        self.assertEqual(self.classify(f"{root}/@openai/codex/bin/codex.js", root), "npm")

    def test_a_bun_global_is_buns_when_npm_does_not_own_it(self) -> None:
        path = "/opt/tools/.bun/install/global/node_modules/opencode-ai/bin/opencode"
        self.assertEqual(self.classify(path, "/usr/lib/node_modules"), "bun")

    def test_a_nix_store_node_modules_is_nixs_and_not_npms(self) -> None:
        path = "/nix/store/abc-codex/lib/node_modules/@openai/codex/bin/codex.js"
        self.assertEqual(self.classify(path, "/usr/lib/node_modules"), "nix")

    def test_install_names_what_it_installs(self) -> None:
        result = self.run_script("--install", "--yes")
        self.assertEqual(result.returncode, 64, result.stderr)
        self.assertIn("nothing is installed by default", result.stderr)

    def test_install_leaves_an_installed_tool_alone(self) -> None:
        self.stub("herdr", "herdr 0.9.4")
        result = self.run_script("--install", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])

    def assert_install_promises_no_upgrade(self, **run: Any) -> None:
        """An install of an installed herdr claims no update, in a state where an upgrade runs none."""
        result = self.run_script("--install", "--yes", "herdr", **run)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), [])
        self.assertRegex(result.stdout, r"herdr: already installed at .+, leaving it alone\n")
        self.assertNotIn("--upgrade", result.stdout)
        upgraded = self.run_script("--upgrade", "--yes", "herdr", **run)
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertNotIn("herdr update", self.called())

    def test_an_install_promises_no_upgrade_inside_a_herdr_pane(self) -> None:
        self.stub("herdr", "herdr 0.9.4")
        self.assert_install_promises_no_upgrade(pane=True)

    def test_an_install_promises_no_upgrade_for_an_npm_owned_copy(self) -> None:
        self.stub("herdr", "herdr 0.9.4", where=self.dir / "lib" / "node_modules" / "herdr" / "bin")
        self.assert_install_promises_no_upgrade()

    def test_install_dry_run_names_the_installer(self) -> None:
        result = self.run_script("--install", "--dry-run", "claude", "cswap")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(
            result.stdout, r"\[dry run\] curl -fsSL https://claude.ai/install.sh -o \S+ && bash \S+"
        )
        self.assertIn("[dry run] uv tool install claude-swap", result.stdout)

    def test_herdr_upgrade_reinstalls_only_outdated_integrations(self) -> None:
        self.stub("herdr", "herdr 0.9.4")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        result = self.run_script("--upgrade", "--yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.called()
        self.assertIn("herdr update", calls)
        self.assertIn("herdr integration install claude", calls)
        self.assertEqual(
            [call for call in calls if call.startswith("herdr integration install")],
            ["herdr integration install claude"],
        )

    def test_herdr_is_not_updated_from_inside_its_own_pane(self) -> None:
        self.stub("herdr", "herdr 0.9.4")
        result = self.run_script("--upgrade", "--yes", "herdr", pane=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("herdr update", self.called())
        self.assertIn("inside a herdr pane", result.stdout)

    def test_restart_pending_reaches_the_report(self) -> None:
        jq = shutil.which("jq")
        if jq is None:
            self.skipTest("herdr's restart state is read with jq")
        (self.bin / "jq").symlink_to(jq)
        self.stub("herdr", "herdr 0.9.4")
        self.assertIs(self.report()["herdr"]["restart_pending"], False)
        status = {
            "server": {"restart_needed": True},
            "update": {"server_binary_stale": True, "restart_needed": True},
        }
        (self.dir / "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
        row = self.report()["herdr"]
        self.assertIs(row["restart_pending"], True)
        self.assertTrue(any("restart" in note for note in row["notes"]))
        for unreadable in (
            '{"server": {}}',
            '{"update": {"restart_needed": null}}',
            '{"update": {"restart_needed": "false"}}',
        ):
            with self.subTest(status=unreadable):
                (self.dir / "status.json").write_text(unreadable, encoding="utf-8")
                self.assertIsNone(self.report()["herdr"]["restart_pending"])
        text = self.run_script("--report")
        self.assertIn("could not read whether a running server needs a restart", text.stdout)

    def test_report_shape(self) -> None:
        self.native("claude", "2.1.299 (Claude Code)")
        rows = self.report()
        self.assertEqual(list(rows), ["claude", "codex", "opencode", "herdr", "cswap"])
        for row in rows.values():
            self.assertEqual(
                set(row),
                {"tool", "installed", "path", "manager", "status", "restart_pending", "notes"},
            )
        self.assertEqual(rows["claude"]["installed"], "2.1.299")
        self.assertEqual(rows["claude"]["manager"], "self")
        self.assertEqual(
            rows["codex"],
            {
                "tool": "codex",
                "installed": None,
                "path": None,
                "manager": None,
                "status": "absent",
                "restart_pending": None,
                "notes": [],
            },
        )

    def test_the_report_notes_a_claude_below_its_floor(self) -> None:
        self.native("claude", "2.1.280 (Claude Code)")
        self.assertEqual(
            self.report()["claude"]["notes"],
            ["at 2.1.280, below the fleet floor 2.1.281, --upgrade updates it"],
        )

    def test_the_report_says_nothing_of_a_claude_at_its_floor(self) -> None:
        self.native("claude", "2.1.281 (Claude Code)")
        self.assertEqual(self.report()["claude"]["notes"], [])

    def test_the_report_says_upgrade_does_not_fix_a_floor_it_will_not_run(self) -> None:
        root = self.dir / "lib" / "node_modules"
        self.stub("claude", "2.1.0 (Claude Code)", where=root / "claude-fork" / "bin")
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        notes = self.report()["claude"]["notes"]
        self.assertIn(
            "at 2.1.0, below the fleet floor 2.1.281, which --upgrade does not fix here, per the note above",
            notes,
        )

    def test_an_unreadable_claude_version_is_noted_and_warned_about_but_never_fails(self) -> None:
        self.native("claude", "Claude Code")
        self.assertEqual(
            self.report()["claude"]["notes"],
            ["its version could not be read, so it is not known to meet the fleet floor 2.1.281"],
        )
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not be read after the run", result.stderr)

    def test_an_upgrade_that_leaves_claude_below_its_floor_fails(self) -> None:
        self.native("claude", "2.1.0 (Claude Code)")
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(
            "claude: at 2.1.0 after the run, still below the fleet floor 2.1.281", result.stderr
        )
        self.assertEqual(self.called(), ["claude update"])

    def test_an_upgrade_that_lifts_claude_past_its_floor_passes(self) -> None:
        self.native_text("claude", RELOCATING_STUB)
        result = self.run_script("--upgrade", "--yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("fleet floor", result.stderr)

    def test_a_stray_claude_below_its_floor_is_reported_and_left_for_a_fix_by_hand(self) -> None:
        root = self.dir / "lib" / "node_modules"
        self.stub(
            "claude", "2.1.0 (Claude Code)", where=root / "@anthropic-ai" / "claude-code" / "bin"
        )
        (self.dir / "npm_root").write_text(str(root), encoding="utf-8")
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("claude", "npm uninstall -g @anthropic-ai/claude-code")

    def test_a_dry_run_upgrade_never_fails_on_the_floor(self) -> None:
        self.native("claude", "2.1.0 (Claude Code)")
        result = self.run_script("--upgrade", "--dry-run", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[dry run] claude update", result.stdout)

    def test_an_install_that_lands_below_the_floor_fails(self) -> None:
        self.curl()
        (self.dir / "installer.sh").write_text(
            f'#!/bin/bash\nprintf \'#!/bin/bash\\nprintf "2.1.0 (Claude Code)\\\\n"\\n\' >"{self.bin}/claude"\n'
            f'chmod +x "{self.bin}/claude"\n',
            encoding="utf-8",
        )
        result = self.run_script("--install", "--yes", "claude")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("claude - -> 2.1.0", result.stdout)
        self.assertIn("still below the fleet floor 2.1.281", result.stderr)

    def test_version_below_compares_three_numbers_and_ignores_a_suffix(self) -> None:
        lines = SCRIPT.read_text(encoding="utf-8").rstrip("\n").split("\n")
        functions = self.dir / "functions.sh"
        functions.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        for have, want, below in [
            ("2.1.280", "2.1.281", True),
            ("2.1.281", "2.1.281", False),
            ("2.1.281-beta.1", "2.1.281", False),
            ("2.1.1000", "2.1.281", False),
            ("2.0.999", "2.1.281", True),
            ("3.0.0", "2.1.281", False),
            ("2.1.09", "2.1.10", True),
            ("2.1.281-1", "2.1.281", False),
            ("2.1", "2.1.0", False),
            ("2.1.281.0", "2.1.282", True),
        ]:
            with self.subTest(have=have, want=want):
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        f'source "{functions}"\nversion_below "$1" "$2"\n',
                        "bash",
                        have,
                        want,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=30,
                )
                # A crash under set -e also exits 1, so an empty stderr is what tells "not below" from it.
                self.assertEqual(result.returncode, 0 if below else 1, result.stderr)
                self.assertEqual(result.stderr, "")

    def test_refusals(self) -> None:
        for arguments, message in [
            (("--upgrade", "--json"), "applies only to --report"),
            (("--upgrade", "--all"), "--all names every tool for --install"),
            (("--report", "nosuch"), 'Unknown tool "nosuch"'),
            (("--report", "Herdr"), 'Unknown tool "Herdr"'),
            (("--report", "--upgrade"), "More than one action"),
        ]:
            with self.subTest(arguments=arguments):
                result = self.run_script(*arguments)
                self.assertEqual(result.returncode, 64, result.stderr)
                self.assertIn(message, result.stderr)

    def test_json_string_round_trips_every_escaped_character(self) -> None:
        lines = SCRIPT.read_text(encoding="utf-8").rstrip("\n").split("\n")
        self.assertEqual(lines[-1], 'main "$@"')
        functions = self.dir / "functions.sh"
        functions.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", f'source "{functions}"\njson_string "$1"\n', "bash", AWKWARD],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**os.environ, "LC_ALL": "C.UTF-8"},
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), AWKWARD)


SCRIPT_PS_COPY = ROOT / "host-setup" / "windows" / "install-agents.ps1"


class TestVersionHelperCopies(unittest.TestCase):
    """install-agents.ps1 carries copies of install-tools.ps1's version helpers, since each script runs alone."""

    def test_the_copies_match_their_source(self) -> None:
        def body(path: Path, name: str) -> str:
            text = path.read_text(encoding="utf-8")
            start = text.index(f"function {name} {{")
            return text[start : text.index("\n}\n", start)]

        source = ROOT / "host-setup" / "windows" / "install-tools.ps1"
        for name in ("Get-VersionKey", "Compare-HostVersion"):
            with self.subTest(name=name):
                self.assertEqual(body(SCRIPT_PS_COPY, name), body(source, name))


PWSH = shutil.which("pwsh")
SCRIPT_PS = ROOT / "host-setup" / "windows" / "install-agents.ps1"


@unittest.skipUnless(PWSH, "needs pwsh to run the Windows updater")
# The stubs are bash scripts, and a hosted Windows runner is elevated, which the updater refuses by design.
# This harness therefore runs the Windows script under pwsh on a POSIX host.
@unittest.skipIf(sys.platform == "win32", "drives the Windows updater with POSIX stub tools")
class TestInstallAgentsWindows(unittest.TestCase):
    """`install-agents.ps1`, run whole under pwsh on this host against stub tools.

    The Windows-only checks degrade on another host, so the elevation refusal is not exercised
    here, and neither is a real Windows path. Manager detection reads a path with either separator.
    """

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.dir / "home"
        self.home.mkdir()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.calls = self.dir / "calls.log"
        self.calls.touch()
        (self.dir / "status.json").write_text(
            '{"update":{"restart_needed":false}}', encoding="utf-8"
        )

    def stub(self, name: str, banner: str, directory: Path | None = None) -> Path:
        where = directory or self.bin
        where.mkdir(parents=True, exist_ok=True)
        path = where / name
        path.write_text(STUB.replace("$BANNER", banner.replace("'", "")), encoding="utf-8")
        path.chmod(0o755)
        return path

    def own_npm(self, shim: Path, prefix: Path, package: str) -> Path:
        """Installs `package` under the prefix and has the shim name its directory, as npm's own shim does."""
        directory = prefix / "node_modules" / package
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")
        with shim.open("a", encoding="utf-8") as handle:
            handle.write(f"\n# node_modules/{package}/bin/cli.js\n")
        return shim

    def run_script(
        self,
        *arguments: str,
        pane: bool = False,
        extra_path: Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        directories = [str(self.bin), no_live_gh.STUB_DIR, SYSTEM_BIN]
        if extra_path is not None:
            directories.insert(0, str(extra_path))
        env = {
            "PATH": os.pathsep.join(directories),
            "HOME": str(self.home),
            "CALLS": str(self.calls),
            "STUB_DIR": str(self.dir),
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "POWERSHELL_TELEMETRY_OPTOUT": "1",
        }
        if pane:
            env["HERDR_PANE_ID"] = "test-pane"
        env.update(extra_env or {})
        assert PWSH is not None
        return subprocess.run(
            [PWSH, "-NoProfile", "-File", str(SCRIPT_PS), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
            timeout=120,
        )

    def native(self, name: str, banner: str) -> Path:
        """The managed copy of claude, from its native installer in ~\\.local\\bin, which the script adds to its own PATH."""
        return self.stub(name, banner, self.home / ".local" / "bin")

    def native_text(self, name: str, text: str) -> Path:
        path = self.home / ".local" / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path

    def assert_stray(self, tool: str, removal: str | None = None, **run: Any) -> None:
        """An upgrade runs nothing for the tool and names its hand fix."""
        result = self.run_script("-Upgrade", "-Yes", tool, **run)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [c for c in self.recorded() if not c.endswith("--version") and c not in READS],
            [],
        )
        self.assertIn("remove it by hand", result.stderr)
        self.assertIn(f"then run: install-agents.ps1 -Install {tool}", result.stderr)
        if removal is not None:
            self.assertIn(removal, result.stderr)

    def recorded(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines()

    def stray_npm_opencode(self, package: str) -> Path:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("opencode", "1.0.0", npm_bin), self.dir, package)
        self.stub("npm", "npm 10.0.0")
        return npm_bin

    def managed_package(self) -> None:
        managed = self.dir / "node_modules" / "@opencode" / "cli"
        managed.mkdir(parents=True)
        (managed / "package.json").write_text("{}", encoding="utf-8")

    def test_the_report_names_how_to_fix_a_stray_opencode_by_hand(self) -> None:
        npm_bin = self.stray_npm_opencode("opencode-ai")
        result = self.run_script("-Report", "-Json", "opencode", extra_path=npm_bin)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", notes)
        self.assertIn("then run: install-agents.ps1 -Install opencode", notes)

    def test_a_managed_opencode_is_upgraded_through_npm(self) -> None:
        npm_bin = self.stray_npm_opencode("@opencode/cli")
        result = self.run_script("-Upgrade", "-Yes", "opencode", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "npm install -g --allow-scripts=@opencode/cli @opencode/cli@latest", self.recorded()
        )

    def test_upgrade_with_a_stray_opencode_and_no_managed_package_removes_nothing(self) -> None:
        npm_bin = self.stray_npm_opencode("opencode-ai")
        result = self.run_script("-Upgrade", "-Yes", "opencode", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [c for c in self.recorded() if c.startswith(("npm install", "npm uninstall"))]
        self.assertEqual(calls, [])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", result.stderr)

    def test_upgrade_leaves_opencode_alone_while_a_stray_sits_ahead_of_the_managed_package(
        self,
    ) -> None:
        npm_bin = self.stray_npm_opencode("opencode-ai")
        self.managed_package()
        result = self.run_script("-Upgrade", "-Yes", "opencode", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [c for c in self.recorded() if c.startswith(("npm install", "npm uninstall"))]
        self.assertEqual(calls, [])
        self.assertIn("then run: install-agents.ps1 -Install opencode", result.stderr)

    def test_install_leaves_a_stray_opencode_and_names_its_fix(self) -> None:
        npm_bin = self.stray_npm_opencode("opencode-ai")
        result = self.run_script("-Install", "-Yes", "opencode", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [c for c in self.recorded() if c.startswith(("npm install", "npm uninstall"))]
        self.assertEqual(calls, [])
        self.assertIn("remove it by hand: npm uninstall -g opencode-ai", result.stderr)

    def test_a_shim_outside_the_npm_prefix_is_not_planned_as_an_npm_removal(self) -> None:
        # A shim naming the package's directory, left by an earlier Node outside the prefix the npm on PATH reports.
        stale = self.dir / "old-node" / "npm"
        (self.dir / "npm_prefix").write_text(str(self.dir / "current"), encoding="utf-8")
        self.own_npm(self.stub("opencode", "1.0.0", stale), self.dir / "current", "opencode-ai")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Upgrade", "-Yes", "opencode", extra_path=stale)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not under the prefix of the npm on PATH", result.stderr)
        self.assertNotIn("npm uninstall -g opencode-ai", result.stderr)

    def test_a_copy_no_manager_owns_is_still_a_stray_where_npm_cannot_say(self) -> None:
        # An npm that reports no prefix, so only an npm copy goes untold, and this one is no npm copy.
        self.stub("opencode", "1.0.0")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Upgrade", "-Yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand", result.stderr)
        writes = [c for c in self.recorded() if not c.endswith("--version") and c not in READS]
        self.assertEqual(writes, [])

    def test_an_opencode_1_shim_is_a_stray_where_npm_cannot_say(self) -> None:
        # No npm on the test PATH, so only the shim's own text names its package.
        shims = self.dir / "npm"
        self.own_npm(self.stub("opencode", "1.0.0", shims), self.dir, "opencode-ai")
        result = self.run_script("-Report", "-Json", "opencode", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("npm uninstall -g opencode-ai", notes)

    def test_a_removal_names_its_package_where_npm_reports_no_prefix(self) -> None:
        # An npm stub with no prefix file answers, so only the shim's own text names its package.
        shims = self.dir / "npm"
        self.own_npm(self.stub("opencode", "1.0.0", shims), self.dir, "opencode-ai")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Report", "-Json", "opencode", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("did not report its prefix, so run: npm uninstall -g opencode-ai", notes)

    def test_a_managed_shim_is_not_called_a_stray_where_npm_cannot_say(self) -> None:
        # An npm stub with no prefix file answers, and the shim names the recorded package.
        shims = self.dir / "npm"
        self.own_npm(self.stub("opencode", "2.0.0", shims), self.dir, "@opencode/cli")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Report", "-Json", "opencode", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertNotIn("remove it by hand", notes)

    def test_a_stray_choco_opencode_names_its_removal_and_runs_no_choco(self) -> None:
        bin_dir = self.dir / "chocolatey" / "bin"
        self.stub("opencode", "1.0.0", bin_dir)
        self.stub("choco", "choco 2.0.0")
        self.stub("npm", "npm 10.0.0")
        (self.dir / "npm_prefix").write_text(str(self.dir / "prefix"), encoding="utf-8")
        result = self.run_script(
            "-Upgrade",
            "-Yes",
            "opencode",
            extra_path=bin_dir,
            extra_env=self.choco_lib("opencode2", "opencode.exe"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("choco uninstall opencode2 -y", result.stderr)
        calls = [c for c in self.recorded() if not c.endswith("--version")]
        self.assertEqual([c for c in calls if c.startswith(("choco", "npm install"))], [])

    def test_a_stray_opencode_no_manager_owns_is_fixed_by_deleting_it(self) -> None:
        self.stub("opencode", "1.0.0")
        self.stub("npm", "npm 10.0.0")
        (self.dir / "npm_prefix").write_text(str(self.dir / "prefix"), encoding="utf-8")
        result = self.run_script("-Upgrade", "-Yes", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no package manager owns it, so delete", result.stderr)
        writes = [c for c in self.recorded() if not c.endswith("--version") and c not in READS]
        self.assertEqual(writes, [])

    def test_a_native_claude_alone_is_upgraded_by_its_own_updater(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        result = self.run_script("-Upgrade", "-Yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("claude update", self.recorded())
        self.assertNotIn("remove it by hand", result.stderr)

    def test_codex_in_the_install_directory_the_installer_honors_is_the_managed_copy(self) -> None:
        directory = self.dir / "codex-bin"
        self.stub("codex", "codex-cli 0.149.1", directory)
        result = self.run_script(
            "-Upgrade",
            "-Yes",
            "codex",
            extra_path=directory,
            extra_env={"CODEX_INSTALL_DIR": str(directory)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codex update", self.recorded())
        self.assertNotIn("remove it by hand", result.stderr)

    def test_codex_under_the_local_app_data_install_directory_is_the_managed_copy(self) -> None:
        local = self.dir / "local"
        directory = local / "Programs" / "OpenAI" / "Codex" / "bin"
        self.stub("codex", "codex-cli 0.149.1", directory)
        result = self.run_script(
            "-Upgrade",
            "-Yes",
            "codex",
            extra_path=directory,
            extra_env={"LOCALAPPDATA": str(local)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codex update", self.recorded())
        self.assertNotIn("remove it by hand", result.stderr)

    def test_an_npm_claude_ahead_of_the_native_one_is_reported_and_neither_runs(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(
            self.stub("claude", "2.1.0 (Claude Code)", npm_bin),
            self.dir,
            "@anthropic-ai/claude-code",
        )
        self.stub("npm", "npm 10.0.0")
        self.assert_stray(
            "claude", "npm uninstall -g @anthropic-ai/claude-code", extra_path=npm_bin
        )

    def test_an_npm_copy_in_the_managed_directory_is_still_a_stray(self) -> None:
        npm_bin = self.home / ".local" / "bin"
        (self.dir / "npm_prefix").write_text(str(npm_bin), encoding="utf-8")
        self.own_npm(
            self.stub("claude", "2.1.300 (Claude Code)", npm_bin),
            npm_bin,
            "@anthropic-ai/claude-code",
        )
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("claude", "npm uninstall -g @anthropic-ai/claude-code")

    def test_install_leaves_a_stray_codex_and_names_its_fix(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", npm_bin), self.dir, "@openai/codex")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Install", "-Yes", "codex", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)
        self.assertNotIn("npm install", " ".join(self.recorded()))

    def test_a_stray_no_manager_owns_is_fixed_by_deleting_it(self) -> None:
        self.stub("claude", "2.1.300 (Claude Code)")
        result = self.run_script("-Upgrade", "-Yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no package manager owns it, so delete", result.stderr)
        self.assertNotIn("claude update", self.recorded())

    def test_upgrade_drives_only_present_tools(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        self.stub("herdr", "herdr 0.9.0")
        result = self.run_script("-Upgrade", "-Yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.recorded()
        self.assertIn("claude update", calls)
        self.assertIn("herdr update", calls)
        self.assertFalse([c for c in calls if c.startswith(("codex", "opencode", "uv"))])
        self.assertIn("codex: not installed, leaving it absent", result.stdout)

    def test_cswap_upgrade_runs_uv_directly(self) -> None:
        self.stub("cswap", "cswap 0.1.0")
        self.stub("uv", "uv 0.5.0")
        result = self.run_script("-Upgrade", "-Yes", "cswap")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uv tool upgrade claude-swap", self.recorded())
        self.assertNotIn("cswap upgrade", self.recorded())

    def test_an_npm_codex_is_a_stray_and_is_never_upgraded_through_npm(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", npm_bin), self.dir, "@openai/codex")
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("codex", "npm uninstall -g @openai/codex", extra_path=npm_bin)

    def test_a_dry_run_names_the_hand_fix_for_a_stray_and_runs_nothing(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", npm_bin), self.dir, "@openai/codex")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Upgrade", "-Yes", "-DryRun", "codex", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)
        self.assertNotIn("[dry run]", result.stdout)

    def test_the_report_names_the_removal_and_the_install_for_a_stray_codex(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", npm_bin), self.dir, "@openai/codex")
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Report", "-Json", "codex", extra_path=npm_bin)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        self.assertEqual(len(notes), 1)
        self.assertIn("is the npm copy rather than the managed copy in ", notes[0])
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", notes[0])
        self.assertIn("then run: install-agents.ps1 -Install codex", notes[0])

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root can write the unwritable directory"
    )
    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "root can write the unwritable directory"
    )
    def test_a_stray_in_an_unwritable_npm_directory_is_reported_and_not_run(self) -> None:
        prefix = self.dir / "npmprefix"
        (self.dir / "npm_prefix").write_text(str(prefix), encoding="utf-8")
        self.own_npm(
            self.stub("codex", "codex-cli 0.1.0", prefix / "node_modules" / ".bin"),
            prefix,
            "@openai/codex",
        )
        self.stub("npm", "npm 10.0.0")
        prefix.chmod(0o555)
        self.addCleanup(prefix.chmod, 0o755)
        self.assert_stray("codex", extra_path=prefix / "node_modules" / ".bin")

    def test_a_stray_fails_nothing_and_the_other_tools_still_run(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", npm_bin), self.dir, "@openai/codex")
        self.stub("npm", "npm 10.0.0")
        self.native("claude", "2.1.300 (Claude Code)")
        result = self.run_script("-Upgrade", "-Yes", extra_path=npm_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("remove it by hand: npm uninstall -g @openai/codex", result.stderr)
        self.assertIn("claude update", self.recorded())
        self.assertNotIn("npm install", " ".join(self.recorded()))

    def bun_package(self, name: str) -> None:
        self.bun_manifests(self.home / ".bun" / "install" / "global", name)

    def bun_manifests(self, bun_global: Path, *names: str, command: str = "codex") -> None:
        """Bun's global manifest listing each package, and each package's own naming the command."""
        for name in names:
            package = bun_global / "node_modules" / name
            package.mkdir(parents=True, exist_ok=True)
            (package / "package.json").write_text(
                json.dumps({"name": name, "bin": {command: "cli.js"}}), encoding="utf-8"
            )
        (bun_global / "package.json").write_text(
            json.dumps({"dependencies": dict.fromkeys(names, "1.0.0")}), encoding="utf-8"
        )

    def test_a_bun_codex_is_a_stray_and_is_never_upgraded_through_bun(self) -> None:
        # The real Windows layout of bun: a copied shim in .bun\bin and the package under install\global.
        bun_bin = self.home / ".bun" / "bin"
        self.stub("codex", "1.0.0", bun_bin)
        self.bun_package("@openai/codex")
        self.stub("bun", "1.1.0")
        self.assert_stray("codex", "bun remove -g @openai/codex", extra_path=bun_bin)

    def test_a_tool_bun_owns_is_reported_and_never_upgraded_through_bun(self) -> None:
        bun_bin = self.home / ".bun" / "bin"
        self.stub("herdr", "1.0.0", bun_bin)
        self.stub("bun", "1.1.0")
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=bun_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in self.recorded() if c.startswith("bun")], [])
        self.assertIn("no managed tool is upgraded through bun", result.stdout)

    def test_scoop_updates_the_app_its_which_names(self) -> None:
        root = self.dir / "Apps" / "scoop"
        shims = root / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scoop update herdr", self.recorded())
        self.assertNotIn("scoop update scoop", self.recorded())

    def scoop_which(self, answer: str) -> None:
        scoop = self.bin / "scoop"
        scoop.write_text(
            '#!/bin/bash\nprintf "scoop %s\\n" "$*" >>"$CALLS"\n'
            f'[[ $1 == which ]] && echo "{answer}"\nexit 0\n',
            encoding="utf-8",
        )
        scoop.chmod(0o755)

    def test_scoops_tilde_path_for_a_per_user_install_is_expanded_before_matching(self) -> None:
        shims = self.home / "scoop" / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which("~\\scoop\\apps\\herdr\\current\\herdr.exe")
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scoop update herdr", self.recorded())

    def test_a_fork_under_the_npm_prefix_is_a_stray_npm_does_not_remove(self) -> None:
        prefix = self.dir / "npmprefix"
        (self.dir / "npm_prefix").write_text(str(prefix), encoding="utf-8")
        self.stub("codex", "codex-cli 9.9.9", prefix)
        self.own_npm(prefix / "codex", prefix, "codex-fork")
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("codex", "are not the npm package @openai/codex", extra_path=prefix)

    def test_a_fork_under_bun_is_a_stray_bun_does_not_remove(self) -> None:
        fork = self.home / ".bun" / "bin"
        self.stub("codex", "1.0.0", fork)
        self.bun_package("codex-fork")
        self.stub("bun", "1.1.0")
        self.assert_stray(
            "codex",
            "could not be read as bun's global package @openai/codex, so remove it where",
            extra_path=fork,
        )

    def test_a_bun_shim_two_packages_could_own_gets_no_command(self) -> None:
        # A shim bun copied names no package, so its owner is read only where one package provides the command.
        native = self.native("claude", "2.1.300 (Claude Code)")
        bun_bin = self.home / ".bun" / "bin"
        self.stub("claude", "2.0.0", bun_bin)
        bun_global = self.home / ".bun" / "install" / "global"
        own, fork = "@anthropic-ai/claude-code", "claude-fork"
        self.bun_manifests(bun_global, own, command="claude")
        self.assertIn(
            f"bun is not on PATH, so run: bun remove -g {own}",
            self.behind_notes(native.parent, bun_bin)[0],
        )
        self.stub("bun", "1.1.0")
        self.assertIn(f"by hand: bun remove -g {own}", self.behind_notes(native.parent, bun_bin)[0])
        self.bun_manifests(bun_global, own, fork, command="claude")
        self.assert_unread(self.behind_notes(native.parent, bun_bin)[0])
        manifest = bun_global / "node_modules" / fork / "package.json"
        # A bin given as one path is a command named after its package, which here is not claude.
        manifest.write_text('{"bin": "cli.js"}', encoding="utf-8")
        self.assertIn(f"bun remove -g {own}", self.behind_notes(native.parent, bun_bin)[0])
        manifest.write_text("not json", encoding="utf-8")
        self.assert_unread(self.behind_notes(native.parent, bun_bin)[0])
        self.bun_manifests(bun_global, own, "@example/claude", command="claude")
        scoped = bun_global / "node_modules" / "@example" / "claude" / "package.json"
        scoped.write_text('{"bin": "cli.js"}', encoding="utf-8")
        self.assert_unread(self.behind_notes(native.parent, bun_bin)[0])

    def assert_unread(self, note: str) -> None:
        """The note names the copy and gives no command that removes a package."""
        self.assertIn("claude", note)
        self.assertIn("where it was installed", note)
        for command in ("npm uninstall", "bun remove", "choco uninstall", "winget uninstall"):
            self.assertNotIn(command, note)

    def test_an_npm_copy_gets_a_command_only_for_the_package_its_shim_names(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        own = "@anthropic-ai/claude-code"
        copies = {}
        for name, package in (
            ("own", own),
            ("fork", "claude-fork"),
            ("nested", f"claude-fork/node_modules/{own}"),
        ):
            shims = self.dir / name / "npm"
            copies[name] = self.own_npm(self.stub("claude", "2.0.0", shims), shims, package)
        folders = [copy.parent for copy in copies.values()]
        for state in ("npm is not on PATH", "the npm on PATH did not report its prefix"):
            with self.subTest(state=state):
                notes = self.behind_notes(native.parent, *folders)
                self.assertEqual(len(notes), 3, notes)
                self.assertIn(f"{state}, so run: npm uninstall -g {own}", notes[0])
                for note, name in zip(notes[1:], ("fork", "nested"), strict=True):
                    self.assertIn(str(copies[name]), note)
                    self.assert_unread(note)
            # An npm stub with no prefix file answers nothing.
            self.stub("npm", "npm 10.0.0")
        # An npm that owns the shim, with the tool's own package installed beside the fork.
        (self.dir / "npm_prefix").write_text(str(folders[2]), encoding="utf-8")
        (folders[2] / "node_modules" / own).mkdir(parents=True)
        (folders[2] / "node_modules" / own / "package.json").write_text("{}", encoding="utf-8")
        self.assert_unread(self.behind_notes(native.parent, folders[2])[0])

    def test_a_projects_own_npm_copy_gets_no_global_command(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        package = "node_modules/@anthropic-ai/claude-code"
        inside = self.dir / "inside" / package / "bin"
        self.stub("claude", "2.0.0", inside)
        # The same layout is read as the tool's own until a package.json makes the folder a project.
        self.assertIn("npm uninstall -g", self.behind_notes(native.parent, inside)[0])
        (self.dir / "inside" / "package.json").write_text("{}", encoding="utf-8")
        linked = self.dir / "linked" / "node_modules" / ".bin"
        shim = self.stub("claude", "2.0.0", linked)
        with shim.open("a", encoding="utf-8") as handle:
            handle.write(f"\n# {self.dir}/linked/{package}/cli.js\n")
        for state in ("absent", "silent"):
            with self.subTest(npm=state):
                notes = self.behind_notes(native.parent, inside, linked)
                self.assertEqual(len(notes), 2, notes)
                for note, folder in zip(notes, (inside, linked), strict=True):
                    self.assertIn(f"its files at {folder / 'claude'} could not be read", note)
                    self.assert_unread(note)
            # An npm stub with no prefix file answers nothing.
            self.stub("npm", "npm 10.0.0")

    def test_bun_honors_its_global_dir_variable_and_not_bunfig(self) -> None:
        custom = self.dir / "custom-global"
        bun_bin = custom / "node_modules" / "@openai" / "codex" / "bin"
        self.stub("codex", "1.0.0", bun_bin)
        self.stub("bun", "1.1.0")
        (self.home / "bunfig.toml").write_text(
            '[install]\nglobalDir = "/elsewhere"\n', encoding="utf-8"
        )
        self.assert_stray(
            "codex",
            "bun remove -g @openai/codex",
            extra_path=bun_bin,
            extra_env={"BUN_INSTALL_GLOBAL_DIR": str(custom)},
        )

    def test_a_relocated_bun_is_recognized_by_its_copied_shim_in_its_bin_directory(self) -> None:
        # The real Windows layout with both bun variables moved: a copied shim in BUN_INSTALL\bin, no .bun segment.
        bun_install = self.dir / "tools" / "bunhome"
        global_dir = self.dir / "tools" / "bunglobal"
        self.stub("codex", "1.0.0", bun_install / "bin")
        self.bun_manifests(global_dir, "@openai/codex")
        self.stub("bun", "1.1.0")
        self.assert_stray(
            "codex",
            "bun remove -g @openai/codex",
            extra_path=bun_install / "bin",
            extra_env={"BUN_INSTALL": str(bun_install), "BUN_INSTALL_GLOBAL_DIR": str(global_dir)},
        )

    def test_the_report_names_outdated_integrations_for_a_scoop_owned_herdr(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "herdr 0.9.4", shims)
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        result = self.run_script(
            "-Report", "-Json", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        self.assertIn("integrations outdated: claude, -Upgrade reinstalls them", notes)

    def test_herdr_upgraded_by_scoop_gets_the_same_post_step(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "herdr 0.9.4", shims)
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        (self.dir / "outdated").write_text("claude: outdated (v9) (/x/hook.sh)\n", encoding="utf-8")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.recorded()
        self.assertIn("scoop update herdr", calls)
        self.assertIn("herdr integration install claude", calls)

    def test_a_scoop_root_written_with_a_trailing_separator_still_matches(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "herdr 0.9.4", shims)
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": f"{root}/"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scoop update herdr", self.recorded())

    def test_scoops_own_config_names_the_root_when_the_environment_does_not(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "1.0.0", shims)
        config = self.home / ".config" / "scoop"
        config.mkdir(parents=True)
        (config / "config.json").write_text(json.dumps({"root_path": str(root)}), encoding="utf-8")
        report = self.run_script("-Report", "-Json", "herdr", extra_path=shims)
        self.assertEqual(json.loads(report.stdout)["tools"][0]["manager"], "scoop")
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scoop update herdr", self.recorded())

    def test_an_unreadable_scoop_config_falls_back_to_the_defaults(self) -> None:
        config = self.home / ".config" / "scoop"
        config.mkdir(parents=True)
        (config / "config.json").write_text("{ not json", encoding="utf-8")
        shims = self.home / "scoop" / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which("~\\scoop\\apps\\herdr\\current\\herdr.exe")
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=shims)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scoop update herdr", self.recorded())

    def test_a_global_scoop_app_is_reported_with_its_elevated_command(self) -> None:
        glob = self.dir / "GlobalScoop"
        shims = glob / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which(f"{glob}/apps/herdr/current/herdr.exe")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP_GLOBAL": str(glob)}
        )
        self.assertNotIn("scoop update", " ".join(self.recorded()))
        self.assertIn(
            "scoop's global apps need an elevated shell and this script never elevates, so run in one: scoop update herdr --global",
            result.stdout,
        )

    def test_scoops_nodejs_app_is_never_updated_for_an_agent(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which(f"{root}/apps/nodejs/current/bin/herdr.exe")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertNotIn("scoop update", " ".join(self.recorded()))
        self.assertIn("it sits inside scoop's Node", result.stdout)

    def test_a_configured_scoop_root_without_a_scoop_segment_is_still_scoop(self) -> None:
        root = self.dir / "AgentTools"
        shims = root / "shims"
        self.stub("herdr", "1.0.0", shims)
        result = self.run_script(
            "-Report", "-Json", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertEqual(json.loads(result.stdout)["tools"][0]["manager"], "scoop")
        self.scoop_which(f"{root}/apps/herdr/current/herdr.exe")
        upgraded = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertIn("scoop update herdr", self.recorded())

    def test_a_scoop_path_outside_the_roots_apps_directory_is_reported_not_run(self) -> None:
        root = self.dir / "Apps" / "scoop"
        shims = root / "shims"
        self.stub("herdr", "1.0.0", shims)
        self.scoop_which(f"{self.dir}/Apps/other/apps/herdr/current/herdr.exe")
        result = self.run_script(
            "-Upgrade", "-Yes", "herdr", extra_path=shims, extra_env={"SCOOP": str(root)}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("scoop update", " ".join(self.recorded()))
        self.assertIn("scoop's name for herdr could not be read", result.stdout)

    def test_shims_directly_in_the_npm_prefix_are_classified_as_npm(self) -> None:
        prefix = self.dir / "Program Files" / "nodejs"
        (self.dir / "npm_prefix").write_text(str(prefix), encoding="utf-8")
        self.stub("codex", "codex-cli 0.1.0", prefix)
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Report", "-Json", "codex", extra_path=prefix)
        row: dict[str, Any] = json.loads(result.stdout)["tools"][0]
        self.assertEqual(row["manager"], "npm")

    def test_an_npm_global_under_a_scoop_node_is_removed_through_npm_and_not_scoop(self) -> None:
        # Scoop's real layout: npm's prefix is the persist directory, while PATH lists the linked current\bin.
        prefix = self.dir / "scoop" / "persist" / "nodejs" / "bin"
        (self.dir / "npm_prefix").write_text(str(prefix), encoding="utf-8")
        self.own_npm(self.stub("codex", "codex-cli 0.1.0", prefix), prefix, "@openai/codex")
        version = self.dir / "scoop" / "apps" / "nodejs" / "22.0.0"
        version.mkdir(parents=True)
        (version / "bin").symlink_to(prefix, target_is_directory=True)
        (version.parent / "current").symlink_to(version, target_is_directory=True)
        on_path = version.parent / "current" / "bin"
        self.stub("npm", "npm 10.0.0")
        self.scoop_which(f"{self.dir}/scoop/apps/nodejs/current/node.exe")
        self.assert_stray("codex", "npm uninstall -g @openai/codex", extra_path=on_path)
        self.assertNotIn("scoop", " ".join(self.recorded()))

    def test_a_codex_outside_the_npm_prefix_is_a_stray_no_npm_command_removes(self) -> None:
        (self.dir / "npm_prefix").write_text(str(self.dir / "somewhere"), encoding="utf-8")
        elsewhere = self.dir / "node_modules" / ".bin"
        self.stub("codex", "codex-cli 0.1.0", elsewhere)
        self.stub("npm", "npm 10.0.0")
        self.assert_stray("codex", "not under the prefix of the npm on PATH", extra_path=elsewhere)

    def winget_claude(self) -> tuple[Path, Path]:
        """The winget package's binary and the link in winget's Links directory, as a portable package lays them down."""
        winget = self.dir / "Microsoft" / "WinGet"
        package = winget / "Packages" / "Anthropic.ClaudeCode_test"
        binary = self.stub("claude", "2.0.0 (Claude Code)", package)
        links = winget / "Links"
        links.mkdir(parents=True)
        (links / "claude").symlink_to(binary)
        return links, package

    def behind_notes(self, *directories: Path | str, needle: str = "second copy") -> list[str]:
        parts = [self.bin, *directories, no_live_gh.STUB_DIR, SYSTEM_BIN]
        result = self.run_script(
            "-Report", "-Json", "claude", extra_env={"PATH": os.pathsep.join(map(str, parts))}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        return [note for note in notes if needle in note]

    def test_a_winget_claude_behind_the_native_one_is_reported_once_with_its_removal(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        links, package = self.winget_claude()
        notes = self.behind_notes(native.parent, links, package, links)
        self.assertEqual(len(notes), 1, notes)
        self.assertTrue(notes[0].startswith("this run's PATH reaches claude at "), notes[0])
        self.assertIn("the winget copy", notes[0])
        self.assertIn(
            "remove it by hand: winget uninstall --id Anthropic.ClaudeCode --exact", notes[0]
        )

    def test_a_winget_copy_gets_a_command_only_for_the_package_that_holds_it(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        winget = self.dir / "Microsoft" / "WinGet"
        fork = winget / "Packages" / "Example.ClaudeFork_test"
        self.stub("claude", "2.0.0", fork)
        self.stub("claude", "2.0.0", winget / "Links")
        notes = self.behind_notes(native.parent, fork, winget / "Links")
        self.assertEqual(len(notes), 2, notes)
        self.assertIn("belongs to winget's package Example.ClaudeFork, which is not", notes[0])
        self.assertIn("the winget package holding", notes[1])
        for note in notes:
            self.assert_unread(note)

    def test_only_claude_draws_a_note_for_a_copy_behind_the_managed_one(self) -> None:
        managed = self.home / ".local" / "bin"
        self.stub("codex", "1.0.0", managed)
        second = self.dir / "second"
        self.stub("codex", "0.9.0", second)
        env = {
            "CODEX_INSTALL_DIR": str(managed),
            "PATH": os.pathsep.join(map(str, [managed, second, no_live_gh.STUB_DIR, SYSTEM_BIN])),
        }
        result = self.run_script("-Report", "codex", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codex", result.stdout)
        self.assertNotIn("copy", result.stdout)

    def test_a_scoop_claude_behind_the_native_one_is_named_from_its_shim_file(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        shims = self.dir / "scoop" / "shims"
        self.stub("claude", "2.0.0", shims)
        app = self.dir / "scoop" / "apps" / "claude-code" / "current" / "claude.exe"
        (shims / "claude.shim").write_text(f'path = "{app}"\r\n', encoding="utf-8")
        result = self.run_script(
            "-Report",
            "-Json",
            "claude",
            extra_env={
                "SCOOP": str(self.dir / "scoop"),
                "PATH": os.pathsep.join(
                    map(str, [native.parent, shims, no_live_gh.STUB_DIR, SYSTEM_BIN])
                ),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("remove it by hand: scoop uninstall claude-code", notes)

    def choco_lib(self, package: str, name: str) -> dict[str, str]:
        tools = self.dir / "chocolatey" / "lib" / package / "tools"
        tools.mkdir(parents=True)
        (tools / name).write_text("", encoding="utf-8")
        return {"ChocolateyInstall": str(self.dir / "chocolatey")}

    def choco_behind(self, env: dict[str, str]) -> str:
        native = self.native("claude", "2.1.300 (Claude Code)")
        shims = self.dir / "chocolatey" / "bin"
        self.stub("claude", "2.0.0", shims)
        parts = [native.parent, shims, no_live_gh.STUB_DIR, SYSTEM_BIN]
        env = {**env, "PATH": os.pathsep.join(map(str, parts))}
        result = self.run_script("-Report", "-Json", "claude", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return " ".join(json.loads(result.stdout)["tools"][0]["notes"])

    def test_a_choco_package_of_the_tools_own_is_removed_by_name(self) -> None:
        notes = self.choco_behind(self.choco_lib("claude-code", "claude.exe"))
        self.assertIn("choco uninstall claude-code -y", notes)

    def test_a_choco_package_that_is_not_the_tools_own_gets_no_command(self) -> None:
        notes = self.choco_behind(self.choco_lib("volta", "claude.exe"))
        self.assertIn("choco's package volta holds a claude.exe", notes)
        self.assertNotIn("choco uninstall", notes)

    def test_a_choco_shim_two_packages_could_own_gets_no_command(self) -> None:
        env = self.choco_lib("claude-code", "claude.exe")
        self.choco_lib("claude-fork", "claude.exe")
        note = self.choco_behind(env)
        self.assertIn("the choco package holding", note)
        self.assert_unread(note)

    def test_a_choco_copy_in_a_packages_own_folder_is_that_packages(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        env = self.choco_lib("claude-code", "claude.exe")
        self.choco_lib("claude-fork", "claude.exe")
        lib = self.dir / "chocolatey" / "lib"
        for package in ("claude-code", "claude-fork"):
            self.stub("claude", "2.0.0", lib / package / "tools")
        parts = [native.parent, *(lib / p / "tools" for p in ("claude-code", "claude-fork"))]
        env["PATH"] = os.pathsep.join(map(str, [*parts, no_live_gh.STUB_DIR, SYSTEM_BIN]))
        result = self.run_script("-Report", "-Json", "claude", extra_env=env)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        self.assertEqual(len(notes), 2, notes)
        self.assertIn("choco uninstall claude-code -y", notes[0])
        self.assertIn("choco's package claude-fork", notes[1])
        self.assert_unread(notes[1])

    def test_a_shim_outside_chocos_own_bin_gets_no_command(self) -> None:
        env = self.choco_lib("claude-code", "claude.exe")
        moved = self.dir / "moved"
        (self.dir / "chocolatey").rename(moved)
        self.assert_unread(self.choco_behind({**env, "ChocolateyInstall": str(moved)}))

    def test_an_unread_choco_package_gets_no_command(self) -> None:
        notes = self.choco_behind({})
        self.assertIn("could not be read", notes)
        self.assertNotIn("choco uninstall", notes)

    def test_each_choco_package_of_a_tool_is_its_own(self) -> None:
        shims = self.dir / "chocolatey" / "bin"
        for tool in ("codex", "opencode"):
            with self.subTest(tool=tool):
                self.stub(tool, "1.0.0", shims)
                self.assert_stray(
                    tool,
                    f"choco uninstall {tool} -y",
                    extra_path=shims,
                    extra_env=self.choco_lib(tool, f"{tool}.exe"),
                )

    def test_a_scoop_copy_whose_app_cannot_be_read_gets_no_command(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        shims = self.dir / "scoop" / "shims"
        self.stub("claude", "2.0.0", shims)
        parts = [native.parent, shims, no_live_gh.STUB_DIR, SYSTEM_BIN]
        env = {"SCOOP": str(self.dir / "scoop"), "PATH": os.pathsep.join(map(str, parts))}
        result = self.run_script("-Report", "-Json", "claude", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("the scoop app holding", notes)
        self.assertNotIn("scoop uninstall", notes)
        # What scoop which names is the first copy, and this one is behind it.
        self.scoop_which(f"{self.dir}/scoop/apps/claude-code/current/claude.exe")
        env["PATH"] = f"{self.bin}{os.pathsep}{env['PATH']}"
        result = self.run_script("-Report", "-Json", "claude", extra_env=env)
        notes = " ".join(json.loads(result.stdout)["tools"][0]["notes"])
        self.assertIn("the scoop app holding", notes)
        self.assertNotIn("scoop uninstall", notes)

    def scoop_behind(self, app: str) -> str:
        native = self.native("claude", "2.1.300 (Claude Code)")
        directory = self.dir / "scoop" / "apps" / app / "current" / "bin"
        self.stub("claude", "2.0.0", directory)
        parts = [native.parent, directory, no_live_gh.STUB_DIR, SYSTEM_BIN]
        env = {"SCOOP": str(self.dir / "scoop"), "PATH": os.pathsep.join(map(str, parts))}
        result = self.run_script("-Report", "-Json", "claude", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return " ".join(json.loads(result.stdout)["tools"][0]["notes"])

    def test_a_copy_inside_a_scoop_runtime_never_gets_the_runtimes_removal(self) -> None:
        notes = self.scoop_behind("volta")
        self.assertIn("belongs to scoop's app volta, which is not the package of claude", notes)
        self.assertNotIn("scoop uninstall", notes)

    def test_a_copy_inside_a_versioned_scoop_node_never_gets_its_removal(self) -> None:
        notes = self.scoop_behind("nodejs22")
        self.assertIn("belongs to scoop's app nodejs22", notes)
        self.assertNotIn("scoop uninstall", notes)

    def test_each_scoop_app_of_a_tool_is_its_own(self) -> None:
        for tool, app in (
            ("codex", "codex"),
            ("opencode", "opencode"),
            ("opencode", "opencode1"),
            ("opencode", "opencode2"),
        ):
            with self.subTest(app=app):
                directory = self.dir / "scoop" / "apps" / app / "current"
                self.stub(tool, "1.0.0", directory)
                self.assert_stray(
                    tool,
                    f"scoop uninstall {app},",
                    extra_path=directory,
                    extra_env={"SCOOP": str(self.dir / "scoop")},
                )

    def test_a_desktop_alias_is_never_named_for_deletion(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        apps = self.dir / "Microsoft" / "WindowsApps"
        self.stub("claude", "1.0.0", apps)
        behind = " ".join(self.behind_notes(native.parent, apps, needle="Desktop"))
        self.assertIn("so update Claude Desktop", behind)
        self.assertNotIn("delete", behind)
        ahead = self.run_script("-Upgrade", "-Yes", "claude", extra_path=apps)
        self.assertEqual(ahead.returncode, 0, ahead.stderr)
        self.assertIn("so update Claude Desktop, and then run:", ahead.stderr)
        self.assertNotIn("delete", ahead.stderr)

    def test_a_copy_ahead_of_the_native_claude_says_it_is_first_on_this_runs_path(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        links, _ = self.winget_claude()
        result = self.run_script("-Upgrade", "-Yes", "claude", extra_path=links)
        self.assertIn("claude, first on this run's PATH, is the winget copy", result.stderr)

    def test_the_native_claude_reached_twice_is_not_a_second_copy(self) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        linked = self.dir / "linked"
        linked.mkdir()
        (linked / "claude").symlink_to(native)
        self.assertEqual(
            self.behind_notes(native.parent, linked, native.parent, f"{native.parent}/"), []
        )

    def test_upgrade_and_install_carry_on_past_a_winget_claude_behind_the_native_one(
        self,
    ) -> None:
        native = self.native("claude", "2.1.300 (Claude Code)")
        links, _ = self.winget_claude()
        parts = [native.parent, links, no_live_gh.STUB_DIR, SYSTEM_BIN]
        env = {"PATH": os.pathsep.join(map(str, parts))}
        for action, carried_on in (("-Upgrade", "running its updater"), ("-Install", "already")):
            result = self.run_script(action, "-Yes", "claude", extra_env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("winget uninstall --id Anthropic.ClaudeCode --exact", result.stderr)
            self.assertIn(carried_on, result.stdout)
        self.assertEqual(
            [c for c in self.recorded() if not c.endswith("--version") and c not in READS],
            ["claude update"],
        )

    def test_a_winget_claude_ahead_of_the_native_one_names_the_package_id(self) -> None:
        self.native("claude", "2.1.300 (Claude Code)")
        links, _ = self.winget_claude()
        self.assert_stray(
            "claude", "winget uninstall --id Anthropic.ClaudeCode --exact", extra_path=links
        )

    def test_winget_is_left_to_upgrade_host(self) -> None:
        links = self.dir / "Microsoft" / "WinGet" / "Links"
        self.stub("herdr", "1.0.0", links)
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=links)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("winget owns it and upgrade-host upgrades it", result.stdout)
        self.assertEqual([c for c in self.recorded() if not c.endswith("--version")], [])

    def test_choco_is_reported_with_its_command_and_never_run(self) -> None:
        bin_dir = self.dir / "chocolatey" / "bin"
        self.stub("herdr", "1.0.0", bin_dir)
        self.stub("choco", "choco 2.0.0")
        result = self.run_script("-Upgrade", "-Yes", "herdr", extra_path=bin_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "choco needs an elevated shell and this script never elevates, so run in one: choco upgrade",
            result.stdout,
        )
        self.assertNotIn("choco upgrade", " ".join(self.recorded()))

    def test_install_without_names_is_refused(self) -> None:
        result = self.run_script("-Install", "-Yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("-Install names the tools it installs", result.stderr)
        self.assertEqual(self.recorded(), [])

    def test_refusals(self) -> None:
        for arguments, message in [
            (("-Report", "-Upgrade"), "More than one action"),
            (("-Upgrade", "-Json"), "applies only to -Report"),
            (("-Upgrade", "-All"), "-All names every tool for -Install"),
            (("-Install", "-All", "herdr"), "-All and a tool name were both given"),
            (("-Report", "nosuch"), 'Unknown tool "nosuch"'),
            (("-Report", "Herdr"), 'Unknown tool "Herdr"'),
        ]:
            with self.subTest(arguments=arguments):
                result = self.run_script(*arguments)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_install_puts_opencode_in_the_managed_npm_package(self) -> None:
        self.stub("npm", "npm 10.0.0")
        result = self.run_script("-Install", "-Yes", "-DryRun", "opencode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "[dry run] npm install -g --allow-scripts=@opencode/cli @opencode/cli", result.stdout
        )

    def test_install_runs_npm_with_the_managed_package_s_scripts_allowed(self) -> None:
        """A real install hands npm the helper's arguments whole, so the allowance reaches npm."""
        self.stub("npm", "npm 10.0.0")
        # The stub installs nothing, so the run ends reporting no opencode on PATH, and only the call is checked.
        self.run_script("-Install", "-Yes", "opencode")
        self.assertIn("npm install -g --allow-scripts=@opencode/cli @opencode/cli", self.recorded())

    def test_install_runs_the_documented_codex_windows_installer(self) -> None:
        result = self.run_script("-Install", "-Yes", "-DryRun", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[dry run] download https://chatgpt.com/codex/install.ps1", result.stdout)

    def test_outdated_herdr_integrations_are_reinstalled(self) -> None:
        self.stub("herdr", "herdr 0.9.0")
        (self.dir / "outdated").write_text(
            "claude-code: outdated, run install\npi: outdated\n", encoding="utf-8"
        )
        result = self.run_script("-Upgrade", "-Yes", "herdr")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.recorded()
        self.assertIn("herdr integration install claude-code", calls)
        self.assertIn("herdr integration install pi", calls)

    def test_herdr_pane_skips_the_update_but_refreshes_integrations(self) -> None:
        self.stub("herdr", "herdr 0.9.0")
        (self.dir / "outdated").write_text("claude-code: outdated\n", encoding="utf-8")
        result = self.run_script("-Upgrade", "-Yes", "herdr", pane=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inside a herdr pane", result.stdout)
        calls = self.recorded()
        self.assertNotIn("herdr update", calls)
        self.assertIn("herdr integration install claude-code", calls)

    def test_json_report_shape(self) -> None:
        home_bin = self.home / ".local" / "bin"
        self.stub("herdr", "herdr 0.9.4", home_bin)
        (self.dir / "status.json").write_text(
            '{"update":{"restart_needed":true}}', encoding="utf-8"
        )
        result = self.run_script("-Json", extra_path=home_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        report: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["platform"], "windows")
        self.assertEqual(report["notes"], [])
        tools = {entry["tool"]: entry for entry in report["tools"]}
        self.assertEqual(list(tools), ["claude", "codex", "opencode", "herdr", "cswap"])
        for entry in tools.values():
            self.assertEqual(
                set(entry),
                {"tool", "installed", "path", "manager", "status", "restart_pending", "notes"},
            )
        self.assertEqual(tools["codex"]["status"], "absent")
        self.assertIsNone(tools["codex"]["installed"])
        herdr = tools["herdr"]
        self.assertEqual(herdr["status"], "present")
        self.assertEqual(herdr["installed"], "0.9.4")
        self.assertEqual(herdr["manager"], "self")
        self.assertIs(herdr["restart_pending"], True)
        self.assertEqual(herdr["path"], "%USERPROFILE%/.local/bin/herdr")
        self.assertTrue(any("previous binary" in n for n in herdr["notes"]))

    def claude_notes(self) -> list[str]:
        result = self.run_script("-Json", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        return notes

    def test_the_report_notes_a_claude_below_its_floor(self) -> None:
        self.native("claude", "2.1.280 (Claude Code)")
        self.assertEqual(
            self.claude_notes(),
            ["at 2.1.280, below the fleet floor 2.1.281, -Upgrade updates it"],
        )

    def test_the_report_compares_the_floor_by_number(self) -> None:
        for banner in (
            "2.1.281 (Claude Code)",
            "2.1.1000 (Claude Code)",
            "2.1.281-beta.1",
            "2.1.281-1",
        ):
            with self.subTest(banner=banner):
                self.native("claude", banner)
                self.assertEqual(self.claude_notes(), [])

    def test_the_report_says_upgrade_does_not_fix_a_floor_it_will_not_run(self) -> None:
        links = self.dir / "Microsoft" / "WinGet" / "Links"
        self.stub("claude", "2.1.0 (Claude Code)", links)
        result = self.run_script("-Json", "claude", extra_path=links)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "at 2.1.0, below the fleet floor 2.1.281, which -Upgrade does not fix here, per the note above",
            json.loads(result.stdout)["tools"][0]["notes"],
        )

    def test_an_unreadable_claude_version_is_noted_and_warned_about_but_never_fails(self) -> None:
        self.native("claude", "Claude Code")
        self.assertEqual(
            self.claude_notes(),
            ["its version could not be read, so it is not known to meet the fleet floor 2.1.281"],
        )
        result = self.run_script("-Upgrade", "-Yes", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not be read after the run", result.stderr)

    def test_an_upgrade_that_leaves_claude_below_its_floor_fails(self) -> None:
        self.native("claude", "2.1.0 (Claude Code)")
        result = self.run_script("-Upgrade", "-Yes", "claude")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(
            "claude: at 2.1.0 after the run, still below the fleet floor 2.1.281", result.stderr
        )
        self.assertIn("claude update", self.recorded())

    def test_a_stray_claude_below_its_floor_is_reported_and_left_for_a_fix_by_hand(self) -> None:
        npm_bin = self.dir / "node_modules" / ".bin"
        (self.dir / "npm_prefix").write_text(str(self.dir), encoding="utf-8")
        self.own_npm(
            self.stub("claude", "2.1.0 (Claude Code)", npm_bin),
            self.dir,
            "@anthropic-ai/claude-code",
        )
        self.stub("npm", "npm 10.0.0")
        self.assert_stray(
            "claude", "npm uninstall -g @anthropic-ai/claude-code", extra_path=npm_bin
        )

    def test_a_dry_run_upgrade_never_fails_on_the_floor(self) -> None:
        self.native("claude", "2.1.0 (Claude Code)")
        result = self.run_script("-Upgrade", "-DryRun", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[dry run] claude update", result.stdout)

    def test_upgrade_reports_the_version_now_first_on_path(self) -> None:
        self.native_text("claude", RELOCATING_STUB)
        result = self.run_script("-Upgrade", "-Yes", "claude", extra_path=self.dir / "front")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("claude 2.1.0 -> 2.2.0", result.stdout)

    def test_a_failed_upgrade_that_moved_the_version_is_still_listed_as_changed(self) -> None:
        self.native_text("claude", RELOCATING_FAILING_STUB)
        result = self.run_script("-Upgrade", "-Yes", "claude", extra_path=self.dir / "front")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("claude: its updater failed", result.stderr)
        self.assertIn("Changed:\n  claude 2.1.0 -> 2.2.0", result.stdout)

    def hold_cswap_launcher(self) -> int:
        """Runs a copy of bash as the cswap launcher and returns its pid, with uv stubbed beside it."""
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("needs bash to stand in for a running cswap")
        launcher = self.bin / "cswap"
        shutil.copy(os.path.realpath(bash), launcher)
        launcher.chmod(0o755)
        self.stub("uv", "uv 0.5.0")
        running = subprocess.Popen([str(launcher), "-c", "sleep 120; :"])
        self.addCleanup(running.wait, 10)
        self.addCleanup(running.kill)
        return running.pid

    def test_cswap_is_skipped_while_a_running_cswap_holds_its_launcher(self) -> None:
        pid = self.hold_cswap_launcher()
        result = self.run_script("-Upgrade", "-Yes", "cswap")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"a running cswap (process {pid}) holds its launcher", result.stdout)
        self.assertNotIn("uv tool upgrade claude-swap", self.recorded())

    def test_a_dry_run_also_skips_cswap_while_a_running_cswap_holds_its_launcher(self) -> None:
        pid = self.hold_cswap_launcher()
        result = self.run_script("-Upgrade", "-Yes", "-DryRun", "cswap")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"a running cswap (process {pid}) holds its launcher", result.stdout)
        self.assertNotIn("uv tool upgrade claude-swap", result.stdout)

    def assert_install_promises_no_upgrade(self, tool: str, update: str, **run: Any) -> None:
        """An install of an installed tool claims no update, in a state where an upgrade runs none."""
        result = self.run_script("-Install", "-Yes", tool, **run)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [c for c in self.recorded() if not c.endswith("--version") and c not in READS],
            [],
        )
        self.assertRegex(result.stdout, rf"{tool}: already installed at .+, leaving it alone\r?\n")
        self.assertNotIn("-Upgrade", result.stdout)
        upgraded = self.run_script("-Upgrade", "-Yes", tool, **run)
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertNotIn(update, self.recorded())

    def test_an_install_promises_no_upgrade_inside_a_herdr_pane(self) -> None:
        self.stub("herdr", "herdr 0.9.0")
        self.assert_install_promises_no_upgrade("herdr", "herdr update", pane=True)

    def test_an_install_promises_no_upgrade_while_a_running_cswap_holds_its_launcher(self) -> None:
        self.hold_cswap_launcher()
        self.assert_install_promises_no_upgrade("cswap", "uv tool upgrade claude-swap")

    def test_an_install_promises_no_upgrade_for_a_bun_owned_copy(self) -> None:
        bun_bin = self.home / ".bun" / "bin"
        self.stub("herdr", "herdr 0.9.0", bun_bin)
        self.assert_install_promises_no_upgrade("herdr", "herdr update", extra_path=bun_bin)

    def test_restart_pending_is_null_when_unreadable(self) -> None:
        self.stub("herdr", "herdr 0.9.4")
        for unreadable in (
            '{"server": {}}',
            '{"update": {"restart_needed": null}}',
            '{"update": {"restart_needed": "false"}}',
        ):
            with self.subTest(status=unreadable):
                (self.dir / "status.json").write_text(unreadable, encoding="utf-8")
                result = self.run_script("-Json")
                self.assertEqual(result.returncode, 0, result.stderr)
                entries: list[dict[str, Any]] = json.loads(result.stdout)["tools"]
                tools = {entry["tool"]: entry for entry in entries}
                self.assertIsNone(tools["herdr"]["restart_pending"])
        text = self.run_script("-Report")
        self.assertIn("could not read whether a running server needs a restart", text.stdout)

    def test_list_and_help_name_the_tools(self) -> None:
        listed = self.run_script("-List")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        for name in ("claude", "codex", "opencode", "herdr", "cswap"):
            self.assertIn(name, listed.stdout)
        helped = self.run_script("-Help")
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertTrue(helped.stdout.startswith("Usage: install-agents.ps1"))


@unittest.skipUnless(PWSH, "needs pwsh")
class TestInstallAgentsWindowsHelpers(unittest.TestCase):
    """`install-agents.ps1`'s pure path helpers, lifted by AST, so they also run on a native Windows runner.

    Unlike TestInstallAgentsWindows, they need no stub tool and no unelevated shell.
    So a hosted Windows runner exercises their separator, case, and root-boundary handling on real paths.
    """

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_functions(
        self, body: str, script: Path = SCRIPT_PS, extra: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """Runs a script's own helper functions, lifted by AST so main is not run."""
        assert PWSH is not None
        driver = (
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile("
            f"'{script}', [ref]$null, [ref]$null)\n"
            "foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {"
            f" if ($f.Name -in '{extra}', 'Resolve-FinalPath', 'Test-PathUnder', 'Test-ProtectedPath', 'Hide-Home', 'Get-CswapLauncherHolder')"
            " { . ([scriptblock]::Create($f.Extent.Text)) } }\n" + body
        )
        return subprocess.run(
            [PWSH, "-NoProfile", "-Command", driver],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
        )  # fmt: skip

    def test_files_of_one_tool_in_one_folder_are_one_copy_behind(self) -> None:
        # Get-Command returns claude.cmd and claude side by side on Windows alone, so it is stood in here.
        managed, npm = self.dir / "managed", self.dir / "npm"
        for folder, names in (
            (managed, ("claude.exe", "claude.cmd")),
            (npm, ("claude.cmd", "claude")),
        ):
            folder.mkdir()
            for name in names:
                (folder / name).write_text("", encoding="utf-8")
        found = ", ".join(
            f"[pscustomobject]@{{ Source = '{path}' }}"
            for path in (
                managed / "claude.exe",
                managed / "claude.cmd",
                npm / "claude.cmd",
                npm / "claude",
            )
        )
        body = (
            f"function Get-Command {{ {found} }}\n"
            # The host's temp folder can sit under its profile, which the real one would shorten.
            "function Hide-Home { param($Path) $Path }\n"
            "function Get-Tool { @{ ReportsCopiesBehind = $true } }\n"
            "function Get-ToolManager { 'npm' }\n"
            "function Get-StrayRemoval { 'removal' }\n"
            "function Test-StrayCopy { $false }\n"
            f"@(Get-CopiesBehindNote -ToolName 'claude' -First '{managed / 'claude.exe'}')\n"
        )
        result = self.run_functions(
            body, extra="Get-CopiesBehindNote', 'Test-SameDirectory', 'Test-DesktopAlias"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        self.assertIn(str(npm / "claude.cmd"), result.stdout)

    def test_hide_home_shortens_only_paths_inside_the_profile(self) -> None:
        # $HOME is read-only in PowerShell, so the paths are built from the real profile and a sibling of it.
        body = (
            "'inside=' + (Hide-Home -Path (Join-Path $HOME '.bun'))\n"
            "$sibling = $HOME.TrimEnd('/', '\\') + '2/bin'\n"
            "'sibling-kept=' + ((Hide-Home -Path $sibling) -eq $sibling)\n"
        )
        result = self.run_functions(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        inside, sibling = result.stdout.split("\n")[:2]
        self.assertTrue(inside.startswith("inside=%USERPROFILE%"), inside)
        self.assertEqual(sibling, "sibling-kept=True")

    def test_a_cswap_launcher_holder_is_either_launcher_in_any_case_and_nothing_else(self) -> None:
        body = (
            f"$dir = '{self.dir}'\n"
            "function Get-Process {\n"
            "  [pscustomobject]@{ Id = 41; Path = (Join-Path $dir 'cswap.exe') }\n"
            "  [pscustomobject]@{ Id = 42; Path = (Join-Path $dir.ToUpperInvariant() 'CLAUDE-SWAP.EXE') }\n"
            "  [pscustomobject]@{ Id = 43; Path = (Join-Path $dir 'cswap-other.exe') }\n"
            "  [pscustomobject]@{ Id = 44; Path = $null }\n"
            "}\n"
            "(Get-CswapLauncherHolder (Join-Path $dir 'cswap.exe')) -join ','\n"
        )
        result = self.run_functions(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "41,42", result.stderr)

    def test_install_tools_hides_home_the_same_way_and_the_two_copies_are_identical(self) -> None:
        tools = ROOT / "host-setup" / "windows" / "install-tools.ps1"

        def function_text(path: Path) -> str:
            text = path.read_text(encoding="utf-8")
            start = text.index("function Hide-Home {")
            return text[start : text.index("\n}\n", start) + 3]

        self.assertEqual(function_text(tools), function_text(SCRIPT_PS))
        body = (
            "'inside=' + (Hide-Home -Path (Join-Path $HOME '.bun'))\n"
            "$sibling = $HOME.TrimEnd('/', '\\') + '2/bin'\n"
            "'sibling-kept=' + ((Hide-Home -Path $sibling) -eq $sibling)\n"
        )
        result = self.run_functions(body, script=tools)
        self.assertEqual(result.returncode, 0, result.stderr)
        inside, sibling = result.stdout.split("\n")[:2]
        self.assertTrue(inside.startswith("inside=%USERPROFILE%"), inside)
        self.assertEqual(sibling, "sibling-kept=True")

    def test_install_tools_hides_the_profile_in_a_log_line_only_at_a_path_component(self) -> None:
        tools = ROOT / "host-setup" / "windows" / "install-tools.ps1"
        # $HOME is read-only in PowerShell, so the lines are built from the real profile and a sibling of it.
        body = (
            "$h = $HOME.TrimEnd('/', '\\')\n"
            "$script:LINES = @()\n"
            "function warn { param([string]$Message) }\n"
            "function info { param([string]$Message) $script:LINES += $Message }\n"
            "function Hide-Home { param([string]$Path) return 'LOG' }\n"
            "function Get-InstallerFailureReason { param([string]$Id, [datetime]$Since) return @{ Log = $null; Entries = @("
            '"open $h\\AppData\\x.log", "open $h/x.log", "open $h", "open ${h}: denied", "open ${h}.000\\x", "open ${h}.-backup\\x", "open ${h}..backup\\x", "open ${h}. Done", "open ${h}a\\AppData"); WingetEntries = @(); WingetLog = $null; InUse = $false } }\n'
            "function Get-ToolHolder { param([string]$Probe, [string]$Executable) return , @() }\n"
            "Write-InstallFailure -ToolName 't' -Package 'P' -Code 1 -Since (Get-Date) -Probe 't'\n"
            "$script:LINES | Where-Object { $_ -like '  open*' } | ForEach-Object { $_.Replace($h, '<H>') }\n"
        )
        result = self.run_functions(body, script=tools, extra="Write-InstallFailure")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "  open %USERPROFILE%\\AppData\\x.log",
                "  open %USERPROFILE%/x.log",
                "  open %USERPROFILE%",
                "  open %USERPROFILE%: denied",
                "  open <H>.000\\x",
                "  open <H>.-backup\\x",
                "  open <H>..backup\\x",
                "  open %USERPROFILE%. Done",
                "  open <H>a\\AppData",
            ],
        )

    def test_path_under_reads_the_root_and_its_children_but_not_a_sibling(self) -> None:
        root = self.dir / "Program Files"
        body = (
            f"'equal=' + (Test-PathUnder -Path '{root}' -Root '{root}')\n"
            f"'trailing=' + (Test-PathUnder -Path '{root}/' -Root '{root}\\')\n"
            f"'child=' + (Test-PathUnder -Path '{root / 'nodejs'}' -Root '{root}')\n"
            f"'case=' + (Test-PathUnder -Path '{str(root).upper()}/NODEJS' -Root '{root}')\n"
            f"'sibling=' + (Test-PathUnder -Path '{self.dir / 'Program FilesPortable'}' -Root '{root}')\n"
            f"'below-root=' + (Test-PathUnder -Path '{root}' -Root '{root}' -Below)\n"
            f"'below-child=' + (Test-PathUnder -Path '{root / 'nodejs'}' -Root '{root}' -Below)\n"
            "'empty-root=' + (Test-PathUnder -Path 'x' -Root '')\n"
        )
        result = self.run_functions(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.split(),
            [
                "equal=True",
                "trailing=True",
                "child=True",
                "case=True",
                "sibling=False",
                "below-root=False",
                "below-child=True",
                "empty-root=False",
            ],
        )

    def test_a_protected_root_matches_only_at_a_path_component(self) -> None:
        root = self.dir / "Program Files"
        body = (
            f"'root=' + (Test-ProtectedPath -Directory '{root}' -Roots @('{root}'))\n"
            f"'child=' + (Test-ProtectedPath -Directory '{root / 'nodejs'}' -Roots @('{root}'))\n"
            f"'sibling=' + (Test-ProtectedPath -Directory '{self.dir / 'Program FilesPortable' / 'npm'}' -Roots @('{root}'))\n"
        )
        result = self.run_functions(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["root=True", "child=True", "sibling=False"])

    def test_a_link_into_a_user_writable_directory_is_resolved_before_the_protected_rule(
        self,
    ) -> None:
        """A symlink stands in for the junction nvm-windows makes, since pwsh on Linux cannot create a junction.

        The Program Files rule itself is Windows-only, so this covers the resolution and the rule apart.
        """
        protected = self.dir / "Program Files"
        protected.mkdir()
        appdata = self.dir / "appdata" / "nvm"
        appdata.mkdir(parents=True)
        try:
            (protected / "nodejs").symlink_to(appdata, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"this host cannot create a directory symlink: {error}")
        body = (
            f"$link = '{protected / 'nodejs'}'\n"
            "$real = Resolve-FinalPath -Path $link\n"
            # Windows may spell the resolved target differently from the temp path Python made, such as in 8.3 form.
            # So the test asks only that it lands in the user-writable directory the link points at.
            "'resolved=' + (($real -replace '/', '\\').TrimEnd('\\') -like '*\\appdata\\nvm')\n"
            f"'link-protected=' + (Test-ProtectedPath -Directory $link -Roots @('{protected}'))\n"
            f"'target-protected=' + (Test-ProtectedPath -Directory $real -Roots @('{protected}'))\n"
        )
        result = self.run_functions(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.split(),
            ["resolved=True", "link-protected=True", "target-protected=False"],
        )


if __name__ == "__main__":
    unittest.main()
