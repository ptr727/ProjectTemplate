#!/usr/bin/env python3
"""Drive the NuGet package consume check's pure logic against constructed packages.

Nothing here runs dotnet. The packages are zips holding only the entries the static shape check
reads, and the end-to-end proof is the hub's own self-test task, test-nuget-consume-task.yml.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_package_consume_nuget.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401
import yaml
from workflow_steps import run_step_script, step_script

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / ".github/actions/package-consume-nuget")
)
import package_consume_nuget as pcn

NUSPEC = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>Contoso.Widget</id>
    <version>{version}</version>
    <dependencies>{groups}</dependencies>
  </metadata>
</package>
"""


def build_package(
    directory: Path,
    folders: tuple[str, ...] = ("net10.0", "net11.0"),
    version: str = "1.2.3",
    groups: tuple[str, ...] = ("net10.0", "net11.0"),
    symbols: bool = True,
) -> Path:
    package = directory / f"Contoso.Widget.{version}.nupkg"
    group_xml = "".join(f'<group targetFramework="{g}" />' for g in groups)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("Contoso.Widget.nuspec", NUSPEC.format(version=version, groups=group_xml))
        for folder in folders:
            archive.writestr(f"lib/{folder}/Contoso.Widget.dll", b"dll")
    if symbols:
        (directory / f"Contoso.Widget.{version}.snupkg").write_bytes(b"symbols")
    return package


def shape(directory: Path, package: Path, **overrides: object) -> dict[str, bool]:
    report = pcn.Report()
    arguments: dict[str, object] = {
        "frameworks": ["net10.0", "net11.0"],
        "version": "1.2.3",
        "symbols_expected": True,
        "symbol_format": "snupkg",
    }
    arguments.update(overrides)
    with contextlib.redirect_stdout(io.StringIO()):
        pcn.static_shape(package, report=report, **arguments)  # type: ignore[arg-type]
    return {r.check: r.ok for r in report.results}


class NormalizeTests(unittest.TestCase):
    def test_spellings_meet_at_the_folder_name(self) -> None:
        cases = {
            "net10.0": "net10.0",
            "NET10.0": "net10.0",
            ".NETCoreApp,Version=v10.0": "net10.0",
            ".NETCoreApp,Version=v3.1": "netcoreapp3.1",
            ".NETStandard2.0": "netstandard2.0",
            ".NETCoreApp3.1": "netcoreapp3.1",
            ".NETStandard,Version=v2.1": "netstandard2.1",
            ".NETFramework4.8": "net48",
            "net10.0-windows7.0": "net10.0-windows",
            "net10.0-windows": "net10.0-windows",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(pcn.normalize_tfm(raw), expected)

    def test_declared_frameworks_prefers_the_plural_and_drops_duplicates(self) -> None:
        self.assertEqual(
            pcn.declared_frameworks(
                {"TargetFrameworks": "net10.0;net11.0;net10.0", "TargetFramework": ""}
            ),
            ["net10.0", "net11.0"],
        )
        self.assertEqual(pcn.declared_frameworks({"TargetFramework": "net10.0"}), ["net10.0"])
        self.assertEqual(pcn.declared_frameworks({}), [])

    def test_expected_attribute(self) -> None:
        self.assertEqual(pcn.expected_attribute("net11.0"), ".NETCoreApp,Version=v11.0")
        self.assertEqual(pcn.expected_attribute("netstandard2.0"), ".NETStandard,Version=v2.0")
        self.assertIsNone(pcn.expected_attribute("net48"))


class PlanTests(unittest.TestCase):
    def test_global_line_goes_first_and_the_rest_follow_newest_first(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], "11.0"), ["11.0", "10.0"])
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], "10.0"), ["10.0", "11.0"])

    def test_a_global_line_the_project_does_not_declare_is_still_installed(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0"], "11.0"), ["11.0", "10.0"])

    def test_without_a_global_json_the_newest_declared_line_leads(self) -> None:
        self.assertEqual(pcn.plan_versions(["net10.0", "net11.0"], None), ["11.0", "10.0"])

    def test_nothing_declared_and_no_global_json_leaves_the_fallback_to_the_action(self) -> None:
        self.assertEqual(pcn.plan_versions(["netstandard2.0", "net48"], None), [])

    def test_global_json_line_reads_comments_and_missing_versions(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "global.json"
            self.assertIsNone(pcn.global_json_line(path))
            path.write_text(
                '// pinned\n{"sdk": {"version": "10.0.404", "rollForward": "latestFeature"}}'
            )
            self.assertEqual(pcn.global_json_line(path), "10.0")
            path.write_text('{"sdk": {"rollForward": "latestMajor"}}')
            self.assertIsNone(pcn.global_json_line(path))
            path.write_text("{ not json")
            self.assertIsNone(pcn.global_json_line(path))


class StaticShapeTests(unittest.TestCase):
    def test_a_correct_package_passes_every_check(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory))
        self.assertEqual(len(result), 4)
        self.assertTrue(all(result.values()), result)

    def test_a_missing_lib_folder_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory, folders=("net10.0",)))
        self.assertFalse(result["lib folders equal declared frameworks"])

    def test_an_extra_lib_folder_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(
                directory, build_package(directory, folders=("net10.0", "net11.0", "net9.0"))
            )
        self.assertFalse(result["lib folders equal declared frameworks"])

    def test_a_wrong_nuspec_version_fails_and_build_metadata_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, version="1.2.4")
            self.assertFalse(shape(directory, package)["nuspec version equals the build version"])
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, version="1.2.3-gabc123")
            result = shape(directory, package, version="1.2.3-gabc123+0f0f")
            self.assertTrue(result["nuspec version equals the build version"])

    def test_a_missing_dependency_group_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            result = shape(directory, build_package(directory, groups=("net10.0",)))
        self.assertFalse(result["dependency group per framework"])

    def test_dependency_groups_in_the_long_spelling_count(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(
                directory, groups=(".NETCoreApp,Version=v10.0", ".NETCoreApp,Version=v11.0")
            )
            self.assertTrue(shape(directory, package)["dependency group per framework"])

    def test_a_missing_symbol_package_fails_only_where_symbols_are_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory, symbols=False)
            self.assertFalse(shape(directory, package)["symbol package exists"])
            (directory / "Contoso.Other.9.9.9.snupkg").write_bytes(b"sibling")
            self.assertFalse(shape(directory, package)["symbol package exists"])
            self.assertNotIn(
                "symbol package exists", shape(directory, package, symbols_expected=False)
            )

    def test_the_symbol_package_name_follows_the_format(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = build_package(directory)
            self.assertFalse(
                shape(directory, package, symbol_format="symbols.nupkg")["symbol package exists"]
            )


class AssetsTests(unittest.TestCase):
    @staticmethod
    def assets(folder: str, extra: tuple[str, ...] = ()) -> dict[str, object]:
        runtime: dict[str, object] = {
            f"lib/{folder}/Contoso.Widget.dll": {},
            **{f"lib/{x}/Contoso.Widget.dll": {} for x in extra},
        }
        return {
            "targets": {
                ".NETCoreApp,Version=v10.0": {
                    "Contoso.Widget/1.2.3": {"compile": runtime, "runtime": runtime}
                }
            }
        }

    def test_the_resolved_folder_and_assembly_are_read(self) -> None:
        self.assertEqual(
            pcn.resolved_folder(self.assets("net10.0"), "contoso.widget"),
            ("net10.0", ["Contoso.Widget"]),
        )

    def test_an_ambiguous_or_missing_package_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            pcn.resolved_folder(self.assets("net10.0", ("net11.0",)), "Contoso.Widget")
        with self.assertRaises(ValueError):
            pcn.resolved_folder(self.assets("net10.0"), "Other.Package")
        with self.assertRaises(ValueError):
            pcn.resolved_folder({"targets": {}}, "Contoso.Widget")


class ReportTests(unittest.TestCase):
    def test_a_failure_is_an_escaped_annotation_and_a_table_row(self) -> None:
        report = pcn.Report()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            report.add("net10.0", "check", False, "a|b\n::error::forged")
        lines = buffer.getvalue().splitlines()
        self.assertEqual(len([line for line in lines if line.startswith("::error::")]), 1)
        self.assertIn("%0A", lines[1])
        self.assertTrue(report.failed)
        self.assertIn("a\\|b", report.table())
        self.assertEqual(len(report.table().splitlines()), 3)


class OutputTests(unittest.TestCase):
    def test_a_line_leading_workflow_command_in_child_output_is_broken(self) -> None:
        out = pcn.neutralize(
            "ok\n::error::forged\n  ::notice::indented\nmid ::x\n::stop-commands::t"
        )
        self.assertFalse(any(line.lstrip().startswith("::") for line in out.splitlines()))
        self.assertIn("  : :notice::indented", out)
        self.assertIn("mid ::x", out)
        self.assertIn(": :error::forged", out)


class PackageSelectionTests(unittest.TestCase):
    def test_a_referenced_project_package_does_not_hide_the_projects_own(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            own = build_package(directory)
            other = directory / "Contoso.Other.1.0.0.nupkg"
            with zipfile.ZipFile(other, "w") as archive:
                archive.writestr(
                    "Contoso.Other.nuspec",
                    NUSPEC.format(version="1.0.0", groups="").replace(
                        "Contoso.Widget", "Contoso.Other"
                    ),
                )
            self.assertEqual(pcn.find_package(directory, "Contoso.Widget"), own)
            with self.assertRaises(SystemExit):
                pcn.find_package(directory)
            with self.assertRaises(SystemExit):
                pcn.find_package(directory, "Contoso.Missing")


class ConsumerEnvironmentTests(unittest.TestCase):
    def test_a_consumers_own_sdk_home_is_kept_off_the_users_path(self) -> None:
        """On Windows the SDK's first run under a new home appends its tools folder to the user's PATH."""
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (work / "feed").mkdir()
        failed = subprocess.CompletedProcess[str]([], 1, "", "")
        with (
            mock.patch.dict(os.environ, {"DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "true"}),
            mock.patch.object(pcn, "run", return_value=failed) as restore,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            pcn.consume(
                "Contoso.Widget",
                "1.2.3",
                "net10.0",
                ["net10.0"],
                "10.0",
                work / "feed",
                work,
                pcn.Report(),
            )
        env: dict[str, str] = restore.call_args.args[2]
        self.assertEqual(env["DOTNET_CLI_HOME"], str(work / "net10.0" / "home"))
        self.assertEqual(env["DOTNET_ADD_GLOBAL_TOOLS_TO_PATH"], "false")


class PropertyTimeoutTests(unittest.TestCase):
    def test_a_timed_out_property_read_is_a_reported_failure_not_a_traceback(self) -> None:
        timeout = subprocess.TimeoutExpired(["dotnet", "msbuild"], 900)
        with (
            mock.patch.object(pcn, "run_child", side_effect=timeout),
            contextlib.redirect_stdout(io.StringIO()) as printed,
            self.assertRaises(SystemExit) as raised,
        ):
            pcn.project_properties("src/Widget.csproj")
        self.assertEqual(1, raised.exception.code)
        self.assertIn("::error::Reading src/Widget.csproj properties timed out", printed.getvalue())


class InterruptTests(unittest.TestCase):
    def setUp(self) -> None:
        pcn.received.clear()
        self.addCleanup(pcn.received.clear)

    def test_the_first_signal_is_recorded_and_a_later_one_is_passed_over(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            pcn.on_signal(15, None)
        pcn.on_signal(2, None)
        self.assertEqual(pcn.received, [15])

    def test_an_interrupt_in_main_returns_the_recorded_signal(self) -> None:
        def interrupt(_argv: object) -> int:
            pcn.received.append(15)
            raise KeyboardInterrupt

        with (
            mock.patch.object(pcn, "main", interrupt),
            mock.patch.object(signal, "signal"),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(pcn.entry([]), 15)
        self.assertIn("interrupted by SIGTERM", err.getvalue())


@unittest.skipUnless(os.name == "posix", "the step runs a stand-in python3 on PATH")
class WorkFolderTests(unittest.TestCase):
    """The step that makes the work folder removes it, and exits with the check's own status."""

    STEPS = (
        ("package-consume-nuget", "Consume the package step"),
        ("package-consume-pypi", "Consume the PyPI package step"),
    )

    def consume(self, action: str, step: str, stub: str) -> tuple[int, str, list[Path]]:
        """Run `step` over a python3 holding `stub`, returning its status, stderr, and RUNNER_TEMP's entries."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("bin", "temp"):
            (root / name).mkdir()
        python = root / "bin/python3"
        python.write_text(f'#!/bin/sh\n: > "$WORK_DIR/file"\n{stub}\n', encoding="utf-8")
        python.chmod(0o755)
        definition = WiringTests.ROOT / ".github/actions" / action / "action.yml"
        code, _, stderr, _ = run_step_script(
            step_script(definition, step),
            root,
            {
                "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "GITHUB_ACTION_PATH": str(definition.parent),
                "RUNNER_TEMP": str(root / "temp"),
            },
        )
        return code, stderr, list((root / "temp").iterdir())

    def test_the_work_folder_is_removed_whether_the_check_passes_or_fails(self) -> None:
        for action, step in self.STEPS:
            for status in (0, 3):
                with self.subTest(action=action, status=status):
                    code, stderr, left = self.consume(action, step, f"exit {status}")
                    self.assertEqual((status, []), (code, left), stderr)

    def test_a_folder_that_cannot_be_removed_keeps_the_checks_status(self) -> None:
        """A caller's own tests run in the folder, and one can leave a read-only directory there."""
        lock = 'mkdir "$WORK_DIR/d" && : > "$WORK_DIR/d/f" && chmod 555 "$WORK_DIR/d"'
        for action, step in self.STEPS:
            with self.subTest(action=action):
                code, stderr, _ = self.consume(action, step, lock)
                self.assertEqual(0, code, stderr)


class WiringTests(unittest.TestCase):
    """No hub run reaches the build-nuget job, so the step wiring is held here."""

    ROOT = Path(__file__).resolve().parents[1]

    def test_the_fallback_line_matches_the_dotnet_sdk_action(self) -> None:
        text = (self.ROOT / ".github/actions/dotnet-sdk/action.yml").read_text(encoding="utf-8")
        match = re.search(r"fallback=(\d+)\.x", text)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(1), pcn.FALLBACK_LINE.split(".")[0])

    def test_the_build_nuget_job_plans_installs_and_consumes_in_order(self) -> None:
        text = (self.ROOT / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        job: dict[str, Any] = yaml.safe_load(text)["jobs"]["build-nuget"]
        steps = {step["name"]: (index, step) for index, step in enumerate(job["steps"])}
        build = steps["Run hub build-nuget default step"]
        plan = steps["Plan package consume step"]
        install = steps["Setup consumer .NET runtimes step"]
        check = steps["Run package consume check step"]
        hook = steps["Run caller package-consume hook step"]
        self.assertLess(build[0], plan[0])
        self.assertLess(plan[0], install[0])
        self.assertLess(install[0], check[0])
        self.assertLess(check[0], hook[0])
        self.assertEqual(plan[1]["with"]["mode"], "plan")
        self.assertEqual(check[1]["with"]["mode"], "check")
        self.assertEqual(
            install[1]["with"]["versions"], "${{ steps.package-consume-plan.outputs.sdk-versions }}"
        )
        for _, step in (plan, install, check):
            self.assertEqual(step["if"], build[1]["if"])
        self.assertIn(
            "hashFiles('.github/actions/package-consume/action.yml') != ''", hook[1]["if"]
        )
        for _, step in (plan, install, check, hook):
            self.assertNotIn("upload-artifact", step.get("uses", ""))


if __name__ == "__main__":
    unittest.main()
