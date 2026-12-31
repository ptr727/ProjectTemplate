#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2", "pyyaml==6.0.3"]
# ///
"""Generate the GitHub and Claude-compatible copies of .agents/skills/.

.agents/skills/ is the one hand-authored source: Codex and opencode read it directly with no
install step. Claude Code never scans that path, only .claude/skills/ or a plugin's own skills/
directory, so this script materializes a plugin (.claude-plugin/fleet-skills/) that
.claude-plugin/marketplace.json publishes. GitHub Copilot discovers repository skills under
.github/skills/, so the script also materializes that tree. .agents/skills/ stays the single
place a skill is ever hand-edited, its include regions excepted, since those are generated from
the files they name.

A skill reads whole in isolation, and a rule has one home. So the text a skill needs from that
home is generated into it rather than copied. A region between `<!-- include: <path> > <heading> -->`
and `<!-- /include -->` is filled with the body under that heading. --check fails when a region
differs from what its source renders now. The key is the root-relative path, then ` > `, then the
heading text, the delimiter canonical_review.py also keys a unit on. A region sits in a file this
script walks. That is the Markdown under each .agents/skills/<name>/ directory carrying a SKILL.md,
plus the files INCLUDE_DESTINATIONS declares. The declared files are how a surface the walk would
otherwise miss stops restating a rule by hand.

Usage: uv run --no-project --script scripts/build_dist.py [--check]

With no flag it fills include regions, then regenerates the distributions. --check is read-only.
It exits 0 clean, 1 stale, and 2 on a real failure. So a caller reading the exit code can tell a
finding apart from the check itself not having run. A real failure is a symlink under
.agents/skills/, an unreadable file, or an include region it cannot render. So is an
INCLUDE_DESTINATIONS entry that is stale, carried, or measured against a manifest it cannot read.
So is a skill whose frontmatter description is over DESCRIPTION_LIMIT.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Sequence
    from typing import Any, Protocol

    from fidelity_text import CodeBlock, Heading, LinkDefinition

    class _Reader(Protocol):
        """The part of spec/fidelity_text.py this script reads, which loads on first use."""

        def section_key(self, name: str) -> str: ...

        def heading_regions(
            self, text: str, key: Callable[[str], str], want: str
        ) -> list[tuple[Heading, int | None]]: ...

        def code_blocks(self, text: str) -> list[CodeBlock]: ...

        def code_lines(self, text: str) -> frozenset[int]: ...

        def link_definitions(self, text: str) -> list[LinkDefinition]: ...


ROOT = Path(__file__).resolve().parent.parent
SKILLS_SRC = ROOT / ".agents" / "skills"
PLUGIN_NAME = "fleet-skills"
DIST_PLUGIN = ROOT / ".claude-plugin" / PLUGIN_NAME
PLUGIN_MANIFEST = DIST_PLUGIN / ".claude-plugin" / "plugin.json"
# One digest file per skill rather than one stamp over every skill's bytes, so two branches editing two skills touch two files and merge.
# Under the plugin root and not under .github/skills/, which spec/files.json carries whole to every fleet repository.
DIGEST_DIR = DIST_PLUGIN / ".source-digests"
GITHUB_SKILLS = ROOT / ".github" / "skills"
DESCRIPTION_LIMIT = 1024


def skill_names() -> list[str]:
    """Every .agents/skills/<name>/ directory that carries a SKILL.md, sorted for a stable digest."""
    if not SKILLS_SRC.is_dir():
        return []
    return sorted(p.name for p in SKILLS_SRC.iterdir() if (p / "SKILL.md").is_file())


def reject_symlinks(skill_dir: Path) -> None:
    """Raise if `skill_dir` itself, or anything in its tree, is a symlink.

    .agents/skills/ is the one hand-authored source, with no legitimate reason to hold a symlink.
    Path.is_file() and read_bytes() both dereference one, and so does shutil.copytree() by
    default. So an unnoticed symlink there would let the digest and the generated plugin silently
    include content from outside this tree, tracked or not. `skill_dir` itself needs its own
    check. rglob("*") only yields paths *inside* the directory it walks. So a skill directory that
    is itself a symlink to another tree would walk straight into that tree. The walk would never
    see (or flag) the root symlink node.
    """
    if skill_dir.is_symlink():
        raise ValueError(f"{skill_dir} is a symlink; .agents/skills/ must contain only real files")
    for p in skill_dir.rglob("*"):
        if p.is_symlink():
            raise ValueError(f"{p} is a symlink; .agents/skills/ must contain only real files")


def skill_description(name: str) -> str | None:
    """The parsed `description` of a skill's SKILL.md frontmatter, or None where it states none.

    Measured on the YAML-parsed string rather than the raw lines, since a folded block scalar's
    indentation and line breaks are not characters a loader keeps. PyYAML is imported here rather
    than at module level because skills_install.py imports this module under a plain python3.
    """
    import yaml

    path = SKILLS_SRC / name / "SKILL.md"
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---":
        return None
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError(f"{path}: frontmatter opens with --- and never closes") from None
    try:
        meta: object = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: frontmatter is not valid YAML: {exc}") from None
    if meta is None:
        return None
    if isinstance(meta, dict):
        description: object = meta.get("description")
        if description is None or isinstance(description, str):
            return description
        raise ValueError(f"{path}: frontmatter description is not a string")
    raise ValueError(f"{path}: frontmatter is not a mapping")


def check_descriptions(names: Iterable[str]) -> None:
    """Raise if any named skill's description is longer than DESCRIPTION_LIMIT characters.

    DESCRIPTION_LIMIT is the Agent Skills specification's documented maximum. A loader can keep only
    a description's head. The tail is where a description names the sibling skill that wins a
    shared trigger. So a description past the limit loses its routing silently. Only a trim repairs
    it, which is why this is a refusal rather than a stale result.
    """
    over = []
    for name in names:
        reject_symlinks(SKILLS_SRC / name)
        description = skill_description(name)
        if description is not None and len(description) > DESCRIPTION_LIMIT:
            over.append(f"{name} ({len(description)})")
    if over:
        raise ValueError(
            f"Skill description over the {DESCRIPTION_LIMIT}-character Agent Skills limit: "
            f"{', '.join(over)}. Trim it in .agents/skills/<name>/SKILL.md, moving narrative into the body."
        )


def tree_digest(root: Path, names: Iterable[str]) -> str:
    """One digest over every file under `root/<name>` for each name, order-independent per skill.

    Rooted at an arbitrary directory rather than hardcoding SKILLS_SRC. So the same function
    hashes both the source tree and the generated tree. That lets is_stale() compare the two
    directly instead of trusting a stored digest to still describe what was actually generated.

    Names are hashed in the fixed sorted order the caller already produced. Each skill's own files
    are hashed in a second stable sort. So an unrelated filesystem listing order never changes the
    digest on a machine where nothing changed.
    """
    h = hashlib.sha256()
    for name in names:
        skill_dir = root / name
        reject_symlinks(skill_dir)
        h.update(name.encode("utf-8"))
        # Sorted by the same .as_posix() key that gets hashed, not by raw Path comparison.
        # Path ordering follows the platform's native separator.
        # Two OSes can sort an identical file set into a different order and hash it into a different digest.
        # That holds even though the bytes hashed per file already agree via .as_posix() below.
        files = sorted(
            (f for f in skill_dir.rglob("*") if f.is_file()),
            key=lambda f: f.relative_to(root).as_posix(),
        )
        for f in files:
            h.update(f.relative_to(root).as_posix().encode("utf-8"))
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


def skill_digest(name: str) -> str:
    """The digest of one skill's authored files, which is what its stamp under DIGEST_DIR holds."""
    return tree_digest(SKILLS_SRC, [name])


def has_exact_entries(root: Path, names: Iterable[str], directories: bool) -> bool:
    """Whether `root` exists and holds exactly one entry per name, each a directory or each a file."""
    if not root.is_dir() or root.is_symlink():
        return False
    entries = list(root.iterdir())
    # A symlink satisfies is_dir() and is_file(), which follow it, so an entry pointing outside the tree would otherwise pass as generated content.
    shaped = all(
        not entry.is_symlink() and (entry.is_dir() if directories else entry.is_file())
        for entry in entries
    )
    return shaped and {entry.name for entry in entries} == set(names)


def has_exact_skill_directories(root: Path, names: Iterable[str]) -> bool:
    """Whether `root` exists and contains only the expected skill directories."""
    return has_exact_entries(root, names, directories=True)


def expected_manifest(names: Iterable[str]) -> dict[str, object]:
    """The plugin.json content `names` should produce, entirely deterministic.

    The one source is_stale() compares the actual manifest against. So a hand-edited field of
    any kind (not only "skills") is caught the same way a hand-edited "skills" list already was.
    """
    return {
        "name": PLUGIN_NAME,
        "version": "0.0.0",
        "description": "Fleet-wide agent rules and per-language conventions packaged as Claude "
        "Code Skills, generated from .agents/skills/.",
        "author": {"name": "ptr727"},
        "skills": [f"./skills/{name}" for name in names],
    }


def write_plugin_manifest(names: Iterable[str]) -> None:
    PLUGIN_MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    manifest = expected_manifest(names)
    # LF, matching this repo's JSON default (.editorconfig `[*] end_of_line = lf`).
    # Explicit, not the platform default.
    # A Windows host writing plain LF (newline=None) would translate it to CRLF on write, which disagrees with this repo's LF default.
    PLUGIN_MANIFEST.write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


# --- Include regions -------------------------------------------------------------------------
# A skill has to read whole in isolation, and a rule has one home.
# So the text a skill needs from that home is generated into it rather than copied.
# The region is filled in the authored tree itself, because Codex and opencode read .agents/skills/ directly.
# So a region left empty there would hand them a skill with a hole in it.
# The generated trees then mirror the filled source.
# A file the walk would otherwise miss holds a region only where INCLUDE_DESTINATIONS names it.
# That is the mechanism for a rule with one home that a hub surface outside the skills tree would otherwise restate.
# .agents/skills/README.md is such a file despite sitting in that tree, because the walk visits the skill directories rather than the tree containing them.

# The same `<path> > <heading>` vocabulary canonical_review.py keys a unit on, defined here because that engine imports this module.
SECTION_DELIM = " > "
# Sources resolve against the repository root, so a key reads the same in a skill, a finding, and the review ledger.
INCLUDE_ROOT = ROOT
# The files the walk would otherwise miss that may hold an include region, declared one at a time rather than discovered.
# Only a walked file is written.
# So a region in a file on neither this tuple nor skill_documents() reads filled to whatever includes it while staying empty on disk.
# That is the refusal filled_lines() raises.
# Discovery is wrong here even though it would spare the maintenance.
# Whether a file may hold generated text is a judgment about where that text ends up.
# It is not a property of where the file sits.
# Nothing spec/files.json carries hub content from belongs here, and manifest_carried_destination() refuses one rather than leaving the rule to a reader.
# A carrier receives the filled text either way, since carriage copies this repository's committed bytes and a fill has already written them.
# So a region never arrives empty, and markers reaching a carrier are not themselves the problem.
# The generated mirrors already carry live markers to every repository, and are safe doing it.
# That is because regenerate() rebuilds them wholesale from the authored tree on every run.
# So nothing in them can hold text its source no longer renders.
# A carried authored file is copied rather than rebuilt.
# So a region in one would put generated text into a file its carrier holds as its own.
# That is what this refuses.
# Empty today, deliberately.
# The surfaces that drift restate a rule in their own words for their own audience rather than copying it.
# An include fills a region with a heading's whole body.
# Given both, every one of those surfaces is a pointer instead.
# Declared empty rather than left out.
# That is because the mechanism is what a restatement measured as copy-shaped needs, and the tuple is where that first one is named.
INCLUDE_DESTINATIONS: tuple[str, ...] = ()
_INCLUDE_START = re.compile(r"^<!--\s*include:\s*(?P<key>\S.*?)\s*-->$")
_INCLUDE_END = re.compile(r"^<!--\s*/include\s*-->$")
# A near miss: a comment beginning like a marker that neither pattern above accepts.
# The near-miss pattern is case-folded, so a capitalized one is caught too.
# It also matches on any run of dashes, so the three-dash opener a hand types on both markers is caught rather than read as content.
_INCLUDE_LIKE = re.compile(r"^<!--+\s*/?\s*include\b", re.IGNORECASE)
# CommonMark's three-space bound, held for a marker line in any container.
_MAX_INDENT = 3


# Deliberately lru_cache(maxsize=None) rather than functools.cache, which needs 3.9, and the noqa below is what stops ruff rewriting it back under this repo's own py313 target.
# The module scripts/skills_install.py imports this one at module scope, and host-setup/*/install-skills.* and scripts/skills_install.sh each commit to Python 3.7+, because that path runs before the fleet's own toolchain exists to install a newer interpreter.
# So functools.cache here would raise AttributeError at import on 3.7 and 3.8, breaking the one path that has to survive an old host.
# The python3 entry in spec/host-tools.json records that 3.7 floor and why it sits below the fleet's own.
@functools.lru_cache(maxsize=None)  # noqa: UP033
def _fidelity_text() -> _Reader:
    """spec/fidelity_text.py, imported on first use rather than at module import, then held.

    Imported lazily because scripts/skills_install.py imports this module under a plain python3,
    where markdown-it-py may be absent, and installing never fills a region. So the install path
    loads nothing from spec/ and no third-party library.
    """
    spec = str(ROOT / "spec")
    if spec not in sys.path:
        sys.path.insert(0, spec)
    import fidelity_text

    return fidelity_text


def _code_lines(lines: Iterable[str]) -> frozenset[int]:
    """The indexes of `lines` inside a code block, read by spec/fidelity_text.py.

    One reading of CommonMark across the fidelity checks, the review ledger, and this generator,
    rather than a second one here that could disagree with them.
    """
    return _fidelity_text().code_lines("\n".join(lines))


def _lf(text: str) -> str:
    """`text` with every line ending as LF, so a scan sees one line shape whatever the file carries."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_lines(path: Path) -> tuple[list[str], str, bool]:
    """`(lines, newline, mixed)` for a text file, with the newline the file uses kept for writing it back.

    Detected from the bytes rather than assumed. That is because a generated rewrite that flattened
    a CRLF file to LF would be the line-ending corruption GOVERNANCE.md "Verification Discipline"
    names. A file mixing the two cannot be written back as it was. So `mixed` lets a caller refuse to
    render into one rather than rewrite it to one ending. UnicodeDecodeError is a ValueError,
    which is the exit-2 path a caller already reads as the check itself not having run.
    """
    data = path.read_bytes()
    crlf = data.count(b"\r\n")
    lone_cr = data.count(b"\r") - crlf
    lone_lf = data.count(b"\n") - crlf
    mixed = sum(1 for count in (crlf, lone_cr, lone_lf) if count) > 1
    newline = "\r\n" if crlf else "\r" if lone_cr else "\n"
    return _lf(data.decode("utf-8")).split("\n"), newline, mixed


def _marker(
    line: str, in_code: bool, where: str
) -> tuple[re.Match[str] | None, re.Match[str] | None]:
    """One line's marker match: `(start_match, end_match)`, both None for a line inside a code block.

    A marker shown inside a code sample is content rather than a region boundary, whether the
    sample is fenced or indented. Showing a marker in a code sample is how the skill-lifecycle skill documents the syntax.
    Outside a code sample, a line that begins like a marker and matches neither form is refused rather
    than read as content. So is a marker indented past the three-space bound, measured in columns with
    a tab reaching the next four-column stop as CommonMark reads it. One in a list item whose content
    column is four is an example, which GitHub renders as a region nothing fills. That is because
    content is exactly what leaves a region unfilled while --check exits 0. `where` names the file and
    line the refusal reports.
    """
    if in_code:
        return None, None
    text = line.lstrip(" \t")
    width = len(line[: len(line) - len(text)].expandtabs(4))
    text = text.rstrip()
    opens, closes = _INCLUDE_START.match(text), _INCLUDE_END.match(text)
    if opens is None and closes is None and _INCLUDE_LIKE.match(text):
        raise ValueError(
            f"{where}: {text!r} begins like an include marker and matches neither form,"
            " so it would be read as content and leave a region unfilled"
        )
    if width > _MAX_INDENT and (opens or closes):
        raise ValueError(
            f"{where}: {text!r} is indented {width} columns, past the three-space bound,"
            " so it would be read as content and leave a region unfilled"
        )
    return opens, closes


def _exact_case(rel: str, parts: Iterable[str]) -> None:
    """Refuse a key whose spelling differs from the tree's, so a key resolves alike on every host.

    A case-insensitive filesystem would resolve `agents.md` to `AGENTS.md`. So a region keyed that
    way would fill on a macOS or Windows host and exit 2 on Linux CI.
    """
    current = INCLUDE_ROOT
    for part in parts:
        if part not in os.listdir(current):
            raise ValueError(f"include source {rel!r} is not spelled as the tree spells it")
        current = current / part


def include_source(rel: str) -> Path:
    """The file an include key names, refused where it could name anything but authored text under the root.

    A generated tree is never a source. That is because its text is this script's own output. It is
    also because a region filled from one would round-trip through the mirror it exists to keep honest. A path
    that resolves to anything but itself went through a symlink. A symlink on the way could reach
    outside the root or into a generated tree under a name that looks fine lexically. So none is
    followed.
    """
    parts = PurePosixPath(rel)
    if not rel or parts.is_absolute() or ".." in parts.parts or parts.as_posix() != rel:
        raise ValueError(
            f"include source {rel!r} is not a plain path relative to the repository root"
        )
    path = INCLUDE_ROOT / parts
    if not path.is_file():
        raise ValueError(f"include source {rel!r} is not a file under the repository root")
    _exact_case(rel, parts.parts)
    resolved = path.resolve()
    if resolved != INCLUDE_ROOT.resolve() / parts:
        raise ValueError(f"include source {rel!r} is reached through a symlink")
    for generated in (DIST_PLUGIN, GITHUB_SKILLS):
        target = generated.resolve()
        if resolved == target or target in resolved.parents:
            raise ValueError(
                f"include source {rel!r} is under a generated tree, which is never a source"
            )
    return path


def _trailing_definitions(lines: Sequence[str], start: int, reader: _Reader) -> int:
    """The line where the file's trailing link-reference definitions begin, or `len(lines)` where none trail it.

    Only a body running to the end of the file reaches them, and they belong to the whole document rather than to its last section.
    Copied into a skill, each one is a definition nothing there uses.
    The parser decides which lines a definition spans, so a line it ends a definition before is content.
    The HTML comments that group them by type belong to the block too.
    The walk goes back from the end and stops at the first line that is none of these, or at `start`.
    """
    text = "\n".join(lines)
    owner = {index: d.line for d in reader.link_definitions(text) for index in range(d.line, d.end)}
    cut = len(lines)
    found = False
    index = len(lines) - 1
    while index > start:
        stripped = lines[index].strip()
        if index in owner:
            cut = index = owner[index]
            found = True
        elif stripped.startswith("<!--") and stripped.endswith("-->"):
            cut = index
        elif stripped:
            break
        index -= 1
    return cut if found else len(lines)


def heading_body(lines: Sequence[str], heading: str, key: str) -> list[str]:
    """The lines under the one heading whose text case-folds to `heading`, up to the next heading at its level or above.

    Any level from two down. So a key can name a GOVERNANCE.md section, an AGENTS.md subsection, or
    a section of a sibling skill with one vocabulary. The region comes from spec/fidelity_text.py
    `heading_regions`, which its `extract_anchored` also uses. Only a top-level `#` heading counts.
    One inside a code block, a blockquote, or a list item is content to both, and so is a setext
    heading.
    They match on the parsed text case-folded, so a re-cased heading still resolves. Two matches are
    two answers to one question, refused rather than resolved to the first. A body ends at any
    heading of its level or above, level one included. One that runs to the end of the file ends
    before the file's trailing link-reference definitions instead, which belong to the whole
    document. A manifest section, which spec/fidelity_text.py `sections` decides, ends only at the
    next level-two heading.
    """
    reader = _fidelity_text()
    want = reader.section_key(heading)
    text = "\n".join(lines)
    # Every level, so a level-one heading ends a body, though a key names level two down.
    # That is because a level-one heading is a document's title rather than a section a skill would carry.
    regions = reader.heading_regions(text, reader.section_key, want)
    matches = [(h.line, end) for h, end in regions if h.level > 1]
    if not matches:
        raise ValueError(f"include {key!r}: no heading {heading.strip()!r} in its source")
    if len(matches) > 1:
        raise ValueError(
            f"include {key!r}: {len(matches)} headings match, so the region cannot choose one"
        )
    start, end = matches[0]
    if end is None:
        end = _trailing_definitions(lines, start, reader)
    blocks = [b for b in reader.code_blocks(text) if start < b.start < end]
    if any(b.fenced and not b.closed for b in blocks):
        # A fence the body leaves open would swallow the end marker on the next scan and blame the skill for a defect in its source.
        # One a container ends is refused too.
        # An end marker indented to a list item's content continues that item past the blank line the fill writes.
        raise ValueError(f"include {key!r}: the heading's body leaves a code fence open")
    code = reader.code_lines(text)
    # The source's own region markers belong to its regions, not to the text they enclose.
    # A copied marker would open a region inside the one being filled on the next scan.
    # Dropping a marker leaves the blank line the fill put on each side of it beside the source's own.
    # Two blanks in a row are what markdownlint refuses in a file nobody may hand-edit.
    # Inside a code block a doubled blank is the sample's own text, so it stays.
    body: list[str] = []
    for index in range(start + 1, end):
        line = lines[index]
        opens, closes = _marker(line, index in code, f"include {key!r} source line {index + 1}")
        blank = not line.strip()
        doubled = index not in code and blank and body and not body[-1].strip()
        if opens is None and closes is None and not doubled:
            body.append(line)
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    if not body:
        # Rendering nothing would leave two blank lines between the markers, which markdownlint refuses in a file nobody may hand-edit.
        raise ValueError(
            f"include {key!r}: the heading's body is empty, so there is nothing to include"
        )
    return body


def include_body(key: str, stack: tuple[Path, ...]) -> list[str]:
    """What the region for `key` holds: the named heading's body, taken from the source as it renders now."""
    rel, delimiter, heading = key.partition(SECTION_DELIM)
    if not delimiter or not heading.strip():
        raise ValueError(f"include key {key!r} is not '<path>{SECTION_DELIM}<heading>'")
    lines, _, _ = filled_lines(rel, stack)
    return heading_body(lines, heading, key)


def filled_lines(rel: str, stack: tuple[Path, ...] = ()) -> tuple[list[str], str, bool]:
    """`(lines, newline, has_regions)` for `rel` with every include region holding its source's current content.

    Recursive, so a region filled from a file that carries regions of its own reads the text that
    file renders rather than its markers. A cycle is refused by the path that would loop, compared
    as files rather than as spellings. So an alias through a directory symlink cannot slip past.
    A file with no region comes back exactly as read, so filling it never rewrites anything.
    It is still decoded to be scanned, so one that is not UTF-8 is refused either way.
    """
    path = include_source(rel)
    if any(path.samefile(seen) for seen in stack):
        raise ValueError(f"include cycle: {' -> '.join(str(seen) for seen in (*stack, path))}")
    lines, newline, mixed = _read_lines(path)
    out = []
    has_regions = False
    code = _code_lines(lines)
    index = 0
    while index < len(lines):
        line = lines[index]
        opens, closes = _marker(line, index in code, f"{rel}:{index + 1}")
        if closes is not None:
            raise ValueError(f"{rel}:{index + 1}: an include end marker with no region open")
        if opens is None:
            out.append(line)
            index += 1
            continue
        if mixed:
            raise ValueError(
                f"{rel} mixes line endings, so a region in it cannot be rendered without rewriting the rest"
            )
        if rel not in INCLUDE_DESTINATIONS and rel not in skill_documents():
            # Only the files the walk visits are written, so a region anywhere else would read filled to an includer while staying empty on disk.
            # The tuple is read directly rather than through include_documents().
            # That is because this test runs once per region, while the validation behind that call answers the same question for every declared path each time.
            # Nothing is lost by skipping it here, since include_drift() and fill_includes() both walk include_documents() before any region is read.
            # So a stale declaration has already raised.
            raise ValueError(
                f"{rel}:{index + 1}: an include region in a file the generator does not walk is never filled,"
                f" so add {rel!r} to INCLUDE_DESTINATIONS or move the region under a skill's own directory"
            )
        key: str = opens.group("key")
        end = None
        for probe in range(index + 1, len(lines)):
            nested, closing = _marker(lines[probe], probe in code, f"{rel}:{probe + 1}")
            if nested is not None:
                raise ValueError(
                    f"{rel}:{probe + 1}: an include region opens inside the one at line {index + 1}"
                )
            if closing is not None:
                end = probe
                break
        if end is None:
            raise ValueError(f"{rel}:{index + 1}: the include region for {key!r} has no end marker")
        # One blank line on each side.
        # So a body starting with a list or a heading satisfies the blank-line rules markdownlint holds the rest of the tree to.
        out.extend([line, "", *include_body(key, (*stack, path)), "", lines[end]])
        has_regions = True
        index = end + 1
    return out, newline, has_regions


def filled_bytes(rel: str) -> bytes:
    """The bytes `rel` holds once its include regions are current, or its bytes as they are when it has none."""
    lines, newline, has_regions = filled_lines(rel)
    if not has_regions:
        return (INCLUDE_ROOT / rel).read_bytes()
    return newline.join(lines).encode("utf-8")


def skill_documents() -> list[str]:
    """Every Markdown file under the authored skills tree, as root-relative POSIX paths.

    Symlinks are refused before the walk, since a fill writes through whatever the walk found.
    Symlinks are also refused because a skill directory that is a symlink would put generated text into the tree it points at.
    """
    out: list[str] = []
    for name in skill_names():
        reject_symlinks(SKILLS_SRC / name)
        out.extend(
            f.relative_to(INCLUDE_ROOT).as_posix()
            for f in (SKILLS_SRC / name).rglob("*.md")
            if f.is_file()
        )
    return sorted(out)


# The baseline fidelities under which this repository hands a carrier any content of its own, which is that enum's every value but presence.
# The interface level is in the set although spec/fidelity-model.md checks only its contract rather than its body.
# That is because a region inside a declared contract is content this repository still wrote.
# Scoped to baseline deliberately: a trees entry declares verbatim-tree, which carries content too, and is matched on its source below rather than through this set.
# Presence carries none and is also the default.
# So an entry declaring it and one naming a path alone are the same declaration spelled two ways.
# Reading any fidelity as carrying would answer differently for the two.
# So a manifest edit respelling one entry would change what this function says about it.
# README.md, which spec/fidelity-model.md names as a presence file, is spelled the bare way today.
_CARRYING_FIDELITIES = frozenset({"intent", "verbatim", "interface"})


def _manifest_entries(manifest: object, key: str) -> list[dict[str, Any]]:
    """The list under `key`, refused rather than coerced where the manifest is not the shape expected.

    json.loads accepts any JSON. So a manifest that is a list, or one whose baseline holds a
    string, would otherwise reach .get() and raise AttributeError. main() does not catch that, so
    it surfaces as an uncaught traceback exiting 1, the code a caller reads as stale.

    A key that is absent is refused rather than read as declaring nothing. That is because both are
    required by spec/files.schema.json and spec/validate.py names each one it does not find. A
    truncated manifest read as declaring nothing would report every carried file as uncarried.
    That is the one answer this function must never give by accident. ValueError
    rather than the TypeError ruff prefers, and the noqa below is what holds it. main() catches
    ValueError and OSError. So a TypeError raised here would escape as the uncaught traceback this
    function exists to prevent. A malformed data file is a bad value in it, not a caller's type
    error.
    """
    if not isinstance(manifest, dict):
        raise ValueError(  # noqa: TRY004
            "spec/files.json is not an object, so its declarations cannot be read"
        )
    if key not in manifest:
        raise ValueError(f"spec/files.json declares no {key!r}, which its schema requires")
    entries: object = manifest[key]
    if not isinstance(entries, list):
        raise ValueError(  # noqa: TRY004
            f"spec/files.json {key!r} is not a list, so its declarations cannot be read"
        )
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"spec/files.json {key!r} holds a non-object entry")  # noqa: TRY004
    return entries


def tree_source(source: object) -> str:
    """`source` reduced to the plain root-relative form the prefix test compares.

    The schema requires a source to be a non-empty string other than ".", and constrains its
    spelling no further. So one tree is spellable "docs", "docs/", "./docs", "/docs", "//docs",
    "docs//sub", and "docs/./sub" among others. A prefix test over the raw string admits a destination inside
    every spelling but the plainest. So splitting into path segments answers all of them at once.

    A reduction that comes back empty is refused, since it names the repository root. It is also refused because a tree
    carrying everything is not a thing the manifest can mean. The schema forbids the two plainest
    spellings of it, "" and ".", and permits others that reduce the same way, "./" among them. So
    the reduction decides this rather than the spelling. Reading one as a tree instead would refuse
    every declared destination under it while blaming the destination, where the source is what
    needs fixing.

    A source that is absent or not a string is refused for the same reason a non-string fidelity
    is. A ".." segment is refused rather than resolved, since a source reaching outside the
    tree it names is a manifest defect. It is also refused because resolving it here would decide silently what that source
    meant. Skipping any of them would leave the tree unmatched. So every destination inside it
    would read as uncarried, which is the answer this must never give by accident.
    """
    if not isinstance(source, str):
        raise ValueError(  # noqa: TRY004
            f"spec/files.json declares a tree whose source is {source!r} rather than a string"
        )
    # An anchor is matched on its leading slash rather than by name.
    # That is because POSIX keeps a doubled one as its own "//" part, and dropping only "/" leaves that anchor in the join.
    parts = [
        part
        for part in PurePosixPath(source.strip()).parts
        if part != "." and not part.startswith("/")
    ]
    if ".." in parts:
        raise ValueError(f"spec/files.json tree source {source!r} carries a '..' segment")
    if not parts:
        raise ValueError(
            f"spec/files.json tree source {source!r} reduces to the repository root, which no tree may name"
        )
    return "/".join(parts)


def manifest_carried_destination(rel: str, manifest: object) -> dict[str, Any] | None:
    """The `manifest` entry that would carry `rel`'s bytes to another repository, or None.

    A destination is written by the fill and then committed, and carriage copies committed bytes.
    So a carried destination hands every carrying repository generated text. That text sits inside
    a file the repository holds as its own and never rebuilds. The generated mirrors carry markers
    to every repository already and are safe doing it for the opposite reason. The reason is that
    regenerate() rebuilds them wholesale from the authored tree on every run. So the manifest
    decides this rather than the author of the tuple. A baseline entry naming a path alone carries no content and is
    therefore not such an entry, which is what distinguishes README.md from GOVERNANCE.md here. An
    entry's reference is read as well as its path, since a reference names the hub file a carrier's
    own copy is made from. So declaring one hands every carrier of that entry a region under
    whatever name it holds the copy under.
    """
    for entry in _manifest_entries(manifest, "baseline"):
        if entry.get("reference") == rel:
            return entry
        fidelity: object = entry.get("fidelity")
        if fidelity is not None and not isinstance(fidelity, str):
            # Hashed against the set below, so a list or an object here raises TypeError, which main() does not catch.
            raise ValueError(
                f"spec/files.json baseline entry for {entry.get('path')!r} declares a non-string fidelity"
            )
        if entry.get("path") == rel and (
            fidelity in _CARRYING_FIDELITIES or entry.get("sections") or entry.get("reference")
        ):
            return entry
    for tree in _manifest_entries(manifest, "trees"):
        source = tree_source(tree.get("source"))
        # A tree carries everything under it, so a destination inside one is carried whether or not the manifest names the file.
        if rel == source or rel.startswith(f"{source}/"):
            return tree
    return None


def include_destinations() -> list[str]:
    """The declared non-skill destinations, refused where writing generated text into one would be wrong.

    Each is held to the path rules include_source() holds a source to, because filling a region
    rewrites the file it sits in. So each of these is worse to write than to read:

    - a path that does not exist
    - a path spelled differently from the tree
    - a path reached through a symlink
    - a path that lands in a generated tree

    Each is then held to the manifest, per manifest_carried_destination() above.

    What this proves is that every declared path is one a region may be written into, not that any
    of them holds a region. A declaration left behind after its region was deleted names a real
    file and passes here, and nothing detects it.

    The manifest is read once, and only where the tuple has an entry. That is because
    include_documents() reaches this on every walk, and an ordinary build declares nothing for it
    to answer about. Where the tuple does have an entry, a manifest that cannot be read is refused
    rather than read as carrying nothing. So is one that parses into something other than the
    shape it declares. A check that waves a declaration through because it could not run has
    stopped checking. That is the reason for the refusal.
    """
    if not INCLUDE_DESTINATIONS:
        return []
    path = INCLUDE_ROOT / "spec" / "files.json"
    try:
        manifest: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"INCLUDE_DESTINATIONS is not empty and {path} could not be read, so whether a"
            f" declared destination is carried to other repositories cannot be decided: {exc}"
        ) from exc
    for rel in INCLUDE_DESTINATIONS:
        try:
            include_source(rel)
        except ValueError as exc:
            raise ValueError(f"INCLUDE_DESTINATIONS entry {rel!r}: {exc}") from exc
        if manifest_carried_destination(rel, manifest) is not None:
            raise ValueError(
                f"INCLUDE_DESTINATIONS entry {rel!r} is carried to other repositories by"
                " spec/files.json, which would hand each of them a region no build of theirs can refresh"
            )
    return list(INCLUDE_DESTINATIONS)


def include_documents() -> list[str]:
    """Every file an include region may sit in: the authored skills tree, plus the declared destinations.

    The two halves are found differently on purpose. A skill document is discovered, since the walk
    that copies it into both mirrors visits it anyway. It is also discovered because every Markdown
    file under an authored skill is already generated content downstream of this script. A
    destination outside that tree is named in INCLUDE_DESTINATIONS instead, since nothing else
    would visit it. It is also named there because the choice to put generated text there is a
    decision to review rather than a directory to scan.
    """
    return sorted({*skill_documents(), *include_destinations()})


def include_drift() -> list[str]:
    """Authored files whose include regions differ from what their sources render now.

    A hand edit inside a region and a source edit nobody regenerated for both land here. A source
    heading that no longer resolves raises instead, since regenerating cannot repair a key.
    """
    return [
        rel for rel in include_documents() if filled_bytes(rel) != (INCLUDE_ROOT / rel).read_bytes()
    ]


def fill_includes() -> list[str]:
    """Rewrite every authored file whose include regions are behind their sources, and return those paths."""
    changed = []
    for rel in include_documents():
        path = INCLUDE_ROOT / rel
        rendered = filled_bytes(rel)
        if rendered != path.read_bytes():
            path.write_bytes(rendered)
            changed.append(rel)
    return changed


def regenerate() -> list[str]:
    names = skill_names()
    check_descriptions(names)
    # Before the copy, so the mirrors carry the filled text and the digests hash it.
    fill_includes()
    if DIST_PLUGIN.is_symlink() or DIST_PLUGIN.is_file():
        DIST_PLUGIN.unlink()
    elif DIST_PLUGIN.is_dir():
        shutil.rmtree(DIST_PLUGIN)
    dist_skills = DIST_PLUGIN / "skills"
    dist_skills.mkdir(parents=True, exist_ok=True)
    for name in names:
        reject_symlinks(SKILLS_SRC / name)
        shutil.copytree(SKILLS_SRC / name, dist_skills / name)
    if GITHUB_SKILLS.is_symlink() or GITHUB_SKILLS.is_file():
        GITHUB_SKILLS.unlink()
    elif GITHUB_SKILLS.is_dir():
        shutil.rmtree(GITHUB_SKILLS)
    GITHUB_SKILLS.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copytree(SKILLS_SRC / name, GITHUB_SKILLS / name)
    write_plugin_manifest(names)
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    for name in names:
        # LF, same as write_plugin_manifest, explicit for the same Windows-platform-default reason.
        (DIGEST_DIR / name).write_text(skill_digest(name) + "\n", encoding="utf-8", newline="\n")
    return names


def is_stale(drift: Collection[str] | None = None) -> bool:
    """Whether a generated distribution needs regenerating: missing, corrupted, or built from
    different source bytes. Checks the manifest's own content and the generated tree's actual
    bytes, not only the digest stamps. That is because a stamp surviving any of the following would
    otherwise report current over a plugin that no longer actually matches its source:

    - a partial deletion
    - a hand-edited manifest
    - an edited-in-place generated file

    Comparing the source and generated digests directly is what catches the in-place edit, rather
    than trusting a stamp to still describe what is on disk. Nothing else here re-reads the
    generated files at all.
    """
    # First, so a region behind its source reads stale however current the mirrors are.
    # It is also first so a key that no longer resolves raises here whatever else is missing.
    if include_drift() if drift is None else drift:
        return True
    if not DIGEST_DIR.is_dir() or not PLUGIN_MANIFEST.is_file():
        return True
    names = skill_names()
    try:
        manifest: object = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # A corrupted or hand-edited manifest is exactly the stale case this function exists to catch.
        return True
    # OSError (an unreadable file, one removed between the is_file() check above and this read) is deliberately not caught here.
    # --check's own caller needs it to propagate as the execution failure it is, not read as this function's ordinary stale result.
    # The full manifest, not only "skills".
    # A hand-edited description/author/version is exactly as much a corrupted-plugin case as a hand-edited skills list.
    # The manifest is entirely deterministic from `names`, so comparing all of it costs nothing extra to get right.
    if manifest != expected_manifest(names):
        return True
    # The digest walk below only hashes the expected names.
    # An extra directory under DIST_PLUGIN/skills/ (a retired skill left behind, one added by hand) would never be read and could not affect that comparison.
    # Checked by name first, deliberately not folded into the digest walk itself.
    dist_skills = DIST_PLUGIN / "skills"
    if not has_exact_skill_directories(dist_skills, names):
        return True
    if not has_exact_skill_directories(GITHUB_SKILLS, names):
        return True
    # Exactly one stamp per skill, checked by name for the same reason the directories are.
    # A stamp left behind by a retired skill is never read below and could not otherwise be noticed.
    if not has_exact_entries(DIGEST_DIR, names, directories=False):
        return True
    for name in names:
        current = skill_digest(name)
        if (DIGEST_DIR / name).read_text(encoding="utf-8").strip() != current:
            return True
        if current != tree_digest(dist_skills, [name]):
            return True
        if current != tree_digest(GITHUB_SKILLS, [name]):
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="read-only: exit 0 clean, 1 stale, 2 on a real failure",
    )
    args = parser.parse_args()

    if args.check:
        try:
            drift = include_drift()
            stale = is_stale(drift)
            check_descriptions(skill_names())
        except (ValueError, OSError) as exc:
            # 2 rather than 1, so a caller reading the exit code (host-setup/menu.sh among them) can tell this apart from the stale result below.
            # That result also exits 1 by this flag's own documented contract.
            # OSError alongside ValueError.
            # The is_stale() function reads several files beyond the one call already wrapped in its own try/except.
            # A permissions problem or a file removed out from under it raises OSError, not ValueError.
            print(exc, file=sys.stderr)
            return 2
        if drift:
            print(
                f"Include regions differ from their sources in {', '.join(drift)}:"
                " run `uv run --no-project --script scripts/build_dist.py`.",
                file=sys.stderr,
            )
            return 1
        if stale:
            print(
                "Generated skill distributions are stale: run `uv run --no-project --script scripts/build_dist.py`.",
                file=sys.stderr,
            )
            return 1
        print("Generated skill distributions are current.")
        return 0

    try:
        refreshed = include_drift()
        names = regenerate()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    if refreshed:
        print(f"Include regions refreshed in {', '.join(refreshed)}.")
    print(f"{DIST_PLUGIN} regenerated from {len(names)} skill(s): {', '.join(names) or '(none)'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
