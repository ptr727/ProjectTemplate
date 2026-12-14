#!/usr/bin/env python3
"""Prove the PyPI package consume check passes a good package and fails one whose wheel leaves out a module.

The hub holds no shippable Python project, so this builds a constructed `src/` package in a temporary directory.
The package has two modules and a tests folder importing both, and it is built with hatchling as the fleet does.
The first run must pass on every Python line.
The second package's wheel excludes one module through hatch build configuration.
Its tests still pass from `src/`, while the packaged form lacks the module.
That run must fail on every line.

Needs uv and network access, since uv downloads the interpreters and the build backend.
Exits 1 when any run does not behave as expected.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

from run_deadline import run_with_deadline

ACTION = Path(__file__).resolve().parents[1] / ".github/actions/package-consume-pypi"
VERSION = "1.2.3.dev0"
LINES = ("3.13", "3.14")
PYPROJECT = """[project]
name = "contoso-widget"
dynamic = ["version"]
requires-python = ">=3.13"

[dependency-groups]
dev = ["pytest"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.version]
path = "src/contoso_widget/_version.py"

[tool.hatch.build.targets.wheel]
packages = ["src/contoso_widget"]
{extra}
[tool.pytest.ini_options]
pythonpath = ["src"]
"""
EXCLUDE = 'exclude = ["src/contoso_widget/extra.py"]\n'
FILES = {
    "src/contoso_widget/__init__.py": "",
    "src/contoso_widget/_version.py": f'__version__ = "{VERSION}"\n',
    "src/contoso_widget/core.py": 'def name() -> str:\n    return "core"\n',
    "src/contoso_widget/extra.py": 'def name() -> str:\n    return "extra"\n',
    "tests/test_widget.py": (
        "from contoso_widget import core, extra\n\n\n"
        "def test_names() -> None:\n"
        '    assert (core.name(), extra.name()) == ("core", "extra")\n'
    ),
}


def run(command: Sequence[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    result = run_with_deadline(
        list(command), 900, cwd=cwd, env=env, text=True, encoding="utf-8", stderr=subprocess.STDOUT
    )
    return result.returncode, result.stdout


def build(root: Path, extra: str) -> Path | None:
    """Write the constructed project, lock it, and build it, returning its folder or None on a build failure."""
    project = root
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(PYPROJECT.format(extra=extra), encoding="utf-8")
    for name, text in FILES.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for command in (["uv", "lock"], ["uv", "build"]):
        code, output = run(command, project)
        if code != 0:
            print(output)
            print(f"`{' '.join(command)}` failed on the constructed project.")
            return None
    return project


def consume(project: Path, work: Path) -> tuple[int, str]:
    env = {
        **os.environ,
        "PROJECT_DIR": str(project),
        "PYPI_VERSION": VERSION,
        "PYTHON_VERSIONS": '["' + '", "'.join(LINES) + '"]',
        "WORK_DIR": str(work),
    }
    env.pop("GITHUB_STEP_SUMMARY", None)
    work.mkdir(parents=True)
    return run([sys.executable, str(ACTION / "package_consume_pypi.py")], work, env)


def verdicts(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith(("PASS ", "FAIL ", "SKIP "))]


def main(argv: Sequence[str] = ()) -> int:
    argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0]).parse_args(list(argv))
    failures = 0
    with tempfile.TemporaryDirectory(prefix="package-consume-selftest.") as name:
        root = Path(name)
        good = build(root / "good", "")
        bad = build(root / "bad", EXCLUDE)
        if good is None or bad is None:
            return 1
        code, output = consume(good, root / "work-good")
        print("Good package:")
        print("\n".join(verdicts(output)))
        # A healthy run covers every artifact and line, so an empty or skip-only output is not a pass.
        joined = "\n".join(verdicts(output))
        absent = [
            f"{kind} py{line}"
            for line in LINES
            for kind in ("wheel", "sdist")
            if f"PASS [{kind} py{line}] tests:" not in joined
        ]
        if code != 0 or any(line.startswith("FAIL ") for line in verdicts(output)) or absent:
            print(output)
            print(f"EXPECTED PASS on every tests row and the check failed, missing {absent}.")
            failures += 1
        code, output = consume(bad, root / "work-bad")
        print("Package whose wheel excludes the extra module:")
        print("\n".join(verdicts(output)))
        # Every line must see both artifacts fail, since the sdist's build reads the same configuration as the wheel's.
        joined = "\n".join(verdicts(output))
        missed = [
            f"{kind} py{line}"
            for line in LINES
            for kind in ("wheel", "sdist")
            if f"FAIL [{kind} py{line}] tests:" not in joined
        ]
        if code == 0 or missed:
            print(output)
            print(f"EXPECTED FAIL on the tests row for {missed} and it did not.")
            failures += 1
    print("SELF-TEST " + ("FAILED" if failures else "OK"))
    return 1 if failures else 0


received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so every signal unwinds one path.

    A later signal is passed over, since it would cut the unwinding short.
    A later signal can start inside this handler, so a call from this frame returns too.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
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
