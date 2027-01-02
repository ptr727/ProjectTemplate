#!/usr/bin/env python3
"""Consume the built wheel and sdist once per declared Python line, before anything publishes.

The unit tests reach the library through the source tree and never through the built artifact.
So a defect that exists only in the packaged form passes every other gate.
A module left out of a wheel is one such defect, since the tests still import it from `src/`.

Each declared line and each artifact gets a fresh environment outside the repository.
The artifact is installed into it, then the project's locked dependency groups, without the project itself.
The checks that follow are that the installed version is the build's version, and that every top-level package imports from site-packages.
The caller's tests then run against the installed copy, from a directory that is not the project, so the source tree is not on `sys.path`.

Every check runs and reports, then the exit status says whether any failed.
Nothing is uploaded.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType, ModuleType

COMMAND_TIMEOUT_SECONDS = 900
STOP_SECONDS = 10
# The pytest rootdir is the project, so its own pythonpath setting would put the source tree back on sys.path.
# The cache goes to the work folder rather than off, so a caller's addopts naming a cache option still parses.
PYTEST_ARGUMENTS = ("--import-mode=importlib", "-o", "pythonpath=")
# Pytest's exit code for a run that collected nothing.
PYTEST_NO_TESTS = 5
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MODULE_SUFFIXES = (".py", ".pyc", ".so", ".pyd")

# Run inside the environment under test, with `-I` so neither the current directory nor PYTHONPATH reaches it.
FILES_PROBE = """import importlib.metadata as md, json, sys
dist = md.distribution(sys.argv[1])
print("VERSION\\t" + dist.version)
print("FILES\\t" + json.dumps([str(f) for f in (dist.files or [])]))
"""
IMPORT_PROBE = """import importlib, os, sys, sysconfig


def emit(text):
    # The import can leave a partial line on stdout, so each row starts on a line of its own.
    print("\\n" + text)


roots = {os.path.realpath(sysconfig.get_paths()[key]) for key in ("purelib", "platlib")}
emit("ROOTS\\t" + "\\t".join(sorted(roots)))
for name in sys.argv[1:]:
    try:
        module = importlib.import_module(name)
    except Exception as error:
        text = str(error).splitlines()
        emit(f"IMPORTFAIL\\t{name}\\t{type(error).__name__}: {text[0] if text else ''}")
        continue
    location = getattr(module, "__file__", None)
    if location is None:
        paths = list(getattr(module, "__path__", []))
        location = paths[0] if paths else ""
    emit(f"IMPORT\\t{name}\\t{os.path.realpath(location) if location else ''}")
"""


def escape_command(value: str) -> str:
    """Encode a value for a workflow command, percent first so the later escapes are not re-encoded."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def neutralize(text: str) -> str:
    """Break a workflow command that leads a line, indented or not, since the runner trims leading whitespace before it parses one."""
    return re.sub(r"(?m)^([ \t]*)::", r"\1: :", text)


def parse_versions(raw: str) -> list[str]:
    """The declared Python lines, from a JSON array of non-empty strings, or a SystemExit naming why not."""
    try:
        value: object = json.loads(raw)
    except ValueError as error:
        raise SystemExit(f"python-versions is not JSON: {error}") from error
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v.strip() for v in value)
    ):
        raise SystemExit("python-versions must be a non-empty JSON array of non-empty strings.")
    seen: list[str] = []
    for entry in value:
        line = entry.strip()
        if line not in seen:
            seen.append(line)
    return seen


def top_level_names(files: Sequence[str]) -> list[str]:
    """The importable top-level names an installed distribution's file list provides, in order.

    A directory counts only where a module file sits somewhere below it. A data directory, such as
    a force-included `docs/`, provides no module. Probing its name would import whatever else holds
    that name first, such as a standard library package, and fail the location row.
    """
    names: list[str] = []
    modules: set[str] = set()
    for entry in files:
        parts = [p for p in entry.replace("\\", "/").split("/") if p]
        if not parts or parts[0] == ".." or "__pycache__" in parts:
            continue
        head = parts[0]
        if head.endswith((".dist-info", ".data", ".pth")):
            continue
        # A single-file module or an extension module carries its suffix after the first dot.
        if len(parts) == 1:
            # A data file at the wheel root, such as a force-included LICENSE, is not importable.
            if not head.endswith(MODULE_SUFFIXES):
                continue
            name = head.split(".", 1)[0]
        else:
            name = head
        if not IDENTIFIER.fullmatch(name):
            continue
        if name not in names:
            names.append(name)
        if parts[-1].endswith(MODULE_SUFFIXES):
            modules.add(name)
    return [name for name in names if name in modules]


def is_under(path: str, roots: Sequence[str]) -> bool:
    """Whether a resolved path sits inside one of the resolved site-packages roots."""
    target = Path(path)
    return any(target.is_relative_to(Path(root)) for root in roots if root)


def project_name(pyproject: Path) -> str:
    """The distribution name the project declares."""
    with pyproject.open("rb") as handle:
        name: object = tomllib.load(handle).get("project", {}).get("name")
    if not isinstance(name, str) or not name:
        raise SystemExit(f"{pyproject} declares no [project] name.")
    return name


def find_artifacts(dist: Path) -> dict[str, Path]:
    """The one wheel and the one sdist the build wrote, or a SystemExit naming what is missing."""
    found = {"wheel": sorted(dist.glob("*.whl")), "sdist": sorted(dist.glob("*.tar.gz"))}
    for kind, paths in found.items():
        if len(paths) != 1:
            raise SystemExit(f"Expected exactly one {kind} in {dist}, found {len(paths)}.")
    return {kind: paths[0] for kind, paths in found.items()}


def probe_rows(output: str) -> dict[str, list[list[str]]]:
    """The tab-separated rows a probe printed, keyed by their first column."""
    rows: dict[str, list[list[str]]] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) > 1:
            rows.setdefault(parts[0], []).append(parts[1:])
    return rows


@dataclass
class Result:
    target: str
    check: str
    ok: bool
    detail: str
    skipped: bool = False


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)

    def add(self, target: str, check: str, ok: bool, detail: str, skipped: bool = False) -> bool:
        self.results.append(Result(target, check, ok, detail, skipped))
        # A detail can carry command output, so a line break must not start a line of its own and forge a command.
        print(
            f"{'SKIP' if skipped else 'PASS' if ok else 'FAIL'} [{target}] {check}: {escape_command(detail)}"
        )
        if not ok:
            print(f"::error::{escape_command(f'package-consume [{target}] {check}: {detail}')}")
        return ok

    def table(self) -> str:
        def cell(value: str) -> str:
            return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")

        rows = ["| Target | Check | Result | Detail |", "| --- | --- | --- | --- |"]
        rows += [
            f"| {cell(r.target)} | {cell(r.check)} | {'skip' if r.skipped else 'pass' if r.ok else 'fail'} | {cell(r.detail)} |"
            for r in self.results
        ]
        return "\n".join(rows) + "\n"

    @property
    def failed(self) -> bool:
        return any(not r.ok for r in self.results)


def hub_run_deadline() -> ModuleType:
    """The hub's `scripts/run_deadline.py`, whose child stop this action shares, loaded by path.

    The action runs from the whole hub tree at its pin, so the module sits three levels above it.
    """
    path = Path(__file__).resolve().parents[3] / "scripts" / "run_deadline.py"
    spec = importlib.util.spec_from_file_location("package_consume_pypi_run_deadline", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


run_deadline = hub_run_deadline()


def run(
    command: Sequence[str], cwd: Path, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a command captured, stopping it if it times out or this script is interrupted.

    A signal held while the command started outranks a failure to start it.
    """
    print("$ " + " ".join(command))
    child: subprocess.Popen[str] | None = None
    try:
        held.append(True)
        try:
            child = subprocess.Popen(
                list(command),
                cwd=cwd,
                env=dict(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
        finally:
            held.clear()
            if received:
                raise KeyboardInterrupt
        stdout, stderr = child.communicate(timeout=COMMAND_TIMEOUT_SECONDS)
    finally:
        if child is not None:
            try:
                run_deadline.stop(child, STOP_SECONDS)
            finally:
                with child:
                    run_deadline.stop(child, STOP_SECONDS)
    print(neutralize(stdout + stderr), end="")
    return subprocess.CompletedProcess(list(command), child.returncode, stdout, stderr)


def clean_environment() -> dict[str, str]:
    """The caller's environment without anything that would steer a child onto the source tree or another environment."""
    env = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
        env.pop(name, None)
    return env


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def export_requirements(project: Path, destination: Path, env: Mapping[str, str]) -> list[str]:
    """The pip arguments that install the project's locked dependency groups without the project itself.

    The lock sits in the project directory itself, which a workspace member's does not.
    """
    if not (project / "uv.lock").is_file():
        raise OSError("the project has no uv.lock to read its test dependencies from")
    result = run(
        [
            "uv",
            "export",
            "--frozen",
            "--all-groups",
            "--no-emit-project",
            "--no-hashes",
            "--output-file",
            str(destination),
        ],
        project,
        env,
    )
    if result.returncode != 0:
        raise OSError("uv export of the locked dependency groups failed")
    return ["-r", str(destination)]


def consume(
    kind: str,
    artifact: Path,
    line: str,
    name: str,
    version: str,
    project: Path,
    requirements: Sequence[str] | None,
    work: Path,
    env: Mapping[str, str],
    report: Report,
) -> None:
    """Install one artifact into a fresh environment for one line, then assert and run the tests against it."""
    target = f"{kind} py{line}"
    venv = work / f"{kind}-{line}"
    created = run(["uv", "venv", "--python", line, str(venv)], work, env)
    if not report.add(target, "environment", created.returncode == 0, f"uv venv --python {line}"):
        return
    python = str(venv_python(venv))
    # Both installs run from the project, so uv reads the project's own index settings and resolves a path dependency.
    installed = run(["uv", "pip", "install", "--python", python, str(artifact)], project, env)
    if not report.add(target, "install", installed.returncode == 0, artifact.name):
        return
    # The project is excluded from the groups, so only its dependencies and tools are added to the artifact's.
    if requirements is not None:
        groups = run(["uv", "pip", "install", "--python", python, *requirements], project, env)
        report.add(target, "test dependencies", groups.returncode == 0, "locked groups, no project")

    files = run([python, "-I", "-c", FILES_PROBE, name], work, env)
    metadata = probe_rows(files.stdout)
    if files.returncode != 0 or "VERSION" not in metadata:
        report.add(target, "version", False, f"{name} is not installed")
        return
    got = metadata["VERSION"][0][0]
    report.add(target, "version", got == version, f"installed {got}, build wrote {version}")
    names = top_level_names(json.loads(metadata["FILES"][0][0]))
    if not names:
        # A distribution holding only scripts or data is valid, so nothing here can be imported or fail.
        report.add(
            target,
            "import location",
            True,
            "the artifact provides no importable name",
            skipped=True,
        )
    else:
        imported = run([python, "-I", "-c", IMPORT_PROBE, *names], work, env)
        rows = probe_rows(imported.stdout)
        roots = rows.get("ROOTS", [[]])[0]
        bad = [f"{r[0]} failed {r[1]}" for r in rows.get("IMPORTFAIL", [])]
        bad += [
            f"{r[0]} is at {r[1]}"
            for r in rows.get("IMPORT", [])
            if not r[1] or not is_under(r[1], roots)
        ]
        # A package that ends the probe early, with SystemExit(0) for one, prints no row for the names after it.
        answered = {r[0] for key in ("IMPORT", "IMPORTFAIL") for r in rows.get(key, [])}
        bad += [f"{n} was never reported" for n in names if n not in answered]
        if imported.returncode != 0 and not bad:
            bad.append("the import probe failed")
        report.add(
            target,
            "import location",
            not bad,
            f"{names} from site-packages" if not bad else "; ".join(bad),
        )

    tests = project / "tests"
    if not tests.is_dir():
        report.add(target, "tests", True, f"{tests.name} folder is absent", skipped=True)
        return
    if requirements is None:
        # A pass would claim the tests ran against dependencies that were never installed.
        report.add(
            target,
            "tests",
            False,
            "not run, the locked test dependencies could not be exported",
        )
        return
    # The working directory is outside the project, so the source tree is not on sys.path.
    cache = f"cache_dir={work / '.pytest_cache'}"
    outcome = run([python, "-m", "pytest", str(tests), *PYTEST_ARGUMENTS, "-o", cache], work, env)
    if outcome.returncode == PYTEST_NO_TESTS:
        report.add(target, "tests", True, "pytest collected no tests", skipped=True)
    else:
        report.add(target, "tests", outcome.returncode == 0, f"pytest exit {outcome.returncode}")


def check(project: Path, version: str, lines: Sequence[str], work: Path) -> int:
    report = Report()
    env = clean_environment()
    name = project_name(project / "pyproject.toml")
    artifacts = find_artifacts(project / "dist")
    requirements: list[str] | None
    try:
        requirements = export_requirements(project, work / "requirements.txt", env)
    except (OSError, subprocess.TimeoutExpired) as error:
        # A timed-out export must still reach the per-artifact checks and the summary, and the step still fails.
        detail = (
            f"uv export timed out after {COMMAND_TIMEOUT_SECONDS} seconds"
            if isinstance(error, subprocess.TimeoutExpired)
            else str(error)
        )
        report.add("all", "test dependencies", False, detail)
        requirements = None
    for line in lines:
        print(f"::group::{escape_command(f'consume py{line}')}")
        try:
            for kind, artifact in artifacts.items():
                try:
                    consume(
                        kind,
                        artifact,
                        line,
                        name,
                        version,
                        project,
                        requirements,
                        work,
                        env,
                        report,
                    )
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    # One artifact's unexpected failure must not hide the rows of the others.
                    report.add(
                        f"{kind} py{line}", "consume", False, f"{type(error).__name__}: {error}"
                    )
        finally:
            print("::endgroup::")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### Package consume check for {name} {version}\n\n{report.table()}\n")
    return 1 if report.failed else 0


def main(argv: Sequence[str] = ()) -> int:
    argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog="Reads PROJECT_DIR, PYPI_VERSION, PYTHON_VERSIONS (a JSON array), and WORK_DIR from the environment.",
    ).parse_args(list(argv))
    project = Path(os.environ.get("PROJECT_DIR", "")).resolve()
    version = os.environ.get("PYPI_VERSION", "")
    work_dir = os.environ.get("WORK_DIR", "")
    if not os.environ.get("PROJECT_DIR") or not project.is_dir() or not version or not work_dir:
        print(
            "::error::package-consume needs PROJECT_DIR, PYPI_VERSION, PYTHON_VERSIONS, and WORK_DIR."
        )
        return 1
    try:
        lines = parse_versions(os.environ.get("PYTHON_VERSIONS", ""))
    except SystemExit as error:
        print(f"::error::{escape_command(str(error))}")
        return 1
    return check(project, version, lines, Path(work_dir).resolve())


held: list[bool] = []
received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so every signal unwinds one path.

    A later signal is passed over, since it would cut the unwinding short.
    A later signal can start inside this handler, so a call from this frame returns too.
    While `held` is set the signal is only recorded, and `run` raises it once the child is set.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    if not held:
        raise KeyboardInterrupt


def interrupted() -> int:
    """Name the recorded signal, and return it as the status the caller re-raises.

    Each write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signum = signal.Signals(received[0] if received else signal.SIGINT)
    with contextlib.suppress(OSError):
        sys.stdout.flush()
    with contextlib.suppress(OSError):
        print(f"{Path(__file__).name}: interrupted by {signum.name}.", file=sys.stderr)
    with contextlib.suppress(OSError):
        sys.stderr.flush()
    return signum


def reraise(signum: signal.Signals) -> None:
    """End this process by `signum`, so a caller sees the signal rather than an exit status.

    Where the signal does not end it, as on Windows or as PID 1, it leaves through `os._exit`.
    A normal exit's shutdown flush would retry a write `interrupted` gave up on, and exit 120.
    """
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


def entry(argv: Sequence[str]) -> int:
    """Run main with one handler for both signals, returning the signal's number where one arrived."""
    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main(argv)
    except KeyboardInterrupt:
        return interrupted()


if __name__ == "__main__":
    status = entry(sys.argv[1:])
    if received:
        reraise(signal.Signals(received[0]))
    sys.exit(status)
