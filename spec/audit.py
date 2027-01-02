#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2", "pyyaml==6.0.3"]
# ///
"""Live fleet audit: the deterministic subset of AUDIT.md, run from the hub with gh and the libraries above.

Compares each cataloged registry repo against the ground truth in this repo and never modifies a target.
Findings are DEFECT, LETTER (a required file is absent, intent unverified), DRIFT (non-breaking divergence),
ADVISORY (reported, never counted), and ERROR (a gh call failed). PENDING is a hub task no job calls yet.
It exits non-zero when any repo has a DEFECT, LETTER, or ERROR finding.

Usage: uv run --no-project --script spec/audit.py [RepoName ...] [--branch REF]
--branch overrides each repo's registry groundTruthBranch for the run.
A shallow hub clone makes a sweep report one ERROR per repo, and `--issue` exits 2 with "Run `git fetch --unshallow origin` in that checkout."
"""

from __future__ import annotations

import argparse
import fnmatch
import functools
import hashlib
import importlib
import itertools
import json
import pathlib
import posixpath
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

import audit_contract
import audit_dependabot
import audit_develop
import audit_hooks
import audit_paging
import audit_pyconfig
import audit_python_lines
import audit_replaced
import validate  # sibling, import-safe (its main is guarded)
import yaml
from audit_markdown import (
    heading_texts,
    readme_section_findings,
    readme_shield_findings,
    root_workspaces,
    strip_md_links,
    tagline,
    third_party_tool_findings,
    title_and_intro,
    toc_selftest_cases,
    undeclared_h2_headings,
)
from fidelity_text import (
    extract_anchored,
    extract_section,
    normalize,
    normalize_line_endings,
    section_key,
    strip_sections,
)
from secret_names import (  # noqa: F401  # re-exported, since the tests and helpers name them on audit
    EMPTY_TREE_SHA,
    blob_reader,
    compare_stores,
    contents_text,
    coverage_candidate_types,
    coverage_claiming_types,
    coverage_types,
    declared_types,
    ground_branch_of,
    in_test_directory,
    is_csharp_test_project,
    is_python_test_module,
    read_tree_blobs,
    resolve_secret_stores,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent

Finding = tuple[str, str]
Json = dict[str, Any]
Paths = Collection[str]
TextReader = Callable[[str], str | None]
# A trailing copy's canonical, its (repo date, hub date, hub sha), the leaves it differs at, and the replaced lines it holds.
Trail = tuple[str, tuple[str | None, str, str], list[str] | None, list[str]]
# A commit's (date, sha, text) for one path.
Revision = tuple[str, str, str | None]

SETTINGS_KEYS = [
    "has_wiki",
    "has_projects",
    "allow_merge_commit",
    "allow_squash_merge",
    "allow_rebase_merge",
    "allow_auto_merge",
    "allow_update_branch",
    "delete_branch_on_merge",
]
# The bypass_actors field is deliberately absent, since a bypass list is a per-repository decision configure.sh leaves alone.
RULESET_SUBSET = ["name", "target", "enforcement", "conditions", "rules"]
# Phrases that assert work is still outstanding, matched against a registry driftNote.
PENDING_MARKERS = ["pending", "not yet", "owed", "todo", "still", "behind", "missing", "absent"]
PENDING_MARKERS += ["planned", "yet"]


def load(rel: str) -> Json:
    data: Json = json.loads((ROOT / rel).read_text(encoding="utf-8"))
    return data


@functools.cache
def hub_tracked(rev: str | None = None) -> frozenset[str]:
    """The hub's own tracked paths at the resolved `main` commit.

    A git failure raises, since an empty set would clear every hub-only finding.
    """
    walk_rev = _hub_main_rev() if rev is None else rev
    # No text=True: -z's pathnames are raw bytes, and locale decoding here would crash on an invalid byte before the NUL-split below ever runs.
    r = subprocess.run(
        ["git", "ls-tree", "-r", "-z", walk_rev], cwd=ROOT, capture_output=True, check=False
    )
    if r.returncode != 0:
        stderr = r.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"git ls-tree -r {walk_rev} failed in {ROOT}: {stderr or 'non-zero exit'}"
        )
    paths: set[str] = set()
    for record in r.stdout.split(b"\0"):
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        mode = meta.split(None, 1)[0] if meta else None
        if mode in (b"100644", b"100755"):
            paths.add(path.decode("utf-8", errors="surrogateescape"))
    return frozenset(paths)


def hub_paths_below(
    source: str, include: Collection[str] = ("**/*",), rev: str | None = None
) -> dict[str, str]:
    """Hub-tracked paths below a declared source directory, mapped from the path relative to it, that match its include patterns."""
    root = source.rstrip("/") + "/"
    return {
        path.removeprefix(root): path
        for path in hub_tracked(rev)
        if path.startswith(root) and tree_path_included(path.removeprefix(root), include)
    }


def hub_only_paths(spec: Json, rev: str | None = None) -> frozenset[str]:
    """Hub-tracked paths the manifest does not declare, so a downstream copy is hub-hosted content rather than a carry.

    A path below a declared repo-owned tree is left out, since a downstream file there is that repo's own.
    """
    excluded: set[str] = {e["path"] for e in spec["files"]["baseline"]}
    for declaration in spec["files"].get("trees", []):
        excluded.update(
            hub_paths_below(declaration["source"], declaration["include"], rev).values()
        )
    for declaration in spec["files"].get("repoOwnedTrees", []):
        excluded.update(hub_paths_below(declaration["source"], rev=rev).values())
    return hub_tracked(rev) - excluded


def retired_paths(spec: Json) -> set[str]:
    """The ledger's `retire` paths, owed a deletion downstream whether or not the hub still tracks them."""
    return {path for path, (kind, _) in gap_dispositions(spec).items() if kind == "retire"}


def deletion_candidates(spec: Json, rev: str | None = None) -> frozenset[str]:
    """Paths a downstream copy may owe a deletion: the hub-hosted set and every path the ledger retires.

    A hit is a candidate rather than a verdict, since only its `retire` disposition asserts the deletion.
    """
    return hub_only_paths(spec, rev) | retired_paths(spec)


def gap_rows(ledger: Json) -> tuple[list[Json], list[Json]]:
    """The ledger's well-formed `gaps` rows, split into fleet-wide rows and rows scoped by `repos`.

    A scoped row is those repositories' keep decision rather than the fleet's.
    """
    fleet: list[Json] = []
    scoped: list[Json] = []
    for g in ledger.get("gaps", []):
        if (
            isinstance(g, dict)
            and isinstance(g.get("path"), str)
            and isinstance(g.get("disposition"), str)
        ):
            if "repos" not in g:
                fleet.append(g)
            elif isinstance(g["repos"], list) and all(type(r) is str for r in g["repos"] or [0]):
                scoped.append(g)
    return fleet, scoped


def gap_dispositions(spec: Json) -> dict[str, tuple[str, Any]]:
    """The curated ledger's fleet-wide manifest-gap dispositions, as path -> (disposition, reason)."""
    fleet, _ = gap_rows(spec.get("divergences", {}))
    return {g["path"]: (g["disposition"], g.get("reason", "")) for g in fleet}


def repo_kept_paths(spec: Json, name: str) -> set[str]:
    """The paths whose `accepted` gap rows scoped by `repos` let the named repository keep its own copy."""
    _, scoped = gap_rows(spec.get("divergences", {}))
    return {g["path"] for g in scoped if g["disposition"] == "accepted" and name in g["repos"]}


def repo_tree_blobs(slug: str, ground_head: Json | None) -> dict[str, tuple[Any, Any]] | None:
    """Every blob path on a repo branch mapped to its object SHA and file mode, or None when it cannot be read in full."""
    commit: Json = ((ground_head or {}).get("commit") or {}).get("commit") or {}
    sha: str | None = commit.get("tree", {}).get("sha")
    if not sha:
        return None
    return read_tree_blobs(sha, lambda s: gh(f"repos/{slug}/git/trees/{s}?recursive=1", ok404=True))


def blob_field(blobs: dict[str, tuple[Any, Any]] | None, index: int) -> dict[str, Any] | None:
    """One field of each repo_tree_blobs() entry, 0 for the SHA and 1 for the mode, or None for None."""
    return None if blobs is None else {path: entry[index] for path, entry in blobs.items()}


def repo_tree_entries(slug: str, ground_head: Json | None) -> dict[str, Any] | None:
    """Every blob path and object SHA on a repo branch, or None when it cannot be read in full."""
    return blob_field(repo_tree_blobs(slug, ground_head), 0)


def repo_tree(slug: str, ground_head: Json | None) -> set[str] | None:
    entries = repo_tree_entries(slug, ground_head)
    return None if entries is None else set(entries)


def python_directories_of(entry: Json) -> list[str]:
    """The registry's declared `pythonDirectories` for entry, or [] where none is declared.

    A malformed declaration drops rather than raises, since spec/validate.py reports it.
    """
    dirs: object = entry.get("pythonDirectories")
    return [d for d in dirs if isinstance(d, str)] if isinstance(dirs, list) else []


def python_directory_covers(directory: str, path: str) -> bool:
    """Mirrors python_directories.py's covers(): '.' covers every path, any other directory its own subtree."""
    return directory == "." or path.startswith(directory + "/")


def expected_python_directories(entry: Json, tree: Container[str] | None) -> list[str]:
    """The directories a caller's `python-directories` declaration is expected to resolve to.

    `tree` is the blob path set, or None when unread.
    """
    declared = python_directories_of(entry)
    if declared:
        return declared
    if tree is not None and "pyproject.toml" in tree:
        return ["."]
    return []


# The catalog's hook snippets carry this helper into repos of every language, so it is fleet tooling rather than the repo's own Python.
CARRIED_PYTHON_HELPERS = {audit_hooks.HELPER, audit_hooks.FORMER}


def is_repo_python(path: str) -> bool:
    return path.endswith(".py") and posixpath.basename(path) not in CARRIED_PYTHON_HELPERS


def notes_naming(entry: Json, cid: str) -> list[str]:
    """The registry driftNotes naming check id `cid` in its parenthesized form."""
    return [n for n in entry.get("driftNotes", []) if f"({cid})" in n]


def quote_note(note: str) -> str:
    """A driftNote, or a line of a copy, quoted for a finding and cut at 70 characters."""
    return f'"{note[:70]}{"..." if len(note) > 70 else ""}"'


def spanned_notes(
    entry: Json, cid: str, pattern: re.Pattern[str], what: str
) -> tuple[list[Finding], list[list[Any]]]:
    """`(findings, [matches])` over the driftNotes naming (cid), one list of `pattern` matches per note.

    A note matching nothing clears nothing, so it is reported, `what` naming the span it lacks.
    """
    findings: list[Finding] = []
    spanned: list[list[Any]] = []
    for note in notes_naming(entry, cid):
        matches: list[Any] = pattern.findall(note)
        if not matches:
            msg = (
                f"registry: a driftNote naming ({cid}) names no {what} as a code span, so it "
                f"clears nothing. Name each {what}, or delete the note: {quote_note(note)}"
            )
            findings.append(("DRIFT", msg))
        spanned.append(matches)
    return findings, spanned


def python_type_findings(run: Run) -> list[Finding]:
    """The discovery advisory for tracked `.py` files while the registry's `types` omits 'python'.

    `run.tree` is the blob path set, or None when unread, which reports nothing.
    """
    entry, tree = run.entry, run.tree
    if tree is None or "python" in declared_types(entry):
        return []
    suppressed = bool(notes_naming(entry, "python.directories.declared"))
    present = any(is_repo_python(p) for p in tree)
    # The note-freshness check skips this note on a repo without the type, so its staleness is reported here, where the tree is.
    if suppressed and not present:
        msg = (
            "registry: a driftNote suppresses the Python advisory (python.directories.declared), "
            "but the tree carries no .py file. Delete the note."
        )
        return [("DRIFT", msg)]
    if suppressed:
        return []
    if present:
        msg = (
            "registry: tracked .py file(s) present on the tree but types omits 'python'. "
            "Declare the type, or record a driftNote naming (python.directories.declared) "
            "with the reason Python is not tracked."
        )
        return [("DRIFT", msg)]
    return []


def python_undeclared_root_findings(run: Run) -> list[Finding]:
    """DRIFT where a registry declaring no Python directory leaves a root suite no gate runs.

    `run.tree` is the blob path set, or None when unread, which reports nothing.
    """
    entry, tree = run.entry, run.tree
    if tree is None or "python" not in declared_types(entry):
        return []
    if python_directories_of(entry) or "pyproject.toml" not in tree:
        return []
    if not any(p.startswith("tests/") and p.endswith(".py") for p in tree):
        return []
    if any("/" not in p and audit_dependabot.manifest_ecosystem(p) for p in tree):
        return []
    msg = (
        "python-directories: the root carries a tests/ suite with no uv.lock or "
        "requirements*.txt, which the undeclared root default never runs. A lint-only root "
        "declares '.' in the validator's python-directories input and the registry's "
        "pythonDirectories, and a root whose pyproject.toml declares [project] adds a "
        "uv.lock or requirements*.txt instead."
    )
    return [("DRIFT", msg)]


PYTHON_COVERAGE_ID = "python.directories.coverage"


def python_directory_coverage_findings(run: Run) -> list[Finding]:
    """DRIFT naming tracked `.py` files outside every directory the registry's declaration expects, or that the root ruff config excludes.

    `run.tree` is the blob path set, or None when unread, which reports nothing.
    The root ruff config is read only where the root is an expected directory. A file another one covers is left out, since
    that directory's own config gates it.
    A driftNote naming (python.directories.coverage) exempts each file or directory it names as a code span.
    """
    entry, tree = run.entry, run.tree
    if tree is None:
        return []
    directories = expected_python_directories(entry, tree)
    typed = "python" in declared_types(entry)
    nested = [d for d in directories if d != "."]
    python = [
        p
        for p in sorted(tree)
        if typed and is_repo_python(p) and not any(python_directory_covers(d, p) for d in nested)
    ]
    excluded: set[str] = set()
    rooted = "." in directories
    if python and rooted:
        excluded, unread = audit_pyconfig.ruff_excluded(run, python)
        if unread:
            return unread
    exempting_names = {
        p: {p, *(str(d) for d in PurePosixPath(p).parents[:-1])}
        for p in python
        if p in excluded or not rooted
    }
    findings, spanned = spanned_notes(entry, PYTHON_COVERAGE_ID, CODE_SPAN, "path or directory")
    stale, exempt = audit_dependabot.stale_exemptions(
        spanned,
        set().union(*exempting_names.values()),
        PYTHON_COVERAGE_ID,
        "path(s) the python-directories coverage check",
        lambda name: name.rstrip("/"),
    )
    findings.extend(stale)
    open_paths = [p for p, names in exempting_names.items() if not names & exempt]
    if open_paths:
        why = (
            "in a folder the root ruff config excludes. Lint and type-check them, or where the code is retired"
            if excluded
            else f"outside every expected directory ({', '.join(directories) or 'none'}). "
            "Declare the directory, or where one stays undeclared by design"
        )
        text = (
            f"python-directories: {len(open_paths)} tracked .py file(s) sit {why}, record a driftNote "
            f"naming ({PYTHON_COVERAGE_ID}) with the path or directory as a code span and the reason: "
            f"{audit_dependabot.capped_paths(open_paths)}"
        )
        findings.append(("DRIFT", text))
    return findings


PYTHON_FILE_STEM = re.compile(r"[a-z0-9_]+")
HYPHENATED_FILE_STEM = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
HYPHENATED_SCRIPT_EXTENSIONS = (".sh", ".ps1", ".cmd", ".bat")
PESTER_SUFFIX = ".Tests.ps1"
ENV_SECRET_FIELD = r"[a-z0-9]+(?:-+[a-z0-9]+)*"
ENV_SECRET_NAME = re.compile(rf"{ENV_SECRET_FIELD}(?:_{ENV_SECRET_FIELD})*(?:\.[a-z0-9]+)?")
ENV_SECRET_TEMPLATE = ".example"
SECRETS_DIRECTORY_EXEMPT = {"README.md", ".gitignore", ".gitkeep"}
COMPOSE_FILE = re.compile(r"(?:docker-)?compose(?:[.-][\w-]+)*\.ya?ml")
EDITOR_CONFIG = re.compile(
    r"((?:.*/)?)(?:\.vscode/[^/]+\.jsonc?|\.devcontainer(?:/[^/]+)?/[^/]+\.jsonc?|\.devcontainer\.json"
    r"|[^/]+\.code-workspace)"
)
SECRET_FOLDER = r"((?:[\w.-]+/)*(\.?(?i:secrets)))"
SECRET_REFERENCE = re.compile(
    r"(?<![^\s\"'=:,\[(])\$\{(?:(?:file|local|container)?[wW]orkspaceFolder|workspaceRoot)\}/"
    rf"{SECRET_FOLDER}(?:/([^\s\"'`,;:)}}\]\\]*))?(?![\w.-])"
)
DOCKER_COMPOSE_FILES = re.compile(r'"dockerComposeFile"\s*:\s*(\[[^\]]*\]|"[^"]*")')
WORKSPACE_FOLDER = re.compile(r'"folders"\s*:\s*\[\s*\{[^}]*?"path"\s*:\s*"([^"]*)"')
EDITOR_COMMENT = re.compile(r"(?:^|(?<=\s))//.*$", re.MULTILINE)
SECRET_PATH = re.compile(rf"{SECRET_FOLDER}(?:/(.*))?")
SECRET_FILE_NAME = re.compile(r"[\w.-]+")
FILE_NAMING_ID = "filenaming.scripts"
CODE_SPAN = re.compile(r"`([^`]+)`")


def file_naming_findings(run: Run) -> list[Finding]:
    """DRIFT for script file names that break CODESTYLE.md "Script and Utility File Names".

    `run.blobs` maps each blob path to its SHA and mode, or is None when unread, which reports nothing.
    `run.read_text` returns a path's text or None, and is called only for an extensionless executable.
    """
    entry, blobs, read_text = run.entry, blob_field(run.blobs, 1), run.read_text
    if blobs is None:
        return []
    python_stems: dict[str, set[str]] = {}
    for path in blobs:
        directory, name = posixpath.split(path)
        if name.endswith(".py"):
            python_stems.setdefault(name[: -len(".py")], set()).add(directory)
    broken: list[str] = []
    undecided: list[tuple[str, str]] = []
    for path in sorted(blobs):
        directory, name = posixpath.split(path)
        stem, dot, extension = name.rpartition(".")
        if not dot:
            if blobs[path] != "100755":
                continue
            stem = name
        else:
            extension = f".{extension}"
            lowered = extension.lower()
            if lowered == ".py":
                if extension != lowered or not PYTHON_FILE_STEM.fullmatch(stem):
                    broken.append(path)
                continue
            if lowered not in HYPHENATED_SCRIPT_EXTENSIONS:
                continue
            if extension != lowered:
                broken.append(path)
                continue
            if name.endswith(PESTER_SUFFIX):
                stem = name[: -len(PESTER_SUFFIX)]
        if HYPHENATED_FILE_STEM.fullmatch(stem):
            continue
        wrapped = python_stems.get(stem, set()) if PYTHON_FILE_STEM.fullmatch(stem) else set()
        if directory in wrapped and dot:
            continue
        if directory in wrapped:
            undecided.append((path, "an extensionless launcher may be an installed command"))
            continue
        if wrapped:
            undecided.append((path, f"a {stem}.py sits only in another directory"))
            continue
        if dot:
            broken.append(path)
            continue
        text = read_text(path)
        if text is None:
            undecided.append((path, "unreadable, so its shebang is unknown"))
        elif text.startswith("#!"):
            broken.append(path)
        else:
            undecided.append((path, "an executable with no shebang"))
    rule = 'CODESTYLE.md "Script and Utility File Names"'
    findings, spanned = spanned_notes(entry, FILE_NAMING_ID, CODE_SPAN, "path")
    reported = set(broken) | {path for path, _ in undecided}
    stale, exempt = audit_dependabot.stale_exemptions(
        spanned, reported, FILE_NAMING_ID, "path(s) the file-naming check", str
    )
    findings.extend(stale)
    broken = [p for p in broken if p not in exempt]
    unsettled = [f"{path} ({why})" for path, why in undecided if path not in exempt]
    if broken:
        msg = (
            f"file-naming: {len(broken)} file(s) break {rule}. Rename each, or where a "
            f"tool or platform fixes the name, record a driftNote naming "
            f"({FILE_NAMING_ID}) and the path as a code span: {audit_dependabot.capped_paths(broken)}"
        )
        findings.append(("DRIFT", msg))
    if unsettled:
        msg = (
            f"file-naming: {len(unsettled)} file(s) the per-extension patterns cannot "
            f"decide, judge each by hand against {rule}: {audit_dependabot.capped_paths(unsettled)}"
        )
        findings.append(("DRIFT", msg))
    return findings


def secret_name_breaks(name: str, in_secrets: bool) -> bool:
    """Whether a file name breaks the env and secret file rule, a .txt in a secrets directory included."""
    named = name.removesuffix(ENV_SECRET_TEMPLATE)
    return not ENV_SECRET_NAME.fullmatch(named) or (in_secrets and named.endswith(".txt"))


def dotted_secrets(segment: str) -> bool:
    """Whether one path or .gitignore segment names .secrets itself, a class such as [Ss] included, with no wildcard."""
    return not set(segment) & set("*?") and fnmatch.fnmatchcase(".secrets", segment)


def misnamed_secrets(segment: str) -> bool:
    """Whether one path or .gitignore segment names a secrets folder other than .secrets, in any letter case.

    A class such as [Ss] matches as its letters do, and a segment able to name .secrets itself is not one.
    """
    if set(segment) & set("*?") or dotted_secrets(segment):
        return False
    return any(fnmatch.fnmatchcase(name, segment.lower()) for name in ("secrets", ".secrets"))


def ignored_secrets_folder(line: str) -> tuple[str, bool] | None:
    """The secrets folder one .gitignore line ignores, itself or its files by glob, and whether it is literal.

    A literal line is anchored with no glob before the folder, so it names one path. Any other floats.
    None where the line ignores no such folder. A line naming a plain path past the folder, such as
    secrets/__pycache__/, ignores only that path.
    """
    pattern = line.strip()
    if pattern.startswith(("#", "!")):
        return None
    body = pattern.rstrip("/")
    segments = body.lstrip("/").split("/")
    at = next((i for i, segment in enumerate(segments) if misnamed_secrets(segment)), None)
    if at is None:
        return None
    after = segments[at + 1 :]
    if any("*" not in segment for segment in after):
        return None
    folder = "/".join(segments[: at + 1])
    floating = "/" not in body or any(c in folder for c in "*?[")
    return folder, not floating


def secret_folders(tree: Paths) -> tuple[set[str], set[str], set[str]]:
    """Each tracked directory, each secrets one tracking more than its own files, and each file a bare one holds.

    A secrets directory's own files are its README.md, .gitignore, .gitkeep, and .example templates,
    and each file beside its own template.
    A held file is one of those other than README.md, in a secrets directory that is not code.
    """
    directories: set[str] = set()
    holding: set[str] = set()
    owned: dict[str, list[str]] = {}
    for path in tree:
        segments = path.split("/")
        name = segments[-1]
        own = (
            name in SECRETS_DIRECTORY_EXEMPT
            or name.endswith(ENV_SECRET_TEMPLATE)
            or path + ENV_SECRET_TEMPLATE in tree
        )
        for at in range(1, len(segments)):
            folder = "/".join(segments[:at])
            directories.add(folder)
            bare = segments[at - 1].lower() == "secrets"
            if bare and not own:
                holding.add(folder)
            elif bare and name != "README.md":
                owned.setdefault(path, []).append(folder)
    held = {path for path, folders in owned.items() if any(f not in holding for f in folders)}
    return directories, holding, held


# The safe loader, plus the !reset and !override tags compose files may carry.
# A call makes it, since a strict checker refuses a class statement over a base PyYAML leaves untyped.
ComposeLoader: Any = type("ComposeLoader", (yaml.SafeLoader,), {})


def _compose_tag(loader: Any, node: Any) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)


ComposeLoader.add_constructor("!reset", _compose_tag)
ComposeLoader.add_constructor("!override", _compose_tag)


def compose_host_paths(document: object) -> list[tuple[str, bool]]:
    """Each path a compose document resolves on the host, and whether it is always a file.

    Secret, config, and env files are files. A bind source or a build context may be a directory.
    A short-syntax volume source is a path only where it opens on . or /, since any other is a volume name.
    """
    if not isinstance(document, dict):
        return []
    files: list[object] = []
    others: list[object] = []
    for section in ("secrets", "configs"):
        entries = document.get(section)
        for entry in entries.values() if isinstance(entries, dict) else []:
            files.append(entry.get("file") if isinstance(entry, dict) else None)
    services = document.get("services")
    for service in services.values() if isinstance(services, dict) else []:
        if not isinstance(service, dict):
            continue
        env = service.get("env_file")
        for item in env if isinstance(env, list) else [env]:
            files.append(item.get("path") if isinstance(item, dict) else item)
        volumes = service.get("volumes")
        for volume in volumes if isinstance(volumes, list) else []:
            if isinstance(volume, str) and volume.startswith((".", "/")):
                others.append(volume.split(":", 1)[0])
            elif isinstance(volume, dict) and volume.get("type") == "bind":
                others.append(volume.get("source"))
        build = service.get("build")
        others.append(build.get("context") if isinstance(build, dict) else build)
    paired = [(path, True) for path in files] + [(path, False) for path in others]
    return [(path, file) for path, file in paired if isinstance(path, str)]


def secret_path_target(
    tree: Paths, directories: Paths, holding: Paths, root: str, written: str, rest: str | None
) -> tuple[str, str | None] | None:
    """The secrets folder one repo-relative path names and the file it judges there, or None for neither.

    No folder is named by a path that climbs out of the repo or ends at a tracked file. Nor by one
    into a code directory in `holding`, or below a directory the tree lacks. The file is None where
    the path names no plain file name. It is also None for one the tree tracks, templates, or holds
    as a directory.
    """
    within = posixpath.normpath(posixpath.join(root, written))
    parent = posixpath.dirname(within)
    if within in tree or within in holding or (parent and parent not in directories):
        return None
    rest = (rest or "").rstrip(".")
    resolved = posixpath.join(within, rest)
    plain = SECRET_FILE_NAME.fullmatch(rest) and rest not in SECRETS_DIRECTORY_EXEMPT
    tracked = resolved in tree or resolved in directories or resolved + ENV_SECRET_TEMPLATE in tree
    if not plain or tracked:
        return within, None
    return within, resolved


def editor_text(text: str) -> str:
    """An editor config file's text with its // comments dropped and each path separator form read as /."""
    live = EDITOR_COMMENT.sub("", text).replace("\\\\", "/")
    return live.replace("${/}", "/").replace("${pathSeparator}", "/")


def compose_project_bases(tree: Iterable[str], read_text: TextReader) -> dict[str, set[str]]:
    """The directories each compose file a devcontainer lists resolves its paths against, each set's first file's.

    Compose resolves every relative path in a multi-file set against the first file's directory.
    A file two sets list resolves against each set's base. One no devcontainer lists keeps its own directory.
    """
    bases: dict[str, set[str]] = {}
    for path in sorted(tree):
        if not EDITOR_CONFIG.fullmatch(path) or not path.endswith("devcontainer.json"):
            continue
        listing = DOCKER_COMPOSE_FILES.search(editor_text(read_text(path) or ""))
        named: list[str] = re.findall(r'"([^"]*)"', listing[1]) if listing else []
        listed = [posixpath.normpath(posixpath.join(posixpath.dirname(path), n)) for n in named]
        for file in listed:
            bases.setdefault(file, set()).add(posixpath.dirname(listed[0]))
    return bases


def named_secret_signals(
    tree: Paths, read_text: TextReader, directories: Paths, holding: Paths
) -> tuple[list[str], list[str], list[str]]:
    """What tracked files say of the secrets directories the tree cannot show, since one is ignored by design.

    The files read are each .gitignore and each compose or editor config file. A compose file is
    read by its keys, for the paths compose resolves on the host against the file's own directory.
    Where a devcontainer lists it in a dockerComposeFile set, they resolve against that set's first file's.
    An editor file is read for a path a workspace variable roots, since any other depends on a
    launch's working directory. So an absolute path such as /run/secrets/<name>, a container mount
    point, is no signal, and neither is one secret_path_target refuses. A .gitignore line is
    no signal once the tree or that file names a .secrets directory. Such a line is left behind
    after the move, to guard old checkouts. A compose bind source or build context, any devcontainer
    path, and an editor path with no extension may each be a directory. Each reports the folder but
    judges no file name. A .code-workspace file's paths resolve against its first listed folder.
    Returns three lists. The first is the files naming a secrets directory not named .secrets/, in
    any letter case. The second is each
    named secret file the tree lacks whose name breaks the rule, with the files naming it. The third
    is each file read that returned no text. A compose file that does not parse, such as a template,
    is no signal. Neither is an editor file's // comment, whether it opens a line or follows a space.
    """
    bare: set[str] = set()
    named: dict[str, set[str]] = {}
    unread: list[str] = []
    read_text = functools.cache(read_text)
    bases = compose_project_bases(tree, read_text)
    moved = any(".secrets" in path.split("/")[:-1] for path in tree)
    for path in sorted(tree):
        directory, name = posixpath.split(path)
        gitignore = name == ".gitignore"
        compose = COMPOSE_FILE.fullmatch(name) and not path.startswith(".github/workflows/")
        editor = EDITOR_CONFIG.fullmatch(path)
        if not (gitignore or compose or editor) or (gitignore and moved):
            continue
        text = read_text(path)
        if text is None:
            unread.append(path)
        elif gitignore:
            lines = text.splitlines()
            live = [line.strip() for line in lines if not line.strip().startswith("#")]
            if any(dotted_secrets(s) for line in live for s in line.lstrip("!").split("/")):
                continue
            for line in lines:
                ignored = ignored_secrets_folder(line)
                if not ignored:
                    continue
                folder, literal = ignored
                if literal:
                    judged = secret_path_target(tree, directories, holding, directory, folder, None)
                    signal = judged is not None
                else:
                    parts = folder.split("/")
                    stop = next(
                        i for i, p in enumerate(parts) if misnamed_secrets(p) or set(p) & set("*?[")
                    )
                    prefix = posixpath.join(directory, *parts[:stop])
                    code = any(
                        (not prefix or h.startswith(f"{prefix}/"))
                        and fnmatch.fnmatchcase(posixpath.basename(h), parts[-1])
                        for h in holding
                    )
                    signal = not code and (not prefix or prefix in directories)
                if signal:
                    bare.add(path)
        else:
            found: list[tuple[re.Match[str] | None, bool, str]] = []
            if compose:
                document: object = _yaml(text, loader=ComposeLoader)[0]
                found = [
                    (SECRET_PATH.fullmatch(value), file, root)
                    for root in sorted(bases.get(path, {directory}))
                    for value, file in compose_host_paths(document)
                ]
            elif editor:
                source = editor_text(text)
                root = editor.group(1)
                listing = (
                    WORKSPACE_FOLDER.search(source) if path.endswith(".code-workspace") else None
                )
                root = posixpath.join(root, listing[1]) if listing else root
                file = ".devcontainer" not in path
                found = [(match, file, root) for match in SECRET_REFERENCE.finditer(source)]
            for match, file, root in found:
                if not match:
                    continue
                written, folder, rest = match.group(1, 2, 3)
                if compose and file and rest is None:
                    continue
                named_file = file and (compose or "." in (rest or "").rstrip("."))
                target = secret_path_target(tree, directories, holding, root, written, rest)
                if not target:
                    continue
                if folder != ".secrets":
                    bare.add(path)
                resolved = target[1] if named_file else None
                if resolved and secret_name_breaks(posixpath.basename(resolved), True):
                    named.setdefault(resolved, set()).add(path)
    listed = [f"{p} (named in {', '.join(sorted(f))})" for p, f in sorted(named.items())]
    return sorted(bare), listed, unread


def secret_stem_findings(run: Run) -> list[Finding]:
    """DRIFT naming each env or secret file whose name breaks CODESTYLE.md's env and secret file rule.

    Every tracked file directly in a `.secrets/` directory, in any letter case, is one. So is a
    `.env` file elsewhere whose name opens on no dot. A `.secrets/` spelled in another case is
    reported. So is a bare `secrets/` directory, in any case, holding its own tracked .gitignore,
    .gitkeep, or .example template. A file beside its own template counts as one of those. Each
    file directly in that bare one other than its README.md, .gitignore, and .gitkeep is judged. With `run.read_text`, which
    returns a path's text or None, the tracked .gitignore, compose, and editor config files are read
    too. They report a secrets directory not named `.secrets/` and judge each secret file they name
    that the tree lacks.
    `run.tree` is the blob path set, or None when unread, which reports nothing.
    """
    tree, read_text = run.tree, run.read_text
    if tree is None:
        return []
    broken: list[str] = []
    directories, holding, held = secret_folders(tree)
    for path in sorted(tree):
        segments = path.split("/")
        name = segments[-1]
        parent = segments[-2].lower() if len(segments) > 1 else ""
        in_secrets = parent == ".secrets" or (path in held and parent == "secrets")
        if parent == ".secrets" != segments[-2]:
            held.add(path)
        if in_secrets and name in SECRETS_DIRECTORY_EXEMPT:
            continue
        folded = name.lower().removesuffix(ENV_SECRET_TEMPLATE)
        if not in_secrets and (folded.startswith(".") or not folded.endswith(".env")):
            continue
        if secret_name_breaks(name, in_secrets):
            broken.append(path)
    signals: tuple[list[str], list[str], list[str]] = ([], [], [])
    if read_text is not None:
        signals = named_secret_signals(tree, read_text, directories, holding)
    bare, named, unread = signals
    broken += named
    bare = sorted(set(bare) | set(held))
    findings: list[Finding] = []
    if broken:
        msg = (
            f"runtime-secrets: {len(broken)} env or secret file(s) break the env and secret "
            f'file rule of CODESTYLE.md "Script and Utility File Names", or are a .txt or '
            f'bare .env file in a secrets directory, which GOVERNANCE.md "Repo-Scoped '
            f'Secrets" rules out: {audit_dependabot.capped_paths(broken)}'
        )
        findings.append(("DRIFT", msg))
    if bare:
        msg = (
            f"runtime-secrets: {len(bare)} tracked file(s) name or sit in a secrets directory "
            f'not named .secrets/, which GOVERNANCE.md "Repo-Scoped Secrets" rules out. Rename '
            f"it .secrets/ and update each: {audit_dependabot.capped_paths(bare)}"
        )
        findings.append(("DRIFT", msg))
    if unread:
        msg = (
            f"runtime-secrets: could not read {len(unread)} file(s) to look for a bare "
            f"secrets/ directory or a named secret file, verify by hand: {audit_dependabot.capped_paths(unread)}"
        )
        findings.append(("DRIFT", msg))
    return findings


@functools.cache
def canonical_blob_sha(path: str) -> str:
    """The hub's git blob identity for path at the resolved `main` commit, not the working tree.

    Raises OSError where path is absent from that commit or is not a regular file there.
    """
    rev = _hub_main_rev()
    sha, why = audit_develop.tree_blob(ROOT, rev, path)
    if sha is None:
        raise OSError(f"{path} is {why} at the hub's main {rev}")
    return sha


def tree_path_included(path: str, patterns: Iterable[str]) -> bool:
    return any(
        pattern == "**/*"
        or fnmatch.fnmatchcase(path, pattern)
        or pathlib.PurePosixPath(path).match(pattern)
        for pattern in patterns
    )


@functools.cache
def hub_name() -> tuple[str, bool]:
    """This repo's name on the remote, and whether it came from the remote."""
    r = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        check=False,
    )
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().rstrip("/").removesuffix(".git").split("/")[-1], True
    return ROOT.name, False


def hub_repo_name() -> str:
    return hub_name()[0]


def hub_slug(run: Run) -> str:
    """The hub's `<owner>/<repo>`, read under the audited repository's owner."""
    return f"{run.slug.split('/')[0]}/{hub_repo_name()}"


def gh(path: str, ok404: bool = False) -> Any:
    """GET a REST path via gh, returning parsed JSON, or None on a 404 (when ok404) or an empty response body.

    The run is scripts/gh_graphql.py's, which pins the host to github.com, where the registry names every repository.
    """
    transport = validate.scripts_module("gh_graphql")
    result: tuple[int, str, str] = transport.run_read(["gh", "api", path])
    code, out, err = result
    if code != 0:
        status: re.Match[str] | None = transport.HTTP_STATUS.search(err)
        if ok404 and status is not None and status.group(1) == "404":
            return None
        raise RuntimeError(f"gh api {path}: {err.strip().splitlines()[-1] if err else 'failed'}")
    return json.loads(out) if out.strip() else None


def _repository_page(batch: object, page: int) -> list[Json]:
    """One page of the owner's repository list, a failed read or a wrong shape raising."""
    if batch is None:
        raise RuntimeError(f"GitHub returned an empty repository-list response (page {page})")
    if not isinstance(batch, list) or not all(isinstance(r, dict) for r in batch):
        raise RuntimeError(f"GitHub returned an unexpected repository-list shape (page {page})")
    return batch


def owner_repos(owner: str) -> list[Json]:
    """Every non-fork repository the registry owner actually owns on GitHub, read a page at a time.

    Run as the owner's own account, since a repository-scoped token returns an incomplete list with no error.
    """
    me: object = gh("user")
    login: str | None = me.get("login") if isinstance(me, dict) else None
    # GitHub logins are case-insensitive.
    if (login or "").lower() != owner.lower():
        raise RuntimeError(
            f"gh is authenticated as '{login}', not registry owner '{owner}'. "
            "The membership check would query the wrong account's repos."
        )
    repos: list[Json] = audit_paging.paged(
        gh, "user/repos?affiliation=owner", 100, _repository_page
    )
    return [r for r in repos if not r.get("fork")]


def repo_identity(url: object) -> str | None:
    """owner/repo, lowercased, parsed from a github.com URL, or None if it does not parse."""
    if not isinstance(url, str):
        return None
    slug = validate.github_identity(url.strip())
    return slug.lower() if slug is not None else None


def membership_findings(spec: Json) -> list[Finding]:
    """Fleet-wide: every non-fork repo the owner has on GitHub must have a registry entry."""
    findings: list[Finding] = []
    # A bare-name match would treat a same-named repo under a different owner as this one's entry.
    registry_by_identity: dict[str, Json] = {}
    for r in spec["registry"]["repos"]:
        identity = repo_identity(r.get("url")) if isinstance(r, dict) else None
        if identity is not None:
            registry_by_identity[identity] = r
    for gh_repo in owner_repos(spec["registry"]["owner"]):
        entry = registry_by_identity.get(str(gh_repo.get("full_name", "")).strip().lower())
        if entry is None:
            msg = f"{gh_repo['full_name']}: exists on GitHub with no registry/repos.json entry"
            findings.append(("DEFECT", msg))
            continue
        gh_archived = bool(gh_repo.get("archived"))
        reg_archived = entry.get("status") == "archived"
        if gh_archived and not reg_archived:
            msg = (
                f"{entry['name']}: archived on GitHub but registry status is "
                f"'{entry.get('status')}' (reconcile to 'archived')"
            )
            findings.append(("DRIFT", msg))
        elif reg_archived and not gh_archived:
            msg = (
                f"{entry['name']}: registry status is 'archived' but GitHub reports it "
                "unarchived (reconcile status, or verify it was not unarchived by mistake)"
            )
            findings.append(("DRIFT", msg))
    return findings


def _sort_set_like(value: Any) -> Any:
    """`value` with every set-like array in it sorted, since the API guarantees no order.

    The set-like arrays are the ones check_ruleset in repo-config/configure.sh sorts: those of strings and
    numbers alone, and those of objects that each hold a `context`. Any other array keeps its order.
    """
    if isinstance(value, dict):
        return {k: _sort_set_like(v) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    items = [_sort_set_like(v) for v in value]
    if all(type(v) in (str, int, float) for v in items) or all(
        isinstance(v, dict) and "context" in v for v in items
    ):
        items.sort(key=lambda v: json.dumps(v, sort_keys=True))
    return items


def normalize_ruleset(payload: Json) -> str:
    sub: Json = {k: _sort_set_like(payload.get(k)) for k in RULESET_SUBSET}
    if isinstance(sub.get("rules"), list):
        sub["rules"] = sorted(sub["rules"], key=lambda r: json.dumps(r, sort_keys=True))
    return json.dumps(sub, sort_keys=True)


def registered_check(cid: str) -> Json:
    """The spec/checks.json entry registering `cid`, or {} where none does."""
    return next((c for c in registered_checks() if c["id"] == cid), {})


def catalog_owner(spec: Json, cid: str) -> tuple[str | None, bool]:
    """`(owning project type or None, whether spec/project-types.json defines the id)`."""
    types: Json | None = spec.get("types")
    if not types:
        raise KeyError(
            "spec['types'] (spec/project-types.json) is required to resolve a driftNote check id"
        )
    for name, t in types.get("types", {}).items():
        if any(c.get("id") == cid for c in t.get("checks", [])):
            return name, True
    cross = (c for dim in types.get("crossCutting", {}).values() for c in dim.get("checks", []))
    return None, any(c.get("id") == cid for c in cross)


def is_suppression_id(entry: Json, cid: str) -> bool:
    """Whether a driftNote naming `cid` suppresses a registered check's finding on this repo, rather than naming a check to judge."""
    check = registered_check(cid)
    if "suppression" not in check:
        return False
    ending_type: str | None = check["suppression"]["endsWithType"]
    return ending_type is None or ending_type not in declared_types(entry)


def driftnote_findings(run: Run) -> list[Finding]:
    """Freshness findings over one repo's registry driftNotes, given how many findings the audit already has."""
    entry, spec = run.entry, run.spec
    out: list[Finding] = []
    open_count = sum(k != "ADVISORY" for k, _ in run.findings)
    known: Callable[[str], bool] = lambda c: bool(registered_check(c)) or catalog_owner(spec, c)[1]
    notes: list[str] = entry.get("driftNotes", [])
    for note in notes:
        quoted = quote_note(note)
        for cid in validate.driftnote_check_ids(note, known):
            if is_suppression_id(entry, cid):
                continue
            owner, in_catalog = catalog_owner(spec, cid)
            if not (in_catalog or registered_check(cid)):
                why = "which neither spec/checks.json nor spec/project-types.json defines - fix the id or drop the note"
            elif not in_catalog:
                why = "which this audit evaluates (spec/checks.json) - delete the note once that check passes"
            elif owner and owner not in declared_types(entry):
                why = f"whose type '{owner}' this repo does not declare"
            else:
                why = "which this audit does not evaluate by id (AUDIT.md section 4) - judge it by hand and delete the note once it passes"
            out.append(("DRIFT", f"registry: driftNote names check '{cid}', {why}: {quoted}"))
        marker = next(
            (w for w in PENDING_MARKERS if re.search(rf"\b{re.escape(w)}\b", note, re.IGNORECASE)),
            None,
        )
        if marker:
            why = f"while {open_count} finding(s) are open - confirm it describes one of them rather than closed work"
            if not open_count:
                why = "but the audit is clean - verify and reconcile"
            out.append(("DRIFT", f"registry: driftNote says '{marker}' {why}: {quoted}"))
    return out


# The owner half of the slug repo_slug() answers with when it cannot parse an entry's url, plus the stand-in for a name it cannot use.
UNRESOLVED_OWNER = "_unresolved"
UNNAMED_ENTRY = "_unnamed"


def repo_slug(entry: Json) -> str:
    """The `<owner>/<repo>` every `repos/{slug}/...` read addresses.

    An unparseable url never raises, it answers with UNRESOLVED_OWNER and the entry's name.
    """
    slug = validate.github_identity(entry.get("url"))
    if slug is not None:
        return slug
    name = str(entry.get("name", ""))
    tail = urllib.parse.quote(name, safe="") if name.strip(".") else UNNAMED_ENTRY
    return f"{UNRESOLVED_OWNER}/{tail}"


ENTRY_SELECTORS = ("workflowModel", "releaseTrigger", "consumerModel", "publicInteraction")


def repo_selectors(entry: Json) -> set[str]:
    """The scope-selector set a files.json appliesTo is matched against (see spec/scope-model.md)."""
    sel = set(declared_types(entry))
    sel.update(v for v in (entry.get(k) for k in ENTRY_SELECTORS) if v)
    return sel


def applies(applies_to: str | list[str], sel: AbstractSet[str]) -> bool:
    """True if an appliesTo selector applies to a repo's selector set."""
    if applies_to == "*":
        return True
    tokens = applies_to if isinstance(applies_to, list) else [applies_to]
    return bool(set(tokens) & sel)


def _section_spec(elt: str | Json) -> tuple[str, str | list[str], str]:
    """Normalize a sections[] entry to (name, appliesTo, fidelity)."""
    if isinstance(elt, str):
        return elt, "*", "intent"
    return elt.get("name", ""), elt.get("appliesTo", "*"), elt.get("fidelity", "intent")


def required_sections(item: Json, sel: AbstractSet[str]) -> list[str]:
    """Section names to presence-check (heading grep) for this repo, the non-verbatim sections."""
    out = []
    for elt in item.get("sections", []):
        name, sec, fid = _section_spec(elt)
        if name and fid != "verbatim" and applies(sec, sel):
            out.append(name)
    return out


def verbatim_sections(item: Json, sel: AbstractSet[str]) -> list[str]:
    """Section names marked fidelity verbatim for this repo, checked byte-for-byte against the hub canonical."""
    out = []
    for elt in item.get("sections", []):
        name, sec, fid = _section_spec(elt)
        if name and fid == "verbatim" and applies(sec, sel):
            out.append(name)
    return out


# Carried files scanned for a coordination reference (GOVERNANCE.md "Documentation Style Conventions").
TEMPLATE_REF_SCANNED = ("AGENTS.md", "GOVERNANCE.md", ".github/copilot-instructions.md")

# The undeclared-H2 scan reads the same set.
UNDECLARED_HEADING_SCANNED = TEMPLATE_REF_SCANNED

VERSION_LITERAL_SCANNED = validate.VERSION_LITERAL_SCANNED
VERSION_LITERAL = validate.VERSION_LITERAL


def version_literals_outside_verbatim(text: str, verbatim_names: Iterable[str]) -> list[str]:
    """Every version literal or commit SHA in `text` outside its verbatim sections, sorted and deduplicated."""
    return sorted(
        set(VERSION_LITERAL.findall(strip_sections(text, verbatim_names, keep_pins=True)))
    )


def template_ref_outside_verbatim(text: str, verbatim_names: Iterable[str], hub_name: str) -> bool:
    """True when `hub_name` appears in `text` outside every one of its verbatim sections."""
    return hub_name.lower() in strip_sections(text, verbatim_names).lower()


def workspace_cspell_words(text: str) -> bool:
    """True if workspace/settings JSON carries its own cSpell word list."""
    low = text.lower()
    return any(
        key in low for key in ('"cspell.words"', '"cspell.userwords"', '"cspell.ignorewords"')
    )


def _yaml(text: str, compose: bool = False, loader: Any = yaml.SafeLoader) -> tuple[Any, bool]:
    """`(document, True)`, the node tree with `compose`, or `(None, False)` where `text` does not parse."""
    try:
        return (
            yaml.compose(text, Loader=yaml.SafeLoader)
            if compose
            else yaml.load(text, Loader=loader)
        ), True
    except yaml.YAMLError:
        return None, False


def _compose(text: str) -> yaml.Node | None:
    """The YAML node tree of `text`, or None where it is empty or does not parse."""
    return _yaml(text, compose=True)[0]


def _mapping(node: object) -> dict[str, Any]:
    """A mapping node's children as `{key: node}`, `{}` for any other node."""
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {str(k.value): v for k, v in node.value if isinstance(k, yaml.ScalarNode)}


def _plain_list(node: object) -> list[str]:
    """The scalar values of a sequence node, one for a scalar node, `[]` for any other node."""
    if isinstance(node, yaml.ScalarNode):
        return [node.value]
    if not isinstance(node, yaml.SequenceNode):
        return []
    return [c.value for c in node.value if isinstance(c, yaml.ScalarNode)]


def _plain(node: Any) -> Any:
    """The Python value a node constructs, as the safe loader reads it."""
    return yaml.SafeLoader("").construct_object(node, deep=True)


def job_nodes(text: str) -> dict[str, Any]:
    """The workflow's jobs as `{key: node}`, `{}` where it has none or does not parse."""
    return _mapping(_mapping(_compose(text)).get("jobs"))


def job_hub_tasks(job: object, hub: str, is_hub: bool) -> set[str]:
    """The hub tasks a job node's own `uses:` reaches, per audit_contract.hub_tasks, so a carried local copy elsewhere, or another owner's copy, is none."""
    return audit_contract.hub_tasks(_plain_list(_mapping(job).get("uses")), hub, is_hub)


def code_view(node: Any, depth: int = 0) -> str:
    """A node's keys and scalar values as lines indented per level, the shape a contract token is read in."""
    out: list[str] = []

    def walk(child: Any, key: object, level: int) -> None:
        label = "  " * level + ("" if key is None else f"{key}:")
        if isinstance(child, yaml.MappingNode):
            out.extend([label] if key else [])
            for k, v in child.value:
                walk(v, k.value, level + 1)
        elif isinstance(child, yaml.SequenceNode):
            out.extend([label] if key else [])
            for v in child.value:
                walk(v, None, level + 1)
        elif key == "if":
            out.append(f"{label} {' '.join(str(child.value).split())}")
        elif child.style in ("|", ">"):
            out.extend([label] if key else [])
        else:
            out.append(f"{label} {child.value}".rstrip())

    if node is not None:
        walk(node, None, depth - 1)
    return "\n".join(out)


def split_jobs(text: str) -> dict[str, str]:
    """Each job's own source lines, `{key: text}`, cut at the parser's marks for the verbatim job hash."""
    jobs = _mapping(_compose(text)).get("jobs")
    if not isinstance(jobs, yaml.MappingNode) or jobs.flow_style or not jobs.value:
        return {}
    lines = text.splitlines(keepends=True)
    indent: int = jobs.value[0][0].start_mark.column
    end: int = jobs.end_mark.line + (1 if jobs.end_mark.column else 0)
    starts: list[int] = [k.start_mark.line for k, _ in jobs.value] + [end]
    return {
        str(k.value): "".join(
            ln
            for ln in lines[starts[i] : starts[i + 1]]
            if not (ln.lstrip().startswith("#") and len(ln) - len(ln.lstrip()) < indent)
        )
        for i, (k, _) in enumerate(jobs.value)
    }


PULL_REQUEST_TYPES = {"opened", "synchronize", "reopened"}
# A job name yielding its first string only on a pull_request run, the shape WORKFLOW.md D1.5 gives a ruleset-bound name.
# It matches the tight form _strip_unquoted_space gives, which leaves the quoted names intact.
PR_ONLY_NAME = re.compile(r"\$\{\{github\.event_name=='pull_request'&&'([^']*)'\|\|'([^']*)'\}\}")


def workflow_events(doc: object) -> set[str]:
    """The event names a safe-loaded workflow's `on:` declares, in any of its string, list, or mapping forms."""
    # PyYAML reads a bare `on` key as the boolean true, per YAML 1.1.
    on: object = doc.get("on", doc.get(True)) if isinstance(doc, dict) else None
    if on is None:
        return set()
    return {str(event) for event in on} if isinstance(on, (dict, list)) else {str(on)}


def job_names(jobs: dict[str, Any]) -> tuple[dict[str, str], dict[str, re.Match[str]]]:
    """`(names, matches)` over the jobs posting their own `name:`, which a `uses:` call does not, and their PR_ONLY_NAME matches."""
    names: dict[str, str] = {
        key: node.value
        for key, job in jobs.items()
        if "uses" not in _mapping(job)
        if isinstance(node := _mapping(job).get("name"), yaml.ScalarNode)
    }
    matches = {
        key: m
        for key, v in names.items()
        if (m := PR_ONLY_NAME.fullmatch(_strip_unquoted_space(v)))
    }
    return names, matches


def posts_check(text: str, name: str, branch: str) -> bool:
    """Whether every pull request into `branch` runs the workflow `text` with a job posting the check `name`."""
    root = _compose(text)
    if "pull_request" not in workflow_events(_plain(root) if root is not None else None):
        return False
    trigger = _mapping(_mapping(_mapping(root).get("on")).get("pull_request"))
    want, skip = (_plain_list(trigger.get(key)) for key in ("branches", "branches-ignore"))
    if any(p.startswith("!") for p in want) or any(fnmatch.fnmatchcase(branch, p) for p in skip):
        return False
    kinds = set(_plain_list(trigger.get("types"))) if "types" in trigger else PULL_REQUEST_TYPES
    if "branches" in trigger and not any(fnmatch.fnmatchcase(branch, p) for p in want):
        return False
    if trigger.keys() & {"paths", "paths-ignore"} or not PULL_REQUEST_TYPES <= kinds:
        return False
    names, matches = job_names(_mapping(_mapping(root).get("jobs")))
    return name in {matches[key][1] if key in matches else v for key, v in names.items()}


def check_interface(path: str, contract: Json, text: str, hub: str, is_hub: bool) -> list[Finding]:
    """DRIFT or PENDING where a workflow breaks its fixed contract by name and wiring, never its body (spec/fidelity-model.md)."""
    root, parsed = _yaml(text, compose=True)
    if not parsed:
        return [("DRIFT", f"interface: {path} does not parse as YAML, so its contract is unread")]
    findings: list[Finding] = []
    jobs = _mapping(_mapping(root).get("jobs"))
    name: str | None = contract.get("requiredCheckName")
    names, matches = job_names(jobs)
    gated = {m[1] for m in matches.values() if m[1] != m[2]}
    # Each job is its own finding, since neither a gated job nor a missing one excuses another yielding the name off a pull_request run.
    events = workflow_events(_plain(root) if root is not None else None)
    off_pr = [
        key
        for key, value in names.items()
        if name
        and events - {"pull_request"}
        and (matches[key][2] if key in matches else value) == name
    ]
    if name and events and "pull_request" not in events:
        untriggered = f"interface: {path} has no pull_request trigger, so no pull request run posts the ruleset-bound check '{name}' with that run's gates. Add a pull_request trigger (WORKFLOW.md D1.5)"
        findings.append(("DRIFT", untriggered))
    # An expression naming the check on every event is already its job's off-PR finding where another event triggers the workflow.
    every_event = any(m[1] == m[2] == name for m in matches.values())
    if name and name not in gated and name not in names.values() and not (off_pr and every_event):
        unnamed = f"interface: {path} names the ruleset-bound check '{name}' neither as a literal job name nor through the pull_request-only expression WORKFLOW.md D1.5 gives"
        findings.append(("DRIFT", unnamed))
    for key in off_pr:
        off_run = f"interface: {path} job '{key}' is named '{name}' on a run other than pull_request, so a run the pull request did not start can post the required check on its head (WORKFLOW.md D1.5)"
        findings.append(("DRIFT", off_run))
    helpers = (code_view, _mapping, _plain_list, job_hub_tasks)
    return findings + audit_contract.workflow_findings(path, contract, root, helpers, hub, is_hub)


# The callers whose validate job may declare validate-task.yml's `python-directories` input, per WORKFLOW.md.
PYTHON_DIRECTORIES_CALLERS = audit_python_lines.CALLERS


def normalize_declared_python_directory(line: str) -> str | None:
    """Mirror python_directories.py's normalize() for a valid line, None for one the hub validator refuses."""
    path = line.strip()
    if not path or "\t" in path or path.startswith("/") or "\\" in path or ".." in path.split("/"):
        return None
    return posixpath.normpath(path)


def python_directories_caller_findings(run: Run, path: str) -> list[Finding]:
    """DRIFT where a caller read at interface fidelity declares a `python-directories` input other than the registry's own."""
    text, entry = run.content.get(path), run.entry
    if (
        path not in PYTHON_DIRECTORIES_CALLERS
        or text is None
        or _fidelity(run, path)[1] != "interface"
    ):
        return []
    jobs, hub = job_nodes(text), hub_slug(run)
    callers = {
        k for k, job in jobs.items() if "validate-task.yml" in job_hub_tasks(job, hub, run.hub)
    }
    others = sorted(callers - {"validate"})
    unread: list[Finding] = []
    if others:
        unread = [
            (
                "DRIFT",
                (
                    f"python-directories: {path} calls the hub's validate-task.yml from "
                    f"{'job' if len(others) == 1 else 'jobs'} {', '.join(others)}, and only the job "
                    "keyed 'validate' has its python-directories input compared against the registry."
                ),
            )
        ]
    if "validate" not in callers:
        return unread
    node = _mapping(_mapping(jobs["validate"]).get("with")).get("python-directories")
    declared_text = "" if node is None else _scalar_text(_plain(node)) or ""
    declared = sorted(
        {d for d in map(normalize_declared_python_directory, declared_text.splitlines()) if d}
    )
    registry = sorted(python_directories_of(entry))
    if declared == registry:
        return unread
    return unread + [
        (
            "DRIFT",
            (
                f"python-directories: {path} validate job passes {declared or 'none'}, registry "
                f"declares {registry or 'none'}"
            ),
        )
    ]


WORKFLOW_MODEL_CALLER = ".github/workflows/test-pull-request.yml"


def workflow_model_caller_findings(
    path: str, text: str, model: object, hub: str, is_hub: bool
) -> list[Finding]:
    """DRIFT where a caller's `workflow-model` input to the hub's validate-task.yml disagrees with the registry's workflow model.

    The input defaults to release, so a release caller may omit it, while an operational one must name itself.
    `hub` and `is_hub` say which calls reach the hub task, per job_hub_tasks.
    """
    if path != WORKFLOW_MODEL_CALLER:
        return []
    validate_job = job_nodes(text).get("validate")
    if "validate-task.yml" not in job_hub_tasks(validate_job, hub, is_hub):
        return []
    node = _mapping(_mapping(validate_job).get("with")).get("workflow-model")
    declared = None if node is None else _scalar_text(_plain(node))
    structured = node is not None and declared is None
    allowed = {"operational"} if model == "operational" else {None, "release"}
    if declared in allowed and not structured:
        return []
    if structured:
        passed = "a mapping or a sequence"
    else:
        passed = "none" if declared is None else repr(declared)
    return [
        ("DRIFT", f"workflow-model: {path} validate job passes {passed}, registry declares {model}")
    ]


CONCURRENCY_CALLERS = {
    ".github/workflows/publish-release.yml": "${{ github.workflow }}-${{ github.ref }}",
    ".github/workflows/merge-bot-pull-request.yml": (
        "${{ github.workflow }}-${{ github.event.pull_request.number }}"
    ),
}
_RUN_ID_SUFFIX = re.compile(
    r"^\$\{\{github\.event_name=='push'&&\(github\.ref!='refs/heads/main'\|\|\((?:github\.actor!='ptr727-codegen\[bot\]'&&github\.actor!='dependabot\[bot\]'"
    r"|github\.actor!='dependabot\[bot\]'&&github\.actor!='ptr727-codegen\[bot\]')\)\)"
    r"&&format\('-\{0\}',github\.run_id\)\|\|''\}\}$"
)
_SCHEDULE_RUN_ID_SUFFIX = "${{github.event_name=='schedule'&&format('-{0}',github.run_id)||''}}"
_DISPATCH_TEST = "github.event_name=='workflow_dispatch'"
_EXPRESSION_SPACE = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")


def _strip_unquoted_space(value: str) -> str:
    """Whitespace removed except inside single-quoted strings, so `'a b'` stays distinct from `'ab'`."""
    parts = value.split("'")
    return "'".join(
        re.sub(r"\s+", "", part) if i % 2 == 0 else part for i, part in enumerate(parts)
    )


def _tight(value: str) -> str:
    return _EXPRESSION_SPACE.sub(lambda m: "${{" + m.group(1) + "}}", value)


def _scalar_text(value: object) -> str | None:
    """A YAML scalar as the string GitHub reads, or None for a mapping or a sequence."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (dict, list)):
        return None
    return "" if value is None else str(value)


def _schedule_never_publishes(doc: dict[Any, Any]) -> bool:
    """True where `on:` admits a `schedule` and no `push`, and every build-release-task.yml job requires a dispatch."""
    triggers = workflow_events(doc)
    if "schedule" not in triggers or "push" in triggers:
        return False
    release_jobs = 0
    for job in (doc.get("jobs") or {}).values():
        if not isinstance(job, dict) or "build-release-task.yml" not in str(job.get("uses", "")):
            continue
        release_jobs += 1
        tight = _strip_unquoted_space(_scalar_text(job.get("if")) or "")
        if tight.startswith("${{") and tight.endswith("}}"):
            tight = tight[3:-2]
        conjuncts = {term.strip("()") for term in tight.split("&&")}
        if "||" in tight or "!(" in tight or _DISPATCH_TEST not in conjuncts:
            return False
    return release_jobs > 0


def concurrency_caller_findings(run: Run, path: str) -> list[Finding]:
    """DRIFT where the publisher or the merge-bot, read at interface fidelity, declares a concurrency group other than the one WORKFLOW.md pins."""
    base, text = CONCURRENCY_CALLERS.get(path), run.content.get(path)
    if base is None or text is None or _fidelity(run, path)[1] != "interface":
        return []
    unreadable = [
        (
            "DRIFT",
            f"concurrency: {path} writes its concurrency in a shape the audit cannot read. Give it a mapping whose group and cancel-in-progress are scalars, or a group scalar alone.",
        )
    ]
    doc, parsed = _yaml(text)
    if not parsed:
        return []
    if not isinstance(doc, dict):
        return unreadable
    concurrency: object = doc.get("concurrency")
    if concurrency is None:
        msg = f"concurrency: {path} declares no workflow-level concurrency, expected group '{base}'"
        return [("DRIFT", msg)]
    raw_cancel: object = (
        concurrency.get("cancel-in-progress") if isinstance(concurrency, dict) else None
    )
    group = _scalar_text(concurrency.get("group") if isinstance(concurrency, dict) else concurrency)
    cancel = None if raw_cancel is None else _scalar_text(raw_cancel)
    if group is None or (raw_cancel is not None and cancel is None):
        return unreadable
    findings: list[Finding] = []
    if not group:
        findings.append(("DRIFT", f"concurrency: {path} reads no group value, expected '{base}'"))
    else:
        tight_group, tight_base = _tight(group), _tight(base)
        suffix = tight_group[len(tight_base) :] if tight_group.startswith(tight_base) else None
        tight_suffix = _strip_unquoted_space(suffix) if suffix else ""
        publisher = path.endswith("publish-release.yml")
        schedule_suffix = publisher and tight_suffix == _SCHEDULE_RUN_ID_SUFFIX
        suffix_ok = suffix is not None and (
            suffix == ""
            or (publisher and bool(_RUN_ID_SUFFIX.match(tight_suffix)))
            or (schedule_suffix and _schedule_never_publishes(doc))
        )
        if not suffix_ok and schedule_suffix:
            msg = f"concurrency: {path} gives a schedule its own group, but the audit cannot read its schedule as never publishing. That needs an on: with no push trigger, and github.event_name == 'workflow_dispatch' as a top-level conjunct of each build-release-task.yml job's if:, an if: holding no || or negated group."
            findings.append(("DRIFT", msg))
        elif not suffix_ok:
            findings.append(("DRIFT", f"concurrency: {path} group is '{group}', expected '{base}'"))
    if cancel is not None and _tight(cancel).lower() not in ("false", "${{false}}"):
        findings.append(
            ("DRIFT", f"concurrency: {path} sets cancel-in-progress to '{cancel}', expected false")
        )
    return findings


@functools.lru_cache(
    maxsize=1024
)  # bounded; the keys that recur across repos are the canonical and its history
def _hash_normalized(norm_text: str) -> str:
    return hashlib.sha256(norm_text.encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    # Cache on the normalized form, not raw text, so EOL-only variants (CRLF vs LF) share one entry.
    return _hash_normalized(normalize(text))


def matches_past(
    text: str, past_texts: Iterable[str | None], key: Callable[[str], str] = content_hash
) -> bool:
    """Whether `text` equals any past text under `key`.

    A None, such as a section absent from an old revision, matches nothing.
    """
    wanted = key(text)
    return any(past is not None and key(past) == wanted for past in past_texts)


def matches_hub_history(down_text: str, rel_path: str) -> bool:
    """Whether a downstream copy matches any past hub revision of rel_path, line endings aside.

    Only line endings are normalized. A copy differing in an action pin or a `needs:` list goes to
    the maintainer rather than to a deletion. A Dependabot bump and a repository edit look alike here.
    """
    return matches_past(down_text, git_file_history(rel_path), normalize_line_endings)


def classify_verbatim(
    down_text: str, canon_text: str, past_texts: Iterable[str | None]
) -> str | None:
    """None if the copy matches the current canonical, 'stale' if it matches a past hub revision, else 'modified'."""
    if content_hash(down_text) == content_hash(canon_text):
        return None
    return "stale" if matches_past(down_text, past_texts) else "modified"


class ShallowCloneError(RuntimeError):
    """The hub checkout is a shallow clone, a hub-local condition rather than a repo finding."""


@functools.cache
def _require_full_history(root: pathlib.Path) -> None:
    """Raise when `root` is a shallow clone, since every history read there is silently wrong."""
    probe = subprocess.run(
        ["git", "rev-parse", "--git-path", "shallow"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=root,
        check=False,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        return
    if (pathlib.Path(root) / probe.stdout.strip()).exists():
        raise ShallowCloneError(
            f"the hub checkout at {root} is a shallow clone, so the stale-vs-modified "
            "classification and the intent staleness advisory would be wrong. "
            "Run `git fetch --unshallow origin` in that checkout."
        )


@functools.cache
def _hub_main_fetch() -> tuple[str, None] | tuple[None, str]:
    """`(sha, error)` for the hub's own `main`, fetched fresh from `origin` once per run."""
    return audit_develop.fetch(ROOT, "main")


def _hub_main_rev() -> str:
    """The hub's own `main` as a commit SHA, raising on every read once its fetch failed.

    The failure is cached with the result, so a retry never reads a `main` the run stamp called unknown.
    """
    sha, error = _hub_main_fetch()
    if sha is None:
        raise RuntimeError(error)
    return sha


def short_rev(rev: str) -> str:
    """The hub's abbreviated SHA for `rev`, or "unknown" where git cannot resolve it."""
    r = subprocess.run(
        ["git", "rev-parse", "--short", rev],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "unknown"


# The working-tree paths this audit reads, so a change anywhere else leaves its stamp clean.
AUDIT_READS = ("registry", "repo-config", "scripts", "spec")


def hub_head(paths: Iterable[str] = AUDIT_READS) -> str:
    """The checkout's short HEAD, with a `-dirty` suffix where the working tree under `paths` differs from it."""
    head = short_rev("HEAD")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *paths],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return f"{head}-dirty" if head != "unknown" and status.stdout.strip() else head


def hub_stamp() -> str:
    """The run stamp's hub field, `hub_head()`, then `| main <sha>` where `_hub_main_rev()` differs from it.

    The canonicals, their history, and the tracked paths come from `main`, and every other read comes from the working tree.
    A carried copy equal to the hub's develop tip instead is an advisory, so the stamp names no develop commit.
    """
    head = hub_head()
    try:
        main = short_rev(_hub_main_rev())
    except RuntimeError:
        main = "unknown"
    return head if main == head != "unknown" else f"{head} | main {main}"


@functools.cache
def _git_revisions(rel_path: str, rev: str | None = None) -> list[Revision]:
    """Every commit that touched rel_path in the hub's history, newest first, as (date, sha, text).

    `text` is None where rel_path is absent or not a regular file at that revision, and any other git failure raises.
    """
    _require_full_history(ROOT)
    walk_rev = _hub_main_rev() if rev is None else rev
    r = subprocess.run(
        ["git", "log", "--format=%cI %H", walk_rev, "--", rel_path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if r.returncode != 0:
        # A real command failure must not read as no history.
        raise RuntimeError(f"git log failed for {rel_path}: {r.stderr.strip()}")
    if not r.stdout.strip():
        return []
    out: list[Revision] = []
    for line in r.stdout.splitlines():
        date, sha = line.split(" ", 1)
        blob, why = audit_develop.tree_blob(ROOT, sha, rel_path)
        if blob is None and why and why.startswith("unreadable"):
            raise RuntimeError(f"git ls-tree failed for {sha}:{rel_path}: {why}")
        if blob is None:
            out.append((date, sha, None))
            continue
        # Decode as UTF-8 with replacement to match the downstream and canonical reads.
        s = subprocess.run(
            ["git", "show", f"{sha}:{rel_path}"],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if s.returncode != 0:
            raise RuntimeError(f"git show failed for {sha}:{rel_path}: {s.stderr.strip()}")
        out.append((date, sha, s.stdout))
    return out


def git_file_history(rel_path: str) -> list[str]:
    """Every past revision's content of a hub-tracked file (to tell a stale copy from a modified one)."""
    return [text for _, _, text in _git_revisions(rel_path) if text is not None]


def canonical_current_text(rel_path: str) -> str | None:
    """The hub's current canonical content of rel_path, from the same history read the stale check uses.

    None if rel_path has no history at `main`, or its newest revision has no file content.
    """
    revisions = _git_revisions(rel_path)
    return revisions[0][2] if revisions else None


def _last_effective_change(revisions: Sequence[Revision]) -> tuple[str, str] | None:
    """The (date, sha) of the newest revision whose content differs from its predecessor after normalize().

    `revisions` is newest-first (date, sha, text) triples, and an empty list returns None.
    The oldest revision answers where every later one is normalized churn, and a None text counts as a change.
    Each entry is taken as its neighbor's parent, which holds for the hub's forward-only, squash-merged history.
    """
    for i, (date, sha, text) in enumerate(revisions):
        if i + 1 == len(revisions):
            return date, sha
        older_text = revisions[i + 1][2]
        if text is None or older_text is None or normalize(text) != normalize(older_text):
            return date, sha
    return None


@functools.cache
def git_blob_in_file_history(rel_path: str, blob_sha: str, rev: str | None = None) -> bool:
    """Whether a blob occurred in a path's hub history."""
    _require_full_history(ROOT)
    walk_rev = _hub_main_rev() if rev is None else rev
    result = subprocess.run(
        ["git", "log", "--format=%H", f"--find-object={blob_sha}", walk_rev, "--", rel_path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


@functools.cache
def hub_last_change(rel_path: str, anchor: str | None = None) -> tuple[str, str] | None:
    """The hub's most recent EFFECTIVE change to rel_path, as (iso_date, short_sha), or None if untracked.

    With `anchor`, each revision is narrowed to the region that anchor names, so an edit elsewhere
    in the file does not date it. A revision lacking the region counts as a change, so the region
    dates from when it appeared. An anchor naming no heading in the current canonical dates the
    whole file.
    """
    revisions = _git_revisions(rel_path)
    current = revisions[0][2] if revisions else None
    if anchor and current is not None and extract_anchored(current, anchor) is not None:
        revisions = [
            (d, s, None if t is None else extract_anchored(t, anchor)) for d, s, t in revisions
        ]
    change = _last_effective_change(revisions)
    if change is None:
        return None
    date, sha = change
    return date, sha[:7]


def intent_ref(item: Json, path: str) -> tuple[str, str | None]:
    """`(canonical, anchor)`: the hub path an intent unit's copy is judged against, and its intentRef's `#anchor` or None."""
    # Validation in spec/validate.py shape-checks these fields, but this engine runs standalone and does not invoke it first.
    ref: object = item.get("reference")
    if isinstance(ref, str) and ref:
        return ref, None
    intent: object = item.get("intentRef")
    if isinstance(intent, str) and intent:
        canonical, _, anchor = intent.partition("#")
        if canonical:
            return canonical, anchor or None
    return path, None


def read_baseline_file(slug: str, ref: str, path: str) -> Any:
    """A baseline file's contents response at `ref`, a branch or a commit, or None where it is absent."""
    return gh(f"repos/{slug}/contents/{path}?ref={ref}", ok404=True)


def baseline_file_findings(
    slug: str, ground: str, path: str, item: Json | None, ref: str | None = None
) -> tuple[Any, str | None, list[Finding]]:
    """Read one baseline file, returning `(content, text, findings)` for what reading it alone owes.

    `text` is None where the API returned no inline content, and an empty file is an empty string.
    It is read at `ref`, the audited head commit, where one is given, and a finding still names the
    `ground` branch.
    """
    content: Json | None = read_baseline_file(slug, ref or ground, path)
    fid = item.get("fidelity") if item else "presence"
    if content is None:
        if fid == "interface":
            return (
                None,
                None,
                [("DRIFT", f"interface: {path} absent on {ground}, cannot verify its contract")],
            )
        return (
            None,
            None,
            [("LETTER", f"file: {path} absent on {ground} (verify intent per AUDIT.md section 7)")],
        )
    return content, contents_text(content), []


fleet_owned_differences = validate.fleet_owned_differences


def intent_trail(
    slug: str, ref: str, path: str, item: Json, down_text: str | None, verbatim: Iterable[str] = ()
) -> Trail | None:
    """`(canonical, (repo_date, hub_date, hub_sha), differences, replaced)` where a copy possibly trails its intent canonical, else None.

    A copy trails where its last change is older than the canonical's, or where it holds lines the
    canonical has since replaced, which `replaced` lists. That list stays empty for a canonical that is
    a section of a rule document, which no copy holds. Its `verbatim` sections are left to their own check. A copy content-identical to the canonical, or to the hub's own file at `path` where
    the unit names no `reference`, is current.
    A `repoOwnedKeys` unit's copy is judged by its fleet-owned values instead, whatever the dates read.
    `differences` names each leaf that copy differs at, an added leaf inside a canonical object included.
    It is None for a copy judged by date.
    `ref` is the branch or commit its last change is looked up from.
    """
    canonical_rel, anchor = intent_ref(item, path)
    hub_change = hub_last_change(canonical_rel, anchor)
    if hub_change is None:
        return None
    differences = None
    if down_text is not None:
        for rel in (canonical_rel, None if item.get("reference") else path):
            canon_text = canonical_current_text(rel) if rel else None
            if canon_text is not None and content_hash(down_text) == content_hash(canon_text):
                return None
        differences = fleet_owned_differences(
            item, canonical_current_text(canonical_rel), down_text
        )
        if differences == []:
            return None
    replaced: list[str] = []
    if down_text is not None and not anchor and not item.get("repoOwnedKeys"):
        replaced = audit_replaced.held_lines(down_text, [canonical_rel], _git_revisions, verbatim)
    commits: list[Json] | None = gh(f"repos/{slug}/commits?path={path}&sha={ref}&per_page=1")
    if not commits:
        return None
    repo_date: str = commits[0]["commit"]["committer"]["date"]
    hub_date, hub_sha = hub_change
    current = datetime.fromisoformat(hub_date) <= datetime.fromisoformat(repo_date)
    if differences is None and current and not replaced:
        return None
    return canonical_rel, (None if current else repo_date, hub_date, hub_sha), differences, replaced


INTENT_ID = "files.intent"
INTENT_ACK = re.compile(r"`([^`@]+)@([0-9a-f]{7,40})`")


def intent_findings(entry: Json, ground: str, trails: Mapping[str, Trail]) -> list[Finding]:
    """The intent advisory over `trails`, `{path: (canonical, (repo_date, hub_date, hub_sha), differences, replaced)}`.

    A driftNote naming (files.intent) acknowledges a copy verified against the canonical change the
    advisory cites, as `` `<path>@<sha>` ``. It clears that copy until the canonical changes again.
    """
    out, spanned = spanned_notes(entry, INTENT_ID, INTENT_ACK, "`<path>@<sha>` acknowledgement")

    def cited(ack: str) -> str:
        path, _, sha = ack.rpartition("@")
        return f"{path}@{sha[:7]}"

    stale, acked = audit_dependabot.stale_exemptions(
        [[f"{path}@{sha}" for path, sha in pairs] for pairs in spanned],
        {f"{path}@{change[2]}" for path, (_, change, *_) in trails.items()},
        INTENT_ID,
        "copy(ies) the advisory",
        cited,
        ack="does not report at that sha. Re-verify each against the change it now cites, or drop it",
    )
    for path, trail in sorted(trails.items()):
        canonical_rel, (repo_date, hub_date, hub_sha), differences, replaced = trail
        if f"{path}@{hub_sha}" in acked:
            continue
        since = f"{hub_date} ({hub_sha})"
        if differences:
            why = f"on {ground} differs from the intent canonical {canonical_rel} at {', '.join(differences)}, which last changed at {since}"
        elif repo_date is None:
            why = f"on {ground} holds text the hub replaced in {canonical_rel}, which last changed at {since}"
        else:
            why = f"last changed {repo_date} on {ground}, and the intent canonical {canonical_rel} changed later at {since} - the copy possibly trails the hub"
        text = f"intent: {path} {why}, verify intent per AUDIT.md section 7"
        if replaced:
            held = audit_dependabot.capped_paths([quote_note(ln) for ln in replaced], 3)
            text += f". It holds {len(replaced)} line(s) the hub has since replaced: {held}"
        out.append(("DRIFT", text))
    return out + stale


def _develop_matches(
    canonical_rel: str, text: str | None, extract: TextReader | None = None
) -> bool:
    """True where text, already reduced to its region, equals the develop tip's canonical or that canonical's region."""
    develop_text = audit_develop.text(ROOT, canonical_rel)
    if develop_text is not None and extract is not None:
        develop_text = extract(develop_text)
    if text is None or develop_text is None:
        return False
    return content_hash(text) == content_hash(develop_text)


def _stale_verbatim(label: str) -> list[Finding]:
    msg = f"verbatim: {label} matches a past hub revision, not the current canonical - the base advanced, re-vendor it"
    return [("DRIFT", msg)]


def _modified_verbatim(label: str) -> list[Finding]:
    msg = f"verbatim: {label} differs from the canonical and matches no past hub revision - the repo modified fixed content, review it"
    return [("DRIFT", msg)]


def check_verbatim(
    label: str,
    down_text: str,
    canonical_rel: str,
    extract: TextReader | None = None,
    former_rels: Iterable[str] = (),
) -> list[Finding]:
    """Compare a copy, or the region `extract` returns, against the hub canonical, classifying a mismatch.

    Each of `former_rels` is a path the canonical had before a rename, whose revisions count as past ones too.
    """
    # Current text and history read the same _git_revisions() call, so a copy matching main cannot mismatch its own history.
    main_text = canonical_current_text(canonical_rel)
    past = [text for rel in (canonical_rel, *former_rels) for text in git_file_history(rel)]
    region = down_text if extract is None else extract(down_text)
    canon_text = main_text if extract is None or main_text is None else extract(main_text)
    history = past if extract is None else [extract(t) for t in past]
    if canon_text is None:
        if _develop_matches(canonical_rel, region, extract) and region is not None:
            if matches_past(region, history):
                return _stale_verbatim(label)
            return [audit_develop.advisory(label)]
        if main_text is None:
            msg = f"verbatim: {label} canonical {canonical_rel} is unreadable from the hub (spec error?)"
            return [("DRIFT", msg)]
        return [("DRIFT", f"verbatim: {label} region absent in the canonical (spec error?)")]
    if region is None:
        return [("DRIFT", f"verbatim: {label} region absent downstream, cannot compare")]
    verdict = classify_verbatim(region, canon_text, history)
    if verdict is None:
        return []
    if verdict == "stale":
        return _stale_verbatim(label)
    if _develop_matches(canonical_rel, region, extract):
        return [audit_develop.advisory(label)]
    return _modified_verbatim(label)


def classify_branch_drift(
    base: Mapping[str, str | None],
    main: Mapping[str, str | None],
    develop: Mapping[str, str | None],
) -> tuple[list[str], list[str]]:
    """`(behind, diverged)` paths main changed since the merge-base, from {path: object-sha} maps of the three trees."""
    changed_on_main = {p for p in set(base) | set(main) if base.get(p) != main.get(p)}
    differ = [p for p in changed_on_main if main.get(p) != develop.get(p)]
    behind = sorted(p for p in differ if develop.get(p) == base.get(p))
    diverged = sorted(p for p in differ if develop.get(p) != base.get(p))
    return behind, diverged


@functools.cache
def registered_checks() -> tuple[Json, ...]:
    """spec/checks.json's checks, in the order the audit runs them."""
    return tuple(load("spec/checks.json")["checks"])


def check_function(check: Json) -> functools.partial[list[Finding]]:
    """The callable a registered check names, resolved as spec/checks.json's description states, its helpers bound.

    A module or function that does not resolve raises here, and spec/validate.py refuses that registry first.
    """
    module, name = validate.check_callable(check)
    function: Callable[..., list[Finding]] = (
        globals() if module == "audit" else vars(importlib.import_module(module))
    )[name]
    return functools.partial(
        function, **{helper: globals()[helper] for helper in check.get("helpers", ())}
    )


@dataclass
class Run:
    """One repository's audit: what every registered check reads, and the findings so far."""

    entry: Json
    spec: Json
    slug: str
    ground: str
    live: Json
    main: Any
    develop: Any
    head: Any = None
    findings: list[Finding] = field(default_factory=list)
    content: dict[str, str | None] = field(default_factory=dict)
    projects: dict[str, str | None] = field(default_factory=dict)

    @functools.cached_property
    def hub(self) -> bool:
        return self.entry.get("name") == hub_repo_name()

    @functools.cached_property
    def sel(self) -> set[str]:
        return repo_selectors(self.entry)

    @functools.cached_property
    def blobs(self) -> dict[str, tuple[Any, Any]] | None:
        return repo_tree_blobs(self.slug, self.head)

    @functools.cached_property
    def entries(self) -> dict[str, Any] | None:
        return blob_field(self.blobs, 0)

    @functools.cached_property
    def tree(self) -> set[str] | None:
        return None if self.entries is None else set(self.entries)

    @functools.cached_property
    def coverage_types(self) -> list[str]:
        return coverage_types(self.spec["secrets"], self.entry, self.tree, self.read_project)

    @functools.cached_property
    def blob_text(self) -> TextReader:
        return blob_reader(self.blobs or {}, lambda sha: gh(f"repos/{self.slug}/git/blobs/{sha}"))

    def read_project(self, path: str) -> str | None:
        """A C# project's text at the blob the tree listing named, read once per run, for the coverage detection."""
        if path not in self.projects:
            self.projects[path] = self.blob_text(path)
        return self.projects[path]

    @functools.cached_property
    def baseline(self) -> dict[str, tuple[Json | None, set[str], set[str]]]:
        """`{path: (item, sections, verbatim sections)}` for each baseline file applying here, in manifest order."""
        out: dict[str, tuple[Json | None, set[str], set[str]]] = {}
        baseline: list[Json] = self.spec["files"]["baseline"]
        for item in baseline:
            path: str = item["path"]
            if not applies(item.get("appliesTo", "*"), self.sel):
                continue
            if path == ".codecov.yml" and not self.coverage_types:
                continue
            prior, needed, verbatim = out.get(path, (None, set(), set()))
            needed |= set(required_sections(item, self.sel))
            verbatim |= set(verbatim_sections(item, self.sel))
            fidelity = item.get("fidelity") in ("interface", "verbatim", "intent")
            out[path] = (item if fidelity else prior, needed, verbatim)
        return out

    @property
    def docs(self) -> dict[str, str]:
        """README.md and HISTORY.md as read, for the checks that compare them."""
        return {
            p: text
            for p in ("README.md", "HISTORY.md")
            if (text := self.content.get(p)) is not None
        }

    @property
    def ref(self) -> str:
        """The head commit the tree was listed at, so a push landing mid-run cannot split the file reads across two commits."""
        sha: str = self.head["commit"]["sha"]
        return sha

    def read_text(self, path: str) -> str | None:
        url = f"repos/{self.slug}/contents/{urllib.parse.quote(path)}?ref={self.ref}"
        return contents_text(gh(url))

    def branch_workflow(self, branch: str) -> str | None:
        """The pull request workflow's text at `branch`'s head, None where the branch or the file is absent."""
        head = {"main": self.main, "develop": self.develop}.get(branch)
        sha: str | None = head and head["commit"]["sha"]
        return sha and contents_text(read_baseline_file(self.slug, sha, WORKFLOW_MODEL_CALLER))

    def unread(self, family: str, path: str, purpose: str) -> Finding:
        return (
            "DRIFT",
            f"{family}: could not read {path} content on {self.ground} to {purpose} (no inline content returned); verify by hand",
        )


def audit_repo(entry: Json, spec: Json, branch: str | None = None) -> tuple[list[Finding], str]:
    """Run every registered check against one repository, returning `(findings, audited sha)`."""
    slug = repo_slug(entry)
    try:
        live: Json = gh(f"repos/{slug}")
    except RuntimeError as e:
        return [("ERROR", str(e))], ""
    run = Run(
        entry,
        spec,
        slug,
        ground_branch_of(entry, branch, spec["registry"].get("defaults", {})),
        live,
        gh(f"repos/{slug}/branches/main", ok404=True),
        gh(f"repos/{slug}/branches/develop", ok404=True),
    )
    run.head = {"main": run.main, "develop": run.develop}.get(run.ground)
    if run.head is None:
        run.head = gh(f"repos/{slug}/branches/{run.ground}", ok404=True)
    checks = [c for c in registered_checks() if c["hub"] or not run.hub]
    if run.head is None:
        # Every content read would 404, so only what needs none runs.
        for check in checks:
            if not check.get("ground", True):
                run.findings += check_function(check)(run)
        missing = (
            f"branch: ground-truth branch {run.ground} does not exist, so nothing could be read"
        )
        return run.findings + [("ERROR", missing)], ""
    for i, check in enumerate(checks):
        if check["scope"] == "repo":
            run.findings += check_function(check)(run)
        elif i == 0 or checks[i - 1]["scope"] == "repo":
            stage = list(itertools.takewhile(lambda c: c["scope"] != "repo", checks[i:]))
            for path in run.baseline:
                for each in stage:
                    if each["scope"] == "baseline" or path in run.content:
                        run.findings += check_function(each)(run, path)
    return run.findings, run.head.get("commit", {}).get("sha", "")


def check_branch_facts(run: Run) -> list[Finding]:
    findings = [] if run.main is not None else [("DEFECT", "branch: main does not exist")]
    if bool(run.entry.get("hasDevelop")) != (run.develop is not None):
        state = "exists" if run.develop is not None else "is absent"
        findings.append(
            ("DRIFT", f"registry: hasDevelop={run.entry.get('hasDevelop')} but develop {state}")
        )
    return findings


def check_branch_drift(run: Run) -> list[Finding]:
    """Main-side changes develop lacks, split by direction, from the merge-base tree rather than the capped compare."""
    if run.main is None or run.develop is None:
        return []
    if (
        run.main["commit"]["commit"]["tree"]["sha"]
        == run.develop["commit"]["commit"]["tree"]["sha"]
    ):
        return []
    cmp: Json | None = gh(f"repos/{run.slug}/compare/develop...main", ok404=True)
    if not cmp or not cmp.get("files"):
        return []
    shas: dict[str, str] = {
        "base": cmp["merge_base_commit"]["commit"]["tree"]["sha"],
        "develop": run.develop["commit"]["commit"]["tree"]["sha"],
        "main": run.main["commit"]["commit"]["tree"]["sha"],
    }
    trees: dict[str, Any] = {
        k: gh(f"repos/{run.slug}/git/trees/{sha}?recursive=1") for k, sha in shas.items()
    }
    if not all(isinstance(t, dict) for t in trees.values()) or any(
        t.get("truncated") for t in trees.values()
    ):
        msg = f"branch: {len(cmp['files'])}+ path(s) differ between main and develop (forward-sync or reconciliation may be needed; tree unavailable or too large to classify direction)"
        return [("DRIFT", msg)]
    objs: dict[str, dict[str, str | None]] = {
        name: {e["path"]: e["sha"] for e in t["tree"] if e["type"] in ("blob", "commit")}
        for name, t in trees.items()
    }
    behind, diverged = classify_branch_drift(objs["base"], objs["main"], objs["develop"])
    behind_why = "main-side path change(s) develop is behind on (forward-sync needed)"
    diverged_why = "path(s) changed on both main and develop since the merge-base - reconcile before promoting (develop may already supersede main)"
    return [
        (
            "DRIFT",
            f"branch: {len(paths)} {why}: {', '.join(paths[:8])}{' ...' if len(paths) > 8 else ''}",
        )
        for paths, why in ((behind, behind_why), (diverged, diverged_why))
        if paths
    ]


def check_settings_general(run: Run) -> list[Finding]:
    expected: Json = dict(run.spec["settings"])
    expected["has_discussions"] = (
        not run.live.get("private", True) and run.entry.get("publicInteraction") == "community"
    )
    # Only a public repository has outside accounts, so configure.sh sets this on no private one.
    if not run.live.get("private", True):
        expected["pull_request_creation_policy"] = "collaborators_only"
    findings = [
        ("DEFECT", f"settings: {key} live={run.live.get(key)} expected={expected[key]}")
        for key in SETTINGS_KEYS + ["has_discussions", "pull_request_creation_policy"]
        if key in expected and run.live.get(key) != expected[key]
    ]
    if run.main is not None and run.live.get("default_branch") != "main":
        wrong = f"settings: default_branch is {run.live.get('default_branch')}, expected main"
        findings.append(("DEFECT", wrong))
    return findings


def expected_rulesets(
    registry_data: Json, entry: Json, model: Any
) -> tuple[dict[str, str], dict[str, Json]]:
    """Each branch's source payload path and the payload `entry` should carry, as configure.sh composes it."""
    policy = validate.agent_policy_module()
    config = ROOT / "repo-config"
    sources: dict[str, pathlib.Path] = policy.ruleset_sources(model, config)
    paths = {branch: path.relative_to(ROOT).as_posix() for branch, path in sources.items()}
    return paths, policy.rulesets(registry_data, entry["name"], model, config)


def stale_pull_request_check(
    entry: Json, sources: Mapping[str, str], read: TextReader
) -> list[Finding]:
    """DRIFT where `pullRequestCheck: false` drops a check each branch's source payload requires, and `read` finds it posted."""
    if entry.get("pullRequestCheck") is not False:
        return []
    gated: dict[str, list[str]] = {
        branch: [
            check["context"]
            for rule in load(path)["rules"]
            if rule.get("type") == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
        ]
        for branch, path in sources.items()
    }
    gated = {branch: names for branch, names in gated.items() if names}
    for branch, names in gated.items():
        text = read(branch)
        if text is None or not all(posts_check(text, name, branch) for name in names):
            return []
    if not gated:
        return []
    checks = ", ".join(sorted({f"'{name}'" for names in gated.values() for name in names}))
    stale = f"registry: pullRequestCheck is false, yet {WORKFLOW_MODEL_CALLER} on {' and '.join(gated)} posts {checks} on a pull request run. Drop the field and apply the rulesets again, so they require the check"
    return [("DRIFT", stale)]


def check_rulesets_payload(run: Run) -> list[Finding]:
    sources, expect = expected_rulesets(
        run.spec["registry"], run.entry, run.entry.get("workflowModel")
    )
    # A repo with no rulesets returns an empty list, so a 404 is a failed call and raises.
    live_list: list[Json] = gh(f"repos/{run.slug}/rulesets?per_page=100") or []
    findings: list[Finding] = []
    for name, payload in expect.items():
        ids: list[int] = [r["id"] for r in live_list if r["name"] == name]
        if not ids:
            findings.append(("DEFECT", f"ruleset: {name} missing"))
            continue
        if len(ids) > 1:
            findings.append(
                ("DRIFT", f"ruleset: {len(ids)} rulesets named {name} (resolve the duplicates)")
            )
        live_rs: Json = gh(f"repos/{run.slug}/rulesets/{ids[0]}")
        if normalize_ruleset(live_rs) != normalize_ruleset(payload):
            diverged = f"ruleset: {name} diverges from the payload configure.sh composes from {sources[name]} (normalized diff)"
            findings.append(("DEFECT", diverged))
    for stray in [r["name"] for r in live_list if r["name"] not in expect]:
        findings.append(("DRIFT", f"ruleset: stray ruleset '{stray}'"))
    return findings + stale_pull_request_check(run.entry, sources, run.branch_workflow)


def check_dependabot_ecosystems(run: Run) -> list[Finding]:
    """An ecosystem the tree implies is declared: github-actions for workflows, devcontainers for .devcontainer/ or .devcontainer.json, and pip or uv per Python directory."""
    text = contents_text(
        gh(f"repos/{run.slug}/contents/.github/dependabot.yml?ref={run.ref}", ok404=True)
    )
    if not text:
        return []
    doc, parsed = _yaml(text)
    if not parsed:
        msg = "dependabot: .github/dependabot.yml does not parse as YAML, so its ecosystems are unread"
        return [("DRIFT", msg)]
    implied: dict[str, str] = {}
    workflows: object = gh(f"repos/{run.slug}/contents/.github/workflows?ref={run.ref}", ok404=True)
    if isinstance(workflows, list) and any(
        e["name"].endswith((".yml", ".yaml")) for e in workflows
    ):
        implied["github-actions"] = ".github/workflows/ is present"
    for path in (".devcontainer", ".devcontainer.json"):
        if gh(f"repos/{run.slug}/contents/{path}?ref={run.ref}", ok404=True) is not None:
            implied["devcontainers"] = f"{path} is present"
            break
    declared = audit_dependabot.ecosystems(doc)
    findings = [
        (
            "DRIFT",
            f"dependabot: {eco} ecosystem not declared though {why}; add it for both main and develop per the fleet norm",
        )
        for eco, why in sorted(implied.items())
        if eco not in declared
    ]
    if run.tree is not None:
        found, spans = spanned_notes(run.entry, "dependabot.ecosystems", CODE_SPAN, "directory")
        findings += found + audit_dependabot.python_findings(doc, run.tree, run.read_text, spans)
    return findings


def check_files_presence(run: Run, path: str) -> list[Finding]:
    content, text, findings = baseline_file_findings(
        run.slug, run.ground, path, run.baseline[path][0], run.ref
    )
    if content is not None:
        run.content[path] = text
    return findings


def check_files_intent(run: Run) -> list[Finding]:
    trails: dict[str, Trail] = audit_replaced.reference_trails(
        run, applies, _git_revisions, hub_last_change
    )
    for path, (item, _, verbatim) in run.baseline.items():
        if path not in run.content or item is None or item.get("fidelity") != "intent":
            continue
        trail = intent_trail(run.slug, run.ref, path, item, run.content[path], verbatim)
        if trail is not None:
            trails[path] = trail
    return intent_findings(run.entry, run.ground, trails)


def _fidelity(run: Run, path: str) -> tuple[Json, str]:
    item = run.baseline[path][0] or {}
    return item, item.get("fidelity", "presence")


def check_interface_contract(run: Run, path: str) -> list[Finding]:
    item, fid = _fidelity(run, path)
    if fid != "interface":
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("interface", path, "verify its contract")]
    contract: Json = item.get("contract", {})
    return check_interface(path, contract, text, hub_slug(run), run.hub)


def check_interface_workflow_model(run: Run, path: str) -> list[Finding]:
    if _fidelity(run, path)[1] != "interface" or (text := run.content[path]) is None:
        return []
    model: object = run.entry.get("workflowModel")
    return workflow_model_caller_findings(path, text, model, hub_slug(run), run.hub)


def _job_text(job: str, text: str) -> str | None:
    return split_jobs(text).get(job)


def check_verbatim_jobs(run: Run, path: str) -> list[Finding]:
    item, fid = _fidelity(run, path)
    if fid != "interface" or (text := run.content[path]) is None:
        return []
    return [
        finding
        for job in item.get("contract", {}).get("verbatimJobs", [])
        for finding in check_verbatim(
            f"{path} job '{job}'",
            text,
            item.get("reference") or path,
            extract=functools.partial(_job_text, job),
        )
    ]


def check_verbatim_file(run: Run, path: str) -> list[Finding]:
    item, fid = _fidelity(run, path)
    if fid != "verbatim":
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("verbatim", path, "compare")]
    return check_verbatim(path, text, item.get("reference") or path)


def _sections(run: Run, path: str) -> tuple[set[str], set[str]]:
    """The sections a Markdown file owes here, `(presence, verbatim)`, empty for any other file."""
    _, needed, verbatim = run.baseline[path]
    return (needed, verbatim) if path.endswith(".md") else (set(), set())


def check_sections_presence(run: Run, path: str) -> list[Finding]:
    needed, verbatim = _sections(run, path)
    if not (needed or verbatim):
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("section", path, "verify sections")]
    present = heading_texts(text)
    return [
        (
            "DRIFT",
            f"section: '{name}' not found as a heading in {path} on {run.ground} (renamed or missing; verify intent per AUDIT.md section 7)",
        )
        for name in sorted(needed)
        if section_key(name) not in present
    ]


def check_sections_verbatim(run: Run, path: str) -> list[Finding]:
    needed, verbatim = _sections(run, path)
    if not (needed or verbatim) or (text := run.content[path]) is None:
        return []
    return [
        finding
        for name in sorted(verbatim)
        for finding in check_verbatim(
            f"{path} section '{name}'",
            text,
            path,
            extract=functools.partial(extract_section, heading=name),
        )
    ]


def check_sections_undeclared(run: Run, path: str) -> list[Finding]:
    """Advisory: an undeclared H2 is a candidate duplicate of a verbatim section, or content to relocate."""
    needed, verbatim = _sections(run, path)
    if not (needed or verbatim) or (text := run.content[path]) is None:
        return []
    if path not in UNDECLARED_HEADING_SCANNED:
        return []
    return [
        (
            "DRIFT",
            f"section: '{h}' in {path} is not a declared section - reconcile it (a duplicate of a verbatim section, or repo-specific content that moves to a topical doc), or confirm it is intentional (spec/section-model.md)",
        )
        for h in undeclared_h2_headings(text, needed | verbatim)
    ]


def check_carried_template_ref(run: Run, path: str) -> list[Finding]:
    if path not in TEMPLATE_REF_SCANNED:
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("carried", path, "scan for a coordination reference")]
    if not template_ref_outside_verbatim(text, run.baseline[path][2], hub_repo_name()):
        return []
    msg = f"carried: {path} references the template repo by name or link outside its verbatim sections (the coordination flow is machinery this repo's readers should not see; state the behavior, not the destination)"
    return [("DRIFT", msg)]


def check_carried_version_literal(run: Run, path: str) -> list[Finding]:
    if path not in VERSION_LITERAL_SCANNED:
        return []
    text = run.content[path]
    if text is None:
        return [run.unread("carried", path, "scan for a version literal")]
    # The hub is scanned whole, since its verbatim sections are the copies every repo carries.
    excised = set() if run.hub else run.baseline[path][2]
    literals = version_literals_outside_verbatim(text, excised)
    if not literals:
        return []
    msg = f"carried: {path} names a three-part version or a commit SHA, full or abbreviated ({', '.join(literals)}); name a pin by its mechanism, never its value, and write a versioning example with a placeholder such as 1.0.N (GOVERNANCE.md, Documentation Style Conventions, References)"
    return [("DRIFT", msg)]


def check_tree_readable(run: Run) -> list[Finding]:
    if run.entries is not None:
        return []
    msg = f"tree: could not read the file tree for {run.slug}@{run.ground} in full, so verbatim trees, script file names, and env and secret file names are undecided"
    return [("DRIFT", msg)]


def check_tree_verbatim(run: Run) -> list[Finding]:
    if run.entries is None:
        return []
    findings: list[Finding] = []
    for declaration in run.spec["files"].get("trees", []):
        if not applies(declaration.get("appliesTo", "*"), run.sel):
            continue
        target_root: str = declaration["target"].rstrip("/")
        source_files = hub_paths_below(declaration["source"], declaration["include"])
        target_files = {
            path.removeprefix(target_root + "/"): path
            for path in run.entries
            if path.startswith(target_root + "/")
        }
        for relative in sorted(set(source_files) - set(target_files)):
            shown = f"{target_root}/{relative}"
            if audit_develop.absent(ROOT, source_files[relative]):
                findings.append(audit_develop.removed_advisory(shown))
            else:
                findings.append(("LETTER", f"tree: {shown} is absent on {run.ground}"))
        for relative in sorted(set(source_files) & set(target_files)):
            findings.extend(
                _tree_file_findings(source_files[relative], target_files[relative], run.entries)
            )
        if declaration.get("prune"):
            for relative in sorted(set(target_files) - set(source_files)):
                blob: str | None = run.entries[target_files[relative]]
                source = f"{declaration['source'].rstrip('/')}/{relative}"
                included = tree_path_included(relative, declaration["include"])
                if included and blob and audit_develop.blob_sha(ROOT, source) == blob:
                    if git_blob_in_file_history(source, blob):
                        findings.append(_stale_tree_file(target_files[relative]))
                    else:
                        findings.append(audit_develop.added_advisory(target_files[relative]))
                else:
                    findings.append(
                        ("DRIFT", f"tree: {target_root}/{relative} is extra under a pruned target")
                    )
    return findings


def _stale_tree_file(target_path: str) -> Finding:
    return ("DRIFT", f"tree: {target_path} matches a past hub revision, not the current canonical")


def _tree_file_findings(
    source_path: str, target_path: str, entries: Mapping[str, Any]
) -> list[Finding]:
    try:
        source_sha = canonical_blob_sha(source_path)
    except OSError as exc:
        return [
            ("DRIFT", f"tree: canonical {source_path} is unreadable, comparison undecided: {exc}")
        ]
    target_sha: str | None = entries[target_path]
    if source_sha == target_sha:
        return []
    if not target_sha:
        msg = (
            f"tree: {target_path} differs but its blob identity is unreadable, comparison undecided"
        )
        return [("DRIFT", msg)]
    if git_blob_in_file_history(source_path, target_sha):
        return [_stale_tree_file(target_path)]
    if audit_develop.blob_sha(ROOT, source_path) == target_sha:
        return [audit_develop.advisory(target_path)]
    msg = f"tree: {target_path} differs from the canonical and matches no past hub revision"
    return [("DRIFT", msg)]


def check_hubonly_carried(run: Run) -> list[Finding]:
    """A hub-hosted path, or one the ledger retires, converges downstream by deletion rather than by a re-vendor."""
    if run.tree is None:
        msg = f"hub-only: could not read the file tree for {run.slug}@{run.ground} in full, so no hub-hosted file this repo carries was checked; verify by hand"
        return [("DRIFT", msg)]
    disp = gap_dispositions(run.spec)
    kept = repo_kept_paths(run.spec, run.entry["name"])
    findings: list[Finding] = []
    for path in sorted((run.tree & deletion_candidates(run.spec)) - kept):
        kind = disp.get(path, ("", ""))[0]
        if kind == "accepted":
            continue
        if kind == "retire" and path in hub_tracked(None):
            text = f"hub-only: delete this repo's {path} - the hub hosts it and no repo carries it (spec/divergences.json 'gaps' records why, and what to reach instead)"
        elif kind == "retire":
            copy = run.read_text(path)
            if copy is None:  # never read, so neither a match nor this repo's own edit is known
                findings.append(run.unread("hub-only", path, "compare it with past hub versions"))
                continue
            if matches_hub_history(copy, path):
                text = f"hub-only: delete this repo's {path} - the fleet retired it, nothing replaces it, and this copy matches a past hub version (spec/divergences.json 'gaps' records why)"
            else:
                text = f"hub-only: {path} - the fleet retired it, but this copy matches no past hub version, so report it to the maintainer rather than deleting it (spec/divergences.json 'gaps' records why)"
        elif kind:
            text = f"hub-only: {path} is undeclared in spec/files.json and this repo carries it - the ledger dispositions it '{kind}', so settle that before converging"
        else:
            text = f"hub-only: {path} is undeclared in spec/files.json and this repo carries it - read the file and triage it in spec/divergences.json 'gaps' (this repo's own content at a shared path, a carry to declare, or a hub copy to delete)"
        findings.append(("DRIFT", text))
    return findings


def check_history_mirror(run: Run) -> list[Finding]:
    """HISTORY.md opens as the README's twin, the same H1 and the same tagline (spec/readme-structure.md)."""
    if len(run.docs) < 2:
        return []
    r_title, r_intro = title_and_intro(run.docs["README.md"])
    h_title, h_intro = title_and_intro(run.docs["HISTORY.md"])
    if r_title != h_title:
        msg = f"history: HISTORY.md title '{h_title}' does not match README.md title '{r_title}' - the changelog opens as the README's twin (spec/readme-structure.md)"
        return [("LETTER", msg)]
    if tagline(r_intro) != tagline(h_intro):
        msg = "history: HISTORY.md tagline does not mirror the README tagline - copy the README's first line after the H1 (spec/readme-structure.md)"
        return [("LETTER", msg)]
    return []


def _readme(run: Run) -> str | None:
    """The README text where the README model is loaded and the README was read, else None."""
    return run.docs.get("README.md") if run.spec.get("readme") else None


def check_readme_sections(run: Run) -> list[Finding]:
    text = _readme(run)
    if text is None:
        return []
    return readme_section_findings(
        text, run.spec["readme"], run.sel, not run.live.get("private", False)
    )


def check_readme_shields(run: Run) -> list[Finding]:
    text = _readme(run)
    if text is None:
        return []
    return readme_shield_findings(text, run.spec["readme"], run.entry, run.coverage_types)


def check_readme_tools(run: Run) -> list[Finding]:
    text = _readme(run)
    if text is None or not run.spec.get("tools"):
        return []
    return third_party_tool_findings(text, run.spec["tools"])


def check_cspell_workspace(run: Run) -> list[Finding]:
    """cspell.json is the one word list, so a workspace file's own cSpell list duplicates it."""
    if gh(f"repos/{run.slug}/contents/cspell.json?ref={run.ref}", ok404=True) is None:
        return []
    findings: list[Finding] = []
    for ws_name in root_workspaces(run, gh):
        ws_text = contents_text(
            gh(f"repos/{run.slug}/contents/{ws_name}?ref={run.ref}", ok404=True)
        )
        if ws_text is None:
            msg = f"cspell: could not read {ws_name} on {run.ground} to check for a duplicated word list; verify by hand"
            findings.append(("DRIFT", msg))
        elif workspace_cspell_words(ws_text):
            msg = f"cspell: {ws_name} carries a cSpell word list while cspell.json is the single source of truth - delete the workspace copy (CODESTYLE.md Markdown and Spelling)"
            findings.append(("LETTER", msg))
    return findings


def _selftest_cases() -> int:
    """A smoke check of each helper family on constructed fixtures."""
    pr = "name: T\non: pull_request\njobs:\n  check:\n    name: Check job\n    runs-on: ubuntu-latest\n"
    contract = {"requiredJobKeys": ["check"], "requiredCheckName": "Check job"}
    hub = ("o/h", False)
    publisher = (
        "on:\n  push:\nconcurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n"
        f"  cancel-in-progress: false\njobs:\n  validate:\n    uses: o/{hub_repo_name()}/.github/workflows/validate-task.yml@x\n"
        "    with:\n      python-directories: |\n        scripts\n"
    )
    doc = "# T\n\nTagline [link](https://example.invalid).\n\n## A\n\n```\n## B\n```\n\n## C\n"
    run = Run(
        {"types": ["python"], "pythonDirectories": ["scripts"]}, {}, "o/h", "main", {}, None, None
    )
    caller = ".github/workflows/publish-release.yml"
    run.__dict__.update(
        baseline={caller: ({"fidelity": "interface"}, (), ())}, tree={".secrets/Bad.txt"}
    )
    run.content[caller] = publisher
    cases: list[tuple[str, object, object]] = [
        ("a conformant workflow", len(check_interface("wf", contract, pr, *hub)), 0),
        ("a workflow missing its job", len(check_interface("wf", contract, "jobs: {}\n", *hub)), 2),
        ("a pinned concurrency group", concurrency_caller_findings(run, caller), []),
        ("a declared python directory", python_directories_caller_findings(run, caller), []),
        (
            "a fenced heading is not a boundary",
            extract_section(doc, "A"),
            "## A\n\n```\n## B\n```\n",
        ),
        ("a stale verbatim copy", classify_verbatim("v1\n", "v2\n", ["v1\r\n"]), "stale"),
        ("a link reduced to its text", strip_md_links("[a](u) b"), "a b"),
        ("the title and intro", title_and_intro(doc)[0], "T"),
        ("an undeclared heading", undeclared_h2_headings(doc, ["a"]), ["c"]),
        ("a version literal", version_literals_outside_verbatim("uses 1.2.3\n", []), ["1.2.3"]),
        ("an env or secret file name", len(secret_stem_findings(run)), 1),
        *toc_selftest_cases(),
        ("the selftest flag", parse_args(["--selftest"]).selftest, True),
    ]
    ok = True
    for label, got, want in cases:
        ok = ok and got == want
        print(f"  {'ok  ' if got == want else 'FAIL'} {label}: got {got!r}")
    print("SELFTEST PASS" if ok else "SELFTEST FAIL")
    return 0 if ok else 1


MANUAL_HEADING = "## Manual findings"


def render_issue(
    entry: Json,
    findings: Collection[Finding],
    ground: str,
    audited_sha: str,
    run_utc: str,
    hub_sha: str,
    branch: str | None = None,
) -> tuple[str, str]:
    """A ready-to-file convergence issue (title, body) generated from one repo's audit findings.

    The body ends at the fixed MANUAL_HEADING, the one section written by hand, per AUDIT.md section 8.
    """
    name = entry["name"]
    types = ", ".join(declared_types(entry)) or "untyped"
    stamp = f"{ground}@{audited_sha[:7]}" if audited_sha else ground
    in_place = ("markdown:", "readme:")
    owned = [t for k, t in findings if k == "LETTER" and t.startswith(in_place)]
    blocking = [
        (k, t)
        for k, t in findings
        if k in ("DEFECT", "LETTER") and not (k == "LETTER" and t.startswith(in_place))
    ]
    drift = [t for k, t in findings if k == "DRIFT"] + owned
    errors = [t for k, t in findings if k == "ERROR"]
    advisory = [t for k, t in findings if k == "ADVISORY"]
    pending = [t for k, t in findings if k == "PENDING"]
    count = len(findings) - len(advisory)
    title = f"Converge {name} with the hub baseline ({count} detected finding{'' if count == 1 else 's'})"

    out: list[str] = []
    w = out.append
    # No H1, since GitHub renders the issue title as the heading.
    override = f" | branch override {branch}" if branch else ""
    flag = f"--branch {branch} " if branch else ""
    w(
        f"Generated from the hub audit of `{name}` ({types}). Run stamp `audit run {run_utc} | hub {hub_sha}{override}`, "
        f"against `@ {stamp}` (the format AUDIT.md section 8 says a derived artifact quotes). To regenerate, run "
        f"`uv run --no-project --script spec/audit.py {flag}--issue {name}` and replace only the text above `{MANUAL_HEADING}`, keeping that section as written. Findings are a point-in-time snapshot - re-run the audit before acting. "
        f"This lists what the audit mechanically detects. No check belonging to a project type in `spec/project-types.json` is run "
        f"here, and the cross-cutting dimensions are covered only in part, so the full letter and intent verdict lives in AUDIT.md section 4."
    )
    w("")
    if not count:
        w("The deterministic checks are clean - nothing to converge from them.")
        w("")
    if blocking:
        w("## Must fix")
        w("")
        w("A missing carried file, or a broken workflow contract.")
        w("")
        for k, t in blocking:
            w(f"- **{k}** {t}")
        w("")
    if drift:
        w("## Converge")
        w("")
        w(
            "Divergences from the hub canonical. A `verbatim:` file or section re-vendors the current hub copy "
            "byte-for-byte (a `section` re-vendors just that one `## heading` block). An `interface:` item must "
            "honor the named workflow contract. A stale-but-present copy is re-vendored. A `hub-only:` item reading "
            "`delete this repo's` is the opposite remedy, so the copy here is deleted once its ledger reason is "
            "read, or once the registry entry is confirmed right where the item names a selector. The hub's "
            "copy is reached instead only where the item says the hub hosts it. Any other "
            "`hub-only:` item is triaged per AUDIT.md before anything is deleted. A genuinely repo-specific "
            "difference is judged by meaning per AUDIT.md. A `markdown:` or `readme:` item is a repo-owned README, "
            "Markdown, or workspace letter fixed in place, with nothing to re-vendor."
        )
        w("")
        for t in drift:
            w(f"- {t}")
        w("")
    if pending:
        w(f"## Pending adoption\n\n{audit_contract.PENDING_NOTE}\n")
        out.extend([f"- {t}" for t in pending] + [""])
    if advisory:
        w("## Advisory\n\nNot counted as findings. RESYNC.md says when a resync acts on one.\n")
        out.extend([f"- {t}" for t in advisory] + [""])
    if errors:
        w("## Could not verify")
        w("")
        w("The audit could not read something it needed. Re-run once the cause is cleared.")
        w("")
        for t in errors:
            w(f"- {t}")
        w("")
    w(MANUAL_HEADING)
    w("")
    w(
        "Written by hand, for a finding the audit judges by hand rather than detects, such as a check "
        "under a type in `spec/project-types.json`. Each one goes below this line with the file it was "
        "judged against. Regenerating replaces only the text above this heading."
    )
    return title, "\n".join(out).rstrip() + "\n"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Live fleet audit: the deterministic subset of AUDIT.md."
    )
    ap.add_argument(
        "names", nargs="*", metavar="RepoName", help="cataloged repos to audit (default: every one)"
    )
    ap.add_argument(
        "--branch",
        metavar="REF",
        help="read this branch instead of each repo's registry groundTruthBranch, so a "
        "convergence can be verified before it is promoted; read-only, the registry is unchanged",
    )
    ap.add_argument(
        "--issue", action="store_true", help="emit one repo's convergence issue on stdout"
    )
    ap.add_argument("--selftest", action="store_true", help="run the offline engine self-test")
    return ap.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    a = parse_args(argv)
    if a.selftest:
        return _selftest_cases()
    if a.branch is not None and not validate.GROUND_TRUTH_BRANCH_RE.search(a.branch):
        shape = validate.GROUND_TRUTH_BRANCH_SHAPE
        print(f"--branch {a.branch!r} does not address unencoded ({shape})", file=sys.stderr)
        return 2
    spec: Json = {
        "registry": load("registry/repos.json"),
        "settings": load("repo-config/settings.json"),
        "secrets": load("spec/secrets.json"),
        "files": load("spec/files.json"),
        "types": load("spec/project-types.json"),
        "readme": load("spec/readme-sections.json"),
        "tools": load("spec/third-party-tools.json"),
        "divergences": load("spec/divergences.json"),
    }
    issue_mode: bool = a.issue
    reg_defaults: Json = spec["registry"].get("defaults", {})
    wanted = {n.casefold() for n in a.names}
    repos: list[Json] = [r for r in spec["registry"]["repos"] if r.get("status") == "cataloged"]
    if wanted:
        # Keyed on the entry name rather than the owner/repo identity.
        # A name is unambiguous because spec/validate.py refuses one that duplicates another up to case, when it is run.
        repos = [r for r in repos if r["name"].casefold() in wanted]
        missing = wanted - {r["name"].casefold() for r in repos}
        if missing:
            print(f"Not cataloged: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2

    run_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if issue_mode:
        if len(repos) != 1:
            print("--issue takes exactly one cataloged repo", file=sys.stderr)
            return 2
        entry = repos[0]
        hub_sha = hub_stamp()
        try:
            findings, audited_sha = audit_repo(entry, spec, a.branch)
        except ShallowCloneError as e:
            print(e, file=sys.stderr)
            return 2
        except Exception as e:  # noqa: BLE001
            findings, audited_sha = [("ERROR", str(e))], ""
        title, body = render_issue(
            entry,
            findings,
            ground_branch_of(entry, a.branch, reg_defaults),
            audited_sha,
            run_utc,
            hub_sha,
            a.branch,
        )
        print(title)
        print(
            body, end=""
        )  # line 1 is the bare title, the body starts on line 2 - head -1 / tail -n +2 friendly
        return 0

    override = f" | branch override {a.branch}" if a.branch else ""
    print(f"audit run {run_utc} | hub {hub_stamp()}{override}")
    _, from_remote = hub_name()
    if not from_remote:
        print(
            f"warning: no git remote; the hub name falls back to the directory name '{hub_repo_name()}', so every check that depends on the hub's identity is unreliable in this run",
            file=sys.stderr,
        )
    print()

    hard = 0

    # Fleet-wide, so it runs once and only on a full sweep.
    if not wanted:
        try:
            membership = membership_findings(spec)
        # A gh failure here (auth mismatch, rate limit, network) must not abort the per-repo sweep below.
        except Exception as e:  # noqa: BLE001
            membership = [("ERROR", str(e))]
        print("== Fleet membership (registry/repos.json vs GitHub) ==")
        if not membership:
            print(
                "  clean (every non-fork owned repo has a registry entry, and archived status matches GitHub)"
            )
        for kind, text in membership:
            print(f"  {kind:6} {text}")
            if kind in ("DEFECT", "LETTER", "ERROR"):
                hard += 1
        print()

    for entry in repos:
        model = entry.get("workflowModel")
        ground: str = ground_branch_of(entry, a.branch, reg_defaults)
        try:
            findings, audited_sha = audit_repo(entry, spec, a.branch)
        # A gh/JSON failure mid-audit must not abort the sweep.
        except Exception as e:  # noqa: BLE001
            findings, audited_sha = [("ERROR", str(e))], ""
        stamp = f" @ {ground}@{audited_sha[:7]}" if audited_sha else ""
        print(f"== {entry['name']} ({', '.join(declared_types(entry))}; {model}){stamp} ==")
        if all(k == "ADVISORY" for k, _ in findings):
            print(
                "  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)"
            )
        for kind, text in findings:
            print(f"  {kind:6} {text}")
            if kind in ("DEFECT", "LETTER", "ERROR"):
                hard += 1
    print(f"\n{len(repos)} repo(s) audited; {hard} defect/letter/error finding(s).")
    print(
        "Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the"
    )
    print("run stamp above in any issue derived from it (AUDIT.md section 8).")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
