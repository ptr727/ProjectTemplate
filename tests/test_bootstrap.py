#!/usr/bin/env python3
"""Tests for the host bootstraps: the loader invariant, and that the tooling covers what the spec requires.

Two properties, both of which fail silently rather than loudly if nobody checks them.

The loader invariant is what keeps `host-setup/bootstrap.sh` and `host-setup/bootstrap.ps1` outside
the reach of the `Hub-Hosted Tooling` rule rather than exempt from it. A loader obtains a tree and
hands control to one entry point inside it. The moment a loader reads a second path in that tree, it has
become a tool that reads hub content. The rule then applies to that loader in full. That boundary is a property
of each file, so it is asserted here rather than promised in prose.

The coverage assertion is the only connection between the floors in `spec/host-tools.json` and the
tooling that installs them. Nothing joins the two at runtime, deliberately: the gate measures a host
and the tooling changes one, and neither calls the other. Without a check at this level a tool could
be declared required and be one nothing here can install. A host would discover that tool as a gate
it cannot satisfy.

That assertion runs once per platform. The reason is that the two installers do not manage the same set and the
difference is a decision rather than an accident. `git-restore-mtime` serves a Linux deploy path and
the spec declares it not applicable on Windows.

Run as `python3 tests/test_bootstrap.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO, cast
from unittest import mock

import no_live_gh
import test_download_retry
from host_capability import bash_or_skip, requires_unprivileged_root
from pwsh_status import communicate_unless_crashed, failure_message, unless_crashed

ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP = ROOT / "host-setup" / "bootstrap.sh"
BOOTSTRAP_PS = ROOT / "host-setup" / "bootstrap.ps1"
MENU = ROOT / "host-setup" / "menu.sh"
LINUX = ROOT / "host-setup" / "linux"
WINDOWS = ROOT / "host-setup" / "windows"
HOST_TOOLS = ROOT / "spec" / "host-tools.json"

# The tools the linux tooling manages, read from the script rather than restated here, so the two cannot drift while both look correct.
TOOLS_DECLARATION = re.compile(r"^readonly TOOLS=\(([^)]*)\)", re.MULTILINE)

# The same, for the windows tooling, whose registry is a list of records rather than a flat array.
# The names are read out of the records themselves rather than from a second list beside them.
# That leaves one declaration to keep true rather than two that can agree wrongly.
PS_TOOLS_OPEN = re.compile(r"^\$TOOLS\s*=\s*@\(", re.MULTILINE)
PS_TOOLS_CLOSE = re.compile(r"^\)", re.MULTILINE)
PS_TOOL_NAME = re.compile(r"^\s*@\{\s*Name\s*=\s*'([^']+)'", re.MULTILINE)

# The managed tools each installer leaves out of its default selection, read the same way.
OPTIONAL_DECLARATION = re.compile(r"^readonly OPTIONAL_TOOLS=\(([^)]*)\)", re.MULTILINE)
PS_OPTIONAL_DECLARATION = re.compile(r"^\$OPTIONAL_TOOLS = @\(([^)]*)\)", re.MULTILINE)

# A spec tool whose name differs from the name the installer knows it by, and why.
ALIASES = {
    "linux": {"python3": "python"},
    "windows": {"python3": "python"},
}

# A platform a floored tool's remedy deliberately omits, and the reason, so an omission is a decision rather than a hole in the mapping.
REMEDY_NOT_APPLICABLE = {
    "git-restore-mtime": {
        "windows": "The tool serves a Linux deploy path, which its source states."
    },
}

# The remedy commands that hand back into the host-setup installers, read so the tool each names can be checked against what that installer manages.
LINUX_INSTALLER_REMEDY = re.compile(r"^host-setup/linux/install-tools\.sh --upgrade (\S+)$")
WINDOWS_INSTALLER_REMEDY = re.compile(r"^host-setup/windows/install-tools\.ps1 -Upgrade (\S+)$")

RUNS_LINUX_INSTALLER = unittest.skipUnless(
    sys.platform == "linux", "executes install-tools.sh, which only a Linux host can run"
)

# A spec tool an installer deliberately does not manage is recorded here with its reason.
# The record makes an omission a decision somebody made rather than one nobody noticed.
# Both sets are empty, which is itself the assertion.
# Docker installs the same way on a hypervisor and a workstation on both platforms now.
# The one case that differs, a WSL distribution, is handled inside install-tools.sh itself rather than by leaving docker unmanaged on Linux entirely.
# That handling skips the native install and points at Docker Desktop's own WSL integration.
NOT_MANAGED: dict[str, dict[str, str]] = {
    "linux": {},
    "windows": {},
}


def tree_references(path: Path) -> set[str]:
    """The `$TREE/...` references a loader makes, deduplicated.

    Every reference to the fetched tree goes through the variable holding its location, so the
    paths a loader names are countable rather than scattered.
    """
    text = path.read_text(encoding="utf-8")
    references: list[str] = re.findall(r'\$TREE(?:/[^"\'\s]*)?', text)
    return {reference for reference in references if "/" in reference}


class TestLoaderInvariant(unittest.TestCase):
    """`bootstrap.sh` and `bootstrap.ps1` each read exactly one path into the fetched tree.

    Both loaders write that one reference as a single interpolated, forward-slashed string
    (`$TREE/host-setup/<platform>/$tool` in each), rather than building it from parts.
    Writing it that way is what lets one pattern check either file unmodified.
    """

    def _assert_reads_one_path(self, path: Path, expected: str) -> None:
        self.assertEqual(
            {expected},
            tree_references(path),
            f"{path.name} reads more than its one entry point into the fetched tree",
        )
        # A payload or a table read from the tree is what makes a file a tool rather than a loader.
        text = path.read_text(encoding="utf-8")
        for forbidden in ("spec/", "registry/", "repo-config/", "catalog/"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(
                    f"$TREE/{forbidden}",
                    text,
                    f"{path.name} reads {forbidden} from the fetched tree, which makes it a tool",
                )

    def test_linux_loader_reads_one_path_into_the_tree(self) -> None:
        """`bootstrap.sh` references exactly one directory inside the tree it fetches."""
        self._assert_reads_one_path(BOOTSTRAP, "$TREE/host-setup/linux/$tool")

    def test_windows_loader_reads_one_path_into_the_tree(self) -> None:
        """`bootstrap.ps1` references exactly one directory inside the tree it fetches.

        `$Tool`, PascalCase, because that is the parameter name PowerShell convention wants, where
        bash's equivalent is the lowercase local `$tool`. The pattern this shares with the Linux
        check is the shape of the path, one interpolated `$TREE/host-setup/<platform>/<name>`
        string, not the exact casing.
        """
        self._assert_reads_one_path(BOOTSTRAP_PS, "$TREE/host-setup/windows/$Tool")

    def _assert_needs_no_python(self, path: Path) -> None:
        text = path.read_text(encoding="utf-8")
        for interpreter in ("python3 ", "python ", "uv run", "py -3"):
            with self.subTest(interpreter=interpreter):
                self.assertNotIn(
                    interpreter,
                    text,
                    f"{path.name} invokes {interpreter.strip()}, which a host being bootstrapped may not have",
                )

    def test_linux_loader_needs_no_python(self) -> None:
        """A host `bootstrap.sh` stands up must not be made to install an interpreter first."""
        self._assert_needs_no_python(BOOTSTRAP)

    def test_windows_loader_needs_no_python(self) -> None:
        """A host `bootstrap.ps1` stands up must not be made to install an interpreter first."""
        self._assert_needs_no_python(BOOTSTRAP_PS)


class TestSpecCoverage(unittest.TestCase):
    """Every tool `spec/host-tools.json` requires is one the platform installers can provide."""

    def test_the_tools_the_loaders_install_for_a_restore_are_managed_tools(self) -> None:
        """The names `--secrets` hands the installers exist there, which a stub installer cannot prove."""
        linux_calls: list[str] = re.findall(
            r"install-tools\.sh --install ([a-z0-9 ]+)$",
            BOOTSTRAP.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        linux = {name for found in linux_calls for name in found.split()}
        windows_calls: list[str] = re.findall(
            r"'-Install', ((?:'[a-z0-9]+'(?:, )?)+)",
            BOOTSTRAP_PS.read_text(encoding="utf-8"),
        )
        windows: set[str] = {
            name for found in windows_calls for name in re.findall(r"'([a-z0-9]+)'", found)
        }
        self.assertEqual(linux, {"op", "python"})
        self.assertEqual(windows, {"op", "python"})
        self.assertLessEqual(linux, self.declared_tools())
        self.assertLessEqual(windows, self.declared_windows_tools())

    def declared_tools(self) -> set[str]:
        """The tool names `install-tools.sh` manages."""
        text = (LINUX / "install-tools.sh").read_text(encoding="utf-8")
        match = TOOLS_DECLARATION.search(text)
        if match is None:
            self.fail("install-tools.sh declares no TOOLS array, so coverage cannot be checked")
        return {name.strip() for name in match.group(1).split() if name.strip()}

    def declared_windows_tools(self) -> set[str]:
        """The tool names `install-tools.ps1` manages."""
        text = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        opened = PS_TOOLS_OPEN.search(text)
        if opened is None:
            self.fail(
                "install-tools.ps1 declares no $TOOLS registry, so coverage cannot be checked"
            )

        # A missing close marker is a failure rather than a scan to end of file.
        # Reading on past the registry collects every later `Name = '...'` in the script.
        # A broken registry therefore answers with a larger tool set than it declares, and the coverage check below passes on it.
        closed = PS_TOOLS_CLOSE.search(text, opened.end())
        if closed is None:
            self.fail(
                "install-tools.ps1 opens a $TOOLS registry this cannot find the end of, so coverage cannot be checked"
            )

        body = text[opened.end() : closed.start()]
        names: set[str] = set(PS_TOOL_NAME.findall(body))
        if not names:
            self.fail(
                "install-tools.ps1 declares a $TOOLS registry with no Name fields this can read"
            )
        return names

    def spec_tools(self) -> list[dict[str, Any]]:
        """The tools the spec declares."""
        # A malformed or unreadable spec is a finding this reports beside the others, rather than a traceback that ends the run.
        # Such a traceback would also take the checks after it with it.
        try:
            tools: list[dict[str, Any]] = json.loads(HOST_TOOLS.read_text(encoding="utf-8"))[
                "tools"
            ]
            return tools
        except (OSError, ValueError, KeyError) as error:
            self.fail(f"{HOST_TOOLS.name} could not be read as a tool declaration: {error}")

    def _assert_coverage(self, platform: str, managed: set[str], installer: str) -> None:
        """A tool the spec requires is one the named installer can provide, or a recorded exception."""
        if not managed:
            return

        for tool in self.spec_tools():
            name = tool["name"]
            if not tool.get("required", False):
                continue
            if platform not in tool.get("platforms", (platform,)):
                continue

            # Every required tool is checked, including one whose declaration names no source for this platform.
            # A tool is in scope because the spec requires it, never because its declaration happens to describe where this platform gets it.
            # Reading a missing `source.linux` as "not a Linux tool" skipped docker, git and uv.
            # Those tools are half the required set and the whole of what NOT_MANAGED exists to record.
            expected = ALIASES[platform].get(name, name)
            with self.subTest(tool=name):
                if name in NOT_MANAGED[platform]:
                    self.assertNotIn(
                        expected,
                        managed,
                        f"{name} is recorded as not managed on {platform}, but {installer} manages it, so the record is stale",
                    )
                    continue

                self.assertIn(
                    expected,
                    managed,
                    f"the spec requires {name} on {platform} and {installer} does not manage it, "
                    f"so a host cannot satisfy the gate by running the tooling",
                )

    def test_every_required_linux_tool_is_installable(self) -> None:
        """A tool the spec requires on Linux is one the tooling can provide, or a recorded exception."""
        self._assert_coverage("linux", self.declared_tools(), "install-tools.sh")

    def test_every_required_windows_tool_is_installable(self) -> None:
        """A tool the spec requires on Windows is one the tooling can provide, or a recorded exception."""
        self._assert_coverage("windows", self.declared_windows_tools(), "install-tools.ps1")

    def test_ripgrep_uses_the_platform_package_managers(self) -> None:
        """Ripgrep uses apt on Linux and the upstream project's documented winget package."""
        linux = (LINUX / "install-tools.sh").read_text(encoding="utf-8")
        windows = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        self.assertIn("\nripgrep_install() { apt_install ripgrep; }\n", linux)
        self.assertRegex(
            windows,
            r"Name = 'ripgrep'; Package = 'BurntSushi\.ripgrep\.MSVC'; Probe = 'rg'",
        )

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_lists_a_repository_apt_package(self) -> None:
        """A repository package joins the managed set without becoming executable text."""
        declaration = {
            "tools": [
                {
                    "name": "virt-customize",
                    "install": {"linux": {"manager": "apt", "package": "libguestfs-tools"}},
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(json.dumps(declaration), encoding="utf-8")
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("virt-customize", result.stdout)
        self.assertIn("apt:libguestfs-tools (repository)", result.stdout)

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_rejects_a_repository_collision(self) -> None:
        """Repository metadata cannot replace a fleet tool's specialized installer."""
        declaration = {
            "tools": [
                {
                    "name": "node",
                    "install": {"linux": {"manager": "apt", "package": "nodejs"}},
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(json.dumps(declaration), encoding="utf-8")
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot replace it", result.stderr)

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_rejects_duplicate_repository_names(self) -> None:
        """Duplicate overlay names are ambiguous and fail before selection."""
        entry = {
            "name": "virt-customize",
            "install": {"linux": {"manager": "apt", "package": "libguestfs-tools"}},
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(
                json.dumps({"tools": [entry, entry]}), encoding="utf-8"
            )
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("more than once", result.stderr)

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_rejects_an_unnamed_repository_tool(self) -> None:
        """Malformed applicable metadata fails instead of disappearing from the catalog."""
        declaration = {
            "tools": [{"install": {"linux": {"manager": "apt", "package": "libguestfs-tools"}}}]
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(json.dumps(declaration), encoding="utf-8")
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read constrained Linux install metadata", result.stderr)

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_rejects_a_non_string_package(self) -> None:
        """JSON scalars do not become package identifiers through jq stringification."""
        declaration = {
            "tools": [
                {
                    "name": "virt-customize",
                    "install": {"linux": {"manager": "apt", "package": 7}},
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(json.dumps(declaration), encoding="utf-8")
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read constrained Linux install metadata", result.stderr)

    @RUNS_LINUX_INSTALLER
    def test_linux_installer_rejects_extra_install_metadata(self) -> None:
        """The runtime trust boundary matches the schema's closed package object."""
        declaration = {
            "tools": [
                {
                    "name": "virt-customize",
                    "install": {
                        "linux": {
                            "manager": "apt",
                            "package": "libguestfs-tools",
                            "command": "do something",
                        }
                    },
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "host-tools.json").write_text(json.dumps(declaration), encoding="utf-8")
            result = subprocess.run(
                [str(LINUX / "install-tools.sh"), "--list", "--repo", directory],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read constrained Linux install metadata", result.stderr)

    def test_sudo_timestamp_does_not_load_repository_tools(self) -> None:
        """The sudo-only action bypasses repository metadata before selection."""
        text = (LINUX / "install-tools.sh").read_text(encoding="utf-8")
        main = re.search(r"main\(\) \{(?P<body>.*?)^\}", text, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(main)
        body = main.group("body") if main else ""
        self.assertRegex(body, r'if \[\[ \$MODE != "sudo-timestamp" \]\]; then\s+load_repo_tools')

    def test_windows_installer_requires_a_repository_tools_array(self) -> None:
        """The Windows trust-boundary reader rejects an object-shaped tool catalog."""
        text = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        self.assertIn("$overlay.tools -isnot [System.Array]", text)

    def test_windows_installer_requires_string_package_metadata(self) -> None:
        """PowerShell cannot stringify JSON values before package-ID validation."""
        text = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        self.assertIn("$metadata.manager -isnot [string]", text)
        self.assertIn("$metadata.package -isnot [string]", text)
        self.assertIn("$metadataKeys.Count -ne 2", text)

    def test_windows_installer_supplies_the_python3_name(self) -> None:
        """Windows has no `python3` of its own, so the installer both reports the lie and supplies the name.

        Two halves, and neither is sufficient alone. Windows ships app-execution alias stubs that
        answer to `python` and `python3` and only offer to open the Microsoft Store. The stubs fail
        loudly, on stderr with exit 9009, so the harm is not a false pass but an occupied name. The
        alias directory is on `PATH` by default, so a stub answers wherever it sits ahead of the
        install directory. Turning the stubs off alone would leave `python3` simply absent on a host
        that does have Python. The installer therefore also puts a real one beside the interpreter
        it manages.
        The reparse-tag guard is what keeps the report from naming a real executable someone put
        in that directory.
        """
        text = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        self.assertIn("function Repair-PythonName", text)
        self.assertIn("function Test-AppExecutionAlias", text)
        self.assertIn("0x8000001b", text)
        self.assertIn("$PYTHON_ALIAS_NAMES = @('python.exe', 'python3.exe')", text)
        self.assertIn("Repair-PythonName -Installed", text)

    def test_windows_python3_shim_names_no_version(self) -> None:
        """The shim follows whatever line the managed package installs, so its code hardcodes none.

        The package ID in `$TOOLS` is the one place a Python version is written down. A literal
        anywhere in the repair path would silently keep targeting the old line the day that ID moves.
        That outcome is the failure mode this asserts against rather than merely documents.

        Comments are stripped before the match. The reason is that the invariant is about what the code
        resolves and not about what the prose may use as an example. The
        architecture-qualified tag rule is far clearer written as `3.13` beside `3.13-arm64` than
        described in the abstract. A version named there cannot make a lookup target the wrong line.
        """
        text = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        section = text.split("# --- Python ---", 1)
        self.assertEqual(len(section), 2, "install-tools.ps1 carries no Python section")
        body = section[1].split("# --- WSL ---", 1)[0]
        code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"Python3?\d\d|\d+\.\d+")
        self.assertIn("Get-PythonLine -Version $Installed", code)

    def test_every_declared_floor_carries_a_total_remedy_mapping(self) -> None:
        """Each floored tool names a runnable remedy on every platform, or carries a recorded exception.

        The gate prints the remedy under a below-floor failure. A missing platform key is therefore a
        failure that tells the operator to upgrade and not how.
        """
        for tool in self.spec_tools():
            name = tool["name"]
            if tool.get("minimum") is None:
                continue
            remedy = tool.get("remedy")
            with self.subTest(tool=name):
                if not isinstance(remedy, dict) or not remedy:
                    self.fail(
                        f"{name} declares a floor and no remedy, so its failure names no command"
                    )
                for platform in ("linux", "macos", "windows"):
                    if platform not in tool.get("platforms", (platform,)):
                        continue
                    if platform in REMEDY_NOT_APPLICABLE.get(name, {}):
                        self.assertNotIn(
                            platform,
                            remedy,
                            f"{name} is recorded as not applicable on {platform} and carries a remedy there, so the record is stale",
                        )
                        continue
                    command = remedy.get(platform)
                    self.assertTrue(
                        isinstance(command, str) and bool(command),
                        f"{name} declares a floor and no {platform} remedy, so a below-floor host there is told to upgrade and not how",
                    )

    def test_every_installer_remedy_names_a_managed_tool(self) -> None:
        """A remedy handing back into an installer names a tool it manages, floor or no floor.

        The check makes sure the command the remedy prints can actually run. An entry with no
        floor is read too, since it can still carry a remedy for a reader to run.
        """
        installer_cases = (
            ("linux", LINUX_INSTALLER_REMEDY, self.declared_tools(), "install-tools.sh"),
            (
                "windows",
                WINDOWS_INSTALLER_REMEDY,
                self.declared_windows_tools(),
                "install-tools.ps1",
            ),
        )
        for tool in self.spec_tools():
            remedy = tool.get("remedy")
            if not isinstance(remedy, dict):
                continue
            for platform, pattern, managed, installer in installer_cases:
                match = pattern.match(str(remedy.get(platform, "")))
                if match is None:
                    continue
                with self.subTest(tool=tool["name"], platform=platform):
                    self.assertIn(
                        match.group(1),
                        managed,
                        f"{tool['name']} remedy.{platform} names {match.group(1)}, which {installer} does not manage",
                    )

    def test_every_optional_tool_is_one_the_installer_manages(self) -> None:
        """An installer's optional list names only tools its own registry carries.

        A name there that the registry lacks filters nothing and reads as a decision nobody made.
        """
        linux = (LINUX / "install-tools.sh").read_text(encoding="utf-8")
        windows = (WINDOWS / "install-tools.ps1").read_text(encoding="utf-8")
        linux_match = OPTIONAL_DECLARATION.search(linux)
        windows_match = PS_OPTIONAL_DECLARATION.search(windows)
        if linux_match is None or windows_match is None:
            self.fail(
                "an installer declares no OPTIONAL_TOOLS list, so its default selection is unchecked"
            )
        linux_optional = set(linux_match.group(1).split())
        windows_optional: set[str] = set(re.findall(r"'([^']+)'", windows_match.group(1)))
        self.assertLessEqual(linux_optional, self.declared_tools())
        self.assertLessEqual(windows_optional, self.declared_windows_tools())
        self.assertIn("op", linux_optional)
        self.assertIn("op", windows_optional)


class TestScriptPresence(unittest.TestCase):
    """Every script a loader hands control to is present and, on Linux, executable."""

    def indexed_modes(self) -> dict[str, str]:
        """The file modes git records, keyed by repo-relative path.

        Git's mode is read rather than the filesystem's, because the filesystem does not carry one
        on every platform this runs on. NTFS has no exec bit, so `st_mode` reports every file as
        non-executable and the assertion below fails on Windows against a tree that is correct.
        What the loader actually depends on is the mode a Linux checkout gets, and that is the one
        git stores.
        """
        try:
            listing = subprocess.run(
                ["git", "ls-files", "-s", "--", "host-setup"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="surrogateescape",
                check=True,
                cwd=ROOT,
            ).stdout
        except (OSError, subprocess.CalledProcessError) as error:
            self.fail(
                f"git could not report the recorded file modes, so executability is unchecked: {error}"
            )

        modes: dict[str, str] = {}
        for line in listing.splitlines():
            # Each row is "<mode> <object> <stage>\t<path>", so the tab is what separates the fields from the path.
            fields, _, path = line.partition("\t")
            if path:
                modes[path] = fields.split()[0]
        return modes

    def test_every_managed_tool_is_executable(self) -> None:
        """Each script the loader hands control to is present and executable."""
        modes = self.indexed_modes()
        for name in (
            "install-skills.sh",
            "install-safety-kit.sh",
            "install-global-rules.sh",
            "restore-secrets.sh",
            "install-tools.sh",
            "upgrade-host.sh",
            "setup-github.sh",
        ):
            path = LINUX / name
            with self.subTest(script=name):
                self.assertTrue(path.is_file(), f"{name} is missing from host-setup/linux")
                if path.is_file():
                    mode = modes.get(f"host-setup/linux/{name}", "")
                    self.assertEqual(
                        "100755",
                        mode,
                        f"{name} is recorded as {mode or 'untracked'} rather than 100755, "
                        f"so a fresh checkout cannot run it",
                    )

    def test_every_windows_script_is_present(self) -> None:
        """Each Windows script is present, and none opens with a shebang.

        The exec bit is the Linux form of "this will run". On Windows the equivalent property
        is the absence of a shebang. The check `scripts/repo_gate.py --check eol-coverage` requires
        git to resolve any tracked file opening `#!` to `eol=lf` via a `.gitattributes` pin. These
        files carry no pin of their own. A shebang added later would fail that gate from a file
        nobody would think to look at.
        """
        scripts = (
            "install-skills.ps1",
            "install-safety-kit.ps1",
            "install-global-rules.ps1",
            "restore-secrets.ps1",
            "install-tools.ps1",
            "upgrade-host.ps1",
            "setup-github.ps1",
            "setup-wsl.ps1",
        )
        for name in scripts + ("README.md",):
            with self.subTest(file=name):
                self.assertTrue(
                    (WINDOWS / name).is_file(), f"{name} is missing from host-setup/windows"
                )

        for name in scripts:
            path = WINDOWS / name
            if path.is_file():
                with self.subTest(script=name):
                    self.assertFalse(
                        path.read_bytes().startswith(b"#!"),
                        f"{name} opens with a shebang, which the eol-coverage gate then requires "
                        f"a `.gitattributes` pin for",
                    )

    def test_bootstrap_ps1_is_present_and_unmarked(self) -> None:
        """`bootstrap.ps1` is present, and does not open with a shebang.

        Kept apart from `test_every_windows_script_is_present` rather than folded into it. The reason
        is that `bootstrap.ps1` deliberately sits beside `bootstrap.sh` at `host-setup/`, not inside
        `host-setup/windows/` with the scripts that test covers. Same reasoning as that test:
        the `eol-coverage` gate requires a `.gitattributes` pin for any tracked file opening `#!`,
        and this file carries none of its own.
        """
        self.assertTrue(BOOTSTRAP_PS.is_file(), "bootstrap.ps1 is missing from host-setup")
        if BOOTSTRAP_PS.is_file():
            self.assertFalse(
                BOOTSTRAP_PS.read_bytes().startswith(b"#!"),
                "bootstrap.ps1 opens with a shebang, which the eol-coverage gate then requires a "
                "`.gitattributes` pin for",
            )

    def test_bootstrap_ps1_names_the_system32_tar(self) -> None:
        """`bootstrap.ps1` reaches tar only through `Get-TarPath`, which names the System32 copy.

        A pwsh launched from Git Bash finds MSYS tar first on `PATH`. That tar reads the drive
        prefix of a Windows archive path as a remote host. A bare `tar` therefore makes the
        extraction depend on the shell the loader was started from. A path to any other tar, Git's own
        included, reaches the same MSYS tar without `PATH`. The check is an allow-list over every
        code line that names tar, so it holds whatever form the invocation on such a line takes.
        A `tar.gz` is not tar named only as an archive extension (`name.tar.gz`) or as a URL path
        segment (`/tar.gz/`). Neither of those can name an executable.
        """
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        definition = "function Get-TarPath { Join-Path $env:SystemRoot 'System32\\tar.exe' }"
        self.assertIn(definition, text.splitlines())
        names_tar = re.compile(
            r"(?<=\.)tar\b(?!\.gz(?![\w.]))|(?<!\.)\btar\b(?!\.gz/)", re.IGNORECASE
        )
        message = re.compile(r"^die '[^']*'$")
        strays = [
            line.strip()
            for line in text.splitlines()
            if not line.lstrip().startswith("#")
            and names_tar.search(line)
            and line.strip() not in (definition, "")
            and not message.match(line.strip())
        ]
        self.assertEqual(strays, [], "bootstrap.ps1 names a tar other than through Get-TarPath")


def bootstrap_functions() -> str:
    """`bootstrap.sh` without its closing `main "$@"`, so a test can source its functions alone."""
    lines = BOOTSTRAP.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if lines[-1] != 'main "$@"':
        raise AssertionError(f"bootstrap.sh no longer ends with its main call: {lines[-1]!r}")
    return "\n".join(lines[:-1]) + "\n"


REGISTRATION_RECORDER = """\
import os
from pathlib import Path

Path(os.environ["REGISTERED_RECORD"]).write_text(str(Path(__file__).resolve().parent.parent), encoding="utf-8")
"""


def installer_tree(root: Path, platform: str, wrapper: str) -> Path:
    """A tree holding the real skills wrapper for `platform`, its installer replaced by one recording the ROOT it would register."""
    target = root / "host-setup" / platform / wrapper
    target.parent.mkdir(parents=True)
    shutil.copy2(ROOT / "host-setup" / platform / wrapper, target)
    recorder = root / "scripts" / "skills_install.py"
    recorder.parent.mkdir()
    recorder.write_text(REGISTRATION_RECORDER, encoding="utf-8")
    return root


class TestDirectoryLockOrder(unittest.TestCase):
    """A run refused the directory lock stops before anything that removes a tree.

    Each loader's cleanup removes trees by their fixed names. So a refused run that reached that cleanup would
    delete the trees of the very run holding the lock.
    """

    def test_the_linux_loader_locks_before_setting_its_exit_trap(self) -> None:
        text = BOOTSTRAP.read_text(encoding="utf-8")
        main = text[text.index("\nmain() {") :]
        self.assertLess(main.index("\n    lock_dir\n"), main.index("trap cleanup EXIT"))

    def test_the_windows_loader_locks_before_the_try_its_cleanup_runs_from(self) -> None:
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        main = text[text.index("\nfunction main {") :]
        self.assertLess(main.index("\n    Lock-Directory\n"), main.index("\n    try {\n"))


@unittest.skipUnless(sys.platform == "linux", "drives the Linux loader's own functions")
class TestAgentSetupPath(unittest.TestCase):
    """An agent install puts the directory the claude installer writes to on the PATH the skills step reads.

    The skills installer registers the Claude Code marketplace only where claude answers on PATH.
    A login PATH carries ~/.local/bin only where it existed at login.
    """

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.functions = self.dir / "functions.sh"
        self.functions.write_text(bootstrap_functions(), encoding="utf-8")
        self.home = self.dir / "home"
        self.home.mkdir()

    def skills_path(self, call: str, path: str = "/usr/bin:/bin") -> list[str]:
        """The PATH the skills step runs with after `call`, where the agent install creates ~/.local/bin."""
        script = f"""source "{self.functions}"
HOME="{self.home}"
PATH="{path}"
agents_user() {{ return 0; }}
install_skills() {{ run_tool install-skills.sh; }}
run_tool() {{
    [[ "$1 ${{2:-}}" != "install-agents.sh --install" ]] || /bin/mkdir -p "$HOME/.local/bin"
    [[ $1 != install-skills.sh ]] || printf '%s\\n' "$PATH"
}}
{call}
"""
        result = subprocess.run(
            [bash_or_skip(), "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().split(":")

    def test_an_agent_install_appends_the_directory_it_created(self) -> None:
        local_bin = str(self.home / ".local" / "bin")
        self.assertEqual(
            self.skills_path("agent_setup claude herdr cswap"), ["/usr/bin", "/bin", local_bin]
        )

    def test_a_directory_already_on_the_path_is_not_added_again(self) -> None:
        local_bin = str(self.home / ".local" / "bin")
        path = f"{local_bin}:/usr/bin:/bin"
        self.assertEqual(
            self.skills_path("agent_setup claude", path=path), [local_bin, "/usr/bin", "/bin"]
        )

    def test_an_upgrade_alone_leaves_the_path_as_it_was(self) -> None:
        (self.home / ".local" / "bin").mkdir(parents=True)
        self.assertEqual(self.skills_path("agent_setup"), ["/usr/bin", "/bin"])


def hold_flock(path: Path) -> TextIO:
    """Holds `path` the way `bootstrap.sh` does, through the flock(2) its flock command takes."""
    import fcntl

    handle = path.open("a", encoding="utf-8")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return handle


@unittest.skipUnless(sys.platform == "linux", "drives the Linux loader's own functions")
class TestKeptTreeHandling(unittest.TestCase):
    """The Linux loader's removal and swap of the trees it owns, driven through its own functions."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.functions = self.dir / "functions.sh"
        self.functions.write_text(bootstrap_functions(), encoding="utf-8")
        self.addCleanup(self._unlock_all)

    def _unlock_all(self) -> None:
        for path in self.dir.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o755)

    def run_loader(self, body: str) -> subprocess.CompletedProcess[str]:
        script = f'source "{self.functions}"\nDIR="{self.dir}"\nMODE=skills\n{body}\n'
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def owned_tree(self, name: str, content: str) -> Path:
        tree = self.dir / name
        tree.mkdir()
        (tree / ".bootstrap-owned").touch()
        (tree / "content").write_text(content, encoding="utf-8")
        return tree

    def locked_entry(self, tree: Path) -> None:
        """An entry `rm` cannot remove, standing in for a removal that stops part way."""
        if os.geteuid() == 0:
            self.skipTest("root removes a read-only directory's entries regardless of its mode")
        locked = tree / "locked"
        locked.mkdir()
        (locked / "file").touch()
        locked.chmod(0o555)

    def test_a_removal_that_stops_part_way_keeps_the_ownership_marker(self) -> None:
        """A leftover without its marker is refused by every later swap, with a remedy that is wrong."""
        tree = self.owned_tree("skills-tree.new", "new")
        self.locked_entry(tree)
        result = self.run_loader(f'remove_tree "{tree}"')
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse((tree / "content").exists(), result.stderr)
        self.assertTrue((tree / ".bootstrap-owned").exists(), result.stderr)

    def test_a_dangling_symlink_is_refused_with_the_loaders_own_message(self) -> None:
        (self.dir / "skills-tree.new").symlink_to(self.dir / "nowhere")
        result = self.run_loader('remove_owned "$(staging_path)"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this loader did not create it", result.stderr)

    def test_an_old_tree_beside_an_empty_name_does_not_stop_the_new_one_landing(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.locked_entry(self.owned_tree("skills-tree.old", "old"))
        result = self.run_loader("swap_in")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "new")

    def test_a_leftover_old_tree_that_will_not_go_stops_the_swap_naming_its_path(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        self.locked_entry(self.owned_tree("skills-tree.old", "old"))
        result = self.run_loader("swap_in")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            f"Could not remove the previous tree at {self.dir / 'skills-tree.old'}", result.stderr
        )
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "live")

    def test_a_failed_swap_never_moves_a_foreign_old_tree_into_place(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        foreign = self.dir / "skills-tree.old"
        foreign.mkdir()
        result = self.run_loader(
            'mv() { [[ $1 == *.new ]] && return 1; command mv "$@"; }\nswap_in'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(foreign.is_dir())
        self.assertFalse((self.dir / "skills-tree").exists())

    def test_cleanup_restores_the_old_tree_even_where_the_staging_tree_will_not_go(self) -> None:
        self.locked_entry(self.owned_tree("skills-tree.new", "new"))
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "old")

    def test_cleanup_from_a_successful_runs_exit_trap_warns_where_a_leftover_old_tree_will_not_go(
        self,
    ) -> None:
        self.owned_tree("skills-tree", "live")
        self.locked_entry(self.owned_tree("skills-tree.old", "old"))
        result = self.run_loader("trap cleanup EXIT\nexit 0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not remove the previous tree", result.stderr)

    def test_a_transient_tree_that_will_not_go_does_not_fail_a_successful_run(self) -> None:
        self.locked_entry(self.owned_tree("tree", "fetched"))
        result = self.run_loader("MODE=report\ntrap cleanup EXIT\nexit 0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not remove the fetched tree", result.stderr)

    def test_cleanup_keeps_the_old_tree_where_the_name_holds_something_not_ours(self) -> None:
        (self.dir / "skills-tree").symlink_to(self.dir / "elsewhere")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.dir / "skills-tree.old" / "content").read_text(encoding="utf-8"), "old"
        )

    def test_cleanup_puts_the_old_tree_back_where_a_swap_left_the_name_empty(self) -> None:
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "old")

    def test_a_swap_that_cannot_land_the_new_tree_puts_the_live_one_back(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        result = self.run_loader(
            'mv() { [[ $1 == *.new ]] && return 1; command mv "$@"; }\nswap_in'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not move the extracted tree into place", result.stderr)
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "live")
        self.assertFalse((self.dir / "skills-tree.old").exists())

    def test_a_swap_that_cannot_put_the_live_tree_back_names_where_it_is(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        result = self.run_loader(
            'mv() { [[ $1 == *.new || $1 == *.old ]] && return 1; command mv "$@"; }\nswap_in'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            f"could not put the previous tree back from {self.dir / 'skills-tree.old'}",
            result.stderr,
        )
        self.assertEqual(
            (self.dir / "skills-tree.old" / "content").read_text(encoding="utf-8"), "live"
        )

    def test_a_run_is_refused_while_another_holds_the_directory_lock(self) -> None:
        handle = hold_flock(self.dir / "skills-tree.lock")
        self.addCleanup(handle.close)
        result = self.run_loader("lock_dir")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another bootstrap run is using", result.stderr)

    def test_the_directory_lock_is_free_once_the_run_holding_it_ends(self) -> None:
        for _ in range(2):
            result = self.run_loader("lock_dir")
            self.assertEqual(result.returncode, 0, result.stderr)
        hold_flock(self.dir / "skills-tree.lock").close()

    def test_a_tool_the_loader_runs_does_not_inherit_the_lock(self) -> None:
        """A daemon a tool starts would otherwise hold the lock, and refuse every later run, long after this one."""
        tool = self.dir / "tree" / "host-setup" / "linux" / "probe.sh"
        tool.parent.mkdir(parents=True)
        tool.write_text(
            "#!/usr/bin/env bash\nif [[ -e /proc/self/fd/$1 ]]; then echo inherited; else echo closed; fi\n",
            encoding="utf-8",
        )
        tool.chmod(0o755)
        result = self.run_loader(
            f'lock_dir\nTREE="{self.dir / "tree"}"\nrun_tool probe.sh "$LOCK_FD"'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "closed")

    def test_an_empty_directory_at_a_managed_name_is_removed_rather_than_refused(self) -> None:
        """What a removal leaves where only the directory itself would not go, its marker already gone."""
        (self.dir / "skills-tree.new").mkdir()
        result = self.run_loader('remove_owned "$(staging_path)"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.dir / "skills-tree.new").exists())

    def test_an_empty_directory_at_the_trees_name_is_replaced_by_the_new_tree(self) -> None:
        (self.dir / "skills-tree").mkdir()
        self.owned_tree("skills-tree.new", "new")
        result = self.run_loader("swap_in")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "skills-tree" / "content").read_text(encoding="utf-8"), "new")
        self.assertFalse((self.dir / "skills-tree.old").exists())

    def test_a_directory_that_cannot_be_listed_is_not_taken_for_an_empty_one(self) -> None:
        """Its contents are unknown, so it is refused as somebody else's rather than moved aside as ours."""
        if os.geteuid() == 0:
            self.skipTest("root lists a directory regardless of its mode")
        foreign = self.dir / "skills-tree"
        foreign.mkdir()
        (foreign / "theirs").write_text("theirs", encoding="utf-8")
        foreign.chmod(0o000)
        self.owned_tree("skills-tree.new", "new")
        result = self.run_loader("swap_in")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this loader did not create it", result.stderr)
        self.assertFalse((self.dir / "skills-tree.old").exists())

    def test_an_unmarked_directory_holding_anything_is_still_refused(self) -> None:
        foreign = self.dir / "skills-tree.new"
        foreign.mkdir()
        (foreign / "theirs").write_text("theirs", encoding="utf-8")
        result = self.run_loader('remove_owned "$(staging_path)"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this loader did not create it", result.stderr)
        self.assertTrue((foreign / "theirs").exists())

    def test_the_directory_the_skills_installer_registers_outlives_the_run(self) -> None:
        """The marketplace loads the directory the installer ran from, so that has to be the tree the run keeps."""
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        top = installer_tree(work / "ProjectTemplate-0123456", "linux", "install-skills.sh")
        archive = work / "archive.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(top, arcname=top.name)
        record = work / "registered"
        result = self.run_loader(
            f'export REGISTERED_RECORD="{record}"\n'
            f'fetch() {{ cp "{archive}" "$2"; }}\n'
            "RESOLVED=0123456789abcdef0123456789abcdef01234567\n"
            "lock_dir\ntrap cleanup EXIT\ndownload_tree\ninstall_skills"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        registered = Path(record.read_text(encoding="utf-8"))
        self.assertEqual(registered, (self.dir / "skills-tree").resolve())
        self.assertTrue((registered / "scripts" / "skills_install.py").is_file())
        self.assertFalse((self.dir / "skills-tree.new").exists())
        self.assertFalse((self.dir / "skills-tree.old").exists())


POWERSHELL_TREE_HARNESS = r"""
param([string]$Loader, [string]$Dir, [string]$BodyFile)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Loader, [ref]$tokens, [ref]$errors)
$wanted = @(
    'log', 'info', 'step', 'warn', 'die',
    'Test-KeepsTree', 'Get-TreeName', 'Get-TreePath', 'Get-StagingPath', 'Get-RetiredPath', 'Get-ArchivePath',
    'Get-LockPath', 'Lock-Directory', 'Test-Ownership', 'Remove-Owned', 'Get-Tree', 'Remove-Tree', 'Move-Tree', 'Invoke-SwapIn', 'Invoke-Cleanup',
    'Resolve-Directory', 'Invoke-Tool', 'Invoke-SkillsInstall', 'Invoke-WithRetry', 'Resolve-Ref',
    'Show-Report', 'Test-Elevated', 'Test-AgentsUser', 'Invoke-Upgrade', 'Invoke-AgentsInstall', 'Unlock-Directory', 'main',
    'Invoke-AgentSetup', 'Invoke-AgentStatus', 'Resolve-Mode', 'Save-SourceCommitEnv', 'Restore-SourceCommitEnv',
    'Invoke-SecretRestore', 'Invoke-StandUp', 'Invoke-Mode'
)
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:DIR = $Dir
$script:MODE = 'skills'
$script:DRY_RUN = $false
$script:ASSUME_YES = $false
$script:KEEP = $false
$script:FROM_TREE = ''
$script:SECRETS_GIVEN = $false
$script:SECRET_NAMES = @()
$script:PWSH_PATH = (Get-Process -Id $PID).Path
$script:REPO = 'ptr727/ProjectTemplate'
$script:REF = 'main'
$script:RESOLVED = ''
$script:RETRY_SPENT = 0
$script:TREE = ''
$script:LOCK = $null
$script:HELD = [Collections.Generic.List[object]]::new()
function Get-Named { param([string]$Name) Join-Path $script:DIR $Name }
# Holds an entry the way a process using the tree does: an open handle on Windows, where that alone stops a rename and a delete, and a read-only directory elsewhere, where only the delete stops.
function Lock-Entry {
    param([string]$Name)
    $locked = Join-Path (Get-Named $Name) 'locked'
    New-Item -ItemType Directory -Path $locked -Force | Out-Null
    New-Item -ItemType File -Path (Join-Path $locked 'file') -Force | Out-Null
    if ($IsWindows) {
        $script:HELD.Add([IO.File]::Open((Join-Path $locked 'file'), 'Open', 'Read', 'None'))
    } else {
        & chmod 555 $locked
    }
}
# Holds one file directly in a tree open, which only Windows can do without also locking the tree's own entries, the marker among them.
function Hold-File {
    param([string]$Name, [string]$File)
    $path = Join-Path (Get-Named $Name) $File
    New-Item -ItemType File -Path $path -Force | Out-Null
    $script:HELD.Add([IO.File]::Open($path, 'Open', 'Read', 'None'))
}
# A link at a tree's name, a junction on Windows since a symbolic link there needs a privilege a test host may not hold.
function New-Link {
    param([string]$Name, [string]$Target)
    $type = if ($IsWindows) { 'Junction' } else { 'SymbolicLink' }
    New-Item -ItemType $type -Path (Get-Named $Name) -Target (Get-Named $Target) | Out-Null
}
# Fails the move of any tree whose name ends in one of $Suffixes, and moves every other one as the loader does.
function Set-MoveFailure {
    param([string[]]$Suffixes)
    $script:FAIL_MOVE = $Suffixes
    function script:Move-Tree {
        param([string]$Path, [string]$Destination)
        foreach ($suffix in $script:FAIL_MOVE) { if ($Path.EndsWith($suffix)) { throw "refused to move $Path" } }
        [IO.Directory]::Move($Path, $Destination)
    }
}
. ([scriptblock]::Create((Get-Content -Raw -LiteralPath $BodyFile)))
"""


def powershell_harness_command(work: Path, directory: Path, body: str) -> list[str]:
    """The pwsh command running `body` in the harness, its files written under `work` and `directory` passed as the loader's -Dir."""
    harness = work / "harness.ps1"
    harness.write_text(POWERSHELL_TREE_HARNESS, encoding="utf-8")
    body_file = work / "body.ps1"
    body_file.write_text(body, encoding="utf-8")
    return [
        "pwsh",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(harness),
        "-Loader",
        str(BOOTSTRAP_PS),
        "-Dir",
        str(directory),
        "-BodyFile",
        str(body_file),
    ]


RETRY_SCRIPTS = (
    BOOTSTRAP_PS,
    WINDOWS / "install-agents.ps1",
    WINDOWS / "setup-github.ps1",
)
RETRY_BODY = r"""
$waits = [Collections.Generic.List[int]]::new()
$record = { param($Seconds) $waits.Add($Seconds) }
$url = $env:RETRY_URL
$out = $env:RETRY_OUT
$thrown = ''
$status = 0
$value = ''
try {
    switch ($env:RETRY_CASE) {
        'file' { Invoke-WithRetry -Wait $record -OutFile $out -Request { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $out -TimeoutSec 2 } }
        'keys' { $value = @((Invoke-WithRetry -Wait $record -Request { Invoke-RestMethod -Uri $url -TimeoutSec 10 }) | ForEach-Object { $_.key }) -join ',' }
        'spent' { $null = Invoke-WithRetry -Wait $record -Budget 0 -Request { Invoke-RestMethod -Uri $url -TimeoutSec 10 } }
        'slept' { $value = Invoke-WithRetry -Request { Invoke-RestMethod -Uri $url -TimeoutSec 10 } }
        default { $value = Invoke-WithRetry -Wait $record -Request { Invoke-RestMethod -Uri $url -TimeoutSec 2 } }
    }
} catch {
    $thrown = $_.Exception.GetType().Name
    $property = $_.Exception.PSObject.Properties['Response']
    if ($property -and $property.Value) { $status = [int]$property.Value.StatusCode }
}
ConvertTo-Json -Compress @{ waits = @($waits); thrown = $thrown; status = $status; value = "$value" }
"""


HALFWAY_SECONDS = 40


class RetryHandler(test_download_retry.Handler):
    """Adds the replies these cases need to the download tests' server."""

    def do_GET(self) -> None:
        name = self.path.rsplit("/", 1)[-1]
        first = not self.seen[self.path]
        if name == "keys":
            self.reply(200, b'[{"key": "a"}, {"key": "b"}]', {"Content-Type": "application/json"})
        elif name == "dated":
            self.reply(503, b"", {"Retry-After": "Fri, 01 Jan 2100 00:00:00 GMT"})
        elif name == "once" and first:
            self.reply(503, b"", {})
        elif name == "limited" and first:
            self.reply(429, b"", {"Retry-After": "7"})
        elif name == "stall" and first:
            self.seen[self.path] += 1
            time.sleep(4)
        elif name == "halfway" and first:
            self.seen[self.path] += 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(test_download_retry.BODY)))
            self.end_headers()
            self.wfile.write(test_download_retry.BODY[:6])
            self.wfile.flush()
            time.sleep(HALFWAY_SECONDS)
        elif name == "trickle":
            self.seen[self.path] += 1
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            for byte in b"abcd":
                time.sleep(1)
                self.wfile.write(bytes([byte]))
        else:
            super().do_GET()

    def reply(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.seen[self.path] += 1
        self.send_response(status)
        for header, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(header, value)
        self.end_headers()
        self.wfile.write(body)


class TestPowerShellDownloadRetryCopies(unittest.TestCase):
    """Each script that downloads is fetched or run alone, so each carries its own copy of the retry function."""

    def test_the_copies_are_identical(self) -> None:
        copies = {}
        for script in RETRY_SCRIPTS:
            text = script.read_text(encoding="utf-8")
            found = re.search(
                r"(?:^#[^\n]*\n)+function Invoke-WithRetry \{\n.*?^\}$",
                text,
                re.MULTILINE | re.DOTALL,
            )
            assert found, f"{script.name} carries no Invoke-WithRetry"
            copies[script.name] = found.group(0)
        self.assertEqual(len(set(copies.values())), 1, sorted(copies))

    def test_every_download_goes_through_it(self) -> None:
        calls = 0
        for script in sorted((ROOT / "host-setup").rglob("*.ps1")):
            for line in script.read_text(encoding="utf-8").splitlines():
                code = line.strip()
                # A line printing a command for the reader downloads nothing.
                if code.startswith(("#", 'info "')):
                    continue
                if re.search(r"Invoke-(WebRequest|RestMethod)\b(?!')", code):
                    calls += 1
                    self.assertIn("Invoke-WithRetry", code, f"{script.name}: {code}")
        self.assertEqual(calls, 6)


# Runs the installer download with its time limit cut to a tenth, and its request sent to the local server.
INSTALLER_BODY = r"""
$script:DRY_RUN = $false
$script:TMP_DIR = $env:RETRY_OUT
function warn { param([string]$Message) Write-Host "warned: $Message" }
function Invoke-Step { param([string]$Command, [string[]]$Arguments) return 0 }
function Invoke-WebRequest {
    param([switch]$UseBasicParsing, [string]$Uri, [string]$OutFile, [int]$TimeoutSec)
    Microsoft.PowerShell.Utility\Invoke-WebRequest -UseBasicParsing -Uri $env:RETRY_URL -OutFile $OutFile -TimeoutSec ($TimeoutSec / 10)
}
"status=$(Invoke-Installer -Url 'https://installer.invalid/install.ps1')"
"""


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the retry function")
class TestPowerShellDownloadRetry(test_download_retry.ServerCase):
    """The retry function itself, against a real loopback server."""

    def setUp(self) -> None:
        with mock.patch.object(test_download_retry, "Handler", RetryHandler):
            super().setUp()

    def run_case(self, url: str, case: str = "text", out: str = "") -> dict[str, object]:
        env = {"RETRY_URL": url, "RETRY_CASE": case, "RETRY_OUT": out, "NO_PROXY": "127.0.0.1"}
        output = run_powershell_functions(
            self.dir, BOOTSTRAP_PS, ["Invoke-WithRetry"], RETRY_BODY, env, timeout=120
        )
        return cast(dict[str, object], json.loads(output.splitlines()[-1]))

    def check(
        self,
        name: str,
        case: str = "text",
        *,
        requests: int,
        waits: list[int],
        status: int = 0,
        failed: bool = False,
        value: str | None = None,
    ) -> None:
        seen = self.run_case(f"{self.base}/{name}", case)
        self.assertEqual(seen["waits"], waits, seen)
        self.assertEqual(self.requests(name), requests, seen)
        self.assertEqual(bool(seen["thrown"]), failed, seen)
        self.assertEqual(seen["status"], status, seen)
        if value is not None:
            self.assertEqual(seen["value"], value, seen)

    def assert_given_up_on(self, url: str) -> None:
        seen = self.run_case(url)
        self.assertEqual(seen["waits"], [1, 2, 4, 8, 16, 32], seen)
        self.assertTrue(seen["thrown"], seen)

    def listener(self, context: ssl.SSLContext | None = None) -> tuple[str, list[int]]:
        """An https URL whose server cuts each handshake, or with a context completes it, and counts them."""
        server = socket.create_server(("127.0.0.1", 0))
        accepted: list[int] = []

        def serve() -> None:
            while True:
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                accepted.append(1)
                with connection, contextlib.suppress(OSError):
                    if context:
                        context.wrap_socket(connection, server_side=True).close()

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(server.close)
        return f"https://127.0.0.1:{server.getsockname()[1]}/", accepted

    def test_a_503_then_200_succeeds_on_the_second_request(self) -> None:
        self.check("once", requests=2, waits=[1], value=test_download_retry.BODY.decode())

    def test_the_default_wait_sleeps_and_retries(self) -> None:
        self.check("once", "slept", requests=2, waits=[])

    def test_a_404_fails_at_once(self) -> None:
        self.check("missing", requests=1, waits=[], status=404, failed=True)

    def test_a_server_that_never_recovers_is_given_up_on(self) -> None:
        self.check("down", requests=7, waits=[1, 2, 4, 8, 16, 32], status=503, failed=True)

    def test_a_spent_budget_gets_one_try(self) -> None:
        self.check("down", "spent", requests=1, waits=[], status=503, failed=True)

    def test_a_retry_after_inside_the_budget_is_waited_out(self) -> None:
        self.check("limited", requests=2, waits=[7])

    def test_a_retry_after_past_the_budget_ends_the_retries(self) -> None:
        for name in ("later", "dated"):
            with self.subTest(name=name):
                self.check(name, requests=1, waits=[], status=503, failed=True)

    def test_a_request_that_times_out_is_tried_again(self) -> None:
        self.check("stall", requests=2, waits=[1])

    def test_a_body_that_stops_part_way_is_cut_off_and_tried_again(self) -> None:
        body = test_download_retry.BODY
        for name, case in (("text", "text"), ("file", "file")):
            with self.subTest(request=name):
                out = self.dir / name
                started = time.monotonic()
                seen = self.run_case(f"{self.base}/{name}/halfway", case, str(out))
                self.assertLess(time.monotonic() - started, HALFWAY_SECONDS, seen)
                self.assertEqual(self.seen[f"/{name}/halfway"], 2, seen)
                self.assertEqual((seen["waits"], seen["thrown"]), ([1], ""), seen)
                got = out.read_bytes() if case == "file" else str(seen["value"]).encode()
                self.assertEqual(got, body, seen)

    def test_the_installer_download_gets_a_second_try_and_waits_out_a_slow_body(self) -> None:
        for name, requests, expected in (
            ("stall", 2, test_download_retry.BODY),
            ("trickle", 1, b"abcd"),
        ):
            with self.subTest(name=name):
                out = self.dir / name
                out.mkdir()
                env = {
                    "RETRY_URL": f"{self.base}/{name}",
                    "RETRY_OUT": str(out),
                    "NO_PROXY": "127.0.0.1",
                }
                output = run_powershell_functions(
                    self.dir,
                    WINDOWS / "install-agents.ps1",
                    ["Invoke-WithRetry", "Invoke-Installer"],
                    INSTALLER_BODY,
                    env,
                )
                self.assertEqual(output.splitlines()[-1], "status=0", output)
                self.assertEqual(self.requests(name), requests, output)
                self.assertEqual((out / "installer.invalid.installer.ps1").read_bytes(), expected)

    def test_a_list_of_keys_comes_through_as_a_list(self) -> None:
        self.check("keys", "keys", requests=1, waits=[], value="a,b")

    def test_a_cut_download_is_tried_again_and_leaves_no_part_of_a_file(self) -> None:
        for name, requests, expected in (("short", 2, test_download_retry.BODY), ("cut", 7, None)):
            with self.subTest(name=name):
                out = self.dir / name
                seen = self.run_case(f"{self.base}/{name}", "file", str(out))
                self.assertEqual(self.requests(name), requests, seen)
                self.assertEqual(out.read_bytes() if out.exists() else None, expected, seen)

    def test_a_file_that_cannot_be_written_fails_at_once(self) -> None:
        seen = self.run_case(f"{self.base}/whole", "file", str(self.dir / "absent" / "out"))
        self.assertEqual(self.requests("whole"), 1, seen)
        self.assertEqual(seen["waits"], [], seen)
        self.assertTrue(seen["thrown"], seen)

    def test_a_failed_name_lookup_is_tried_again(self) -> None:
        self.assert_given_up_on("http://host.invalid/")

    def test_a_refused_connection_is_tried_again(self) -> None:
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port: int = closed.getsockname()[1]
        self.assert_given_up_on(f"http://127.0.0.1:{port}/")

    def test_a_connection_cut_during_the_tls_handshake_is_tried_again(self) -> None:
        url, accepted = self.listener()
        self.assert_given_up_on(url)
        self.assertEqual(len(accepted), 7)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_a_certificate_that_does_not_verify_is_not_tried_again(self) -> None:
        key, certificate = self.dir / "key.pem", self.dir / "certificate.pem"
        command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
        command += ["-subj", "/CN=127.0.0.1", "-keyout", str(key), "-out", str(certificate)]
        subprocess.run(command, check=True, capture_output=True, timeout=60)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        url, accepted = self.listener(context)
        seen = self.run_case(url)
        self.assertEqual(seen["waits"], [], seen)
        self.assertEqual(len(accepted), 1, seen)
        self.assertTrue(seen["thrown"], seen)


@unittest.skipUnless(
    sys.platform == "win32" and shutil.which("powershell.exe"), "needs Windows PowerShell 5.1"
)
class TestWindowsPowerShellLoadsTheLoader(unittest.TestCase):
    """A fresh host starts `bootstrap.ps1` under 5.1, which parses the whole file before it hands off to pwsh."""

    def test_the_loader_parses_and_prints_its_help(self) -> None:
        # A 5.1 child inheriting pwsh's module path loads pwsh's modules and fails.
        env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
        result = subprocess.run(
            [*command, "-File", str(BOOTSTRAP_PS), "-Help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("bootstrap.ps1", result.stdout)


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the Windows loader's own functions")
class TestPowerShellKeptTreeHandling(unittest.TestCase):
    """The Windows loader's removal and swap of the trees it owns, driven through its own functions.

    Each case runs `bootstrap.ps1`'s own functions, extracted by AST, against a scratch directory.
    An entry a case locks is held for real, by an open handle on Windows. The rename and delete
    failures the loader is shaped around are therefore the host's own rather than a stub's.
    """

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(self._unlock_all)

    def _unlock_all(self) -> None:
        if sys.platform == "win32":
            return
        for path in self.dir.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o755)

    def loader_command(self, directory: Path, body: str) -> list[str]:
        return powershell_harness_command(directory, self.dir, body)

    def run_loader(
        self, body: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Runs `body` in the harness, `env` reaching it as environment so a path is never quoted into the script."""
        with tempfile.TemporaryDirectory() as directory:
            return unless_crashed(
                "harness",
                "pwsh",
                subprocess.run(
                    self.loader_command(Path(directory), body),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=120,
                    env={**os.environ, **(env or {})},
                ),
            )

    def hold_lock(self) -> subprocess.Popen[str]:
        """A second pwsh holding the directory lock through the loader's own Lock-Directory, until its input closes."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        holder = subprocess.Popen(
            self.loader_command(
                directory,
                "Lock-Directory\n[Console]::Out.WriteLine('held')\n[void][Console]::In.ReadLine()",
            ),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self._end_holder, holder)
        output = holder.stdout
        assert output is not None
        lines: list[str] = []
        reader = threading.Thread(target=lambda: lines.append(output.readline()))
        reader.start()
        reader.join(timeout=60)
        if reader.is_alive() or lines != ["held\n"]:
            if lines == [""]:
                communicate_unless_crashed("holder", "pwsh", holder)
            holder.kill()
            reader.join(timeout=10)
            self.fail(f"the holder never took the lock: {lines!r}")
        return holder

    @staticmethod
    def _end_holder(holder: subprocess.Popen[str]) -> None:
        if holder.poll() is None:
            holder.kill()
        holder.communicate(timeout=60)

    def owned_tree(self, name: str, content: str) -> Path:
        tree = self.dir / name
        tree.mkdir()
        (tree / ".bootstrap-owned").touch()
        (tree / "content").write_text(content, encoding="utf-8")
        return tree

    def lock(self, name: str) -> str:
        """The harness line that holds an entry in the tree `name`, skipped where nothing can."""
        if sys.platform != "win32" and os.geteuid() == 0:
            self.skipTest("root removes a read-only directory's entries regardless of its mode")
        return f"Lock-Entry '{name}'"

    def content(self, name: str) -> str:
        return (self.dir / name / "content").read_text(encoding="utf-8")

    @unittest.skipUnless(
        sys.platform == "win32",
        "a plain recursive removal reaches the marker before a held entry only where a lone file can be held",
    )
    def test_a_removal_that_stops_part_way_keeps_the_ownership_marker(self) -> None:
        """A held file sorting after the marker, which a plain recursive removal would reach second."""
        self.owned_tree("skills-tree.new", "new")
        result = self.run_loader(
            "Hold-File 'skills-tree.new' 'zz-held'\nRemove-Tree -Path (Get-Named 'skills-tree.new')"
        )
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.dir / "skills-tree.new" / "content").exists(), result.stderr)
        self.assertTrue((self.dir / "skills-tree.new" / ".bootstrap-owned").exists())

    def test_a_link_to_an_owned_tree_is_not_ours_and_is_refused(self) -> None:
        self.owned_tree("elsewhere", "kept")
        result = self.run_loader(
            "New-Link 'skills-tree.new' 'elsewhere'\nRemove-Owned -Path (Get-StagingPath)"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this loader did not create it", result.stderr)
        self.assertEqual(self.content("elsewhere"), "kept")

    def test_an_old_tree_beside_an_empty_name_does_not_stop_the_new_one_landing(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader(f"{self.lock('skills-tree.old')}\nInvoke-SwapIn")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.content("skills-tree"), "new")
        self.assertIn("Could not remove the previous tree", result.stderr)

    def test_a_leftover_old_tree_that_will_not_go_stops_the_swap_naming_its_path(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader(f"{self.lock('skills-tree.old')}\nInvoke-SwapIn")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            f"Could not remove the previous tree at {self.dir / 'skills-tree.old'}", result.stderr
        )
        self.assertEqual(self.content("skills-tree"), "live")

    def test_a_swap_that_cannot_land_the_new_tree_puts_the_live_one_back(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        result = self.run_loader("Set-MoveFailure '.new'\nInvoke-SwapIn")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not move the extracted tree into place", result.stderr)
        self.assertEqual(self.content("skills-tree"), "live")
        self.assertFalse((self.dir / "skills-tree.old").exists())

    def test_a_swap_that_cannot_put_the_live_tree_back_names_where_it_is(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        result = self.run_loader("Set-MoveFailure '.new', '.old'\nInvoke-SwapIn")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            f"could not put the previous tree back from {self.dir / 'skills-tree.old'}",
            result.stderr,
        )
        self.assertEqual(self.content("skills-tree.old"), "live")

    def test_a_failed_swap_never_moves_a_foreign_old_tree_into_place(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        foreign = self.dir / "skills-tree.old"
        foreign.mkdir()
        result = self.run_loader("Set-MoveFailure '.new'\nInvoke-SwapIn")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(foreign.is_dir())
        self.assertFalse((self.dir / "skills-tree").exists())

    def test_cleanup_restores_the_old_tree_even_where_the_staging_tree_will_not_go(self) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader(f"{self.lock('skills-tree.new')}\nInvoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not remove the extracted tree", result.stderr)
        self.assertEqual(self.content("skills-tree"), "old")

    def test_cleanup_warns_where_a_leftover_old_tree_will_not_go(self) -> None:
        self.owned_tree("skills-tree", "live")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader(f"{self.lock('skills-tree.old')}\nInvoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not remove the previous tree", result.stderr)

    def test_a_transient_tree_that_will_not_go_does_not_fail_a_successful_run(self) -> None:
        self.owned_tree("tree", "fetched")
        result = self.run_loader(f"$script:MODE = 'report'\n{self.lock('tree')}\nInvoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not remove the fetched tree", result.stderr)

    def test_cleanup_keeps_the_old_tree_where_the_name_holds_something_not_ours(self) -> None:
        self.owned_tree("elsewhere", "kept")
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader("New-Link 'skills-tree' 'elsewhere'\nInvoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.content("skills-tree.old"), "old")

    def test_cleanup_puts_the_old_tree_back_where_a_swap_left_the_name_empty(self) -> None:
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader("Invoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.content("skills-tree"), "old")

    def test_a_failed_move_surfaces_the_file_system_error_rather_than_its_wrapper(self) -> None:
        result = self.run_loader(
            "try { Move-Tree -Path (Get-Named 'missing') -Destination (Get-Named 'skills-tree') }"
            " catch { [Console]::Error.WriteLine($_.Exception.GetType().FullName) }"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        # .NET on Linux raises a plain IOException, not DirectoryNotFoundException, for a long path.
        self.assertRegex(result.stderr, r"(?m)^System\.IO\.\w+Exception\r?$")

    @unittest.skipUnless(
        sys.platform == "win32", "only Windows has a path that is rooted but not fully qualified"
    )
    def test_a_dir_that_is_rooted_but_not_fully_qualified_is_refused(self) -> None:
        """A drive-relative or root-relative path resolves against a directory nothing else reads."""
        for given in ("C:hs", "\\hs"):
            with self.subTest(given=given):
                result = self.run_loader(f"$script:Dir = '{given}'\nResolve-Directory")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("-Dir takes an absolute path", result.stderr)

    def fetch(self, tar: str, then: str = "Invoke-SwapIn") -> str:
        """Harness lines that stand in for the download and the extract, then run a kept-tree fetch, `then`, and the cleanup."""
        return (
            "function Invoke-WebRequest { param([switch]$UseBasicParsing, [string]$Uri, [string]$OutFile, [int]$TimeoutSec) Set-Content -LiteralPath $OutFile -Value 'archive' }\n"
            f"function Invoke-FakeTar {{ {tar} }}\n"
            "function Get-TarPath { 'Invoke-FakeTar' }\n"
            "$script:RESOLVED = '0123456789abcdef0123456789abcdef01234567'\n"
            f"try {{ Get-Tree; {then} }} finally {{ Invoke-Cleanup }}"
        )

    def test_a_kept_tree_fetch_swaps_the_new_tree_in_and_records_its_commit(self) -> None:
        self.owned_tree("skills-tree", "live")
        extract = (
            "$into = $args[[array]::IndexOf($args, '-C') + 1]; "
            "Set-Content -LiteralPath (Join-Path $into 'content') -Value 'new' -NoNewline; "
            "$global:LASTEXITCODE = 0"
        )
        result = self.run_loader(self.fetch(extract))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.content("skills-tree"), "new")
        self.assertTrue((self.dir / "skills-tree" / ".bootstrap-owned").exists())
        self.assertEqual(
            (self.dir / "skills-tree" / ".bootstrap-commit").read_text(encoding="ascii").strip(),
            "0123456789abcdef0123456789abcdef01234567",
        )
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["skills-tree"])

    def test_the_directory_the_skills_installer_registers_outlives_the_run(self) -> None:
        """The marketplace loads the directory the installer ran from, so that has to be the tree the run keeps."""
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = installer_tree(work / "source", "windows", "install-skills.ps1")
        record = work / "registered"
        extract = (
            "$into = $args[[array]::IndexOf($args, '-C') + 1]; "
            "Copy-Item -Path (Join-Path $env:FIXTURE_SOURCE '*') -Destination $into -Recurse; "
            "$global:LASTEXITCODE = 0"
        )
        result = self.run_loader(
            self.fetch(extract, then="Invoke-SkillsInstall"),
            env={"FIXTURE_SOURCE": str(source), "REGISTERED_RECORD": str(record)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        registered = Path(record.read_text(encoding="utf-8"))
        self.assertEqual(registered, (self.dir / "skills-tree").resolve())
        self.assertTrue((registered / "scripts" / "skills_install.py").is_file())
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["skills-tree"])

    def test_the_lookup_and_the_download_share_one_retry_limit(self) -> None:
        result = self.run_loader(
            "function Invoke-WithRetry { param([scriptblock]$Request, [string]$OutFile, [int]$Budget = 60)\n"
            '    Write-Host "budget=$Budget"\n'
            "    if ($OutFile) { throw 'constructed failure' }\n"
            "    Start-Sleep -Seconds 2\n"
            "    'abc'\n"
            "}\n"
            "Resolve-Ref\n"
            "Get-Tree"
        )
        budget_texts: list[str] = re.findall(r"budget=(\d+)", result.stdout)
        budgets = [int(found) for found in budget_texts]
        self.assertEqual(len(budgets), 2, result.stdout + result.stderr)
        self.assertEqual(budgets[0], 30)
        self.assertIn(budgets[1], range(55, 59))

    def test_each_request_limit_leaves_its_budget_room_for_a_second_try(self) -> None:
        result = self.run_loader(
            "function Invoke-WithRetry { param([scriptblock]$Request, [string]$OutFile, [int]$Budget = 60)\n"
            '    Write-Host "budget=$Budget"\n'
            "    & $Request\n"
            "}\n"
            "function Invoke-RestMethod { param($Uri, $Headers, [int]$TimeoutSec) Write-Host \"limit=$TimeoutSec\"; 'abc' }\n"
            "function Invoke-WebRequest { param([switch]$UseBasicParsing, $Uri, $OutFile, [int]$TimeoutSec)\n"
            '    Write-Host "limit=$TimeoutSec"\n'
            "    throw 'constructed failure'\n"
            "}\n"
            "Resolve-Ref\n"
            # The most a lookup takes: two tries at its limit and the wait between them.
            "$script:RETRY_SPENT = 31\n"
            "Get-Tree"
        )
        budget_texts: list[str] = re.findall(r"budget=(\d+)", result.stdout)
        budgets = [int(found) for found in budget_texts]
        limit_texts: list[str] = re.findall(r"limit=(\d+)", result.stdout)
        limits = [int(found) for found in limit_texts]
        self.assertEqual((len(budgets), len(limits)), (2, 2), result.stdout + result.stderr)
        for budget, limit in zip(budgets, limits, strict=True):
            self.assertLess(limit, budget, result.stdout)

    def test_a_failed_extract_leaves_the_kept_tree_as_it_was(self) -> None:
        self.owned_tree("skills-tree", "live")
        result = self.run_loader(self.fetch("$global:LASTEXITCODE = 2"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not extract the downloaded archive", result.stderr)
        self.assertEqual(self.content("skills-tree"), "live")
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["skills-tree"])

    def test_a_staging_tree_that_is_not_ours_stops_the_fetch_before_it_extracts(self) -> None:
        self.owned_tree("skills-tree", "live")
        foreign = self.dir / "skills-tree.new"
        foreign.mkdir()
        (foreign / "theirs").write_text("theirs", encoding="utf-8")
        result = self.run_loader(self.fetch("throw 'extracted over a tree that is not ours'"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this loader did not create it", result.stderr)
        self.assertTrue((foreign / "theirs").exists())
        self.assertEqual(self.content("skills-tree"), "live")

    @unittest.skipUnless(
        sys.platform == "win32", "only Windows refuses to rename a directory holding an open file"
    )
    def test_a_held_file_in_the_live_tree_leaves_it_whole_where_the_swap_cannot_move_it(
        self,
    ) -> None:
        self.owned_tree("skills-tree.new", "new")
        self.owned_tree("skills-tree", "live")
        result = self.run_loader(f"{self.lock('skills-tree')}\nInvoke-SwapIn")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not move the previous tree", result.stderr)
        self.assertEqual(self.content("skills-tree"), "live")
        self.assertTrue((self.dir / "skills-tree" / ".bootstrap-owned").exists())
        self.assertFalse((self.dir / "skills-tree.old").exists())

    @unittest.skipUnless(
        sys.platform == "win32", "only Windows refuses to rename a directory holding an open file"
    )
    def test_a_held_file_in_the_old_tree_leaves_it_whole_where_cleanup_cannot_restore_it(
        self,
    ) -> None:
        self.owned_tree("skills-tree.old", "old")
        result = self.run_loader(f"{self.lock('skills-tree.old')}\nInvoke-Cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not put the previous tree back", result.stderr)
        self.assertEqual(self.content("skills-tree.old"), "old")
        self.assertTrue((self.dir / "skills-tree.old" / ".bootstrap-owned").exists())
        self.assertFalse((self.dir / "skills-tree").exists())

    def test_the_directory_lock_refuses_a_second_run_and_frees_when_the_first_ends(self) -> None:
        holder = self.hold_lock()
        result = self.run_loader("Lock-Directory")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another bootstrap run using", result.stderr)
        _, stderr = communicate_unless_crashed("holder", "pwsh", holder, "\n")
        self.assertEqual(holder.returncode, 0, stderr)
        result = self.run_loader("Lock-Directory")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_run_ending_inside_its_callers_process_releases_the_directory_lock(self) -> None:
        """Two runs in one pwsh process, as two typed at one interactive prompt are, the first ending through `die`'s exit.

        The exit ends only the script it is in, so the process and anything the run left open outlive it.
        """
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            harness = work / "harness.ps1"
            harness.write_text(POWERSHELL_TREE_HARNESS, encoding="utf-8")
            first = work / "first.ps1"
            first.write_text(
                "$script:WANT_HELP = $false\n"
                "function Test-Prerequisite {}\n"
                "function Resolve-Mode { 'report' }\n"
                "function Resolve-Ref {}\n"
                "function Get-Tree { die 'the download failed' }\n"
                "main",
                encoding="utf-8",
            )
            second = work / "second.ps1"
            # The same mode as the first run's, since the mode names the lock file and the harness defaults to another.
            second.write_text(
                "$script:MODE = 'report'\nLock-Directory\n[Console]::Out.WriteLine('locked')",
                encoding="utf-8",
            )
            driver = work / "driver.ps1"
            driver.write_text(
                "param([string]$Harness, [string]$Loader, [string]$Dir, [string]$First, [string]$Second)\n"
                "& $Harness -Loader $Loader -Dir $Dir -BodyFile $First\n"
                '[Console]::Out.WriteLine("first exited $LASTEXITCODE")\n'
                "$global:LASTEXITCODE = 0\n"
                "& $Harness -Loader $Loader -Dir $Dir -BodyFile $Second\n"
                "exit $LASTEXITCODE\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    "pwsh",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(driver),
                    "-Harness",
                    str(harness),
                    "-Loader",
                    str(BOOTSTRAP_PS),
                    "-Dir",
                    str(self.dir),
                    "-First",
                    str(first),
                    "-Second",
                    str(second),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=120,
            )
        unless_crashed("harness", "pwsh", result)
        self.assertIn("the download failed", result.stderr)
        self.assertIn("first exited 1", result.stdout)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("locked", result.stdout)

    @unittest.skipUnless(sys.platform == "linux", "the lock bootstrap.sh takes is a Linux flock")
    def test_a_lock_bootstrap_sh_holds_refuses_this_loader(self) -> None:
        """FileShare.None is a flock on Linux, which is the one thing that makes the two loaders' locks one lock."""
        handle = hold_flock(self.dir / "skills-tree.lock")
        self.addCleanup(handle.close)
        result = self.run_loader("Lock-Directory")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another bootstrap run using", result.stderr)

    def test_an_empty_directory_at_a_managed_name_is_removed_rather_than_refused(self) -> None:
        """What a removal leaves where only the directory itself would not go, its marker already gone."""
        (self.dir / "skills-tree.new").mkdir()
        result = self.run_loader("Remove-Owned -Path (Get-StagingPath)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.dir / "skills-tree.new").exists())

    @unittest.skipUnless(sys.platform == "win32", "denies listing through a Windows ACL")
    def test_a_directory_that_cannot_be_listed_is_not_taken_for_an_empty_one(self) -> None:
        """Its contents are unknown, so ownership is refused rather than thrown out of the cleanup that asks."""
        result = self.run_loader(
            "$path = Get-Named 'skills-tree.old'\n"
            "New-Item -ItemType Directory -Path $path | Out-Null\n"
            "New-Item -ItemType File -Path (Join-Path $path 'theirs') | Out-Null\n"
            "$acl = Get-Acl -LiteralPath $path\n"
            "$rule = [Security.AccessControl.FileSystemAccessRule]::new("
            "[Security.Principal.WindowsIdentity]::GetCurrent().User, 'ListDirectory', 'Deny')\n"
            "$acl.AddAccessRule($rule)\n"
            "Set-Acl -LiteralPath $path -AclObject $acl\n"
            "try { Test-Ownership -Path $path } finally { $acl.RemoveAccessRule($rule) | Out-Null; Set-Acl -LiteralPath $path -AclObject $acl }"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_an_empty_directory_at_the_trees_name_is_replaced_by_the_new_tree(self) -> None:
        (self.dir / "skills-tree").mkdir()
        self.owned_tree("skills-tree.new", "new")
        result = self.run_loader("Invoke-SwapIn")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.content("skills-tree"), "new")
        self.assertFalse((self.dir / "skills-tree.old").exists())


STUB_TOOL = """\
#!/usr/bin/env bash
arg="${1:-}"
[[ $arg == --yes ]] && arg=""
step="$(basename "$0") $arg"
step="${step% }"
kept=absent
[[ -e "$KEPT_TREE/VERSION" ]] && kept=$(cat "$KEPT_TREE/VERSION")
printf '%s|%s|%s\\n' "$step" "$(basename "$(cd "$(dirname "$0")/../.." && pwd)")" "$kept" >>"$STEP_LOG"
[[ $step == "$FAIL_STEP" ]] && exit "${FAIL_CODE:-7}"
exit 0
"""

STUB_ARGS_TOOL = """\
#!/usr/bin/env bash
step="$(basename "$0")"
for arg in "$@"; do
    [[ $arg == "--yes" ]] && continue
    [[ $arg == *" "* ]] && arg="<$arg>"
    step="$step $arg"
done
kept=absent
[[ -e "$KEPT_TREE/VERSION" ]] && kept=$(cat "$KEPT_TREE/VERSION")
printf '%s|%s|%s\\n' "$step" "$(basename "$(cd "$(dirname "$0")/../.." && pwd)")" "$kept" >>"$STEP_LOG"
[[ $step == "$FAIL_STEP" ]] && exit "${FAIL_CODE:-7}"
exit 0
"""

# The safety kit stub also records the commit it was handed, since a fetched tree has no .git to answer for it.
STUB_KIT_TOOL = STUB_ARGS_TOOL.replace(
    "exit 0\n", 'printf \'%s\\n\' "${AGENT_SAFETY_SOURCE_COMMIT:-}" >>"$STEP_LOG.commit"\nexit 0\n'
)

STUB_CURL = """\
#!/usr/bin/env bash
out="" url=""
while [[ $# -gt 0 ]]; do
    case "$1" in
    -o) out="$2"; shift ;;
    -H | -w | --retry | --retry-max-time | --connect-timeout) shift ;;
    -*) ;;
    *) url="$1" ;;
    esac
    shift
done
case "$url" in
https://api.github.com/*) printf '%s' "$STUB_COMMIT" >"$out" ;;
https://codeload.github.com/*) cp "$STUB_TARBALL" "$out" ;;
*) echo "stub curl refuses $url" >&2; exit 22 ;;
esac
printf '200'
"""

STUB_MV = """\
#!/usr/bin/env bash
if [[ "${!#}" == "$KEPT_TREE" ]]; then
    retired=absent
    [[ -e "$KEPT_TREE.old/VERSION" ]] && retired=$(cat "$KEPT_TREE.old/VERSION")
    printf '%s\\n' "$retired" >>"$MV_LOG"
fi
exec /bin/mv "$@"
"""

# The agent setup closes a stand-up, so the tools, the skills, the safety kit, and the global rules follow the GitHub step.
STAND_UP_STEPS = (
    "install-tools.sh --sudo-timestamp",
    "upgrade-host.sh --packages",
    "install-tools.sh --install",
    "setup-github.sh --configure",
    "install-agents.sh --upgrade",
    "install-skills.sh",
    "install-safety-kit.sh",
    "install-global-rules.sh",
)

AGENT_SETUP_STEPS = (
    "install-agents.sh --upgrade",
    "install-skills.sh",
    "install-safety-kit.sh",
    "install-global-rules.sh",
)

AGENT_STATUS_STEPS = (
    "install-agents.sh --report",
    "install-skills.sh --report",
    "install-safety-kit.sh --report",
    "install-global-rules.sh --report",
)


def stand_up_steps() -> tuple[str, ...]:
    """The stand-up steps this process's loader runs, which skips the agent tools when the runner is root."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return tuple(step for step in STAND_UP_STEPS if step != "install-agents.sh --upgrade")
    return STAND_UP_STEPS


UPGRADE_STEPS = ("upgrade-host.sh --packages", "install-agents.sh --upgrade")

DEV_AGENTS_STEP = "install-agents.sh --install claude herdr cswap"

# The restore the --secrets option adds, two tools whose full argument lists the secrets cases read.
SECRETS_INSTALL_STEP = "install-tools.sh --install op python"
# A --host stand-up has the interpreter already, so it adds only op before the restore.
SECRETS_OP_STEP = "install-tools.sh --install op"
SECRETS_STEPS = (SECRETS_INSTALL_STEP, "restore-secrets.sh --bucket alpha --bucket beta")

# The default report ends with the agent status, so it covers what a stand-up installs.
REPORT_STEPS = (
    "upgrade-host.sh --status",
    "install-tools.sh --report",
    "setup-github.sh --status",
    *AGENT_STATUS_STEPS,
)

REPORT_STEPS_AS_ROOT = tuple(step for step in REPORT_STEPS if step != "install-agents.sh --report")


@unittest.skipUnless(
    sys.platform == "linux" and shutil.which("flock") and shutil.which("tar"),
    "runs the Linux loader's whole main flow, which needs flock and tar",
)
class TestKeptTreeEndToEnd(unittest.TestCase):
    """`bootstrap.sh` run whole, with a stub curl serving a local tarball and stub tools failing at a chosen step.

    A `--host` case asserts the tree the plugin loads from disk afterwards. That holds the loader's
    own ordering to the property rather than restating it. A failed stand-up leaves the previous
    tree loading, and a successful one leaves only the new tree. An `--upgrade` case keeps no tree,
    so it asserts the steps the stub tools record instead. A `--report` or `--agents` case keeps no
    tree either, and asserts the steps the same way.
    """

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        self.stubs = self.root / "bin"
        self.log = self.root / "steps.log"
        self.data = self.root / "data"
        for directory in (self.home, self.stubs, self.data):
            directory.mkdir()
        curl = self.stubs / "curl"
        curl.write_text(STUB_CURL, encoding="utf-8")
        curl.chmod(0o755)
        mv = self.stubs / "mv"
        mv.write_text(STUB_MV, encoding="utf-8")
        mv.chmod(0o755)
        self.mv_log = self.root / "mv.log"
        self.tarball = self.root / "source.tar.gz"
        self.build_tarball(("install-agents.sh", "install-global-rules.sh"))

    def build_tarball(self, args_tools: tuple[str, ...]) -> None:
        """Writes the source tarball, the tools in `args_tools` recording every argument and the rest only their first."""
        with tarfile.open(self.tarball, "w:gz") as archive:
            for tool in sorted(
                {
                    step.split()[0]
                    for step in (
                        *STAND_UP_STEPS,
                        *UPGRADE_STEPS,
                        *REPORT_STEPS,
                        *AGENT_SETUP_STEPS,
                        *AGENT_STATUS_STEPS,
                        *SECRETS_STEPS,
                    )
                }
            ):
                self.add_member(
                    archive,
                    f"ProjectTemplate-abc/host-setup/linux/{tool}",
                    STUB_KIT_TOOL
                    if tool == "install-safety-kit.sh"
                    else STUB_ARGS_TOOL
                    if tool in args_tools
                    else STUB_TOOL,
                    0o755,
                )
            self.add_member(archive, "ProjectTemplate-abc/VERSION", "new", 0o644)

    @staticmethod
    def add_member(archive: tarfile.TarFile, name: str, content: str, mode: int) -> None:
        data = content.encode("utf-8")
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = mode
        archive.addfile(info, io.BytesIO(data))

    @property
    def kept(self) -> Path:
        return self.data / "skills-tree"

    def previous_tree(self) -> None:
        self.kept.mkdir()
        (self.kept / ".bootstrap-owned").touch()
        (self.kept / "VERSION").write_text("old", encoding="utf-8")

    def run_main(
        self,
        fail_step: str = "",
        action: str = "--host",
        root: bool = False,
        args: tuple[str, ...] = (),
        fail_code: str = "",
    ) -> subprocess.CompletedProcess[str]:
        """Runs the loader with `action` and its arguments, under a user namespace's EUID 0 where `root` is set."""
        env = {
            "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.home),
            "KEPT_TREE": str(self.kept),
            "STEP_LOG": str(self.log),
            "MV_LOG": str(self.mv_log),
            "FAIL_STEP": fail_step,
            "FAIL_CODE": fail_code,
            "STUB_TARBALL": str(self.tarball),
            "STUB_COMMIT": "0123456789abcdef0123456789abcdef01234567",
        }
        return subprocess.run(
            [
                *(["unshare", "-r"] if root else []),
                bash_or_skip(),
                str(BOOTSTRAP),
                "--yes",
                "--dir",
                str(self.data),
                action,
                *args,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
            timeout=60,
        )

    def steps(self) -> list[list[str]]:
        """Each tool run as [step, tree it ran from, version the kept tree held at that moment]."""
        if not self.log.exists():
            return []
        return [line.split("|") for line in self.log.read_text(encoding="utf-8").splitlines()]

    def version(self) -> str:
        return (self.kept / "VERSION").read_text(encoding="utf-8")

    def leftovers(self) -> list[str]:
        """Everything under the directory except the kept tree and the lock file the loader leaves by design."""
        return sorted(
            path.name
            for path in self.data.iterdir()
            if path.name not in ("skills-tree", "skills-tree.lock")
        )

    def test_a_successful_run_swaps_the_new_tree_in_and_leaves_nothing_beside_it(self) -> None:
        self.previous_tree()
        result = self.run_main()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.version(), "new")
        self.assertEqual(self.leftovers(), [], result.stderr)

    def test_the_previous_tree_is_still_held_aside_when_the_new_one_moves_into_place(self) -> None:
        self.previous_tree()
        result = self.run_main()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mv_log.read_text(encoding="utf-8").split(), ["old"], result.stderr)

    def test_a_first_run_with_no_previous_tree_installs_one(self) -> None:
        result = self.run_main()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.version(), "new")
        self.assertEqual(self.leftovers(), [], result.stderr)

    def test_the_previous_tree_is_untouched_until_the_skills_step_and_replaced_before_it_runs(
        self,
    ) -> None:
        self.previous_tree()
        result = self.run_main()
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.steps()
        expected = stand_up_steps()
        self.assertEqual([step for step, _, _ in steps], list(expected), result.stderr)
        at = expected.index("install-skills.sh")
        for step, tree, kept in steps[:at]:
            self.assertEqual(kept, "old", f"{step} found the previous tree gone or replaced")
            self.assertEqual(tree, "skills-tree.new", f"{step} ran from {tree}")
        # The skills step and every agent step after it run from the swapped-in tree.
        for step, tree, kept in steps[at:]:
            self.assertEqual(
                [tree, kept], ["skills-tree", "new"], f"{step} must run from the swapped-in tree"
            )

    def test_a_stand_up_failing_before_the_skills_step_leaves_the_previous_tree_loading(
        self,
    ) -> None:
        expected = stand_up_steps()
        for fail_step in expected[: expected.index("install-skills.sh")]:
            with self.subTest(fail_step=fail_step):
                shutil.rmtree(self.data)
                self.data.mkdir()
                self.log.unlink(missing_ok=True)
                self.previous_tree()
                result = self.run_main(fail_step)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.version(), "old", result.stderr)
                self.assertEqual(self.leftovers(), [], result.stderr)
                self.assertEqual(
                    self.steps()[-1][0], fail_step, "the run went on past the failed step"
                )

    def test_a_first_run_failing_before_the_skills_step_leaves_no_tree(self) -> None:
        result = self.run_main("install-tools.sh --install")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.kept.exists(), result.stderr)
        self.assertEqual(self.leftovers(), [], result.stderr)
        self.assertEqual(self.steps()[-1][0], "install-tools.sh --install")

    def test_a_failing_skills_installer_leaves_the_new_tree_whole_and_no_old_one_beside_it(
        self,
    ) -> None:
        self.previous_tree()
        result = self.run_main("install-skills.sh")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.steps()[-1][0], "install-skills.sh")
        self.assertEqual(self.version(), "new", result.stderr)
        self.assertEqual(self.leftovers(), [], result.stderr)

    def test_an_upgrade_runs_the_package_upgrade_then_the_agent_tools_upgrade(self) -> None:
        result = self.run_main(action="--upgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], list(UPGRADE_STEPS), result.stderr)

    def test_a_failed_package_upgrade_stops_before_the_agent_tools_upgrade(self) -> None:
        result = self.run_main("upgrade-host.sh --packages", action="--upgrade")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], ["upgrade-host.sh --packages"])

    @requires_unprivileged_root
    def test_an_upgrade_as_root_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_main(action="--upgrade", root=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], ["upgrade-host.sh --packages"])
        self.assertIn("Running as root, so no user's coding-agent tools are read", result.stdout)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_report_runs_every_step_including_the_agent_tools(self) -> None:
        result = self.run_main(action="--report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], list(REPORT_STEPS), result.stderr)
        self.assertNotIn("did not report", result.stdout)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_report_whose_agent_tools_step_fails_still_completes_and_names_it(self) -> None:
        result = self.run_main("install-agents.sh --report", action="--report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], list(REPORT_STEPS), result.stderr)
        self.assertIn(
            "The agent tools step did not report, and the output above says why", result.stdout
        )

    @requires_unprivileged_root
    def test_a_report_as_root_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_main(action="--report", root=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([step for step, _, _ in self.steps()], list(REPORT_STEPS_AS_ROOT))
        self.assertIn("Running as root, so no user's coding-agent tools are read", result.stdout)
        self.assertNotIn("did not report", result.stdout)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_setup_runs_the_tools_skills_kit_and_rules_in_order(self) -> None:
        self.previous_tree()
        result = self.run_main(action="--agent-setup")
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.steps()
        self.assertEqual([step for step, _, _ in steps], list(AGENT_SETUP_STEPS), result.stderr)
        # The tree is swapped in before the skills step, and the kit and the rules run from it.
        self.assertEqual(steps[0][1:], ["skills-tree.new", "old"])
        for step, tree, kept in steps[1:]:
            self.assertEqual([tree, kept], ["skills-tree", "new"], step)
        self.assertEqual(self.version(), "new")
        self.assertEqual(self.leftovers(), [], result.stderr)

    @requires_unprivileged_root
    def test_an_agent_setup_as_root_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_main(action="--agent-setup", root=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), list(AGENT_SETUP_STEPS[1:]), result.stderr)
        self.assertIn("Running as root, so no user's coding-agent tools are read", result.stdout)

    def test_an_agent_setup_hands_the_resolved_commit_to_the_safety_kit(self) -> None:
        result = self.run_main(action="--agent-setup")
        self.assertEqual(result.returncode, 0, result.stderr)
        handed = Path(f"{self.log}.commit").read_text(encoding="utf-8").split()
        self.assertEqual(handed, ["0123456789abcdef0123456789abcdef01234567"])

    def test_an_agent_setup_failing_at_the_kit_stops_before_the_rules(self) -> None:
        result = self.run_main("install-safety-kit.sh", action="--agent-setup")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertNotIn("install-global-rules.sh", self.agents_steps())

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_setup_whose_tools_step_fails_runs_every_later_step_and_still_fails(
        self,
    ) -> None:
        result = self.run_main("install-agents.sh --upgrade", action="--agent-setup", fail_code="3")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.agents_steps(), list(AGENT_SETUP_STEPS), result.stderr)
        self.assertIn(
            "Not current: agent tools (an upgrade or install failed, see above)", result.stdout
        )
        self.assertIn("The agent tools step failed", result.stderr)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_setup_whose_tools_step_refuses_stops_there(self) -> None:
        result = self.run_main("install-agents.sh --upgrade", action="--agent-setup")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.agents_steps(), ["install-agents.sh --upgrade"], result.stderr)
        self.assertNotIn("Not current", result.stdout)

    def dev_stand_up_steps(self) -> list[str]:
        """The --dev stand-up steps, which install the development agent tools after upgrading the installed ones."""
        expected = list(STAND_UP_STEPS)
        at = expected.index("install-agents.sh --upgrade") + 1
        expected[at:at] = [DEV_AGENTS_STEP]
        return expected

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_dev_stand_up_installs_the_development_agent_tools_before_the_skills_step(
        self,
    ) -> None:
        result = self.run_main(action="--dev")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), self.dev_stand_up_steps(), result.stderr)

    def test_a_host_stand_up_installs_no_agent_tool(self) -> None:
        result = self.run_main(action="--host")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(DEV_AGENTS_STEP, self.agents_steps())

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_dev_stand_up_whose_agent_install_fails_runs_every_later_step_and_still_fails(
        self,
    ) -> None:
        result = self.run_main(DEV_AGENTS_STEP, action="--dev", fail_code="3")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.agents_steps(), self.dev_stand_up_steps(), result.stderr)
        self.assertIn(
            "Not current: agent tools (an upgrade or install failed, see above)", result.stdout
        )

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_dev_stand_up_installs_the_agent_tools_after_a_failed_upgrade(self) -> None:
        result = self.run_main("install-agents.sh --upgrade", action="--dev", fail_code="3")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.agents_steps(), self.dev_stand_up_steps(), result.stderr)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_dev_stand_up_whose_agent_install_refuses_stops_there(self) -> None:
        result = self.run_main(DEV_AGENTS_STEP, action="--dev")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.agents_steps()[-1], DEV_AGENTS_STEP, result.stderr)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_setup_dry_run_passes_the_dry_run_to_each_step_and_keeps_no_tree(self) -> None:
        result = self.run_main(action="--agent-setup", args=("--dry-run",))
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.agents_steps()
        self.assertEqual(len(steps), len(AGENT_SETUP_STEPS), result.stderr)
        # The skills stub logs only its first argument, so the dry run is read off the stubs that log all of them.
        for step in steps:
            if not step.startswith("install-skills.sh"):
                self.assertTrue(step.endswith("--dry-run"), step)
        self.assertFalse(self.kept.exists())

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_status_runs_each_report_in_order_and_keeps_no_tree(self) -> None:
        result = self.run_main(action="--agent-status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), list(AGENT_STATUS_STEPS), result.stderr)
        self.assertIn("Every other agent setup step reports current", result.stdout)
        self.assertIn(
            "Agent tools: listed above, versions not compared with upstream", result.stdout
        )
        self.assertNotIn("Not current", result.stdout)
        self.assertFalse(self.kept.exists())

    @requires_unprivileged_root
    def test_an_agent_status_as_root_says_the_agent_tools_were_not_checked(self) -> None:
        result = self.run_main(action="--agent-status", root=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Not checked: agent tools (running as root)", result.stdout)
        self.assertNotIn("versions not compared", result.stdout)
        self.assertNotIn("Every agent setup step reports current", result.stdout)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_status_names_every_step_that_is_not_current_and_still_finishes(self) -> None:
        for failing, name in (
            ("install-skills.sh --report", "fleet skills"),
            ("install-safety-kit.sh --report", "Claude Code safety kit"),
            ("install-global-rules.sh --report", "host-wide rules"),
        ):
            with self.subTest(failing=failing):
                self.log.unlink(missing_ok=True)
                result = self.run_main(failing, action="--agent-status")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.agents_steps(), list(AGENT_STATUS_STEPS), result.stderr)
                self.assertIn(f"Not current: {name}", result.stdout)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_tools_report_that_fails_is_named_apart_from_the_not_current_steps(
        self,
    ) -> None:
        result = self.run_main("install-agents.sh --report", action="--agent-status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Agent tools: the report failed", result.stdout)
        self.assertNotIn("versions not compared", result.stdout)
        self.assertNotIn("Not current", result.stdout)
        self.assertIn("Every other agent setup step reports current", result.stdout)

    def given_tree(self) -> Path:
        """The stub tarball extracted where a caller keeps a tree of its own, as a hub checkout is."""
        given = self.root / "given"
        given.mkdir()
        with tarfile.open(self.tarball) as archive:
            for member in archive.getmembers():
                member.name = member.name.split("/", 1)[1] if "/" in member.name else ""
                if member.name:
                    archive.extract(member, given, filter="data")
        return given

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_a_given_tree_is_run_from_in_place_with_nothing_fetched_or_kept(self) -> None:
        given = self.given_tree()
        result = self.run_main(action="--agent-setup", args=("--from-tree", str(given)))
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.steps()
        self.assertEqual([step for step, _, _ in steps], list(AGENT_SETUP_STEPS), result.stderr)
        self.assertEqual({tree for _, tree, _ in steps}, {"given"})
        self.assertEqual(
            list(self.data.iterdir()), [], "a given tree takes no lock and keeps no tree"
        )
        self.assertTrue((given / "VERSION").is_file(), "the given tree must be left as it was")

    def test_a_given_tree_is_refused_for_an_action_that_installs_a_tree(self) -> None:
        result = self.run_main(action="--host", args=("--from-tree", str(self.given_tree())))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "--from-tree is accepted with --agent-setup or --agent-status only", result.stderr
        )
        self.assertEqual(self.steps(), [])

    def test_a_given_tree_that_is_not_a_host_setup_tree_is_refused(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        result = self.run_main(action="--agent-status", args=("--from-tree", str(empty)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("holds no host-setup/linux", result.stderr)

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0, "a root run skips the agent tools"
    )
    def test_an_agent_status_under_a_dry_run_still_reads_every_step_for_real(self) -> None:
        """A report is read-only, so no step is told to print what it would do instead."""
        result = self.run_main(action="--agent-status", args=("--dry-run",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), list(AGENT_STATUS_STEPS), result.stderr)

    def test_a_given_tree_with_no_action_is_refused_before_anything_runs(self) -> None:
        env = {**os.environ, "HOME": str(self.home)}
        result = subprocess.run(
            [bash_or_skip(), str(BOOTSTRAP), "--from-tree", str(self.given_tree())],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "--from-tree is accepted with --agent-setup or --agent-status only", result.stderr
        )

    def bare_bin(self) -> Path:
        """A directory mirroring the host's tools less the fetching ones, its `gh` the suite's stub."""
        bare = self.root / "bare-bin"
        bare.mkdir()
        tools = {e.name: e for d in ("/usr/bin", no_live_gh.STUB_DIR) for e in Path(d).iterdir()}
        for name, entry in tools.items():
            if name not in ("curl", "tar", "flock"):
                (bare / name).symlink_to(entry)
        return bare

    def test_a_given_tree_needs_none_of_curl_tar_or_flock(self) -> None:
        """Nothing is fetched or locked from a given tree, so a host lacking them still gets the report."""
        bare = self.bare_bin()
        env = {"PATH": str(bare), "HOME": str(self.home), "STEP_LOG": str(self.log),
               "KEPT_TREE": str(self.kept), "FAIL_STEP": ""}  # fmt: skip
        result = subprocess.run(
            [
                bash_or_skip(),
                str(BOOTSTRAP),
                "--agent-status",
                "--from-tree",
                str(self.given_tree()),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("is required to", result.stderr)

    def test_curl_tar_and_flock_are_still_required_to_fetch(self) -> None:
        bare = self.bare_bin()
        result = subprocess.run(
            [bash_or_skip(), str(BOOTSTRAP), "--agent-status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env={"PATH": str(bare), "HOME": str(self.home)},
            timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("curl is required", result.stderr)

    def test_a_given_name_that_is_no_directory_is_refused(self) -> None:
        result = self.run_main(action="--agent-status", args=("--from-tree", "no/such/tree"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not a directory", result.stderr)

    def agents_steps(self) -> list[str]:
        return [step for step, _, _ in self.steps()]

    def test_agents_hands_a_comma_list_off_as_an_install_of_those_names(self) -> None:
        result = self.run_main(action="--agents", args=("herdr,cswap",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), ["install-agents.sh --install herdr cswap"])

    def test_agents_all_hands_off_as_an_install_of_all(self) -> None:
        result = self.run_main(action="--agents", args=("all",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), ["install-agents.sh --install --all"])

    def test_agents_all_beside_other_names_is_refused_before_anything_runs(self) -> None:
        for given in ("all,herdr", "herdr,all"):
            with self.subTest(given=given):
                result = self.run_main(action="--agents", args=(given,))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('--agents takes "all" alone', result.stderr)
                self.assertEqual(self.steps(), [])

    def test_agents_a_name_holding_a_space_and_all_is_not_all(self) -> None:
        for given in ("herdr all", " all"):
            with self.subTest(given=given):
                result = self.run_main(action="--agents", args=(given,))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"install-agents.sh --install <{given}>", self.agents_steps())

    def test_agents_all_in_another_case_is_a_tool_name_not_the_keyword(self) -> None:
        expected: list[str] = []
        for given in ("ALL", "All"):
            with self.subTest(given=given):
                result = self.run_main(action="--agents", args=(given,))
                self.assertEqual(result.returncode, 0, result.stderr)
                expected.append(f"install-agents.sh --install {given}")
                self.assertEqual(self.agents_steps(), expected)

    def test_agents_drops_empty_names_from_the_list(self) -> None:
        result = self.run_main(action="--agents", args=("herdr,,cswap,",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), ["install-agents.sh --install herdr cswap"])

    def test_agents_all_with_a_trailing_comma_is_still_all_alone(self) -> None:
        result = self.run_main(action="--agents", args=("all,",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), ["install-agents.sh --install --all"])

    def test_agents_with_only_commas_is_refused_before_anything_runs(self) -> None:
        result = self.run_main(action="--agents", args=(",",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--agents takes the tools to install", result.stderr)
        self.assertEqual(self.steps(), [])

    def test_agents_with_an_empty_list_is_refused_before_anything_runs(self) -> None:
        result = self.run_main(action="--agents", args=("",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--agents takes the tools to install", result.stderr)
        self.assertEqual(self.steps(), [])
        self.assertEqual(list(self.data.iterdir()), [])

    def test_agents_a_dash_prefixed_name_is_refused_before_anything_runs(self) -> None:
        for given in ("--all", "-a", "herdr,--all", "-x,herdr"):
            with self.subTest(given=given):
                result = self.run_main(action="--agents", args=(given,))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("starts with a dash", result.stderr)
                self.assertEqual(self.steps(), [])
                self.assertEqual(list(self.data.iterdir()), [])

    def test_agents_with_no_list_is_refused_before_anything_runs(self) -> None:
        result = self.run_main(action="--agents")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--agents takes the tools to install", result.stderr)
        self.assertEqual(self.steps(), [])
        self.assertEqual(list(self.data.iterdir()), [])

    def secrets_run(
        self,
        *,
        action: str = "--secrets",
        args: tuple[str, ...] = ("alpha,beta",),
        fail_step: str = "",
        root: bool = False,
        reaches_restore: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        """Runs the loader with the tools that matter to a restore recording their whole argument list.

        bootstrap.sh refuses `--secrets` as root once it has parsed its arguments. A case refused before
        that check, or given no `--secrets`, passes `reaches_restore=False`, so a root runner still runs it.
        """
        if reaches_restore and not root and hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("bootstrap.sh refuses --secrets as root, so the case would fail")
        self.build_tarball(
            (
                "install-agents.sh",
                "install-global-rules.sh",
                "install-tools.sh",
                "restore-secrets.sh",
            )
        )
        return self.run_main(fail_step, action=action, args=args, root=root)

    def test_secrets_alone_installs_op_then_restores_exactly_the_named_buckets(self) -> None:
        result = self.secrets_run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), list(SECRETS_STEPS), result.stderr)
        self.assertFalse(self.kept.exists(), "a restore keeps no tree")

    def test_secrets_alone_runs_from_the_fetched_tree_and_leaves_nothing_behind(self) -> None:
        result = self.secrets_run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({tree for _, tree, _ in self.steps()}, {"tree"})
        self.assertEqual(self.leftovers(), ["tree.lock"], result.stderr)

    def test_secrets_takes_one_bucket_the_same_way(self) -> None:
        result = self.secrets_run(args=("alpha",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.agents_steps(), [SECRETS_INSTALL_STEP, "restore-secrets.sh --bucket alpha"]
        )

    def test_secrets_drops_empty_names_from_the_list(self) -> None:
        result = self.secrets_run(args=("alpha,,beta,",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps(), list(SECRETS_STEPS))

    def test_secrets_passes_dry_run_to_both_tools(self) -> None:
        result = self.secrets_run(args=("alpha", "--dry-run"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.agents_steps(),
            [f"{SECRETS_INSTALL_STEP} --dry-run", "restore-secrets.sh --bucket alpha --dry-run"],
        )

    def test_a_failing_op_install_stops_before_the_restore(self) -> None:
        result = self.secrets_run(fail_step=SECRETS_INSTALL_STEP)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.agents_steps(), [SECRETS_INSTALL_STEP])

    def test_a_failing_restore_fails_the_run(self) -> None:
        result = self.secrets_run(fail_step=SECRETS_STEPS[1])
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.agents_steps()[-1], SECRETS_STEPS[1])

    def test_a_host_stand_up_restores_after_the_tools_step_and_before_the_github_step(
        self,
    ) -> None:
        result = self.secrets_run(action="--host", args=("--secrets", "alpha"))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = list(stand_up_steps())
        at = expected.index("setup-github.sh --configure")
        expected[at:at] = [SECRETS_OP_STEP, "restore-secrets.sh --bucket alpha"]
        self.assertEqual(self.agents_steps(), expected, result.stderr)

    def test_a_dev_stand_up_installs_no_tool_for_the_restore(self) -> None:
        result = self.secrets_run(action="--dev", args=("--secrets", "alpha"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.agents_steps().count("install-tools.sh --install --optional"), 1)
        self.assertNotIn(SECRETS_OP_STEP, self.agents_steps())

    def test_a_dev_stand_up_restores_after_the_optional_tools_and_before_github(self) -> None:
        result = self.secrets_run(action="--dev", args=("--secrets", "alpha"))
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.agents_steps()
        self.assertEqual(
            steps[steps.index("install-tools.sh --install --optional") + 1 :][:2],
            ["restore-secrets.sh --bucket alpha", "setup-github.sh --configure"],
        )

    def test_a_stand_up_without_secrets_runs_no_restore(self) -> None:
        result = self.secrets_run(action="--host", args=(), reaches_restore=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("restore-secrets.sh", " ".join(self.agents_steps()))

    def test_a_stand_up_failing_at_the_restore_never_reaches_github_and_keeps_the_old_tree(
        self,
    ) -> None:
        self.previous_tree()
        result = self.secrets_run(
            action="--host",
            args=("--secrets", "alpha"),
            fail_step="restore-secrets.sh --bucket alpha",
        )
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.agents_steps()[-1], "restore-secrets.sh --bucket alpha")
        self.assertNotIn("setup-github.sh --configure", self.agents_steps())
        self.assertEqual(self.version(), "old", result.stderr)

    def test_secrets_beside_any_other_action_is_refused_before_anything_runs(self) -> None:
        for action in ("--report", "--upgrade", "--tools", "--github", "--skills", "--sudo"):
            with self.subTest(action=action):
                result = self.secrets_run(
                    action=action, args=("--secrets", "alpha"), reaches_restore=False
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--secrets runs alone or with --host or --dev", result.stderr)
                self.assertEqual(self.steps(), [])
                self.assertEqual(list(self.data.iterdir()), [])

    def test_secrets_with_a_bad_bucket_name_is_refused_before_anything_runs(self) -> None:
        for given in ("Alpha", "a_b", "-x", "alpha,-x", "a b", "alpha/beta", "al.pha"):
            with self.subTest(given=given):
                result = self.secrets_run(args=(given,), reaches_restore=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("lowercase letters, digits, and hyphens", result.stderr)
                self.assertEqual(self.steps(), [])
                self.assertEqual(list(self.data.iterdir()), [])

    def test_secrets_with_no_buckets_is_refused_before_anything_runs(self) -> None:
        for given in ("", ",", ",,"):
            with self.subTest(given=given):
                result = self.secrets_run(args=(given,), reaches_restore=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--secrets takes the buckets to restore", result.stderr)
                self.assertEqual(self.steps(), [])
        result = self.secrets_run(args=(), reaches_restore=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--secrets takes the buckets to restore", result.stderr)
        self.assertEqual(self.steps(), [])

    @requires_unprivileged_root
    def test_secrets_as_root_is_refused_before_anything_is_fetched(self) -> None:
        for action, args in (("--secrets", ("alpha",)), ("--host", ("--secrets", "alpha"))):
            with self.subTest(action=action):
                result = self.secrets_run(action=action, args=args, root=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("the sync refuses root", result.stderr)
                self.assertEqual(self.steps(), [])
                self.assertEqual(list(self.data.iterdir()), [])


STUB_POWERSHELL_TOOL = """\
$shown = $args | ForEach-Object { if ($_ -match '\\s') { "<$_>" } else { $_ } }
$step = (@(Split-Path -Leaf $PSCommandPath) + $shown) -join ' '
Add-Content -LiteralPath $env:STEP_LOG -Value $step
if ($step -eq $env:FAIL_STEP) { exit $(if ($env:FAIL_CODE) { [int]$env:FAIL_CODE } else { 7 }) }
exit 0
"""

POWERSHELL_UPGRADE_STEPS = ("upgrade-host.ps1 -Packages", "install-agents.ps1 -Upgrade")

POWERSHELL_DEV_AGENTS_STEP = "install-agents.ps1 -Install claude herdr cswap"

POWERSHELL_AGENT_SETUP_STEPS = (
    "install-agents.ps1 -Upgrade",
    "install-skills.ps1",
    "install-safety-kit.ps1",
    "install-global-rules.ps1",
)

POWERSHELL_AGENT_STATUS_STEPS = (
    "install-agents.ps1 -Report",
    "install-skills.ps1 -Report",
    "install-safety-kit.ps1 -Report",
    "install-global-rules.ps1 -Report",
)

POWERSHELL_SECRETS_INSTALL_STEP = "install-tools.ps1 -Install op python"
POWERSHELL_SECRETS_OP_STEP = "install-tools.ps1 -Install op"
POWERSHELL_SECRETS_STEPS = (
    POWERSHELL_SECRETS_INSTALL_STEP,
    "restore-secrets.ps1 -Bucket alpha,beta",
)

POWERSHELL_STAND_UP_PREFIX = ("upgrade-host.ps1 -Packages", "install-tools.ps1 -Install")

POWERSHELL_REPORT_STEPS = (
    "upgrade-host.ps1 -Status",
    "install-tools.ps1 -Report",
    "setup-github.ps1 -Status",
    *POWERSHELL_AGENT_STATUS_STEPS,
)

POWERSHELL_REPORT_STEPS_ELEVATED = tuple(
    step for step in POWERSHELL_REPORT_STEPS if step != "install-agents.ps1 -Report"
)


def host_is_elevated() -> bool:
    """Whether `bootstrap.ps1` should read this process as elevated, asked of the shell API rather than the check under test.

    The loader's check is Windows-only, so it reads no other host as elevated, root included.
    """
    if sys.platform == "win32":
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return False


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the Windows loader's own functions")
class TestPowerShellToolHandoff(unittest.TestCase):
    """`bootstrap.ps1`'s upgrade, report, and agents install handoffs, run through its own functions against stub tools.

    Each stub records the step it was run as. The steps are asserted from what ran rather than from
    the loader's text. Every other case stands in for elevation through `Test-Elevated`. A case then
    reads the same on an elevated Windows runner as in a user's session. One case runs the real
    `Test-Elevated` and holds it to the host's own answer.
    """

    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tree = self.work / "tree"
        tools = self.tree / "host-setup" / "windows"
        tools.mkdir(parents=True)
        for step in (
            *POWERSHELL_REPORT_STEPS,
            *POWERSHELL_UPGRADE_STEPS,
            *POWERSHELL_AGENT_SETUP_STEPS,
            *POWERSHELL_AGENT_STATUS_STEPS,
            *POWERSHELL_SECRETS_STEPS,
            *POWERSHELL_STAND_UP_PREFIX,
            "setup-github.ps1 -Configure",
        ):
            (tools / step.split()[0]).write_text(STUB_POWERSHELL_TOOL, encoding="utf-8")
        self.log = self.work / "steps.log"

    def run_handoff(
        self,
        call: str,
        elevated: bool | None = False,
        fail_step: str = "",
        fail_code: str = "",
    ) -> subprocess.CompletedProcess[str]:
        """Runs `call` with elevation stood in for as `elevated`, or the loader's own check where it is None."""
        stand_in = (
            "" if elevated is None else "function Test-Elevated { $env:FIXTURE_ELEVATED -eq '1' }\n"
        )
        body = f"$script:TREE = $env:FIXTURE_TREE\n{stand_in}{call}\n"
        harness = self.work / "harness"
        harness.mkdir(exist_ok=True)
        return unless_crashed(
            "harness",
            "pwsh",
            subprocess.run(
                powershell_harness_command(harness, self.work, body),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=120,
                env={
                    **os.environ,
                    "FIXTURE_TREE": str(self.tree),
                    "FIXTURE_ELEVATED": "1" if elevated else "0",
                    "STEP_LOG": str(self.log),
                    "FAIL_STEP": fail_step,
                    "FAIL_CODE": fail_code,
                },
            ),
        )

    def steps(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def test_the_elevation_check_agrees_with_the_host(self) -> None:
        result = self.run_handoff(
            "if (Test-Elevated) { log 'elevated' } else { log 'not elevated' }", elevated=None
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = "elevated" if host_is_elevated() else "not elevated"
        self.assertEqual(result.stdout.splitlines()[-1:], [expected], result.stderr)

    def test_an_upgrade_runs_the_package_upgrade_then_the_agent_tools_upgrade(self) -> None:
        result = self.run_handoff("Invoke-Upgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_UPGRADE_STEPS), result.stdout)

    def test_a_failed_package_upgrade_stops_before_the_agent_tools_upgrade(self) -> None:
        result = self.run_handoff("Invoke-Upgrade", fail_step="upgrade-host.ps1 -Packages")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.steps(), ["upgrade-host.ps1 -Packages"], result.stdout)

    def test_an_elevated_upgrade_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_handoff("Invoke-Upgrade", elevated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), ["upgrade-host.ps1 -Packages"], result.stdout)
        self.assertIn("Running elevated, so no user's coding-agent tools are read", result.stdout)

    def test_a_report_names_an_agent_tools_step_that_did_not_report(self) -> None:
        result = self.run_handoff("Show-Report", fail_step="install-agents.ps1 -Report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_REPORT_STEPS), result.stdout)
        self.assertIn("The agent tools step did not report", result.stdout)

    def test_an_elevated_report_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_handoff("Show-Report", elevated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_REPORT_STEPS_ELEVATED), result.stdout)
        self.assertIn("Running elevated, so no user's coding-agent tools are read", result.stdout)

    def test_an_agent_setup_runs_the_tools_skills_kit_and_rules_in_order(self) -> None:
        result = self.run_handoff("$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_AGENT_SETUP_STEPS), result.stdout)

    def test_an_elevated_agent_setup_skips_the_agent_tools_and_says_so(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup", elevated=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_AGENT_SETUP_STEPS[1:]), result.stdout)
        self.assertIn("Running elevated, so no user's coding-agent tools are read", result.stdout)

    def test_an_agent_setup_failing_at_the_kit_stops_before_the_rules(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup",
            fail_step="install-safety-kit.ps1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("install-global-rules.ps1", self.steps())

    def test_an_agent_setup_whose_tools_step_fails_runs_every_later_step_and_still_fails(
        self,
    ) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup",
            fail_step="install-agents.ps1 -Upgrade",
            fail_code="3",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_AGENT_SETUP_STEPS), result.stdout)
        self.assertIn(
            "Not current: agent tools (an upgrade or install failed, see above)", result.stdout
        )
        self.assertIn("The agent tools step failed", result.stderr)

    def test_an_agent_setup_whose_tools_step_refuses_stops_there(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup",
            fail_step="install-agents.ps1 -Upgrade",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.steps(), ["install-agents.ps1 -Upgrade"], result.stdout)
        self.assertIn("install-agents.ps1 exited 7", result.stderr)
        self.assertNotIn("Not current", result.stdout)

    def test_a_dev_stand_up_installs_the_development_agent_tools_before_the_skills_step(
        self,
    ) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-StandUp -Kind 'dev'"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.steps()
        self.assertEqual(
            steps[steps.index("install-agents.ps1 -Upgrade") :],
            [
                "install-agents.ps1 -Upgrade",
                POWERSHELL_DEV_AGENTS_STEP,
                *POWERSHELL_AGENT_SETUP_STEPS[1:],
            ],
            result.stdout,
        )

    def test_a_host_stand_up_installs_no_agent_tool(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-StandUp -Kind 'host'"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(POWERSHELL_DEV_AGENTS_STEP, self.steps())

    def test_an_agent_install_that_fails_runs_every_later_step_and_still_fails(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup -Install 'claude', 'herdr', 'cswap'",
            fail_step=POWERSHELL_DEV_AGENTS_STEP,
            fail_code="3",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.steps(),
            [
                "install-agents.ps1 -Upgrade",
                POWERSHELL_DEV_AGENTS_STEP,
                *POWERSHELL_AGENT_SETUP_STEPS[1:],
            ],
            result.stdout,
        )
        self.assertIn(
            "Not current: agent tools (an upgrade or install failed, see above)", result.stdout
        )

    def test_an_agent_install_that_refuses_stops_there(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-AgentSetup -Install 'claude', 'herdr', 'cswap'",
            fail_step=POWERSHELL_DEV_AGENTS_STEP,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.steps(), ["install-agents.ps1 -Upgrade", POWERSHELL_DEV_AGENTS_STEP], result.stdout
        )
        self.assertIn("install-agents.ps1 exited 7", result.stderr)

    @unittest.skipIf(
        sys.platform == "win32",
        "redirects $HOME through the HOME variable, which pwsh reads only off Windows",
    )
    def test_an_agent_install_puts_the_claude_directory_on_the_path_the_skills_step_reads(
        self,
    ) -> None:
        home = self.work / "home"
        local_bin = home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        cases = {"install": "Invoke-AgentSetup -Install 'claude'", "none": "Invoke-AgentSetup"}
        for name, call in cases.items():
            with self.subTest(case=name), mock.patch.dict(os.environ, {"HOME": str(home)}):
                result = self.run_handoff(
                    f'$script:FROM_TREE = $env:FIXTURE_TREE\n{call}\nlog "PATH=$env:PATH"'
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                path = result.stdout.splitlines()[-1].removeprefix("PATH=").split(os.pathsep)
                self.assertEqual(path.count(str(local_bin)), 1 if name == "install" else 0, path)

    def resolve_mode(self, given: str, from_tree: str) -> subprocess.CompletedProcess[str]:
        """Runs the loader's own Resolve-Mode with `given` the only action set and `from_tree` the -FromTree value."""
        mark = f"$script:ACTIONS['{given}'] = $true\n" if given else ""
        return self.run_handoff(
            "$script:ACTIONS = [ordered]@{ report = $false; 'agent-status' = $false; "
            "'agent-setup' = $false; host = $false }\n"
            f"{mark}$script:FROM_TREE = '{from_tree}'\nlog (Resolve-Mode)"
        )

    def test_a_given_tree_with_no_action_is_refused(self) -> None:
        result = self.resolve_mode("", "somewhere")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-FromTree is accepted with -AgentSetup or -AgentStatus only", result.stderr)

    def test_a_given_tree_with_another_action_is_refused(self) -> None:
        result = self.resolve_mode("host", "somewhere")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-FromTree is accepted with -AgentSetup or -AgentStatus only", result.stderr)

    def test_a_given_tree_with_an_agent_action_is_accepted(self) -> None:
        for action in ("agent-setup", "agent-status"):
            with self.subTest(action=action):
                result = self.resolve_mode(action, "somewhere")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], action)

    def test_no_given_tree_and_no_action_still_resolves_to_no_mode(self) -> None:
        result = self.resolve_mode("", "")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_agent_status_under_a_dry_run_still_runs_every_step_for_real(self) -> None:
        result = self.run_handoff("$script:DRY_RUN = $true\nInvoke-AgentStatus")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_AGENT_STATUS_STEPS), result.stdout)

    def test_an_elevated_agent_status_says_the_agent_tools_were_not_checked(self) -> None:
        result = self.run_handoff("Invoke-AgentStatus", elevated=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Not checked: agent tools (running elevated)", result.stdout)
        self.assertNotIn("versions not compared", result.stdout)
        self.assertNotIn("Every agent setup step reports current", result.stdout)

    def test_the_source_commit_variables_are_restored_to_what_they_were(self) -> None:
        body = (
            "$env:SKILLS_SOURCE_COMMIT = 'before'\n"
            "Remove-Item Env:AGENT_SAFETY_SOURCE_COMMIT -ErrorAction SilentlyContinue\n"
            "$saved = Save-SourceCommitEnv\n"
            "$env:SKILLS_SOURCE_COMMIT = 'during'\n"
            "$env:AGENT_SAFETY_SOURCE_COMMIT = 'during'\n"
            "Restore-SourceCommitEnv -Saved $saved\n"
            'log "skills=$env:SKILLS_SOURCE_COMMIT"\n'
            'log "kit-set=$(Test-Path Env:AGENT_SAFETY_SOURCE_COMMIT)"'
        )
        result = self.run_handoff(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-2:], ["skills=before", "kit-set=False"])

    def test_the_windows_loader_checks_tar_only_after_the_given_tree_return(self) -> None:
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        main = text[text.index("\nfunction main {") :]
        self.assertLess(
            main.index("        return\n    }\n"), main.index("    Test-Prerequisite\n")
        )
        self.assertLess(main.index("    Test-Prerequisite\n"), main.index("    Lock-Directory\n"))

    def test_an_agent_tools_report_that_fails_is_named_apart_from_the_not_current_steps(
        self,
    ) -> None:
        result = self.run_handoff("Invoke-AgentStatus", fail_step="install-agents.ps1 -Report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Agent tools: the report failed", result.stdout)
        self.assertNotIn("versions not compared", result.stdout)
        self.assertNotIn("Not current", result.stdout)
        self.assertIn("Every other agent setup step reports current", result.stdout)

    def test_an_agent_status_runs_each_report_in_order(self) -> None:
        result = self.run_handoff("Invoke-AgentStatus")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_AGENT_STATUS_STEPS), result.stdout)
        self.assertIn("Every other agent setup step reports current", result.stdout)
        self.assertIn(
            "Agent tools: listed above, versions not compared with upstream", result.stdout
        )

    def test_an_agent_status_names_a_step_that_is_not_current_and_still_finishes(self) -> None:
        for failing, name in (
            ("install-skills.ps1 -Report", "fleet skills"),
            ("install-safety-kit.ps1 -Report", "Claude Code safety kit"),
            ("install-global-rules.ps1 -Report", "host-wide rules"),
        ):
            with self.subTest(failing=failing):
                self.log.unlink(missing_ok=True)
                result = self.run_handoff("Invoke-AgentStatus", fail_step=failing)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.steps(), list(POWERSHELL_AGENT_STATUS_STEPS), result.stdout)
                self.assertIn(f"Not current: {name}", result.stdout)

    def test_a_report_whose_agent_tools_step_reports_names_no_failure(self) -> None:
        result = self.run_handoff("Show-Report")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_REPORT_STEPS), result.stdout)
        self.assertNotIn("did not report", result.stdout)

    @staticmethod
    def name_split() -> str:
        """The loader's own line turning `-Agents` into names, read from the file so the test holds the real split."""
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        found = re.search(r"^\$AGENT_NAMES = .*$", text, re.MULTILINE)
        assert found is not None
        return found.group(0)

    def run_agents(self, given: list[str]) -> subprocess.CompletedProcess[str]:
        """Splits `given` as the loader splits `-Agents`, then hands off."""
        quoted = ", ".join("'" + name + "'" for name in given)
        return self.run_handoff(f"$Agents = @({quoted})\n{self.name_split()}\nInvoke-AgentsInstall")

    def test_a_comma_list_hands_off_as_an_install_of_those_names(self) -> None:
        result = self.run_agents(["herdr,cswap"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), ["install-agents.ps1 -Install herdr cswap"], result.stdout)

    def test_separate_words_hand_off_as_the_same_install(self) -> None:
        result = self.run_agents(["herdr", "cswap"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), ["install-agents.ps1 -Install herdr cswap"], result.stdout)

    def test_all_alone_hands_off_as_an_install_of_all(self) -> None:
        result = self.run_agents(["all"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), ["install-agents.ps1 -Install -All"], result.stdout)

    def test_all_in_another_case_is_a_tool_name_not_the_keyword(self) -> None:
        expected: list[str] = []
        for given in ("ALL", "All"):
            with self.subTest(given=given):
                result = self.run_agents([given])
                self.assertEqual(result.returncode, 0, result.stderr)
                expected.append(f"install-agents.ps1 -Install {given}")
                self.assertEqual(self.steps(), expected, result.stdout)

    def test_all_beside_other_names_is_refused(self) -> None:
        result = self.run_agents(["all,herdr"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-Agents takes 'all' alone", result.stderr)
        self.assertEqual(self.steps(), [])

    def test_empty_names_are_dropped_from_the_list(self) -> None:
        result = self.run_agents(["herdr,,cswap,"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), ["install-agents.ps1 -Install herdr cswap"], result.stdout)

    def test_a_dash_prefixed_name_is_refused(self) -> None:
        for given in ("-All", "-a", "herdr,-All", "\u2013All", "herdr,\u2014y", "\u2015All"):
            with self.subTest(given=given):
                result = self.run_agents([given])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("starts with a dash", result.stderr)
                self.assertEqual(self.steps(), [])

    def test_an_empty_list_is_refused(self) -> None:
        result = self.run_agents([","])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-Agents takes the tools to install", result.stderr)
        self.assertEqual(self.steps(), [])

    def run_restore(
        self, call: str, names: list[str], elevated: bool = False, fail_step: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """Sets what `-Secrets` binds as the loader's own lines read it, then runs `call`."""
        quoted = ", ".join("'" + name + "'" for name in names)
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        lines: list[str] = re.findall(r"^\$SECRET_NAMES = .*$", text, re.MULTILINE)
        self.assertEqual(len(lines), 1)
        return self.run_handoff(
            f"$Secrets = @({quoted})\n$script:SECRETS_GIVEN = $true\n{lines[0]}\n"
            f"$script:SECRET_NAMES = $SECRET_NAMES\n$script:FROM_TREE = $env:FIXTURE_TREE\n{call}",
            elevated=elevated,
            fail_step=fail_step,
        )

    def test_a_restore_pulls_exactly_the_named_buckets(self) -> None:
        result = self.run_restore("Invoke-SecretRestore", ["alpha,beta"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), [POWERSHELL_SECRETS_STEPS[1]], result.stdout)

    def test_separate_words_restore_the_same_buckets(self) -> None:
        result = self.run_restore("Invoke-SecretRestore", ["alpha", "beta"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), [POWERSHELL_SECRETS_STEPS[1]], result.stdout)

    def test_a_failing_op_install_stops_before_the_restore(self) -> None:
        result = self.run_restore(
            "$script:MODE = 'secrets'\nInvoke-Mode",
            ["alpha"],
            fail_step=POWERSHELL_SECRETS_INSTALL_STEP,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.steps(), [POWERSHELL_SECRETS_INSTALL_STEP])

    def test_a_stand_up_restores_after_the_tools_step_and_before_the_github_step(self) -> None:
        result = self.run_restore("Invoke-StandUp -Kind 'host'", ["alpha"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.steps(),
            [
                *POWERSHELL_STAND_UP_PREFIX,
                POWERSHELL_SECRETS_OP_STEP,
                "restore-secrets.ps1 -Bucket alpha",
                "setup-github.ps1 -Configure",
                *POWERSHELL_AGENT_SETUP_STEPS,
            ],
            result.stdout,
        )

    def test_a_dev_stand_up_installs_no_tool_for_the_restore(self) -> None:
        result = self.run_restore("Invoke-StandUp -Kind 'dev'", ["alpha"])
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = self.steps()
        self.assertEqual(
            [step for step in steps if step.startswith("install-tools.ps1")],
            ["install-tools.ps1 -Install -Optional"],
        )
        self.assertLess(
            steps.index("install-tools.ps1 -Install -Optional"),
            steps.index("restore-secrets.ps1 -Bucket alpha"),
        )

    def test_a_stand_up_failing_at_the_restore_never_reaches_github(self) -> None:
        result = self.run_restore(
            "Invoke-StandUp -Kind 'dev'", ["alpha"], fail_step="restore-secrets.ps1 -Bucket alpha"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.steps()[-1], "restore-secrets.ps1 -Bucket alpha")
        self.assertNotIn("setup-github.ps1 -Configure", self.steps())

    def test_a_stand_up_without_secrets_runs_no_restore(self) -> None:
        result = self.run_handoff(
            "$script:FROM_TREE = $env:FIXTURE_TREE\nInvoke-StandUp -Kind 'host'"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("restore-secrets.ps1", " ".join(self.steps()))

    def resolve_secrets_mode(
        self, given: str, names: list[str], elevated: bool = False
    ) -> subprocess.CompletedProcess[str]:
        """Runs the loader's own Resolve-Mode with `-Secrets names` and `given` the other action set."""
        mark = f"$script:ACTIONS['{given}'] = $true\n" if given else ""
        quoted = ", ".join("'" + name + "'" for name in names)
        text = BOOTSTRAP_PS.read_text(encoding="utf-8")
        split: str = re.findall(r"^\$SECRET_NAMES = .*$", text, re.MULTILINE)[0]
        return self.run_handoff(
            "$script:ACTIONS = [ordered]@{ report = $false; tools = $false; host = $false; dev = $false }\n"
            f"{mark}$Secrets = @({quoted})\n{split}\n$script:SECRET_NAMES = $SECRET_NAMES\n"
            "$script:SECRETS_GIVEN = $true\nlog (Resolve-Mode)",
            elevated=elevated,
        )

    def test_secrets_alone_is_the_secrets_action(self) -> None:
        result = self.resolve_secrets_mode("", ["alpha"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1:], ["secrets"])

    def test_secrets_beside_host_or_dev_is_no_second_action(self) -> None:
        for given in ("host", "dev"):
            with self.subTest(given=given):
                result = self.resolve_secrets_mode(given, ["alpha"])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1:], [given])

    def test_secrets_beside_any_other_action_is_refused(self) -> None:
        for given in ("report", "tools"):
            with self.subTest(given=given):
                result = self.resolve_secrets_mode(given, ["alpha"])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("-Secrets runs alone or with -Host or -Dev", result.stderr)

    def test_secrets_with_a_bad_bucket_name_is_refused(self) -> None:
        for given in ("Alpha", "a_b", "-x", "alpha,-x", "a b", "alpha/beta", "al.pha"):
            with self.subTest(given=given):
                result = self.resolve_secrets_mode("", [given])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("lowercase letters, digits, and hyphens", result.stderr)

    def test_secrets_with_no_buckets_is_refused(self) -> None:
        for given in ("", ",", ",,"):
            with self.subTest(given=given):
                result = self.resolve_secrets_mode("", [given])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("-Secrets takes the buckets to restore", result.stderr)

    def test_an_elevated_secrets_run_is_refused(self) -> None:
        for given in ("", "host"):
            with self.subTest(given=given):
                result = self.resolve_secrets_mode(given, ["alpha"], elevated=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not elevated", result.stderr)

    def test_the_loader_dispatches_the_secrets_action_to_the_restore(self) -> None:
        result = self.run_restore("$script:MODE = 'secrets'\nInvoke-Mode", ["alpha,beta"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps(), list(POWERSHELL_SECRETS_STEPS), result.stdout)


def menu_functions() -> str:
    """`menu.sh` without its closing `main "$@"`, so a test can source its functions alone."""
    lines = MENU.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if lines[-1] != 'main "$@"':
        raise AssertionError(f"menu.sh no longer ends with its main call: {lines[-1]!r}")
    return "\n".join(lines[:-1]) + "\n"


@unittest.skipUnless(sys.platform == "linux", "drives the Linux menu's own functions")
class TestMenuAgentSetup(unittest.TestCase):
    """Which tree the menu's agent setup runs from, since the skills installer registers its own directory."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.functions = self.dir / "functions.sh"
        self.functions.write_text(menu_functions(), encoding="utf-8")
        self.hub = self.dir / "hub"
        script = self.hub / "host-setup" / "bootstrap.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text('#!/bin/sh\necho "host-setup/bootstrap.sh $*"\n', encoding="utf-8")
        script.chmod(0o755)

    def run_task(
        self, action: str, fetched: bool, extra: str = ""
    ) -> subprocess.CompletedProcess[str]:
        script = "\n".join(
            [
                f'source "{self.functions}"',
                f'DIR="{self.dir}"',
                f'HUB_ROOT="{self.hub}"',
                f"HUB_FETCHED={'true' if fetched else 'false'}",
                extra,
                "ensure_hub_root() { return 0; }",
                f"agent_setup_locked {action}",
            ]
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )

    def test_a_fetched_clone_hands_the_setup_to_the_bootstraps_kept_tree(self) -> None:
        """The menu removes its clone on exit, so installing from it registers a directory about to go."""
        result = self.run_task("--agent-setup", fetched=True, extra="REF=develop\nASSUME_YES=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), "host-setup/bootstrap.sh --agent-setup --ref develop --yes"
        )

    def test_a_fetched_clone_never_passes_the_menus_cache_directory_on(self) -> None:
        """The bootstrap keeps its tree under a data directory, and the menu's own directory is a cache."""
        result = self.run_task("--agent-setup", fetched=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--dir", result.stdout)

    def test_a_hub_checkout_the_menu_runs_from_is_set_up_in_place(self) -> None:
        result = self.run_task("--agent-setup", fetched=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), f"host-setup/bootstrap.sh --agent-setup --from-tree {self.hub}"
        )

    def test_the_report_reads_the_tree_the_menu_holds_whether_fetched_or_not(self) -> None:
        """The status registers nothing, so a fetched clone is read in place rather than downloaded again."""
        fetched = self.run_task("--agent-status", fetched=True, extra="REF=develop")
        self.assertEqual(
            fetched.stdout.strip(), f"host-setup/bootstrap.sh --agent-status --from-tree {self.hub}"
        )
        in_place = self.run_task("--agent-status", fetched=False)
        self.assertEqual(
            in_place.stdout.strip(),
            f"host-setup/bootstrap.sh --agent-status --from-tree {self.hub}",
        )

    def test_a_dry_run_is_passed_to_the_bootstrap(self) -> None:
        result = self.run_task("--agent-setup", fetched=False, extra="DRY_RUN=true")
        self.assertIn("--dry-run", result.stdout)


class TestMenuNumbering(unittest.TestCase):
    """The two menus list the same tasks under the same numbers, and the dispatch agrees with each listing."""

    MENU_SH = ROOT / "host-setup" / "menu.sh"
    MENU_PS = ROOT / "host-setup" / "menu.ps1"

    def listed(self, path: Path) -> dict[int, str]:
        """The `N  text` lines the menu prints, which both menus write as a quoted log call."""
        found: dict[int, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"""\s*log ["'] {0,3}(\d+)  (.+?)["']\s*$""", line)
            if match:
                found[int(match.group(1))] = match.group(2)
        return found

    def test_the_agent_setup_is_two_lines_in_each_menu(self) -> None:
        for path, report, update in (
            (self.MENU_SH, 8, 9),
            (self.MENU_PS, 10, 11),
        ):
            with self.subTest(menu=path.name):
                listed = self.listed(path)
                self.assertEqual(
                    listed[report],
                    "Report agent setup (agent tools, skills, safety kit, global rules)",
                )
                self.assertEqual(
                    listed[update],
                    "Update agent setup (agent tools, skills, safety kit, global rules)",
                )
                self.assertEqual(listed[update + 1], "Install coding-agent tools by name")
                for gone in ("Skills install status", "Install or update the fleet Skills"):
                    self.assertFalse([t for t in listed.values() if gone in t], gone)

    def test_each_menu_numbers_its_tasks_without_a_gap_or_a_repeat(self) -> None:
        for path in (self.MENU_SH, self.MENU_PS):
            with self.subTest(menu=path.name):
                numbers = sorted(self.listed(path))
                self.assertEqual(numbers, list(range(1, len(numbers) + 1)))

    def test_every_listed_number_is_dispatched(self) -> None:
        sh = self.MENU_SH.read_text(encoding="utf-8")
        ps = self.MENU_PS.read_text(encoding="utf-8")
        for number in self.listed(self.MENU_SH):
            with self.subTest(menu="menu.sh", number=number):
                self.assertRegex(sh, rf"(?m)^    {number}\)")
        for number in self.listed(self.MENU_PS):
            with self.subTest(menu="menu.ps1", number=number):
                self.assertRegex(ps, rf"(?m)^        '{number}' \{{")


class HubCleanupCases:
    """Which hub cache a menu's exit removes, the same cases for both menus.

    A session removes only the tree whose marker still records its own fetch's token. The restriction
    exists because another session sharing the directory may have fetched again since, and the tree
    is then that session's.
    """

    TOKEN = "0123456789abcdef0123456789abcdef"
    LINE_BREAK = "\n"

    dir: Path

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError

    def cleanup_body(self, token: str) -> str:
        """The menu's lines setting this session's token and running its exit cleanup."""
        raise NotImplementedError

    def fetch_body(self, refetched: bool) -> str:
        """The menu's lines fetching, and fetching again as another session where asked, then exiting.

        git is stubbed to create the clone's directory, so no case reaches the network.
        """
        raise NotImplementedError

    def make_cache(self, marker: str) -> None:
        (self.dir / "hub").mkdir()
        (self.dir / "hub" / "README.md").write_text("hub\n", encoding="utf-8")
        (self.dir / "hub.owned").write_text(marker, encoding="utf-8", newline="")

    def assert_removed(self, body: str, removed: bool) -> None:
        test = cast("unittest.TestCase", self)
        result = self.run_body(body)
        test.assertEqual(result.returncode, 0, result.stderr)
        test.assertEqual((self.dir / "hub").exists(), not removed)
        test.assertEqual((self.dir / "hub.owned").exists(), not removed)

    def assert_cleaned(self, token: str, removed: bool) -> None:
        self.assert_removed(self.cleanup_body(token), removed)

    def test_a_sessions_own_fetch_is_removed_at_its_exit(self) -> None:
        """The token the fetch writes is the one cleanup reads back."""
        self.assert_removed(self.fetch_body(refetched=False), removed=True)

    def test_a_fetch_another_session_made_since_survives_the_first_sessions_exit(self) -> None:
        self.assert_removed(self.fetch_body(refetched=True), removed=False)

    def test_the_tree_this_sessions_fetch_marked_is_removed(self) -> None:
        self.make_cache(self.TOKEN)
        self.assert_cleaned(self.TOKEN, removed=True)

    def test_a_marker_ending_in_the_line_break_its_menu_writes_still_matches(self) -> None:
        self.make_cache(f"{self.TOKEN}{self.LINE_BREAK}")
        self.assert_cleaned(self.TOKEN, removed=True)

    def test_a_tree_another_session_fetched_since_is_left_in_place(self) -> None:
        self.make_cache("fedcba9876543210fedcba9876543210")
        self.assert_cleaned(self.TOKEN, removed=False)

    def test_a_marker_recording_no_token_is_left_in_place(self) -> None:
        self.make_cache("")
        self.assert_cleaned(self.TOKEN, removed=False)

    def test_a_session_with_no_token_of_its_own_removes_nothing(self) -> None:
        self.make_cache("")
        self.assert_cleaned("", removed=False)


class TestMenuHubCleanup(HubCleanupCases, unittest.TestCase):
    """`menu.sh`'s `cleanup`, with `flock` stubbed, since its lock is covered on Linux alone."""

    def setUp(self) -> None:
        self.bash = bash_or_skip()
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scripts = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.scripts / "functions.sh").write_text(menu_functions(), encoding="utf-8", newline="\n")

    def cleanup_body(self, token: str) -> str:
        return f'HUB_FETCHED=true\nHUB_FETCH_TOKEN="{token}"\ncleanup\n'

    def fetch_body(self, refetched: bool) -> str:
        again = 'mine=$HUB_FETCH_TOKEN\nfetch_hub_locked\nHUB_FETCH_TOKEN="$mine"\n'
        return (
            'git() { mkdir -p "${!#}"; }\nfetch_hub_locked\n'
            + (again if refetched else "")
            + "cleanup\n"
        )

    def test_a_token_that_cannot_be_read_fails_the_fetch_before_it_changes_anything(self) -> None:
        """errexit is suspended inside the fetch, so a failed read would otherwise mark it empty."""
        self.make_cache(self.TOKEN)
        result = self.run_body(
            'git() { mkdir -p "${!#}"; }\nod() { return 1; }\n'
            f"HUB_FETCH_TOKEN={self.TOKEN}\nrc=0\nfetch_hub_locked || rc=$?\n"
            'printf "rc=%s token=%s\\n" "$rc" "$HUB_FETCH_TOKEN"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"rc=1 token={self.TOKEN}", result.stdout)
        self.assertIn("Could not read /dev/urandom", result.stderr)
        self.assertTrue((self.dir / "hub" / "README.md").exists())
        self.assertEqual((self.dir / "hub.owned").read_text(encoding="utf-8"), self.TOKEN)

    def test_a_tree_that_cannot_be_removed_fails_the_fetch_and_keeps_its_marker(self) -> None:
        """A clone into the surviving tree would fail, and its cleanup would then drop the marker."""
        self.make_cache(self.TOKEN)
        result = self.run_body(
            'git() { mkdir -p "${!#}"; }\nrm() { return 0; }\n'
            f"HUB_FETCH_TOKEN={self.TOKEN}\nrc=0\nfetch_hub_locked || rc=$?\n"
            'printf "rc=%s token=%s\\n" "$rc" "$HUB_FETCH_TOKEN"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"rc=1 token={self.TOKEN}", result.stdout)
        self.assertIn("Could not remove", result.stderr)
        self.assertEqual((self.dir / "hub.owned").read_text(encoding="utf-8"), self.TOKEN)

    def test_a_marker_that_cannot_be_written_fails_the_fetch_without_cloning(self) -> None:
        """A directory at the marker's name refuses the write, which errexit would not catch here."""
        (self.dir / "hub.owned").mkdir()
        result = self.run_body(
            f'git() {{ mkdir -p "${{!#}}"; }}\nHUB_FETCH_TOKEN={self.TOKEN}\nrc=0\n'
            'fetch_hub_locked || rc=$?\nprintf "rc=%s token=%s\\n" "$rc" "$HUB_FETCH_TOKEN"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"rc=1 token={self.TOKEN}", result.stdout)
        self.assertIn("Could not write", result.stderr)
        self.assertFalse((self.dir / "hub").exists())

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        script = self.scripts / "body.sh"
        script.write_text(
            f'source "{(self.scripts / "functions.sh").as_posix()}"\n'
            "flock() { return 0; }\n"
            f'DIR="{self.dir.as_posix()}"\n{body}',
            encoding="utf-8",
            newline="\n",
        )
        return subprocess.run(
            [self.bash, str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )


MENU_PS = ROOT / "host-setup" / "menu.ps1"

POWERSHELL_MENU_LOCK_HARNESS = r"""
param([string]$Menu, [string]$Dir, [string]$BodyFile)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Menu, [ref]$tokens, [ref]$errors)
$wanted = @('info', 'fail', 'Get-HubLockPath', 'Lock-Hub', 'Invoke-WithHubLock', 'Get-MarkerPath', 'Test-HubRemovable', 'Test-HubFetchedHere', 'Invoke-FetchHubLocked', 'Invoke-Cleanup', 'Get-HubRefCommit', 'Test-HubClean', 'Confirm-HubRoot')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:DIR = $Dir
$script:HUB_LOCK = $null
$script:DRY_RUN = $false
$script:KEEP = $false
$script:HUB_FETCHED = $false
$script:HUB_FETCH_TOKEN = ''
. ([scriptblock]::Create((Get-Content -Raw -LiteralPath $BodyFile)))
"""


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the Windows menu's own functions")
class TestPowerShellMenuHubLock(unittest.TestCase):
    """The lock `menu.ps1` takes over the shared hub cache, driven through its own functions."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def start(self, body: str, cache: Path | None = None) -> subprocess.Popen[str]:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        harness = directory / "harness.ps1"
        harness.write_text(POWERSHELL_MENU_LOCK_HARNESS, encoding="utf-8")
        body_file = directory / "body.ps1"
        body_file.write_text(body, encoding="utf-8")
        process = subprocess.Popen(
            [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(harness),
                "-Menu",
                str(MENU_PS),
                "-Dir",
                str(cache or self.dir),
                "-BodyFile",
                str(body_file),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self._end, process)
        return process

    @staticmethod
    def _end(process: subprocess.Popen[str]) -> None:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=60)

    def read_line(self, process: subprocess.Popen[str]) -> str:
        """The process's next stdout line, failing the case rather than hanging where none comes."""
        output = process.stdout
        assert output is not None
        lines: list[str] = []
        reader = threading.Thread(target=lambda: lines.append(output.readline()))
        reader.start()
        reader.join(timeout=60)
        if reader.is_alive():
            process.kill()
            reader.join(timeout=10)
            self.fail("no output line within 60 seconds")
        if lines == [""]:
            communicate_unless_crashed("harness", "pwsh", process)
        return lines[0].strip()

    def hold(self) -> subprocess.Popen[str]:
        """A second session holding the lock through `Invoke-WithHubLock`, until its input closes."""
        holder = self.start(
            "Invoke-WithHubLock { [Console]::Out.WriteLine('held'); [void][Console]::In.ReadLine() }"
        )
        self.assertEqual(self.read_line(holder), "held")
        return holder

    def assert_waits_then_runs(self, release: Callable[[], None]) -> None:
        waiter = self.start("Invoke-WithHubLock { [Console]::Out.WriteLine('ran') }")
        self.assertIn("Waiting for another session", self.read_line(waiter))
        release()
        stdout, stderr = communicate_unless_crashed("waiter", "pwsh", waiter)
        self.assertEqual(waiter.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "ran")

    def test_a_second_session_waits_for_the_first_and_runs_once_it_ends(self) -> None:
        holder = self.hold()

        def release() -> None:
            communicate_unless_crashed("holder", "pwsh", holder, "\n")

        self.assert_waits_then_runs(release)

    def test_a_dry_run_runs_unlocked_and_creates_no_cache_directory(self) -> None:
        cache = self.dir / "absent"
        dry = self.start(
            "$script:DRY_RUN = $true\nInvoke-WithHubLock { [Console]::Out.WriteLine('ran') }", cache
        )
        stdout, stderr = communicate_unless_crashed("harness", "pwsh", dry)
        self.assertEqual(dry.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "ran")
        self.assertFalse(cache.exists())

    def test_a_lock_that_cannot_be_opened_returns_the_failure_value_without_running(self) -> None:
        """A directory at the lock's name is a failure to open rather than a lock to wait on."""
        (self.dir / "hub.lock").mkdir()
        failed = self.start(
            "$rc = Invoke-WithHubLock -Failed 7 { [Console]::Out.WriteLine('ran') }\n"
            '[Console]::Out.WriteLine("rc=$rc")'
        )
        stdout, stderr = communicate_unless_crashed("harness", "pwsh", failed)
        self.assertEqual(failed.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "rc=7")
        self.assertIn("Could not open", stderr)

    def test_a_cache_directory_that_cannot_be_created_returns_the_failure_value(self) -> None:
        """It fails the one task rather than ending the menu's whole session.

        The refusal is stubbed, since what refuses a directory differs by platform and by account.
        """
        failed = self.start(
            "function New-Item { throw 'refused' }\n"
            "$rc = Invoke-WithHubLock -Failed 7 { [Console]::Out.WriteLine('ran') }\n"
            '[Console]::Out.WriteLine("rc=$rc")',
            self.dir / "cache",
        )
        stdout, stderr = communicate_unless_crashed("harness", "pwsh", failed)
        self.assertEqual(failed.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "rc=7")
        self.assertIn("Could not create", stderr)

    def test_a_span_already_holding_the_lock_runs_a_nested_one_without_waiting_on_itself(
        self,
    ) -> None:
        """`Invoke-FetchHub` is reached through `Confirm-HubRoot` from inside a held span."""
        nested = self.start(
            "Invoke-WithHubLock { Invoke-WithHubLock { [Console]::Out.WriteLine('inner') } }\n"
            "Invoke-WithHubLock { [Console]::Out.WriteLine('again') }"
        )
        stdout, stderr = communicate_unless_crashed("harness", "pwsh", nested)
        self.assertEqual(nested.returncode, 0, stderr)
        self.assertEqual(stdout.split(), ["inner", "again"])

    @unittest.skipUnless(sys.platform == "linux", "menu.sh's lock is a Linux flock")
    def test_a_shared_lock_menu_sh_holds_makes_this_menu_wait(self) -> None:
        """A menu.sh reader holds `flock -s`, which an exclusive flock must wait out."""
        import fcntl

        handle = (self.dir / "hub.lock").open("a", encoding="utf-8")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        self.assert_waits_then_runs(handle.close)

    @unittest.skipUnless(sys.platform == "linux", "menu.sh's lock is a Linux flock")
    def test_a_lock_this_menu_holds_refuses_menu_sh_a_shared_one(self) -> None:
        import fcntl

        holder = self.hold()
        with (self.dir / "hub.lock").open("a", encoding="utf-8") as handle:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            communicate_unless_crashed("holder", "pwsh", holder, "\n")
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the Windows menu's own functions")
class TestPowerShellMenuHubCleanup(HubCleanupCases, unittest.TestCase):
    """`menu.ps1`'s `Invoke-Cleanup`, under its real lock, its marker ending CRLF as on Windows."""

    LINE_BREAK = "\r\n"
    FETCH_SETUP = (
        "$script:HUB_REPO = 'owner/hub'\n$script:HUB_URL = 'https://example.invalid/hub'\n"
        "$script:DEFAULT_REF = 'main'\n$script:REF = 'main'\n$script:HUB_ROOT = ''\n"
        "function step { param([string]$Message) }\n"
        "function git { New-Item -ItemType Directory -Path $args[-1] -Force | Out-Null; "
        "$global:LASTEXITCODE = 0 }\n"
    )

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scripts = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.scripts / "harness.ps1").write_text(POWERSHELL_MENU_LOCK_HARNESS, encoding="utf-8")

    def cleanup_body(self, token: str) -> str:
        return f"$script:HUB_FETCHED = $true\n$script:HUB_FETCH_TOKEN = '{token}'\nInvoke-Cleanup\n"

    def fetch_body(self, refetched: bool) -> str:
        again = (
            "$mine = $script:HUB_FETCH_TOKEN\n"
            "[void](Invoke-FetchHubLocked)\n"
            "$script:HUB_FETCH_TOKEN = $mine\n"
        )
        return (
            self.FETCH_SETUP
            + "[void](Invoke-FetchHubLocked)\n"
            + (again if refetched else "")
            + "Invoke-Cleanup\n"
        )

    def test_a_tree_that_cannot_be_removed_fails_the_fetch_and_keeps_its_marker(self) -> None:
        """It fails the one task rather than ending the menu's whole session.

        The refusal is stubbed, since what holds a file open differs by platform.
        """
        self.make_cache(self.TOKEN)
        result = self.run_body(
            self.FETCH_SETUP
            + f"$script:HUB_FETCH_TOKEN = '{self.TOKEN}'\n"
            + "function Remove-Item { throw 'held' }\n"
            "$ok = Invoke-FetchHubLocked\n"
            '[Console]::Out.WriteLine("ok=$ok token=$script:HUB_FETCH_TOKEN")\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"ok=False token={self.TOKEN}")
        self.assertIn("Could not remove", result.stderr)
        self.assertEqual((self.dir / "hub.owned").read_text(encoding="utf-8"), self.TOKEN)

    def test_a_marker_that_cannot_be_written_fails_the_fetch_without_cloning(self) -> None:
        """It fails the one task rather than ending the menu's whole session.

        The refusal is stubbed, since what refuses a write differs by platform and by account.
        """
        result = self.run_body(
            self.FETCH_SETUP
            + f"$script:HUB_FETCH_TOKEN = '{self.TOKEN}'\n"
            + "function Set-Content { throw 'refused' }\n"
            "$ok = Invoke-FetchHubLocked\n"
            '[Console]::Out.WriteLine("ok=$ok token=$script:HUB_FETCH_TOKEN")\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], f"ok=False token={self.TOKEN}")
        self.assertIn("Could not write", result.stderr)
        self.assertFalse((self.dir / "hub").exists())

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        body_file = self.scripts / "body.ps1"
        body_file.write_text(body, encoding="utf-8")
        return unless_crashed(
            "harness",
            "pwsh",
            subprocess.run(
                [
                    "pwsh",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(self.scripts / "harness.ps1"),
                    "-Menu",
                    str(MENU_PS),
                    "-Dir",
                    str(self.dir),
                    "-BodyFile",
                    str(body_file),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=60,
            ),
        )


class HubRefFreshnessCases:
    """Whether a menu reuses the cached hub tree for its session's own ref, the same cases for both menus.

    Each run is one session sharing the cache directory, cloning from a local origin whose `main`
    and `develop` sit on different commits. The origin is reached through `insteadOf` so the menus' own hub URL
    resolves to it.
    """

    dir: Path
    work: Path
    env: dict[str, str]

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError

    def fetch_body(self, ref: str) -> str:
        """The menu's lines fetching the hub at the given ref."""
        raise NotImplementedError

    def check_body(self, ref: str) -> str:
        """The menu's lines confirming the cached tree for the given ref, printing which way it went.

        `fresh` where the tree is reused, and `refetched` where the menu would fetch again.
        """
        raise NotImplementedError

    def make_origin(self, root: Path) -> None:
        self.work = root / "work"
        origin = root / "origin.git"
        self.git("init", "--quiet", "--initial-branch=main", str(self.work), cwd=root)
        self.commit("main")
        self.git("checkout", "--quiet", "-b", "develop")
        self.commit("develop")
        self.git("clone", "--quiet", "--bare", str(self.work), str(origin), cwd=root)
        self.git("remote", "add", "origin", str(origin))
        self.env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{origin.as_posix()}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/ptr727/ProjectTemplate",
        }

    def git(self, *args: str, cwd: Path | None = None) -> None:
        subprocess.run(
            ["git", *args],
            cwd=cwd or self.work,
            check=True,
            capture_output=True,
            timeout=60,
        )

    def commit(self, message: str) -> None:
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            message,
        )

    def assert_check(self, ref: str, expected: str) -> None:
        test = cast("unittest.TestCase", self)
        result = self.run_body(self.check_body(ref))
        test.assertEqual(result.returncode, 0, result.stderr)
        test.assertEqual(result.stdout.strip().splitlines()[-1:], [expected], result.stderr)

    def fetch(self, ref: str) -> None:
        test = cast("unittest.TestCase", self)
        result = self.run_body(self.fetch_body(ref))
        test.assertEqual(result.returncode, 0, result.stderr)

    def test_a_tree_fetched_at_main_is_reused_by_a_main_session(self) -> None:
        self.fetch("main")
        self.assert_check("main", "fresh")

    def test_a_tree_fetched_at_another_ref_is_reused_by_a_session_on_that_ref(self) -> None:
        """Compared against main alone, it read as stale and was cloned again on every task."""
        self.fetch("develop")
        self.assert_check("develop", "fresh")

    def test_a_tree_another_session_replaced_with_main_is_stale_for_another_ref(self) -> None:
        """Compared against main alone, the session ran its next task from main without saying so."""
        self.fetch("develop")
        self.fetch("main")
        self.assert_check("develop", "refetched")

    def test_a_tree_fetched_at_another_ref_is_stale_for_a_main_session(self) -> None:
        self.fetch("develop")
        self.assert_check("main", "refetched")

    def test_a_tree_whose_ref_moved_on_origin_since_its_fetch_is_stale(self) -> None:
        self.fetch("develop")
        self.commit("develop again")
        self.git("push", "--quiet", "origin", "develop")
        self.assert_check("develop", "refetched")

    def test_a_tree_holding_an_untracked_file_is_stale_whatever_the_status_setting(self) -> None:
        """A bare status read under status.showUntrackedFiles=no prints nothing for the file."""
        self.fetch("main")
        hub = self.dir / "hub"
        self.git("config", "status.showUntrackedFiles", "no", cwd=hub)
        (hub / "stray.md").write_text("not committed\n", encoding="utf-8")
        self.assert_check("main", "refetched")


class TestMenuHubRefFreshness(HubRefFreshnessCases, unittest.TestCase):
    """`menu.sh`'s `ensure_hub_root`, with `flock` stubbed, since its lock is covered on Linux alone."""

    def setUp(self) -> None:
        self.bash = bash_or_skip()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dir = root / "cache"
        self.dir.mkdir()
        self.scripts = root / "scripts"
        self.scripts.mkdir()
        (self.scripts / "functions.sh").write_text(menu_functions(), encoding="utf-8", newline="\n")
        self.make_origin(root)

    def fetch_body(self, ref: str) -> str:
        return f"REF={ref}\nfetch_hub_locked\n"

    def check_body(self, ref: str) -> str:
        return (
            f'REF={ref}\nHUB_ROOT="$DIR/hub"\n'
            "fetch_hub() { echo refetched; return 1; }\n"
            "if ensure_hub_root; then echo fresh; fi\n"
        )

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        script = self.scripts / "body.sh"
        script.write_text(
            f'source "{(self.scripts / "functions.sh").as_posix()}"\n'
            "flock() { return 0; }\n"
            f'DIR="{self.dir.as_posix()}"\n{body}',
            encoding="utf-8",
            newline="\n",
        )
        return subprocess.run(
            [self.bash, str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=self.env,
            timeout=60,
        )


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive the Windows menu's own functions")
class TestPowerShellMenuHubRefFreshness(HubRefFreshnessCases, unittest.TestCase):
    """`menu.ps1`'s `Confirm-HubRoot`, driven through its own functions."""

    SETUP = (
        "$script:HUB_REPO = 'ptr727/ProjectTemplate'\n"
        "$script:HUB_URL = 'https://github.com/ptr727/ProjectTemplate'\n"
        "$script:DEFAULT_REF = 'main'\n$script:HUB_ROOT = ''\n"
        "function step { param([string]$Message) }\n"
    )

    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dir = root / "cache"
        self.dir.mkdir()
        self.scripts = root / "scripts"
        self.scripts.mkdir()
        (self.scripts / "harness.ps1").write_text(POWERSHELL_MENU_LOCK_HARNESS, encoding="utf-8")
        self.make_origin(root)

    def fetch_body(self, ref: str) -> str:
        return (
            self.SETUP
            + f"$script:REF = '{ref}'\n"
            + "if (-not (Invoke-FetchHubLocked)) { exit 1 }\n"
        )

    def check_body(self, ref: str) -> str:
        return (
            self.SETUP + f"$script:REF = '{ref}'\n$script:HUB_ROOT = Join-Path $script:DIR 'hub'\n"
            "function Invoke-FetchHub { [Console]::Out.WriteLine('refetched'); return $false }\n"
            "if (Confirm-HubRoot) { [Console]::Out.WriteLine('fresh') }\n"
        )

    def run_body(self, body: str) -> subprocess.CompletedProcess[str]:
        body_file = self.scripts / "body.ps1"
        body_file.write_text(body, encoding="utf-8")
        return unless_crashed(
            "harness",
            "pwsh",
            subprocess.run(
                [
                    "pwsh",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(self.scripts / "harness.ps1"),
                    "-Menu",
                    str(MENU_PS),
                    "-Dir",
                    str(self.dir),
                    "-BodyFile",
                    str(body_file),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                env=self.env,
                timeout=60,
            ),
        )


POWERSHELL_FUNCTION_HARNESS = r"""
param([string]$Script, [string]$Functions, [string]$BodyFile)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$errors)
$wanted = $Functions -split ','
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
. ([scriptblock]::Create((Get-Content -Raw -LiteralPath $BodyFile)))
"""


def run_powershell_functions(
    work: Path,
    script: Path,
    functions: list[str],
    body: str,
    env: dict[str, str] | None = None,
    timeout: int = 60,
) -> str:
    """The trimmed output of `body`, run in pwsh after `script`'s named functions are loaded on their own."""
    harness = work / "harness.ps1"
    harness.write_text(POWERSHELL_FUNCTION_HARNESS, encoding="utf-8")
    body_file = work / "body.ps1"
    body_file.write_text(body, encoding="utf-8")
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(harness),
            "-Script",
            str(script),
            "-Functions",
            ",".join(functions),
            "-BodyFile",
            str(body_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env={**os.environ, **(env or {})},
        timeout=timeout,
    )
    if result.returncode != 0:
        raise AssertionError(failure_message("harness", "pwsh", result))
    return result.stdout.strip()


RESOLVE_PWSH_BODY = r"""
$env:PATH = $env:FIXTURE_PATH
$env:ProgramFiles = $env:FIXTURE_PROGRAM_FILES
Remove-Item -LiteralPath 'Env:ProgramFiles(x86)' -ErrorAction SilentlyContinue
$env:LOCALAPPDATA = $env:FIXTURE_LOCAL
$found = Resolve-Pwsh
if ($null -eq $found) { 'NONE' } else { "FOUND=$found" }
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the loader's and the menu's own functions"
)
class TestPowerShellResolvePwsh(unittest.TestCase):
    """`Resolve-Pwsh` in `bootstrap.ps1` and `menu.ps1`, each run as its own function against a scratch host.

    The body sets Path to only an empty directory, so `Get-Command pwsh` finds nothing. Every case
    therefore reads the fallback candidates. An empty file stands in for the MSIX build's alias, and
    `Test-Path` sees it just as it sees the real reparse point.

    Each variable the function reads is set inside pwsh after start-up, not handed down in the
    environment. Windows sets ProgramFiles afresh for every process it starts. Pwsh 7 also puts
    its own folder on Path as it starts, where Windows PowerShell 5.1, which runs this function
    for real, does not.
    """

    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.empty_path = self.work / "path"
        self.empty_path.mkdir()
        self.program_files = self.work / "program-files"
        self.program_files.mkdir()
        self.local = self.work / "local"
        self.alias = self.local / "Microsoft" / "WindowsApps" / "pwsh.exe"

    def resolve(self, script: Path) -> str:
        """The body's one line of output for `script`."""
        return run_powershell_functions(
            self.work,
            script,
            ["Resolve-Pwsh"],
            RESOLVE_PWSH_BODY,
            env={
                "FIXTURE_PATH": str(self.empty_path),
                "FIXTURE_PROGRAM_FILES": str(self.program_files),
                "FIXTURE_LOCAL": str(self.local),
            },
        )

    def assert_found(self, output: str, expected: Path) -> None:
        """Compares the found path with separators made alike, since pwsh off Windows keeps the backslashes it joined."""
        self.assertTrue(output.startswith("FOUND="), output)
        self.assertEqual(output.removeprefix("FOUND=").replace("\\", "/"), expected.as_posix())

    def make_alias(self) -> None:
        self.alias.parent.mkdir(parents=True)
        self.alias.write_bytes(b"")

    def test_the_msix_alias_is_found_when_the_path_omits_it(self) -> None:
        self.make_alias()
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                self.assert_found(self.resolve(script), self.alias)

    def test_a_program_files_install_is_still_found_before_the_alias(self) -> None:
        self.make_alias()
        installed = self.program_files / "PowerShell" / "7" / "pwsh.exe"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(b"")
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                self.assert_found(self.resolve(script), installed)

    def test_an_alias_folder_without_pwsh_finds_nothing(self) -> None:
        self.alias.parent.mkdir(parents=True)
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                self.assertEqual(self.resolve(script), "NONE")


RESOLVE_WINGET_BODY = r"""
$env:PATH = $env:FIXTURE_PATH
$env:LOCALAPPDATA = $env:FIXTURE_LOCAL
if ($env:FIXTURE_WINGET_FOUND) { function winget { } }
$found = Resolve-Winget
if ($null -eq $found) { 'NONE' } else { "FOUND=$found" }
"PATH=$env:PATH"
"""

WINGET_SCRIPTS = (
    BOOTSTRAP_PS,
    MENU_PS,
    ROOT / "host-setup" / "windows" / "upgrade-host.ps1",
    ROOT / "host-setup" / "windows" / "install-tools.ps1",
)


@unittest.skipUnless(shutil.which("pwsh"), "needs pwsh to drive each script's own function")
class TestPowerShellResolveWinget(unittest.TestCase):
    """`Resolve-Winget` in each script that runs winget, run as its own function.

    winget is an app execution alias in WindowsApps, like the MSIX build's pwsh. The body sets
    PATH to only an empty directory inside pwsh, so `Get-Command winget` finds nothing unless a
    case defines a winget function. An empty file stands in for the alias. Every case also checks
    that PATH is left as it was.
    """

    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.empty_path = self.work / "path"
        self.empty_path.mkdir()
        self.local = self.work / "local"
        self.alias = self.local / "Microsoft" / "WindowsApps" / "winget.exe"

    def resolve(self, script: Path, found: bool = False) -> list[str]:
        output = run_powershell_functions(
            self.work,
            script,
            ["Resolve-Winget"],
            RESOLVE_WINGET_BODY,
            env={
                "FIXTURE_PATH": str(self.empty_path),
                "FIXTURE_LOCAL": str(self.local),
                "FIXTURE_WINGET_FOUND": "1" if found else "",
            },
        )
        return output.replace("\\", "/").splitlines()

    def make_alias(self) -> None:
        self.alias.parent.mkdir(parents=True)
        self.alias.write_bytes(b"")

    def test_the_alias_is_returned_where_winget_is_not_on_path(self) -> None:
        self.make_alias()
        for script in WINGET_SCRIPTS:
            with self.subTest(script=script.name):
                self.assertEqual(
                    self.resolve(script),
                    [f"FOUND={self.alias.as_posix()}", f"PATH={self.empty_path.as_posix()}"],
                )

    def test_winget_on_path_is_called_by_name(self) -> None:
        self.make_alias()
        for script in WINGET_SCRIPTS:
            with self.subTest(script=script.name):
                self.assertEqual(
                    self.resolve(script, found=True),
                    ["FOUND=winget", f"PATH={self.empty_path.as_posix()}"],
                )

    def test_nothing_is_returned_where_the_alias_is_absent(self) -> None:
        self.alias.parent.mkdir(parents=True)
        for script in WINGET_SCRIPTS:
            with self.subTest(script=script.name):
                self.assertEqual(
                    self.resolve(script), ["NONE", f"PATH={self.empty_path.as_posix()}"]
                )


HOST_SUPPORTED_BODY = r"""
function info { param([string]$Message) Write-Host "INFO $Message" }
function die { param([string]$Message) throw "DIE $Message" }
function Hide-Home { param([string]$Path) "HIDDEN:$Path" }
$JSON_OUTPUT = [bool]$env:FIXTURE_JSON
function Resolve-Winget { if ($env:FIXTURE_ON_PATH) { 'winget' } else { 'Fake-Winget' } }
function Fake-Winget { 'FAKE ' + ($args -join ' ') }
if ($env:FIXTURE_ON_PATH) { function winget { 'ON PATH ' + ($args -join ' ') } }
$WINGET = 'winget'
Test-HostSupported
winget --version
"ALIAS=$([bool](Get-Alias winget -ErrorAction SilentlyContinue))"
"WINGET=$WINGET"
"""


@unittest.skipUnless(
    shutil.which("pwsh") and os.name == "nt", "Test-HostSupported reads the Windows identity"
)
class TestPowerShellHostSupportedWinget(unittest.TestCase):
    """`Test-HostSupported` in upgrade-host.ps1 and install-tools.ps1 calls winget where `Resolve-Winget` found it."""

    def test_a_json_report_keeps_the_winget_line_for_its_notes(self) -> None:
        script = WINGET_SCRIPTS[3]
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lines = run_powershell_functions(
            work,
            script,
            ["Test-HostSupported"],
            HOST_SUPPORTED_BODY + '"NOTE=$WINGET_NOTE"\n',
            env={"FIXTURE_JSON": "1"},
        ).splitlines()
        self.assertEqual([line for line in lines if line.startswith("INFO ")], [])
        self.assertTrue(
            lines[-1].startswith("NOTE=winget is reached through HIDDEN:Fake-Winget, "), lines
        )

    def test_a_winget_on_path_sets_no_alias_and_prints_nothing(self) -> None:
        for script in WINGET_SCRIPTS[2:]:
            with self.subTest(script=script.name):
                work = Path(self.enterContext(tempfile.TemporaryDirectory()))
                lines = run_powershell_functions(
                    work,
                    script,
                    ["Test-HostSupported"],
                    HOST_SUPPORTED_BODY,
                    env={"FIXTURE_ON_PATH": "1"},
                ).splitlines()
                self.assertEqual(lines, ["ON PATH --version", "ALIAS=False", "WINGET=winget"])

    def test_a_winget_found_off_path_answers_to_its_name_for_the_rest_of_the_run(self) -> None:
        for script in WINGET_SCRIPTS[2:]:
            with self.subTest(script=script.name):
                shown = (
                    "HIDDEN:Fake-Winget" if script.name == "install-tools.ps1" else "Fake-Winget"
                )
                work = Path(self.enterContext(tempfile.TemporaryDirectory()))
                lines = run_powershell_functions(
                    work, script, ["Test-HostSupported"], HOST_SUPPORTED_BODY
                ).splitlines()
                self.assertIn("FAKE --version", lines)
                self.assertEqual(
                    len(
                        [
                            line
                            for line in lines
                            if line.startswith(f"INFO winget is reached through {shown}, ")
                            and line.endswith("needs that directory on Path.")
                        ]
                    ),
                    1,
                )
                expected = (
                    "WINGET=Fake-Winget" if script.name == "upgrade-host.ps1" else "WINGET=winget"
                )
                self.assertEqual(lines[-1], expected)


INSTALL_PWSH_BODY = r"""
$foundOnCheck = [int]$env:FIXTURE_FOUND_ON_CHECK
$wingetExit = [int]$env:FIXTURE_WINGET_EXIT
$script:CHECKS = 0
$script:SLEPT = 0
$script:NOW = [datetime]'2026-01-01T00:00:00'
function step { param([string]$Message) }
function die { param([string]$Message) throw "DIE $Message" }
$script:INFOS = 0
function info { param([string]$Message) if ($Message -like 'winget is reached through Fake-Winget*') { $script:INFOS++ } }
function Resolve-Winget { if ($env:FIXTURE_NO_WINGET) { return $null } if ($env:FIXTURE_ON_PATH) { return 'winget' } return 'Fake-Winget' }
function winget { $global:LASTEXITCODE = $wingetExit }
function Fake-Winget { $global:LASTEXITCODE = $wingetExit }
function Get-Date { $script:NOW }
function Start-Sleep { param([int]$Seconds) $script:SLEPT += $Seconds; $script:NOW = $script:NOW.AddSeconds($Seconds) }
function Resolve-Pwsh {
    $script:CHECKS++
    if ($foundOnCheck -gt 0 -and $script:CHECKS -ge $foundOnCheck) { return 'C:\found\pwsh.exe' }
    return $null
}
try { $found = Install-Pwsh; $outcome = "FOUND=$found" } catch { $outcome = "$_" }
"$outcome|checks=$($script:CHECKS)|slept=$($script:SLEPT)"
"infos=$($script:INFOS)"
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the loader's and the menu's own functions"
)
class TestPowerShellInstallPwsh(unittest.TestCase):
    """`Install-Pwsh` in `bootstrap.ps1` and `menu.ps1`, each run as its own function with winget and the clock stood in for.

    Winget can return while the MSIX it installed is still registering, so the alias may appear
    only after a few checks. Sleeping moves the stand-in clock, so no case waits in real time.
    """

    def install(
        self,
        script: Path,
        found_on_check: int,
        winget_exit: int = 0,
        winget: bool = True,
        on_path: bool = False,
    ) -> str:
        """The body's one line for `script`, with pwsh found on that check, or never where it is 0."""
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = run_powershell_functions(
            work,
            script,
            ["Install-Pwsh"],
            INSTALL_PWSH_BODY,
            env={
                "FIXTURE_FOUND_ON_CHECK": str(found_on_check),
                "FIXTURE_WINGET_EXIT": str(winget_exit),
                "FIXTURE_NO_WINGET": "" if winget else "1",
                "FIXTURE_ON_PATH": "1" if on_path else "",
            },
        )
        lines = output.splitlines()
        self.infos = lines[-1]
        return lines[0]

    def test_a_pwsh_that_registers_after_winget_returns_is_waited_for(self) -> None:
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                self.assertEqual(
                    self.install(script, 3), "FOUND=C:\\found\\pwsh.exe|checks=3|slept=4"
                )

    def test_a_pwsh_that_never_registers_stops_the_run_after_the_wait(self) -> None:
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                outcome, checks, slept = self.install(script, 0).split("|")
                self.assertTrue(
                    outcome.startswith("DIE winget exited 0 installing PowerShell 7"), outcome
                )
                self.assertEqual((checks, slept), ("checks=31", "slept=60"))

    def test_a_failed_winget_install_is_not_waited_on(self) -> None:
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                outcome, checks, slept = self.install(script, 0, winget_exit=1).split("|")
                self.assertTrue(outcome.startswith("DIE winget exited 1 installing"), outcome)
                self.assertEqual((checks, slept), ("checks=1", "slept=0"))

    def test_no_winget_at_all_stops_before_installing(self) -> None:
        for script in (BOOTSTRAP_PS, MENU_PS):
            with self.subTest(script=script.name):
                outcome, checks, slept = self.install(script, 0, winget=False).split("|")
                self.assertTrue(
                    outcome.startswith("DIE pwsh (PowerShell 7) is not installed"), outcome
                )
                self.assertEqual((checks, slept), ("checks=0", "slept=0"))

    def test_the_winget_line_prints_only_where_winget_is_off_path(self) -> None:
        for script in (BOOTSTRAP_PS, MENU_PS):
            for on_path, expected in ((False, "infos=1"), (True, "infos=0")):
                with self.subTest(script=script.name, on_path=on_path):
                    self.assertEqual(
                        self.install(script, 3, on_path=on_path),
                        "FOUND=C:\\found\\pwsh.exe|checks=3|slept=4",
                    )
                    self.assertEqual(self.infos, expected)


@unittest.skipIf(sys.platform == "win32", "Windows does not end a process by a signal")
class TestPowerShellCrashIsNamed(unittest.TestCase):
    def test_the_function_harness_names_a_signal_death_as_a_crash_of_pwsh(self) -> None:
        real_run = subprocess.run

        def killed(command: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
            child = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
            return real_run([sys.executable, "-c", child], **options)

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(subprocess, "run", killed),
            self.assertRaisesRegex(AssertionError, r"pwsh crashed, killed by SIGKILL \(-9\)"),
        ):
            run_powershell_functions(Path(directory), BOOTSTRAP_PS, [], "")

    def test_a_running_session_names_a_signal_death_as_a_crash_of_pwsh(self) -> None:
        child = "import os, signal; input(); os.kill(os.getpid(), signal.SIGKILL)"
        process = subprocess.Popen(
            [sys.executable, "-c", child],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        with self.assertRaisesRegex(AssertionError, r"pwsh crashed, killed by SIGKILL \(-9\)"):
            communicate_unless_crashed("holder", "pwsh", process, "\n")


class TestHarness(unittest.TestCase):
    def test_this_module_collects_a_plausible_number_of_cases(self) -> None:
        """A module whose cases fail to load still reports OK, which is a pass proving nothing."""
        loaded = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
        self.assertGreaterEqual(loaded.countTestCases(), 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
