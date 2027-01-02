#!/usr/bin/env python3
"""Drive the PyPI package consume check's pure logic against constructed projects.

Nothing here builds or installs a package.
The end-to-end proof is the hub's own self-test task, test-pypi-consume-task.yml.

Run as `uv run --no-project --with-requirements tests/requirements.txt python tests/test_package_consume_pypi.py`,
or under `-m unittest discover -s tests` the same way.
"""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import no_live_gh  # noqa: F401
import yaml
from fake_child import FakeChild, deliver, signal_as_called
from test_hub_fetch_run import InterruptExitCases
from test_package_consume_interrupts import entry_as_run

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / ".github/actions/package-consume-pypi")
)
import package_consume_pypi as pcp


class VersionsTests(unittest.TestCase):
    def test_a_json_array_of_strings_is_the_list_without_duplicates(self) -> None:
        self.assertEqual(pcp.parse_versions('["3.13", " 3.14 ", "3.13"]'), ["3.13", "3.14"])

    def test_anything_else_is_refused(self) -> None:
        for raw in ("", "not json", "[]", "[3.13]", '["  "]', '"3.13"', '{"a": "3.13"}'):
            with self.subTest(raw=raw), self.assertRaises(SystemExit):
                pcp.parse_versions(raw)


class TopLevelNamesTests(unittest.TestCase):
    def test_packages_modules_and_extensions_are_names_and_metadata_is_not(self) -> None:
        files = [
            "contoso_widget/__init__.py",
            "contoso_widget/core.py",
            "contoso_widget/__pycache__/core.cpython-313.pyc",
            "single.py",
            "speedups.cpython-313-x86_64-linux-gnu.so",
            "contoso_widget-1.2.3.dist-info/METADATA",
            "contoso_widget-1.2.3.data/scripts/tool",
            "contoso_widget.pth",
            "../../../bin/contoso-tool",
            "not-an-identifier/x.py",
            "LICENSE",
            "README.md",
        ]
        self.assertEqual(pcp.top_level_names(files), ["contoso_widget", "single", "speedups"])

    def test_windows_separators_are_read(self) -> None:
        self.assertEqual(pcp.top_level_names(["contoso_widget\\core.py"]), ["contoso_widget"])

    def test_a_directory_counts_only_with_a_module_file_below_it(self) -> None:
        """A force-included data directory provides no module, so its name is not probed."""
        files = [
            "docs/index.rst",
            "licenses/LICENSE.txt",
            "contoso_data/schema.json",
            "contoso_data/nested/defaults.toml",
            "contoso_ns/plugins/widget.py",
            "contoso_speedups/fast.cpython-313-x86_64-linux-gnu.so",
            "contoso_compiled/__init__.pyc",
            "contoso_cached/__pycache__/core.cpython-313.pyc",
        ]
        self.assertEqual(
            pcp.top_level_names(files), ["contoso_ns", "contoso_speedups", "contoso_compiled"]
        )


class OutputTests(unittest.TestCase):
    def test_a_line_leading_workflow_command_in_child_output_is_broken(self) -> None:
        text = "ok\n::error::forged\n  ::notice::indented\nmid ::x\n::stop-commands::t"
        out = pcp.neutralize(text)
        self.assertFalse(any(line.lstrip().startswith("::") for line in out.splitlines()))
        self.assertIn("  : :notice::indented", out)
        self.assertIn("mid ::x", out)
        self.assertIn(": :error::forged", out)


class ProbeTests(unittest.TestCase):
    def test_an_import_that_leaves_a_partial_line_does_not_swallow_the_row(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            (Path(name) / "noisy.py").write_text("import sys\nsys.stdout.write('loading')\n")
            result = subprocess.run(
                [sys.executable, "-c", pcp.IMPORT_PROBE, "noisy"],
                cwd=name,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=60,
            )
        rows = pcp.probe_rows(result.stdout)
        self.assertEqual([r[0] for r in rows["IMPORT"]], ["noisy"])


class LocationTests(unittest.TestCase):
    def test_under_a_root_is_inside_and_a_sibling_prefix_is_not(self) -> None:
        roots = ["/venv/lib/site-packages"]
        self.assertTrue(pcp.is_under("/venv/lib/site-packages/contoso_widget/__init__.py", roots))
        self.assertFalse(pcp.is_under("/venv/lib/site-packages-other/contoso_widget.py", roots))
        self.assertFalse(pcp.is_under("/work/src/contoso_widget/__init__.py", roots))
        self.assertFalse(pcp.is_under("/venv/lib/site-packages/x.py", []))

    def test_probe_rows_group_by_their_first_column(self) -> None:
        rows = pcp.probe_rows("noise\nIMPORT\ta\t/x\nIMPORT\tb\t/y\nROOTS\t/r\n")
        self.assertEqual(rows["IMPORT"], [["a", "/x"], ["b", "/y"]])
        self.assertEqual(rows["ROOTS"], [["/r"]])


class ProjectTests(unittest.TestCase):
    def test_name_and_groups_are_read_from_the_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "pyproject.toml"
            path.write_text(
                '[project]\nname = "contoso-widget"\n\n[dependency-groups]\ndev = ["pytest"]\n'
                'docs = ["mkdocs"]\n',
                encoding="utf-8",
            )
            self.assertEqual(pcp.project_name(path), "contoso-widget")
            path.write_text("[tool.x]\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                pcp.project_name(path)

    def test_one_wheel_and_one_sdist_are_required(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            dist = Path(name)
            with self.assertRaises(SystemExit):
                pcp.find_artifacts(dist)
            (dist / "contoso_widget-1.0-py3-none-any.whl").write_bytes(b"")
            with self.assertRaises(SystemExit):
                pcp.find_artifacts(dist)
            (dist / "contoso_widget-1.0.tar.gz").write_bytes(b"")
            self.assertEqual(sorted(pcp.find_artifacts(dist)), ["sdist", "wheel"])
            (dist / "contoso_widget-1.1-py3-none-any.whl").write_bytes(b"")
            with self.assertRaises(SystemExit):
                pcp.find_artifacts(dist)

    def test_a_project_without_a_lock_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as name, self.assertRaises(OSError):
            pcp.export_requirements(Path(name), Path(name) / "r.txt", {})

    def test_a_project_with_a_lock_installs_the_exported_file(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            project = Path(name)
            (project / "uv.lock").write_text("", encoding="utf-8")
            done = mock.Mock(returncode=0, stdout="", stderr="")
            with (
                mock.patch.object(pcp, "run", return_value=done) as runner,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                arguments = pcp.export_requirements(project, project / "r.txt", {})
            command: list[str] = runner.call_args.args[0]
        self.assertEqual(arguments, ["-r", str(project / "r.txt")])
        for flag in ("--frozen", "--all-groups", "--no-emit-project"):
            self.assertIn(flag, command)

    def test_a_failed_export_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            project = Path(name)
            (project / "uv.lock").write_text("", encoding="utf-8")
            done = mock.Mock(returncode=2, stdout="", stderr="")
            with (
                mock.patch.object(pcp, "run", return_value=done),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(OSError),
            ):
                pcp.export_requirements(project, project / "r.txt", {})


class ConsumeTests(unittest.TestCase):
    """consume() with its commands stubbed, so each early return and skip is driven."""

    def drive(
        self,
        project: Path,
        probes: dict[str, str],
        pytest_status: int = 0,
        requirements: list[str] | None = None,
    ) -> dict[str, str]:
        def fake_run(command: list[str], cwd: Path, env: dict[str, str]) -> mock.Mock:
            self.cwds.append((command, cwd))
            if "-c" in command:
                probe = command[command.index("-c") + 1]
                key = "files" if "dist.version" in probe else "import"
                return mock.Mock(returncode=0, stdout=probes[key], stderr="")
            if "pytest" in command:
                return mock.Mock(returncode=pytest_status, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        report = pcp.Report()
        with (
            mock.patch.object(pcp, "run", fake_run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            pcp.consume(
                "wheel",
                Path("w.whl"),
                "3.13",
                "contoso-widget",
                "1.2.3",
                project,
                [] if requirements is None else requirements,
                project,
                {},
                report,
            )
        return {
            r.check: ("skip" if r.skipped else "pass" if r.ok else "fail") for r in report.results
        }

    cwds: list[tuple[list[str], Path]]

    def setUp(self) -> None:
        self.cwds = []

    def test_installs_run_in_the_project_and_the_tests_run_outside_it(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            project = Path(name) / "project"
            work = Path(name) / "work"
            (project / "tests").mkdir(parents=True)
            work.mkdir()
            report = pcp.Report()
            probes = {"files": self.FILES, "import": self.GOOD}

            def fake_run(command: list[str], cwd: Path, env: dict[str, str]) -> mock.Mock:
                self.cwds.append((command, cwd))
                if "-c" in command:
                    key = (
                        "files" if "dist.version" in command[command.index("-c") + 1] else "import"
                    )
                    return mock.Mock(returncode=0, stdout=probes[key], stderr="")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(pcp, "run", fake_run), contextlib.redirect_stdout(io.StringIO()):
                pcp.consume(
                    "wheel",
                    Path("w.whl"),
                    "3.13",
                    "contoso-widget",
                    "1.2.3",
                    project,
                    ["-r", "x"],
                    work,
                    {},
                    report,
                )
        installs = [cwd for command, cwd in self.cwds if command[:3] == ["uv", "pip", "install"]]
        pytests = [cwd for command, cwd in self.cwds if "pytest" in command]
        self.assertEqual(installs, [project, project])
        self.assertEqual(pytests, [work])

    FILES = 'VERSION\t1.2.3\nFILES\t["contoso_widget/__init__.py"]\n'
    GOOD = "ROOTS\t/venv/site\nIMPORT\tcontoso_widget\t/venv/site/contoso_widget/__init__.py\n"

    def test_missing_exported_dependencies_fail_the_tests_row_and_skip_their_install(self) -> None:
        installs: list[list[str]] = []
        report = pcp.Report()

        def fake_run(command: list[str], cwd: Path, env: dict[str, str]) -> mock.Mock:
            installs.append(command)
            if "-c" in command:
                key = "files" if "dist.version" in command[command.index("-c") + 1] else "import"
                return mock.Mock(
                    returncode=0, stdout={"files": self.FILES, "import": self.GOOD}[key], stderr=""
                )
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as name:
            project = Path(name)
            (project / "tests").mkdir()
            with mock.patch.object(pcp, "run", fake_run), contextlib.redirect_stdout(io.StringIO()):
                pcp.consume(
                    "wheel", Path("w.whl"), "3.13", "contoso-widget", "1.2.3",
                    project, None, project, {}, report,
                )  # fmt: skip
        rows = {r.check: r for r in report.results}
        self.assertNotIn("test dependencies", rows)
        self.assertEqual(rows["import location"].ok, True)
        self.assertFalse(rows["tests"].ok)
        self.assertIn("could not be exported", rows["tests"].detail)
        self.assertFalse([c for c in installs if "pytest" in c])
        self.assertEqual(len([c for c in installs if c[:3] == ["uv", "pip", "install"]]), 1)

    def test_a_source_tree_import_fails_the_location_row(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            rows = self.drive(
                Path(name),
                {
                    "files": self.FILES,
                    "import": "ROOTS\t/venv/site\nIMPORT\tcontoso_widget\t/src/contoso_widget/__init__.py\n",
                },
            )
        self.assertEqual(rows["import location"], "fail")

    def test_a_distribution_with_no_importable_name_skips_the_location_row(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            rows = self.drive(
                Path(name),
                {
                    "files": 'VERSION\t1.2.3\nFILES\t["contoso_widget-1.2.3.dist-info/METADATA"]\n',
                    "import": "",
                },
            )
        self.assertEqual(rows["import location"], "skip")

    def test_a_name_the_probe_never_reported_fails_the_location_row(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            rows = self.drive(Path(name), {"files": self.FILES, "import": "ROOTS\t/venv/site\n"})
        self.assertEqual(rows["import location"], "fail")

    def test_a_version_mismatch_fails_and_a_missing_tests_folder_skips(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            rows = self.drive(
                Path(name), {"files": self.FILES.replace("1.2.3", "9.9.9"), "import": self.GOOD}
            )
        self.assertEqual(rows["version"], "fail")
        self.assertEqual(rows["import location"], "pass")
        self.assertEqual(rows["tests"], "skip")

    def test_pytest_collecting_nothing_skips_and_a_failing_run_fails(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            project = Path(name)
            (project / "tests").mkdir()
            probes = {"files": self.FILES, "import": self.GOOD}
            self.assertEqual(self.drive(project, probes, 5)["tests"], "skip")
            self.assertEqual(self.drive(project, probes, 1)["tests"], "fail")
            self.assertEqual(self.drive(project, probes, 0)["tests"], "pass")


class CheckTests(unittest.TestCase):
    def test_a_timed_out_export_still_runs_the_artifact_checks_and_writes_the_summary(self) -> None:
        seen: list[object] = []

        def fake_consume(*args: object) -> None:
            seen.append(args[6])

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "dist").mkdir()
            summary = root / "summary.md"
            timeout = subprocess.TimeoutExpired(["uv", "export"], 900)
            with (
                mock.patch.object(pcp, "project_name", return_value="contoso-widget"),
                mock.patch.object(pcp, "find_artifacts", return_value={"wheel": root / "w.whl"}),
                mock.patch.object(pcp, "export_requirements", side_effect=timeout),
                mock.patch.object(pcp, "consume", fake_consume),
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                status = pcp.check(root, "1.2.3", ["3.13"], root)
            text = summary.read_text(encoding="utf-8")
        self.assertEqual(status, 1)
        self.assertEqual(seen, [None])
        self.assertIn("timed out", text)
        self.assertIn("| all | test dependencies | fail |", text)


class ReportTests(unittest.TestCase):
    def test_a_failure_is_an_escaped_annotation_and_a_table_row(self) -> None:
        report = pcp.Report()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            report.add("wheel py3.13", "tests", False, "a|b\n::error::forged")
        lines = buffer.getvalue().splitlines()
        self.assertEqual(len([line for line in lines if line.startswith("::error::")]), 1)
        self.assertIn("%0A", lines[1])
        self.assertTrue(report.failed)
        self.assertIn("a\\|b", report.table())

    def test_a_skipped_row_is_not_a_failure_and_reads_skip(self) -> None:
        report = pcp.Report()
        with contextlib.redirect_stdout(io.StringIO()):
            report.add("wheel py3.13", "tests", True, "no tests", skipped=True)
        self.assertFalse(report.failed)
        self.assertIn("| skip |", report.table())


class InterruptTests(unittest.TestCase):
    def setUp(self) -> None:
        pcp.received.clear()
        self.addCleanup(pcp.received.clear)

    def test_the_first_signal_is_recorded_and_a_later_one_is_passed_over(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            pcp.on_signal(15, None)
        pcp.on_signal(2, None)
        self.assertEqual(pcp.received, [15])

    def test_an_interrupt_in_main_returns_the_recorded_signal(self) -> None:
        def interrupt(_argv: object) -> int:
            pcp.received.append(15)
            raise KeyboardInterrupt

        with (
            mock.patch.object(pcp, "main", interrupt),
            mock.patch.object(signal, "signal"),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(pcp.entry([]), 15)
        self.assertIn("interrupted by SIGTERM", err.getvalue())

    def run_child(self, child: FakeChild) -> None:
        """Run one command through `pcp.run`, with `child` as what `Popen` returns."""
        with (
            mock.patch.object(subprocess, "Popen", return_value=child),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            pcp.run(["uv", "venv"], Path.cwd(), {})

    def handle_signals(self) -> None:
        """Install the script's handler for both signals, so a stop's hold takes it over."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, pcp.on_signal)

    def test_a_signal_as_the_child_starts_still_stops_it(self) -> None:
        """A signal landing inside `Popen` is held until `child` is set, so the stop reaches it."""
        self.handle_signals()
        child = FakeChild()
        self.addCleanup(pcp.held.clear)

        def start(*_args: object, **_kwargs: object) -> FakeChild:
            deliver(signal.SIGTERM)
            return child

        with (
            mock.patch.object(subprocess, "Popen", side_effect=start),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            pcp.run(["uv", "venv"], Path.cwd(), {})
        self.assertEqual(["terminate", "timed-wait", "kill", "reap", "close"], child.calls)
        self.assertEqual([signal.SIGTERM], pcp.received)
        self.assertEqual([], pcp.held)

    def test_a_first_signal_as_the_stop_wait_expires_still_kills_and_reaps_the_child(self) -> None:
        """The child outlasts the bound and ignores SIGTERM, and the first signal lands at the kill.

        Raised there, the signal would skip the kill, and the child would run on after the script.
        """
        self.handle_signals()
        child = FakeChild(
            signal_at="kill-check",
            signum=signal.SIGTERM,
            communicate=subprocess.TimeoutExpired(["uv"], 900),
        )
        with self.assertRaises(KeyboardInterrupt):
            self.run_child(child)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], pcp.received)

    def test_a_child_outlasting_sigterm_is_killed_and_the_first_error_kept(self) -> None:
        """With no signal, the child still running after the stop's wait is killed and reaped.

        The wait's own timeout is suppressed, so the caller sees the error that started the stop.
        """
        original = subprocess.TimeoutExpired(["uv"], 900)
        child = FakeChild(communicate=original)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_child(child)
        self.assertIs(original, caught.exception)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )

    def test_a_first_signal_as_the_first_stop_starts_leaves_the_second_call_to_stop(self) -> None:
        """Raised before the first stop's hold, the signal leaves the second call to stop the child whole.

        Deleting that second call leaves the child running, which this case fails on.
        """
        self.handle_signals()
        child = FakeChild(communicate=subprocess.TimeoutExpired(["uv"], 900))
        with (
            signal_as_called(pcp.run_deadline.stop.__code__),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_child(child)
        self.assertEqual(
            ["communicate", "terminate", "timed-wait", "kill", "reap", "close"], child.calls
        )
        self.assertEqual([signal.SIGTERM], pcp.received)

    def test_a_child_ending_in_the_stop_wait_is_not_killed(self) -> None:
        child = FakeChild(communicate=subprocess.TimeoutExpired(["uv"], 900), ends_on_sigterm=True)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_child(child)
        self.assertEqual(["communicate", "terminate", "timed-wait", "close"], child.calls)


class InterruptExitTests(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `entry` installs its handler for both signals."""
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        pcp.received.clear()
        self.addCleanup(pcp.received.clear)
        self.module = entry_as_run(pcp)

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class WiringTests(unittest.TestCase):
    """No hub run reaches the build-pypi job, so the step wiring is held here."""

    ROOT = Path(__file__).resolve().parents[1]

    def workflow(self) -> dict[Any, Any]:
        text = (self.ROOT / ".github/workflows/build-release-task.yml").read_text(encoding="utf-8")
        workflow: dict[Any, Any] = yaml.safe_load(text)
        return workflow

    def test_the_check_follows_the_hub_default_under_its_condition_and_uploads_nothing(
        self,
    ) -> None:
        job = self.workflow()["jobs"]["build-pypi"]
        steps = {step["name"]: (index, step) for index, step in enumerate(job["steps"])}
        build = steps["Run hub build-pypi default step"]
        check = steps["Run package consume check step"]
        self.assertLess(build[0], check[0])
        self.assertEqual(check[1]["if"], build[1]["if"])
        self.assertNotIn("upload-artifact", check[1]["uses"])
        self.assertEqual(
            check[1]["with"]["version"], "${{ steps.pypi-build-default.outputs.version }}"
        )
        self.assertEqual(build[1]["id"], "pypi-build-default")

    def test_the_default_build_exports_the_version_it_wrote(self) -> None:
        text = (self.ROOT / ".github/actions/pypi-build-default/action.yml").read_text("utf-8")
        outputs: dict[str, Any] = yaml.safe_load(text)["outputs"]
        self.assertEqual(outputs["version"]["value"], "${{ steps.pypiver.outputs.version }}")

    def test_the_input_is_validated_like_the_unit_test_input(self) -> None:
        workflow = self.workflow()
        declared = workflow[True]["workflow_call"]["inputs"]["python-versions"]
        self.assertEqual(declared["type"], "string")
        self.assertEqual(declared["default"], "")
        validate = (self.ROOT / ".github/workflows/validate-task.yml").read_text(encoding="utf-8")
        job = workflow["jobs"]["build-pypi"]
        step = next(s for s in job["steps"] if s["name"] == "Validate python-versions input step")
        jq = next(line for line in step["run"].splitlines() if "jq -e -s" in line)
        self.assertIn(jq.split("<<<")[0].split("if ! ")[1].strip(), validate)
        self.assertEqual(step["env"]["PYTHON_VERSIONS"], "${{ inputs.python-versions }}")
        self.assertIn("%25", step["run"])


if __name__ == "__main__":
    unittest.main()
