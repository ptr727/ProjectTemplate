"""A repository's Python tool configs, judged for spec/audit.py.

ruff_findings holds the root ruff config to the carried hook helper's exclusion that
catalog/snippets/pre-commit/README.md sets. Of the root configs, ruff reads the first of
RUFF_CONFIGS present, and a pyproject.toml only where it has [tool.ruff]. A config that sets
`extend` is judged on its own keys rather than followed. What only the file it extends can settle
is reported for a hand check. ruff_excluded lists the tracked files the same config keeps out of lint, as
spec/audit.py's directory coverage check reads them. platform_findings holds each Python directory's `[tool.mypy]` and
`[tool.pyright]` to the python-codestyle rule that a tree running on one OS names that platform. A
section is skipped where a file its checker reads first sits in the same directory. Whether a tree
runs on one OS is not in its config. So an unset platform is a decision the finding hands to the
reader. A driftNote records the answer for a tree running on several. spec/audit.py passes in its
own helpers, since importing it here would be circular.
"""

import fnmatch
import posixpath
import re
import tomllib
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath
from typing import Any

from audit_dependabot import stale_exemptions
from audit_hooks import HELPER

Finding = tuple[str, str]
ANCHORED = f"./{HELPER}"
SNIPPET_README = "catalog/snippets/pre-commit/README.md"
RUFF_CONFIGS = (".ruff.toml", "ruff.toml", "pyproject.toml")
PLATFORM_ID = "python.typecheck-platform"
PLATFORM_KEYS = (
    ("mypy", "platform", ("mypy.ini", ".mypy.ini")),
    ("pyright", "pythonPlatform", ("pyrightconfig.json",)),
)
CODE_SPAN = re.compile(r"`([^`]+)`")


def _parse(text: str) -> dict[str, Any] | None:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None


def _table(doc: dict[str, Any], *keys: str) -> tuple[dict[str, Any] | None, str | None]:
    """`(table, None)` at the key path, `(None, None)` where a step is absent, `(None, its dotted path)` where one is no table."""
    for i, key in enumerate(keys):
        if key not in doc:
            return None, None
        doc = doc[key]
        if not isinstance(doc, dict):
            return None, ".".join(keys[: i + 1])
    return doc, None


def _unparsed(family: str, path: str, why: str) -> Finding:
    return (
        "DRIFT",
        f"{family}: {path} could not be read as TOML, so {why} is unread; verify by hand",
    )


def _not_table(family: str, path: str, dotted: str) -> Finding:
    return (
        "DRIFT",
        f"{family}: {path} holds [{dotted}] as a value rather than a table; fix the TOML",
    )


def _unanchored(entry: str) -> bool:
    """Whether `entry` names the helper by its file name alone, so ruff matches it in any directory."""
    return entry != ANCHORED and entry.removeprefix("**/") == HELPER


def _listed(criteria: list[str]) -> str:
    shown = [f"that {c}" for c in criteria]
    return " and ".join(shown) if len(shown) < 3 else f"{', '.join(shown[:-1])}, and {shown[-1]}"


def _exclusion_findings(name: str, where: str, table: dict[str, Any]) -> list[Finding]:
    """The config's own gaps, and where it sets `extend`, one finding naming what the files it extends leave open.

    ruff adds an extending config's extend-exclude to the one it extends, and its exclude and force-exclude replace them.
    ruff anchors an entry to the directory of the file holding it, so an anchored entry counts only in a root config.
    --show-settings prints each entry as written under the key holding it, so it shows an unanchored entry and the key.
    It does not show where an anchored entry points, so ruff check run on the root helper settles whether it is excluded.
    """
    findings: list[Finding] = []
    inherited = f"no inherited entry names {HELPER} unanchored"
    rooted = f"a config in the repository root lists {ANCHORED!r} in extend-exclude"
    unsettled = [] if "extend" not in table else [inherited]
    lists: dict[str, list[str]] = {}
    for key in ("extend-exclude", "exclude"):
        value = table.get(key, [])
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            lists[key] = value
        else:
            findings.append(("DRIFT", f"ruff: {where} {key} is not an array of strings; fix it"))
    unanchored = [(k, v) for k, values in lists.items() for v in values if _unanchored(v)]
    for key, entry in unanchored:
        findings.append(
            (
                "DRIFT",
                f"ruff: {where} {key} lists {entry!r}, which is unanchored and so also skips a nested file of that name. Remove it, and list {ANCHORED!r} in extend-exclude, per {SNIPPET_README}",
            )
        )
    if "extend-exclude" in lists and ANCHORED not in lists["extend-exclude"]:
        if ANCHORED in lists.get("exclude", []):
            findings.append(
                (
                    "DRIFT",
                    f"ruff: {where} lists {ANCHORED!r} in exclude rather than extend-exclude; move it to extend-exclude, per {SNIPPET_README}",
                )
            )
        elif "extend" in table:
            unsettled.insert(0, rooted)
        elif not unanchored:
            findings.append(
                (
                    "DRIFT",
                    f"ruff: {where} does not exclude the root {HELPER}; add {ANCHORED!r} to extend-exclude, per {SNIPPET_README}",
                )
            )
    force = table.get("force-exclude")
    if force is None and "extend" in table:
        unsettled.append("the resolved force-exclude is true")
    elif force is not True:
        shown = "does not set force-exclude" if force is None else f"sets force-exclude = {force!r}"
        findings.append(
            (
                "DRIFT",
                f"ruff: {where} {shown}, so a run naming {HELPER} explicitly, as a hook passing staged file names does, still lints it. Set force-exclude = true, per {SNIPPET_README}",
            )
        )
    if unsettled:
        placed = f"{ANCHORED!r} must sit under file_resolver.extend_exclude, not file_resolver.exclude, and "
        hows = [
            f"ruff check --show-settings {name}, run from the repository root, prints each entry as written. There {placed if rooted in unsettled else ''}no {HELPER} entry may be unanchored"
        ]
        if unsettled != [inherited]:
            hows.append(
                f"ruff check {HELPER}, run from the repository root, reports no Python files found only where the root helper is excluded and force-exclude takes effect"
            )
        findings.append(
            (
                "DRIFT",
                f"ruff: {where} extends {table['extend']!r}, so the audit cannot check {_listed(unsettled)}. Check by hand, per {SNIPPET_README}: {'; '.join(hows)}",
            )
        )
    return findings


def _root_ruff(run: Any, what: str) -> tuple[str, dict[str, Any] | None, list[Finding]]:
    """`(name, table, findings)` for the root config ruff reads, `table` None where there is none or `what` could not be read from it."""
    for name in (n for n in RUFF_CONFIGS if n in run.tree):
        text: str | None = run.read_text(name)
        if text is None:
            return name, None, [run.unread("ruff", name, f"check {what}")]
        doc = _parse(text)
        if doc is None:
            return name, None, [_unparsed("ruff", name, what)]
        table, bad = (doc, None) if name != "pyproject.toml" else _table(doc, "tool", "ruff")
        return name, table, [_not_table("ruff", name, bad)] if bad else []
    return "", None, []


def ruff_findings(run: Any) -> list[Finding]:
    """DRIFT where a repo carrying the root helper has a root ruff config that does not exclude it as the snippet sets.

    Only the config ruff reads is judged. A repo with none passes, since the hook's own flags cover it.
    """
    if run.tree is None or HELPER not in run.tree:
        return []
    name, table, findings = _root_ruff(run, f"whether it excludes {HELPER}")
    if table is None:
        return findings
    where = name if name != "pyproject.toml" else f"{name} [tool.ruff]"
    return _exclusion_findings(name, where, table)


def _excludes(entry: str, folder: str) -> bool:
    """Whether a root ruff config's exclusion `entry` matches `folder`, a slash-free entry matching that name at any depth.

    A `**` in the middle of an entry stands for one folder or more here, where ruff also lets it stand for none.
    """
    if "/" not in entry:
        return fnmatch.fnmatchcase(posixpath.basename(folder), entry)
    rooted = "/" + posixpath.normpath(entry.removesuffix("/*").removesuffix("/**"))
    return fnmatch.fnmatchcase("/" + folder, re.sub(r"^/\*\*/", "*/", rooted))


def ruff_excluded(run: Any, paths: Iterable[str]) -> tuple[set[str], list[Finding]]:
    """`(excluded, findings)`: each of `paths` in a folder the root ruff config excludes, and what kept the config from being read.

    A file excluded by its own name is left out, and so is an exclusion only a file named by `extend` holds.
    ruff tests a `lint` table entry against each file alone. Only one ending in `/*` or `/**` is read here, and any other goes unread.
    """
    _, table, findings = _root_ruff(run, "which folders it excludes")
    lists = [(table or {}).get(key) for key in ("extend-exclude", "exclude")]
    entries = [e for each in lists if isinstance(each, list) for e in each if isinstance(e, str)]
    lint = (_table(table or {}, "lint")[0] or {}).get("exclude")
    if isinstance(lint, list):
        entries += [e for e in lint if isinstance(e, str) and e.endswith(("/*", "/**"))]
    folders = {p: [str(d) for d in PurePosixPath(p).parents[:-1]] for p in paths}
    return {
        p for p, ds in folders.items() if any(_excludes(e, d) for e in entries for d in ds)
    }, findings


def _flat(spans: Iterable[list[str]]) -> list[str]:
    return [s for each in spans for s in each]


def _platform_gaps(run: Any, path: str, directory: str) -> tuple[list[Finding], list[str] | None]:
    """`(findings, unset)` for one pyproject.toml, `unset` naming each checker section with no platform key, None where unread."""
    text: str | None = run.read_text(path)
    if text is None:
        return [run.unread("python-platform", path, "read its type checkers' platform")], None
    doc = _parse(text)
    if doc is None:
        return [_unparsed("python-platform", path, "its type checkers' platform")], None
    if "tool" in doc and not isinstance(doc["tool"], dict):
        return [_not_table("python-platform", path, "tool")], None
    findings: list[Finding] = []
    unset: list[str] = []
    for checker, key, overrides in PLATFORM_KEYS:
        if any(posixpath.join(directory, o).removeprefix("./") in run.tree for o in overrides):
            continue
        table, bad = _table(doc, "tool", checker)
        if bad:
            findings.append(_not_table("python-platform", path, bad))
        elif table is None:
            continue
        elif key not in table:
            unset.append(f"[tool.{checker}] sets no {key}")
        elif not isinstance(table[key], str):
            findings.append(
                (
                    "DRIFT",
                    f"python-platform: {path} [tool.{checker}] {key} is not a string; fix the TOML",
                )
            )
    return findings, unset


def platform_findings(
    run: Any,
    expected_python_directories: Callable[[dict[str, Any], set[str]], list[str]],
    normalize_declared_python_directory: Callable[[str], str | None],
    spanned_notes: Callable[..., tuple[list[Finding], list[list[str]]]],
) -> list[Finding]:
    """DRIFT for each Python directory whose pyproject.toml has a type checker section with no platform key.

    The directories are those the audit expects the validator to check. Any value set counts as
    a decision made. A driftNote naming (python.typecheck-platform) names a directory as a code
    span. It records that the tree runs on several OSes and leaves the platform unset by design. A
    named directory with no finding here is a stale exemption.
    """
    if run.tree is None:
        return []
    declared = expected_python_directories(run.entry, run.tree)
    directories = sorted({d for d in map(normalize_declared_python_directory, declared) if d})
    findings, spans = spanned_notes(run.entry, PLATFORM_ID, CODE_SPAN, "directory")

    def norm(name: str) -> str:
        return normalize_declared_python_directory(name.strip("/") or ".") or ""

    exempt = {norm(s) for s in _flat(spans)}
    live: set[str] = set()
    for directory in directories:
        path = "pyproject.toml" if directory == "." else f"{directory}/pyproject.toml"
        if path not in run.tree:
            continue
        found, unset = _platform_gaps(run, path, directory)
        findings += found
        if found or unset:
            live.add(directory)
        if unset and directory not in exempt:
            findings.append(
                (
                    "DRIFT",
                    f'python-platform: {path} {" and ".join(unset)}, so its type check follows the host it runs on. The audit cannot tell whether this tree runs on one OS. If it does, name that platform per CODESTYLE.md "Python". If it runs on several, record a driftNote naming ({PLATFORM_ID}) with `{directory}` as a code span and the reason',
                )
            )
    stale, _ = stale_exemptions(spans, live, PLATFORM_ID, "directory(ies) this check", norm)
    findings += stale
    return findings
