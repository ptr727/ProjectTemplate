#!/usr/bin/env python3
"""Host tool versions against the floors in spec/host-tools.json - one command, one digest.

Why this exists: the verification block in docs/host-setup.md ran `--version` on each tool and read
only whether it answered. Presence is the weaker half of the contract. That is because the two host
defects this fleet has actually hit are both version facts that a present, working binary reports
cleanly.

A stale `gh` is the first. The GitHub CLI maintainers name the community-distributed 2.45.x and
2.46.x as broken by deprecated GitHub APIs. A host carrying one answers `gh --version` perfectly
while `gh pr edit` exits non-zero having applied nothing. That one is measured rather than argued:

- This host carried a distribution 2.46.0.
- Two workarounds were written into OPERATIONS.md as permanent behavior.
- Both symptoms went away on 2.97.0 from the official repository.

An old `git-restore-mtime` is the second, and it is worse, because it fails silently in the
direction that reads as success:

- A release before 2025.08 calls `git whatchanged`.
- Current git refuses it.
- The tool then prints its ordinary statistics and exits 0 having restored nothing.

Both are invisible to a presence check and both are one comparison away from being caught, which is
the whole argument for this file. See docs/host-setup.md for the contract this reads and
GOVERNANCE.md "Hub-Hosted Tooling" for how a repository reaches it.

Exit 0 = every required tool is present and at or above its floor. 1 = at least one is missing or
below. 2 = a declaration could not be read or the --repo tree could not be entered. Either is a
defect in the run's inputs rather than on the host.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from run_deadline import run_with_deadline

SPEC = Path(__file__).resolve().parent.parent / "spec" / "host-tools.json"
NOTES: list[str] = []
REMEDY_REPO: Path | None = None


def parse_version(text: str) -> tuple[int, ...] | None:
    """Dot-separated integers as a tuple, or None where the text is not one."""
    if not re.fullmatch(r"\d+(\.\d+)*", text or ""):
        return None
    return tuple(int(p) for p in text.split("."))


def compare(found: tuple[int, ...], floor: tuple[int, ...]) -> int:
    """Sign of found minus floor, comparing element-wise with the shorter padded by zeros.

    Padding rather than comparing lengths is what lets a two-part `2025.08` sit against a three-part
    `2025.8.0`. It does so without either reading as the larger for having more components.
    """
    width = max(len(found), len(floor))
    a = found + (0,) * (width - len(found))
    b = floor + (0,) * (width - len(floor))
    return (a > b) - (a < b)


def probe(argv: list[str], cwd: Path | None = None) -> str | None:
    """The combined output of one probe, or None where the probe did not answer.

    The probe runs in `cwd`, the repository tree under measurement, or in the gate's own working directory where none is given.
    A tool whose answer depends on its directory, as `dotnet --version` does through global.json, then answers for that tree.

    stderr is joined in deliberately, since a version banner on stderr is as good an answer as one on
    stdout. Reading only stdout would report a working tool as unmatched.

    A non-zero exit is not an answer, and reading it as one is a mistake this made on its first run.
    It happened like this: `git restore-mtime --version` on a host without the tool prints git's
    own "not a git command" text and exits 1. That counted as the probe having run and reported the tool
    as unmatched rather than absent. Those two have different remedies. Unmatched means the output did not fit,
    and absent means install the tool. The exit code therefore decides, and a failing probe falls through to the next
    one.
    """
    try:
        p = run_with_deadline(
            argv,
            20,
            cwd=cwd,
            encoding="utf-8",
            # A decode failure here is a ValueError that neither handler below catches.
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return f"{p.stdout}\n{p.stderr}"


def read_tool(tool: dict[str, Any], cwd: Path | None = None) -> tuple[str, str | None, str | None]:
    """One tool's state as (status, version, detail).

    Status is `absent` where no probe ran and `unreadable` where a pattern does not compile or captures nothing.
    It is `unmatched` where a probe ran and a compiling pattern matched none of the output, and `read` otherwise.
    They have different remedies: install the tool, fix this file's pattern, install what the pattern names, or act on the version.
    The probes run in `cwd`.
    """
    # Every probe that answered is remembered, rather than any one of them standing for the rest.
    # Naming a probe that never ran sends the reader to fix a pattern against output they cannot reproduce.
    # Naming one of several that did is the same error at smaller scale.
    # The pattern has to match one of these, so all of them are what the reader needs.
    # Picking the first or the last is a guess either way.
    answered: list[str] = []
    probes: list[list[str]] = tool["probes"]
    for argv in probes:
        out = probe(argv, cwd)
        if out is None:
            continue
        answered.append(" ".join(argv))
        if pattern_problem(tool["pattern"]) is not None:
            # A pattern that does not compile is a broken declaration, and the gate reports rather than raising.
            # A local entry is caught by field_problems and the hub one by spec/validate.py, so this is the backstop for neither having run.
            return "unreadable", None, " ".join(argv)
        m = re.search(tool["pattern"], out)
        if m:
            return "read", m.group(1), " ".join(argv)
    if not answered:
        return "absent", None, None
    # A plain separator, since the caller is what decides how a command is marked up.
    # Doing it here nests the caller's own backticks inside these.
    return "unmatched", None, ", ".join(answered)


REQUIRED_FIELDS = ("name", "probes", "pattern", "minimum", "why")


def pattern_problem(pattern: str) -> str | None:
    """Why `pattern` cannot read a version, or None where it compiles and captures one.

    The overlay check and the read-time backstop both ask this, so the two cannot disagree.
    """
    try:
        compiled = re.compile(pattern)
    except re.error as e:
        return f"pattern does not compile ({e})"
    if not compiled.groups:
        return "pattern has no capturing group to read the version from"
    return None


def field_problems(entry: dict[str, Any]) -> list[str]:
    """Type problems among the fields an entry actually carries, named one per problem.

    The hub declaration is shape-checked by spec/validate.py. A repository's is checked by
    nothing at all. The gate therefore cannot assume either the types or the values it reads. Only fields
    that are present are judged, which is what lets an override carry one field without restating an
    entry.

    Reading a field for truthiness rather than type is what makes this necessary rather than tidy.
    `required: 0` is falsy and is not `False`. A guard written against the literal therefore lets it
    through, and a required tool becomes optional. That is the relaxation the merge rule exists to
    refuse.
    """
    problems = []
    if "name" in entry and (not isinstance(entry["name"], str) or not entry["name"]):
        problems.append("name must be a non-empty string")
    if "why" in entry and (not isinstance(entry["why"], str) or not entry["why"]):
        problems.append("why must be a non-empty string")
    if "required" in entry and not isinstance(entry["required"], bool):
        problems.append(f"required must be true or false, not {entry['required']!r}")
    if "platforms" in entry:
        problems.extend(platforms_problems(entry["platforms"]))
    if (
        "minimum" in entry
        and entry["minimum"] is not None
        and (not isinstance(entry["minimum"], str) or parse_version(entry["minimum"]) is None)
    ):
        problems.append(f"minimum must be dot-separated integers or null, not {entry['minimum']!r}")
    if "source" in entry and not isinstance(entry["source"], dict):
        problems.append("source must be an object")
    if "remedy" in entry and not isinstance(entry["remedy"], dict):
        problems.append("remedy must be an object")
    if "install" in entry:
        installs: object = entry["install"]
        if not isinstance(installs, dict):
            problems.append("install must be an object")
        else:
            managers = {"linux": "apt", "windows": "winget"}
            for platform, value in installs.items():
                if platform not in managers:
                    problems.append(f"install names unsupported platform {platform}")
                elif not isinstance(value, dict):
                    problems.append(f"install.{platform} must be an object")
                elif set(value) != {"manager", "package"}:
                    problems.append(f"install.{platform} must contain only manager and package")
                elif value.get("manager") != managers.get(platform):
                    expected = managers.get(platform)
                    problems.append(
                        f"install.{platform}.manager must be {expected!r}"
                        if expected
                        else f"install.{platform} has no supported package manager"
                    )
                elif not isinstance(value.get("package"), str) or not value["package"]:
                    problems.append(f"install.{platform}.package must be a non-empty string")
                elif not PACKAGE_PATTERNS[platform].fullmatch(value["package"]):
                    problems.append(f"install.{platform}.package contains unsupported characters")
    if "probes" in entry:
        probes: object = entry["probes"]
        if (
            not isinstance(probes, list)
            or not probes
            or not all(
                isinstance(p, list) and p and all(isinstance(a, str) and a for a in p)
                for p in probes
            )
        ):
            problems.append("probes must be a non-empty array of non-empty string arrays")
    if "pattern" in entry:
        pattern: object = entry["pattern"]
        if not isinstance(pattern, str) or not pattern:
            problems.append("pattern must be a non-empty string")
        else:
            problem = pattern_problem(pattern)
            if problem is not None:
                problems.append(problem)
    return problems


def stray_platforms(names: Iterable[object]) -> str | None:
    """The `names ..., which no platform reads` text for names outside PLATFORM_KEYS, or None.

    `source`, `remedy`, and `platforms` each name platforms, so one reader keeps their findings
    worded alike and their membership test the same.
    """
    stray = sorted({str(n) for n in names if n not in PLATFORM_KEYS})
    if not stray:
        return None
    return f"names {', '.join(stray)}, which no platform reads - use {', '.join(PLATFORM_KEYS)}"


def platforms_problems(platforms: object) -> list[str]:
    """What is wrong with a `platforms` value, naming each problem, or nothing where it is usable.

    Membership is read as well as type, since a misspelled key is a platform on which the entry
    silently never applies. A required tool would then be retired there without a word.
    """
    if not isinstance(platforms, list) or not platforms:
        return [f"platforms must be a non-empty array of platform names, not {platforms!r}"]
    stray = stray_platforms(platforms)
    return [f"platforms {stray}"] if stray else []


def effective_platforms(tool: dict[str, Any]) -> set[str]:
    """The platforms an entry applies on, as both the check and the merge read them.

    An absent `platforms` means every platform. A malformed one reads the same way and is reported
    by contract_problems, so the tool is still checked rather than skipped unseen.
    """
    platforms = tool.get("platforms")
    if platforms is None or platforms_problems(platforms):
        return set(PLATFORM_KEYS)
    return set(platforms)


def read_declaration(path: Path, what: str) -> list[dict[str, Any]] | str:
    """The `tools` array from a declaration file, or a diagnostic string where it cannot be had.

    Both declarations come through here so a shape guard added to one cannot go missing from the
    other. That is what happened when only the repository-local file was checked. Neither is
    validated at the point it is read. `spec/validate.py` covers the hub file, and nothing at all
    covers a repository's. This therefore reads as though neither had run.

    Returning the diagnostic rather than raising keeps the caller's exit codes in one place, and a
    `str` is unambiguous against a `list` of entries.
    """
    try:
        tools: object = json.loads(path.read_text(encoding="utf-8"))["tools"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return f"{path}: cannot read the {what} ({e})"
    if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
        return f"{path}: 'tools' must be an array of objects"
    return tools


PLATFORM_KEYS = ("linux", "macos", "windows")
PACKAGE_PATTERNS = {
    "linux": re.compile(r"^[a-z0-9][a-z0-9+.-]*$"),
    "windows": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$"),
}


def contract_problems(tools: list[dict[str, Any]]) -> list[str]:
    """The declared-floor-carries-a-source contract, read on the merged set rather than per file.

    spec/validate.py and the schema both enforce it on the hub declaration, and neither can see the
    result of layering. A repository adding a floor to a hub entry that never carried a source
    leaves both files correct on their own and the combination wrong. The symptom is a failure
    printing no remedy, which is the one thing requiring a source exists to prevent.

    The platform keys are read here too, since a source naming a key nothing looks up is a source
    only in shape.

    So is every entry's `platforms`, floor or no floor. field_problems reads only an overlay's
    entries, so the hub declaration's value would otherwise reach the gate unchecked.
    """
    problems: list[str] = []
    for t in tools:
        if "platforms" in t:
            problems.extend(f"{t['name']} {p}" for p in platforms_problems(t["platforms"]))
        if t.get("minimum") is None:
            continue
        name: str = t["name"]
        src: object = t.get("source")
        if not isinstance(src, dict) or not src:
            problems.append(
                f"{name} declares the {t['minimum']} floor with no source, so a host below it is told to upgrade and not where from"
            )
            continue
        stray = stray_platforms(src)
        if stray:
            problems.append(f"{name} source {stray}")
        for plat in sorted(set(src) & set(PLATFORM_KEYS)):
            if not isinstance(src[plat], str) or not src[plat]:
                problems.append(
                    f"{name} source.{plat} is empty, so a host on that platform is told to upgrade and not where from"
                )
        # The remedy is shape-checked and not required, so a repository floor without one degrades to the source line rather than failing the merge.
        # Requiring it fleet-wide is the hub declaration's contract, held by spec/validate.py and tests/test_bootstrap.py rather than here.
        rem: object = t.get("remedy")
        if rem is not None and not isinstance(rem, dict):
            problems.append(
                f"{name} remedy must be an object keyed by platform, so its command was not read"
            )
        elif isinstance(rem, dict):
            stray = stray_platforms(rem)
            if stray:
                problems.append(f"{name} remedy {stray}")
            for plat in sorted(set(rem) & set(PLATFORM_KEYS)):
                if not isinstance(rem[plat], str) or not rem[plat]:
                    problems.append(
                        f"{name} remedy.{plat} is empty, so a host on that platform is shown a command that is not one"
                    )
    return problems


def merge(
    base: list[dict[str, Any]], local: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The hub declaration with a repository's own layered over it, plus any rejected overrides.

    A repository states what the fleet cannot know:

    - That a tool the hub calls optional is mandatory there.
    - That it needs a floor the hub has no opinion on.
    - That it depends on a tool no other repository has.

    Adding a new tool needs the same fields the hub's own entries carry. The reason is that a
    local entry the gate cannot probe is worth less than no entry.

    Overriding is **tighten-only**. A local entry may:

    - Raise a floor.
    - Add one where the hub declares none.
    - Turn an optional tool required.
    - Widen the platforms a tool applies on.

    It may not:

    - Lower a floor.
    - Remove one.
    - Turn a required tool optional.
    - Narrow the platforms a tool applies on, read through effective_platforms.

    The reason is that those are the edits that quietly retire a fleet check from inside
    the repository it was written to protect. A rejected override is reported rather than dropped,
    so a repository that tried to relax a floor hears about it instead of appearing to succeed.

    Names match without regard to case, so a repository writing `GH` overrides the hub's `gh` rather
    than silently adding a second entry beside it. Keying on the exact spelling would turn a
    misspelled override into an addition. That is the one outcome the author could not have
    intended and the gate would report as success.
    """
    by_key: dict[str, dict[str, Any]] = {t["name"].lower(): dict(t) for t in base}
    rejected = []
    for entry in local:
        name: object = entry.get("name")
        if not isinstance(name, str) or not name:
            rejected.append("a local entry carries no name, so it was ignored")
            continue
        # Types are checked before anything is applied.
        # A wrong one is therefore refused rather than bypassing a guard written against a literal or crashing a later read.
        problems = field_problems(entry)
        if problems:
            rejected.append(f"local tool {name} was ignored: {'; '.join(problems)}")
            continue

        key = name.lower()
        if key not in by_key:
            missing = [f for f in REQUIRED_FIELDS if f not in entry]
            if missing:
                rejected.append(
                    f"local tool {name} adds a new entry without {', '.join(missing)}, so it was ignored"
                )
            else:
                by_key[key] = dict(entry)
            continue

        merged = by_key[key]
        for field, value in entry.items():
            # The hub's spelling of the name stands, since the gate reports under it and a local case variant is an override rather than a rename.
            if field == "name":
                continue
            if field == "install":
                rejected.append(
                    f"local tool {name} tried to replace fleet installer metadata, so the hub value stands"
                )
                continue
            if field == "required" and merged.get("required", True) and value is False:
                rejected.append(
                    f"local tool {name} tried to turn a required tool optional, which is a relaxation, so the hub value stands"
                )
                continue
            if field == "platforms" and not effective_platforms(merged) <= set(value):
                rejected.append(
                    f"local tool {name} tried to narrow the platforms it applies on to {', '.join(value)}, which is a relaxation, so the hub value stands"
                )
                continue
            if field == "minimum":
                hub_floor = parse_version(merged["minimum"]) if merged["minimum"] else None
                new_floor = parse_version(value) if value else None
                if hub_floor is not None and (
                    new_floor is None or compare(new_floor, hub_floor) < 0
                ):
                    rejected.append(
                        f"local tool {name} tried to lower the floor from {merged['minimum']} to {value!r}, which is a relaxation, so the hub floor stands"
                    )
                    continue
            merged[field] = value
    return [by_key[k] for k in sorted(by_key)], rejected


def platform_key() -> str:
    """The PLATFORM_KEYS member the running host reads its source and remedy under."""
    if sys.platform.startswith("linux"):
        return "linux"
    return "macos" if sys.platform == "darwin" else "windows"


def platform_field(tool: dict[str, Any], field: str) -> str | None:
    """The current platform's value under `field`, or None where the entry does not usably carry one.

    The shape checks report a malformed declaration, and this read stays crash-free beside them.
    One bad field therefore costs its own output line rather than the whole run and the findings
    already collected.
    """
    values = tool.get(field)
    value = values.get(platform_key()) if isinstance(values, dict) else None
    return value if isinstance(value, str) and value else None


def quote_argument(value: str) -> str:
    """`value` as one shell word, for a printed command a reader pastes back into their shell."""
    if platform_key() == "windows":
        return "'" + value.replace("'", "''") + "'"
    return shlex.quote(value)


def resolve_remedy(command: str, root: Path | None = None) -> str:
    """A remedy command with a repo-relative installer path made absolute against this checkout.

    The catalog stores host-setup/ paths repo-relative so the data stays portable. The gate
    runs from any working directory. The path is therefore resolved against the tree this script
    lives in, and quoted where the shell needs it. That keeps the printed command runnable as
    printed.
    """
    if not command.startswith("host-setup/"):
        return command
    script, _, rest = command.partition(" ")
    resolved = str((root or Path(__file__).resolve().parent.parent) / script)
    if platform_key() == "windows":
        # PowerShell runs a quoted path only through the call operator, and a single-quoted literal doubles its own quote character.
        escaped = resolved.replace("'", "''")
        quoted = f"& '{escaped}'"
    else:
        quoted = shlex.quote(resolved)
    return f"{quoted} {rest}" if rest else quoted


def package_remedy(tool: dict[str, Any]) -> str | None:
    """The constrained installer command for this platform, or None where unsupported."""
    install = tool.get("install")
    if not isinstance(install, dict) or platform_key() not in install or REMEDY_REPO is None:
        return None
    script = (
        "host-setup/windows/install-tools.ps1"
        if platform_key() == "windows"
        else "host-setup/linux/install-tools.sh"
    )
    repo = quote_argument(str(REMEDY_REPO.resolve()))
    if platform_key() == "windows":
        return f"{resolve_remedy(script)} -Install -Repo {repo} {quote_argument(tool['name'])}"
    return f"{resolve_remedy(script)} --install --repo {repo} {shlex.quote(tool['name'])}"


def package_source(tool: dict[str, Any]) -> str | None:
    """The constrained package source for this platform, or None where unsupported."""
    installs = tool.get("install")
    metadata = installs.get(platform_key()) if isinstance(installs, dict) else None
    if not isinstance(metadata, dict):
        return None
    manager, package = metadata.get("manager"), metadata.get("package")
    if not isinstance(manager, str) or not isinstance(package, str):
        return None
    return f"{manager} package {package}"


def overlay_above(start: Path) -> Path | None:
    """The nearest ancestor of `start` carrying a host-tools.json, or None.

    A bare run layers only the declaration at the working directory itself. Hence, when the run starts in a
    subdirectory, an overlay at the root of the repo the run is inside goes unapplied without a
    word. Naming that directory lets the run say what it skipped and which re-run applies it.

    An overlay declaring no tool is passed over in silence, because every repository carries the
    file whether or not it adds anything. Warning on presence alone would therefore tell the
    operator to re-run a command that applies a declaration adding nothing. An overlay this cannot
    parse is named rather than passed over, since whether it declares anything is exactly what the
    failed parse leaves unknown. It is also named since the re-run is what turns that into the
    diagnostic read_declaration already writes.

    The walk stops at the nearest carrier either way, empty or not.
    """
    for parent in start.resolve().parents:
        overlay = parent / "host-tools.json"
        if not overlay.is_file():
            continue
        tools = read_declaration(overlay, "repository host tool declaration")
        # Written out rather than folded into the truthiness below, which a diagnostic already satisfies by being a non-empty string.
        # It is what holds if read_declaration ever returns an empty diagnostic, which the truthiness alone would read as a declaration adding nothing.
        if isinstance(tools, str):
            return parent
        return parent if tools else None
    return None


def enter_problem(root: Path) -> str | None:
    """A refusal naming `root` where it is a directory the probes cannot run in, or None.

    Every probe runs in the --repo tree. Where that directory cannot be entered, each probe fails to start.
    The gate would then report every tool as not installed and point at installs the host does not need.
    Entering it is the real operation, so this enters it and returns rather than predicting the outcome from its permissions.
    A missing path or one that is not a directory is not refused, and main runs the probes in the gate's own directory for it.
    """
    here = os.getcwd()
    try:
        os.chdir(root)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        return f"cannot enter --repo {root} ({e.strerror or e}), and every probe runs there. Give this user access to it or pass a tree it can enter, then re-run."
    os.chdir(here)
    return None


def check(tools: list[dict[str, Any]], cwd: Path | None = None) -> list[str]:
    """Every declared tool against its floor, returning one line per failure.

    An entry whose `platforms` leaves this platform out is noted rather than read. A reader here
    can then see that the entry exists and why nothing was read for it.
    """
    issues = []
    for tool in tools:
        name: str = tool["name"]
        if platform_key() not in effective_platforms(tool):
            NOTES.append(
                f"{name} applies on {', '.join(tool['platforms'])} only, so nothing was read for it on {platform_key()}"
            )
            continue
        required: bool = tool.get("required", True)
        status, version, how = read_tool(tool, cwd)

        if status == "absent":
            if required:
                src = platform_field(tool, "source") or package_source(tool)
                rem = platform_field(tool, "remedy")
                generated = package_remedy(tool)
                issues.append(
                    f"{name} is not installed, and it is required"
                    + (f"\nINSTALL FROM: {src}" if src else "")
                    + (f"\nREMEDY: {resolve_remedy(rem)}" if rem else "")
                    + (f"\nREMEDY: {generated}" if not rem and generated else "")
                    + (
                        f"\nUNSUPPORTED: no constrained installer is declared for {platform_key()}"
                        if not rem and not generated
                        else ""
                    )
                )
            else:
                NOTES.append(f"{name} is absent and optional, so nothing was read for it")
            continue

        if status == "unmatched":
            src = platform_field(tool, "source")
            rem = platform_field(tool, "remedy")
            issues.append(
                f"{name} ran via `{how}` and its pattern matched nothing, so the version it names is not installed or the pattern does not fit this output"
                + f"\nWHY: {tool['why']}"
                + (f"\nINSTALL FROM: {src}" if src else "")
                + (f"\nREMEDY: {resolve_remedy(rem)}" if rem else "")
            )
            continue

        if status == "unreadable" or version is None:
            # Not a host failure, since the tool answered and the declaration failed to read it, so the remedy is in the declaration.
            reason = pattern_problem(tool["pattern"])
            issues.append(
                f"{name} ran via `{how}` but its declared pattern read no version from the output, so its floor was not applied"
                + (f"\nCAUSE: {reason}" if reason else "")
                + f"\nREMEDY: fix the pattern of {name} in the host-tools.json that declares it, then re-run"
            )
            continue

        floor_text: str | None = tool["minimum"]
        if floor_text is None:
            NOTES.append(f"{name} {version} present, and no floor is declared for it")
            continue

        found, floor = parse_version(version), parse_version(floor_text)
        if floor is None:
            # A malformed floor is a defect in the declaration, and silently skipping it would retire the check.
            issues.append(
                f"{name} declares the floor {floor_text!r}, which is not dot-separated integers, so nothing could be compared against it"
            )
        elif found is None:
            issues.append(
                f"{name} reported {version!r}, which is not dot-separated integers, so its floor was not applied"
            )
        elif compare(found, floor) < 0:
            # The remedy rides on the finding rather than beside it, since a separate line would count as a second issue.
            src = platform_field(tool, "source")
            rem = platform_field(tool, "remedy")
            # The head line stays the scannable fact and the rationale follows it, rather than being inlined into it.
            # An entry's why runs to a paragraph, so inlining made the one line a reader scans in CI output unreadable.
            # The longest entry is not the one that needs it least.
            issues.append(
                f"{name} {version} is below the {floor_text} floor"
                + f"\nWHY: {tool['why']}"
                + (f"\nINSTALL FROM: {src}" if src else "")
                + (f"\nREMEDY: {resolve_remedy(rem)}" if rem else "")
            )
        else:
            NOTES.append(f"{name} {version} meets the {floor_text} floor")
    return issues


def main(argv: list[str] | None = None) -> int:
    global REMEDY_REPO
    ap = argparse.ArgumentParser(
        description="Check host tool versions against the hub declaration plus a repository's own."
    )
    ap.add_argument("--spec", default=str(SPEC), help="path to the hub declaration, for testing")
    ap.add_argument(
        "--repo",
        default=None,
        help="repository whose host-tools.json layers over the hub one, default the working directory",
    )
    ap.add_argument(
        "--no-local",
        action="store_true",
        help="read the hub declaration alone, ignoring the repository",
    )
    ap.add_argument(
        "--quiet", action="store_true", help="print failures only, dropping the per-tool notes"
    )
    a = ap.parse_args(argv)
    repo: str | None = a.repo
    REMEDY_REPO = Path(repo or ".").resolve()
    refusal = enter_problem(REMEDY_REPO)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 2

    # One reader for both declarations, so a shape guard added to one cannot go missing from the other.
    # Checking only the local file was exactly that asymmetry, and the hub file is no better validated at the point it is read.
    hub = read_declaration(Path(a.spec), "host tool declaration")
    if isinstance(hub, str):
        print(hub, file=sys.stderr)
        return 2
    tools = hub

    NOTES.clear()
    rejected: list[str] = []
    local_path = Path(repo or ".") / "host-tools.json"
    # Every repository carries this file, an empty tools list where it adds nothing, so an absence is a conformance miss rather than the ordinary case.
    # It is still silent here, because this gate measures a host against floors.
    # It is silent also because spec/audit.py is what reports a baseline file a repository does not carry.
    if not a.no_local and local_path.is_file():
        local = read_declaration(local_path, "repository host tool declaration")
        if isinstance(local, str):
            print(local, file=sys.stderr)
            return 2
        tools, rejected = merge(tools, local)
        NOTES.append(f"{local_path} layered {len(local)} local entry(s) over the hub declaration")

    # Only a bare run warns, since an explicit --repo and --no-local are each a choice the caller made.
    # The default sits at None rather than '.' so the two are tellable apart.
    skipped = None
    if repo is None and not a.no_local and not local_path.is_file():
        skipped = overlay_above(Path.cwd())

    # The contract is read after layering, since neither file can see what the other adds to it.
    issues = (
        rejected
        + contract_problems(tools)
        + check(tools, REMEDY_REPO if REMEDY_REPO.is_dir() else None)
    )
    status = "FAIL" if issues else "ok"
    print(f"[{status:4}] host-tools  {len(issues)} issue(s) over {len(tools)} declared tool(s)")
    for i in issues:
        # A finding may carry continuation lines, indented under it rather than counted beside it.
        # Every line is split rather than only the first, since partitioning once leaves later newlines inside one printed line.
        # It also loses the indent on all but the first.
        head, *rest = i.split("\n")
        print(f"         {head}")
        for tail in rest:
            print(f"           {tail}")
    if not a.quiet:
        # After the findings and outside the count, since a note is not one.
        for note in NOTES:
            print(f"         note: {note}")
    if skipped is not None:
        # Outside --quiet, because a silently skipped overlay is the omission this line exists to name.
        print(
            f"         warning: {skipped} carries a host-tools.json overlay this bare run did not apply - re-run with --repo {quote_argument(str(skipped))}"
        )
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
