"""Keep the test suite away from the live `gh` and the login it holds.

Every test module imports this, so it holds however the suite is started. Importing it puts a `gh`
that only refuses first on `PATH`, and withholds the login from any real `gh` still reached. Both
travel through the environment, so a script a test starts as a subprocess inherits them. A test's
own fake `gh`, put ahead on `PATH`, still wins.

A test that builds a `PATH` from scratch puts `STUB_DIR` ahead of the system directories.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

EXIT_STATUS = 97
TOKEN = "no-live-gh"
# Names the stub directory to a child process, which then neither builds one nor moves it ahead of a fake.
MARKER = "NO_LIVE_GH_DIR"

# Windows finds only `gh.exe` when a program starts `gh` without a shell, so a script cannot stand in there.
WINDOWS_SOURCE = f"""
class GhStub
{{
    static int Main(string[] args)
    {{
        System.Console.Error.WriteLine("test suite gh stub: refused a live call: gh " + string.Join(" ", args));
        return {EXIT_STATUS};
    }}
}}
"""


# The stub directories this process built, which is none off Windows.
_built: list[str] = []


def remove_stub() -> None:
    """Remove each stub directory this process built.

    It runs at exit. A caller whose exit skips `atexit`, as a re-raised interrupt does, calls it first.
    """
    for directory in _built:
        shutil.rmtree(directory, ignore_errors=True)


atexit.register(remove_stub)


def _build_windows_stub() -> str:
    """A new directory holding a compiled `gh.exe`, which `remove_stub` removes."""
    root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET"
    compilers = sorted(root.glob("Framework*/v4*/csc.exe"))
    if not compilers:
        raise RuntimeError(f"no C# compiler under {root} to build the gh stub, so no test runs")
    directory = tempfile.mkdtemp(prefix="no-live-gh-")
    _built.append(directory)
    source = Path(directory) / "gh.cs"
    source.write_text(WINDOWS_SOURCE, encoding="utf-8")
    subprocess.run(
        [str(compilers[-1]), "/nologo", f"/out:{Path(directory) / 'gh.exe'}", str(source)],
        check=True,
        timeout=120,
    )
    return directory


def _install() -> str:
    directory = os.environ.get(MARKER, "")
    if not directory or not Path(directory).is_dir():
        if os.name == "nt":
            directory = _build_windows_stub()
        else:
            directory = str(Path(__file__).resolve().parent / "gh_stub")
        os.environ[MARKER] = directory
    path = os.environ.get("PATH", os.defpath)
    if directory not in path.split(os.pathsep):
        os.environ["PATH"] = f"{directory}{os.pathsep}{path}"
    # An environment token outranks a stored login, and a file as the config directory holds none.
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        os.environ[name] = TOKEN
    os.environ["GH_CONFIG_DIR"] = os.devnull
    return directory


STUB_DIR = _install()
