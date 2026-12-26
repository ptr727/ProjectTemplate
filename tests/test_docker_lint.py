#!/usr/bin/env python3
"""Test bounded and observable Docker lint execution."""

from __future__ import annotations

import ast
import contextlib
import io
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import no_live_gh  # noqa: F401
from host_capability import requires_python_3_12, requires_symlink
from test_hub_fetch_run import InterruptExitCases

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "spec"))
import docker_lint
import git_env

MOUNT_SOURCE = re.compile(r'^type=bind,"src=(.*)",dst=')
MANIFEST = REPO / docker_lint.PIN_MANIFEST


class FakeRunner:
    """Record commands and return configured Docker results."""

    def __init__(
        self,
        failure: int | None = None,
        timeout: bool = False,
        fail_on: tuple[str, ...] = ("docker", "run"),
        pull_failures: int = 0,
        pull_timeout: bool = False,
    ) -> None:
        self.commands: list[tuple[list[str], int]] = []
        self.mounted: list[dict[str, bool]] = []
        self.sources: list[Path] = []
        self.modes: list[int] = []
        self.failure = failure
        self.timeout = timeout
        self.fail_on = fail_on
        self.pull_failures = pull_failures
        self.pull_timeout = pull_timeout

    def __call__(
        self, command: list[str], timeout: int, *, capture_output: bool = False
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append((command, timeout))
        for argument in command:
            source = MOUNT_SOURCE.search(argument)
            if source:
                tree = Path(source.group(1).replace('""', '"'))
                self.mounted.append(
                    {
                        path.relative_to(tree).as_posix(): path.is_symlink()
                        for path in tree.rglob("*")
                    }
                )
                self.sources.append(tree)
                self.modes.append(stat.S_IMODE(tree.stat().st_mode))
        if self.timeout and command[:2] == ["docker", "run"]:
            raise docker_lint.CommandTimedOut(f"timed out after {timeout}s")
        if command[:2] == ["docker", "pull"]:
            if self.pull_timeout:
                raise docker_lint.CommandTimedOut(f"timed out after {timeout}s")
            if self.pull_failures:
                self.pull_failures -= 1
                return subprocess.CompletedProcess(
                    command, 1, "", "connection reset\n::error::by peer\n"
                )
        returncode = (
            self.failure
            if self.failure is not None and tuple(command[: len(self.fail_on)]) == self.fail_on
            else 0
        )
        return subprocess.CompletedProcess(command, returncode, "", "")


class DockerLintCase(unittest.TestCase):
    """Build a small tracked tree for each runner scenario."""

    def setUp(self) -> None:
        self.enterContext(git_env.git_location_cleared())
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        # A separate temp dir, not self.root's own parent, which is the shared system temp root.
        self.outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sleeps: list[float] = []
        self.enterContext(mock.patch.object(docker_lint, "_sleep", self.sleeps.append))

    def track(self, name: str, body: str = "content\n") -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "--", name], check=True)

    def track_symlink(self, name: str, target: Path) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        subprocess.run(["git", "-C", str(self.root), "add", "--", name], check=True)

    def invoke(self, selected: set[str], runner: FakeRunner) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = docker_lint.lint(self.root, 17, selected, runner)
        return result, output.getvalue()

    def test_quiet_success_reports_targets_phases_and_completion(self) -> None:
        self.track("README.md")
        runner = FakeRunner()
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(0, result)
        self.assertIn("TARGETS markdownlint: 1 file(s)", output)
        self.assertIn("PHASE pull", output)
        self.assertIn("PHASE execution: pulls complete, repository mounts begin", output)
        self.assertIn("START lint markdownlint (1 file(s)) (timeout 17s)", output)
        self.assertIn("COMPLETE lint markdownlint (1 file(s))", output)
        self.assertIn("RESULT success: 1 linter(s) completed", output)
        run = next(command for command, _ in runner.commands if command[:2] == ["docker", "run"])
        self.assertIn("--network=none", run)
        self.assertEqual(1, len(runner.sources))
        self.assertNotEqual(self.root, runner.sources[0])
        self.assertIn(docker_lint.docker_mount(runner.sources[0], "/workdir"), run)
        self.assertIn(docker_lint.read_pins(MANIFEST)["markdownlint"], run)
        self.assertEqual("--", run[-2])
        self.assertEqual("README.md", run[-1])
        self.assertTrue(all(timeout == 17 for _, timeout in runner.commands))

    def pulls(self, runner: FakeRunner) -> list[list[str]]:
        return [command for command, _ in runner.commands if command[:2] == ["docker", "pull"]]

    def test_each_image_is_pulled_at_the_manifest_s_pin(self) -> None:
        self.track("README.md")
        self.track("tool.sh", "#!/bin/sh\n")
        runner = FakeRunner()
        result, output = self.invoke({"markdownlint", "shellcheck"}, runner)
        self.assertEqual(0, result, output)
        pins = docker_lint.read_pins(MANIFEST)
        expected = [
            ["docker", "pull", "--quiet", pins["markdownlint"]],
            ["docker", "pull", "--quiet", pins["shellcheck"]],
        ]
        self.assertEqual(expected, self.pulls(runner))

    def test_each_container_runs_from_the_manifest_s_pin_with_no_lookup(self) -> None:
        """The pin carries the digest, so no `docker image inspect` stands between pull and run."""
        self.track("README.md")
        self.track("tool.sh", "#!/bin/sh\n")
        self.track("tool.ps1")
        runner = FakeRunner()
        result, output = self.invoke({"markdownlint", "shellcheck", "PSScriptAnalyzer"}, runner)
        self.assertEqual(0, result, output)
        pins = docker_lint.read_pins(MANIFEST)
        pulled = [command[-1] for command in self.pulls(runner)]
        self.assertEqual([pins["markdownlint"], pins["shellcheck"], pins["powershell"]], pulled)
        runs = [command for command, _ in runner.commands if command[:2] == ["docker", "run"]]
        self.assertEqual(4, len(runs), runs)
        ran = [next(argument for argument in run if argument in pulled) for run in runs]
        self.assertEqual([*pulled, pins["powershell"]], ran)
        self.assertEqual(
            [["docker", "pull"]] * 3
            + [["docker", "run"]] * 2
            + [["docker", "volume"]]
            + [["docker", "run"]] * 2,
            [command[:2] for command, _ in runner.commands],
        )

    def test_the_manifest_pins_every_linter_at_a_version_tag_and_digest(self) -> None:
        """Dependabot compares a version tag, so a moving tag such as latest would never be bumped."""
        pins = docker_lint.read_pins(MANIFEST)
        self.assertEqual({linter.stage for linter in docker_lint.LINTERS}, set(pins))
        for stage, image in pins.items():
            with self.subTest(stage=stage):
                tag = image.split("@", 1)[0].rsplit(":", 1)[1]
                self.assertRegex(tag, r"^v?\d+\.\d+")

    def test_a_failed_pull_is_retried_within_the_bound(self) -> None:
        self.track("README.md")
        runner = FakeRunner(pull_failures=2)
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(0, result, output)
        self.assertEqual(3, len(self.pulls(runner)))
        self.assertEqual([15, 30], self.sleeps)
        self.assertIn("RETRY pull markdownlint in 15s", output)
        self.assertIn("COMPLETE pull markdownlint attempt 3/3", output)

    def test_a_pull_failing_every_attempt_fails_the_run(self) -> None:
        self.track("README.md")
        runner = FakeRunner(pull_failures=docker_lint.PULL_ATTEMPTS)
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(1, result, output)
        self.assertEqual(docker_lint.PULL_ATTEMPTS, len(self.pulls(runner)))
        self.assertEqual(docker_lint.PULL_ATTEMPTS - 1, len(self.sleeps))
        self.assertIn(
            "RESULT failed: container failure (exit 1): connection reset ::error::by peer", output
        )
        self.assertNotIn("PHASE execution", output)

    def test_pull_mode_pulls_each_image_with_the_retry_and_lints_nothing(self) -> None:
        """validate-task.yml's lint steps and the repo gate pull through this one loop."""
        images = ["r.io/a:1.0@sha256:" + "a" * 64, "r.io/b:1.0@sha256:" + "b" * 64]
        runner = FakeRunner(pull_failures=1)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = docker_lint.pull(images, 17, runner)
        self.assertEqual(0, result, output.getvalue())
        expected = [["docker", "pull", "--quiet", images[0]]] * 2
        expected.append(["docker", "pull", "--quiet", images[1]])
        self.assertEqual(expected, self.pulls(runner))
        self.assertEqual([15], self.sleeps)
        self.assertEqual(expected, [command for command, _ in runner.commands])
        self.assertIn("RESULT success: 2 image(s) pulled", output.getvalue())
        runner = FakeRunner(pull_failures=docker_lint.PULL_ATTEMPTS)
        with contextlib.redirect_stdout(io.StringIO()) as failed:
            self.assertEqual(1, docker_lint.pull(images, 17, runner))
        self.assertEqual(docker_lint.PULL_ATTEMPTS, len(self.pulls(runner)))
        self.assertIn(
            "RESULT failed: container failure (exit 1): connection reset ::error::by peer",
            failed.getvalue(),
        )

    def test_a_retried_or_failed_pull_is_annotated_only_under_actions(self) -> None:
        """A plain log line never reaches the run summary, so a rescued pull would leave no trace there."""
        image = "r.io/a:1.0@sha256:" + "a" * 64
        for actions, expected in (
            ("true", ["::warning::", "::warning::", "::error::"]),
            ("", []),
        ):
            with self.subTest(actions=actions):
                runner = FakeRunner(pull_failures=docker_lint.PULL_ATTEMPTS)
                with (
                    mock.patch.dict(os.environ, {"GITHUB_ACTIONS": actions}),
                    contextlib.redirect_stdout(io.StringIO()) as output,
                ):
                    self.assertEqual(1, docker_lint.pull([image], 17, runner))
                lines = [line for line in output.getvalue().splitlines() if line.startswith("::")]
                self.assertEqual(expected, [line[: line.index("::", 2) + 2] for line in lines])
                self.assertTrue(all(image in line for line in lines), lines)
                self.assertFalse(any("connection reset" in line for line in lines), lines)
        runner = FakeRunner(pull_timeout=True)
        with (
            mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(1, docker_lint.pull([image], 17, runner))
        self.assertIn(f"::error::docker pull of {image} timed out", output.getvalue())

    def test_main_routes_pull_to_the_pull_mode_and_refuses_it_beside_linter(self) -> None:
        self.restore_handlers()
        with (
            mock.patch.object(docker_lint, "pull", return_value=0) as pull,
            mock.patch.object(docker_lint, "lint") as lint,
        ):
            self.assertEqual(0, docker_lint.main(["--pull", "a", "--pull", "b", "--timeout", "9"]))
        pull.assert_called_once_with(["a", "b"], 9)
        lint.assert_not_called()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            docker_lint.parse_args(["--pull", "a", "--linter", "markdownlint"])

    def test_pin_mode_prints_every_stage_or_nothing(self) -> None:
        """The docker-lint-pins action appends this output to its step outputs, so a failure writes none."""
        path = self.outside / "Dockerfile"
        image = "r/{stage}:1.0@sha256:" + "a" * 64
        lines = [f"FROM {image.format(stage=s)} AS {s}" for s in ("cspell", "shfmt")]
        path.write_text("# A comment.\n" + "\n".join(lines) + "\n", encoding="utf-8")
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            self.assertEqual(0, docker_lint.print_pins(["shfmt", "cspell"], path))
        expected = f"shfmt={image.format(stage='shfmt')}\ncspell={image.format(stage='cspell')}\n"
        self.assertEqual((expected, ""), (out.getvalue(), err.getvalue()))
        twice = path.read_text(encoding="utf-8") + lines[1] + "\n"
        for label, text, stages, reason in (
            ("a stage missing", None, ["cspell", "markdownlint"], "pins markdownlint on no"),
            ("a stage named twice", twice, ["cspell"], "names the shfmt stage twice"),
        ):
            with self.subTest(label):
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                with (
                    contextlib.redirect_stdout(io.StringIO()) as out,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    self.assertEqual(1, docker_lint.print_pins(stages, path))
                self.assertEqual("", out.getvalue())
                self.assertTrue(err.getvalue().startswith("RESULT failed: "), err.getvalue())
                self.assertIn(reason, err.getvalue())

    def test_pin_mode_reads_the_manifest_beside_the_script(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, docker_lint.print_pins(["shellcheck"]))
        self.assertEqual(
            f"shellcheck={docker_lint.read_pins(MANIFEST)['shellcheck']}\n", out.getvalue()
        )

    def test_main_routes_pin_to_the_pin_mode_and_refuses_it_beside_another_mode(self) -> None:
        self.restore_handlers()
        with (
            mock.patch.object(docker_lint, "print_pins", return_value=0) as print_pins,
            mock.patch.object(docker_lint, "lint") as lint,
            mock.patch.object(docker_lint, "pull") as pull,
        ):
            self.assertEqual(0, docker_lint.main(["--pin", "a", "--pin", "b"]))
        print_pins.assert_called_once_with(["a", "b"])
        lint.assert_not_called()
        pull.assert_not_called()
        for other in (["--pull", "a"], ["--linter", "markdownlint"]):
            with (
                self.subTest(other=other),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                docker_lint.parse_args(["--pin", "a", *other])

    @requires_python_3_12
    @unittest.skipUnless(os.name == "posix", "runs a stand-in docker only a POSIX host can execute")
    def test_pull_mode_runs_under_the_runners_python_3_12(self) -> None:
        """The lint steps run this script under a CI runner's system python3, which is 3.12."""
        tools = self.outside / "bin"
        tools.mkdir()
        stub = tools / "docker"
        stub.write_text('#!/bin/sh\necho "$*" >> "$0.log"\n', encoding="utf-8")
        stub.chmod(0o755)
        result = subprocess.run(
            ["uv", "run", "--no-project", "--no-python-downloads", "--python", "3.12"]
            + ["python", "-I", str(REPO / "scripts/docker_lint.py"), "--pull", "r.io/a:1.0"],
            env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        log = (tools / "docker.log").read_text(encoding="utf-8")
        self.assertEqual("pull --quiet r.io/a:1.0\n", log)

    def test_a_timed_out_pull_is_not_retried(self) -> None:
        self.track("README.md")
        runner = FakeRunner(pull_timeout=True)
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(1, result, output)
        self.assertEqual(1, len(self.pulls(runner)))
        self.assertEqual([], self.sleeps)

    def test_a_missing_manifest_fails_the_run_and_names_the_resync(self) -> None:
        """A carrier's older hub_fetch_run.py fetches this script with no manifest beside it."""
        self.track("README.md")
        runner = FakeRunner()
        with mock.patch.object(docker_lint, "PIN_MANIFEST", "absent/Dockerfile"):
            result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(1, result, output)
        self.assertIn("RESULT failed: the Docker lint pin manifest", output)
        self.assertIn("Resync hub_fetch_run.py from ptr727/ProjectTemplate", output)
        self.assertEqual([], runner.commands)

    def test_a_malformed_pin_is_no_pin_and_a_stage_named_twice_is_refused(self) -> None:
        good = "FROM r/a:1.0@sha256:" + "a" * 64 + " AS {stage}"
        path = self.outside / "Dockerfile"
        for label, text in {
            "a moving tag with no digest": "FROM r/a:latest AS markdownlint",
            "a digest with no tag": "FROM r/a@sha256:" + "a" * 64 + " AS markdownlint",
            "an empty tag": "FROM r/a:@sha256:" + "a" * 64 + " AS markdownlint",
        }.items():
            with self.subTest(label):
                path.write_text(f"# A comment.\n\n{text}\n", encoding="utf-8")
                self.assertEqual({}, docker_lint.read_pins(path))
        path.write_text(
            good.format(stage="cspell") + "\n" + good.format(stage="cspell") + "\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(docker_lint.CommandFailed, "names the cspell stage twice"):
            docker_lint.read_pins(path)

    def test_a_line_that_is_no_from_instruction_is_skipped(self) -> None:
        path = self.outside / "Dockerfile"
        image = "r/a:1.0@sha256:" + "a" * 64
        path.write_text(f"ARG unused=1\nFROM {image} AS cspell\n", encoding="utf-8")
        self.assertEqual({"cspell": image}, docker_lint.read_pins(path))

    def test_a_manifest_missing_a_stage_is_refused(self) -> None:
        pins = docker_lint.read_pins(MANIFEST)
        del pins["shfmt"]
        self.track("README.md")
        runner = FakeRunner()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = docker_lint.lint(self.root, 17, {"markdownlint"}, runner, pins)
        self.assertEqual(1, result)
        self.assertIn("RESULT failed: the pin manifest pins shfmt on no", output.getvalue())
        self.assertEqual([], runner.commands)

    def test_zero_targets_skips_pull_and_execution(self) -> None:
        runner = FakeRunner()
        result, output = self.invoke({"shellcheck"}, runner)
        self.assertEqual(0, result)
        self.assertIn("SKIP shellcheck: zero targets", output)
        self.assertIn("COMPLETE lint: zero applicable linters", output)
        self.assertEqual([], runner.commands)

    def test_timeout_is_distinct_from_container_failure(self) -> None:
        self.track("README.md")
        result, output = self.invoke({"markdownlint"}, FakeRunner(timeout=True))
        self.assertEqual(1, result)
        self.assertIn("TIMEOUT lint markdownlint", output)
        self.assertIn("RESULT failed: timed out after 17s", output)
        self.assertNotIn("FAILED lint markdownlint", output)

    def test_container_failure_reports_exit_code(self) -> None:
        self.track("README.md")
        result, output = self.invoke({"markdownlint"}, FakeRunner(failure=9))
        self.assertEqual(1, result)
        self.assertIn("FAILED lint markdownlint (1 file(s)) (exit 9)", output)
        self.assertIn("RESULT failed: container failure (exit 9)", output)

    def test_process_start_failure_is_not_reported_as_timeout(self) -> None:
        output = io.StringIO()
        with (
            mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("docker")),
            contextlib.redirect_stdout(output),
            self.assertRaisesRegex(docker_lint.CommandFailed, "could not start command"),
        ):
            docker_lint.run_step(
                "missing Docker", ["docker", "pull", "image"], 17, docker_lint.run_command
            )
        self.assertIn("FAILED missing Docker: could not start command:", output.getvalue())
        self.assertNotIn("TIMEOUT", output.getvalue())

    def test_shellcheck_receives_each_tracked_file_as_one_argument(self) -> None:
        self.track("scripts/a shell.sh")
        runner = FakeRunner()
        result, _ = self.invoke({"shellcheck"}, runner)
        self.assertEqual(0, result)
        run = next(command for command, _ in runner.commands if command[:2] == ["docker", "run"])
        self.assertEqual("scripts/a shell.sh", run[-1])

    def test_shellcheck_literal_marker_precedes_option_shaped_filename(self) -> None:
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        command = docker_lint.container_command(
            self.root, linter, "example@sha256:123", ["-release.sh"]
        )
        self.assertEqual(["--", "-release.sh"], command[-2:])

    def test_shfmt_literal_marker_precedes_option_shaped_filename(self) -> None:
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shfmt")
        command = docker_lint.container_command(
            self.root, linter, "example@sha256:123", ["-release.sh"]
        )
        self.assertEqual(["-d", "--", "-release.sh"], command[-3:])

    @unittest.skipUnless(shutil.which("pwsh"), "the analyzer command runs under pwsh")
    def test_powershell_command_fails_by_name_on_a_file_it_cannot_read(self) -> None:
        """A name the analyzer cannot read fails the run by name, and every other name is still analyzed.

        PowerShell reads a backslash as a separator on Linux, so that name is the unreadable one there.
        A stand-in resolves each path as PowerShell does, wildcards included.
        """
        stand_ins = (
            "function Import-Module { }; "
            "function Invoke-ScriptAnalyzer { [CmdletBinding()] "
            "param([string]$Path, [string]$Settings) $item = Get-Item -Path $Path; "
            "[IO.File]::AppendAllText($env:ANALYZED, $item.Name + [char]0) }; "
        )
        analyzed = self.outside / "analyzed"
        readable = ["B[1]r.ps1", "it's.ps1", "ok.ps1"]
        for name in readable:
            (self.root / name).write_text("", encoding="utf-8")

        def analyze(files: list[str]) -> tuple[int, str, list[str]]:
            analyzed.write_text("", encoding="utf-8")
            result = subprocess.run(
                [
                    str(shutil.which("pwsh")),
                    "-NoProfile",
                    "-Command",
                    stand_ins + docker_lint.powershell_command(files),
                ],
                cwd=self.root,
                env={**os.environ, "ANALYZED": str(analyzed)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=120,
            )
            names = analyzed.read_text(encoding="utf-8").split("\0")[:-1]
            return result.returncode, result.stdout + result.stderr, names

        code, output, names = analyze(readable)
        self.assertEqual(0, code, output)
        self.assertEqual(readable, names)
        if os.name == "posix":
            unread = "Back\\slash.ps1"
            (self.root / unread).write_text("", encoding="utf-8")
            code, output, names = analyze([readable[0], unread, *readable[1:]])
            self.assertEqual(1, code, output)
            self.assertEqual(readable, names)
            self.assertIn(f"PSScriptAnalyzer could not analyze {unread}: ", output)

    def test_shellcheck_and_shfmt_pick_up_an_extensionless_shebang_script(self) -> None:
        self.track("ops/vps-backup-pull", "#!/usr/bin/env bash\nset -Eeuo pipefail\necho hi\n")
        for name in ("shellcheck", "shfmt"):
            linter = next(linter for linter in docker_lint.LINTERS if linter.name == name)
            self.assertEqual(["ops/vps-backup-pull"], docker_lint.tracked_files(self.root, linter))

    def test_extensionless_non_shell_file_is_not_picked_up(self) -> None:
        self.track("ops/README", "not a script\n")
        self.track("ops/run-me", "#!/usr/bin/env python3\nprint('hi')\n")
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual([], docker_lint.tracked_files(self.root, linter))

    def test_extensionless_shebang_script_merges_with_glob_matched_scripts(self) -> None:
        self.track("regular.sh", "#!/usr/bin/env bash\necho hi\n")
        self.track("ops/vps-backup-pull", "#!/bin/sh\necho hi\n")
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual(
            ["ops/vps-backup-pull", "regular.sh"],
            docker_lint.tracked_files(self.root, linter),
        )

    @requires_symlink
    def test_extensionless_symlink_is_never_followed(self) -> None:
        secret = self.outside / "secret"
        secret.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        self.track_symlink("ops/evil-symlink", secret)
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        with mock.patch.object(Path, "open", side_effect=AssertionError("symlink target opened")):
            self.assertEqual([], docker_lint.tracked_files(self.root, linter))

    @requires_symlink
    def test_has_shell_shebang_reports_false_for_a_symlink_without_reading_it(self) -> None:
        secret = self.outside / "secret"
        secret.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        self.track_symlink("ops/evil-symlink", secret)
        with mock.patch.object(Path, "open", side_effect=AssertionError("symlink target opened")):
            self.assertFalse(docker_lint.has_shell_shebang(self.root, "ops/evil-symlink"))

    def test_has_shell_shebang_raises_rather_than_swallowing_a_read_failure(self) -> None:
        self.track("ops/unreadable")
        with (
            mock.patch.object(Path, "open", side_effect=PermissionError("denied")),
            self.assertRaisesRegex(docker_lint.CommandFailed, "could not read"),
        ):
            docker_lint.has_shell_shebang(self.root, "ops/unreadable")

    def test_extensionless_untracked_shebang_script_is_not_picked_up(self) -> None:
        path = self.root / "ops" / "vps-backup-pull"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual([], docker_lint.tracked_files(self.root, linter))

    def test_node_modules_is_not_a_target_at_any_depth(self) -> None:
        for name in ("node_modules/pkg/README.md", "web/node_modules/pkg/README.md"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Third party\n", encoding="utf-8")
        self.track("README.md", "# Ours\n")
        markdownlint = next(
            linter for linter in docker_lint.LINTERS if linter.name == "markdownlint"
        )
        self.assertEqual(["README.md"], docker_lint.tracked_files(self.root, markdownlint))

    def test_pattern_free_linter_still_gets_targets_without_node_modules(self) -> None:
        self.track("README.md")
        path = self.root / "node_modules" / "pkg" / "index.js"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("module.exports = 1;\n", encoding="utf-8")
        editorconfig = next(
            linter for linter in docker_lint.LINTERS if linter.name == "editorconfig-checker"
        )
        self.assertEqual(["README.md"], docker_lint.tracked_files(self.root, editorconfig))

    def test_node_modules_shell_script_is_not_a_shellcheck_target(self) -> None:
        path = self.root / "node_modules" / "pkg" / "bin" / "run.sh"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        shellcheck = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual([], docker_lint.tracked_files(self.root, shellcheck))

    def test_shell_shebang_interpreter_rejects_bash_as_a_plain_argument(self) -> None:
        cases = {
            "#!/bin/bash": "bash",
            "#!/bin/sh": "sh",
            "#!/usr/bin/env bash": "bash",
            "#!/usr/bin/env\tbash": "bash",
            "#!/usr/bin/env -S bash -e": "bash",
            "#!/usr/bin/python bash": None,
            "#!/usr/bin/env python sh": None,
            "#!/usr/bin/env -S python -m sh": None,
            "#!/usr/bin/env": None,
            "not a shebang": None,
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(expected, docker_lint.shell_shebang_interpreter(line))

    def test_extensionless_script_naming_bash_only_as_an_argument_is_excluded(self) -> None:
        self.track("ops/run-me", "#!/usr/bin/python bash\nprint('hi')\n")
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual([], docker_lint.tracked_files(self.root, linter))

    def test_extensionless_shebang_script_with_no_trailing_newline_is_picked_up(self) -> None:
        self.track("ops/vps-backup-pull", "#!/usr/bin/env bash")
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual(["ops/vps-backup-pull"], docker_lint.tracked_files(self.root, linter))

    def test_shell_shebang_interpreter_walks_past_env_grammar(self) -> None:
        cases = {
            "#!/usr/bin/env FOO=1 bash": "bash",
            "#!/usr/bin/env -u bash python": None,
            "#!/usr/bin/env -i FOO=1 bash": "bash",
            "#!/usr/bin/env --unset=FOO bash": "bash",
            "#!/usr/bin/env -C /tmp bash": "bash",
            "#!/usr/bin/env FOO=1 BAR=2 sh": "sh",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(expected, docker_lint.shell_shebang_interpreter(line))

    def test_cspell_literal_marker_precedes_option_shaped_filename(self) -> None:
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "cspell")
        command = docker_lint.container_command(
            self.root, linter, "example@sha256:123", ["-release.md"]
        )
        self.assertEqual(["--", "-release.md"], command[-2:])

    def test_invalid_git_root_reports_failed_result(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = docker_lint.lint(root, 17, {"markdownlint"}, FakeRunner())
        self.assertEqual(1, result)
        self.assertIn("RESULT failed: target discovery failed:", output.getvalue())

    def test_mount_quotes_commas_and_embedded_quotes(self) -> None:
        root = Path('/tmp/docker-lint,"root')
        self.assertEqual(
            f'type=bind,"src={root.parent}{os.sep}docker-lint,""root",dst=/workdir,readonly',
            docker_lint.docker_mount(root, "/workdir"),
        )

    def test_git_ignored_files_never_reach_the_mounted_tree(self) -> None:
        self.track(".gitignore", "secrets.yaml\n.artifacts/\n")
        self.track("README.md")
        self.track("docs/guide.md")
        (self.root / "secrets.yaml").write_text("password: example\n", encoding="utf-8")
        (self.root / ".artifacts" / "bin").mkdir(parents=True)
        (self.root / ".artifacts" / "bin" / "Example.pdb").write_bytes(b"\r\n")
        (self.root / "notes.md").write_text("untracked, unignored\n", encoding="utf-8")
        runner = FakeRunner()
        result, output = self.invoke({"editorconfig-checker", "markdownlint"}, runner)
        self.assertEqual(0, result)
        self.assertIn("SNAPSHOT 4 tracked or unignored path(s) staged to mount", output)
        self.assertEqual(2, len(runner.mounted))
        for mounted in runner.mounted:
            self.assertEqual(
                {".git", ".gitignore", "README.md", "docs", "docs/guide.md", "notes.md"},
                set(mounted),
            )
        git_dir = (self.root / ".git").resolve()
        self.assertTrue(all(source.parent.resolve() == git_dir for source in runner.sources))
        self.assertFalse(any(source.exists() for source in runner.sources))

    @requires_symlink
    def test_snapshot_copies_a_symlink_without_following_it(self) -> None:
        outside = self.outside / "outside.md"
        outside.write_text("outside the checkout\n", encoding="utf-8")
        self.track("README.md")
        self.track_symlink("linked.md", outside)
        runner = FakeRunner()
        result, _ = self.invoke({"markdownlint"}, runner)
        self.assertEqual(0, result)
        self.assertEqual({".git": False, "README.md": False, "linked.md": True}, runner.mounted[0])

    def test_snapshot_skips_a_tracked_file_deleted_from_disk(self) -> None:
        self.track("README.md")
        self.track("gone.md")
        (self.root / "gone.md").unlink()
        runner = FakeRunner()
        result, _ = self.invoke({"editorconfig-checker"}, runner)
        self.assertEqual(0, result)
        self.assertEqual({".git": False, "README.md": False}, runner.mounted[0])

    def test_a_tracked_file_deleted_from_disk_is_not_a_lint_target(self) -> None:
        self.track("README.md")
        self.track("gone.md")
        (self.root / "gone.md").unlink()
        markdownlint = next(
            linter for linter in docker_lint.LINTERS if linter.name == "markdownlint"
        )
        self.assertEqual(["README.md"], docker_lint.tracked_files(self.root, markdownlint))

    def test_a_deleted_extensionless_script_does_not_fail_discovery(self) -> None:
        self.track("run", "#!/bin/bash\necho run\n")
        self.track("gone", "#!/bin/sh\necho gone\n")
        (self.root / "gone").unlink()
        shellcheck = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual(["run"], docker_lint.tracked_files(self.root, shellcheck))

    def add_submodule(self, path: str) -> None:
        """Add a populated submodule at `path`, holding Markdown and an extensionless script."""
        library = self.outside / "library"
        library.mkdir()
        git = ("git", "-C", str(library))
        subprocess.run([*git, "init", "-q"], check=True)
        (library / "README.md").write_text("# Library\n", encoding="utf-8")
        (library / "run-me").write_text("#!/bin/sh\necho library\n", encoding="utf-8")
        subprocess.run([*git, "add", "--", "README.md", "run-me"], check=True)
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        unsigned = ("-c", "commit.gpgsign=false")
        subprocess.run([*git, *identity, *unsigned, "commit", "-q", "-m", "library"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "protocol.file.allow=always"]
            + ["submodule", "add", "-q", str(library), path],
            check=True,
        )
        (self.root / path / "untracked.md").write_text("# Untracked\n", encoding="utf-8")

    def test_a_submodule_s_files_are_never_lint_targets(self) -> None:
        """Its one tracked entry is a directory, which an earlier discovery opened and failed on."""
        self.track("README.md")
        self.add_submodule("lib/library")
        for linter in docker_lint.LINTERS:
            with self.subTest(linter=linter.name):
                files = docker_lint.tracked_files(self.root, linter)
                self.assertFalse([file for file in files if file.startswith("lib/library/")])
        markdownlint = next(
            linter for linter in docker_lint.LINTERS if linter.name == "markdownlint"
        )
        self.assertEqual(["README.md"], docker_lint.tracked_files(self.root, markdownlint))
        shellcheck = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        self.assertEqual([], docker_lint.tracked_files(self.root, shellcheck))

    def test_a_submodule_s_files_never_reach_the_snapshot(self) -> None:
        self.track("README.md")
        self.add_submodule("lib/library")
        runner = FakeRunner()
        result, _ = self.invoke({"editorconfig-checker", "markdownlint", "shellcheck"}, runner)
        self.assertEqual(0, result)
        self.assertEqual(
            {
                ".git": False,
                ".gitmodules": False,
                "README.md": False,
                "lib": False,
                "lib/library": False,
            },
            runner.mounted[0],
        )

    def interrupted(
        self, signum: int, dead_stderr: bool = False
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        """Run the real entry point with a container that hangs, then signal it mid-run.

        With `dead_stderr`, the reader of its stderr closes just before the signal, as a Ctrl-C
        ends `tee` too. The interrupt line then meets a dead pipe, so the returned stderr is empty.
        """
        self.track("README.md")
        driver = (
            "import signal, subprocess, sys, time\n"
            f"sys.path.insert(0, {str(Path(docker_lint.__file__).parent)!r})\n"
            "import docker_lint\n"
            "def hang(command, timeout, *, capture_output=False):\n"
            "    if command[:2] == ['docker', 'run']:\n"
            "        print(next(a for a in command if a.startswith('type=bind')), flush=True)\n"
            "        time.sleep(30)\n"
            "    return subprocess.CompletedProcess(command, 0, '', '')\n"
            "real = docker_lint.lint\n"
            "docker_lint.lint = lambda root, timeout, selected: real(root, timeout, selected, hang)\n"
            f"sys.argv = ['docker_lint.py', '--root', {str(self.root)!r}, '--linter', 'markdownlint']\n"
            "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
            "status = docker_lint.run()\n"
            "if isinstance(status, signal.Signals):\n"
            "    docker_lint.reraise(status)\n"
            "sys.exit(status)\n"
        )
        reader, writer = os.pipe() if dead_stderr else (-1, subprocess.PIPE)
        try:
            process = subprocess.Popen(
                [sys.executable, "-c", driver],
                stdout=subprocess.PIPE,
                stderr=writer,
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
        finally:
            if dead_stderr:
                os.close(writer)
        try:
            assert process.stdout is not None
            mount = ""
            while not mount.startswith("type=bind"):
                line = process.stdout.readline()
                self.assertTrue(line, "the run ended before its container started")
                mount = line.strip()
            source = MOUNT_SOURCE.search(mount)
            assert source is not None
            snapshot = Path(source.group(1))
            self.assertTrue(snapshot.is_dir())
            if dead_stderr:
                os.close(reader)
                reader = -1
            process.send_signal(signum)
            out, err = process.communicate(timeout=20)
        finally:
            if reader != -1:
                os.close(reader)
            if process.poll() is None:
                process.kill()
                process.wait()
        completed = subprocess.CompletedProcess(process.args, process.returncode, out, err or "")
        return completed, snapshot

    @unittest.skipIf(
        sys.platform == "win32", "Windows cannot deliver SIGINT or SIGTERM to a script"
    )
    def test_a_signal_mid_run_removes_the_snapshot_and_dies_by_that_signal(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                result, snapshot = self.interrupted(signum)
                self.assertEqual(-signum, result.returncode, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(
                    [f"docker_lint.py: interrupted by {signum.name}."],
                    result.stderr.strip().splitlines(),
                )
                self.assertFalse(snapshot.exists())
                parent = docker_lint.snapshot_parent(self.root)
                self.assertEqual([], sorted(parent.glob(f"{docker_lint.SNAPSHOT_PREFIX}*")))

    @unittest.skipIf(
        sys.platform == "win32", "Windows cannot deliver SIGINT or SIGTERM to a script"
    )
    def test_a_dead_stderr_pipe_still_removes_the_snapshot_and_dies_by_the_signal(self) -> None:
        """`script 2>&1 | tee` ends `tee` with the script, so the interrupt line meets a dead pipe.

        The write was once unsuppressed, so it raised before the signal was re-sent.
        The script then exited 120 rather than dying by the signal.
        """
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                result, snapshot = self.interrupted(signum, dead_stderr=True)
                self.assertEqual(-signum, result.returncode)
                self.assertFalse(snapshot.exists())

    def test_a_later_signal_is_passed_over(self) -> None:
        received: list[int] = []
        with mock.patch.object(docker_lint, "received", received):
            with self.assertRaises(KeyboardInterrupt):
                docker_lint.on_signal(signal.SIGINT, None)
            docker_lint.on_signal(signal.SIGTERM, None)
        self.assertEqual([signal.SIGINT], received)

    def restore_handlers(self) -> None:
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signum = getattr(signal, name)
                self.addCleanup(signal.signal, signum, signal.getsignal(signum))

    def test_run_registers_one_handler_for_every_signal(self) -> None:
        """Closing a VS Code task's terminal sends SIGHUP, which would otherwise kill at once."""
        self.restore_handlers()
        signal.signal(signal.SIGINT, signal.default_int_handler)
        with mock.patch.object(docker_lint, "lint", return_value=0) as lint:
            self.assertEqual(0, docker_lint.run(["--root", str(self.root)]))
        lint.assert_called_once()
        self.assertIs(docker_lint.on_signal, signal.getsignal(signal.SIGTERM))
        self.assertIs(docker_lint.on_signal, signal.getsignal(signal.SIGINT))
        if hasattr(signal, "SIGHUP"):
            self.assertIs(docker_lint.on_signal, signal.getsignal(signal.SIGHUP))

    def test_a_sigint_inherited_as_ignored_stays_ignored(self) -> None:
        self.restore_handlers()
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        with mock.patch.object(docker_lint, "lint", return_value=0):
            self.assertEqual(0, docker_lint.run(["--root", str(self.root)]))
        self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGINT))

    def ended_run(self, body: str = "4242\n") -> tuple[Path, Path]:
        """A snapshot and owner file as a killed run leaves them, the lock gone with the process."""
        parent = docker_lint.snapshot_parent(self.root)
        snapshot = parent / f"{docker_lint.SNAPSHOT_PREFIX}ended"
        (snapshot / "docs").mkdir(parents=True)
        (snapshot / "docs" / "README.md").write_text("content\n", encoding="utf-8")
        owner = snapshot.with_name(snapshot.name + docker_lint.OWNER_SUFFIX)
        owner.write_text(body, encoding="utf-8")
        return snapshot, owner

    def test_a_snapshot_an_ended_run_left_is_removed_by_the_next_run(self) -> None:
        self.track("README.md")
        snapshot, owner = self.ended_run()
        result, output = self.invoke({"markdownlint"}, FakeRunner())
        self.assertEqual(0, result, output)
        self.assertIn("SWEPT 1 snapshot(s)", output)
        self.assertFalse(snapshot.exists())
        self.assertFalse(owner.exists())

    def test_a_run_with_zero_targets_still_removes_an_ended_run_s_snapshot(self) -> None:
        snapshot, owner = self.ended_run()
        result, output = self.invoke({"markdownlint"}, FakeRunner())
        self.assertEqual(0, result, output)
        self.assertIn("SWEPT 1 snapshot(s)", output)
        self.assertFalse(snapshot.exists())
        self.assertFalse(owner.exists())

    def test_a_run_whose_pull_fails_still_removes_an_ended_run_s_snapshot(self) -> None:
        self.track("README.md")
        snapshot, owner = self.ended_run()

        runner = FakeRunner(failure=1, fail_on=("docker", "pull"))
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(1, result, output)
        self.assertIn("SWEPT 1 snapshot(s)", output)
        self.assertFalse(snapshot.exists())
        self.assertFalse(owner.exists())

    def test_a_snapshot_whose_run_holds_its_lock_is_kept(self) -> None:
        self.track("README.md")
        snapshot, owner = self.ended_run()
        with owner.open("r+", encoding="utf-8") as live:
            self.assertTrue(docker_lint.lock_owner(live, wait=False))
            try:
                result, output = self.invoke({"markdownlint"}, FakeRunner())
            finally:
                docker_lint.unlock_owner(live)
        self.assertEqual(0, result, output)
        self.assertNotIn("SWEPT", output)
        self.assertTrue((snapshot / "docs" / "README.md").exists())

    def test_a_killed_run_is_kept_while_alive_and_removed_once_gone(self) -> None:
        """The lock, not the process id, is what proves a run is gone, since an id can be reused."""
        parent = docker_lint.snapshot_parent(self.root)
        holder = (
            "import sys\n"
            f"sys.path.insert(0, {str(Path(docker_lint.__file__).parent)!r})\n"
            "import docker_lint\n"
            f"with docker_lint.owned_snapshot(docker_lint.Path({str(parent)!r})) as s:\n"
            "    print(s, flush=True)\n"
            "    sys.stdin.readline()\n"
        )
        run = subprocess.Popen(
            [sys.executable, "-c", holder],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.addCleanup(run.wait, 30)
        self.addCleanup(run.kill)
        assert run.stdout is not None
        snapshot = Path(run.stdout.readline().strip())
        self.assertTrue(snapshot.is_dir())
        self.assertEqual(0, docker_lint.remove_stale_snapshots(parent))
        self.assertTrue(snapshot.is_dir())
        run.kill()
        run.wait(30)
        self.assertEqual(1, docker_lint.remove_stale_snapshots(parent))
        self.assertFalse(snapshot.exists())

    def test_an_owner_file_its_run_has_not_written_yet_is_kept(self) -> None:
        self.track("README.md")
        snapshot, owner = self.ended_run(body="")
        self.invoke({"markdownlint"}, FakeRunner())
        self.assertTrue(snapshot.exists())
        self.assertTrue(owner.exists())

    def test_a_snapshot_with_no_owner_file_is_never_touched(self) -> None:
        self.track("README.md")
        snapshot, owner = self.ended_run()
        owner.unlink()
        self.invoke({"markdownlint"}, FakeRunner())
        self.assertTrue(snapshot.exists())

    def test_a_run_leaves_no_snapshot_or_owner_file_behind(self) -> None:
        self.track("README.md")
        self.invoke({"markdownlint"}, FakeRunner())
        parent = docker_lint.snapshot_parent(self.root)
        self.assertEqual([], sorted(parent.glob(f"{docker_lint.SNAPSHOT_PREFIX}*")))

    def test_snapshot_of_a_read_only_root_still_stages_and_takes_its_mode(self) -> None:
        self.track("README.md")
        self.root.chmod(0o555)
        self.addCleanup(self.root.chmod, 0o755)
        runner = FakeRunner()
        result, output = self.invoke({"markdownlint"}, runner)
        self.assertEqual(0, result, output)
        self.assertEqual({".git": False, "README.md": False}, runner.mounted[0])
        self.assertEqual(0o555, runner.modes[0])

    def test_markdown_literal_marker_precedes_negated_filename(self) -> None:
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "markdownlint")
        command = docker_lint.container_command(
            self.root, linter, "example@sha256:123", ["!release.md"]
        )
        self.assertEqual(["--", "!release.md"], command[-2:])

    def test_long_file_lists_are_split_into_multiple_commands(self) -> None:
        linter = next(linter for linter in docker_lint.LINTERS if linter.name == "shellcheck")
        files = [f"scripts/{index}-{'x' * 200}.sh" for index in range(400)]
        batches = docker_lint.file_batches(linter, files)
        self.assertGreater(len(batches), 1)
        self.assertEqual(files, [file for batch in batches for file in batch])
        self.assertTrue(
            all(
                sum(len(file.encode()) + 4 for file in batch) <= docker_lint.MAX_FILE_ARGUMENT_BYTES
                for batch in batches
            )
        )

        runner = FakeRunner()
        with mock.patch.object(docker_lint, "tracked_files", return_value=files):
            result, output = self.invoke({"shellcheck"}, runner)
        self.assertEqual(0, result)
        runs = [command for command, _ in runner.commands if command[:2] == ["docker", "run"]]
        self.assertEqual(len(batches), len(runs))
        self.assertIn(f"batch 1/{len(batches)}", output)

    def test_timed_out_container_is_removed_with_a_shorter_bound(self) -> None:
        command = ["docker", "run", "--name", "bounded-lint", "image"]
        timed_out = subprocess.TimeoutExpired(command, 90)
        cleanup: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(["docker", "rm"], 0)
        with (
            mock.patch.object(subprocess, "run", side_effect=[timed_out, cleanup]) as run,
            self.assertRaisesRegex(docker_lint.CommandFailed, "timed out after 90s"),
        ):
            docker_lint.run_command(command, 90)
        self.assertEqual(90, run.call_args_list[0].kwargs["timeout"])
        self.assertEqual(["docker", "rm", "--force", "bounded-lint"], run.call_args_list[1].args[0])
        self.assertEqual(30, run.call_args_list[1].kwargs["timeout"])

    def test_an_interrupted_container_is_removed_and_the_interrupt_unwinds(self) -> None:
        """A signal that reached this process alone kills the client and leaves its container."""
        command = ["docker", "run", "--name", "bounded-lint", "image"]
        cleanup: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(["docker", "rm"], 0)
        with (
            mock.patch.object(subprocess, "run", side_effect=[KeyboardInterrupt, cleanup]) as run,
            self.assertRaises(KeyboardInterrupt),
        ):
            docker_lint.run_command(command, 90)
        self.assertEqual(["docker", "rm", "--force", "bounded-lint"], run.call_args_list[1].args[0])
        self.assertEqual(30, run.call_args_list[1].kwargs["timeout"])

    def test_a_failed_removal_still_lets_the_interrupt_unwind(self) -> None:
        command = ["docker", "run", "--name", "bounded-lint", "image"]
        with (
            mock.patch.object(subprocess, "run", side_effect=[KeyboardInterrupt, OSError("gone")]),
            self.assertRaises(KeyboardInterrupt),
        ):
            docker_lint.run_command(command, 90)

    def test_a_failed_interrupt_cleanup_is_reported_beside_the_interrupt(self) -> None:
        command = ["docker", "run", "--name", "bounded-lint", "image"]
        failed: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(["docker", "rm"], 1)
        stderr = io.StringIO()
        with (
            mock.patch.object(subprocess, "run", side_effect=[KeyboardInterrupt, failed]),
            mock.patch.object(sys, "stderr", stderr),
            self.assertRaises(KeyboardInterrupt),
        ):
            docker_lint.run_command(command, 90)
        self.assertIn("cleanup failed for bounded-lint (exit 1)", stderr.getvalue())

    def test_cleanup_start_failure_remains_a_timeout_result(self) -> None:
        command = ["docker", "run", "--name", "bounded-lint", "image"]
        timed_out = subprocess.TimeoutExpired(command, 90)
        with (
            mock.patch.object(subprocess, "run", side_effect=[timed_out, OSError("no docker")]),
            self.assertRaisesRegex(
                docker_lint.CommandTimedOut, "cleanup could not start for bounded-lint"
            ),
        ):
            docker_lint.run_command(command, 90)


class InterruptExitTests(InterruptExitCases, unittest.TestCase):
    """The interrupt line's writes and the exit after them, driven in this process."""

    def setUp(self) -> None:
        """Put back this suite's own handlers, since `run` installs its handler for each signal."""
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signum = getattr(signal, name)
                self.addCleanup(signal.signal, signum, signal.getsignal(signum))
        docker_lint.received.clear()
        self.addCleanup(docker_lint.received.clear)
        self.module = docker_lint

    def windows(self, on: bool) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(sys, "platform", "win32" if on else "linux")


class StandaloneTests(unittest.TestCase):
    """The Lint tasks fetch the wrapper with only its pin manifest beside it, and no other hub file."""

    def setUp(self) -> None:
        self.enterContext(git_env.git_location_cleared())
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.outside = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_the_wrapper_imports_only_the_standard_library(self) -> None:
        tree = ast.parse((REPO / "scripts" / "docker_lint.py").read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add("." if node.level else (node.module or "").split(".")[0])
        self.assertEqual(sorted(imported - sys.stdlib_module_names - {"__future__"}), [])

    def run_fetched(self, with_manifest: bool) -> subprocess.CompletedProcess[str]:
        """Run the wrapper from the tree hub_fetch_run.py writes, with the manifest beside it or not."""
        tree = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = tree / "scripts" / "docker_lint.py"
        script.parent.mkdir()
        script.write_bytes((REPO / "scripts" / "docker_lint.py").read_bytes())
        if with_manifest:
            manifest = tree / docker_lint.PIN_MANIFEST
            manifest.parent.mkdir(parents=True)
            manifest.write_bytes(MANIFEST.read_bytes())
        return subprocess.run(
            [sys.executable, str(script), "--root", str(self.root), "--linter", "shellcheck"],
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    def test_a_fetched_copy_reads_the_manifest_fetched_beside_it(self) -> None:
        """Zero targets means no Docker call, so this runs on a host with no Docker."""
        result = self.run_fetched(with_manifest=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("COMPLETE lint: zero applicable linters", result.stdout)

    def test_a_fetched_copy_with_no_manifest_exits_non_zero_naming_the_resync(self) -> None:
        result = self.run_fetched(with_manifest=False)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("Resync hub_fetch_run.py from ptr727/ProjectTemplate", result.stdout)

    def test_its_git_location_list_is_the_hub_s(self) -> None:
        self.assertEqual(sorted(docker_lint.GIT_LOCATION_VARS), sorted(git_env.GIT_LOCATION_VARS))

    def test_an_inherited_git_dir_does_not_move_the_snapshot(self) -> None:
        """A git hook's GIT_DIR names the hook's repository, never the root this run lints."""
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            parent = docker_lint.snapshot_parent(self.root)
        self.assertEqual((self.root / ".git").resolve(), parent.resolve())

    def test_an_inherited_git_dir_does_not_move_the_targets(self) -> None:
        """The snapshot's file list comes from the root too, never from a hook's repository."""
        (self.root / "here.md").write_text("content\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "--", "here.md"], check=True)
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        (other / "there.md").write_text("content\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(other), "add", "--", "there.md"], check=True)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            self.assertEqual(["here.md"], docker_lint.ls_files(self.root, include_untracked=False))

    def test_its_rmtree_handler_is_local_review_s(self) -> None:
        """Copied rather than imported, so the two bodies are held equal here instead."""

        def body(name: str) -> str:
            source = (REPO / "scripts" / f"{name}.py").read_text(encoding="utf-8")
            for node in ast.parse(source).body:
                if isinstance(node, ast.FunctionDef) and node.name == "unlink_read_only":
                    return ast.dump(ast.Module(body=node.body[1:], type_ignores=[]))
            raise AssertionError(f"{name}.py has no unlink_read_only")

        self.assertEqual(body("local_review"), body("docker_lint"))

    def test_a_root_outside_any_repository_is_a_snapshot_failure(self) -> None:
        ceiling = {"GIT_CEILING_DIRECTORIES": str(self.outside.parent)}
        with (
            mock.patch.dict(os.environ, ceiling),
            self.assertRaisesRegex(docker_lint.CommandFailed, "snapshot failed: git rev-parse"),
        ):
            docker_lint.snapshot_parent(self.outside)


if __name__ == "__main__":
    unittest.main()
