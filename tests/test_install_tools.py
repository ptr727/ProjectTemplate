#!/usr/bin/env python3
"""Tests for the host tool installers' JSON report, on both platforms.

The JSON report exists so a program can read what the table tells a person.
Its contract is therefore the shape a program parses:

- every field present on every row
- a version that was not read is written as null
- each note filed under the tool that raised it

Each installer's report is driven through its own functions with the host reads stubbed.
This is because a real report reads the host it runs on.

Run as `python3 tests/test_install_tools.py`, or under `python3 -m unittest discover -s tests`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import no_live_gh  # noqa: F401
from sdk_baseline import baseline_line

ROOT = Path(__file__).resolve().parent.parent
LINUX_INSTALLER = ROOT / "host-setup" / "linux" / "install-tools.sh"
WINDOWS_INSTALLER = ROOT / "host-setup" / "windows" / "install-tools.ps1"
WINDOWS_UPGRADER = ROOT / "host-setup" / "windows" / "upgrade-host.ps1"

AWKWARD = 'a "quoted" back\\slash\ttab\nnewline\rreturn \x01\x1f \u00e9 end'


def linux_functions() -> str:
    """`install-tools.sh` without its closing `main "$@"`, so a test can source its functions alone."""
    lines = LINUX_INSTALLER.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if lines[-1] != 'main "$@"':
        raise AssertionError(f"install-tools.sh no longer ends with its main call: {lines[-1]!r}")
    return "\n".join(lines[:-1]) + "\n"


class LinuxFunctionsCase(unittest.TestCase):
    """A case that sources the Linux installer's functions into a fresh bash for each body it runs."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.functions = self.dir / "functions.sh"
        self.functions.write_text(linux_functions(), encoding="utf-8")
        # A case that reaches one of these without a stub of its own fails rather than reach the host.
        self.guard = self.dir / "guard"
        self.guard.mkdir()
        for name in ("sudo", "apt-get", "curl", "gpg"):
            program = self.guard / name
            program.write_text(f"#!/bin/sh\necho 'live {name} refused' >&2\nexit 97\n", "utf-8")
            program.chmod(0o755)

    def redirect_sources_dir(self, name: str, files: list[str]) -> Path:
        """Point the sourced copy's readonly SOURCES_DIR at a fresh directory holding `files`."""
        sources = self.dir / name
        sources.mkdir()
        for file in files:
            (sources / file).write_text("", encoding="utf-8")
        text = linux_functions()
        old = 'readonly SOURCES_DIR="/etc/apt/sources.list.d"'
        if old not in text:
            raise AssertionError("install-tools.sh no longer declares SOURCES_DIR as expected")
        self.functions.write_text(
            text.replace(old, f'readonly SOURCES_DIR="{sources}"'), encoding="utf-8"
        )
        return sources

    def run_bash(self, body: str, argument: str = "") -> subprocess.CompletedProcess[str]:
        script = f'source "{self.functions}"\n{body}\n'
        return subprocess.run(
            ["bash", "-c", script, "bash", argument],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
            env={**os.environ, "PATH": f"{self.guard}{os.pathsep}{os.environ['PATH']}"},
        )


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxJsonReport(LinuxFunctionsCase):
    """`install-tools.sh --json`, driven through the script's own functions."""

    def test_json_string_round_trips_every_escaped_character(self) -> None:
        result = self.run_bash('json_string "$1"', AWKWARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), AWKWARD)

    def test_report_writes_each_row_and_files_each_note(self) -> None:
        body = f"""
host_path=$PATH
PATH="{self.dir}/empty"
JSON_OUTPUT=true
SELECTED=(jq extra)
REPO_PACKAGES[extra]=extra-package
jq_version() {{ :; }}
jq_target() {{ printf '1.8.2'; }}
apt_installed_version() {{ printf '2.0'; }}
apt_candidate_version() {{ printf '2.0'; }}
tool_note() {{ note "$1" "$AWKWARD"; }}
AWKWARD=$1
report
PATH=$host_path
"""
        result = self.run_bash(body, AWKWARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        report: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(report["schema"], 3)
        self.assertEqual(report["platform"], "linux")
        self.assertEqual(
            report["tools"],
            [
                {
                    "tool": "jq",
                    "installed": None,
                    "available": "1.8.2",
                    "source": "jqlang/jq",
                    "mechanism": "binary",
                    "status": "missing",
                    "notes": [AWKWARD],
                },
                {
                    "tool": "extra",
                    "installed": "2.0",
                    "available": "2.0",
                    "source": "apt:extra-package",
                    "mechanism": "apt",
                    "status": "current",
                    "notes": [],
                },
            ],
        )
        self.assertEqual(len(report["notes"]), 1)
        self.assertIn("curl is not installed", report["notes"][0])

    def test_bin_dir_joins_a_path_that_leaves_it_out(self) -> None:
        result = self.run_bash('PATH=/usr/bin:/bin\nensure_bin_dir_on_path\nprintf "%s" "$PATH"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "/usr/local/bin:/usr/bin:/bin")

    def test_bin_dir_joins_an_empty_path_without_a_trailing_separator(self) -> None:
        result = self.run_bash(
            'host_path=$PATH\nPATH=""\nensure_bin_dir_on_path\nresult=$PATH\nPATH=$host_path\nprintf "%s" "$result"'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "/usr/local/bin")

    def test_a_path_naming_bin_dir_keeps_its_order_and_its_real_shadow(self) -> None:
        bin_dir = self.dir / "shadow"
        bin_dir.mkdir()
        tool = bin_dir / "sometool"
        tool.write_text("#!/bin/sh\n", encoding="utf-8")
        tool.chmod(0o755)
        body = f"""PATH="{bin_dir}:/usr/bin:/usr/local/bin/:/bin"
before=$PATH
ensure_bin_dir_on_path
[[ $PATH == "$before" ]] || {{ echo "changed: $PATH"; exit 1; }}
tool_shadow_path sometool"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{bin_dir}/sometool")

    def test_bin_dir_spelled_differently_is_still_on_the_path(self) -> None:
        body = 'PATH="/usr//local/./bin:/usr/bin"\nbefore=$PATH\nensure_bin_dir_on_path\n[[ $PATH == "$before" ]] && printf same'
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "same")

    def test_main_puts_bin_dir_on_the_path_before_reporting(self) -> None:
        body = """parse_args() { :; }
load_repo_tools() { :; }
resolve_selection() { :; }
detect_host() { :; }
report() { printf '%s' "$PATH"; }
host_path=$PATH
PATH=/usr/bin:/bin
main"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "/usr/local/bin:/usr/bin:/bin")

    def test_minimal_path_reports_no_shadow_for_a_distro_copy(self) -> None:
        distro = self.dir / "distro"
        distro.mkdir()
        tool = distro / "sometool"
        tool.write_text("#!/bin/sh\n", encoding="utf-8")
        tool.chmod(0o755)
        body = (
            f'host_path=$PATH\nPATH="{distro}"\nensure_bin_dir_on_path\n'
            'result=$(tool_shadow_path sometool)\nPATH=$host_path\nprintf "%s" "$result"'
        )
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_json_string_drops_bytes_that_are_not_utf8(self) -> None:
        never_valid = b"\xff"
        above_the_last_code_point = b"\xf4\x90\x80\x80"
        overlong = b"\xe0\x80\x80"
        surrogate = b"\xed\xa0\x80"
        truncated = b"\xe2\x82"
        lead_before_ascii = b"\xc3"
        malformed = (
            b"a"
            + never_valid
            + above_the_last_code_point
            + overlong
            + surrogate
            + lead_before_ascii
            + "b\u00e9\U0001f600".encode()
            + truncated
        )
        for locale in ("C", "C.UTF-8"):
            with self.subTest(locale=locale):
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        f'source "{self.functions}"\njson_string "$1"',
                        "bash",
                        malformed,
                    ],
                    capture_output=True,
                    check=False,
                    timeout=30,
                    env={"PATH": os.environ["PATH"], "LC_ALL": locale},
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"")
                self.assertTrue(result.stdout.isascii(), result.stdout)
                self.assertEqual(json.loads(result.stdout), "ab\u00e9\U0001f600")

    def test_docker_inside_wsl_names_docker_desktop_as_its_mechanism(self) -> None:
        for is_wsl, expected in (("true", "docker-desktop"), ("false", "apt")):
            with self.subTest(is_wsl=is_wsl):
                result = self.run_bash(f"IS_WSL={is_wsl}\ntool_mechanism docker")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_selection_naming_a_tool_other_than_the_last_succeeds(self) -> None:
        result = self.run_bash('REQUESTED=(jq)\nresolve_selection\nprintf "%s\\n" "${SELECTED[@]}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "jq\n")

    def test_note_paths_under_home_are_written_with_a_tilde(self) -> None:
        body = """
HOME=/srv/example-user
JSON_OUTPUT=true
SELECTED=(jq)
tool_shadow_path() { printf '/srv/example-user/.local/bin/%s' "$1"; }
path_is_unowned() { return 0; }
managed_copy_stands_alone() { return 0; }
jq_version() { :; }
jq_target() { :; }
report
"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("/srv/example-user", result.stdout)
        notes: list[str] = json.loads(result.stdout)["tools"][0]["notes"]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("~/.local/bin/jq "), notes[0])
        self.assertIn("rm ~/.local/bin/jq", notes[0])

    def test_hide_home_only_rewrites_a_whole_leading_home_component(self) -> None:
        cases = {
            "/srv/example-user": "~",
            "/srv/example-user/bin": "~/bin",
            "/srv/example-user2/bin": "/srv/example-user2/bin",
            "/usr/local/bin": "/usr/local/bin",
            "": "",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                result = self.run_bash('HOME=/srv/example-user\nhide_home "$1"', path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)

    def test_report_with_no_rows_is_still_an_object(self) -> None:
        result = self.run_bash("JSON_OUTPUT=true\nSELECTED=()\nreport")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["tools"], [])

    def test_json_is_refused_beside_another_action(self) -> None:
        for action in ("--install", "--upgrade", "--list", "--sudo-timestamp"):
            with self.subTest(action=action):
                result = subprocess.run(
                    [str(LINUX_INSTALLER), action, "--json"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 64)
                self.assertIn("--json", result.stderr)
                self.assertEqual(result.stdout, "")


DPKG_QUERY_STUB = r"""#!/bin/sh
format=$2
line=$(grep "^$3 " "$DPKG_TABLE") || exit 1
set -- $line
case $format in
*Status-Want*) printf '%s' "$2" ;;
*Status-Status*) printf '%s' "$3" ;;
*) printf '%s ok %s' "$2" "$3" ;;
esac
"""


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxHeldPackages(LinuxFunctionsCase):
    """A held package reads as installed, and a held Docker conflict is reported rather than removed.

    The stub dpkg-query answers each status field a format names from a table of `package want status` lines.
    A definition reading the wrong field therefore reads the wrong answer.
    """

    def setUp(self) -> None:
        super().setUp()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        stub = self.bin / "dpkg-query"
        stub.write_text(DPKG_QUERY_STUB, encoding="ascii")
        stub.chmod(0o755)
        self.table = self.dir / "dpkg-table"

    def run_with_table(self, rows: str, body: str) -> subprocess.CompletedProcess[str]:
        self.table.write_text(rows, encoding="ascii")
        script = f'source "{self.functions}"\nPATH="{self.bin}:$PATH"\n{body}\n'
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
            env={**os.environ, "DPKG_TABLE": str(self.table)},
        )

    def docker_conflicts(self, rows: str) -> subprocess.CompletedProcess[str]:
        """Run docker_install up to the point past its conflict removal, recording each root command."""
        body = """IS_WSL=false
CODENAME=trixie
run_root() { printf 'ROOT %s\\n' "$*"; }
ensure_prerequisites() { :; }
register_apt_source() { :; }
apt_refresh() { :; }
apt_lists_hold() { :; }
apt_install() { printf 'PAST REMOVAL\\n'; exit 0; }
if docker_install; then printf 'RC 0\\n'; else printf 'RC %s\\n' "$?"; fi"""
        return self.run_with_table(rows, body)

    def test_a_held_package_reads_as_installed_and_is_not_planned(self) -> None:
        rows = "less hold installed\njq install installed\ngone deinstall config-files\n"
        result = self.run_with_table(rows, "apt_missing less jq gone absent")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["gone", "absent"])

    def test_a_held_conflict_is_reported_and_nothing_is_removed(self) -> None:
        result = self.docker_conflicts("runc hold installed\ndocker.io install installed\n")
        self.assertEqual(result.stdout.splitlines(), ["RC 1"])
        self.assertIn("runc are held", result.stderr)
        self.assertIn("apt-mark unhold runc", result.stderr)

    def test_an_unheld_conflict_is_removed(self) -> None:
        result = self.docker_conflicts("docker.io install installed\nrunc install installed\n")
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "  Removing 2 conflicting package(s): docker.io runc",
                "ROOT apt-get remove -y docker.io runc",
                "PAST REMOVAL",
            ],
        )


APT_UPDATE = "apt-get update -o APT::Update::Error-Mode=any"

APT_RETRY_STUB = """declare -A SEEN=()
run_root() {
    printf '%s\\n' "$*" >>"$CALLS"
    local sub=$2
    SEEN[$sub]=$((${SEEN[$sub]:-0} + 1))
    local fails="FAIL_$sub"
    [[ " ${!fails:-} " == *" ${SEEN[$sub]} "* ]] && return 100
    return 0
}
sleep() { printf 'sleep %s\\n' "$*" >>"$CALLS"; }
"""


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxAptRetry(LinuxFunctionsCase):
    """An unattended run retries a failed apt-get list read or install once, after a wait and a fresh list read.

    The stub records each root command and each sleep.
    It fails the nth call of an apt-get subcommand where FAIL_<subcommand> names n.
    The tool installers call these helpers with errexit off, so each body calls them the same way.
    A failure must then come back as a status rather than relying on errexit to stop the run.
    """

    def run_apt(
        self, call: str, *, assume_yes: bool = True, fail: dict[str, str] | None = None
    ) -> tuple[int, list[str]]:
        """Run one helper call against the stub, returning its status and the commands it ran."""
        calls = self.dir / "calls"
        failures = "\n".join(f"FAIL_{sub}='{nth}'" for sub, nth in (fail or {}).items())
        body = f"""CALLS="{calls}"
ASSUME_YES={"true" if assume_yes else "false"}
MODE=upgrade
{APT_RETRY_STUB}{failures}
status=0
{call} || status=$?
printf 'STATUS %s\\n' "$status"
"""
        result = self.run_bash(body)
        lines = result.stdout.splitlines()
        status = [line for line in lines if line.startswith("STATUS ")]
        self.assertEqual(len(status), 1, result.stdout + result.stderr)
        recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
        return int(status[0].split()[1]), recorded

    def test_an_unattended_install_that_fails_once_reads_the_lists_again_and_succeeds(
        self,
    ) -> None:
        status, calls = self.run_apt("apt_install jq", fail={"install": "1"})
        self.assertEqual(status, 0)
        self.assertEqual(
            calls,
            [
                APT_UPDATE,
                "apt-get install -y jq",
                "sleep 90",
                APT_UPDATE,
                "apt-get install -y jq",
            ],
        )

    def test_an_unattended_install_that_fails_twice_returns_apt_s_status(self) -> None:
        status, calls = self.run_apt("apt_install jq", fail={"install": "1 2"})
        self.assertEqual(status, 100)
        self.assertEqual(
            calls,
            [
                APT_UPDATE,
                "apt-get install -y jq",
                "sleep 90",
                APT_UPDATE,
                "apt-get install -y jq",
            ],
        )

    def test_a_failed_list_read_inside_the_retry_returns_without_installing_again(
        self,
    ) -> None:
        status, calls = self.run_apt("apt_install jq", fail={"install": "1", "update": "2"})
        self.assertEqual(status, 100)
        self.assertEqual(calls, [APT_UPDATE, "apt-get install -y jq", "sleep 90", APT_UPDATE])

    def test_an_unattended_list_read_that_fails_once_is_retried_alone(self) -> None:
        status, calls = self.run_apt(
            'apt_refresh && printf "REFRESHED %s\\n" "$APT_REFRESHED" >>"$CALLS"',
            fail={"update": "1"},
        )
        self.assertEqual(status, 0)
        self.assertEqual(calls, [APT_UPDATE, "sleep 90", APT_UPDATE, "REFRESHED true"])

    def test_a_list_read_that_fails_twice_is_read_once_and_each_tool_carries_on(self) -> None:
        status, calls = self.run_apt(
            'apt_install jq && apt_install rg && printf "LISTS %s\\n" "$APT_LISTS_FAILED" >>"$CALLS"',
            fail={"update": "1 2"},
        )
        self.assertEqual(status, 0)
        self.assertEqual(
            calls,
            [
                APT_UPDATE,
                "sleep 90",
                APT_UPDATE,
                "apt-get install -y jq",
                "apt-get install -y rg",
                "LISTS true",
            ],
        )

    def test_a_list_read_that_fails_twice_fails_the_run_and_names_it(self) -> None:
        status, calls = self.run_apt(
            """warn() { printf 'WARN %s\\n' "$*" >>"$CALLS"; }
SELECTED=()
ensure_prerequisites() { apt_refresh; }
apply""",
            fail={"update": "1 2"},
        )
        self.assertEqual(status, 1)
        commands = [line for line in calls if not line.startswith("WARN ")]
        self.assertEqual(commands, [APT_UPDATE, "sleep 90", APT_UPDATE])
        self.assertEqual(calls[-1], "WARN Failed: apt-get update")

    def test_a_later_list_read_that_succeeds_clears_the_failure(self) -> None:
        for call, fail, tail in [
            (
                "apt_install jq",
                {"update": "1 2", "install": "1"},
                ["apt-get install -y jq", "sleep 90", APT_UPDATE, "apt-get install -y jq"],
            ),
            ("apt_refresh; APT_DIRTY=true; apt_refresh", {"update": "1 2"}, [APT_UPDATE]),
        ]:
            with self.subTest(call=call):
                (self.dir / "calls").unlink(missing_ok=True)
                status, calls = self.run_apt(
                    f"""SELECTED=()
ensure_prerequisites() {{ {call}; }}
apply""",
                    fail=fail,
                )
                self.assertEqual(status, 0)
                self.assertEqual(calls[:3], [APT_UPDATE, "sleep 90", APT_UPDATE])
                self.assertEqual(calls[3:], tail)

    def test_an_attended_list_read_failure_is_not_retried_and_fails_the_run(self) -> None:
        status, calls = self.run_apt(
            """warn() { printf 'WARN %s\\n' "$*" >>"$CALLS"; }
confirm() { return 0; }
SELECTED=()
ensure_prerequisites() { apt_install jq; }
apply""",
            assume_yes=False,
            fail={"update": "1"},
        )
        self.assertEqual(status, 1)
        commands = [line for line in calls if not line.startswith("WARN ")]
        self.assertEqual(commands, [APT_UPDATE, "apt-get install -y jq"])
        self.assertEqual(calls[-1], "WARN Failed: apt-get update")

    def test_a_prerequisite_install_that_fails_twice_ends_the_run_with_apt_s_status(
        self,
    ) -> None:
        calls = self.dir / "calls"
        result = self.run_bash(
            f"""CALLS="{calls}"
ASSUME_YES=true
MODE=upgrade
{APT_RETRY_STUB}FAIL_install='1 2'
apt_missing() {{ printf 'curl\\n'; }}
SELECTED=()
apply
printf 'AFTER\\n' >>"$CALLS"
"""
        )
        self.assertEqual(result.returncode, 100, result.stderr)
        self.assertNotIn("AFTER", calls.read_text(encoding="utf-8").splitlines())

    def test_a_tool_whose_runtime_install_fails_stops_before_its_own_install(self) -> None:
        status, calls = self.run_apt(
            """git_restore_mtime_fetch() { printf 'FETCH\\n' >>"$CALLS"; }
git_restore_mtime_install""",
            fail={"install": "1 2"},
        )
        self.assertEqual(status, 1)
        self.assertNotIn("FETCH", calls)

    def test_both_scripts_wait_the_same_time_before_a_retry(self) -> None:
        """The README states one wait for both scripts, and each carries its own copy of it."""
        upgrader = ROOT / "host-setup" / "linux" / "upgrade-host.sh"
        delays = {}
        for script in (LINUX_INSTALLER, upgrader):
            found: list[str] = re.findall(
                r"^readonly APT_RETRY_DELAY=(\d+)$",
                script.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
            self.assertEqual(len(found), 1, script)
            delays[script.name] = found[0]
        self.assertEqual(delays["install-tools.sh"], delays["upgrade-host.sh"])
        self.assertEqual(delays["install-tools.sh"], "90")

    def test_the_prerequisites_and_a_displacing_install_are_retried_too(self) -> None:
        status, calls = self.run_apt(
            "apt_missing() { printf 'curl\\n'; }; ensure_prerequisites", fail={"install": "1"}
        )
        self.assertEqual(status, 0)
        self.assertEqual(calls[-3:], ["sleep 90", APT_UPDATE, "apt-get install -y curl"])

        (self.dir / "calls").unlink()
        status, calls = self.run_apt(
            "apt-get() { [[ $1 != indextargets ]] || printf 'https://n.test/\\n'; }\n"
            "apt_install_displacing nodejs https://n.test",
            fail={"install": "1"},
        )
        self.assertEqual(status, 0)
        self.assertEqual(calls[-3:], ["sleep 90", APT_UPDATE, "apt-get install -y nodejs"])

    def test_an_attended_install_is_not_retried(self) -> None:
        status, calls = self.run_apt("apt_install jq", assume_yes=False, fail={"install": "1"})
        self.assertEqual(status, 100)
        self.assertEqual(calls, [APT_UPDATE, "apt-get install -y jq"])

    def test_every_root_apt_get_call_but_the_retry_helper_s_own_is_a_deliberate_choice(
        self,
    ) -> None:
        """A new root apt-get call fails this until it is listed, since one that fetches belongs in apt_retry.

        The removal stays outside, since it reads nothing from a mirror.
        """
        text = LINUX_INSTALLER.read_text(encoding="utf-8")
        lines = [
            line.strip()
            for line in text.splitlines()
            if "run_root apt-get" in line and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            lines,
            [
                'run_root apt-get "$@" || status=$?',
                'run_root apt-get update "${APT_UPDATE_STRICT[@]}" || return',
                'run_root apt-get "$@"',
                'run_root apt-get remove -y "${present[@]}"',
            ],
        )


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxAptListsHold(LinuxFunctionsCase):
    """A tool installs from a repository this script manages only where the package lists hold it.

    The stub's `apt-get indextargets` answers from HELD, the repositories apt holds an index for.
    Under --no-release-info it answers from CONFIGURED instead, each sources entry and its repository.
    Every root command goes through the retry stub, so an install that ran is a recorded line.
    Each body runs the installs with errexit off, as apply_tool runs them.
    """

    MICROSOFT = "https://packages.microsoft.com/debian/13/prod"

    def setUp(self) -> None:
        super().setUp()
        self.sources = self.redirect_sources_dir("sources.d", [])

    def run_held(
        self,
        body: str,
        held: list[str],
        fail_update: str = "",
        configured: dict[str, str] | None = None,
    ) -> tuple[list[str], list[str], str]:
        """Run `body` with apt holding an index for each repository in `held`.

        `configured` maps a sources file name to the repository its entry names.
        Returns the STATUS lines the body prints, the root commands it ran, and its stderr.
        """
        calls = self.dir / "calls"
        calls.unlink(missing_ok=True)
        (self.dir / "held").write_text("".join(f"{uri}/\n" for uri in held), encoding="utf-8")
        (self.dir / "configured").write_text(
            "".join(
                f"{self.sources / name}:1 {uri}/\n" for name, uri in (configured or {}).items()
            ),
            encoding="utf-8",
        )
        result = self.run_bash(f"""CALLS="{calls}"
HELD="{self.dir / "held"}"
CONFIGURED="{self.dir / "configured"}"
ASSUME_YES=true
MODE=upgrade
ARCH=amd64
{APT_RETRY_STUB}FAIL_update='{fail_update}'
apt-get() {{
    case "$1 $2" in
    "indextargets --no-release-info") cat "$CONFIGURED" ;;
    "indextargets --format") cat "$HELD" ;;
    "-s install") : ;;
    *) return 99 ;;
    esac
}}
apt_installed_version() {{ :; }}
{body}
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
        statuses = [line for line in result.stdout.splitlines() if line.startswith("STATUS ")]
        return statuses, recorded, result.stderr

    def test_the_check_matches_the_whole_repository_and_fails_where_apt_cannot_answer(
        self,
    ) -> None:
        body = """for uri in https://example.test/a https://example.test/b ""; do
    if apt_lists_hold "$uri" pkg; then echo "STATUS 0"; else echo "STATUS $?"; fi
done"""
        statuses, _, stderr = self.run_held(
            body, ["https://example.test/a", "https://example.test/bc"]
        )
        self.assertEqual(statuses, ["STATUS 0", "STATUS 1", "STATUS 1"])
        self.assertIn("hold nothing read from https://example.test/b, so pkg", stderr)
        self.assertIn("Cannot tell which repository pkg comes from", stderr)

        statuses, _, stderr = self.run_held(
            f"apt-get() {{ return 100; }}\n{body}",
            ["https://example.test/a", "https://example.test/b"],
        )
        self.assertEqual(statuses, ["STATUS 1", "STATUS 1", "STATUS 1"])
        self.assertIn("Cannot ask apt which repositories", stderr)

        statuses, _, _ = self.run_held(f"DRY_RUN=true\n{body}", [])
        self.assertEqual(statuses, ["STATUS 0", "STATUS 0", "STATUS 0"])

    def test_each_vendor_tool_installs_only_where_the_lists_hold_its_repository(self) -> None:
        """Where the lists lack it, the sources file is left unchanged and this run's list read fails.

        That is what a run after one whose list read failed finds, so only apt's state can tell.
        """
        stubs = """register_apt_source() { printf 'REGISTER %s %s\\n' "$1" "$6" >>"$CALLS"; }
ensure_prerequisites() { :; }
node_lts_major() { printf '24'; }
package_installed() { return 1; }
op_version() { :; }
unowned_command_path() { :; }
CODENAME=trixie
DISTRO_ID=debian"""
        tools = {
            "gh": ("github-cli", "https://cli.github.com/packages", "gh"),
            "node": ("nodesource", "https://deb.nodesource.com/node_24.x", "nodejs"),
            "docker": ("docker", "https://download.docker.com/linux/debian", "docker-ce"),
            "op": (
                "1password",
                "https://downloads.1password.com/linux/debian/amd64",
                "1password-cli",
            ),
        }
        for tool, (name, uri, package) in tools.items():
            body = f"""{stubs}
if {tool}_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
            with self.subTest(tool=tool, held=True):
                statuses, calls, _ = self.run_held(body, [uri])
                self.assertEqual(statuses, ["STATUS 0"])
                self.assertIn(f"REGISTER {name} {uri}", calls)
                self.assertTrue(
                    any(call.startswith(f"apt-get install -y {package}") for call in calls), calls
                )
            with self.subTest(tool=tool, held=False):
                statuses, calls, stderr = self.run_held(
                    body, ["https://example.test/unrelated"], fail_update="1 2"
                )
                self.assertEqual(statuses, ["STATUS 1"])
                self.assertEqual(calls[-3:], [APT_UPDATE, "sleep 90", APT_UPDATE])
                self.assertFalse(any(call.startswith("apt-get install") for call in calls), calls)
                self.assertIn(f"hold nothing read from {uri}, so {package}", stderr)

    def test_an_unread_repository_leaves_what_the_install_would_replace(self) -> None:
        """docker's conflicting distro packages go only once the lists hold the repository.

        Under --install, with the package in place and nothing to remove, an unread repository fails neither tool.
        """
        docker = """register_apt_source() { :; }
ensure_prerequisites() { :; }
dpkg-query() { printf 'install'; }
CODENAME=trixie
DISTRO_ID=debian
if docker_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        powershell = f""": >"{self.sources}/microsoft-prod.sources"
if powershell_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        microsoft = {"microsoft-prod.sources": self.MICROSOFT}
        removing = f"package_installed() {{ [[ $1 == docker.io ]]; }}\n{docker}"
        uri = "https://download.docker.com/linux/debian"
        removal = "apt-get remove -y docker.io"
        with self.subTest(held=False):
            statuses, calls, _ = self.run_held(removing, [])
            self.assertEqual(statuses, ["STATUS 1"])
            self.assertNotIn(removal, calls)
        with self.subTest(held=True):
            statuses, calls, _ = self.run_held(removing, [uri])
            self.assertEqual(statuses, ["STATUS 0"])
            self.assertLess(
                calls.index(removal),
                next(i for i, call in enumerate(calls) if call.startswith("apt-get install")),
            )

        installed = """MODE=install
package_installed() { return 1; }
unowned_command_path() { :; }
apt_installed_version() { printf '1.0-1'; }"""
        for tool, body, configured in (
            ("docker", docker, {}),
            ("powershell", powershell, microsoft),
        ):
            with self.subTest(tool=tool, installed=True):
                statuses, calls, _ = self.run_held(
                    f"{installed}\n{body}", [], configured=configured
                )
                self.assertEqual(statuses, ["STATUS 0"])
                self.assertFalse(any(call.startswith("apt-get install") for call in calls), calls)

    def test_the_shared_microsoft_feed_fails_both_tools_until_the_lists_hold_it(self) -> None:
        """The first tool writes the feed in this run, so the second finds it configured.

        apt credits a repository two sources files name to the first it reads, the vendor's .list here.
        """
        body = """DISTRO_ID=debian
DISTRO_VERSION=13
fetch() { :; }
run_root() {
    printf '%s\\n' "$*" >>"$CALLS"
    [[ $1 != dpkg ]] || : >"$SOURCES_DIR/microsoft-prod.sources"
    [[ "$1 $2" != "apt-get update" || ! -e $FAIL_LISTS ]]
}
dotnet_sdk_packages() { [[ -e $SOURCES_DIR/microsoft-prod.sources ]] && printf 'dotnet-sdk-10.0\\n'; return 0; }
unowned_command_path() { :; }
for tool in dotnet powershell; do
    if "${tool}_install"; then echo "STATUS $tool 0"; else echo "STATUS $tool $?"; fi
done"""
        configured = {"microsoft-prod.list": self.MICROSOFT}
        fail = self.dir / "fail-lists"
        fail.write_text("", encoding="utf-8")
        statuses, calls, stderr = self.run_held(
            f'FAIL_LISTS="{fail}"\n{body}', [], configured=configured
        )
        self.assertEqual(statuses, ["STATUS dotnet 1", "STATUS powershell 1"])
        self.assertFalse(any(call.startswith("apt-get install") for call in calls), calls)
        for package in ("dotnet-sdk-10.0", "powershell"):
            self.assertIn(f"hold nothing read from {self.MICROSOFT}/, so {package}", stderr)

        (self.sources / "microsoft-prod.sources").unlink()
        fail.unlink()
        statuses, calls, _ = self.run_held(
            f'FAIL_LISTS="{fail}"\n{body}', [self.MICROSOFT], configured=configured
        )
        self.assertEqual(statuses, ["STATUS dotnet 0", "STATUS powershell 0"])
        self.assertIn("apt-get install -y dotnet-sdk-10.0", calls)
        self.assertIn("apt-get install -y powershell", calls)

    def test_dotnet_takes_no_distro_sdk_while_a_configured_microsoft_feed_is_unread(
        self,
    ) -> None:
        """The optional set is checked too, where --install leaves the default set as it stands."""
        (self.sources / "microsoft-prod.list").write_text("", encoding="utf-8")
        configured = {"microsoft-prod.list": self.MICROSOFT}
        default = """dotnet_sdk_packages() { printf 'dotnet-sdk-10.0\\n'; }
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        optional = """MODE=install
WITH_OPTIONAL=true
REQUESTED=(dotnet)
dotnet_sdk_packages() { printf '%s\\n' dotnet-sdk-9.0 dotnet-sdk-10.0; }
apt_installed_version() { [[ $1 != dotnet-sdk-10.0 ]] || printf '10.0.100-1'; }
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        for name, body, package in (
            ("default", default, "dotnet-sdk-10.0"),
            ("optional", optional, "dotnet-sdk-9.0"),
        ):
            with self.subTest(set=name, held=False):
                statuses, calls, stderr = self.run_held(
                    body, ["https://deb.debian.org/debian"], configured=configured
                )
                self.assertEqual(statuses, ["STATUS 1"])
                self.assertFalse(any(call.startswith("apt-get install") for call in calls), calls)
                self.assertIn(f"hold nothing read from {self.MICROSOFT}/, so {package}", stderr)
            with self.subTest(set=name, held=True):
                statuses, calls, _ = self.run_held(
                    body, ["https://deb.debian.org/debian", self.MICROSOFT], configured=configured
                )
                self.assertEqual(statuses, ["STATUS 0"])
                self.assertIn(f"apt-get install -y {package}", calls)


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxOptionalTools(LinuxFunctionsCase):
    """An optional tool joins the default selection only under --optional, and naming it selects it."""

    def selection(self, body: str) -> list[str]:
        result = self.run_bash(f'{body}\nresolve_selection\nprintf "%s\\n" "${{SELECTED[@]}}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_the_default_selection_leaves_every_optional_tool_out(self) -> None:
        selected = self.selection("")
        self.assertNotIn("powershell", selected)
        self.assertNotIn("op", selected)
        self.assertNotIn("mc", selected)
        self.assertIn("gh", selected)
        self.assertIn("dotnet", selected)

    def test_optional_brings_every_optional_tool_in(self) -> None:
        selected = self.selection("WITH_OPTIONAL=true")
        self.assertIn("powershell", selected)
        self.assertIn("op", selected)
        self.assertIn("mc", selected)

    def test_naming_an_optional_tool_selects_it_without_the_flag(self) -> None:
        self.assertEqual(self.selection("REQUESTED=(op)"), ["op"])

    def test_the_list_marks_each_optional_tool_and_only_those(self) -> None:
        result = self.run_bash("list_tools")
        self.assertEqual(result.returncode, 0, result.stderr)
        marked = [line.split()[0] for line in result.stdout.splitlines() if "(optional)" in line]
        self.assertEqual(marked, ["powershell", "op", "mc"])


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxOpInstall(LinuxFunctionsCase):
    """`op` comes from 1Password's own apt repository, and its manual download is reported."""

    RECORDING = """
ensure_prerequisites() { :; }
install_keyring() { printf 'KEYRING %s\\n' "$*"; return 1; }
write_sources() { printf 'SOURCES %s\\n' "$*"; return 1; }
apt_install() { printf 'APT %s\\n' "$*"; }
"""

    def test_install_registers_the_repository_for_the_host_architecture(self) -> None:
        result = self.run_bash(f"{self.RECORDING}\nARCH=arm64\nop_install")
        self.assertEqual(result.returncode, 0, result.stderr)
        site = "https://downloads.1password.com/linux"
        keyring = "/etc/apt/keyrings/1password-archive-keyring.gpg"
        self.assertEqual(
            result.stdout.splitlines(),
            [
                f"KEYRING {site}/keys/1password.asc {keyring} {site}/debian/arm64/dists/stable/InRelease true",
                f"SOURCES 1password {site}/debian/arm64 stable main {keyring}",
                "APT --from https://downloads.1password.com/linux/debian/arm64 1password-cli",
            ],
        )

    def test_a_failed_source_write_ends_the_run(self) -> None:
        body = """SUDO=()
tee() { return 1; }
ARCH=amd64
if write_sources op-test-absent https://example.invalid/debian stable main /nonexistent.gpg; then
    printf 'CHANGED\\n'
fi"""
        result = self.run_bash(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("CHANGED", result.stdout)
        self.assertIn("Cannot write", result.stderr)

    def test_a_failed_keyring_install_ends_the_run(self) -> None:
        cases = {
            "the keyring directory": ("return 1", "Cannot create"),
            "the keyring file": ("[[ $2 == -d ]]", "Cannot install the keyring"),
        }
        for step, (stub, expected) in cases.items():
            with self.subTest(step=step):
                body = f"""run_root() {{ {stub}; }}
fetch() {{ :; }}
gpgv() {{ :; }}
if install_keyring https://example.invalid/key /nonexistent/op-test.gpg https://example.invalid/InRelease false; then
    printf 'CHANGED\\n'
fi"""
                result = self.run_bash(body)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("CHANGED", result.stdout)
                self.assertIn(expected, result.stderr)

    def test_an_architecture_without_a_build_is_skipped_and_changes_nothing(self) -> None:
        result = self.run_bash(f"{self.RECORDING}\nARCH=i386\nop_install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("skipping op on i386", result.stderr)

    def test_a_hand_installed_package_reads_unmanaged_until_the_repository_is_configured(
        self,
    ) -> None:
        body = """tool_configured() { return 1; }
tool_effective_status op 2.42.0-1 2.42.0-1"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "unmanaged")

    def test_the_report_names_an_unconfigured_repository(self) -> None:
        self.redirect_sources_dir("sources.d", [])
        body = """unpackaged_copy_finding() { :; }
unowned_command_path() { :; }
ARCH=amd64
tool_note op
printf '%s\\n' "${NOTES[@]}" """
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "op: 1Password's repository is not configured, so apt reads no upstream version yet\n",
        )


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxCopiesAhead(LinuxFunctionsCase):
    """A copy ahead of the one the installer manages is reported with its correction, and stays."""

    def setUp(self) -> None:
        super().setUp()
        self.ahead = self.dir / "ahead"
        self.managed = self.dir / "managed"
        self.packaged = self.dir / "packaged"
        self.tree = self.dir / "tree"
        for directory in (self.ahead, self.managed, self.packaged):
            directory.mkdir()
        places = {"BIN": self.managed, "PACKAGE_BIN": self.packaged, "POWERSHELL": self.tree}
        text, count = re.subn(
            r"(?m)^readonly (BIN|PACKAGE_BIN|POWERSHELL)_DIR=.*$",
            lambda m: f'readonly {m[1]}_DIR="{places[m[1]]}"',
            linux_functions(),
        )
        self.assertEqual(count, 3)
        self.functions.write_text(text, encoding="utf-8")

    def program(self, directory: Path, name: str, version: str = "") -> Path:
        path = directory / name
        path.write_text(f"#!/bin/sh\necho '{name} {version}'\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def broken(self, directory: Path, name: str) -> Path:
        path = directory / name
        path.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def by_hand(self, copy: Path, *, named: bool = False) -> str:
        """The advice for a copy outside the directories a direct download lands in."""
        return f'by hand {f"{copy} " if named else ""}through the package manager that did the install, or with "rm {copy}" where none did'

    def drive(self, body: str, owned: int = 1) -> subprocess.CompletedProcess[str]:
        """Run `body` with the three directories first on PATH and dpkg answering `owned` for every path."""
        return self.run_bash(
            f"""PATH="{self.ahead}:{self.managed}:{self.packaged}:$PATH"
dpkg_owns_path() {{ return {owned}; }}
ensure_prerequisites() {{ :; }}
apt_retry() {{ echo "APT-GET $*"; }}
ASSUME_YES=true
ARCH=amd64
{body}"""
        )

    def apply_uv(self, mode: str, *, download: bool) -> subprocess.CompletedProcess[str]:
        """Apply uv at upstream version 2.0, with a download that lands it in BIN_DIR or fails."""
        landed = self.program(self.dir, "uv", "2.0")
        action = f'cp "{landed}" "$BIN_DIR/uv"; cp "{landed}" "$BIN_DIR/uvx"; echo DOWNLOADED'
        return self.drive(f"""MODE={mode}
SELECTED=(uv)
uv_target() {{ printf '2.0'; }}
uv_install() {{ {action if download else "return 1"}; }}
apply""")

    def test_the_only_copy_survives_a_failed_download(self) -> None:
        copy = self.program(self.ahead, "uv", "1.0")
        for mode in ("install", "upgrade"):
            with self.subTest(mode=mode):
                result = self.apply_uv(mode, download=False)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(copy.exists())
                self.assertIn("Failed: uv", result.stderr)
                self.assertIn(f"{copy} (1.0) comes first on the PATH", result.stderr)
                self.assertIn(f"{self.managed}/uv holds no copy of its own", result.stderr)
                self.assertNotIn("rm ", result.stderr)

    def test_a_report_row_reads_the_managed_copy_and_its_note_the_one_ahead(self) -> None:
        toolbox = self.dir / "toolbox"
        toolbox.mkdir()
        for name in ("awk", "cat", "dpkg", "iconv", "sed"):
            found = shutil.which(name)
            if found:
                (toolbox / name).symlink_to(found)
        cases = (
            (("", "1.0", ""), "1.0", "outdated"),
            (("3.0", "1.0", ""), "1.0", "outdated"),
            (("1.0", "2.0", ""), "2.0", "current"),
            (("", "1.0", "3.0"), "1.0", "outdated"),
            (("3.0", "", ""), None, "missing"),
            (("", "", "3.0"), "3.0", "current"),
            (("", "", ""), None, "missing"),
        )
        places = (self.ahead, self.managed, self.packaged)
        body = f"""host_path=$PATH
PATH="{self.ahead}:{self.managed}:{self.packaged}:{self.guard}:{toolbox}"
JSON_OUTPUT=true
SELECTED=(uv)
uv_target() {{ printf '2.0'; }}
report
PATH=$host_path"""
        for versions, installed, status in cases:
            with self.subTest(versions=versions):
                for directory, version in zip(places, versions, strict=True):
                    (directory / "uv").unlink(missing_ok=True)
                    if version:
                        self.program(directory, "uv", version)
                result = self.drive(body)
                self.assertEqual(result.returncode, 0, result.stderr)
                row: dict[str, Any] = json.loads(result.stdout)["tools"][0]
                self.assertEqual((row["installed"], row["status"]), (installed, status))
                ahead = versions[0]
                self.assertEqual(len(row["notes"]), 1 if ahead else 0, row["notes"])
                if ahead:
                    self.assertIn(f"{self.ahead}/uv ({ahead}) comes first", row["notes"][0])

    def test_the_managed_copy_lands_beside_the_other_one_which_is_named_for_removal(self) -> None:
        copy = self.program(self.ahead, "uv", "1.0")
        for mode in ("install", "upgrade"):
            with self.subTest(mode=mode):
                result = self.apply_uv(mode, download=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(copy.exists())
                self.assertIn("uv - -> 2.0", result.stdout)
                self.assertIn(f"remove the other one {self.by_hand(copy)}\n", result.stderr)
                for name in ("uv", "uvx"):
                    (self.managed / name).unlink()

    def test_a_current_managed_copy_is_not_downloaded_again_behind_an_older_one(self) -> None:
        copy = self.program(self.ahead, "uv", "1.0")
        self.program(self.managed, "uv", "2.0")
        result = self.apply_uv("upgrade", download=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("DOWNLOADED", result.stdout)
        self.assertIn("uv: current at 2.0", result.stdout)
        self.assertIn(f"{self.by_hand(copy)}\n", result.stderr)

    def test_an_outdated_managed_copy_is_upgraded_behind_a_newer_one(self) -> None:
        copy = self.program(self.ahead, "uv", "3.0")
        self.program(self.managed, "uv", "1.0")
        result = self.apply_uv("upgrade", download=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(copy.exists())
        self.assertIn("uv 1.0 -> 2.0", result.stdout)

    def test_both_copies_and_versions_are_named_with_no_view_on_which_to_keep(self) -> None:
        unread = "version not readable"
        for tool, name in (("jq", "jq"), ("uv", "uv"), ("uv", "uvx"), ("git-restore-mtime",) * 2):
            for ahead, managed in (("2.0", ""), ("2.0", "1.0"), ("2.0", "2.0"), ("2.0", "3.0")):
                for readable in (True, False):
                    with self.subTest(name=name, managed=managed, readable=readable):
                        copy = self.program(self.ahead, name, ahead if readable else "")
                        other = self.managed / name
                        other.unlink(missing_ok=True)
                        if managed:
                            self.program(self.managed, name, managed)
                        result = self.drive(f"""jq_version() {{ jq | awk '{{ print $2 }}'; }}
git_restore_mtime_version() {{ git-restore-mtime | awk '{{ print $2 }}'; }}
tool_ahead_findings {tool}""")
                        self.assertEqual(result.returncode, 0, result.stderr)
                        runs = f"{copy} ({ahead if readable else unread}) comes first on the PATH, so a call to {name} reaches it. "
                        rest = (
                            f"The managed copy is {other} ({managed}). "
                            f"To call it directly, remove the other one {self.by_hand(copy)}\n"
                            if managed
                            else f"{other} holds no copy of its own, and this script leaves the other one alone\n"
                        )
                        self.assertEqual(result.stdout, runs + rest)
                        copy.unlink()

    def test_a_managed_link_to_the_copy_ahead_does_not_count_as_a_managed_copy(self) -> None:
        """Removing the copy ahead would take the only binary, so the install replaces the link first."""
        copy = self.program(self.ahead, "uv", "2.0")
        link = self.managed / "uv"
        for mode in ("install", "upgrade"):
            with self.subTest(mode=mode):
                link.unlink(missing_ok=True)
                link.symlink_to(copy)
                result = self.apply_uv(mode, download=False)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"{link} holds no copy of its own", result.stderr)

                body = f"""MODE={mode}
SELECTED=(uv)
uv_target() {{ printf '2.0'; }}
uv_install() {{ run_root install -m 0755 "{self.dir / "uv"}" "$BIN_DIR/uv"; }}
apply"""
                result = self.drive(body)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(link.is_symlink())
                self.assertIn(f"{self.by_hand(copy)}\n", result.stderr)
                self.assertTrue(copy.exists())

    def test_a_link_ahead_to_the_managed_copy_is_named_for_removal(self) -> None:
        managed = self.program(self.managed, "uv", "2.0")
        (self.ahead / "uv").symlink_to(managed)
        result = self.drive("tool_applied_version uv; echo; tool_ahead_findings uv")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "2.0")
        self.assertIn(f"{self.by_hand(self.ahead / 'uv')}\n", result.stdout)

    def test_a_distro_copy_ahead_leaves_the_managed_copy_judged_on_its_own(self) -> None:
        self.program(self.ahead, "jq", "1.0")
        body = """SELECTED=(jq)
jq_version() { jq | awk '{ print $2 }'; }
jq_target() { printf '2.0'; }
jq_install() { printf '#!/bin/sh\\necho jq 2.0\\n' >"$BIN_DIR/jq"; chmod +x "$BIN_DIR/jq"; echo DOWNLOADED; }
apply"""
        for mode in ("install", "upgrade"):
            with self.subTest(mode=mode):
                (self.managed / "jq").unlink(missing_ok=True)
                first = self.drive(f"MODE={mode}\n{body}", owned=0)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertIn("jq - -> 2.0", first.stdout)
                self.assertIn("The other one belongs to a distro package", first.stderr)
                second = self.drive(f"MODE={mode}\n{body}", owned=0)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertNotIn("DOWNLOADED", second.stdout)
                self.assertIn("jq: current at 2.0", second.stdout)

    def test_a_shadowing_uvx_is_named_as_well(self) -> None:
        copy = self.program(self.ahead, "uvx")
        self.program(self.managed, "uvx")
        result = self.drive("tool_ahead_findings uv")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{self.by_hand(copy)}\n", result.stdout)

    def test_a_file_a_distro_package_owns_gets_the_path_order_and_no_removal(self) -> None:
        copy = self.program(self.ahead, "jq")
        self.program(self.managed, "jq")
        result = self.drive("tool_ahead_findings jq", owned=0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{copy} (", result.stdout)
        self.assertNotIn("rm ", result.stdout)
        self.assertTrue(
            result.stdout.endswith(
                f"The other one belongs to a distro package, so to call the managed copy directly, put {self.managed} ahead of {self.ahead} on the PATH\n"
            )
        )

    def test_a_failed_ownership_query_ends_the_run_rather_than_advising_a_removal(self) -> None:
        for name, tool in (("jq", "jq"), ("rg", "ripgrep"), ("op", "op"), ("pwsh", "powershell")):
            self.program(self.ahead, name)
            with self.subTest(tool=tool):
                result = self.drive(f"tool_note {tool}\necho CARRIED ON", owned=2)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("Cannot determine dpkg ownership", result.stderr)

    PACKAGES: ClassVar[dict[str, tuple[str, str]]] = {
        "ripgrep": ("rg", "ripgrep"),
        "op": ("op", "1password-cli"),
        "powershell": ("pwsh", "powershell"),
    }

    def apply_package(
        self, tool: str, mode: str, version: str = "", stubs: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """Apply a package tool at package `version`, with each step that would change the host recorded."""
        return self.drive(f"""MODE={mode}
SELECTED=({tool})
{tool}_version() {{ printf '{version}'; }}
{tool}_target() {{ printf '2.0-1'; }}
tool_configured() {{ return 0; }}
one_line_source_finding() {{ :; }}
microsoft_feed() {{ echo CALLED; }}
register_apt_source() {{ echo CALLED; }}
apt_refresh() {{ echo CALLED; }}
apt_install() {{ echo CALLED; }}
{stubs}
apply""")

    def landing(self, tool: str) -> str:
        """An install of `tool` that puts the package's command in its own place."""
        command = self.PACKAGES[tool][0]
        landed = self.program(self.dir, command, "2.0.0")
        return f"""{tool}_version() {{ [[ ! -e "$PACKAGE_BIN_DIR/{command}" ]] || printf '2.0-1'; }}
{tool}_install() {{ cp "{landed}" "$PACKAGE_BIN_DIR/{command}"; }}"""

    def test_the_package_is_installed_beside_a_copy_no_package_owns(self) -> None:
        """A copy that runs is a warning, and one that does not run leaves the host without the tool."""
        for tool, (command, package) in self.PACKAGES.items():
            copy = self.program(self.managed, command)
            for text, status in (
                (f"echo {command} 1.5.0", 0),
                (f"echo {command} 2.0", 0),
                (f"echo {command} 3.0", 0),
                ("echo unreadable", 0),
                ("exit 1", 1),
            ):
                copy.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
                for mode in ("install", "upgrade"):
                    for version in ("", "1.0-1"):
                        with self.subTest(tool=tool, text=text, mode=mode, version=version):
                            result = self.apply_package(tool, mode, version)
                            self.assertEqual(result.returncode, status, result.stderr)
                            # An install leaves an installed package at its version.
                            self.assertEqual(
                                "CALLED" in result.stdout, not (version and mode == "install")
                            )
                            self.assertEqual(f"Failed: {tool}\n" in result.stderr, bool(status))
                            banner = text.split()[-1] if text[-1] == "0" else "version not readable"
                            broken = "It does not run. " if status else ""
                            by_hand = f'remove by hand {copy} with "rm {copy}"\n'
                            state = (
                                f"The {package} package is installed beside it. To stop calls reaching this copy, {by_hand}"
                                if version
                                else f"To install the {package} package beside this copy, run: install-tools.sh --install {tool}. "
                                f"Once that succeeds, {by_hand}"
                            )
                            self.assertIn(
                                f"WARNING: {tool}: A call to {command} reaches {copy} ({banner}), which no apt package owns. {broken}{state}",
                                result.stderr,
                            )
                            self.assertEqual(result.stderr.count("remove by hand"), 1)
                            self.assertTrue(copy.exists())
            copy.unlink()

    def test_a_first_install_reports_the_copy_as_beside_the_installed_package(self) -> None:
        for tool, (command, package) in self.PACKAGES.items():
            with self.subTest(tool=tool):
                copy = self.program(self.managed, command, "1.5.0")
                result = self.apply_package(tool, "install", stubs=self.landing(tool))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"{tool} - -> 2.0-1", result.stdout)
                self.assertIn(f"The {package} package is installed beside it.", result.stderr)
                self.assertEqual(result.stderr.count("WARNING"), 1, result.stderr)
                self.assertTrue(copy.exists())
                (self.packaged / command).unlink()

    def test_a_copy_the_package_now_answers_ahead_of_is_still_named(self) -> None:
        for tool, (command, _) in self.PACKAGES.items():
            with self.subTest(tool=tool):
                copy = self.program(self.managed, command, "1.5.0")
                stubs = f"""{self.landing(tool)}
PATH="{self.packaged}:$PATH"
dpkg_owns_path() {{ [[ $1 == "{self.packaged}/"* ]]; }}"""
                result = self.apply_package(tool, "install", stubs=stubs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f"WARNING: {tool}: a call to {command} now reaches the package rather than {copy}, which no apt package owns. "
                    f'That copy stays, so remove it by hand with "rm {copy}"\n',
                    result.stderr,
                )
                self.assertEqual(result.stderr.count("WARNING"), 1, result.stderr)
                self.assertTrue(copy.exists())
                (self.packaged / command).unlink()

    def test_a_failed_install_leaves_the_copy_and_names_the_install_before_its_removal(
        self,
    ) -> None:
        for tool, (command, _) in self.PACKAGES.items():
            with self.subTest(tool=tool):
                copy = self.program(self.managed, command, "1.5.0")
                result = self.apply_package(
                    tool, "install", stubs=f"{tool}_install() {{ return 1; }}"
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"Failed: {tool}\n", result.stderr)
                self.assertIn("Once that succeeds, remove by hand", result.stderr)
                self.assertTrue(copy.exists())

    def test_a_file_in_the_packages_own_place_skips_the_package(self) -> None:
        """The package would overwrite it, whichever copy a call reaches."""
        for tool, (command, package) in self.PACKAGES.items():
            copy = self.program(self.packaged, command, "1.5.0")
            for first in (True, False):
                for mode in ("install", "upgrade"):
                    with self.subTest(tool=tool, first=first, mode=mode):
                        reached = copy
                        if not first:
                            reached = self.program(self.managed, command, "1.5.0")
                        result = self.apply_package(tool, mode)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertNotIn("CALLED", result.stdout)
                        self.assertIn(
                            f"WARNING: {tool}: A call to {command} reaches {reached} (1.5.0), which no apt package owns. "
                            f"The {package} package would overwrite {copy}, which no apt package owns, so this script skips the package. "
                            f"To install the package, remove {self.by_hand(copy, named=True)}, then run: install-tools.sh --install {tool}. "
                            f"Until that install succeeds, {command} works only if another copy of it stays on this host\n",
                            result.stderr,
                        )
                        self.assertEqual(result.stderr.count("WARNING"), 1, result.stderr)
                        self.assertTrue(copy.exists())
            (self.managed / command).unlink()

    def test_a_file_another_package_owns_is_never_named_for_removal(self) -> None:
        """The path of such a file can be the one the package writes, and apt settles that conflict itself."""
        self.tree.mkdir()
        for directory, tool in (
            *((self.packaged, tool) for tool in self.PACKAGES),
            (self.tree, "powershell"),
        ):
            with self.subTest(tool=tool, directory=directory.name):
                file = self.program(directory, self.PACKAGES[tool][0], "1.5.0")
                result = self.apply_package(tool, "install", stubs="dpkg_owns_path() { return 0; }")
                self.assertIn("CALLED", result.stdout)
                self.assertNotIn("would overwrite", result.stderr)
                self.assertNotIn("rm ", result.stderr)
                file.unlink()

    def test_an_op_in_the_packages_place_that_does_not_run_fails_the_tool(self) -> None:
        """No package is coming, so neither it nor a wrapper ahead of it waits for one."""
        self.broken(self.packaged, "op")
        for wrapper in (False, True):
            with self.subTest(wrapper=wrapper):
                if wrapper:
                    self.broken(self.ahead, "op")
                result = self.apply_package("op", "install")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("CALLED", result.stdout)
                self.assertIn("Failed: op\n", result.stderr)
                self.assertNotIn("that needs the 1password-cli package", result.stderr)

    def test_the_package_is_installed_where_no_other_copy_is(self) -> None:
        for tool in self.PACKAGES:
            with self.subTest(tool=tool):
                result = self.apply_package(tool, "install", stubs="unowned_command_path() { :; }")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("CALLED", result.stdout)
                self.assertNotIn("the package", result.stderr)

    def test_a_skipped_op_names_a_one_line_source_in_the_same_run(self) -> None:
        self.program(self.packaged, "op", "2.0")
        stub = "one_line_source_finding() { printf 'LIST %s' \"$1\"; }"
        result = self.apply_package("op", "install", stubs=stub)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING: op: LIST 1password\n", result.stderr)
        self.assertIn("To install the package", result.stderr)
        self.assertNotIn("CALLED", result.stdout)

    def test_a_direct_download_of_powershell_is_named_wherever_the_path_points(self) -> None:
        """The package shares its directory, so one off the PATH skips the package too, with no pwsh that runs."""
        self.tree.mkdir()
        self.program(self.tree, "pwsh", "7.4.6")
        result = self.apply_package(
            "powershell",
            "install",
            stubs="unowned_command_path() { :; }\ncopy_runs() { return 1; }",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Failed: powershell", result.stderr)
        self.assertIn(
            f"WARNING: powershell: A call to pwsh reaches none that runs. The powershell package would overwrite {self.tree}, which no apt package owns, so this script skips the package",
            result.stderr,
        )
        self.assertIn(f'remove by hand {self.tree} with "rm -r {self.tree}", then', result.stderr)
        self.assertNotIn("CALLED", result.stdout)

        link = self.managed / "pwsh"
        link.symlink_to(self.tree / "pwsh")
        result = self.apply_package("powershell", "install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"A call to pwsh reaches {link} (7.4.6)", result.stderr)
        self.assertIn(f'remove by hand {self.tree} with "rm -r {self.tree}", then', result.stderr)
        self.assertNotIn("CALLED", result.stdout)

    def test_a_package_tool_from_elsewhere_can_belong_to_another_package_manager(self) -> None:
        for tool, command in (("ripgrep", "rg"), ("powershell", "pwsh")):
            with self.subTest(tool=tool):
                copy = self.program(self.ahead, command, "7.4.6")
                result = self.apply_package(tool, "install")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"A call to {command} reaches {copy} (7.4.6)", result.stderr)
                self.assertIn(
                    f"Once that succeeds, remove {self.by_hand(copy, named=True)}\n", result.stderr
                )

    def test_a_link_from_elsewhere_to_the_powershell_download_names_the_download_to_remove(
        self,
    ) -> None:
        """An archive install by hand links the download from a directory of the user's choice."""
        self.tree.mkdir()
        self.program(self.tree, "pwsh", "7.4.6")
        link = self.ahead / "pwsh"
        link.symlink_to(self.tree / "pwsh")
        result = self.apply_package("powershell", "install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"A call to pwsh reaches {link} (7.4.6)", result.stderr)
        self.assertIn(f'remove by hand {self.tree} with "rm -r {self.tree}", then', result.stderr)
        self.assertNotIn("CALLED", result.stdout)

    def test_a_link_in_the_packages_place_to_the_powershell_download_names_both_to_remove(
        self,
    ) -> None:
        """The vendor's archive steps link the download into the directory the package writes its own link to."""
        self.tree.mkdir()
        self.program(self.tree, "pwsh", "7.4.6")
        link = self.packaged / "pwsh"
        link.symlink_to(self.tree / "pwsh")
        result = self.apply_package("powershell", "install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("CALLED", result.stdout)
        self.assertIn(
            f"The powershell package would overwrite {link} and {self.tree}, which no apt package owns",
            result.stderr,
        )
        self.assertIn(
            f'remove by hand {link} with "rm {link}", and {self.tree} with "rm -r {self.tree}", then',
            result.stderr,
        )

    def test_a_copy_ahead_that_does_not_run_fails_a_tool_already_current(self) -> None:
        for tool, name in (("jq", "jq"), ("uv", "uv"), ("uv", "uvx"), ("git-restore-mtime",) * 2):
            for managed in ("uv", "uvx", name):
                self.program(self.managed, managed, "2.0")
            copy = self.broken(self.ahead, name)
            for owned in (0, 1):
                for mode in ("install", "upgrade"):
                    with self.subTest(name=name, owned=owned, mode=mode):
                        function = tool.replace("-", "_")
                        result = self.drive(
                            f"""MODE={mode}
SELECTED=({tool})
{function}_target() {{ printf '2.0'; }}
tool_applied_version() {{ printf '2.0'; }}
{function}_install() {{ echo CALLED; }}
apply""",
                            owned=owned,
                        )
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertIn(f"{tool}: current at 2.0", result.stdout)
                        self.assertNotIn("CALLED", result.stdout)
                        self.assertIn(
                            f"a call to {name} reaches it. It does not run. ", result.stderr
                        )
                        self.assertIn(f"{copy} (", result.stderr)
                        self.assertIn(f"Failed: {tool}\n", result.stderr)
            copy.unlink()

    def test_a_git_restore_mtime_that_refuses_a_version_flag_still_runs(self) -> None:
        copy = self.ahead / "git-restore-mtime"
        copy.write_text('#!/bin/sh\n[ "$1" = --help ]\n', encoding="utf-8")
        copy.chmod(0o755)
        result = self.drive('copy_runs "$BIN_DIR/../ahead/git-restore-mtime" && echo RUNS')
        self.assertEqual(result.stdout, "RUNS\n", result.stderr)

    def test_an_outdated_tool_an_install_leaves_promises_no_upgrade(self) -> None:
        self.program(self.managed, "op", "1.0")
        result = self.apply_package("op", "install", "1.0-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "op: at 1.0-1, upstream carries 2.0-1, leaving it alone\n",
            result.stdout,
        )
        self.assertIn("The 1password-cli package is installed beside it.", result.stderr)
        self.assertNotIn("--upgrade", result.stdout + result.stderr)

    def test_an_architecture_without_a_package_gets_no_finding(self) -> None:
        self.program(self.managed, "op", "2.0")
        self.program(self.managed, "pwsh", "7.4.6")
        for tool in ("op", "powershell"):
            with self.subTest(tool=tool):
                result = self.drive(f"ARCH=riscv64\ntool_ahead_findings {tool}")
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_an_op_elsewhere_stops_no_install(self) -> None:
        self.program(self.ahead, "op")
        result = self.drive("""register_apt_source() { :; }
apt_install() { echo APT; }
op_install""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "APT\n")

    def test_an_op_elsewhere_that_does_not_run_fails_the_tool(self) -> None:
        copy = self.broken(self.ahead, "op")
        for version in ("1.0-1", "2.0-1"):
            with self.subTest(version=version):
                result = self.apply_package("op", "install", version)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(
                    f"{copy} belongs to no apt package, comes first on the PATH, and does not run",
                    result.stderr,
                )
                self.assertIn("Failed: op\n", result.stderr)

    def test_a_wrapper_waiting_for_the_op_package_fails_nothing(self) -> None:
        """A dry run installs nothing, so the wrapper it finds has nothing to run yet."""
        copy = self.broken(self.ahead, "op")
        result = self.apply_package("op", "install", stubs="DRY_RUN=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CALLED", result.stdout)
        self.assertIn(
            f"{copy} belongs to no apt package, comes first on the PATH, and does not run. It can be a wrapper that needs "
            "the 1password-cli package, so this copy fails op only if it still does not run once that package is installed\n",
            result.stderr,
        )

    def test_a_failed_op_install_beside_a_waiting_wrapper_blames_the_install(self) -> None:
        copy = self.broken(self.ahead, "op")
        result = self.apply_package("op", "install", stubs="register_apt_source() { return 1; }")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("WARNING: op failed\n", result.stderr)
        self.assertIn(f"{copy} belongs to no apt package", result.stderr)
        self.assertIn("so this copy fails op only if it still does not run", result.stderr)
        self.assertIn("Failed: op\n", result.stderr)

    def test_an_op_elsewhere_gets_no_removal_command(self) -> None:
        self.program(self.ahead, "op")
        result = self.drive("tool_ahead_findings op")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("It can be a wrapper or a shim", result.stdout)
        self.assertNotIn(" rm ", result.stdout)

    def test_an_apply_warns_about_a_copy_beside_a_current_package(self) -> None:
        copy = self.program(self.ahead, "rg")
        result = self.drive("""MODE=upgrade
SELECTED=(ripgrep)
ripgrep_version() { printf '1.0-1'; }
ripgrep_target() { printf '1.0-1'; }
apply""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ripgrep: current at 1.0-1", result.stdout)
        self.assertIn(f"WARNING: ripgrep: A call to rg reaches {copy}", result.stderr)
        self.assertTrue(copy.exists())

    def test_the_removal_command_takes_sudo_only_where_it_is_needed(self) -> None:
        spaced = self.ahead / "a tool"
        spaced.mkdir()
        locked = self.dir / "locked"
        locked.mkdir()
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        # Root writes everywhere, so there the command never needs sudo.
        elevate = "" if os.geteuid() == 0 else "sudo "
        for path, expected in (
            (self.ahead / "uv", f"rm {self.ahead}/uv"),
            (spaced, f"rm -r {self.ahead}/a\\ tool"),
            (locked / "uv", f"{elevate}rm {locked}/uv"),
        ):
            with self.subTest(path=path.name):
                result = self.run_bash('removal_command "$1"', str(path))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxSourceNotes(LinuxFunctionsCase):
    """A vendor's one-line source is reported in the notes, and an install writes nothing beside it."""

    STEMS: ClassVar[dict[str, str]] = {
        "gh": "github-cli",
        "node": "nodesource",
        "docker": "docker",
        "op": "1password",
    }

    def probe(self, tool: str, files: list[str]) -> tuple[list[str], str, Path]:
        sources = self.redirect_sources_dir(f"sources-{tool}-{'-'.join(files) or 'empty'}", files)
        body = f"""ARCH=amd64
unowned_command_path() {{ :; }}
unpackaged_copy_finding() {{ :; }}
tool_note {tool}
for n in "${{NOTES[@]}}"; do printf 'NOTE %s\\n' "$n"; done
tool_configured {tool} && echo CONFIGURED || echo UNCONFIGURED"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        notes = [line.removeprefix("NOTE ") for line in lines if line.startswith("NOTE ")]
        return notes, lines[-1], sources

    def test_a_one_line_source_is_noted_alone_and_beside_the_managed_one(self) -> None:
        for tool, stem in self.STEMS.items():
            for files in ([f"{stem}.list"], [f"{stem}.sources", f"{stem}.list"]):
                with self.subTest(tool=tool, files=files):
                    notes, _, sources = self.probe(tool, files)
                    self.assertEqual(len(notes), 1, notes)
                    self.assertTrue(
                        notes[0].startswith(f"{tool}: {sources}/{stem}.list is a one-line source")
                    )
                    self.assertTrue(
                        notes[0].endswith(f"Remove it by hand with: rm {sources}/{stem}.list")
                    )

    def test_the_managed_source_alone_gets_no_note(self) -> None:
        for tool, stem in self.STEMS.items():
            with self.subTest(tool=tool):
                self.assertEqual(self.probe(tool, [f"{stem}.sources"])[:2], ([], "CONFIGURED"))

    def test_the_unconfigured_note_claims_only_the_names_it_read(self) -> None:
        for tool in ("gh", "node"):
            for files in ([], ["vendor-other-name.list"]):
                with self.subTest(tool=tool, files=files):
                    stem = self.STEMS[tool]
                    notes, configured, sources = self.probe(tool, files)
                    self.assertEqual(configured, "UNCONFIGURED")
                    self.assertEqual(
                        notes,
                        [
                            f"{tool}: {sources} holds no {stem}.sources or {stem}.list, so unless another file there names the upstream repository, the available version is the distro's"
                        ],
                    )

    def test_an_install_beside_a_one_line_source_fails_the_tool_and_writes_nothing(self) -> None:
        body = """ARCH=amd64
unowned_command_path() { :; }
CODENAME=trixie
DISTRO_ID=debian
ensure_prerequisites() { :; }
package_installed() { [[ $1 == docker.io ]]; }
dpkg-query() { printf 'install'; }
apt_refresh() { :; }
apt_lists_hold() { :; }
install_keyring() { echo KEYRING; return 1; }
write_sources() { echo SOURCES; return 1; }
run_root() { echo "ROOT $*"; }
apt_install() { echo APT; }
apt_install_displacing() { echo APT; }
node_lts_major() { printf '22'; }
"""
        for tool, stem in self.STEMS.items():
            for present in (True, False):
                with self.subTest(tool=tool, present=present):
                    files = [f"{stem}.list"] if present else []
                    sources = self.redirect_sources_dir(f"install-{tool}-{present}", files)
                    result = self.run_bash(
                        f'{body}if {tool}_install; then echo "STATUS 0"; else echo "STATUS $?"; fi'
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = result.stdout.splitlines()
                    if present:
                        self.assertEqual(lines, ["STATUS 1"])
                        self.assertIn(
                            f"Remove it by hand with: rm {sources}/{stem}.list", result.stderr
                        )
                        self.assertTrue((sources / f"{stem}.list").exists())
                    else:
                        self.assertEqual(lines[:2], ["KEYRING", "SOURCES"])
                        self.assertEqual(lines[-2:], ["APT", "STATUS 0"])

    def test_the_stem_is_the_name_install_registers(self) -> None:
        text = LINUX_INSTALLER.read_text(encoding="utf-8")
        for tool, stem in self.STEMS.items():
            self.assertRegex(text, rf"(?m)^    {tool}\) printf '{stem}' ;;$")
            self.assertRegex(text, rf'register_apt_source "{stem}" ')


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestMicrosoftFeedRows(LinuxFunctionsCase):
    """A host without Microsoft's feed reads unmanaged where an install would add it."""

    def probe(
        self,
        tool: str,
        arch: str,
        files: list[str],
        sdk: str,
        installed: str = "",
        target: str = "",
    ) -> str:
        self.redirect_sources_dir(
            f"sources-{tool}-{arch}-{'-'.join(files) or 'empty'}-{'sdk' if sdk else 'nosdk'}", files
        )
        body = f"""ARCH={arch}
dotnet_sdk_packages() {{ printf '%s' "{sdk}"; }}
printf '%s|%s' "$(tool_effective_status {tool} '{installed}' '{target}')" "$(dotnet_source)" """
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_an_installed_dotnet_keeps_its_status_without_the_feed(self) -> None:
        out = self.probe("dotnet", "amd64", [], "", installed="8.0.1", target="8.0.1")
        self.assertEqual(out.partition("|")[0], "current")

    def test_an_installed_powershell_reads_unmanaged_only_where_the_feed_would_be_added(
        self,
    ) -> None:
        cases: tuple[tuple[str, list[str], str], ...] = (
            ("amd64", [], "unmanaged"),
            ("amd64", ["microsoft-prod.sources"], "current"),
            ("arm64", [], "current"),
        )
        for arch, files, expected in cases:
            with self.subTest(arch=arch, files=files):
                out = self.probe(
                    "powershell", arch, files, "", installed="7.4.0-1", target="7.4.0-1"
                )
                self.assertEqual(out.partition("|")[0], expected)

    def test_dotnet_with_nothing_installed_says_the_install_refreshes_before_adding_the_feed(
        self,
    ) -> None:
        result = self.run_bash("""
MODE=install
tool_function() { printf 'stub_%s' "$2"; }
stub_version() { :; }
stub_target() { :; }
stub_source() { printf 'packages.microsoft.com'; }
stub_install() { echo "INSTALL RAN"; }
tool_effective_status() { printf 'unmanaged'; }
apply_tool dotnet
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("only where the refreshed lists show no distro SDK", result.stdout)
        self.assertIn("INSTALL RAN", result.stdout)

    def test_an_unmanaged_tool_with_nothing_installed_says_the_install_adds_the_feed(self) -> None:
        result = self.run_bash("""
MODE=install
tool_function() { printf 'stub_%s' "$2"; }
stub_version() { :; }
stub_target() { :; }
stub_source() { printf 'packages.microsoft.com'; }
stub_install() { echo "INSTALL RAN"; }
tool_effective_status() { printf 'unmanaged'; }
apply_tool powershell
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Microsoft's feed is not configured, so this install adds it", result.stdout)
        self.assertNotIn("installed without the sources file", result.stdout)
        self.assertIn("INSTALL RAN", result.stdout)

    def test_the_dotnet_note_checks_the_feed_and_the_architecture(self) -> None:
        cases: tuple[tuple[str, list[str], str], ...] = (
            ("amd64", [], "Microsoft's feed is not configured"),
            ("amd64", ["microsoft-prod.list"], "although Microsoft's feed is configured"),
            ("arm64", [], "carries amd64 only"),
            ("arm64", ["microsoft-prod.list"], "carries amd64 only"),
        )
        for arch, files, expected in cases:
            with self.subTest(arch=arch, files=files):
                self.redirect_sources_dir(f"note-{arch}-{'-'.join(files) or 'empty'}", files)
                result = self.run_bash(f"""ARCH={arch}
dotnet_sdk_packages() {{ :; }}
tool_note dotnet
printf '%s\\n' "${{NOTES[@]}}" """)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)

    def test_the_powershell_note_checks_the_architecture_and_the_feed(self) -> None:
        cases: tuple[tuple[str, list[str], str | None], ...] = (
            ("arm64", [], "carries amd64 only"),
            ("amd64", [], "Microsoft's repository is not configured"),
            ("amd64", ["microsoft-prod.sources"], None),
        )
        for arch, files, expected in cases:
            with self.subTest(arch=arch, files=files):
                self.redirect_sources_dir(f"pwsh-note-{arch}-{'-'.join(files) or 'empty'}", files)
                result = self.run_bash(f"""ARCH={arch}
unpackaged_copy_finding() {{ :; }}
tool_note powershell
printf '%s\\n' "${{NOTES[@]}}" """)
                self.assertEqual(result.returncode, 0, result.stderr)
                if expected is None:
                    self.assertEqual(result.stdout.strip(), "")
                else:
                    self.assertIn(expected, result.stdout)

    def test_each_host_state_reads_the_status_an_install_would_act_on(self) -> None:
        feed = ["microsoft-prod.sources"]
        cases: tuple[tuple[str, str, list[str], str, str, str], ...] = (
            ("powershell", "amd64", [], "", "", "unmanaged"),
            ("powershell", "amd64", feed, "", "", "unavailable"),
            ("powershell", "arm64", [], "", "", "unavailable"),
            ("dotnet", "amd64", [], "", "", "unmanaged|packages.microsoft.com"),
            (
                "dotnet",
                "amd64",
                ["microsoft-prod.list"],
                "",
                "",
                "unavailable|packages.microsoft.com",
            ),
            ("dotnet", "amd64", [], "dotnet-sdk-8.0", "8.0.1", "missing|distro"),
            ("dotnet", "arm64", [], "", "", "unavailable|distro"),
        )
        for tool, arch, files, sdk, target, expected in cases:
            with self.subTest(tool=tool, arch=arch, files=files, sdk=sdk):
                out = self.probe(tool, arch, files, sdk, target=target)
                status, _, source = out.partition("|")
                want_status, _, want_source = expected.partition("|")
                self.assertEqual(status, want_status)
                if tool == "dotnet":
                    self.assertEqual(source, want_source)


class TestInstallersNameTheBaselineLine(unittest.TestCase):
    """Each installer names the SDK line the global.json baseline selects.

    The installers name it rather than read the baseline, so each still runs fetched on its own.
    This is what makes a move of that baseline edit all three together.
    """

    def test_the_linux_line_is_the_baseline_line(self) -> None:
        major, minor = baseline_line()
        text = LINUX_INSTALLER.read_text(encoding="utf-8")
        self.assertRegex(text, rf'(?m)^readonly DOTNET_FLEET_LINE="{major}\.{minor}"$')

    def test_the_windows_major_is_the_baseline_major(self) -> None:
        major, _ = baseline_line()
        text = WINDOWS_INSTALLER.read_text(encoding="utf-8")
        self.assertRegex(text, rf"(?m)^\$DOTNET_MAJOR = {major}$")


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxDotnetSets(LinuxFunctionsCase):
    """The dotnet sets carry the fleet line beside the newest line, and the report reads the fleet line."""

    def setUp(self) -> None:
        super().setUp()
        major, minor = baseline_line()
        self.fleet = f"dotnet-sdk-{major}.{minor}"
        self.older = f"dotnet-sdk-{major - 1}.0"
        self.newer = f"dotnet-sdk-{major + 1}.0"
        self.redirect_sources_dir("sources.d", [])

    def install(
        self,
        feed: list[str],
        optional: bool = False,
        apt_install: str = 'echo "INSTALL $*"',
        source: str = "distro",
        requested: str = "dotnet",
    ) -> subprocess.CompletedProcess[str]:
        """Run `dotnet_install` with `feed` as the packages apt sees and `apt_install` as its body.

        `requested` is the tools the command line named, which the optional set needs dotnet among.
        It runs inside an `if`, as apply_tool runs it, where set -e is off.
        So the run's exit status is the function's own return, not an errexit stop at a failed call.
        """
        return self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
dotnet_source() {{ printf '%s' "{source}"; }}
apt_install() {{ {apt_install}; }}
dotnet_sdk_packages() {{ printf '%s\\n' {" ".join(feed)}; }}
WITH_OPTIONAL={"true" if optional else "false"}
REQUESTED=({requested})
DISTRO_ID=debian
DISTRO_VERSION=13
if dotnet_install; then exit 0; else exit "$?"; fi
""")

    def test_a_newest_line_install_is_recorded_as_a_change(self) -> None:
        """The row reads the fleet line, so the newest line's own move is what the summary needs."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ INSTALLED="$*"; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.fleet} {self.newer}; }}
WITH_OPTIONAL=false
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then printf '%s\\n' "${{CHANGED[@]}}"; else exit "$?"; fi
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"{self.newer} - -> 1.0"])

    def test_without_a_fleet_line_the_newest_line_is_recorded_once(self) -> None:
        """The row reads the newest line then, so apply_tool records it and dotnet_install does not."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ INSTALLED="$*"; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.newer}; }}
WITH_OPTIONAL=false
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
[[ ${{#CHANGED[@]}} -eq 0 ]] || printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 0"])

    def test_a_failed_optional_install_still_records_the_default_move(self) -> None:
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ [[ " $* " != *" {self.older} "* ]] || return 1; INSTALLED="$INSTALLED $*"; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.older} {self.fleet} {self.newer}; }}
WITH_OPTIONAL=true
REQUESTED=(dotnet)
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            ["STATUS 1", f"{self.newer} - -> 1.0", "dotnet - -> 1.0"],
        )

    def test_an_optional_line_install_is_recorded_as_a_change(self) -> None:
        """The row reads the fleet line, so a host current on the default lines still changed when an older line landed."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED="{self.fleet} {self.newer}"
apt_install() {{ INSTALLED="$INSTALLED $*"; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.older} {self.fleet} {self.newer}; }}
WITH_OPTIONAL=true
REQUESTED=(dotnet)
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
[[ ${{#CHANGED[@]}} -eq 0 ]] || printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 0", f"{self.older} - -> 1.0"])

    def test_a_default_set_failure_still_records_the_line_that_landed(self) -> None:
        """apt can land the newest line and then fail on the fleet line, and apply_tool records nothing for a failed tool."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ INSTALLED="$INSTALLED {self.newer}"; return 1; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_version() {{ apt_installed_version {self.fleet}; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.fleet} {self.newer}; }}
WITH_OPTIONAL=true
REQUESTED=(dotnet)
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 1", f"{self.newer} - -> 1.0"])

    def test_a_default_set_failure_still_records_the_row_move_when_the_fleet_line_landed(
        self,
    ) -> None:
        """apt can land the fleet line and then fail on the newest line, so the row it reads still moved."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ INSTALLED="$INSTALLED {self.fleet}"; return 1; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_version() {{ apt_installed_version {self.fleet}; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.fleet} {self.newer}; }}
WITH_OPTIONAL=true
REQUESTED=(dotnet)
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 1", "dotnet - -> 1.0"])

    def test_an_optional_set_failure_still_records_the_lines_that_landed(self) -> None:
        """apt can land the first older line and then fail on the second, so only the first is a change."""
        result = self.run_bash(f"""
apt_refresh() {{ :; }}
dotnet_feed() {{ return 0; }}
INSTALLED=""
apt_install() {{ if [[ " $* " == *" {self.older} "* ]]; then INSTALLED="$INSTALLED {self.older}"; return 1; fi; INSTALLED="$INSTALLED $*"; }}
apt_installed_version() {{ [[ " $INSTALLED " == *" $1 "* ]] && printf '1.0'; return 0; }}
dotnet_version() {{ apt_installed_version {self.fleet}; }}
dotnet_sdk_packages() {{ printf '%s\\n' {self.older} dotnet-sdk-7.0 {self.fleet} {self.newer}; }}
WITH_OPTIONAL=true
REQUESTED=(dotnet)
DISTRO_ID=debian
DISTRO_VERSION=13
CHANGED=()
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
printf '%s\\n' "${{CHANGED[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            ["STATUS 1", f"{self.newer} - -> 1.0", f"{self.older} - -> 1.0", "dotnet - -> 1.0"],
        )

    def test_an_empty_feed_fails_the_tool_and_lets_the_run_carry_on(self) -> None:
        result = self.install([])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("No .NET SDK package is available for debian 13", result.stderr)

    def test_the_fleet_line_installs_beside_a_newer_one(self) -> None:
        result = self.install([self.older, self.fleet, self.newer])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"INSTALL {self.fleet} {self.newer}"])

    def test_the_optional_set_skips_both_default_lines(self) -> None:
        result = self.install([self.older, self.fleet, self.newer], optional=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"INSTALL {self.fleet} {self.newer}", f"INSTALL {self.older}"],
        )

    def test_optional_without_dotnet_named_installs_only_the_default_lines(self) -> None:
        """--optional alone selects every optional tool, and the older lines also need dotnet named."""
        for requested in ("", "python"):
            with self.subTest(requested=requested):
                result = self.install(
                    [self.older, self.fleet, self.newer], optional=True, requested=requested
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [f"INSTALL {self.fleet} {self.newer}"])

    def test_a_failed_default_install_fails_the_tool(self) -> None:
        """apply_tool runs the install with set -e off, so the status has to be the function's own."""
        result = self.install(
            [self.older, self.fleet, self.newer],
            optional=True,
            apt_install=f'echo "INSTALL $*"; [[ " $* " != *" {self.fleet} "* ]]',
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"INSTALL {self.fleet} {self.newer}"])

    def test_a_failed_optional_install_fails_the_tool(self) -> None:
        result = self.install(
            [self.older, self.fleet, self.newer],
            optional=True,
            apt_install=f'echo "INSTALL $*"; [[ " $* " != *" {self.older} "* ]]',
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"INSTALL {self.fleet} {self.newer}", f"INSTALL {self.older}"],
        )

    def test_a_fleet_line_that_is_the_newest_installs_once(self) -> None:
        result = self.install([self.older, self.fleet])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"INSTALL {self.fleet}"])

    def test_a_distro_feed_without_the_fleet_line_installs_the_newest_and_carries_on(self) -> None:
        result = self.install([self.newer])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"INSTALL {self.newer}"])
        self.assertIn(f"The distro feed carries no {self.fleet}", result.stderr)
        self.assertIn("is the mixing that breaks a host", result.stderr)

    def test_microsoft_s_feed_without_the_fleet_line_is_named_as_such(self) -> None:
        result = self.install([self.newer], source="packages.microsoft.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Microsoft's feed carries no {self.fleet} for debian 13", result.stderr)
        self.assertNotIn("mixing", result.stderr)

    def report(self, feed: list[str], pending: str = "", versions: str = "1.0 1.1") -> list[str]:
        """The dotnet row's installed and target versions, then each note `tool_note` files for it.

        Each package's version is its own name, so a row shows which package it read. The `pending`
        package alone carries real versions instead, installed then candidate from `versions`, so
        `tool_status` judges them by dpkg's ordering.
        """
        have, want = versions.split()
        result = self.run_bash(f"""
dotnet_sdk_packages() {{ printf '%s\\n' {" ".join(feed)}; }}
apt_installed_version() {{ if [[ $1 == "{pending}" ]]; then printf '{have}'; else printf '%s' "$1"; fi; }}
apt_candidate_version() {{ if [[ $1 == "{pending}" ]]; then printf '{want}'; else printf '%s' "$1"; fi; }}
apt_missing() {{ :; }}
NOTES=()
NOTE_TEXTS=()
dotnet_version
echo
dotnet_target
echo
tool_note dotnet
[[ ${{#NOTES[@]}} -eq 0 ]] || printf '%s\\n' "${{NOTES[@]}}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_the_row_reports_the_fleet_line_over_a_newer_one(self) -> None:
        self.assertEqual(self.report([self.fleet, self.newer]), [self.fleet, self.fleet])

    @unittest.skipUnless(shutil.which("dpkg"), "tool_status orders versions with dpkg")
    def test_a_pending_newest_line_upgrade_is_noted(self) -> None:
        self.assertEqual(
            self.report([self.fleet, self.newer], pending=self.newer),
            [
                self.fleet,
                self.fleet,
                f"dotnet: {self.newer} is at 1.0 and the feed carries 1.1, --upgrade moves it",
            ],
        )

    @unittest.skipUnless(shutil.which("dpkg"), "tool_status orders versions with dpkg")
    def test_a_newest_line_ahead_of_its_candidate_is_not_noted(self) -> None:
        """apt never downgrades, so an installed version past the candidate has nothing to move."""
        self.assertEqual(
            self.report([self.fleet, self.newer], pending=self.newer, versions="1.2 1.1"),
            [self.fleet, self.fleet],
        )

    def test_without_a_fleet_line_a_pending_upgrade_is_the_row_s_alone(self) -> None:
        self.assertEqual(
            self.report([self.newer], pending=self.newer),
            [
                "1.0",
                "1.1",
                f"dotnet: the feed carries no {self.fleet}, the fleet default line",
            ],
        )

    def test_a_feed_without_the_fleet_line_is_noted_and_the_newest_reported(self) -> None:
        self.assertEqual(
            self.report([self.newer]),
            [
                self.newer,
                self.newer,
                f"dotnet: the feed carries no {self.fleet}, the fleet default line",
            ],
        )


WINDOWS_HARNESS = r"""
param([string]$Installer, [string]$Awkward, [string]$Mode)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('note', 'Get-NoteText', 'Show-Report', 'Resolve-Mode', 'die', 'Add-PathLengthNote', 'Get-PathLengthWarning', 'Add-DeveloperModeNote')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function Get-HostPathLength { 0 }
function Get-DeveloperMode { $true }
function Get-Tool { param([string]$Name) @{ Name = $Name } }
function Get-ToolState {
    param([hashtable]$Tool)
    if ($Tool.Name -eq 'jq') {
        return @{ Package = 'jqlang.jq'; Installed = $null; Rows = @(); Available = '1.8.2'; Scope = @(); Status = 'missing' }
    }
    if ($Tool.Name -eq 'dotnet') {
        return @{ Package = 'Microsoft.DotNet.SDK.10'; Installed = $null; Rows = @('8.0.1', '10.0.1'); Available = '10.0.1'; Scope = @('machine'); Status = 'multiple' }
    }
    return @{ Package = 'astral-sh.uv'; Installed = '0.12.4'; Rows = @('0.12.4'); Available = '0.12.4'; Scope = @('user', 'machine'); Status = 'current' }
}
function Add-ToolNote { param([hashtable]$Tool, [hashtable]$State) if ($Tool.Name -eq 'jq') { note 'jq' $Awkward } }
$NOTES = @()
$NOTE_TEXTS = @()
$WINGET_NOTE = $env:FIXTURE_WINGET_NOTE
$JSON_OUTPUT = $true
$ELEVATED = $true
$SELECTED = @('jq', 'uv', 'dotnet')
if ($Mode) {
    $ACTIONS = [ordered]@{ report = $false; install = $false; list = $false }
    $ACTIONS[$Mode] = $true
    Resolve-Mode
} else {
    Show-Report
}
"""


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxFailedDownloads(LinuxFunctionsCase):
    """A download that never arrives fails its tool, and a key that does not verify ends the run."""

    STUBS = """
MODE=upgrade
ASSUME_YES=true
CODENAME=trixie
DISTRO_ID=debian
REFUSED=$1
fetch() {
    local out="" url="${!#}"
    while [[ $# -gt 1 ]]; do
        [[ $1 != -o ]] || out=$2
        shift
    done
    if [[ -n $REFUSED && $url == *$REFUSED* ]]; then
        printf 'REFUSED %s\\n' "$url" >&2
        return 1
    fi
    printf '[{"version":"v24.1.0","lts":"Name"}]\\n' >"$out"
}
gpg() { cat; }
gpgv() { return 0; }
ensure_prerequisites() { :; }
package_installed() { return 1; }
op_arch_supported() { return 0; }
op_version() { :; }
unowned_command_path() { :; }
run_root() { printf 'ROOT %s\\n' "$*"; }
write_sources() { printf 'SOURCE %s\\n' "$1"; }
apt_install() { printf 'APT %s\\n' "$*"; }
apt_install_displacing() { printf 'APT %s\\n' "$1"; }
"""

    def test_each_failed_download_fails_the_tool_and_changes_nothing(self) -> None:
        cases = {
            "gh": ("githubcli-archive-keyring.gpg", "/InRelease"),
            "node": ("nodejs.org", "nodesource-repo.gpg.key", "/InRelease"),
            "docker": ("/gpg", "/InRelease"),
            "op": ("1password.asc", "/InRelease"),
        }
        for tool, refusals in cases.items():
            for refused in refusals:
                with self.subTest(tool=tool, refused=refused):
                    # An installer runs with errexit off under apply_tool, as under the `if` here.
                    body = f"""{self.STUBS}
if {tool}_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
                    result = self.run_bash(body, refused)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(), ["STATUS 1"], result.stderr)
                    self.assertIn("REFUSED ", result.stderr)

    def test_the_run_goes_on_past_a_failed_tool_and_names_it(self) -> None:
        body = f"""{self.STUBS}
SELECTED=(node after)
REPO_PACKAGES[after]=after-package
confirm() {{ :; }}
node_version() {{ :; }}
node_target() {{ :; }}
tool_effective_status() {{ printf 'missing'; }}
apt_installed_version() {{ :; }}
apt_candidate_version() {{ printf '1.0'; }}
apply"""
        result = self.run_bash(body, "nodejs.org")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("APT after-package", result.stdout)
        self.assertIn("Failed: node\n", result.stderr)

    def test_a_key_that_does_not_sign_its_repository_ends_the_run(self) -> None:
        body = f"""{self.STUBS}
gpgv() {{ return 1; }}
if gh_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("does not sign the repository", result.stderr)

    def test_a_downloaded_key_that_will_not_dearmor_ends_the_run(self) -> None:
        body = f"""{self.STUBS}
gpg() {{ return 2; }}
if docker_install; then echo "STATUS 0"; else echo "STATUS $?"; fi"""
        result = self.run_bash(body)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("Cannot dearmor the key", result.stderr)


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxInstallRefusals(LinuxFunctionsCase):
    """A refusal ends the run and a missing Microsoft feed fails only its tool."""

    def setUp(self) -> None:
        super().setUp()
        self.redirect_sources_dir("sources.d", [])

    def test_a_missing_microsoft_feed_fails_the_powershell_tool_only(self) -> None:
        result = self.run_bash("""
ARCH=amd64
DISTRO_ID=example
DISTRO_VERSION=1
fetch() { return 1; }
apt_install() { echo "APT $*"; }
if powershell_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 1"])
        self.assertIn(
            "Microsoft publishes no feed for example 1, or the download failed", result.stderr
        )

    def test_a_missing_microsoft_feed_fails_the_dotnet_tool_and_the_run_carries_on(self) -> None:
        result = self.run_bash("""
ARCH=amd64
DISTRO_ID=example
DISTRO_VERSION=1
apt_refresh() { :; }
dotnet_sdk_latest() { :; }
fetch() { return 1; }
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 1"])

    def test_an_unsupported_architecture_without_a_distro_sdk_is_a_skip_not_a_failure(self) -> None:
        result = self.run_bash("""
ARCH=arm64
apt_refresh() { :; }
dotnet_sdk_latest() { :; }
if dotnet_install; then echo "STATUS 0"; else echo "STATUS $?"; fi
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["STATUS 0"])

    def test_apply_tool_collects_the_failed_feed_and_returns(self) -> None:
        result = self.run_bash("""
ARCH=amd64
DISTRO_ID=example
DISTRO_VERSION=1
MODE=install
DRY_RUN=false
fetch() { return 1; }
tool_function() { printf 'powershell_%s' "$2"; }
powershell_version() { :; }
powershell_target() { :; }
tool_effective_status() { printf 'missing'; }
package_copy_ahead() { :; }
package_overwrites() { :; }
apply_tool powershell
echo "FAILED ${FAILED[*]}"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "FAILED powershell")

    def test_an_unmanaged_gh_says_upgrade_moves_it(self) -> None:
        result = self.run_bash("""
MODE=install
tool_function() { printf 'stub_%s' "$2"; }
stub_version() { printf '2.0.0-1'; }
stub_target() { printf '2.1.0'; }
stub_source() { printf 'cli.github.com'; }
stub_install() { echo "INSTALL RAN"; }
tool_effective_status() { printf 'unmanaged'; }
apply_tool gh
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "this install configures the repository at cli.github.com and --upgrade moves it, unless a warning below names what stops it",
            result.stdout,
        )
        self.assertNotIn("this run moves it", result.stdout)

    def test_an_unmanaged_gh_under_upgrade_says_it_is_moving(self) -> None:
        result = self.run_bash("""
MODE=upgrade
tool_function() { printf 'stub_%s' "$2"; }
stub_version() { printf '2.0.0-1'; }
stub_target() { printf '2.1.0'; }
stub_source() { printf 'cli.github.com'; }
stub_install() { :; }
tool_effective_status() { printf 'unmanaged'; }
apply_tool gh
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "this run moves it to cli.github.com, unless a warning below names what stops it",
            result.stdout,
        )


@unittest.skipUnless(sys.platform == "linux", "drives the Linux installer's own functions")
class TestLinuxSudoTimestamp(LinuxFunctionsCase):
    """A file already setting the user's timestamp option is named, and the run changes nothing."""

    def configure(self, elsewhere: str, *, current: bool = False) -> tuple[int, list[str], str]:
        """Run the action over stubs, with `elsewhere` as the settings the sudoers scan finds.

        `sudo_as` stands in for sudo, so nothing is elevated and no real sudoers file is read.
        """
        (self.dir / "elsewhere").write_text(elsewhere, encoding="utf-8")
        result = self.run_bash(f"""SUDO=(sudo_as)
ASSUME_YES=true
sudo_as() {{
    case "$1" in
    visudo) return 0 ;;
    cmp) return {0 if current else 1} ;;
    sh) cat "{self.dir / "elsewhere"}" ;;
    *) echo "UNEXPECTED $*"; return 1 ;;
    esac
}}
run_root() {{ echo "ROOT $1"; }}
sudo_target_user() {{ printf 'example.user'; }}
id() {{ :; }}
sudo_parses() {{ return 0; }}
sudo_timestamp_report() {{ echo REPORTED; }}
configure_sudo_timestamp""")
        self.assertNotIn("UNEXPECTED", result.stdout)
        return result.returncode, result.stdout.splitlines(), result.stderr

    def test_the_users_own_older_setting_stops_the_run_and_names_the_fix(self) -> None:
        drop_in = "/etc/sudoers.d/10-older"
        cases = {
            drop_in: [f"sudo visudo -f {drop_in}", f"sudo rm {drop_in}"],
            "/etc/sudoers": ["with: sudo visudo"],
        }
        for file, commands in cases.items():
            for current in (False, True):
                with self.subTest(file=file, current=current):
                    status, lines, stderr = self.configure(
                        f"{file}:3:Defaults:example.user timestamp_type=global", current=current
                    )
                    self.assertEqual(status, 1)
                    self.assertFalse([line for line in lines if line.startswith("ROOT")], lines)
                    self.assertNotIn("REPORTED", lines)
                    for command in commands:
                        self.assertTrue(any(line.endswith(command) for line in lines), lines)
                    self.assertIn(f"{file} already sets example.user's timestamp option", stderr)

    def test_another_users_setting_is_reported_and_stops_nothing(self) -> None:
        line = "/etc/sudoers.d/10-older:3:Defaults:exampleXuser timestamp_type=global"
        status, lines, stderr = self.configure(line)
        self.assertEqual(status, 0, stderr)
        self.assertIn(f"  {line}", lines)
        self.assertEqual(
            [entry for entry in lines if entry.startswith("ROOT")], ["ROOT install", "ROOT mv"]
        )

    def test_a_drop_in_already_right_is_left_alone(self) -> None:
        status, lines, stderr = self.configure("", current=True)
        self.assertEqual(status, 0, stderr)
        self.assertIn("REPORTED", lines)
        self.assertFalse([line for line in lines if line.startswith("ROOT")], lines)


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsJsonReport(unittest.TestCase):
    """`install-tools.ps1 -Json`, driven through the script's own functions with winget stubbed."""

    def run_harness(
        self, mode: str = "", winget_note: str = ""
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            harness = Path(directory, "harness.ps1")
            harness.write_text(WINDOWS_HARNESS, encoding="utf-8")
            return subprocess.run(
                [
                    "pwsh",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(harness),
                    "-Installer",
                    str(WINDOWS_INSTALLER),
                    "-Awkward",
                    AWKWARD,
                    "-Mode",
                    mode,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=120,
                env={**os.environ, "FIXTURE_WINGET_NOTE": winget_note},
            )

    def test_a_winget_reached_off_path_is_the_reports_first_note(self) -> None:
        result = self.run_harness(winget_note="winget is reached through WINGET-PATH")
        self.assertEqual(result.returncode, 0, result.stderr)
        report: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(report["notes"][0], "winget is reached through WINGET-PATH")
        self.assertEqual(len(report["notes"]), 2)
        self.assertEqual([row["notes"] for row in report["tools"]], [[AWKWARD], [], []])

    def test_report_writes_each_row_and_files_each_note(self) -> None:
        result = self.run_harness()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.isascii(), result.stdout)
        report: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["platform"], "windows")
        self.assertEqual(
            report["tools"],
            [
                {
                    "tool": "jq",
                    "installed": None,
                    "available": "1.8.2",
                    "source": "jqlang.jq",
                    "mechanism": "winget",
                    "status": "missing",
                    "scope": [],
                    "notes": [AWKWARD],
                },
                {
                    "tool": "uv",
                    "installed": "0.12.4",
                    "available": "0.12.4",
                    "source": "astral-sh.uv",
                    "mechanism": "winget",
                    "status": "current",
                    "scope": ["user", "machine"],
                    "notes": [],
                },
                {
                    "tool": "dotnet",
                    "installed": None,
                    "available": "10.0.1",
                    "source": "Microsoft.DotNet.SDK.10",
                    "mechanism": "winget",
                    "status": "multiple",
                    "scope": ["machine"],
                    "notes": [],
                },
            ],
        )
        self.assertEqual(len(report["notes"]), 1)
        self.assertIn("elevated", report["notes"][0])

    def test_json_is_refused_beside_another_action(self) -> None:
        for mode in ("install", "list"):
            with self.subTest(mode=mode):
                result = self.run_harness(mode)
                self.assertEqual(result.returncode, 1)
                self.assertIn("-Json", result.stderr)


WINGET_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Read-WingetTable', 'Test-WingetVersion', 'Resolve-InstalledVersion', 'Get-VersionKey', 'Compare-HostVersion', 'Get-ToolStatus')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:EXPLICIT = @()
function Get-ExplicitUpgrade { return $script:EXPLICIT }
$results = [ordered]@{}
foreach ($case in (Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json).PSObject.Properties) {
    $script:EXPLICIT = @(if ($case.Value.PSObject.Properties['explicit']) { $case.Value.explicit })
    $rows = Read-WingetTable -Text $case.Value.table -Id 'jqlang.jq'
    $installed = Resolve-InstalledVersion -Version $rows
    $state = @{ Readable = $true; Rows = $rows; Installed = $installed; Available = '1.8.2'; Package = 'jqlang.jq' }
    $status = Get-ToolStatus -Tool @{ Name = 'jq'; Probe = 'jq' } -State $state
    $results[$case.Name] = [ordered]@{ rows = @($rows); installed = $installed; status = $status }
}
$results | ConvertTo-Json -Depth 4
"""

UNREAD_APPLY_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Show-Report', 'Invoke-ToolApply', 'Assert-ScopeMatch', 'Get-NoteText', 'note', 'Add-PathLengthNote', 'Get-PathLengthWarning', 'Add-DeveloperModeNote')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
function log { param([string]$Message = '') Write-Host "LOG $Message" }
function info { param([string]$Message) Write-Host "INFO $Message" }
function warn { param([string]$Message) Write-Host "WARN $Message" }
function die { param([string]$Message) throw $Message }
function Get-HostPathLength { 0 }
function Get-DeveloperMode { $true }
function Get-Tool { param([string]$Name) @{ Name = $Name; Package = 'jqlang.jq'; Probe = 'jq'; Optional = @() } }
function Get-ToolState {
    param([hashtable]$Tool)
    return @{ Package = 'jqlang.jq'; Installed = $null; Rows = @('Unknown'); Readable = $true; Available = '1.8.2'; Scope = @('user'); Status = 'unknown' }
}
function Add-ToolNote { param([hashtable]$Tool, [hashtable]$State) }
function Invoke-WingetInstall { param([string]$Id) Write-Host "INSTALL $Id"; return 0 }
function Invoke-WingetUpgrade { param([string]$Id) Write-Host "UPGRADE $Id"; return 0 }
$NOTES = @()
$NOTE_TEXTS = @()
$WINGET_NOTE = $null
$JSON_OUTPUT = $false
$ELEVATED = $true
$SELECTED = @('jq')
$FAILED = @()
$WANT_SCOPE = $null
$WITH_OPTIONAL = $false
$MODE = 'install'
Show-Report
Invoke-ToolApply -ToolName 'jq'
"""


def winget_list(*versions: str) -> str:
    """A `winget list` table carrying one row per version for the id the harness asks about."""
    lines = [
        "Name   Id         Version  Available Source",
        "-------------------------------------------",
        *(f"jq     jqlang.jq  {version:<8} 1.8.2     winget" for version in versions),
    ]
    return "\n".join(lines)


def run_pwsh_harness(harness_text: str, cases: object) -> subprocess.CompletedProcess[str]:
    """Run a harness against the Windows installer, handing it `cases` as a JSON file."""
    with tempfile.TemporaryDirectory() as directory:
        harness = Path(directory, "harness.ps1")
        harness.write_text(harness_text, encoding="utf-8")
        data = Path(directory, "cases.json")
        data.write_text(json.dumps(cases), encoding="utf-8")
        return subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(harness),
                "-Installer",
                str(WINDOWS_INSTALLER),
                "-Cases",
                str(data),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsInstalledVersion(unittest.TestCase):
    """A Version column token that is not a version leaves the installed version unread."""

    def test_a_non_version_token_is_unread_rather_than_installed(self) -> None:
        cases = {
            "unknown": {"table": winget_list("Unknown")},
            "below": {"table": winget_list("<")},
            "above": {"table": winget_list(">")},
            "unknown beside a version": {"table": winget_list("Unknown", "1.8.1")},
            "unknown and self-updating": {
                "table": winget_list("Unknown"),
                "explicit": ["jqlang.jq"],
            },
            "one version": {"table": winget_list("1.8.1")},
            "majors differ": {"table": winget_list("1.8.1", "2.0.0")},
        }
        result = run_pwsh_harness(WINGET_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "unknown": {"rows": ["Unknown"], "installed": None, "status": "unknown"},
                "below": {"rows": ["<"], "installed": None, "status": "unknown"},
                "above": {"rows": [">"], "installed": None, "status": "unknown"},
                "unknown beside a version": {
                    "rows": ["Unknown", "1.8.1"],
                    "installed": None,
                    "status": "unknown",
                },
                "unknown and self-updating": {
                    "rows": ["Unknown"],
                    "installed": None,
                    "status": "self-updating",
                },
                "one version": {"rows": ["1.8.1"], "installed": "1.8.1", "status": "outdated"},
                "majors differ": {
                    "rows": ["1.8.1", "2.0.0"],
                    "installed": None,
                    "status": "multiple",
                },
            },
        )

    def test_the_report_prints_the_row_and_install_leaves_the_tool_alone(self) -> None:
        result = run_pwsh_harness(UNREAD_APPLY_HARNESS, {})
        self.assertEqual(result.returncode, 0, result.stderr)
        reported = [
            line.split() for line in result.stdout.splitlines() if line.startswith("LOG jq ")
        ]
        self.assertEqual([row[:3] for row in reported], [["LOG", "jq", "Unknown"]], result.stdout)
        self.assertIn("no version comparison is possible", result.stdout)
        self.assertNotIn("INSTALL ", result.stdout)
        self.assertNotIn("UPGRADE ", result.stdout)


# The registry and the optional list are the script's own assignments, read out of its syntax tree rather than restated.
SELECTION_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Resolve-Selection', 'Show-List', 'Get-Tool')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$assigned = @('DOTNET_MAJOR', 'TOOLS', 'OPTIONAL_TOOLS')
foreach ($statement in $ast.EndBlock.Statements) {
    if ($statement -is [System.Management.Automation.Language.AssignmentStatementAst] -and $assigned -contains $statement.Left.VariablePath.UserPath) {
        . ([scriptblock]::Create($statement.Extent.Text))
    }
}
function die { param([string]$Message) throw $Message }
$script:LINES = @()
function log { param([string]$Message = '') $script:LINES += $Message }
$results = [ordered]@{}
foreach ($case in (Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json).PSObject.Properties) {
    $script:WANT_TOOLS = @($case.Value.want)
    $script:WITH_OPTIONAL = [bool]$case.Value.optional
    $script:MODE = $case.Value.mode
    $script:SELECTED = Resolve-Selection
    $script:LINES = @()
    if ($script:MODE -eq 'list') { Show-List }
    $results[$case.Name] = [ordered]@{ selected = @($script:SELECTED); lines = @($script:LINES) }
}
$results | ConvertTo-Json -Depth 4
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsOptionalTools(unittest.TestCase):
    """An optional tool joins the default selection only under -Optional, as on Linux, and -List shows it."""

    def setUp(self) -> None:
        cases = {
            "default": {"want": [], "optional": False, "mode": "report"},
            "optional": {"want": [], "optional": True, "mode": "install"},
            "named": {"want": ["op"], "optional": False, "mode": "install"},
            "list": {"want": [], "optional": False, "mode": "list"},
        }
        result = run_pwsh_harness(SELECTION_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.results: dict[str, Any] = json.loads(result.stdout)

    def test_the_default_selection_leaves_the_optional_tool_out(self) -> None:
        selected = self.results["default"]["selected"]
        self.assertNotIn("op", selected)
        self.assertIn("gh", selected)

    def test_optional_brings_it_in_and_naming_it_selects_it(self) -> None:
        self.assertIn("op", self.results["optional"]["selected"])
        self.assertEqual(self.results["named"]["selected"], ["op"])

    def test_the_list_shows_it_and_marks_it_as_the_optional_tool(self) -> None:
        self.assertIn("op", self.results["list"]["selected"])
        rows = {line.split()[0]: line for line in self.results["list"]["lines"][1:]}
        self.assertIn("AgileBits.1Password.CLI", rows["op"])
        self.assertIn("(optional tool)", rows["op"])
        self.assertNotIn("(optional tool)", rows["gh"])


SDK11 = "Microsoft.DotNet.SDK.11"
SDK10 = "Microsoft.DotNet.SDK.10"
SDK9 = "Microsoft.DotNet.SDK.9"
SDK8 = "Microsoft.DotNet.SDK.8"

DOTNET_SDK_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Read-DotnetSdkList', 'Get-UntrackedDotnetSdk', 'Get-VersionKey', 'Compare-HostVersion')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$optional = @('Microsoft.DotNet.SDK.11', 'Microsoft.DotNet.SDK.9')
$results = [ordered]@{}
foreach ($case in (Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json).PSObject.Properties) {
    $answers = $case.Value.PSObject.Properties['listed']
    function Test-WingetListed { param([string]$Id) if ($answers) { return $answers.Value.$Id } return $false }
    $sdk = Read-DotnetSdkList -Line @($case.Value.listing)
    $results[$case.Name] = [ordered]@{ sdk = $sdk; untracked = (Get-UntrackedDotnetSdk -Installed $case.Value.installed -Sdk $sdk -Optional $optional) }
}
$results | ConvertTo-Json -Depth 4
"""


def dotnet_sdks(*versions: str) -> list[str]:
    """The lines `dotnet --list-sdks` prints, one per version, each beside a made-up sdk directory."""
    return [f"{version} [X:\\dotnet\\sdk]" for version in versions]


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsUntrackedDotnetSdk(unittest.TestCase):
    """An SDK newer than the one winget installed is named, whoever installed it."""

    def test_only_an_sdk_newer_than_winget_s_copy_is_named(self) -> None:
        cases = {
            "preview ahead of winget": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("9.0.205", "10.0.303", "10.0.400-preview.0.1", "8.0.319"),
            },
            "newest of several ahead": {
                "installed": "10.0.111",
                "listing": dotnet_sdks("10.0.400-preview.0.1", "10.0.204", "10.0.303"),
            },
            "a release beside its own preview": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.400-preview.0.1", "10.0.400"),
            },
            "a release listed ahead of its own preview": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.400", "10.0.400-preview.0.1"),
            },
            "the later of two prereleases": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.400-preview.0.1", "10.0.400-rc.2.1"),
            },
            "winget holds the newest": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("8.0.319", "10.0.204", "10.0.303"),
            },
            "a preview of winget's own release": {
                "installed": "10.0.400",
                "listing": dotnet_sdks("10.0.400-rc.1.2", "10.0.400"),
            },
            "winget version unread": {
                "installed": "",
                "listing": dotnet_sdks("10.0.400"),
            },
            "listing carries no sdk": {
                "installed": "10.0.303",
                "listing": ["", "No .NET SDKs were found."],
            },
            "winget lists the newer major": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.303", "11.0.100-rc.1", "11.0.101"),
                "listed": {SDK11: True},
            },
            "winget lists the newer major and not a newer build of its own": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.303", "10.0.400", "11.0.101"),
                "listed": {SDK11: True},
            },
            "winget lists another major": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.303", "11.0.101", "12.0.100-preview.1"),
                "listed": {SDK11: True},
            },
            "winget does not answer for the newer major": {
                "installed": "10.0.303",
                "listing": dotnet_sdks("10.0.303", "11.0.101"),
                "listed": {SDK11: None},
            },
        }
        result = run_pwsh_harness(DOTNET_SDK_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {name: value["untracked"] for name, value in json.loads(result.stdout).items()},
            {
                "preview ahead of winget": "10.0.400-preview.0.1",
                "newest of several ahead": "10.0.400-preview.0.1",
                "a release beside its own preview": "10.0.400",
                "a release listed ahead of its own preview": "10.0.400",
                "the later of two prereleases": "10.0.400-rc.2.1",
                "winget holds the newest": None,
                "a preview of winget's own release": None,
                "winget version unread": None,
                "listing carries no sdk": None,
                "winget lists the newer major": None,
                "winget lists the newer major and not a newer build of its own": "10.0.400",
                "winget lists another major": "12.0.100-preview.1",
                "winget does not answer for the newer major": "11.0.101",
            },
        )

    def test_the_listing_is_read_down_to_its_versions(self) -> None:
        cases = {"listing": {"installed": "", "listing": dotnet_sdks("8.0.319", "10.0.100-rc.1")}}
        result = run_pwsh_harness(DOTNET_SDK_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["listing"]["sdk"], ["8.0.319", "10.0.100-rc.1"])


DOTNET_NOTE_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$PSNativeCommandUseErrorActionPreference = $false
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Add-ToolNote', 'note', 'Get-DotnetSdk', 'Read-DotnetSdkList', 'Get-UntrackedDotnetSdk', 'Get-VersionKey', 'Compare-HostVersion', 'Test-WingetListed')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
function Get-WingetInstalled { param([string]$Id) if ($Id -eq $case.Value.listed) { return , @('Unknown') } return , @() }
$WITH_OPTIONAL = $true
$WANT_TOOLS = @('dotnet')
$tool = @{ Name = 'dotnet'; Package = 'Microsoft.DotNet.SDK.10'; Probe = 'dotnet'; Optional = @('Microsoft.DotNet.SDK.11') }
$results = [ordered]@{}
foreach ($case in (Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json).PSObject.Properties) {
    $env:PATH = $case.Value.path
    $NOTES = @()
    $NOTE_TEXTS = @()
    $state = @{ Package = 'Microsoft.DotNet.SDK.10'; Installed = $case.Value.installed; Rows = @(); Scope = @(); Status = 'current' }
    Add-ToolNote -Tool $tool -State $state
    $results[$case.Name] = @($NOTES)
}
$results | ConvertTo-Json -Depth 4
"""


def write_dotnet_stub(directory: Path, exit_code: int, *versions: str) -> None:
    """A `dotnet` on `directory` that prints `versions` as `--list-sdks` does, then exits `exit_code`.

    Any other argument exits 9 printing nothing, so a caller asking for the wrong listing reads none.
    """
    if sys.platform == "win32":
        lines = [
            "@echo off",
            'if not "%~1"=="--list-sdks" exit /b 9',
            *(f"echo {version} [X:\\dotnet\\sdk]" for version in versions),
        ]
        Path(directory, "dotnet.cmd").write_text(
            "\r\n".join([*lines, f"exit /b {exit_code}", ""]), encoding="ascii"
        )
    else:
        lines = [
            "#!/bin/sh",
            '[ "$1" = --list-sdks ] || exit 9',
            *(f"echo '{version} [/dotnet/sdk]'" for version in versions),
        ]
        stub = Path(directory, "dotnet")
        stub.write_text("\n".join([*lines, f"exit {exit_code}", ""]), encoding="ascii")
        stub.chmod(0o755)


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsUntrackedDotnetNote(unittest.TestCase):
    """The dotnet row's note, driven through `Add-ToolNote` with a stub `dotnet` alone on PATH."""

    def test_the_note_follows_what_dotnet_lists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = {name: Path(directory, name) for name in ("newer", "failing", "absent", "next")}
            for path in paths.values():
                path.mkdir()
            write_dotnet_stub(paths["newer"], 0, "10.0.303", "10.0.400-preview.0.1", "10.0.400")
            write_dotnet_stub(paths["failing"], 3, "10.0.400")
            write_dotnet_stub(paths["next"], 0, "10.0.303", "11.0.101")
            cases = {
                "newer": {"path": str(paths["newer"]), "installed": "10.0.303"},
                "failing": {"path": str(paths["failing"]), "installed": "10.0.303"},
                "absent": {"path": str(paths["absent"]), "installed": "10.0.303"},
                "unread": {"path": str(paths["newer"]), "installed": ""},
                "next": {"path": str(paths["next"]), "installed": "10.0.303"},
                "listed next": {"path": str(paths["next"]), "installed": "10.0.303"},
            }
            for name, case in cases.items():
                case["listed"] = SDK11 if name == "listed next" else ""
            result = run_pwsh_harness(DOTNET_NOTE_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes: dict[str, Any] = json.loads(result.stdout)
        self.assertEqual(len(notes["newer"]), 1, notes)
        self.assertTrue(notes["newer"][0].startswith("dotnet: dotnet --list-sdks holds 10.0.400,"))
        self.assertIn("newer than the 10.0.303 winget installed", notes["newer"][0])
        self.assertIn("other than Microsoft.DotNet.SDK.10", notes["newer"][0])
        self.assertTrue(notes["next"][0].startswith("dotnet: dotnet --list-sdks holds 11.0.101,"))
        self.assertEqual(
            {name: notes[name] for name in ("failing", "absent", "unread", "listed next")},
            {"failing": [], "absent": [], "unread": [], "listed next": []},
        )


FAILURE_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Get-InstallerFailureReason', 'Select-FailureEntry', 'Get-InstallRoot', 'Get-ToolHolder')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
$results = [ordered]@{}
foreach ($probe in $case.reasons) {
    $reason = Get-InstallerFailureReason -Id $probe.id -Since ([datetime]$probe.since) -Directory $case.directory
    $results["reason $($probe.id) $($probe.since)"] = [ordered]@{
        log = [bool]$reason.Log
        entries = @($reason.Entries)
        winget_log = [bool]$reason.WingetLog
        winget_entries = @($reason.WingetEntries)
        in_use = $reason.InUse
    }
}
$held = [System.IO.File]::Open((Join-Path $case.directory $case.locked), 'Open', 'Read', 'None')
try {
    $reason = Get-InstallerFailureReason -Id 'Locked.Tool' -Since ([datetime]'2000-01-01') -Directory $case.directory
    $results['locked'] = [ordered]@{ winget_log = [bool]$reason.WingetLog; winget_entries = @($reason.WingetEntries) }
} finally {
    $held.Dispose()
}
$env:ProgramFiles = 'C:\PF'
${env:ProgramFiles(x86)} = 'C:\PF86'
$env:LOCALAPPDATA = 'C:\LAD'
$results['roots'] = @($case.roots | ForEach-Object { [string](Get-InstallRoot -Path $_) })
$results['absent holders'] = @(
    (Get-ToolHolder -Probe 'no-such-tool-on-path').Count
    (Get-ToolHolder -Probe 'no-such-tool-on-path' -Executable '').Count
    (Get-ToolHolder -Probe 'pwsh' -PortableOnly).Count
)
if ($IsWindows) {
    # This harness runs as pwsh from a directory none of the containers above name, so the name fallback finds it, and a tree read from a file elsewhere does not.
    # Read back through Get-Item, which expands an 8.3 short path such as a hosted runner's temp directory, so the container and the file it holds are compared in the same form.
    $env:LOCALAPPDATA = Join-Path (Get-Item -LiteralPath $case.directory).FullName 'LAD'
    $elsewhere = Join-Path $env:LOCALAPPDATA 'Programs\Tool\tool.exe'
    $byName = Get-ToolHolder -Probe 'pwsh'
    $byTree = Get-ToolHolder -Probe 'pwsh' -Executable $elsewhere
    $results['scoped holders'] = @(
        [bool]($byName | Where-Object { $_.Id -eq $PID })
        [bool]($byTree | Where-Object { $_.Id -eq $PID })
        $byTree.Count
    )
}
$results | ConvertTo-Json -Depth 4
"""

WRITE_FAILURE_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Write-InstallFailure')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:LINES = @()
function warn { param([string]$Message) $script:LINES += "WARN $Message" }
function info { param([string]$Message) $script:LINES += "INFO $Message" }
function Hide-Home { param([string]$Path) return 'LOG' }
function Get-ToolHolder {
    param([string]$Probe, [string]$Executable)
    $script:LINES += "HOLDERS $Probe $Executable".TrimEnd()
    return , @([pscustomobject]@{ ProcessName = 'helper'; Id = 1234 }, [pscustomobject]@{ ProcessName = 'bash'; Id = 99 })
}
$results = [ordered]@{}
foreach ($case in (Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json).PSObject.Properties) {
    $script:REASON = @{
        Log = 'C:\log.log'
        Entries = @($case.Value.entries | ForEach-Object { $_ -replace '<HOME>', $HOME.Replace('$', '$$') })
        WingetLog = 'C:\winget.log'
        WingetEntries = @(if ($case.Value.PSObject.Properties['winget_entries']) { $case.Value.winget_entries | ForEach-Object { $_ -replace '<HOME>', $HOME.Replace('$', '$$') } })
        InUse = [bool]($case.Value.PSObject.Properties['in_use'] -and $case.Value.in_use)
    }
    if ($script:REASON.Entries.Count -eq 0) { $script:REASON.Log = $null }
    if ($script:REASON.WingetEntries.Count -eq 0) { $script:REASON.WingetLog = $null }
    function Get-InstallerFailureReason { param([string]$Id, [datetime]$Since) return $script:REASON }
    $script:LINES = @()
    Write-InstallFailure -ToolName 'tool' -Package 'Example.Tool' -Code $case.Value.code -Since (Get-Date) -Probe 'tool' -Executable $case.Value.executable
    $results[$case.Name] = @($script:LINES | ForEach-Object { $_.Replace($HOME, '<HOME>') })
}
$results | ConvertTo-Json -Depth 4
"""

INNO_LOG = [
    "2026-01-02 03:04:05.100   Log opened.",
    "2026-01-02 03:04:05.300   Successfully imported the DLL function. Delay loaded? No",
    "2026-01-02 03:04:06.000   Defaulting to Cancel for suppressed message box (Retry/Cancel):",
    "                          The following process(es) use Example Tool:",
    "                          ",
    "                          helper.exe (PID 1234)",
    "                          Please terminate those processes and retry.",
    "2026-01-02 03:04:06.001   Failed to proceed to next wizard page; aborting.",
    "2026-01-02 03:04:06.002   Deinitializing Setup.",
]

PORTABLE_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Portable.Tool'",
    "2026-01-02 03:04:05.200 <I> [CLI ] Deleting portable exe at: C:\\LAD\\Portable.Tool_x\\tool.exe",
    (
        "2026-01-02 03:04:05.300 <E> [CLI ] Caught std::exception: remove: Access is denied.:"
        ' "C:\\LAD\\Portable.Tool_x\\tool.exe"'
    ),
    "2026-01-02 03:04:05.301 <E> [CLI ] Portable installer failed: 2316632067",
    "2026-01-02 03:04:05.302 <E> [CLI ] Terminating context: 0x8a150052 at C:\\src\\InstallFlow.cpp:239",
]

OTHER_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Portable.Tool.Extra'",
    "2026-01-02 03:04:05.300 <E> [CLI ] Caught std::exception: remove: Access is denied.",
]

HYPHEN_NEIGHBOR_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Portable.Tool-Extra'",
    "2026-01-02 03:04:05.200 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Vendor-Portable.Tool'",
    "2026-01-02 03:04:05.300 <E> [CLI ] A neighboring package's own failure.",
]

READABLE_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Locked.Tool'",
    "2026-01-02 03:04:05.300 <E> [CLI ] The readable log's failure.",
]

LOCKED_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'upgrade' '--id' 'Locked.Tool'",
    "2026-01-02 03:04:05.300 <E> [CLI ] The locked log's failure.",
]

UNRELATED_DENIAL_WINGET_LOG = [
    "2026-01-02 03:04:05.100 <I> [CLI ] WinGet invoked with arguments: 'install' '--id' 'Settings.Tool'",
    "2026-01-02 03:04:05.300 <E> [CORE] Failed to open the settings store: Access is denied.",
]

DENIED_LOG = [
    "2026-01-02 03:04:05.100   Error 0x80070005: Access is denied.",
]

BUSY_LOG = [
    "2026-01-02 03:04:05.100   The file is being used by another process.",
    *(
        f"2026-01-02 03:04:06.00{index}   Error {index}: rollback step failed."
        for index in range(5)
    ),
]


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsInstallFailureReason(unittest.TestCase):
    """The installer log's reason and a tool's install root."""

    def run_cases(self) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory, "Example.Tool.1.2.3-26-01-02-03-04-05.log")
            log.write_text("\r\n".join([*INNO_LOG, ""]), encoding="utf-8", newline="")
            busy = Path(directory, "Busy.Tool.1.0-26-01-02-03-04-05.log")
            busy.write_text("\r\n".join([*BUSY_LOG, ""]), encoding="utf-8", newline="")
            denied = Path(directory, "Denied.Tool.1.0-26-01-02-03-04-05.log")
            denied.write_text("\r\n".join([*DENIED_LOG, ""]), encoding="utf-8", newline="")
            for name, lines in (
                ("WinGet-2026-01-02-03-04-05.000.log", PORTABLE_WINGET_LOG),
                ("WinGet-2026-01-02-03-04-06.000.log", OTHER_WINGET_LOG),
                ("WinGet-2026-01-02-03-04-07.000.log", UNRELATED_DENIAL_WINGET_LOG),
                ("WinGet-2026-01-02-03-04-08.000.log", HYPHEN_NEIGHBOR_WINGET_LOG),
                ("WinGet-2026-01-02-03-04-09.000.log", READABLE_WINGET_LOG),
                ("WinGet-2026-01-02-03-04-10.000.log", LOCKED_WINGET_LOG),
            ):
                Path(directory, name).write_text(
                    "\r\n".join([*lines, ""]), encoding="utf-8", newline=""
                )
            elsewhere = Path(directory, "LAD", "Programs", "Tool", "tool.exe")
            elsewhere.parent.mkdir(parents=True)
            elsewhere.write_bytes(b"")
            cases = {
                "directory": directory,
                "locked": "WinGet-2026-01-02-03-04-10.000.log",
                "reasons": [
                    {"id": "Example.Tool", "since": "2000-01-01"},
                    {"id": "Example.Tool", "since": "2100-01-01"},
                    {"id": "Other.Tool", "since": "2000-01-01"},
                    {"id": "Busy.Tool", "since": "2000-01-01"},
                    {"id": "Denied.Tool", "since": "2000-01-01"},
                    {"id": "Settings.Tool", "since": "2000-01-01"},
                    {"id": "Portable.Tool", "since": "2000-01-01"},
                    {"id": "Portable.Tool", "since": "2100-01-01"},
                ],
                "roots": [
                    "C:\\PF\\Git\\cmd\\git.exe",
                    "C:\\PF\\Git\\mingw64\\bin\\git.exe",
                    "C:\\PF86\\Tool\\tool.exe",
                    "C:\\LAD\\Microsoft\\WinGet\\Packages\\Example.Tool_x\\tool.exe",
                    "C:\\PF\\WinGet\\Packages\\Example.Tool_x\\tool.exe",
                    "C:\\LAD\\Programs\\Python\\Python313\\python.exe",
                    "C:\\Windows\\py.exe",
                    "C:\\PF\\loose.exe",
                ],
            }
            result = run_pwsh_harness(FAILURE_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        results: dict[str, Any] = json.loads(result.stdout)
        return results

    def test_the_log_entry_keeps_its_continuation_lines(self) -> None:
        results = self.run_cases()
        self.assertEqual(
            results["reason Example.Tool 2000-01-01"],
            {
                "log": True,
                "entries": [
                    (
                        "Defaulting to Cancel for suppressed message box (Retry/Cancel): The"
                        " following process(es) use Example Tool: helper.exe (PID 1234) Please"
                        " terminate those processes and retry."
                    ),
                    "Failed to proceed to next wizard page; aborting.",
                ],
                "winget_log": False,
                "winget_entries": [],
                "in_use": True,
            },
        )

    def test_an_in_use_entry_survives_the_cap_on_later_errors(self) -> None:
        self.assertEqual(
            self.run_cases()["reason Busy.Tool 2000-01-01"],
            {
                "log": True,
                "entries": [
                    "The file is being used by another process.",
                    "Error 2: rollback step failed.",
                    "Error 3: rollback step failed.",
                    "Error 4: rollback step failed.",
                ],
                "winget_log": False,
                "winget_entries": [],
                "in_use": True,
            },
        )

    def test_an_installer_logs_access_denial_alone_is_not_files_in_use(self) -> None:
        """An installer's denial can be a permission failure, which no running process causes."""
        self.assertEqual(
            self.run_cases()["reason Denied.Tool 2000-01-01"],
            {
                "log": True,
                "entries": ["Error 0x80070005: Access is denied."],
                "winget_log": False,
                "winget_entries": [],
                "in_use": False,
            },
        )

    def test_a_winget_log_nothing_can_read_leaves_the_readable_one_to_report(self) -> None:
        """A locked log is skipped like an absent one, so the failure report still runs."""
        self.assertEqual(
            self.run_cases()["locked"],
            {"winget_log": True, "winget_entries": ["The readable log's failure."]},
        )

    def test_a_winget_denial_naming_no_file_is_not_files_in_use(self) -> None:
        """Only a denial naming a file is winget failing to replace one."""
        self.assertEqual(
            self.run_cases()["reason Settings.Tool 2000-01-01"],
            {
                "log": False,
                "entries": [],
                "winget_log": True,
                "winget_entries": ["Failed to open the settings store: Access is denied."],
                "in_use": False,
            },
        )

    def test_a_log_older_than_the_attempt_or_for_another_id_is_not_read(self) -> None:
        results = self.run_cases()
        unread = {
            "log": False,
            "entries": [],
            "winget_log": False,
            "winget_entries": [],
            "in_use": False,
        }
        self.assertEqual(results["reason Example.Tool 2100-01-01"], unread)
        self.assertEqual(results["reason Other.Tool 2000-01-01"], unread)
        self.assertEqual(results["reason Portable.Tool 2100-01-01"], unread)

    def test_wingets_own_log_gives_a_portable_packages_reason(self) -> None:
        """A package with no installer log has its reason read from winget's own session log.

        A session log naming a longer id that only starts with this one is not read as this one's.
        """
        self.assertEqual(
            self.run_cases()["reason Portable.Tool 2000-01-01"],
            {
                "log": False,
                "entries": [],
                "winget_log": True,
                "winget_entries": [
                    (
                        "Caught std::exception: remove: Access is denied.:"
                        ' "C:\\LAD\\Portable.Tool_x\\tool.exe"'
                    ),
                    "Portable installer failed: 2316632067",
                    "Terminating context: 0x8a150052 at C:\\src\\InstallFlow.cpp:239",
                ],
                "in_use": True,
            },
        )

    @unittest.skipUnless(sys.platform == "win32", "reads this host's own process list")
    def test_a_same_named_process_outside_the_tree_is_not_a_holder(self) -> None:
        self.assertEqual(self.run_cases()["scoped holders"], [True, False, 0])

    def test_the_install_root_is_the_containers_child_whichever_copy_resolved(self) -> None:
        self.assertEqual(
            self.run_cases()["roots"],
            [
                "C:\\PF\\Git",
                "C:\\PF\\Git",
                "C:\\PF86\\Tool",
                "C:\\LAD\\Microsoft\\WinGet\\Packages\\Example.Tool_x",
                "C:\\PF\\WinGet\\Packages\\Example.Tool_x",
                "C:\\LAD\\Programs\\Python\\Python313",
                "",
                "",
            ],
        )

    def test_a_tool_off_path_has_no_holders_rather_than_failing(self) -> None:
        self.assertEqual(self.run_cases()["absent holders"], [0, 0, 0])


INSTALLER_FAILED = -1978335226
SHARING_VIOLATION = -2147024864
WINGET_FILE_IN_USE = -1978334973
WINGET_INSTALL_FAILED = -1978335150


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsInstallFailureReport(unittest.TestCase):
    """`Write-InstallFailure` blames running processes only where something says files were in use."""

    def run_cases(self) -> dict[str, list[str]]:
        cases = {
            "in use": {
                "entries": ["The following process(es) use Example Tool: helper.exe (PID 1234)"],
                "in_use": True,
                "code": INSTALLER_FAILED,
                "executable": "",
            },
            "unrelated": {
                "entries": [
                    "Error 0x80070666: Process returned error at <HOME>\\AppData\\Local\\x.log"
                ],
                "code": INSTALLER_FAILED,
                "executable": "",
            },
            "no reason": {"entries": [], "code": INSTALLER_FAILED, "executable": ""},
            "winget file in use": {"entries": [], "code": WINGET_FILE_IN_USE, "executable": ""},
            "portable in use": {
                "entries": [],
                "winget_entries": [
                    'Caught std::exception: remove: Access is denied.: "<HOME>\\Tool_x\\tool.exe"'
                ],
                "in_use": True,
                "code": WINGET_INSTALL_FAILED,
                "executable": "",
            },
            "sharing violation": {
                "entries": [],
                "code": SHARING_VIOLATION,
                "executable": "C:\\Tool\\tool.exe",
            },
        }
        result = run_pwsh_harness(WRITE_FAILURE_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        loaded: dict[str, list[str]] = json.loads(result.stdout)
        return loaded

    def test_files_in_use_names_the_holders_as_the_cause(self) -> None:
        self.assertEqual(
            self.run_cases()["in use"],
            [
                "WARN tool failed on Example.Tool, winget exited -1978335226 (0x8A150006)",
                "INFO The installer log says:",
                "INFO   The following process(es) use Example Tool: helper.exe (PID 1234)",
                "INFO Full installer log: LOG",
                "HOLDERS tool",
                (
                    "INFO Running from tool's install, and Windows cannot replace a file a"
                    " running process holds:"
                ),
                "INFO   helper (process 1234)",
                "INFO   bash (process 99)",
                "INFO Close them, or stop them with the command below, then run this again:",
                "INFO   Stop-Process -Id 1234, 99",
            ],
        )

    def test_an_unrelated_reason_blames_no_process_and_masks_the_home_folder(self) -> None:
        self.assertEqual(
            self.run_cases()["unrelated"],
            [
                "WARN tool failed on Example.Tool, winget exited -1978335226 (0x8A150006)",
                "INFO The installer log says:",
                "INFO   Error 0x80070666: Process returned error at %USERPROFILE%\\AppData\\Local\\x.log",
                "INFO Full installer log: LOG",
            ],
        )

    def test_no_reason_blames_no_process(self) -> None:
        self.assertEqual(
            self.run_cases()["no reason"],
            ["WARN tool failed on Example.Tool, winget exited -1978335226 (0x8A150006)"],
        )

    def test_wingets_own_file_in_use_code_names_the_holders(self) -> None:
        lines = self.run_cases()["winget file in use"]
        self.assertEqual(
            lines[:2],
            [
                "WARN tool failed on Example.Tool, winget exited -1978334973 (0x8A150103)",
                "HOLDERS tool",
            ],
        )

    def test_wingets_own_log_saying_access_denied_names_the_holders(self) -> None:
        self.assertEqual(
            self.run_cases()["portable in use"],
            [
                "WARN tool failed on Example.Tool, winget exited -1978335150 (0x8A150052)",
                "INFO winget's own log says:",
                (
                    "INFO   Caught std::exception: remove: Access is denied.:"
                    ' "%USERPROFILE%\\Tool_x\\tool.exe"'
                ),
                "INFO Full winget log: LOG",
                "HOLDERS tool",
                (
                    "INFO Running from tool's install, and Windows cannot replace a file a"
                    " running process holds:"
                ),
                "INFO   helper (process 1234)",
                "INFO   bash (process 99)",
                "INFO Close them, or stop them with the command below, then run this again:",
                "INFO   Stop-Process -Id 1234, 99",
            ],
        )

    def test_a_sharing_violation_names_the_holders_from_the_executable_given(self) -> None:
        lines = self.run_cases()["sharing violation"]
        self.assertEqual(
            lines[:2],
            [
                "WARN tool failed on Example.Tool, winget exited -2147024864 (0x80070020)",
                "HOLDERS tool C:\\Tool\\tool.exe",
            ],
        )
        self.assertEqual(lines[-1], "INFO   Stop-Process -Id 1234, 99")


PATH_LENGTH_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($case.script, [ref]$tokens, [ref]$errors)
$definitions = @($ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $case.wanted -contains $node.Name }, $true))
foreach ($definition in $definitions) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
function log { param([string]$Message = '') Write-Host "LOG $Message" }
function info { param([string]$Message) Write-Host "INFO $Message" }
function step { param([string]$Message) Write-Host "STEP $Message" }
function warn { param([string]$Message) Write-Host "WARN $Message" }
function confirm { param([string]$Message) return $true }
function Invoke-ToolApply { param([string]$ToolName) $script:GROWN = $true }
function Invoke-PackageUpgrade { $script:GROWN = $true }
function Invoke-PackageRelink { }
function Get-RelinkCandidate { , @() }
function Read-RelinkRecord { @{} }
function Split-RelinkCandidate { param([object[]]$Candidates, [hashtable]$Record) @{ Due = @($Candidates); Recorded = @(); Shadowed = @() } }
function Get-PowerShellInstallKind { 'msix' }
function Show-HelperOutcome { }
function Invoke-PowerShellHandoff { }
function Enable-DeveloperMode { }
function Add-DeveloperModeNote { }
function Get-DeveloperMode { $true }
function Get-HostDescription { 'a host' }
function Get-Upgradable { @{ Ready = @(); Unknown = @(); Explicit = @(); Truncated = @() } }
function Get-WslVersion { '2.0' }
function Get-DockerProcess { , @() }
function Read-PathScope { @{ Raw = ''; Kind = $null } }
function Get-PathCleanup { @{ Machine = @{ Removed = @(); Unjudged = @() }; User = @{ Removed = @(); Unjudged = @() } } }
$GROWN = $case.action -notlike 'Invoke-*'
if ($case.action -notin @('read', 'text')) {
    function Get-HostPathLength { if ($script:GROWN) { $case.length } else { 0 } }
}
$NOTES = @()
$NOTE_TEXTS = @()
$WINGET_NOTE = $null
$JSON_OUTPUT = $true
$ELEVATED = $false
$SELECTED = if ($case.action -eq 'Invoke-Apply') { @('jq') } else { @() }
$CHANGED = @()
$FAILED = @()
$HELD = @()
$MODE = 'packages'
$DRY_RUN = $false
switch ($case.action) {
    'warning' {
        $case.lengths | ForEach-Object { [ordered]@{ length = $_; warning = Get-PathLengthWarning -Length $_ } } | ConvertTo-Json -AsArray
    }
    'text' {
        $definitions | Sort-Object { $_.Name } | ForEach-Object { $_.Extent.Text }
        $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and @('$DEVELOPER_MODE_KEY', '$DEVELOPER_MODE_VALUE') -contains $node.Left.Extent.Text }, $false) | ForEach-Object { $_.Extent.Text }
    }
    'read' {
        $read = {
            param($hive, $subKey)
            $key = $hive.OpenSubKey($subKey)
            if ($key.GetValueNames() -notcontains 'Path') { return '' }
            $raw = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            if ($key.GetValueKind('Path') -eq 'ExpandString') { [Environment]::ExpandEnvironmentVariables($raw) } else { $raw }
        }
        $machine = & $read ([Microsoft.Win32.Registry]::LocalMachine) 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
        $user = & $read ([Microsoft.Win32.Registry]::CurrentUser) 'Environment'
        [ordered]@{ expected = "$machine;$user".Length; actual = Get-HostPathLength } | ConvertTo-Json
    }
    default { & $case.action }
}
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows host scripts' own functions"
)
class TestWindowsPathLengthWarning(unittest.TestCase):
    """The warning above the margin, in both scripts, on every path that runs it.

    The stubbed installs are what grow the stubbed length.
    So an apply or an upgrade measuring before them reads 0 and prints no warning.
    """

    FUNCTIONS = ("Get-HostPathLength", "Get-PathLengthWarning")

    def drive(self, script: Path, action: str, length: int = 0, *wanted: str) -> str:
        cases = {
            "script": str(script),
            "action": action,
            "length": length,
            "wanted": [*self.FUNCTIONS, *wanted],
        }
        result = run_pwsh_harness(PATH_LENGTH_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_warning_starts_one_past_the_margin(self) -> None:
        cases = {
            "script": str(WINDOWS_INSTALLER),
            "action": "warning",
            "lengths": [0, 3700, 3701, 5000],
            "wanted": ["Get-PathLengthWarning"],
        }
        result = run_pwsh_harness(PATH_LENGTH_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        warnings: list[dict[str, Any]] = json.loads(result.stdout)
        rows = {row["length"]: row["warning"] for row in warnings}
        self.assertIsNone(rows[0])
        self.assertIsNone(rows[3700])
        self.assertIn("expand to 3701 characters", rows[3701])
        self.assertIn("expand to 5000 characters", rows[5000])

    def test_both_scripts_carry_the_same_functions(self) -> None:
        installer = self.drive(WINDOWS_INSTALLER, "text", 0, "Get-DeveloperMode", "Test-CanPrompt")
        self.assertIn("function Get-HostPathLength", installer)
        self.assertIn("function Get-PathLengthWarning", installer)
        self.assertIn("function Get-DeveloperMode", installer)
        self.assertIn("function Test-CanPrompt", installer)
        self.assertIn("$DEVELOPER_MODE_KEY = ", installer)
        self.assertIn("$DEVELOPER_MODE_VALUE = ", installer)
        self.assertEqual(
            installer,
            self.drive(WINDOWS_UPGRADER, "text", 0, "Get-DeveloperMode", "Test-CanPrompt"),
        )

    def test_the_report_files_it_as_a_note(self) -> None:
        wanted = ("Show-Report", "Add-PathLengthNote", "note", "Get-NoteText")
        over: dict[str, Any] = json.loads(
            self.drive(WINDOWS_INSTALLER, "Show-Report", 3701, *wanted)
        )
        self.assertEqual(len(over["notes"]), 1, over["notes"])
        self.assertIn("expand to 3701 characters", over["notes"][0])
        under: dict[str, Any] = json.loads(
            self.drive(WINDOWS_INSTALLER, "Show-Report", 3700, *wanted)
        )
        self.assertEqual(under["notes"], [])

    def test_an_apply_measures_after_its_installs_and_prints_it(self) -> None:
        wanted = ("Invoke-Apply", "Add-PathLengthNote", "note")
        over = self.drive(WINDOWS_INSTALLER, "Invoke-Apply", 3701, *wanted)
        self.assertIn("INFO path: the machine and user Path", over)
        under = self.drive(WINDOWS_INSTALLER, "Invoke-Apply", 3700, *wanted)
        self.assertNotIn("Path", under)

    def test_upgrade_host_warns_in_status_and_measures_after_an_upgrade(self) -> None:
        for action in ("Show-Status", "Invoke-Upgrade"):
            with self.subTest(action=action):
                wanted = (action, "Write-PathLengthWarning")
                over = self.drive(WINDOWS_UPGRADER, action, 3701, *wanted)
                self.assertIn("WARN the machine and user Path together expand to 3701", over)
                under = self.drive(WINDOWS_UPGRADER, action, 3700, *wanted)
                self.assertNotIn("WARN", under)

    @unittest.skipUnless(os.name == "nt", "reads the Windows registry")
    def test_the_length_is_the_expanded_registry_values_joined(self) -> None:
        for script in (WINDOWS_INSTALLER, WINDOWS_UPGRADER):
            with self.subTest(script=script.name):
                lengths: dict[str, Any] = json.loads(self.drive(script, "read"))
                self.assertEqual(lengths["actual"], lengths["expected"])


DEVELOPER_MODE_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$null, [ref]$null)
$wanted = @('Enable-DeveloperMode', 'Get-DeveloperModeAdvice', 'Add-DeveloperModeNote', 'note')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
foreach ($assignment in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and @('$DEVELOPER_MODE_KEY', '$DEVELOPER_MODE_VALUE') -contains $node.Left.Extent.Text }, $false)) {
    . ([scriptblock]::Create($assignment.Extent.Text))
}
function info { param([string]$Message) Write-Host "INFO $Message" }
$READS = 0
function Get-DeveloperMode {
    $script:READS++
    $states = @($script:case.states)
    $state = $states[[Math]::Min($script:READS, $states.Count) - 1]
    return $state
}
function Test-CanPrompt { return [bool]$script:case.canPrompt }
function Start-DeveloperModeWrite { Write-Host 'PROMPT'; return [int]$script:case.exitCode }
$NOTES = @()
$NOTE_TEXTS = @()
$CHANGED = @()
$DRY_RUN = [bool]$case.dryRun
$ELEVATED = [bool]$case.elevated
if ($case.action -eq 'report') { Add-DeveloperModeNote } else { Enable-DeveloperMode }
$NOTES | ForEach-Object { Write-Host "NOTE $_" }
$CHANGED | ForEach-Object { Write-Host "CHANGED $_" }
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows host scripts' own functions"
)
class TestWindowsDeveloperMode(unittest.TestCase):
    """The installer turns Developer Mode on through a prompt of its own, and reports it rather than failing."""

    def drive(self, states: list[bool | None], **options: Any) -> list[str]:
        cases = {
            "states": states,
            "canPrompt": True,
            "exitCode": 0,
            "dryRun": False,
            "action": "enable",
            "elevated": False,
            **options,
        }
        result = run_pwsh_harness(DEVELOPER_MODE_HARNESS, cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_a_host_with_it_on_is_left_alone(self) -> None:
        self.assertEqual(self.drive([True]), [])

    def test_off_raises_one_prompt_and_confirms_the_value_read_back(self) -> None:
        lines = self.drive([False, True])
        self.assertEqual(lines.count("PROMPT"), 1)
        self.assertIn("INFO Developer Mode is on", lines)
        self.assertFalse([line for line in lines if line.startswith("NOTE")])
        self.assertIn("CHANGED developer-mode off -> on", lines)

    def test_a_host_with_it_already_on_records_no_change(self) -> None:
        self.assertFalse([line for line in self.drive([True]) if line.startswith("CHANGED")])

    def test_a_dry_run_prints_the_command_and_raises_no_prompt(self) -> None:
        lines = self.drive([False], dryRun=True)
        self.assertNotIn("PROMPT", lines)
        self.assertIn("[dry run] reg.exe runas", "\n".join(lines))
        self.assertIn("AllowDevelopmentWithoutDevLicense", "\n".join(lines))

    def test_a_run_nobody_can_answer_reports_rather_than_prompting_or_failing(self) -> None:
        lines = self.drive([False], canPrompt=False)
        self.assertNotIn("PROMPT", lines)
        self.assertIn("nothing could answer here", "\n".join(lines))

    def test_a_declined_prompt_is_reported_and_the_run_goes_on(self) -> None:
        lines = self.drive([False, False], exitCode=1223)
        self.assertIn("the administrator prompt was declined (code 1223)", "\n".join(lines))

    def test_a_failed_write_is_reported_with_its_own_code(self) -> None:
        lines = self.drive([False, False], exitCode=5)
        self.assertIn("the write failed with code 5", "\n".join(lines))

    @unittest.skipUnless(os.name == "nt", "starts a Windows process")
    def test_a_child_that_cannot_start_returns_its_own_win32_code(self) -> None:
        script = (
            f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{WINDOWS_INSTALLER}', [ref]$null, [ref]$null);"
            "foreach ($d in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Start-DeveloperModeWrite' }, $true)) { . ([scriptblock]::Create($d.Extent.Text)) };"
            "$DEVELOPER_MODE_KEY = 'HKLM\\SOFTWARE\\Example'; $DEVELOPER_MODE_VALUE = 'Example';"
            "Start-DeveloperModeWrite -FilePath 'no-such-tool-4772.exe'"
        )
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "2")

    def test_an_elevated_run_nobody_can_answer_still_writes(self) -> None:
        lines = self.drive([False, True], canPrompt=False, elevated=True)
        self.assertEqual(lines.count("PROMPT"), 1)

    def test_a_write_that_does_not_read_back_as_on_is_reported(self) -> None:
        lines = self.drive([False, False])
        self.assertIn("still does not read as on", "\n".join(lines))

    def test_a_value_that_cannot_be_read_is_left_alone_and_noted(self) -> None:
        lines = self.drive([None])
        self.assertNotIn("PROMPT", lines)
        self.assertIn("could not be read", "\n".join(lines))

    def test_the_report_notes_it_only_where_it_is_off(self) -> None:
        self.assertEqual(self.drive([True], action="report"), [])
        lines = self.drive([False], action="report")
        text = "\n".join(lines)
        self.assertIn("install-tools.ps1 -Upgrade (or -Install)", text)
        self.assertIn("turns it on behind one administrator prompt", text)
        self.assertNotIn("interactively once", text)

    def test_every_advice_names_the_switch_and_none_says_run_it_interactively_once(self) -> None:
        for options in ({"canPrompt": False}, {"exitCode": 1223}, {"exitCode": 5}):
            with self.subTest(options=options):
                text = "\n".join(self.drive([False, False], **options))
                self.assertIn("install-tools.ps1 -Upgrade (or -Install)", text)
                self.assertNotIn("interactively once", text)
        self.assertNotIn("interactively once", WINDOWS_INSTALLER.read_text(encoding="utf-8"))


HELD_BACK_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Invoke-Apply', 'Invoke-ToolApply', 'Assert-ScopeMatch', 'Test-ToolHeldBack')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
function log { param([string]$Message = '') Write-Host "LOG $Message" }
function info { param([string]$Message) Write-Host "INFO $Message" }
function step { param([string]$Message) Write-Host "STEP $Message" }
function warn { param([string]$Message) Write-Host "WARN $Message" }
function die { param([string]$Message) throw $Message }
function confirm { param([string]$Question) return $true }
function Enable-DeveloperMode { }
function Add-PathLengthNote { }
function Get-Tool { param([string]$Name) @{ Name = $Name; Package = 'Example.Cli'; Probe = 'example'; Optional = @() } }
function Get-ToolState {
    param([hashtable]$Tool)
    return @{ Package = 'Example.Cli'; Installed = '1.0'; Rows = @('1.0'); Readable = $true; Available = '1.1'; Scope = @('user'); Status = 'outdated' }
}
function Get-ToolHolder {
    param([string]$Probe, [string]$Executable, [switch]$PortableOnly)
    Write-Host "HOLDER portable=$($PortableOnly.IsPresent)"
    return , @($case.holders | ForEach-Object { [pscustomobject]@{ ProcessName = $_.name; Id = $_.id } })
}
function Get-ParentProcessName { param([int]$ProcessId) return 'pwsh' }
function Invoke-WingetInstall { param([string]$Id) Write-Host "INSTALL $Id"; return 0 }
function Invoke-WingetUpgrade { param([string]$Id) Write-Host "UPGRADE $Id"; return 0 }
function Invoke-WingetRemove { param([string]$Id, [string]$InScope) Write-Host "REMOVE $Id"; return 0 }
function Get-WingetInstalled { param([string]$Id) return '1.1' }
function Resolve-InstalledVersion { param($Version) return $Version }
$NOTES = @()
$ELEVATED = $false
$SELECTED = @('example')
$FAILED = @()
$HELD = @()
$CHANGED = @()
$WANT_SCOPE = $null
$WITH_OPTIONAL = $false
$REPO = $null
$DRY_RUN = $false
$MODE = $case.mode
$code = Invoke-Apply
Write-Host "EXIT $code"
"""


DOTNET_APPLY_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Invoke-Apply', 'Invoke-ToolApply', 'Assert-ScopeMatch', 'Test-ToolHeldBack', 'Get-ToolState',
    'Get-ToolStatus', 'Resolve-ToolPackage', 'Resolve-InstalledVersion', 'Test-WingetVersion',
    'Compare-HostVersion', 'Get-VersionKey', 'Get-Tool', 'Get-WingetAvailable', 'Test-WingetListed',
    'Test-WingetUncarried')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$DOTNET_MAJOR = 10
foreach ($statement in $ast.EndBlock.Statements) {
    if ($statement -is [System.Management.Automation.Language.AssignmentStatementAst] -and @('TOOLS', 'NOT_FOUND') -contains $statement.Left.VariablePath.UserPath) {
        . ([scriptblock]::Create($statement.Extent.Text))
    }
}
foreach ($tool in $TOOLS) { $tool.Probe = 'harness-tool' }
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json -AsHashtable
function log { param([string]$Message = '') Write-Host "LOG $Message" }
function info { param([string]$Message) Write-Host "INFO $Message" }
function step { param([string]$Message) Write-Host "STEP $Message" }
function warn { param([string]$Message) Write-Host "WARN $Message" }
function die { param([string]$Message) throw $Message }
function confirm { param([string]$Question) return $true }
if ($case.onPath) { function harness-tool { } }
function Enable-DeveloperMode { }
function Add-PathLengthNote { }
function Get-WingetInstalled {
    param([string]$Id)
    if (-not $case.installed.ContainsKey($Id)) { return , @() }
    if ($null -eq $case.installed[$Id]) { return $null }
    return , @($case.installed[$Id])
}
function winget {
    if ($args[0] -ne 'show') { throw "unexpected winget $args" }
    $id = $args[$args.IndexOf('--id') + 1]
    $global:LASTEXITCODE = if ($case.unanswered -contains $id) { 1 } elseif ($case.available[$id]) { 0 } else { $NOT_FOUND }
    if ($LASTEXITCODE -eq 0) { "Version: $($case.available[$id])" }
}
function Get-WingetScope { param([string]$Id) return , @('machine') }
function Test-DockerDesktopRunning { return $true }
function Test-WslReadyForDocker { return $null }
function Enter-DockerMaintenance { param([bool]$WasRunning, [string]$WslProblem) return @{ Proceed = $true; Stopped = $true } }
function Exit-DockerMaintenance { param([bool]$Stopped) Write-Host "RESTART $Stopped" }
function Get-ExplicitUpgrade { return , @($case.selfUpdating) }
function Get-ToolHolder {
    param([string]$Probe, [string]$Executable, [switch]$PortableOnly)
    return , @($case.holders | ForEach-Object { [pscustomobject]@{ ProcessName = $_.name; Id = $_.id } })
}
function Get-ParentProcessName { param([int]$ProcessId) return 'pwsh' }
function Set-Fake {
    param([string]$Id)
    if ($DRY_RUN -or $case.unmoved -contains $Id) { return }
    $case.installed[$Id] = if ($case.unlisted -contains $Id) { $null } else { @($case.available[$Id]) }
}
function Invoke-WingetInstall {
    param([string]$Id)
    Write-Host "INSTALL $Id"
    if ($case.failing -contains $Id) { return 1 }
    Set-Fake $Id
    return 0
}
function Invoke-WingetUpgrade { param([string]$Id) Write-Host "UPGRADE $Id"; Set-Fake $Id; return 0 }
function Invoke-WingetRemove { param([string]$Id, [string]$InScope) Write-Host "REMOVE $Id"; $case.installed.Remove($Id); return 0 }
function Write-InstallFailure { }
$NOTES = @()
$ELEVATED = $false
$SELECTED = @($case.tool)
$FAILED = @()
$HELD = @()
$CHANGED = @()
$WANT_SCOPE = $case.scope
$WITH_OPTIONAL = $case.optional
$WANT_TOOLS = @($case.want)
$REPO = $null
$DRY_RUN = $case.dryRun
$MODE = $case.mode
$code = Invoke-Apply
foreach ($entry in $CHANGED) { Write-Host "CHANGED $entry" }
Write-Host "EXIT $code"
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsDotnetOptionalSet(unittest.TestCase):
    """The other dotnet majors join an apply only under -Optional with dotnet named, as on Linux.

    `AVAILABLE` carries no next major, so every case that adds none also covers winget not carrying it.
    """

    AVAILABLE: ClassVar[dict[str, str]] = {SDK10: "10.0.2", SDK9: "9.0.2", SDK8: "8.0.2"}
    DEFAULTS: ClassVar[dict[str, list[str] | None]] = {
        "current": ["10.0.2"],
        "outdated": ["10.0.1"],
        "multiple": ["10.0.2", "11.0.1"],
        "absent": [],
        "missing": [],
        "self-updating": ["10.0.2"],
        "unknown": ["Unknown"],
    }

    def apply(
        self,
        older: Mapping[str, list[str] | None],
        default: str = "current",
        mode: str = "upgrade",
        optional: bool = True,
        want: tuple[str, ...] = ("dotnet",),
        **extra: object,
    ) -> subprocess.CompletedProcess[str]:
        installed = dict(older)
        if self.DEFAULTS[default]:
            installed[SDK10] = self.DEFAULTS[default]
        case = {
            "installed": installed,
            "available": self.AVAILABLE,
            "unanswered": [],
            "tool": "dotnet",
            "mode": mode,
            "optional": optional,
            "want": list(want),
            "scope": None,
            "holders": [],
            "failing": [],
            "selfUpdating": [SDK10] if default == "self-updating" else [],
            "unlisted": [],
            "unmoved": [],
            "dryRun": False,
            "onPath": default != "missing",
        } | extra
        return run_pwsh_harness(DOTNET_APPLY_HARNESS, case)

    def lines(self, result: subprocess.CompletedProcess[str], *prefixes: str) -> list[str]:
        self.assertEqual(result.returncode, 0, result.stderr)
        return [line for line in result.stdout.splitlines() if line.startswith(prefixes)]

    def calls(self, result: subprocess.CompletedProcess[str]) -> list[str]:
        return self.lines(result, "INSTALL", "UPGRADE")

    def test_upgrade_takes_each_older_major_on_its_own_whatever_the_default(self) -> None:
        older = {SDK9: ["9.0.1"]}
        for default, first in (
            ("current", []),
            ("outdated", [f"UPGRADE {SDK10}"]),
            ("multiple", []),
            ("absent", [f"INSTALL {SDK10}"]),
            ("missing", [f"INSTALL {SDK10}"]),
            ("self-updating", []),
            ("unknown", [f"UPGRADE {SDK10}"]),
        ):
            with self.subTest(default=default):
                result = self.apply(older, default)
                self.assertEqual(self.calls(result), [*first, f"UPGRADE {SDK9}", f"INSTALL {SDK8}"])
                self.assertEqual(
                    self.lines(result, "CHANGED Microsoft"),
                    [f"CHANGED {SDK9} 9.0.1 -> 9.0.2", f"CHANGED {SDK8} - -> 8.0.2"],
                )

    def test_a_current_older_major_is_left_and_named(self) -> None:
        for default, mode, calls in (
            ("current", "upgrade", []),
            ("outdated", "upgrade", [f"UPGRADE {SDK10}"]),
            ("missing", "install", [f"INSTALL {SDK10}"]),
        ):
            with self.subTest(default=default, mode=mode):
                result = self.apply({SDK9: ["9.0.2"], SDK8: ["8.0.2"]}, default, mode)
                self.assertEqual(self.calls(result), calls)
                self.assertIn(
                    f"LOG dotnet: {SDK9} current at 9.0.2, leaving it alone",
                    result.stdout.splitlines(),
                )

    def test_install_leaves_an_installed_older_major_at_its_version(self) -> None:
        for default in self.DEFAULTS:
            with self.subTest(default=default):
                result = self.apply({SDK9: ["9.0.1"]}, default, "install")
                first = [f"INSTALL {SDK10}"] if default in ("absent", "missing") else []
                self.assertEqual(self.calls(result), [*first, f"INSTALL {SDK8}"])

    def test_reinstall_leaves_an_installed_older_major_and_installs_an_absent_one(self) -> None:
        result = self.apply({SDK9: ["9.0.1"]}, mode="reinstall")
        self.assertEqual(
            self.lines(result, "REMOVE", "INSTALL", "UPGRADE"),
            [f"REMOVE {SDK10}", f"INSTALL {SDK10}", f"INSTALL {SDK8}"],
        )
        self.assertEqual(self.lines(result, "CHANGED"), [f"CHANGED {SDK8} - -> 8.0.2"])
        self.assertIn(f"LOG dotnet: {SDK9} at 9.0.1, leaving it alone", result.stdout.splitlines())

    def test_upgrade_takes_an_older_major_whose_version_reads_unknown(self) -> None:
        result = self.apply({SDK9: ["Unknown"], SDK8: ["8.0.2"]})
        self.assertEqual(self.calls(result), [f"UPGRADE {SDK9}"])

    def test_a_dry_run_lists_no_absent_older_major_as_changed(self) -> None:
        result = self.apply({}, dryRun=True)
        self.assertEqual(self.calls(result), [f"INSTALL {SDK9}", f"INSTALL {SDK8}"])
        self.assertEqual(self.lines(result, "CHANGED"), [])

    def test_an_unreadable_default_leaves_the_older_majors_untouched(self) -> None:
        result = self.apply({SDK10: None, SDK9: ["9.0.1"]}, "absent")
        self.assertEqual(self.calls(result), [])
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 1"])

    def test_reinstall_of_an_unmanaged_dotnet_runs_nothing(self) -> None:
        result = self.apply({}, "absent", "reinstall")
        self.assertEqual(self.lines(result, "REMOVE", "INSTALL", "UPGRADE"), [])

    def test_another_major_alone_gets_the_default_beside_it_in_every_mode(self) -> None:
        for other in ({SDK9: ["9.0.1"]}, {SDK11: ["11.0.1"]}, {SDK9: ["Unknown"]}):
            for mode in ("install", "upgrade", "reinstall"):
                with self.subTest(other=other, mode=mode):
                    result = self.apply(other, "absent", mode, optional=False, want=())
                    self.assertEqual(
                        self.lines(result, "REMOVE", "INSTALL", "UPGRADE", "CHANGED", "EXIT"),
                        [f"INSTALL {SDK10}", "CHANGED dotnet - -> 10.0.2", "EXIT 0"],
                    )

    def test_a_dotnet_winget_lists_no_package_for_stays_unmanaged(self) -> None:
        for optional, calls in ((False, []), (True, [f"INSTALL {SDK9}", f"INSTALL {SDK8}"])):
            for mode in ("install", "upgrade"):
                with self.subTest(optional=optional, mode=mode):
                    result = self.apply({}, "absent", mode, optional=optional)
                    self.assertEqual(self.calls(result), calls)
                    self.assertIn("LOG dotnet: answers on PATH and winget knows", result.stdout)
                    self.assertEqual(self.lines(result, "EXIT"), ["EXIT 0"])

    def test_an_unread_other_major_is_not_taken_for_an_unmanaged_dotnet(self) -> None:
        result = self.apply({SDK9: None}, "absent")
        self.assertEqual(self.calls(result), [])
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 1"])

        result = self.apply({SDK9: None, SDK8: ["8.0.1"]}, "absent", optional=False)
        self.assertEqual(self.calls(result), [f"INSTALL {SDK10}"])
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 0"])

    def test_the_next_major_is_installed_where_winget_carries_it(self) -> None:
        result = self.apply(
            {SDK9: ["9.0.2"], SDK8: ["8.0.2"]}, available=self.AVAILABLE | {SDK11: "11.0.1"}
        )
        self.assertEqual(self.calls(result), [f"INSTALL {SDK11}"])
        self.assertEqual(self.lines(result, "CHANGED"), [f"CHANGED {SDK11} - -> 11.0.1"])

    def test_the_next_major_is_skipped_only_where_winget_answers_it_carries_none(self) -> None:
        older = {SDK9: ["9.0.2"], SDK8: ["8.0.2"]}
        skipped = f"LOG dotnet: winget carries no {SDK11}, skipping it"
        result = self.apply(older)
        self.assertEqual(self.calls(result), [])
        self.assertIn(skipped, result.stdout.splitlines())
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 0"])

        result = self.apply(older, unanswered=[SDK11], failing=[SDK11])
        self.assertEqual(self.calls(result), [f"INSTALL {SDK11}"])
        self.assertNotIn(skipped, result.stdout.splitlines())
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 1"])

    def test_an_installed_default_the_list_does_not_answer_for_is_still_listed(self) -> None:
        result = self.apply(
            {SDK9: ["9.0.2"], SDK8: ["8.0.2"]}, "missing", "install", unlisted=[SDK10]
        )
        self.assertEqual(self.lines(result, "CHANGED"), ["CHANGED dotnet - -> -"])

    def test_an_installed_older_major_the_list_does_not_answer_for_is_still_listed(self) -> None:
        result = self.apply({SDK9: ["9.0.2"]}, unlisted=[SDK8])
        self.assertEqual(self.lines(result, "CHANGED"), [f"CHANGED {SDK8} - -> -"])

    def test_an_upgrade_that_moves_nothing_is_not_listed(self) -> None:
        result = self.apply({SDK9: ["9.0.1"], SDK8: ["8.0.2"]}, unmoved=[SDK9])
        self.assertEqual(self.calls(result), [f"UPGRADE {SDK9}"])
        self.assertEqual(self.lines(result, "CHANGED"), [])

    def test_optional_alone_or_dotnet_named_alone_touches_no_older_major(self) -> None:
        for optional, want in ((True, ()), (True, ("jq",)), (False, ("dotnet",))):
            with self.subTest(optional=optional, want=want):
                result = self.apply({SDK9: ["9.0.1"]}, "outdated", optional=optional, want=want)
                self.assertEqual(self.calls(result), [f"UPGRADE {SDK10}"])

    def test_an_unreadable_older_major_fails_the_tool_and_is_not_installed(self) -> None:
        result = self.apply({SDK9: None, SDK8: ["8.0.1"]})
        self.assertEqual(self.calls(result), [f"UPGRADE {SDK8}"])
        self.assertEqual(self.lines(result, "EXIT"), ["EXIT 1"])

    def test_a_failed_older_major_keeps_what_already_moved_in_the_summary(self) -> None:
        result = self.apply({SDK9: ["9.0.1"]}, "outdated", failing=[SDK8])
        self.assertEqual(
            self.lines(result, "CHANGED", "EXIT"),
            [
                "CHANGED dotnet 10.0.1 -> 10.0.2",
                f"CHANGED {SDK9} 9.0.1 -> 9.0.2",
                "EXIT 1",
            ],
        )

    def test_a_failed_other_major_leaves_the_rest_to_be_tried(self) -> None:
        result = self.apply({}, failing=[SDK9])
        self.assertEqual(
            self.lines(result, "INSTALL", "CHANGED", "EXIT"),
            [f"INSTALL {SDK9}", f"INSTALL {SDK8}", f"CHANGED {SDK8} - -> 8.0.2", "EXIT 1"],
        )

    def test_a_failed_default_ends_the_tools_turn(self) -> None:
        result = self.apply({}, "missing", "install", failing=[SDK10])
        self.assertEqual(self.lines(result, "INSTALL", "EXIT"), [f"INSTALL {SDK10}", "EXIT 1"])

    def test_docker_desktop_is_restarted_once_whether_or_not_the_install_failed(self) -> None:
        docker = "Docker.DockerDesktop"
        for failing, status in (([], "EXIT 0"), ([docker], "EXIT 1")):
            with self.subTest(failing=failing):
                result = self.apply(
                    {},
                    "missing",
                    "install",
                    tool="docker",
                    available={docker: "4.1"},
                    failing=failing,
                )
                self.assertEqual(
                    self.lines(result, "INSTALL", "RESTART", "EXIT"),
                    [f"INSTALL {docker}", "RESTART True", status],
                )

    def test_a_held_dotnet_runs_nothing(self) -> None:
        result = self.apply({SDK9: ["9.0.1"]}, holders=[{"name": "example", "id": 11}])
        self.assertEqual(self.calls(result), [])

    def test_a_scope_the_older_major_does_not_sit_in_is_refused_before_any_change(self) -> None:
        result = self.apply({SDK9: ["9.0.1"]}, "missing", scope="user")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"winget uninstall --id {SDK9}", result.stderr)
        self.assertNotIn("INSTALL", result.stdout)


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsHeldBackTools(unittest.TestCase):
    """A portable tool with a process running from it is held back before winget is asked to replace it."""

    HOLDERS: ClassVar[list[dict[str, Any]]] = [
        {"name": "example", "id": 11},
        {"name": "example-server", "id": 12},
    ]

    def drive(
        self, mode: str, holders: list[dict[str, Any]], harness: str = HELD_BACK_HARNESS
    ) -> list[str]:
        result = run_pwsh_harness(harness, {"mode": mode, "holders": holders})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_a_held_tool_is_not_upgraded_and_lists_its_holders_and_the_commands(self) -> None:
        lines = self.drive("upgrade", self.HOLDERS)
        text = "\n".join(lines)
        self.assertNotIn("UPGRADE Example.Cli", text)
        self.assertNotIn("INSTALL", text)
        self.assertIn("HOLDER portable=True", lines)
        self.assertIn("INFO   example (process 11), started by pwsh", lines)
        self.assertIn("INFO   example-server (process 12), started by pwsh", lines)
        self.assertIn("INFO   Stop-Process -Id 11, 12", lines)
        self.assertIn("INFO   install-tools.ps1 -Upgrade example", lines)

    def test_a_held_tool_counts_as_held_back_and_not_as_failed(self) -> None:
        lines = self.drive("upgrade", self.HOLDERS)
        self.assertIn("LOG Held back (in use): example", lines)
        self.assertNotIn("Failed", "\n".join(lines))
        self.assertIn("EXIT 0", lines)

    def test_a_reinstall_is_held_back_before_anything_is_removed(self) -> None:
        lines = self.drive("reinstall", self.HOLDERS)
        text = "\n".join(lines)
        self.assertNotIn("REMOVE", text)
        self.assertNotIn("INSTALL", text)
        self.assertIn("INFO   install-tools.ps1 -Reinstall example", lines)

    def test_the_rerun_command_keeps_the_scope_and_optional_switches(self) -> None:
        result = run_pwsh_harness(
            HELD_BACK_HARNESS.replace("$WANT_SCOPE = $null", "$WANT_SCOPE = 'machine'")
            .replace("$WITH_OPTIONAL = $false", "$WITH_OPTIONAL = $true")
            .replace("$REPO = $null", "$REPO = 'C:\\Example\\repo'")
            .replace("$DRY_RUN = $false", "$DRY_RUN = $true"),
            {"mode": "reinstall", "holders": self.HOLDERS},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "install-tools.ps1 -Reinstall example -Scope machine -Optional"
            " -Repo 'C:\\Example\\repo' -DryRun",
            result.stdout,
        )

    def test_the_parent_name_function_is_the_same_in_both_scripts(self) -> None:
        pattern = re.compile(r"^function Get-ParentProcessName \{.*?^\}", re.DOTALL | re.MULTILINE)
        copies = [
            pattern.search(path.read_text(encoding="utf-8").replace("\r\n", "\n"))
            for path in (WINDOWS_INSTALLER, WINDOWS_UPGRADER)
        ]
        self.assertTrue(all(copies))
        self.assertEqual(copies[0].group(0), copies[1].group(0))  # type: ignore[union-attr]

    def test_an_install_promises_no_upgrade_for_a_held_or_a_free_tool(self) -> None:
        for status, line in (
            ("outdated", "at 1.0, the source carries 1.1, leaving it alone"),
            (
                "unknown",
                "winget lists 1.0, leaving it alone, since no version comparison is possible",
            ),
        ):
            harness = HELD_BACK_HARNESS.replace("Status = 'outdated' }", f"Status = '{status}' }}")
            for holders, moved in ((self.HOLDERS, False), ([], True)):
                with self.subTest(status=status, held=not moved):
                    lines = self.drive("install", holders, harness)
                    self.assertIn(f"LOG example: {line}", lines)
                    text = "\n".join(lines)
                    self.assertNotIn("-Upgrade", text)
                    self.assertNotIn("-Reinstall", text)
                    self.assertNotIn("INSTALL Example.Cli", lines)
                    upgraded = self.drive("upgrade", holders, harness)
                    self.assertEqual("UPGRADE Example.Cli" in upgraded, moved)

    def test_a_tool_nothing_runs_from_is_upgraded_as_before(self) -> None:
        lines = self.drive("upgrade", [])
        self.assertIn("UPGRADE Example.Cli", lines)
        self.assertNotIn("LOG Held back (in use): example", lines)


PYTHON_ALIAS_HARNESS = r"""
param([string]$Installer, [string]$Cases)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Installer, [ref]$tokens, [ref]$errors)
$wanted = @('Invoke-Apply', 'Get-PythonAliasFinding', 'Repair-PythonName', 'Get-PythonLine', 'Hide-Home')
foreach ($definition in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $wanted -contains $node.Name }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$case = Get-Content -Raw -LiteralPath $Cases | ConvertFrom-Json
function log { param([string]$Message = '') Write-Host "LOG $Message" }
function step { param([string]$Message) Write-Host "STEP $Message" }
function info { param([string]$Message) Write-Host "INFO $Message" }
function warn { param([string]$Message) Write-Host "WARN $Message" }
function confirm { param([string]$Question) return $true }
function Enable-DeveloperMode { }
function Add-PathLengthNote { }
function Invoke-ToolApply { param([string]$ToolName) if ($case.fails) { $script:FAILED += $ToolName } }
function Get-Tool { param([string]$Name) return @{ Package = 'Example.Python' } }
function Get-WingetInstalled { param([string]$Id) return $case.installed }
function Resolve-InstalledVersion { param($Version) return $Version }
function note { param([string]$Tool, [string]$Message) Write-Host "NOTE $Message" }
function Test-AppExecutionAlias { param([string]$Path) return (Test-Path -LiteralPath $Path) }
function Get-AppExecutionAliasPackage { param([string]$Path) return $case.package }
function Get-PythonLineInterpreter { param([string]$Line) return $case.interpreter }
function Get-PythonLineMap { return [ordered]@{} }
$PYTHON_ALIAS_NAMES = @('python.exe', 'python3.exe')
$PYTHON_ALIAS_PACKAGE = 'Microsoft.DesktopAppInstaller_'
$PYTHON_ALIAS_DIR = $case.aliases
$DRY_RUN = $false
$MODE = 'upgrade'
$ELEVATED = $false
$SELECTED = @('python')
$NOTES = @()
$HELD = @()
$CHANGED = @()
$FAILED = @()
Write-Host "EXIT $(Invoke-Apply)"
Write-Host "CHANGED $($CHANGED -join '|')"
"""


@unittest.skipUnless(
    shutil.which("pwsh"), "needs pwsh to drive the Windows installer's own functions"
)
class TestWindowsPythonAliases(unittest.TestCase):
    """An alias holding a python name is reported with the Settings page that turns it off, and stays."""

    SETTINGS = "under Settings, Apps, Advanced app settings, App execution aliases"

    def test_each_kind_of_alias_is_named_and_left_in_place(self) -> None:
        cases = {
            "Microsoft.DesktopAppInstaller_example": f"Turn it off by hand {self.SETTINGS}",
            "Example.Python_example": f"Turn it off {self.SETTINGS} only if",
            None: "whose target package cannot be read",
        }
        for package, expected in cases.items():
            with self.subTest(package=package), tempfile.TemporaryDirectory() as directory:
                aliases = Path(directory, "aliases")
                installed = Path(directory, "installed")
                for parent in (aliases, installed):
                    parent.mkdir()
                stubs = [aliases / name for name in ("python.exe", "python3.exe")]
                for stub in stubs:
                    stub.touch()
                interpreter = installed / "python.exe"
                interpreter.write_bytes(b"example")
                result = run_pwsh_harness(
                    PYTHON_ALIAS_HARNESS,
                    {
                        "package": package,
                        "aliases": str(aliases),
                        "interpreter": str(interpreter),
                        "installed": "3.13.1",
                        "fails": False,
                    },
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(all(stub.exists() for stub in stubs))
                warnings = [li for li in result.stdout.splitlines() if li.startswith("WARN ")]
                self.assertEqual(len(warnings), 2, result.stdout)
                for name, line in zip(("python.exe", "python3.exe"), warnings, strict=True):
                    self.assertTrue(line.startswith(f"WARN python: {name} "), line)
                    self.assertIn(expected, line)
                self.assertTrue((installed / "python3.exe").exists())
                self.assertIn("CHANGED python created python3 beside the 3.13", result.stdout)

    def test_an_apply_names_the_aliases_whatever_became_of_python(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "no managed python": {"installed": "", "fails": False},
            "no registered interpreter": {"installed": "3.13.1", "fails": False},
            "a failed install": {"installed": "3.13.1", "fails": True},
        }
        for state, answers in cases.items():
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                Path(directory, "python3.exe").touch()
                result = run_pwsh_harness(
                    PYTHON_ALIAS_HARNESS,
                    {
                        "package": "Microsoft.DesktopAppInstaller_example",
                        "aliases": directory,
                        "interpreter": None,
                        **answers,
                    },
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.count("WARN python: python3.exe "), 1)

    def test_a_host_without_an_alias_gets_no_warning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            interpreter = Path(directory, "python.exe")
            interpreter.write_bytes(b"example")
            result = run_pwsh_harness(
                PYTHON_ALIAS_HARNESS,
                {
                    "package": None,
                    "aliases": str(Path(directory, "absent")),
                    "interpreter": str(interpreter),
                    "installed": "3.13.1",
                    "fails": False,
                },
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("WARN", result.stdout)


if __name__ == "__main__":
    unittest.main()
