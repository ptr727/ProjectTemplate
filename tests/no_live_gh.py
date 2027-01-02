"""Keep the test suite away from the live `gh`, its login, and the account's PowerShell startup profile.

Every test module imports this, so it holds however the suite is started. Importing it puts a `gh`
that only refuses first on `PATH`, and withholds the login from any real `gh` still reached. It also
turns off PowerShell's startup profile, per `_isolate_powershell`. All of it travels through the
environment, so a script a test starts as a subprocess inherits it. A test's own fake `gh`, put ahead
on `PATH`, still wins.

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
CACHE_MARKER = "NO_LIVE_GH_CACHE_DIR"
PROFILE_SETTING = "DOTNET_MultiCoreJitMinNumCpus"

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


_built: list[str] = []


def remove_stub() -> None:
    """Remove each directory this process built, the Windows stub's and the PowerShell cache's.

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


def _isolate_powershell() -> None:
    """Keep every `pwsh` started from here on off the account's startup profile, which can crash it.

    .NET reads and writes that profile only on a host with at least the setting's count of processors,
    a hexadecimal number. Off Windows `XDG_CACHE_HOME` also moves the whole PowerShell cache to a new
    directory, which a child process importing this reuses and `remove_stub` removes. uv reads that
    variable too, so its cache is first named where it already was.
    """
    os.environ[PROFILE_SETTING] = "FFFF"
    if os.name == "nt" or os.path.isdir(os.environ.get(CACHE_MARKER, "")):
        return
    account = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    os.environ.setdefault("UV_CACHE_DIR", str(Path(account) / "uv"))
    directory = tempfile.mkdtemp(prefix="no-live-gh-cache-")
    _built.append(directory)
    os.environ[CACHE_MARKER] = os.environ["XDG_CACHE_HOME"] = directory


STUB_DIR = _install()
_isolate_powershell()
