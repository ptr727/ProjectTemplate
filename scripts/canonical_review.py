#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2"]
# ///
"""Record and report full-content reviews of the canonical content this hub authors and other repos carry.

The problem this exists for is an ordering one. Hub-owned content under `.agents/skills/`,
`GOVERNANCE.md`, `WORKFLOW.md`, `AGENTS.md` and `AUDIT.md` is written, reviewed and merged here
against a diff that is usually a few lines. The whole tree only ever reaches a reviewer as new
files, in full, when a downstream repository carries it for the first time. So the first real
read of a rule happens in a repository that cannot act on the result. The tree is manifest-owned,
`scripts/carry.py check` compares source and target digests, and a local edit there becomes drift
on the next fidelity check. Every carrier then re-discovers the same defect, and the finding
arrives in a session with no hub checkout and no standing to test the claim.

This module reproduces the carrier's read here, before a carrier performs it, and keeps a record
of which content has had one.

**A unit is what a reviewer reads whole.** For a Markdown canonical, that is one level-two
section, which is also the fidelity unit `spec/section-model.md` declares and the unit key
`spec/divergences.json` already uses (`<path> > <section>`). For anything else it is the file.
Splitting by section is what keeps the read proportionate. A reviewer asked for the whole of
`GOVERNANCE.md` on every edit reads none of it. In contrast, a reviewer asked for the one section an
edit lands in reads all of it.

**Coverage is keyed on content, never on a commit.** A unit is covered when a recorded pass names
its current digest. Editing the unit invalidates the pass, because the text the reviewer read is
no longer the text a carrier will receive. Editing a neighbouring section does not, because that
reviewer's read of this one is still a read of these bytes.

**The read is swept periodically rather than gated at a push.** Two weeks of fleet review rounds
measured the local passes a push owed as a large share of what a pull request spent. What they
returned went unclassified, so the two were never weighed against each other. The call on that
evidence was to sweep the read rather than gate it. Nothing here refuses a push or a pull request
any more. `sweep` names the units whose text has moved past the pass that read them. Beside them it
names a bounded slice of the never-read backlog, newest-committed first. A unit just authored here
is therefore read without waiting behind every older one. The units `sweep` names are the work one
scheduled run files and an agent session performs. `report` renders the whole backlog to standard
output rather than into the tree, for the reason `scripts/README.md` gives.

The verdict vocabulary is `scripts/local_review.py`'s. So a caller reading an exit code from either
engine need not know which one answered. The codes are 0 for covered, 1 for a finding, and 2 for the
check itself not having run.

**A pass is recorded from the report its reviewer wrote, never from a count the caller types.** A
typed count binds the record to nothing the reviewer produced. So a driver that misread or imagined
a review could record one that never reported. Each unit's report sits at the path `report-path`
names for it, which is keyed by the unit and its digest. It is read by `local_review.py`'s own reader,
so the report contract is that engine's: a first line reading `contentDigest: <digest>`, then one
finding per non-blank line. `record` refuses a unit whose report is absent or names another digest.
It stores the report's sha256 and derives the count from its lines.

Usage, each command run as `uv run --no-project --script scripts/canonical_review.py <command>`:
    list      every unit and its digest, as JSON
    status    what is covered, stale, or never read
    sweep     the units it asks for this round
    report-path --unit '<key>=<digest>'   where each unit's reviewer writes its report, as JSON
    record    --reviewer agent-skill --target develop --unit '<key>=<digest>'
    prune     --unit '<key>'   retire a pass recorded against a unit the tree no longer holds
    report    render the burn-down to standard output
"""

import argparse
import contextlib
import hashlib
import json
import os
import pathlib
import re
import signal
import sys
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# `spec/fidelity_text.py` is a script-directory module rather than a package one, so the spec directory has to be importable before it is.
sys.path.insert(0, str(ROOT / "spec"))

import build_dist
import carry
import fidelity_text
import local_review

# Reused rather than restated.
# When two engines under one rule disagree about which branch "develop" means, that is a defect in the pair rather than in either.
# The same holds when they disagree about what an exit code says.
CannotRun = local_review.CannotRun
DEFAULT_TARGET = local_review.DEFAULT_TARGET
EXIT_COVERED = local_review.EXIT_COVERED
EXIT_NOT_COVERED = local_review.EXIT_NOT_COVERED
EXIT_CANNOT_RUN = local_review.EXIT_CANNOT_RUN
emit = local_review.emit
git = local_review.git

MANIFEST = "spec/files.json"
LEDGER = "reports/canonical-review.json"
# The lock `record` holds around its read, merge, and write of the ledger.
# It lives in this worktree's own git directory.
# So a record killed mid-write leaves its lock where no add can stage it.
# `held_lock` appends `.lock` to the path it is given.
LEDGER_LOCK_NAME = "canonical-review-ledger"
UNIT_REPORT_PREFIX = "canonical-review-report."
LOCK_TIMEOUT = 10.0

LEDGER_NOTE = (
    "What full-content reviews of hub canonical content have covered, one entry per unit, holding"
    " the most recent pass. Written by scripts/canonical_review.py record and prune, never by hand,"
    " and git keeps the history. A unit is covered while its digest here matches the content's, so"
    " an edit to the unit retires the pass. See ptr727/ProjectTemplate#1138 for why the record exists."
)

# The fidelity values that mean the hub authored the content and a downstream repository receives it.
# `interface` is deliberately absent.
# That names a contract whose body is the repository's own, per RESYNC.md "Apply, in This Order".
# So there is no hub text for a carrier to re-read.
# An entry declaring no fidelity at all is a presence requirement over the repository's own content, which is likewise nothing this hub authored.
AUTHORED_FIDELITY = frozenset({"verbatim", "intent"})
TREE_FIDELITY = frozenset({"verbatim-tree"})

# `spec/divergences.json`'s own unit key delimiter, so one vocabulary names a section across the fidelity ledger, this one, and any finding written against either.
SECTION_DELIM = build_dist.SECTION_DELIM
# The region before a document's first level-two heading is content a carrier reads like any other.
# So it is a unit rather than a gap between them.
# A literal `## (preamble)` heading would collide with it.
# The collision is then refused by file_units as a duplicate rather than resolved, since only one of the two is a section.
PREAMBLE = "(preamble)"

# The generator's own source-to-distribution mapping, read from it rather than restated here.
# A downstream repository carries `.github/skills/`, and a defect found in one is fixed in `.agents/skills/`, which `scripts/build_dist.py --check` then holds the carried copy equal to.
# Keying the unit on the generated path would name a file no fix may edit.
GENERATED_SKILLS = build_dist.GITHUB_SKILLS.relative_to(build_dist.ROOT).as_posix()
AUTHORED_SKILLS = build_dist.SKILLS_SRC.relative_to(build_dist.ROOT).as_posix()

# How many never-read units one sweep asks for beside the stale ones.
# A bound rather than the whole backlog, since filing every unread unit as one week's work files a list nobody starts.
# A bound rather than nothing at all, since that leaves a newly authored unit with no reader.
# That is the case the rule is written about.
BACKLOG_SLICE = 5

# What `record` accepts as a reviewer is `local_review.py`'s vocabulary, for the same reason the exit codes are.
# A pass over a unit is performed by the same kinds of reviewer as a pass over a branch diff.
# Two spellings of one reviewer make the two records impossible to read together.
REVIEWERS = local_review.BACKENDS


def normalize(text: str) -> str:
    """A unit's comparable form, which neutralizes line endings and nothing else.

    Deliberately not `spec/fidelity_text.py`'s `normalize`, which also masks Dependabot-owned action
    pins and per-repo `needs:` lists. Those are governed drift for a fidelity comparison, where the
    question is whether two copies say the same thing. The question here is whether a reviewer has
    read these bytes, and masking any of them would report a read of text nobody saw. Line endings
    are the one exception, because the reviewer's read is identical either way and `.gitattributes`
    governs them separately.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def digest(text: str) -> str:
    """The content key a pass is recorded against."""
    return "sha256:" + hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def decode(rel: str, data: bytes) -> str:
    """A carried file's text, refusing rather than guessing at content that is not UTF-8.

    Every canonical is text the fleet's own charset tiers govern, so a decode failure is a broken
    input rather than a file to skip. Skipping it would drop its units out of the set silently,
    which is the narrowing GOVERNANCE.md "Verification Discipline" names.
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CannotRun(f"{rel} is not valid UTF-8, so its units cannot be read: {exc}") from exc


def split_markdown(text: str) -> list[tuple[str | None, str]]:
    """`(heading, region)` pairs: the preamble under `None`, then one region per level-two heading.

    Boundaries come from `spec/fidelity_text.py`, which the fidelity checks also use. So a `## `
    shown inside a code sample cannot split a unit here while those checks read the document the
    other way. A document read two ways by two tools is the failure that shared reading ends.

    The heading line's exact bytes stay inside its region. So re-casing or re-spacing a heading
    surfaces as a changed unit rather than as an invisible edit.
    """
    base = normalize(text)
    lines = base.split("\n")
    found = fidelity_text.sections(base)
    preamble = lines[: found[0][0].line] if found else lines
    regions: list[tuple[str | None, list[str]]] = [
        (None, preamble),
        *((h.text, lines[h.line : end]) for h, end in found),
    ]
    # A document whose first heading is its first line has an empty preamble.
    # That is a region holding nothing rather than a unit a reviewer could read.
    if not regions[0][1] or not "\n".join(regions[0][1]).strip():
        regions.pop(0)
    return [(heading, "\n".join(lines)) for heading, lines in regions]


def file_units(rel: str, text: str) -> dict[str, str]:
    """Every unit one carried file contributes, as key -> text.

    A Markdown canonical splits into its sections. Anything else is one unit, because a section
    is a Markdown notion and a config file has no comparable seam to read whole.
    """
    if not rel.endswith(".md"):
        return {rel: text}
    regions = split_markdown(text)
    # A Markdown file with no level-two heading at all is one region.
    # Naming that region `<path> > (preamble)` would claim a structure the document does not have.
    if len(regions) == 1 and regions[0][0] is None:
        return {rel: regions[0][1]}
    out: dict[str, str] = {}
    seen: dict[str, str] = {}
    for heading, region in regions:
        name = heading if heading is not None else PREAMBLE
        key = f"{rel}{SECTION_DELIM}{name}"
        # Two sections of one name are two answers to one question.
        # Keeping the last would record a read of one of them as covering both.
        # Case-folded, because the declared-name lookup folds and spec/audit.py's heading match folds.
        # So a pair differing only in case is one name to every reader but this one.
        earlier = seen.get(fidelity_text.section_key(key))
        if earlier is not None:
            shown = f"'{earlier}'" if earlier == name else f"'{earlier}' and '{name}'"
            raise CannotRun(
                f"{rel} carries two level-two sections named {shown},"
                " so a review of one cannot be told from a review of the other"
            )
        seen[fidelity_text.section_key(key)] = name
        out[key] = region
    return out


def authored_source(entry: dict[str, Any]) -> str:
    """The path a manifest tree entry's content is hand-authored at, which is where a fix lands."""
    source = str(entry.get("source", ""))
    return AUTHORED_SKILLS if source == GENERATED_SKILLS else source


def declared_sections(entry: dict[str, Any]) -> list[str] | None:
    """The sections an entry restricts its carry to, or None where the whole file carries.

    A downstream copy carries the sections the manifest declares and no others, which
    `spec/audit.py`'s undeclared-heading check is what enforces. So a section this hub keeps for
    itself is not content any carrier ever reads. Demanding a carrier's read of one would be this
    tool inventing an obligation the manifest does not state. The two hub-only sections of
    `GOVERNANCE.md` are exactly that case. An entry marked `whole` carries the file entire. Its
    `sections` list is then a presence requirement inside that carry rather than a narrowing of it.
    """
    if entry.get("whole"):
        return None
    names = [
        elt if isinstance(elt, str) else str(elt.get("name", ""))
        for elt in entry.get("sections", [])
    ]
    return [name for name in names if name] or None


def parse_manifest(rel: str, data: bytes) -> dict[str, Any]:
    """The manifest, refused rather than guessed at when it cannot be read."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CannotRun(f"cannot read {rel}: {exc}") from exc
    if not isinstance(payload, dict):
        raise CannotRun(f"{rel} is not an object, so no carried set can be read from it")
    return payload


def tracked_files(root: Path) -> set[str]:
    """Every path git tracks in this working tree, plus every untracked one it does not ignore.

    Git's view rather than the filesystem's, because they disagree in ways that matter here. A
    filesystem walk of a carried tree picks up whatever happens to be sitting in it. So a
    gitignored `.DS_Store` or an editor backup becomes canonical content. The first fails the
    UTF-8 decode and takes every subcommand to exit 2. The second becomes a unit `sweep` names
    and `record` writes into the ledger forever. Neither is content any repository carries.
    """
    # Tracked plus untracked-and-not-ignored, rather than tracked alone.
    # A carried file this branch has created but not staged is content a carrier will receive.
    # Dropping it would narrow the unit set exactly where a new canonical is added.
    # Ignored paths stay out, which is what keeps a stray .DS_Store or build artifact from becoming canonical content.
    listing = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", root=root)
    return {path for path in listing.split("\0") if path}


def select_carried(
    manifest: dict[str, Any], tracked: set[str]
) -> tuple[dict[str, list[str] | None], list[str]]:
    """What a manifest declares carried over `tracked`, and what it declares that is not there.

    It is parameterized on the path set rather than reading the tree itself. That keeps the
    membership question and the manifest question separable, and a caller answering one of them
    differently does not have to reimplement the other.

    Each value is the section list that path's carry is restricted to, or None where the whole file
    carries. A declared path the tree does not hold is reported rather than skipped quietly. An
    absent path is the ordinary case for a file scoped to a project type this hub is not. It is also
    what a manifest entry pointing at nothing looks like.
    """
    carried: dict[str, list[str] | None] = {}
    absent: list[str] = []
    for entry in manifest.get("baseline", []):
        if entry.get("fidelity") not in AUTHORED_FIDELITY:
            continue
        rel = str(entry.get("path", ""))
        if rel.startswith("/") or ".." in pathlib.PurePosixPath(rel).parts:
            raise CannotRun(f"{MANIFEST} declares a path that is not repository-relative: {rel}")
        if rel not in tracked:
            if rel not in absent:
                absent.append(rel)
            continue
        sections = declared_sections(entry)
        if rel not in carried:
            carried[rel] = sections
            continue
        # Two entries naming one file are two parts of one carry rather than two carries.
        # A whole-file part subsumes a sectioned one rather than competing with it.
        previous = carried[rel]
        carried[rel] = None if previous is None or sections is None else [*previous, *sections]
    for entry in manifest.get("trees", []):
        if entry.get("fidelity") not in TREE_FIDELITY:
            continue
        # Membership comes from the tree a repository actually receives, and the key from the tree a fix is allowed to edit.
        # Taking both from the authored side would demand a carrier's read of a file no carrier ever gets.
        # `.agents/skills/README.md` is such a file.
        # It exists only on the authored side, and `build_dist.py` copies nothing of it into the distribution.
        declared = str(entry.get("source", ""))
        authored = authored_source(entry)
        patterns = list(entry.get("include", ["**/*"]))
        prefix = f"{declared}/"
        found = sorted(
            path[len(prefix) :]
            for path in tracked
            if path.startswith(prefix) and carry.included(path[len(prefix) :], patterns)
        )
        if not found:
            absent.append(declared)
            continue
        for rel in found:
            carried[f"{authored}/{rel}"] = None
    return carried, sorted(absent)


def carried_paths(root: Path) -> tuple[dict[str, list[str] | None], list[str]]:
    """What this working tree's own manifest declares carried, over what `tracked_files` collects."""
    reader = disk_reader(root)
    data = reader(MANIFEST)
    if data is None:
        raise CannotRun(
            f"this working tree holds no {MANIFEST}, so nothing describes what it carries"
        )
    return select_carried(parse_manifest(MANIFEST, data), tracked_files(root))


def build_units(
    carried: dict[str, list[str] | None],
    read: Callable[[str], bytes | None],
) -> tuple[dict[str, str], list[str]]:
    """Unit key -> text for the carried paths `read` can supply, plus declared sections it lacks.

    A path the reader has nothing for contributes no units. A manifest entry scoped to a project
    type this repository is not is the ordinary case of such a path. A declared section the file
    does not hold is a different thing entirely. It is a manifest naming a heading that is not
    there, so it is reported rather than passed over.
    """
    units: dict[str, str] = {}
    missing: list[str] = []
    for rel in sorted(carried):
        data = read(rel)
        if data is None:
            continue
        found = file_units(rel, decode(rel, data))
        sections = carried[rel]
        if sections is None:
            units.update(found)
            continue
        # Case-folded, matching spec/audit.py's own heading match.
        # So one re-cased declaration cannot make a section silently stop being a unit while the fidelity check still hashes it.
        # The key is the document's heading rather than the manifest's spelling, so what `sweep` prints is what the file holds.
        by_heading = {
            fidelity_text.section_key(key.split(SECTION_DELIM, 1)[1]): key
            for key in found
            if SECTION_DELIM in key
        }
        for name in sections:
            key = by_heading.get(fidelity_text.section_key(name))
            if key is None:
                missing.append(f"{rel}{SECTION_DELIM}{name}")
            else:
                units[key] = found[key]
    return units, sorted(set(missing))


def disk_reader(root: Path) -> Callable[[str], bytes | None]:
    """Read a carried path out of the working tree, refusing rather than reporting it absent.

    An unreadable file is a boundary and not an answer. That is because treating it as absent would
    drop its units out of the set and read as a branch that never carried them.
    """

    def read(rel: str) -> bytes | None:
        try:
            path = carry.relative_root(root, rel)
        except carry.CarryError as exc:
            raise CannotRun(f"{MANIFEST} declares an unusable path: {exc}") from exc
        if not path.is_file():
            return None
        try:
            return path.read_bytes()
        except OSError as exc:
            raise CannotRun(f"cannot read {rel}: {exc}") from exc

    return read


def units(root: Path) -> tuple[dict[str, str], list[str]]:
    """This working tree's units and digests, plus what the manifest declares and it does not hold."""
    carried, absent = carried_paths(root)
    found, missing = build_units(carried, disk_reader(root))
    return {key: digest(text) for key, text in found.items()}, sorted(absent + missing)


def read_ledger(root: Path) -> dict[str, dict[str, Any]]:
    """The recorded passes, keyed by unit.

    An absent ledger is an empty record rather than a boundary. That is because the first repository
    to run this has nothing recorded yet, and refusing there would make the record impossible to
    adopt. An unreadable or malformed one is a boundary. That is because it is a record that exists
    and cannot be read. It is also because treating that as empty would report every unit as never
    reviewed.
    """
    path = root / LEDGER
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CannotRun(f"cannot read {LEDGER}: {exc}") from exc
    passes = payload.get("passes") if isinstance(payload, dict) else None
    if not isinstance(passes, list):
        raise CannotRun(f"{LEDGER} has no 'passes' list, so no coverage can be read from it")
    out: dict[str, dict[str, Any]] = {}
    for entry in passes:
        if not isinstance(entry, dict) or not isinstance(entry.get("unit"), str):
            raise CannotRun(f"{LEDGER} holds an entry with no unit name")
        unit = entry["unit"]
        if unit in out:
            raise CannotRun(
                f"{LEDGER} holds two entries for '{unit}', so its coverage is two answers"
            )
        out[unit] = entry
    return out


def ledger_lock(root: Path) -> Path:
    """The path `local_review.held_lock` guards the ledger under, in this worktree's git directory."""
    return local_review.git_dir(root) / LEDGER_LOCK_NAME


@contextlib.contextmanager
def ledger_held(root: Path) -> Iterator[None]:
    """Hold the ledger lock for the read, merge, and write a ledger change is, releasing it on any exit.

    `local_review.write_pass` guards its receipt with the same helper for the same reason. Two
    ledger changes interleaved would each read a ledger without the other's, and the second write would drop it.
    """
    lock = ledger_lock(root)
    fd_lock = local_review.held_lock(lock, LOCK_TIMEOUT)
    try:
        yield
    finally:
        os.close(fd_lock)
        Path(str(lock) + ".lock").unlink(missing_ok=True)


def write_ledger(root: Path, entries: dict[str, dict[str, Any]]) -> None:
    """Rewrite the ledger as `entries`, one per unit, ordered by unit key.

    Sorted and one entry per unit, so a concurrent branch touching a different unit merges cleanly.
    Sorting and keeping one entry per unit also make the diff of a recorded pass read as the pass
    rather than as a reordering.
    The caller holds `ledger_lock` across the read this replaces. That is because two
    overlapping records would otherwise each read a ledger without the other's pass, and the second
    write would drop it.
    """
    payload = {"note": LEDGER_NOTE, "passes": [entries[unit] for unit in sorted(entries)]}
    path = root / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        # Bytes rather than text, since a text-mode write would rewrite the file in the platform's own line ending, per GOVERNANCE.md "Verification Discipline".
        with os.fdopen(fd, "wb") as fh:
            fh.write((json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        # A file from `mkstemp` is owner-only, and the replace would carry that mode onto a tracked file.
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def state_of(unit: str, current: str, ledger: dict[str, dict[str, Any]]) -> str:
    """`covered`, `stale`, or `never`, for one unit."""
    entry = ledger.get(unit)
    if entry is None:
        return "never"
    return "covered" if entry.get("digest") == current else "stale"


def resolve_base(target: str | None, root: Path) -> tuple[str, str]:
    """The target name and the merge-base commit a recorded pass is stamped with.

    A merge-base rather than this branch's own tip, since a squash merge discards that tip and an
    amend moves it. So a stamp anchored there resolves nowhere once the branch is gone. The
    merge-base is ordinarily a commit the target's remote-tracking ref already holds.
    """
    name = local_review.resolve_target(target)
    return name, local_review.merge_base(name, root)


def cmd_list(args: argparse.Namespace) -> int:
    root = local_review.repo_root()
    current, absent = units(root)
    emit(json.dumps({"units": current, "declaredButAbsent": absent}, indent=2))
    return EXIT_COVERED


def cmd_status(args: argparse.Namespace) -> int:
    root = local_review.repo_root()
    current, absent = units(root)
    ledger = read_ledger(root)
    states = {unit: state_of(unit, value, ledger) for unit, value in current.items()}
    counts = {
        state: sum(1 for s in states.values() if s == state)
        for state in ("covered", "stale", "never")
    }
    # Recorded against a unit the tree no longer holds, which is a renamed or deleted section whose entry is now unreachable.
    # Reported rather than pruned here, since retiring one is a reader's call, made with `prune`.
    orphans = sorted(set(ledger) - set(current))
    emit(
        json.dumps(
            {
                "units": len(current),
                "counts": counts,
                "orphanedPasses": orphans,
                "declaredButAbsent": absent,
                "states": states,
            },
            indent=2,
        )
    )
    # Reports rather than gates, so a caller under `set -e` can run it whatever the coverage is.
    # A boundary still exits 2 from `main`, which is what puts this in a local gate block at all.
    return EXIT_COVERED


def newest_commit_times(root: Path, rels: list[str]) -> dict[str, float]:
    """Each path's last commit time, which is what orders the never-read backlog.

    Newest first rather than oldest, because a unit this repository has just authored is the one a
    carrier is about to receive unread. That is the case the whole rule is written about. A unit
    unread for months can wait. The date read is the unit's own file rather than `spec/files.json`.
    So widening the manifest on its own lifts nothing. Declaring a section in the commit that
    writes it lifts that unit like any other.

    Three answers rather than two. A commit dates the path. A path no commit holds, staged or merely
    unignored, is a file this branch has created and not committed. `tracked_files` deliberately
    counts that as a unit. The path is the newest content there is rather than an undatable one, so
    it sorts first. Anything else sorts last. In the ordinary case that is a path `git log` failed
    to date. In a repository with no commits at all it is every path, since git exits 128 rather
    than answering. The order is a priority rather than a claim about the content, so a uniform
    last is harmless there.
    """
    times: dict[str, float] = {}
    for rel in rels:
        try:
            # --literal-pathspecs, since a path holding a glob character would otherwise be matched as a pattern and dated from another file.
            # A path opening with a colon would otherwise parse as pathspec magic.
            stamp = git(
                "--literal-pathspecs", "log", "-1", "--format=%ct", "--", rel, root=root
            ).strip()
        except CannotRun:
            times[rel] = 0.0
            continue
        # Empty stdout on a zero exit is the uncommitted case, since git found the path and no commit naming it.
        times[rel] = float(stamp) if stamp else float("inf")
    return times


def backlog_slice(root: Path, never: list[str]) -> list[str]:
    """The never-read units this sweep asks for, newest-committed first and bounded."""
    if not never:
        return []
    times = newest_commit_times(root, sorted({unit.split(SECTION_DELIM, 1)[0] for unit in never}))
    # The key breaks a tie, so two units in one file come out in a stable order and one tree state always renders one list.
    ordered = sorted(never, key=lambda unit: (-times[unit.split(SECTION_DELIM, 1)[0]], unit))
    return ordered[:BACKLOG_SLICE]


def code_span(text: str) -> str:
    """A non-empty `text` as a Markdown code span, whatever backticks it holds.

    A unit key is a heading, and a heading may name a command. So a key holding a backtick is
    ordinary rather than exotic. One in this tree holds one. Wrapped in single backticks it splits
    into two spans with the middle rendered as prose. That puts the path and the digest in different
    spans and makes the `record` argument under it uncopyable. CommonMark's own rule is a fence
    longer than any run inside, padded with a space where the content touches a backtick.

    Non-empty because empty text would render as two literal backticks rather than a span. The pad
    also reads backticks alone, so text bounded by spaces would lose one at each end. A unit key is
    a heading or a tracked path, both single-line and stripped, so neither shape reaches here.
    """
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def render_sweep(
    root: Path, current: dict[str, str], ledger: dict[str, dict[str, Any]]
) -> tuple[str, int]:
    """The sweep's work list and how many units are on it, as Markdown for an issue body.

    Two lists rather than one. A stale unit is text a carrier is receiving now that no pass here
    has read, and every one of those is asked for. A never-read unit is one nothing here has read
    at all. A bounded slice of that backlog is asked for as well. That is because a unit nothing
    has ever read here includes the one this repository authored last week.
    """
    states = {unit: state_of(unit, value, ledger) for unit, value in current.items()}
    stale = sorted(unit for unit, state in states.items() if state == "stale")
    never = sorted(unit for unit, state in states.items() if state == "never")
    fresh = backlog_slice(root, never)
    lines = [
        "# Canonical content review sweep",
        "",
        (
            "Filed by `.github/workflows/canonical-review-sweep.yml` from"
            " `uv run --no-project --script scripts/canonical_review.py sweep`. Every unit below is text a repository"
            " carrying this content receives without a pass here having read it whole. The"
            ' `local-strict-review` Skill\'s "The Carried-Content Sweep" says how each pass is run'
            " and what its findings are owed."
        ),
        "",
        f"## {len(stale)} unit(s) whose text moved past its pass",
        "",
    ]
    # The key and the whole digest, in the shape `record` takes them.
    # So working the issue is a copy rather than a second lookup against `list` over every unit in the tree.
    # A digest the tree has moved past since refuses the record.
    # That is the content having moved rather than a fault in the list.
    # The answer is a read at the unit's current text.
    lines.extend("- " + code_span(f"{unit}={current[unit]}") for unit in stale)
    lines.extend(["", f"## {len(fresh)} unit(s) from the never-read backlog", ""])
    # The paragraph describes how a slice is chosen, so it is emitted only where there is one.
    # Rendered unconditionally it outlives its own subject.
    # Once the backlog is worked off, every issue and every job summary would carry a description of units the document does not hold.
    if fresh:
        lines.extend(
            [
                (
                    f"No pass here has ever read these. A sweep takes up to {BACKLOG_SLICE},"
                    " ordered by how recently the file each one sits in was last committed, so"
                    " recently authored content comes ahead of text that has sat unread for months"
                    " and the backlog shrinks by that many a round rather than waiting on a reader"
                    " who volunteers. A carried file no commit holds yet leads, being newer than any"
                    " of them. The key is the file rather than the unit, so committing to a file"
                    " lifts every unread unit in it, including the sections that commit never"
                    " touched."
                ),
                "",
            ]
        )
    lines.extend("- " + code_span(f"{unit}={current[unit]}") for unit in fresh)
    if stale or fresh:
        lines.extend(
            [
                "",
                (
                    "Have each pass write its report to the path `report-path` names for its unit,"
                    " then record the unit at the digest above, which is the text that was read:"
                ),
                "",
                "```sh",
                "uv run --no-project --script scripts/canonical_review.py report-path --unit '<key>=<digest>'",
                (
                    "uv run --no-project --script scripts/canonical_review.py record --reviewer agent-skill"
                    " --target develop --unit '<key>=<digest>'"
                ),
                "```",
            ]
        )
    lines.extend(
        [
            "",
            (
                f"{len(current)} units carried, {len(never)} of them never read here, which"
                " `uv run --no-project --script scripts/canonical_review.py report` renders in full."
            ),
            "",
        ]
    )
    # A pass recorded against a unit the tree no longer holds, which a renamed or deleted section produces.
    # Reported here rather than left to `status` alone, because no pass closes an orphan and only a reader's `prune` retires one.
    # Not counted as work, since retiring one is a reader's call rather than a read a sweep can ask for.
    orphans = sorted(set(ledger) - set(current))
    if orphans:
        lines.extend(
            [
                f"## {len(orphans)} pass(es) with no unit",
                "",
                (
                    "Recorded against a unit this tree no longer holds, so the section was renamed"
                    " or removed after the pass. A renamed one is read again under its new key,"
                    " which joins the never-read backlog above rather than this list. A reader"
                    " retires each pass below by its key, which `prune` refuses for any key the"
                    " tree still holds:"
                ),
                "",
                "```sh",
                "uv run --no-project --script scripts/canonical_review.py prune --unit '<key>'",
                "```",
                "",
            ]
        )
        lines.extend("- " + code_span(unit) for unit in orphans)
        lines.append("")
    return "\n".join(lines), len(stale) + len(fresh)


def cmd_sweep(args: argparse.Namespace) -> int:
    """Render the work list, and report in the exit code whether it holds anything."""
    root = local_review.repo_root()
    current, _ = units(root)
    body, count = render_sweep(root, current, read_ledger(root))
    emit(body)
    # 1 rather than 0 where the list holds anything, which is how the workflow tells a sweep with work from one without under `set -Eeuo pipefail`.
    return EXIT_NOT_COVERED if count else EXIT_COVERED


def parse_pairs(values: list[str]) -> dict[str, str]:
    """`--unit '<key>=<digest>'` arguments as a mapping.

    The digest is required rather than optional, and it is the caller passing back what it read
    before the review ran. Recording a unit by name alone would stamp whatever the file holds at
    record time. So an edit between the review and the record would be attested to by a reviewer
    who never saw it. A format-on-save and a hook autofix are examples of such edits. That attestation
    is the one claim this record makes.
    """
    out: dict[str, str] = {}
    for value in values:
        key, _, want = value.rpartition("=")
        if not key or not want:
            raise CannotRun(f"--unit expects '<key>=<digest>', got '{value}'")
        if key in out:
            raise CannotRun(f"--unit names '{key}' twice")
        out[key] = want
    return out


def refused_units(wanted: dict[str, str], current: dict[str, str], window: str) -> bool:
    """Report each named unit that is not carried or whose text moved past its digest.

    `window` names the interval the content moved in, for the message. True means something was
    refused and reported, and the caller writes nothing.
    """
    unknown = sorted(set(wanted) - set(current))
    if unknown:
        emit("no such carried canonical unit:", sys.stderr)
        for unit in unknown:
            emit(f"  {unit}", sys.stderr)
        emit("Run 'canonical_review.py list' for the unit keys.", sys.stderr)
        return True
    moved = sorted(unit for unit, want in wanted.items() if current[unit] != want)
    if moved:
        emit(f"the content moved between {window}:", sys.stderr)
        for unit in moved:
            emit(
                f"  {unit}\n    reviewed {wanted[unit][:19]}\n    now      {current[unit][:19]}",
                sys.stderr,
            )
        emit(
            "Read the unit's current text at the digest `list` now names, and record that read.",
            sys.stderr,
        )
        return True
    return False


def unit_report_name(unit: str, value: str) -> str:
    """The file name the reviewer of `unit` at digest `value` writes its report under.

    It sits in the git directory, like `local_review.report_path`, so it is never untracked content in the
    tree. Its prefix is its own, since sharing that engine's would let its prune delete a unit report
    not yet recorded. It is keyed by a hash over the unit key and its digest. The digest alone would give two
    units of identical text one report, which a generated include does across skills. A hex key also
    keeps the colon of `sha256:` out of the name, which no Windows file name may hold. The report's
    own first line still names the unit's digest, which `local_review.read_report` compares.
    """
    key = hashlib.sha256(f"{unit}\0{value}".encode()).hexdigest()
    return f"{UNIT_REPORT_PREFIX}{key}{local_review.REPORT_SUFFIX}"


def unit_report_path(root: Path, unit: str, value: str) -> Path:
    """Where the reviewer of `unit` at digest `value` writes its report."""
    return local_review.git_dir(root) / unit_report_name(unit, value)


def prune_unit_reports(root: Path, current: dict[str, str]) -> None:
    """Remove each unit report written for text no unit holds any more.

    Such a report can never be recorded again, the reason `local_review.prune_reports` gives for its
    own. A report over a unit's current text is kept, recorded or not, so a pass not yet recorded
    survives the record of another.
    """
    keep = {unit_report_name(unit, value) for unit, value in current.items()}
    pattern = f"{UNIT_REPORT_PREFIX}*{local_review.REPORT_SUFFIX}"
    for stale in local_review.git_dir(root).glob(pattern):
        if stale.name not in keep:
            stale.unlink(missing_ok=True)


def cmd_record(args: argparse.Namespace) -> int:
    if args.reviewer not in REVIEWERS:
        known = ", ".join(sorted(REVIEWERS))
        emit(f"unknown reviewer '{args.reviewer}'. Known reviewers: {known}", sys.stderr)
        return EXIT_CANNOT_RUN
    # A headless backend earns a pass by being run, since its completion event is what says it read anything.
    # This engine runs none, so recording one by hand would attest to a review that produced no evidence at all.
    if REVIEWERS[args.reviewer]["headless"]:
        emit(
            f"'{args.reviewer}' is headless, and this engine has no runner for one,"
            " so a pass over a canonical unit is recorded by the agent session that read it.",
            sys.stderr,
        )
        return EXIT_CANNOT_RUN
    root = local_review.repo_root()
    current, _ = units(root)
    wanted = parse_pairs(args.unit)
    if refused_units(wanted, current, "the review and this record, so nothing was recorded"):
        return EXIT_CANNOT_RUN
    reports: dict[str, tuple[str, int]] = {}
    unreported: list[str] = []
    for unit, value in wanted.items():
        try:
            reports[unit] = local_review.read_report(unit_report_path(root, unit, value), value)
        except CannotRun as exc:
            unreported.append(f"  {unit}\n    {exc}")
    if unreported:
        emit("no report its reviewer wrote binds this pass, so nothing was recorded:", sys.stderr)
        for line in unreported:
            emit(line, sys.stderr)
        emit(
            "The driver never writes a report for its reviewer. A pass with no report owes a fresh one.",
            sys.stderr,
        )
        return EXIT_CANNOT_RUN
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Stamped as the merge-base against the target, not HEAD, since a squash merge discards HEAD and an amend moves it.
    _, base = resolve_base(args.target, root)
    with ledger_held(root):
        ledger = read_ledger(root)
        for unit, value in wanted.items():
            sha256, findings = reports[unit]
            ledger[unit] = {
                "unit": unit,
                "digest": value,
                "reviewer": args.reviewer,
                "findings": findings,
                "reportSha256": sha256,
                "hubCommit": base,
                "stamp": stamp,
            }
        write_ledger(root, ledger)
    prune_unit_reports(root, current)
    total = sum(findings for _, findings in reports.values())
    emit(
        f"recorded {args.reviewer} over {len(wanted)} unit(s) in {LEDGER},"
        f" {total} finding(s) from their reports."
    )
    return EXIT_COVERED


def cmd_report_path(args: argparse.Namespace) -> int:
    """Name where each unit's reviewer writes its report, refusing a unit `record` would refuse.

    Refused here as well as at the record. So a digest the text has already moved past is caught
    before a reviewer reads it.
    """
    root = local_review.repo_root()
    current, _ = units(root)
    wanted = parse_pairs(args.unit)
    if refused_units(
        wanted, current, "the digest being read and this lookup, so no path was named"
    ):
        return EXIT_CANNOT_RUN
    emit(
        json.dumps(
            {unit: str(unit_report_path(root, unit, value)) for unit, value in wanted.items()},
            indent=2,
        )
    )
    return EXIT_COVERED


def cmd_prune(args: argparse.Namespace) -> int:
    """Retire each named pass whose unit the tree no longer holds, refusing every other key.

    The reader decides a key is spent, and this writes that call into the ledger. So the ledger is
    still never edited by hand. A key the tree still holds is refused, since dropping its pass would
    report read text as never read. A key no pass names is refused too, since a mistyped orphan
    would otherwise read as retired. A refusal of any key writes nothing. So a second run over the
    keys a first run retired is refused, and the ledger stays as the first run wrote it.
    """
    keys: list[str] = args.unit
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise CannotRun(f"--unit names '{repeated[0]}' twice")
    root = local_review.repo_root()
    current, _ = units(root)
    live = sorted(set(keys) & set(current))
    if live:
        emit("still a carried canonical unit, so its pass is not an orphan:", sys.stderr)
        for key in live:
            emit(f"  {key}", sys.stderr)
        emit("A unit the tree holds takes a fresh pass rather than a prune.", sys.stderr)
        return EXIT_CANNOT_RUN
    with ledger_held(root):
        ledger = read_ledger(root)
        unknown = sorted(set(keys) - set(ledger))
        if unknown:
            emit("no recorded pass names this key, so nothing was pruned:", sys.stderr)
            for key in unknown:
                emit(f"  {key}", sys.stderr)
            emit(
                "A key pruned already reads this way. 'canonical_review.py status' lists the"
                " orphaned keys under orphanedPasses.",
                sys.stderr,
            )
            return EXIT_CANNOT_RUN
        for key in keys:
            del ledger[key]
        write_ledger(root, ledger)
    emit(f"pruned {len(keys)} orphaned pass(es) from {LEDGER}.")
    return EXIT_COVERED


def render_report(
    current: dict[str, str], ledger: dict[str, dict[str, Any]], absent: list[str]
) -> str:
    """The burn-down, grouped by the file a unit belongs to, as Markdown for a job summary or a pager."""
    states = {unit: state_of(unit, value, ledger) for unit, value in current.items()}
    counts = {
        state: sum(1 for s in states.values() if s == state)
        for state in ("covered", "stale", "never")
    }
    lines = [
        "# Canonical content review coverage",
        "",
        (
            "Rendered by `uv run --no-project --script scripts/canonical_review.py report` from"
            " `reports/canonical-review.json`, which `canonical_review.py record` writes. The"
            " ledger is tracked and this rendering is not, so it describes the tree it was"
            " rendered from and nothing older."
        ),
        "",
        (
            "A unit is what a reviewer reads whole, decided by the carry manifest rather than by"
            " the document. In the ordinary case that is one level-two section of a carried"
            " Markdown canonical, and `canonical_review.py list` names the whole set."
            " It is **covered** when a recorded full-content pass names its current text, **stale**"
            " when a pass named earlier text, and **never** when no pass has read it here at all. A"
            " never-read unit is the backlog [ptr727/ProjectTemplate#1138][issue] records: the first"
            " real review of it happens in whichever repository carries it next."
        ),
        "",
        "## Coverage",
        "",
        f"- units: {len(current)}",
        f"- covered: {counts['covered']}",
        f"- stale: {counts['stale']}",
        f"- never read here: {counts['never']}",
        "",
        "## Burn-down",
        "",
    ]
    outstanding = [unit for unit, state in states.items() if state != "covered"]
    if not outstanding:
        lines.append(
            "Every carried canonical unit is covered by a recorded pass at its current text."
        )
    else:
        by_file: dict[str, list[str]] = {}
        for unit in outstanding:
            path = unit.split(SECTION_DELIM, 1)[0]
            by_file.setdefault(path, []).append(unit)
        for path in sorted(by_file):
            lines.append(f"### {path}")
            lines.append("")
            for unit in sorted(by_file[path]):
                section = (
                    unit.split(SECTION_DELIM, 1)[1] if SECTION_DELIM in unit else "(whole file)"
                )
                lines.append(f"- **{section}** - {states[unit]}")
            lines.append("")
    orphans = sorted(set(ledger) - set(current))
    if orphans:
        lines.extend(
            [
                "## Passes with no unit",
                "",
                (
                    "Recorded against a unit this tree no longer holds, so the section was renamed or"
                    " removed after the pass. A reader retires one by its key with"
                    " `uv run --no-project --script scripts/canonical_review.py prune --unit '<key>'`."
                ),
                "",
            ]
        )
        lines.extend(f"- {unit}" for unit in orphans)
        lines.append("")
    if absent:
        lines.extend(
            [
                "## Declared but not held here",
                "",
                (
                    "A manifest path this hub does not itself carry, which is ordinary for one scoped to"
                    " a project type this hub is not, and for a section the manifest names that the"
                    " file does not hold."
                ),
                "",
            ]
        )
        lines.extend(f"- {path}" for path in absent)
        lines.append("")
    lines.extend(["[issue]: https://github.com/ptr727/ProjectTemplate/issues/1138", ""])
    return "\n".join(lines)


def cmd_report(args: argparse.Namespace) -> int:
    """Render the burn-down to standard output, writing nothing into the tree, per `scripts/README.md`."""
    root = local_review.repo_root()
    current, absent = units(root)
    emit(render_report(current, read_ledger(root), absent))
    return EXIT_COVERED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="every carried canonical unit and its digest, as JSON")
    p_list.set_defaults(handler=cmd_list)

    p_status = sub.add_parser("status", help="what is covered, stale, or never read here, as JSON")
    p_status.set_defaults(handler=cmd_status)

    p_sweep = sub.add_parser(
        "sweep", help="exit 0 nothing owed, 1 a unit owes a read, 2 could not run"
    )
    p_sweep.set_defaults(handler=cmd_sweep)

    p_report_path = sub.add_parser(
        "report-path", help="where each named unit's reviewer writes its report, as JSON"
    )
    p_report_path.add_argument(
        "--unit",
        required=True,
        action="append",
        metavar="KEY=DIGEST",
        help="a unit key and the digest the reviewer is handed, repeatable",
    )
    p_report_path.set_defaults(handler=cmd_report_path)

    p_record = sub.add_parser(
        "record",
        help=(
            "record a full-content pass over one or more units, each from the report its reviewer"
            " wrote at the path report-path names"
        ),
    )
    p_record.add_argument(
        "--reviewer", required=True, help=f"one of: {', '.join(sorted(REVIEWERS))}"
    )
    p_record.add_argument(
        "--unit",
        required=True,
        action="append",
        metavar="KEY=DIGEST",
        help="a unit key and the digest the reviewer read, repeatable",
    )
    p_record.add_argument(
        "--target",
        default=None,
        help=(
            f"target branch (default {DEFAULT_TARGET})"
            ", whose merge-base against this branch is stamped as hubCommit"
        ),
    )
    p_record.set_defaults(handler=cmd_record)

    p_prune = sub.add_parser(
        "prune",
        help=(
            "retire the pass recorded against a unit the tree no longer holds, refusing any key"
            " the tree still holds or no pass names"
        ),
    )
    p_prune.add_argument(
        "--unit",
        required=True,
        action="append",
        metavar="KEY",
        help="a key status lists under orphanedPasses, repeatable",
    )
    p_prune.set_defaults(handler=cmd_prune)

    p_report = sub.add_parser(
        "report", help="render the burn-down from the ledger to standard output, as Markdown"
    )
    p_report.set_defaults(handler=cmd_report)

    args = parser.parse_args(argv)
    code = EXIT_CANNOT_RUN
    try:
        code = int(args.handler(args))
        return code
    except CannotRun as exc:
        emit(f"canonical-review: {exc}", sys.stderr)
        return EXIT_CANNOT_RUN
    # A reader that closes early, `| head -1` being the ordinary case, otherwise raises here.
    # It then raises again during the interpreter's own shutdown flush, which exits 120, outside the contract.
    except BrokenPipeError:
        # A backstop only, since `emit` absorbs a closed reader at the point of writing.
        # Whatever verdict was reached is still the honest answer.
        local_review.silence(sys.stdout)
        local_review.silence(sys.stderr)
        return code
    # A crash is the check not having run, so it reports the boundary code.
    # Falling through to the interpreter's own exit 1 would read as the not-covered verdict.
    # A capture point folding that exit reports an execution boundary as a gate finding.
    # A last resort rather than a path with a known caller.
    # That is because every git call goes through local_review.git.
    # That function reports an OSError or a timeout as CannotRun above.
    # Reached in the tests by raising through `units`, because a handler nothing exercises is one nobody knows still folds the code it promises.
    except Exception as exc:  # noqa: BLE001
        emit(f"canonical-review: unexpected failure ({type(exc).__name__}: {exc})", sys.stderr)
        return EXIT_CANNOT_RUN


received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal in `received` and raise KeyboardInterrupt, so both unwind one path.

    A later signal is passed over, since it would cut the unwinding short. One is the SIGTERM that
    `uv run` forwards to a process group the terminal's SIGINT already reached.
    A later signal can start inside this handler, so a call from this frame returns too.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    raise KeyboardInterrupt


def run(argv: list[str] | None = None) -> int | signal.Signals:
    """Run main, returning its status, or the signal that interrupted it once the unwind ran.

    The unwind releases the ledger lock and removes a ledger write not yet renamed into place. A
    SIGINT inherited as ignored, as a background child's is, stays ignored.
    Each interrupt write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main(argv)
    except KeyboardInterrupt:
        signum = signal.Signals(received[0] if received else signal.SIGINT)
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        with contextlib.suppress(OSError):
            print(f"canonical_review.py: interrupted by {signum.name}.", file=sys.stderr)
        with contextlib.suppress(OSError):
            sys.stderr.flush()
        return signum


def reraise(signum: signal.Signals) -> None:
    """End this process by `signum`, so a caller sees the signal rather than an exit status.

    Where the signal does not end it, as on Windows or as PID 1, it leaves through `os._exit`.
    A normal exit's shutdown flush would retry a write `run` gave up on, and exit 120.
    """
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


if __name__ == "__main__":
    status = run()
    if isinstance(status, signal.Signals):
        reraise(status)
    sys.exit(status)
