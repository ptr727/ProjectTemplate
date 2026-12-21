"""The ecosystems a dependabot.yml declares, and the Python ones a tree's manifests imply.

A language ecosystem is directory-scoped, so a Python manifest counts as tracked only where an
entry for its ecosystem names its directory. A `uv.lock` implies `uv` and a `requirements*.txt`
implies `pip`, each for its own directory. A `pyproject.toml` declaring `[project]` dependencies
beside neither implies `pip` or `uv`. It implies nothing where it is a member of a uv workspace
whose root `uv.lock` is tracked, since that root's own entry covers it. A config-only
`pyproject.toml` implies nothing. A registry driftNote naming (dependabot.ecosystems) exempts each
directory it names as a code span.
"""

import glob
import posixpath
import tomllib
from collections.abc import Callable, Iterable, Sequence
from pathlib import PurePosixPath
from typing import Any

from audit_markdown import nested

Finding = tuple[str, str]
SUPPRESSION_ID = "dependabot.ecosystems"


def _updates(doc: Any) -> list[dict[str, Any]]:
    updates = doc.get("updates") if isinstance(doc, dict) else None
    return [u for u in updates if isinstance(u, dict)] if isinstance(updates, list) else []


def ecosystems(doc: Any) -> set[str]:
    """The package-ecosystem values a parsed dependabot.yml declares."""
    return {str(u["package-ecosystem"]) for u in _updates(doc) if u.get("package-ecosystem")}


def capped_paths(paths: list[str], shown: int = 5) -> str:
    more = f" and {len(paths) - shown} more" if len(paths) > shown else ""
    return f"{', '.join(paths[:shown])}{more}"


def stale_exemptions(
    spans: Sequence[list[str]], reported: set[str], id_: str, what: str, norm: Callable[[str], str]
) -> tuple[list[Finding], set[str]]:
    """`(findings, exempted)` over each driftNote's spans, a finding for those `reported` lacks after `norm`."""
    findings: list[Finding] = []
    for names in spans:
        stale = [s for s in names if norm(s) not in reported]
        if stale:
            msg = f"registry: a driftNote naming ({id_}) exempts {len(stale)} {what} does not report. Drop each from the note, and the note once it exempts none: {capped_paths(stale)}"
            findings.append(("DRIFT", msg))
    return findings, {norm(s) for names in spans for s in names}


def _directory(value: str) -> str:
    return value.strip("/") or "."


def _strings(value: Any) -> list[str] | None:
    """`value` where it is a list of only strings, else None."""
    return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else None


def declared_directories(doc: Any) -> dict[str, list[str]]:
    """Each ecosystem's directories as tree directory patterns, '.' for the root.

    Dependabot reads a glob in `directories` alone, so a `directory` value is escaped to match only itself.
    """
    out: dict[str, list[str]] = {}
    for update in _updates(doc):
        if not update.get("package-ecosystem"):
            continue
        patterns = out.setdefault(str(update["package-ecosystem"]), [])
        patterns.extend(
            glob.escape(_directory(v)) for v in (_strings([update.get("directory")]) or []) if v
        )
        patterns.extend(_directory(v) for v in _strings(update.get("directories")) or [])
    return out


def manifest_ecosystem(path: str) -> str | None:
    """The ecosystem a `uv.lock` or `requirements*.txt` at `path` implies for its own directory, else None."""
    name = posixpath.basename(path)
    if name == "uv.lock":
        return "uv"
    return "pip" if name.startswith("requirements") and name.endswith(".txt") else None


def _declares_dependencies(doc: dict[str, Any]) -> bool:
    project = nested(doc, "project")
    optional = nested(project, "optional-dependencies")
    return bool(project.get("dependencies")) or any(optional.values())


def _globs(workspace: dict[str, Any], key: str) -> list[str] | None:
    """The globs of the workspace's `key` array, empty where absent, None where it is not an array of strings."""
    return _strings(workspace.get(key, []))


def _workspace_member(directory: str, root: str, workspace: dict[str, Any]) -> bool:
    """Whether `directory` matches a `members` glob of the workspace at `root` and no `exclude` glob.

    A workspace whose `members` or `exclude` is not an array of strings is one uv refuses, so it covers no member.
    """
    if root == directory or not (root == "." or directory.startswith(root + "/")):
        return False
    members, exclude = _globs(workspace, "members"), _globs(workspace, "exclude")
    if members is None or exclude is None:
        return False
    relative = PurePosixPath(posixpath.relpath(directory, root))
    return any(relative.full_match(g) for g in members) and not any(
        relative.full_match(g) for g in exclude
    )


def python_needs(
    tree: Iterable[str], read: Callable[[str], str | None]
) -> tuple[dict[tuple[str, tuple[str, ...]], str], list[Finding]]:
    """`({(directory, ecosystems any one of which tracks it): why}, findings)` over the tree's manifests.

    `read` answers a tracked path's text, or None where it cannot. A `pyproject.toml` it cannot
    read or parse is a finding, since whether it declares dependencies is then unknown.
    """
    paths = sorted(tree)
    needs: dict[tuple[str, tuple[str, ...]], str] = {}
    for path in paths:
        ecosystem = manifest_ecosystem(path)
        if ecosystem:
            needs.setdefault((posixpath.dirname(path) or ".", (ecosystem,)), f"{path} is present")
    findings: list[Finding] = []
    projects: dict[str, dict[str, Any]] = {}
    for path in (p for p in paths if posixpath.basename(p) == "pyproject.toml"):
        text = read(path)
        try:
            doc = None if text is None else tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            doc = None
        if doc is None:
            findings.append(
                (
                    "DRIFT",
                    f"dependabot: {path} could not be read as TOML, so whether it declares [project] dependencies is unread; verify by hand",
                )
            )
        else:
            projects[posixpath.dirname(path) or "."] = doc
    locked = {d for d, ecos in needs if ecos == ("uv",)}
    workspaces = {
        root: nested(doc, "tool", "uv", "workspace")
        for root, doc in projects.items()
        if root in locked and nested(doc, "tool", "uv", "workspace")
    }
    claimed = {d for d, _ in needs}
    for directory, doc in projects.items():
        if directory in claimed or not _declares_dependencies(doc):
            continue
        if any(_workspace_member(directory, r, w) for r, w in workspaces.items()):
            continue
        where = "pyproject.toml" if directory == "." else f"{directory}/pyproject.toml"
        needs[(directory, ("pip", "uv"))] = (
            f"{where} declares [project] dependencies with no uv.lock or requirements*.txt"
        )
    return needs, findings


def python_findings(
    doc: Any,
    tree: Iterable[str],
    read: Callable[[str], str | None],
    exempt: Sequence[list[str]] = (),
) -> list[Finding]:
    """DRIFT for each Python directory no entry of an ecosystem it implies names, given `doc`'s dependabot.yml.

    `exempt` holds each driftNote's code spans, each naming one directory. A named directory the
    check does not report is a stale exemption.
    """
    declared = declared_directories(doc)
    needs, findings = python_needs(tree, read)
    open_needs = [
        (directory, options, why)
        for (directory, options), why in sorted(needs.items())
        if not any(
            PurePosixPath(directory).full_match(p) for e in options for p in declared.get(e, [])
        )
    ]
    reported = {directory for directory, _, _ in open_needs}
    stale, exempted = stale_exemptions(
        exempt, reported, SUPPRESSION_ID, "directory(ies) this check", _directory
    )
    findings.extend(stale)
    for directory, options, why in open_needs:
        if directory in exempted:
            continue
        shown = "/" if directory == "." else f"/{directory}"
        findings.append(
            (
                "DRIFT",
                f"dependabot: {' or '.join(options)} ecosystem not declared for directory {shown} though {why}; add it for both main and develop per the fleet norm, or where the directory takes no entry by design, record a driftNote naming ({SUPPRESSION_ID}) with `{shown}` as a code span and the reason",
            )
        )
    return findings
