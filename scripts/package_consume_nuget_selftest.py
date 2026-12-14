#!/usr/bin/env python3
"""Prove the NuGet package consume check passes a good package and fails a mispacked one.

The hub holds no .NET project, so this builds a constructed class library in a temporary directory.
The library multi-targets net10.0 and net11.0, and the script packs it and runs the action's script against the result.
The first run must pass.
The later runs rewrite the package so one framework's assembly sits under the other's `lib/` folder, and each must fail.
The net11.0 assembly under `lib/net10.0` is the shape that once shipped.

Needs the .NET 10.0 and 11.0 SDKs and runtimes.
Exits 1 when any run does not behave as expected.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

import interrupt
from run_deadline import run_with_deadline

ACTION = Path(__file__).resolve().parents[1] / ".github/actions/package-consume-nuget"
PACKAGE_ID = "Contoso.Widget"
VERSION = "1.2.3"
FRAMEWORKS = ("net10.0", "net11.0")
CSPROJ = f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFrameworks>{";".join(FRAMEWORKS)}</TargetFrameworks>
    <IncludeSymbols>true</IncludeSymbols>
    <SymbolPackageFormat>snupkg</SymbolPackageFormat>
    <PackageId>{PACKAGE_ID}</PackageId>
    <UseSharedCompilation>false</UseSharedCompilation>
  </PropertyGroup>
</Project>
"""
SOURCE = 'namespace Contoso.Widget;\n\npublic sealed class Widget\n{\n    public string Name => "widget";\n}\n'


def run(command: Sequence[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    result = run_with_deadline(
        list(command), 900, cwd=cwd, env=env, text=True, encoding="utf-8", stderr=subprocess.STDOUT
    )
    return result.returncode, result.stdout


def consume(project: Path, feed: Path, work: Path) -> tuple[int, str]:
    env = {
        **os.environ,
        "PACKAGE_CONSUME_MODE": "check",
        "BRANCH": "develop",
        "PROJECT_FILE": str(project),
        "SEMVER2": VERSION,
        "PACKAGE_DIR": str(feed),
        "WORK_DIR": str(work),
    }
    env.pop("GITHUB_STEP_SUMMARY", None)
    work.mkdir(parents=True)
    return run([sys.executable, str(ACTION / "package_consume_nuget.py")], work, env)


def mispack(feed: Path, target: Path, source: str, destination: str) -> None:
    """Copy the feed with one framework's assembly written over another's lib folder, the bug the check exists for."""
    target.mkdir()
    for path in feed.iterdir():
        if not path.name.endswith(".nupkg") or path.name.endswith(".symbols.nupkg"):
            shutil.copy2(path, target / path.name)
            continue
        with zipfile.ZipFile(path) as archive, zipfile.ZipFile(target / path.name, "w") as out:
            replacement = archive.read(f"lib/{source}/{PACKAGE_ID}.dll")
            for item in archive.infolist():
                data = (
                    replacement
                    if item.filename == f"lib/{destination}/{PACKAGE_ID}.dll"
                    else archive.read(item)
                )
                out.writestr(item, data)


def verdicts(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith(("PASS ", "FAIL "))]


def main(argv: Sequence[str] = ()) -> int:
    argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0]).parse_args(list(argv))
    with tempfile.TemporaryDirectory(prefix="package-consume-selftest.") as name:
        root = Path(name)
        library = root / "library"
        library.mkdir()
        project = library / f"{PACKAGE_ID}.csproj"
        project.write_text(CSPROJ, encoding="utf-8")
        (library / "Widget.cs").write_text(SOURCE, encoding="utf-8")
        feed = root / "feed"
        code, output = run(
            [
                "dotnet",
                "pack",
                str(project),
                "-c",
                "Release",
                "-o",
                str(feed),
                f"-p:Version={VERSION}",
                "-nologo",
            ],
            library,
            {**os.environ, "MSBUILDDISABLENODEREUSE": "1"},
        )
        if code != 0:
            print(output)
            print("Packing the constructed library failed.")
            return 1
        failures = 0
        code, output = consume(project, feed, root / "work-good")
        print("Good package:")
        print("\n".join(verdicts(output)))
        if code != 0 or any(line.startswith("FAIL ") for line in verdicts(output)):
            print(output)
            print("EXPECTED PASS and the check failed.")
            failures += 1
        # The first shape is the one that shipped.
        # The second loads cleanly, so only the attribute assertion sees it.
        for source, destination in (("net11.0", "net10.0"), ("net10.0", "net11.0")):
            bad_feed = root / f"feed-{source}-under-{destination}"
            mispack(feed, bad_feed, source, destination)
            code, output = consume(project, bad_feed, root / f"work-{source}-under-{destination}")
            print(f"Mispacked package ({source} assembly under lib/{destination}):")
            print("\n".join(verdicts(output)))
            tfm_failed = any(
                line.startswith(f"FAIL [{destination}] TargetFrameworkAttribute")
                for line in verdicts(output)
            )
            if code == 0 or not tfm_failed:
                print(output)
                print(f"EXPECTED FAIL on the {destination} framework assertion and it did not.")
                failures += 1
    print("SELF-TEST " + ("FAILED" if failures else "OK"))
    return 1 if failures else 0


if __name__ == "__main__":
    interrupt.exit_with(
        interrupt.run("package_consume_nuget_selftest.py", lambda: main(sys.argv[1:]))
    )
