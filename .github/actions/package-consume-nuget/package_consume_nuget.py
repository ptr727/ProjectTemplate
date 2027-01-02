#!/usr/bin/env python3
"""Consume the built NuGet package once per declared target framework, before anything publishes.

The unit tests reach the library through a project reference and never through the package.
So a defect that exists only in the packed form passes every other gate.
One package once carried a single target framework's assembly under every `lib/<tfm>/` folder, and CI stayed green.

`PACKAGE_CONSUME_MODE` selects the phase, since a composite action cannot install the SDK lines between two of its own steps.

- `plan` reads the project's declared target frameworks.
  It writes the .NET lines to install, the package ID, and the declared frameworks to GITHUB_OUTPUT.
- `check` runs the static shape checks on the .nupkg.
  It then restores, builds, and runs a throwaway console project per declared framework against exactly that package.

The consumer lives outside the repository.
So the caller's global.json, Directory.Build.props, and Directory.Packages.props do not apply.
Its nuget.config resolves the package ID, and each sibling package in the local folder, only from that folder.
Every other ID resolves from nuget.org.
Its package cache is its own, so neither a cached copy nor the published one can stand in for the build under test.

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
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType, ModuleType
from xml.etree import ElementTree
from xml.sax.saxutils import quoteattr

COMMAND_TIMEOUT_SECONDS = 900
STOP_TIMEOUT_SECONDS = 10
FALLBACK_LINE = "10.0"
PROPERTIES = (
    "TargetFrameworks",
    "TargetFramework",
    "IncludeSymbols",
    "SymbolPackageFormat",
    "PackageId",
    "AssemblyName",
)
NET_MODERN = re.compile(r"^net(\d+)\.(\d+)$")
NET_STANDARD = re.compile(r"^netstandard\d+\.\d+$")

PROGRAM = """using System;
using System.Reflection;
using System.Runtime.Versioning;

// The attribute is read before the types, so a package whose assembly cannot load still reports why.
var failed = false;
foreach (var name in args)
{
    try
    {
        var assembly = Assembly.Load(new AssemblyName(name));
        var attribute = assembly.GetCustomAttribute<TargetFrameworkAttribute>();
        Console.WriteLine($"FRAMEWORK\\t{name}\\t{attribute?.FrameworkName}");
        Console.WriteLine($"EXPORTED\\t{name}\\t{assembly.GetExportedTypes().Length}");
    }
    catch (Exception exception)
    {
        failed = true;
        Console.WriteLine($"LOADFAIL\\t{name}\\t{exception.GetType().Name}: {exception.Message.Split('\\n')[0]}");
    }
}
return failed ? 1 : 0;
"""


def escape_command(value: str) -> str:
    """Encode a value for a workflow command, percent first so the later escapes are not re-encoded."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def neutralize(text: str) -> str:
    """Break a workflow command that leads a line, indented or not, since the runner trims leading whitespace before it parses one."""
    return re.sub(r"(?m)^([ \t]*)::", r"\1: :", text)


def normalize_tfm(value: str) -> str:
    """The short folder-style name of a target framework, however a project or nuspec spells it."""
    text = value.strip().lower()
    match = re.fullmatch(r"\.netcoreapp,version=v(\d+)\.(\d+)", text)
    if match:
        major, minor = int(match.group(1)), match.group(2)
        return f"net{major}.{minor}" if major >= 5 else f"netcoreapp{major}.{minor}"
    match = re.fullmatch(r"\.netcoreapp(\d+\.\d+)", text)
    if match:
        return f"netcoreapp{match.group(1)}"
    match = re.fullmatch(r"\.netstandard,?(?:version=v)?(\d+\.\d+)", text)
    if match:
        return f"netstandard{match.group(1)}"
    match = re.fullmatch(r"\.netframework,?(?:version=v)?(\d+)\.(\d+)(?:\.(\d+))?", text)
    if match:
        return "net" + "".join(part for part in match.groups() if part)
    # A platform-specific folder carries a platform version that the project's own spelling omits.
    match = re.fullmatch(r"(net\d+\.\d+)-([a-z]+)[\d.]*", text)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    return text


def declared_frameworks(properties: Mapping[str, str]) -> list[str]:
    """The declared frameworks in order, normalized and without duplicates."""
    raw = properties.get("TargetFrameworks", "").strip() or properties.get("TargetFramework", "")
    seen: list[str] = []
    for part in raw.split(";"):
        name = normalize_tfm(part)
        if name and name not in seen:
            seen.append(name)
    return seen


def modern_line(framework: str) -> str | None:
    """The X.Y runtime line of a plain netX.Y framework with X at least 5, else None."""
    match = NET_MODERN.fullmatch(framework)
    if match and int(match.group(1)) >= 5:
        return f"{match.group(1)}.{match.group(2)}"
    return None


def expected_attribute(folder: str) -> str | None:
    """The TargetFrameworkAttribute value an assembly built for a lib folder carries."""
    line = modern_line(folder)
    if line:
        return f".NETCoreApp,Version=v{line}"
    if NET_STANDARD.fullmatch(folder):
        return f".NETStandard,Version=v{folder.removeprefix('netstandard')}"
    return None


def plan_versions(frameworks: Sequence[str], global_line: str | None) -> list[str]:
    """The lines to install, the one the root global.json selects first, as the dotnet-sdk action requires."""
    lines = sorted(
        {line for name in frameworks if (line := modern_line(name))},
        key=lambda line: tuple(int(part) for part in line.split(".")),
        reverse=True,
    )
    first = global_line or (lines[0] if lines else None)
    if first is None:
        return []
    return [first, *[line for line in lines if line != first]]


def global_json_line(path: Path) -> str | None:
    """The X.Y line global.json's sdk.version selects, or None where there is none to read."""
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    comments = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
    text = comments.sub(lambda m: m.group(1) or re.sub(r"[^\n]", " ", m.group(0)), text)
    try:
        sdk: object = json.loads(text).get("sdk")
    except (ValueError, AttributeError):
        return None
    if not isinstance(sdk, dict) or not isinstance(sdk.get("version"), str):
        return None
    match = re.match(r"(\d+\.\d+)", sdk["version"])
    return match.group(1) if match else None


def hub_run_deadline() -> ModuleType:
    """The hub's `scripts/run_deadline.py`, whose child stop this action shares, loaded by path.

    The action runs from the whole hub tree at its pin, so the module sits three levels above it.
    """
    path = Path(__file__).resolve().parents[3] / "scripts" / "run_deadline.py"
    spec = importlib.util.spec_from_file_location("package_consume_nuget_run_deadline", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


run_deadline = hub_run_deadline()


def run_child(
    command: Sequence[str], cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `command` to its end with its output captured as UTF-8, raising `TimeoutExpired` at the bound.

    While `Popen` starts the child, the handler only records a signal. It is raised once `child` is
    bound, or once `Popen` has failed. Raised inside `Popen`, it would unwind past a child already
    started, which nothing would stop.
    """
    child: subprocess.Popen[str] | None = None
    try:
        held.append(True)
        child = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=None if env is None else dict(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        held.clear()
        if received:
            raise KeyboardInterrupt
        stdout, stderr = child.communicate(timeout=COMMAND_TIMEOUT_SECONDS)
    finally:
        if child is None:
            held.clear()
            if received:
                raise KeyboardInterrupt
        else:
            try:
                run_deadline.stop(child, STOP_TIMEOUT_SECONDS)
            finally:
                with child:
                    run_deadline.stop(child, STOP_TIMEOUT_SECONDS)
    return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)


def project_properties(project: str) -> dict[str, str]:
    # The leaf packs Release on main and Debug elsewhere, and a property can be conditioned on it.
    configuration = "Release" if os.environ.get("BRANCH") == "main" else "Debug"
    try:
        result = run_child(
            [
                "dotnet",
                "msbuild",
                project,
                "-nologo",
                f"-property:Configuration={configuration}",
                "-getProperty:" + ",".join(PROPERTIES),
            ]
        )
    except subprocess.TimeoutExpired as error:
        # An uncaught timeout is a bare traceback, so it is reported as the annotated failure it is.
        print(
            f"::error::{escape_command(f'Reading {project} properties timed out after {COMMAND_TIMEOUT_SECONDS} seconds.')}"
        )
        raise SystemExit(1) from error
    if result.returncode != 0:
        raise SystemExit(f"Reading {project}'s properties failed:\n{result.stdout}{result.stderr}")
    properties: dict[str, object] = json.loads(result.stdout)["Properties"]
    return {k: str(v) for k, v in properties.items()}


def find_package(package_dir: Path, package_id: str = "") -> Path:
    """The one package built for the project, chosen by its ID where a referenced project packed one too."""
    found = sorted(
        path for path in package_dir.glob("*.nupkg") if not path.name.endswith(".symbols.nupkg")
    )
    if package_id:
        found = [
            p for p in found if nuspec_text(read_nuspec(p), "id").lower() == package_id.lower()
        ]
    if len(found) != 1:
        raise SystemExit(f"Expected exactly one .nupkg in {package_dir}, found {len(found)}.")
    return found[0]


def read_nuspec(package: Path) -> ElementTree.Element:
    with zipfile.ZipFile(package) as archive:
        names = [n for n in archive.namelist() if n.endswith(".nuspec") and "/" not in n]
        if len(names) != 1:
            raise SystemExit(f"{package.name} holds {len(names)} root .nuspec files, expected one.")
        return ElementTree.fromstring(archive.read(names[0]))


def nuspec_text(root: ElementTree.Element, tag: str) -> str:
    for element in root.iter():
        if element.tag.rpartition("}")[2] == tag and element.text:
            return element.text.strip()
    return ""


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


def without_metadata(version: str) -> str:
    """A version as NuGet stores it, without build metadata and case-folded."""
    return version.split("+")[0].lower()


def static_shape(
    package: Path,
    frameworks: Sequence[str],
    version: str,
    symbols_expected: bool,
    symbol_format: str,
    report: Report,
) -> None:
    """Assert the package's folder layout, metadata, and symbol package against the project's declaration."""
    print("::group::Static package shape")
    try:
        with zipfile.ZipFile(package) as archive:
            names = archive.namelist()
        folders = {
            n.split("/")[1].lower() for n in names if n.startswith("lib/") and n.count("/") >= 2
        }
        declared = set(frameworks)
        normalized = {normalize_tfm(f) for f in folders}
        report.add(
            "package",
            "lib folders equal declared frameworks",
            normalized == declared,
            f"lib has {sorted(normalized)}, declared {sorted(declared)}",
        )
        root = read_nuspec(package)
        nuspec_version = nuspec_text(root, "version")
        report.add(
            "package",
            "nuspec version equals the build version",
            without_metadata(nuspec_version) == without_metadata(version),
            f"nuspec {nuspec_version!r}, built {version!r}",
        )
        groups = {
            normalize_tfm(element.attrib["targetFramework"])
            for element in root.iter()
            if element.tag.rpartition("}")[2] == "group" and element.attrib.get("targetFramework")
        }
        missing = sorted(declared - groups)
        report.add(
            "package",
            "dependency group per framework",
            not missing,
            f"missing groups {missing}" if missing else f"groups {sorted(groups)}",
        )
        if symbols_expected:
            suffix = ".snupkg" if symbol_format.lower() == "snupkg" else ".symbols.nupkg"
            wanted = package.with_suffix("").name + suffix
            found = [wanted] if (package.parent / wanted).is_file() else []
            report.add(
                "package",
                "symbol package exists",
                bool(found),
                f"found {found}" if found else f"no {wanted} beside {package.name}",
            )
    finally:
        print("::endgroup::")


def resolved_folder(assets: Mapping[str, object], package_id: str) -> tuple[str, list[str]]:
    """The `lib/<folder>` a restore resolved the package from, and the assembly names it supplies."""
    targets = assets.get("targets")
    if not isinstance(targets, dict) or len(targets) != 1:
        raise ValueError("project.assets.json does not hold exactly one target")
    (entries,) = targets.values()
    wanted = package_id.lower() + "/"
    entry = next((v for k, v in entries.items() if k.lower().startswith(wanted)), None)
    if entry is None:
        raise ValueError(f"{package_id} is not in the resolved target")
    keys = [*entry.get("compile", {}), *entry.get("runtime", {})]
    paths = [k for k in keys if k.lower().endswith(".dll")]
    folders = {p.split("/")[1] for p in paths if p.startswith("lib/")}
    if len(folders) != 1:
        raise ValueError(f"expected one lib folder, resolved {sorted(folders)}")
    names = sorted({Path(p).stem for p in entry.get("runtime", {}) if p.lower().endswith(".dll")})
    if not names:
        raise ValueError("the package supplies no runtime assembly")
    return folders.pop(), names


def run(
    command: Sequence[str], cwd: Path, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    print("$ " + " ".join(command))
    result = run_child(command, cwd=cwd, env=env)
    print(neutralize(result.stdout + result.stderr), end="")
    return result


def write_consumer(
    directory: Path,
    package_id: str,
    version: str,
    consumer_tfm: str,
    feed: Path,
    local_ids: Sequence[str],
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    # A global.json of its own stops the lookup short of the caller's, and rolls forward so any installed SDK serves.
    (directory.parent / "global.json").write_text(
        '{"sdk": {"rollForward": "latestMajor", "allowPrerelease": true}}\n', encoding="utf-8"
    )
    (directory / "Consumer.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n'
        "    <OutputType>Exe</OutputType>\n"
        f"    <TargetFramework>{consumer_tfm}</TargetFramework>\n"
        "    <NuGetAudit>false</NuGetAudit>\n"
        "    <UseSharedCompilation>false</UseSharedCompilation>\n"
        "  </PropertyGroup>\n  <ItemGroup>\n"
        f"    <PackageReference Include={quoteattr(package_id)} Version={quoteattr(f'[{version}]')} />\n"
        "  </ItemGroup>\n</Project>\n",
        encoding="utf-8",
    )
    (directory / "Program.cs").write_text(PROGRAM, encoding="utf-8")
    (directory / "nuget.config").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n  <packageSources>\n    <clear />\n'
        f'    <add key="local" value={quoteattr(str(feed))} />\n'
        '    <add key="nuget.org" value="https://api.nuget.org/v3/index.json" />\n'
        "  </packageSources>\n  <packageSourceMapping>\n"
        '    <packageSource key="local">\n'
        + "".join(f"      <package pattern={quoteattr(i)} />\n" for i in local_ids)
        + "    </packageSource>\n"
        '    <packageSource key="nuget.org"><package pattern="*" /></packageSource>\n'
        "  </packageSourceMapping>\n</configuration>\n",
        encoding="utf-8",
    )


def consume(
    package_id: str,
    version: str,
    framework: str,
    declared: Sequence[str],
    consumer_line: str,
    feed: Path,
    work: Path,
    report: Report,
    primary: Sequence[str] = (),
) -> None:
    """Restore, build, and run a consumer of the exact package, then assert what it resolved and loaded."""
    label = f"consume {framework}"
    print(f"::group::{escape_command(label)}")
    try:
        line = modern_line(framework)
        consumer_tfm = f"net{line or consumer_line}"
        directory = work / framework / "app"
        # A sibling package a referenced project packed beside this one exists only in the folder, so it maps there too.
        local_ids = sorted(
            {package_id}
            | {
                nuspec_text(read_nuspec(p), "id")
                for p in feed.glob("*.nupkg")
                if not p.name.endswith(".symbols.nupkg")
            }
        )
        write_consumer(directory, package_id, version, consumer_tfm, feed, local_ids)
        env = {
            **os.environ,
            "NUGET_PACKAGES": str(work / framework / "packages"),
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_NOLOGO": "1",
            # No build server or node outlives the step, which would otherwise hold the runner's temp folder.
            "MSBUILDDISABLENODEREUSE": "1",
            "DOTNET_CLI_HOME": str(work / framework / "home"),
            "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "false",
        }
        restore = run(
            ["dotnet", "restore", "--configfile", "nuget.config", "-nologo"], directory, env
        )
        if not report.add(framework, "restore", restore.returncode == 0, f"as {consumer_tfm}"):
            return
        try:
            assets: dict[str, object] = json.loads(
                (directory / "obj" / "project.assets.json").read_text("utf-8")
            )
            folder, assemblies = resolved_folder(assets, package_id)
        except (OSError, ValueError) as error:
            report.add(framework, "resolved lib folder", False, str(error))
            return
        # A netstandard library is consumed under the SDK line, so it resolves to the best folder the package holds for it.
        wanted = framework if line else None
        ok = folder == wanted if wanted else normalize_tfm(folder) in declared
        report.add(
            framework,
            "resolved lib folder",
            ok,
            f"resolved lib/{folder}, expected {'lib/' + wanted if wanted else 'a declared folder'}",
        )
        out = directory / "out"
        build = run(
            ["dotnet", "build", "--no-restore", "-c", "Release", "-nologo", "-o", str(out)],
            directory,
            env,
        )
        if not report.add(framework, "build", build.returncode == 0, f"as {consumer_tfm}"):
            return
        loaded = run(["dotnet", str(out / "Consumer.dll"), *assemblies], directory, env)
        rows = [ln.split("\t") for ln in loaded.stdout.splitlines()]
        exported = [r[1] for r in rows if r[0] == "EXPORTED"]
        # The framework assertion runs even where the load failed, since a mispacked assembly often cannot load.
        expected = expected_attribute(folder)
        # A bundled helper assembly can legitimately carry another framework's attribute, so only the package's own assembly is held to the folder.
        names = {n.lower() for n in primary if n}
        own = [r for r in rows if r[0] == "FRAMEWORK" and r[1].lower() in names]
        got = {r[2] for r in (own or [r for r in rows if r[0] == "FRAMEWORK"])}
        failures = [r[2] for r in rows if r[0] == "LOADFAIL"]
        if expected is None:
            # A netstandard consumer can resolve a folder the check does not assert, such as netcoreapp3.1.
            report.add(
                framework,
                "TargetFrameworkAttribute matches the folder",
                True,
                f"lib/{folder} is not a framework the check asserts",
                skipped=True,
            )
        else:
            report.add(
                framework,
                "TargetFrameworkAttribute matches the folder",
                got == {expected},
                f"folder lib/{folder} expects {expected}, assembly reports {sorted(got) or failures}",
            )
        report.add(
            framework,
            "load and GetExportedTypes",
            loaded.returncode == 0 and sorted(exported) == sorted(assemblies),
            f"loaded {exported}" + (f", failed {failures}" if failures else ""),
        )
    finally:
        print("::endgroup::")


def write_outputs(values: Mapping[str, str]) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as output:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise SystemExit(f"Output {key} holds a line break.")
            output.write(f"{key}={value}\n")


def project_package_id(properties: Mapping[str, str]) -> str:
    return properties.get("PackageId") or properties.get("AssemblyName", "")


def plan(project: str, package_dir: Path) -> int:
    properties = project_properties(project)
    frameworks = declared_frameworks(properties)
    if not frameworks:
        print(f"::error::{escape_command(f'{project} declares no target framework.')}")
        return 1
    versions = plan_versions(frameworks, global_json_line(Path("global.json")))
    package = find_package(package_dir, project_package_id(properties))
    package_id = nuspec_text(read_nuspec(package), "id")
    write_outputs(
        {
            "sdk-versions": json.dumps(versions) if versions else "",
            "frameworks": json.dumps(frameworks),
            "package-id": package_id,
        }
    )
    print(f"frameworks {frameworks}, install {versions}, package {package_id}")
    return 0


def check(project: str, version: str, package_dir: Path, work: Path) -> int:
    properties = project_properties(project)
    frameworks = declared_frameworks(properties)
    package = find_package(package_dir, project_package_id(properties))
    package_id = nuspec_text(read_nuspec(package), "id")
    versions = plan_versions(frameworks, global_json_line(Path("global.json")))
    consumer_line = versions[0] if versions else FALLBACK_LINE
    report = Report()
    symbols = properties.get("IncludeSymbols", "").lower() == "true"
    static_shape(
        package, frameworks, version, symbols, properties.get("SymbolPackageFormat", ""), report
    )
    for framework in frameworks:
        if modern_line(framework) is None and not NET_STANDARD.fullmatch(framework):
            report.add(
                framework,
                "consume",
                True,
                "the check consumes plain net5.0 and later and netstandard frameworks only",
                skipped=True,
            )
            continue
        try:
            consume(
                package_id,
                version,
                framework,
                frameworks,
                consumer_line,
                package_dir,
                work,
                report,
                [package_id, properties.get("AssemblyName", "")],
            )
        except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError) as error:
            # One framework's unexpected failure must not hide the rows of the others.
            report.add(framework, "consume", False, f"{type(error).__name__}: {error}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(
                f"### Package consume check for {package_id} {version}\n\n{report.table()}\n"
            )
    return 1 if report.failed else 0


def main(argv: Sequence[str] = ()) -> int:
    argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        epilog="Reads PACKAGE_CONSUME_MODE (plan or check), BRANCH, PROJECT_FILE, SEMVER2, PACKAGE_DIR, and WORK_DIR from the environment.",
    ).parse_args(list(argv))
    os.environ.setdefault("MSBUILDDISABLENODEREUSE", "1")
    mode = os.environ.get("PACKAGE_CONSUME_MODE", "")
    project = os.environ.get("PROJECT_FILE", "")
    package_dir = Path(os.environ.get("PACKAGE_DIR", "")).resolve()
    if mode not in {"plan", "check"} or not project or not package_dir.is_dir():
        print(
            "::error::package-consume needs a mode of plan or check, a project file, and the package directory."
        )
        return 1
    if mode == "plan":
        return plan(project, package_dir)
    version = os.environ.get("SEMVER2", "")
    work = Path(os.environ.get("WORK_DIR", "")) if os.environ.get("WORK_DIR") else None
    if not version or work is None:
        print("::error::package-consume's check phase needs SEMVER2 and WORK_DIR.")
        return 1
    return check(project, version, package_dir, work)


held: list[bool] = []
received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so every signal unwinds one path.

    A later signal is passed over, since it would cut the unwinding short.
    A later signal can start inside this handler, so a call from this frame returns too.
    While `held` is set the signal is only recorded, and `run_child` raises it once the child is bound.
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
