#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["markdown-it-py==4.3.0", "mdurl==0.1.2", "pygments==2.21.0"]
# ///
"""Enforce the GOVERNANCE.md "Documentation Style Conventions" rules no other linter checks.

Three layers:

- Extract text units through Pygments and markdown-it-py.
- Normalize them per language from the `prose-gate.json` beside this script.
- Evaluate each rule in `RULE_TABLE` on a unit.

The JSON holds the language data, each rule's message and default, and the vocabulary and
exemptions.

A repository may carry `.prose-gate.json` at its root with additions to the carried exemptions and
nothing else. Each is a list merged over the carried one:

- `hub_hosted` and `home_path_exempt` take paths.
- `generated_trees` takes directory names.
- `service_accounts` takes account names.
- `dupword_allow` and `spelling_allow` take phrases and words.
- `tool_directives` takes directive names matched literally.

Any other key is refused, since an override that silently does nothing reads as one that works.

Exit 1 on a finding, 2 when the run cannot be scoped. Read-only. Every git read names its encoding,
with surrogateescape, so a byte the locale cannot map neither ends the read nor changes a name.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import http.client
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import unicodedata
import urllib.request
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from types import FrameType, ModuleType
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict

if TYPE_CHECKING:
    from markdown_toc import Finding as TocFinding
    from markdown_toc import Parsed

MISSING = ""
try:
    from markdown_it import MarkdownIt
    from markdown_it.common.html_re import HTML_TAG_RE
    from markdown_it.token import Token
    from pygments.lexer import Lexer, RegexLexer, bygroups
    from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
    from pygments.lexers.dotnet import CSharpLexer
    from pygments.lexers.shell import BashLexer
    from pygments.token import Comment, Keyword, Name, Punctuation, String, Text, Whitespace
    from pygments.util import ClassNotFound
except ImportError as missing:
    MISSING = f"{missing.name} is not installed"
DATA_PATH = Path(__file__).resolve().with_name("prose-gate.json")
if MISSING or not DATA_PATH.is_file():
    # Printed rather than passed to `sys.exit`, since a stale in-process caller drops that message.
    print(
        f"prose_lint.py: {MISSING or 'prose-gate.json is not beside the script'}. The gate runs as "
        "`uv run --no-project --script` beside its data file, and a hook importing it in-process "
        "carries a stale hub_fetch_run.py snippet to resync from the hub.",
        file=sys.stderr,
    )
    sys.exit(1)
BASE: dict[str, Any] = json.loads(DATA_PATH.read_text(encoding="utf-8"))
OVERRIDE_NAME = ".prose-gate.json"
RULES: dict[str, str] = {name: rule["summary"] for name, rule in BASE["rules"].items()}
DEFAULT_RULES: frozenset[str] = frozenset(
    name for name, rule in BASE["rules"].items() if rule["default"]
)
FILE_EXEMPTION: dict[str, str] = {
    name: rule["file_exemption"] for name, rule in BASE["rules"].items() if "file_exemption" in rule
}
MESSAGES: dict[str, str] = BASE["messages"]
SENTENCE_WORD_CAP: int = BASE["sentence_word_cap"]
# The data file names each character as `U+XXXX`, which keeps the file itself ASCII.
TIER1: dict[str, str] = {
    chr(int(k.removeprefix("U+"), 16)): v for k, v in BASE["charset"]["tier1"].items()
}
TIER2: dict[str, str] = {
    chr(int(k.removeprefix("U+"), 16)): v for k, v in BASE["charset"]["tier2"].items()
}
TIER3 = frozenset(chr(int(k.removeprefix("U+"), 16)) for k in BASE["charset"]["tier3"])
TIER4 = frozenset(chr(int(k.removeprefix("U+"), 16)) for k in BASE["charset"]["tier4"])
VARIATION_SELECTOR_16 = chr(0xFE0F)
BOM = chr(0xFEFF)
GENERATED_ROOTS: frozenset[str] = frozenset(BASE["generated_roots"])
INSTRUCTION_DOCS: frozenset[str] = frozenset(BASE["instruction_docs"])
DUP_ALLOW: frozenset[str] = frozenset(BASE["exemptions"]["dupword_allow"])
STOP_TIMEOUT = 10
HELD_SIGNALS = (signal.SIGINT, signal.SIGTERM)
# A floor on what a healthy sweep of this repo reaches, asserted by the tests.
LEAST_PLAUSIBLE = 60
# The label and the variable that stand `comment-added` down, and the values that read as off.
# The workflow and `repo-config/labels.json` spell the label out separately, which a case asserts.
COMMENT_LABEL_NAME = "comments"
COMMENT_ENV_NAME = "PROSE_ALLOW_COMMENTS"
COMMENT_ENV_OFF = frozenset({"", "0", "false", "no", "off"})
Finding = tuple[int, str, str]


def say(message: str, **fields: Any) -> str:
    """The data file's text for `message`, its fields filled in."""
    return MESSAGES[message].format(label=COMMENT_LABEL_NAME, env=COMMENT_ENV_NAME, **fields)


def finding(line: int, rule: str, message: str | None = None, **fields: Any) -> Finding:
    """A finding, its message the data file's text for `message`, or for the rule itself."""
    return line, rule, say(message or rule, **fields)


def british_spellings(spelling: dict[str, Any]) -> dict[str, str]:
    """Every banned spelling mapped to its US form, each family generating its own inflections."""
    words: dict[str, str] = dict(spelling["odd"])
    for stem in spelling["ise_stems"]:
        words.update({stem + gb: stem + us for gb, us in spelling["ise_endings"]})
    for stem in spelling["our_stems"]:
        words.update({f"{stem}our{end}": f"{stem}or{end}" for end in spelling["our_endings"]})
    for stem in spelling["re_stems"]:
        words.update({stem + gb: stem + us for gb, us in spelling["re_endings"]})
    return words


BRITISH = british_spellings(BASE["spelling"])


class Config(NamedTuple):
    """The carried data with a repository's exemptions merged in, and the patterns built from it."""

    exempt: dict[str, frozenset[str]]
    british: dict[str, str]
    british_re: re.Pattern[str]
    not_prose: re.Pattern[str]
    tool_directive: re.Pattern[str]


def build_config(data: dict[str, Any]) -> Config:
    exempt: dict[str, frozenset[str]] = {k: frozenset(v) for k, v in data["exemptions"].items()}
    british = {
        gb: us
        for gb, us in british_spellings(data["spelling"]).items()
        if gb not in exempt["spelling_allow"]
    }
    # Longest alternative first, so an inflection is read whole rather than as its base word.
    alternatives = "|".join(sorted(british, key=len, reverse=True))
    return Config(
        exempt,
        british,
        re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE),
        re.compile("^(?:" + "|".join(data["not_prose"]) + ")"),
        re.compile("^(?:" + "|".join(data["exemptions"]["tool_directives"]) + ")"),
    )


class OverrideError(ValueError):
    """A repository's `.prose-gate.json` that cannot be honored as written."""


def merged(base: dict[str, Any], override: object) -> dict[str, Any]:
    """The carried data with each override list added to its exemption, a directive name escaped."""
    if not isinstance(override, dict):
        raise OverrideError("is not a JSON object")
    if unknown := sorted(set(override) - set(BASE["override_keys"])):
        raise OverrideError(f"holds keys it may not: {quoted(unknown)}")
    out: dict[str, Any] = json.loads(json.dumps(base))
    for key, vals in override.items():
        if not isinstance(vals, list) or not all(isinstance(v, str) and v.strip() for v in vals):
            raise OverrideError(f"holds {key!r} as other than a list of nonblank strings")
        add = [re.escape(v) for v in vals] if key == "tool_directives" else vals
        out["exemptions"][key] = [*out["exemptions"][key], *add]
    return out


@functools.cache
def config_for(root: str | None) -> Config:
    """The configuration a scan of `root` reads, its `.prose-gate.json` merged where one exists."""
    path = Path(root) / OVERRIDE_NAME if root else None
    if path is None or not path.is_file():
        return build_config(BASE)
    try:
        override: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OverrideError(f"cannot be read as JSON: {exc}") from exc
    return build_config(merged(BASE, override))


# File scope and diff handling.


def rel(path: Path) -> str:
    """The repo-relative posix key a git diff uses, keeping the leading dot of a dotfile."""
    return path.as_posix().removeprefix("./")


def repo_key(path: Path, root: Path) -> str:
    """The repository-relative key joining a file to a diff entry, or its own where it is outside."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return rel(path)


@contextlib.contextmanager
def hold_signals() -> Iterator[None]:
    """Hold SIGINT and SIGTERM for the block, then hand a held one to the caller's handler.

    A handler raising inside `Popen` unwinds past a child already started, so nothing kills it.
    One raising inside a stop skips the kill. So each runs inside this hold.
    Only a Python handler raises, so a signal ignored or left to its default action is not held.
    Only the main thread runs a Python handler, and only it may install one. So a call from any
    other thread holds nothing, and needs no hold. The hold keeps the first signal it takes. One
    taken in the block reaches its handler once the block ends, before any handler is put back.
    One taken while the hold is swapped in, or while the handlers are put back, reaches it at once,
    with the frame it interrupted. The handler's raise replaces any exception already leaving the
    block. Its raise can land in a put-back, or between two. So the put-backs run a second time
    once the first run ends, by a raise or not. A record-first handler raises once, so the second
    run completes. A put-back is skipped where the hold no longer stands. A pending signal's
    handler runs before the swap, so a put-back whose swap replaced something other than the hold
    puts that back. So a change the caller's handler made stands.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    recorded: list[int] = []
    handlers: dict[int, Callable[[int, FrameType | None], object]] = {}
    passing = True
    taken = False

    def hold(signum: int, frame: FrameType | None) -> None:
        """Take the first signal, handing it on outside the block, and return from a later one."""
        nonlocal taken
        if taken or (frame is not None and frame.f_code is hold.__code__):
            return
        taken = True
        if passing:
            handlers[signum](signum, frame)
        else:
            recorded.append(signum)

    def put_back() -> None:
        """Put each handler back where the hold still stands, keeping a change made as it swaps."""
        for signum, handler in handlers.items():
            if signal.getsignal(signum) is hold:
                replaced = signal.signal(signum, handler)
                if replaced is not hold:
                    signal.signal(signum, replaced)

    try:
        for signum in HELD_SIGNALS:
            handler = signal.getsignal(signum)
            if callable(handler):
                handlers[signum] = handler
                signal.signal(signum, hold)
        passing = False
        try:
            yield
        finally:
            passing = True
            if recorded:
                handlers[recorded[0]](recorded[0], None)
    finally:
        try:
            put_back()
        finally:
            put_back()


def stop(child: subprocess.Popen[str] | subprocess.Popen[bytes], timeout: float) -> None:
    """Stop `child` with SIGTERM, kill it if it outlasts `timeout` seconds, and reap it.

    The stop runs inside `hold_signals`, so a first signal landing in it skips neither the kill nor
    the last wait. That signal reaches the caller's handler once the child is reaped. Its
    `KeyboardInterrupt` then replaces any exception the stop ran under. A child already reaped is
    left as it is. So a caller's `finally` calls this from a `try` whose own `finally` calls it
    again. A first signal raised as the first call starts, before its hold, leaves the second call
    to stop the child whole. That relies on the caller's record-first handler passing over every
    later signal.
    """
    with hold_signals():
        try:
            if child.returncode is None:
                child.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=timeout)
        finally:
            if child.returncode is None:
                child.kill()
                child.wait()


def run_child(
    cmd: list[str], env: dict[str, str] | None, text: bool = False
) -> subprocess.CompletedProcess[Any]:
    """Run `cmd` to its end with its output captured, as bytes or, with `text`, decoded as UTF-8.

    While `Popen` starts the child, the handler only records a signal. It is raised once `child` is
    bound, or once `Popen` has failed. Raised inside `Popen`, it would unwind past a child already
    started, which nothing would stop.
    """
    pipe = subprocess.PIPE
    child: subprocess.Popen[Any] | None = None
    try:
        held.append(True)
        if text:
            child = subprocess.Popen(
                cmd,
                env=env,
                stdout=pipe,
                stderr=pipe,
                text=True,
                encoding="utf-8",
                errors="surrogateescape",
            )
        else:
            child = subprocess.Popen(cmd, env=env, stdout=pipe, stderr=pipe)
        held.clear()
        if received:
            raise KeyboardInterrupt
        stdout, stderr = child.communicate()
    finally:
        if child is None:
            held.clear()
            if received:
                raise KeyboardInterrupt
        else:
            try:
                stop(child, STOP_TIMEOUT)
            finally:
                with child:
                    stop(child, STOP_TIMEOUT)
    return subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)


def git_text(*args: str, env: dict[str, str] | None = None) -> str | None:
    """A git command's standard output, or None where git cannot run or fails."""
    try:
        r = run_child(["git", *args], env, text=True)
    except (OSError, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def git_bytes(root: Path, args: str, base: str) -> str | None:
    """A diff against `base`, captured as bytes so a lone carriage return breaks no line."""
    try:
        done = run_child(["git", "-C", str(root), *args.split(), base, "--"], tree_env())
    except FileNotFoundError:
        return None
    return done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None


def untracked_paths(root: Path) -> list[str]:
    """Paths under `root` that git holds no history for and is not ignoring, which no diff names."""
    out = git_text(
        "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard", env=tree_env()
    )
    return [name for name in (out or "").split("\0") if name]


def unquoted(field: str) -> str:
    """A path as a diff header prints it, its C-quoted form decoded."""
    if field.startswith('"') and field.endswith('"') and len(field) > 1:
        # Latin-1 round-trips each byte, so a raw byte the escape carries survives the decode.
        unescaped = field[1:-1].encode("latin-1", "backslashreplace").decode("unicode-escape")
        field = unescaped.encode("latin-1", "surrogateescape").decode("utf-8", "surrogateescape")
    return field


def diff_header_path(field: str) -> str | None:
    """The path a `+++` header names, its C-quoted form decoded, or None where it names no file."""
    field = unquoted(field.split("\t", 1)[0])
    return field[2:] if field.startswith("b/") else None


def undiffable_paths(base: str, root: Path) -> set[str] | None:
    """Paths git declines to diff against `base`, as `--numstat -z` names them, None if git fails."""
    raw = git_bytes(root, "diff --numstat -z --no-ext-diff --no-textconv", base)
    if raw is None:
        return None
    fields = raw.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    paths: set[str] = set()
    i = 0
    while i < len(fields):
        added, _, rest = fields[i].partition("\t")
        removed, _, path = rest.partition("\t")
        i += 1
        if not path:
            # A stream ending between a rename's two paths is refused rather than parsed on.
            if i + 1 >= len(fields):
                return None
            path, i = fields[i + 1], i + 2
        if added == "-" and removed == "-":
            paths.add(path)
    return paths


# Each option pins a setting a host may change, quoting and prefixes and hunk context among them.
# The external and textconv drivers would otherwise replace the body this parse reads.
DIFF_ARGS = (
    "-c core.quotePath=true diff --unified=0 --inter-hunk-context=0 --no-color --find-renames "
    "--ignore-cr-at-eol --src-prefix=a/ --dst-prefix=b/ --no-ext-diff --no-textconv"
)


def changed_lines(
    base: str,
    root: Path,
    excludes: tuple[str, ...] = (),
    paths: list[str] | None = None,
    moves: dict[str, tuple[str, str]] | None = None,
) -> dict[str, set[int]] | None:
    """Map path -> lines this tree adds vs `base`, an untracked or undiffable text file in full.

    No run read a file in a generated tree, an excluded path, or a path outside `paths`. So a file
    moved out of one is read in full too. So is one whose lexer the change alters, by its path or
    its first line. Only directories narrow. A list naming a file is what a hook passes from a
    commit, which says what this run reads rather than what every run does. Any other move adds
    what it changed. `moves` records its source and first line, so a run reports what the new
    path adds.
    """
    raw = git_bytes(root, DIFF_ARGS, base)
    undiffable = undiffable_paths(base, root) if raw is not None else None
    if raw is None or undiffable is None:
        return None
    trees = config_for(str(root)).exempt["generated_trees"]
    narrowed = paths is not None and all(Path(p).is_dir() for p in paths)
    asked = [repo_key(Path(p), root) for p in paths] if paths is not None and narrowed else None
    out: dict[str, set[int]] = {}
    unread: list[str] = []
    moved: dict[str, str] = {}
    # The first line a file held at `base`, where a hunk reaches it, or None until its `-` line.
    firsts: dict[str, str | None] = {}
    cur = None
    source = ""
    # A header is honored only in the block a `diff --git` line opens, which content cannot forge.
    in_header = False
    for line in raw.split("\n"):
        if line.startswith("diff --git "):
            in_header, cur = True, None
        elif in_header and line.startswith("rename from "):
            source = unquoted(line.removeprefix("rename from "))
        elif in_header and line.startswith("rename to "):
            dest = unquoted(line.removeprefix("rename to "))
            if (
                not trees.isdisjoint(Path(source).parts)
                or any(x in source for x in excludes)
                or (asked is not None and not asked_about(source, asked))
            ):
                unread.append(dest)
            else:
                moved[dest] = source
        elif in_header and line.startswith("+++ "):
            in_header = False
            cur = diff_header_path(line[4:])
            if cur is not None and (root / cur).is_file() and not is_text(root / cur):
                cur = None
            if cur is not None:
                out.setdefault(cur, set())
        elif line.startswith("@@") and cur:
            in_header = False
            m = re.search(r"-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?", line)
            if m:
                start, count = int(m.group(3)), int(m.group(4) or 1)
                out[cur].update(range(start, start + count))
                if m.group(1) == "0":
                    # Lines inserted above the first, which now sits below them.
                    firsts[cur] = nth_line(root / cur, count + 1)
                elif m.group(1) == "1" and m.group(2) != "0":
                    firsts[cur] = None
        elif line.startswith("-") and cur and cur in firsts and firsts[cur] is None:
            firsts[cur] = line[1:].rstrip("\r").removeprefix(BOM)
    for name in sorted(out.keys() | moved.keys()):
        if name not in firsts and name not in moved:
            continue
        if name in unread or not (root / name).is_file() or not is_text(root / name):
            continue
        first = nth_line(root / name, 1)
        was = firsts.get(name, first)
        # A `-` line the parse never reached leaves the old lexer unknown, read as changed.
        if was is None or lexer_name(root / moved.get(name, name), was) != lexer_name(
            root / name, first
        ):
            unread.append(name)
        elif name in moved:
            out.setdefault(name, set())
            if moves is not None:
                moves[name] = (moved[name], was)
    for name in [*undiffable, *untracked_paths(root), *unread]:
        if is_text(root / name):
            out[name] = set(range(1, len((root / name).read_bytes().splitlines()) + 1))
    return out


def nth_line(path: Path, n: int) -> str:
    """Line `n` of `path` as a lexer reads a first line, or empty where the file holds fewer lines.

    Line `n` is counted from 1, and a byte order mark opening it is dropped as `check_file` drops it.
    """
    try:
        lines = path.read_bytes().split(b"\n", n)
    except OSError:
        return ""
    if len(lines) < n:
        return ""
    return lines[n - 1].decode("utf-8", "replace").rstrip("\r").removeprefix(BOM)


def exempt_rules(path: Path, root: Path, config: Config) -> frozenset[str]:
    """The rules that never read `path`, each because the list its `file_exemption` names holds it."""
    return frozenset(
        rule
        for rule, key in FILE_EXEMPTION.items()
        if path.resolve() in {(root / p).resolve() for p in config.exempt[key]}
    )


def asked_about(key: str, paths: list[str]) -> bool:
    """Whether a repository-relative diff key falls under one of the requested paths."""
    for raw in paths:
        r = rel(Path(raw))
        # A separator is appended, so `catalog` cannot claim `catalogue/x.md`.
        if r in ("", ".") or key == r or key.startswith(r + "/"):
            return True
    return False


def unread_diff_files(
    scope: dict[str, set[int]], paths: list[str], excludes: tuple[str, ...], root: Path
) -> list[str]:
    """Files the diff names that this run was asked about and could have read, in sorted order."""
    asked = [repo_key(Path(p), root) for p in paths]
    trees = config_for(str(root)).exempt["generated_trees"]
    return [
        key
        for key in sorted(scope)
        if asked_about(key, asked)
        and not any(x in key for x in excludes)
        and trees.isdisjoint(Path(key).parts)
        and (root / key).is_file()
        and is_text(root / key)
    ]


def gate_provenance(explicit: str | None = None) -> str:
    """Which copy of this gate ran: the action's own pin, the environment's, or this checkout's."""
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get("PROSE_GATE_PROVENANCE", "").strip()
    return env or checkout_provenance(Path(__file__).resolve())


GIT_LOCATION = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_GRAFT_FILE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_WORK_TREE",
    }
)


def git_env() -> dict[str, str]:
    """This process's environment without the variables that tell git which repository to use."""
    return {k: v for k, v in os.environ.items() if k not in GIT_LOCATION}


def tree_env() -> dict[str, str]:
    """`git_env()` for a read of the scanned tree, which keeps the index a commit hands its hook.

    Under `git commit -a` or `git commit <paths>` that index is what the commit records, and the
    checkout's own index is not. So it alone says which files the commit tracks.
    """
    index = os.environ.get("GIT_INDEX_FILE")
    return git_env() | ({"GIT_INDEX_FILE": index} if index is not None else {})


def commit_base(root: Path) -> str:
    """What the commit in progress adds to: MERGE_HEAD in a merge, HEAD, or the empty tree.

    Against HEAD, a merge reads every line its merged-in parent brought as added. So the run also
    keeps a merge to the lines HEAD's diff names, which leaves the lines new against both parents.
    A first commit has no HEAD, and the empty tree, hashed in the repository's own object format,
    has nothing.
    The format is read from the config, since a git before 2.29 has no `--show-object-format`.
    Such a git cannot open a SHA-256 repository, so an unset format is SHA-1. Where git cannot read
    the repository at all this returns HEAD, so the refusal names the base a commit would use.
    """
    env = tree_env()
    if git_text("-C", str(root), "rev-parse", "--git-dir", env=env) is None:
        return "HEAD"
    for ref in ("MERGE_HEAD", "HEAD"):
        if git_text("-C", str(root), "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", env=env):
            return ref
    found = git_text("-C", str(root), "config", "--get", "extensions.objectFormat", env=env)
    try:
        return hashlib.new((found or "sha1").strip(), b"tree 0\0").hexdigest()
    except ValueError:
        return "HEAD"


def checkout_provenance(script: Path) -> str:
    """The commit describing this file, `-dirty` where edited, unknown where git tracks it not."""
    env = git_env()
    where = ("-C", str(script.parent))
    if git_text(*where, "ls-files", "--error-unmatch", "--", str(script), env=env) is None:
        return "unknown"
    head = (git_text(*where, "rev-parse", "--short", "HEAD", env=env) or "").strip()
    if not head:
        return "unknown"
    moved = (git_text(*where, "status", "--porcelain", "--", str(script), env=env) or "").strip()
    return f"local {head}-dirty" if moved else f"local {head}"


def scope_note(
    read: int,
    discovered: int,
    lines: int | None,
    base: str | None,
    provenance: str,
    plain: list[str] | None = None,
    undecoded: list[str] | None = None,
) -> str:
    """What the run read and which copy read it, files read as plain text or not at all named."""
    fields = {"read": read, "discovered": discovered, "lines": lines, "base": base}
    text = say("scope-whole" if base is None else "scope-diff", gate=provenance, **fields)
    for key, names in (("scope-plain", plain), ("scope-undecoded", undecoded)):
        text += say(key, count=len(names), paths=quoted(names, 5)) if names else ""
    return text


def quoted(paths: Iterable[Any], cap: int | None = None) -> str:
    """Paths as a sorted, quoted, comma-joined list, the first `cap` of them where one is given."""
    ordered = sorted(paths)
    shown = ordered if cap is None else ordered[:cap]
    more = " and more" if len(shown) < len(ordered) else ""
    return ", ".join(repr(str(p)) for p in shown) + more


CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
COMMAND_LEAD = re.compile(r"\A(\s*):(?=:)")
LEGACY_COMMAND = "##["


def printable(line: str) -> str:
    """`line` spelled as one line of output that runs no workflow command, a control escaped."""
    escaped = CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", line)
    escaped = COMMAND_LEAD.sub(lambda m: f"{m.group(1)}\\x3a", escaped)
    escaped = escaped.replace(LEGACY_COMMAND, "##\\x5b")
    return escaped.encode("utf-8", "backslashreplace").decode("utf-8")


def lookup_start(path: Path) -> Path:
    """The directory a git lookup for `path` starts in, the path itself or the file's directory."""
    return path if path.is_dir() else path.parent


def repo_root(path: Path) -> str:
    """The repository top level containing `path`, or '' when git cannot say.

    A hook in a linked worktree inherits `GIT_DIR`, under which git reports whatever directory it
    starts in as the top level. So the lookup drops the location variables, as provenance does.
    """
    start = lookup_start(path)
    return (git_text("-C", str(start), "rev-parse", "--show-toplevel", env=git_env()) or "").strip()


def tracked_paths(root: Path) -> list[Path] | None:
    """Paths git tracks under `root`, or None when git cannot answer or answers with nothing."""
    out = git_text("-C", str(root), "ls-files", "-z", env=tree_env())
    if out is None or not out.strip("\0"):
        return None
    return [root / name for name in out.split("\0") if name]


def walk_paths(root: Path) -> list[Path]:
    """Every file under `root` minus the generated roots, for a checkout git cannot describe."""
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and not GENERATED_ROOTS.intersection(p.relative_to(root).parts)
    ]


def is_text(path: Path) -> bool:
    """A NUL byte in the first block marks a binary, the test the line-endings rule prescribes."""
    try:
        with path.open("rb") as fh:
            return b"\0" not in fh.read(8192)
    except OSError:
        return False


def shallow_checkout(root: Path) -> bool:
    """Whether the checkout at `root` is shallow, which holds no deletion history to key on."""
    answer = git_text("-C", str(root), "rev-parse", "--is-shallow-repository", env=tree_env())
    return (answer or "").strip() == "true"


def discover(
    paths: list[str],
    excludes: tuple[str, ...] = (),
    root: Path | None = None,
    skip_generated: bool = False,
) -> list[Path]:
    """Every authored text file under the paths, scoped by git where git can describe the tree.

    A named file is read even inside a generated tree, unless `skip_generated` drops it there as a
    wider scan does. A hook naming a commit's paths sets it, so it keeps no copy of the tree list.
    """
    found: list[tuple[Path, str]] = []
    for raw in paths:
        p = Path(raw)
        base = lookup_start(p)
        anchor = root if root is not None else Path(repo_root(base) or base)
        trees = config_for(str(anchor)).exempt["generated_trees"]
        if p.is_file():
            key = repo_key(p, anchor)
            if not skip_generated or trees.isdisjoint(Path(key).parts):
                found.append((p, key))
            continue
        candidates = tracked_paths(base)
        # Whether git can describe a tree is settled by asking git, never by its answer's size.
        if candidates is None and not repo_root(base):
            warning = f"warning: git cannot describe {base}, falling back to a filesystem walk"
            print(printable(warning), file=sys.stderr)
            candidates = walk_paths(base)
        else:
            candidates = (candidates or []) + [base / name for name in untracked_paths(base)]
        # A path named inside a generated tree asks for that tree.
        inside = not trees.isdisjoint(Path(repo_key(base, anchor)).parts)
        for q in candidates:
            key = repo_key(q, anchor)
            if inside or trees.isdisjoint(Path(key).parts):
                found.append((q, key))
    keep = {q for q, key in found if not any(x in key for x in excludes)}
    return sorted(q for q in keep if q.is_file() and is_text(q))


# Extract: a file becomes text units.


class Line(NamedTuple):
    """One source line of a unit, a comment's text without its marker and `raw` with it.

    `trailed` marks a line where code follows the comment's closer, so deleting it deletes code.
    `dialect` names the shell a `command` line is pasted into. `wrapped` marks a code span, whose
    line breaks render as spaces.
    """

    number: int
    text: str
    leading: bool = True
    raw: str = ""
    help: bool = False
    trailed: bool = False
    dialect: str = ""
    wrapped: bool = False


class Unit(NamedTuple):
    """A run of text one kind of rule reads.

    `source` is every line, and `prose` and `code` the unfenced ones. `spanless` is the unfenced
    Markdown lines with each code span's content blanked, one holding a number alone read as the
    digit `0`. It reads front matter and an HTML block whole. `codeless` blanks every span, one in
    those two places too, paired one line at a time since no inline token holds them.
    `masked` is `codeless` with the content spaced rather than dropped. Each of its lines keeps the
    line as written in `raw`, so a column in one is one character in both.
    `paragraph` is a Markdown sentence block. `command` is a Markdown command a reader pastes, a
    code span opening with a command or a shell fence's content, numbered by its first line.
    `comment`, `doc`, and `markup` are runs of adjacent comment lines, `doc` a documentation
    comment and `markup` a Markdown HTML one. `docstring` opens at `column`.
    """

    kind: str
    lines: tuple[Line, ...]
    column: int = 0


# The units a file holds, its fenced lines, and whether it was read as plain text.
Extracted = tuple[list[Unit], frozenset[int], bool]


CODE_FENCE = re.compile(r"^\s*(```|~~~)")
SHEBANG = re.compile(r"^#!\s*(?:\S*/)?([\w.+-]+)(?:\s+(?:-\S+\s+|\w+=\S*\s+)*([\w.+-]+))?")


class FileTypes(TypedDict):
    """The data file's `files` table, which maps a file name or suffix to the lexer that reads it."""

    markdown: list[str]
    plain: list[str]
    extensionless: str
    runner: dict[str, str]
    template: dict[str, str]
    suffix: dict[str, str]
    name: dict[str, str]


def language_of(lexer: str | None) -> dict[str, Any] | None:
    """The normalization data for a lexer, or None where the gate reads no comments through it."""
    return next((s for s in BASE["languages"].values() if lexer in s["lexers"]), None)


def lexer_name(path: Path, first: str) -> str | None:
    """The lexer a file reads through, `markdown`, or None for a format holding no comments.

    The data file's own mapping wins, then Pygments by file name, then the shebang.
    A template suffix comes last, since Pygments names the markup a `.html.j2` holds.
    A shebang naming a runner, such as `uv run`, selects the interpreter that runner runs.
    """
    files: FileTypes = BASE["files"]
    alias: str
    name, suffix = path.name.lower(), path.suffix.lower()
    if suffix in files["markdown"]:
        return "markdown"
    if name in files["name"] or suffix in files["plain"]:
        return files["name"].get(name)
    if suffix in files["suffix"]:
        return files["suffix"][suffix]
    for candidate in (path.name, path.name.lower()):
        with contextlib.suppress(ClassNotFound):
            alias = get_lexer_for_filename(candidate).aliases[0]
            return alias
    if m := SHEBANG.match(first):
        program = m.group(2) if m.group(1) == "env" and m.group(2) else m.group(1)
        program = files["runner"].get(program, program)
        with contextlib.suppress(ClassNotFound):
            alias = get_lexer_by_name(program.rstrip("0123456789.")).aliases[0]
            return alias
    if suffix in files["template"]:
        return files["template"][suffix]
    return None if suffix else files["extensionless"]


# Pygments ends a heredoc at any later `STUB` in a `$STUB_DIR`, and reads no double-quoted label.
# This rule ends one only on its terminator line, tab-indented for `<<-`.
# A digit label is more often a shift, `(( x << 2 ))`, so only the last, unclosed branch drops it.
HEREDOC = (
    r"(?s)<<(-)?[ \t]*(['\"]?)\\?(?:(?=[A-Za-z_])())?(\w[\w-]*+)\2"
    r"(?:[^\n'\"#]*?(?<!<)<<(-)?[ \t]*(['\"]?)\\?(\w[\w-]*+)\6)?[^\n]*\n(?:(?:[^\n]*\n)*?(?(1)\t*)\4"
    r"(?=\n|\Z)()(?(7)(?:\n(?:[^\n]*\n)*?(?(5)\t*)\7(?=\n|\Z))?)|(?(3).*|(?!)))"
)
# Pygments reads a C# collection expression opening on its own line as an attribute ending at `]`.
# The comments inside it are lost, so an attribute here is read within its own line.
ATTRIBUTE = r"^([ \t]*)(\[[^\n]*?\])"


def patched(base: type[RegexLexer], stock: str, rule: tuple[str, Any] | None) -> type[Lexer]:
    """`base` with the rule it spells as `stock` replaced by `rule`, or removed where that is None."""

    def fix(states: dict[str, list[Any]]) -> dict[str, list[Any]]:
        hit: Callable[[object], bool] = lambda r: isinstance(r, tuple) and r[0] == stock
        return {
            k: [rule if hit(r) else r for r in v if rule or not hit(r)] for k, v in states.items()
        }

    variants: bool = getattr(base, "token_variants", False)
    tokens: dict[str, Any] = (
        {k: fix(v) for k, v in base.tokens.items()} if variants else fix(base.tokens)
    )
    if tokens == base.tokens:
        raise RuntimeError(f"this Pygments release spells {base.__name__}'s rule differently")
    extra: dict[str, Any] = {"tokens": tokens, "aliases": [], "filenames": [], "_all_tokens": {}}
    return type(f"Fleet{base.__name__}", (base,), extra)


STOCK_HEREDOC = r"<<-?\s*(\'?)\\?(\w+)[\w\W]+?\2"
PATCHED = {
    "bash": patched(BashLexer, STOCK_HEREDOC, (HEREDOC, String.Heredoc)),
    "bash-heredoc-as-code": patched(BashLexer, STOCK_HEREDOC, None),
    "csharp": patched(
        CSharpLexer, r"^(\s*)(\[.*?\])", (ATTRIBUTE, bygroups(Whitespace, Name.Attribute))
    ),
}


@functools.cache
def lexer_for(name: str) -> Lexer:
    if name in PATCHED:
        return PATCHED[name](stripnl=False, ensurenl=False)
    return get_lexer_by_name(name, stripnl=False, ensurenl=False)


class Starts:
    """Line and column of a character offset into one text, and the text of a line."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.starts = [0] + [m.end() for m in re.finditer("\n", text)]

    def at(self, offset: int) -> tuple[int, int]:
        row = bisect_right(self.starts, offset) - 1
        return row + 1, offset - self.starts[row]

    def line(self, number: int) -> str:
        end = self.starts[number] - 1 if number < len(self.starts) else len(self.text)
        return self.text[self.starts[number - 1] : end]


def comment_tokens(text: str, lexer: str) -> list[tuple[int, str]]:
    """Each comment as (offset, text), the pieces PowerShell's lexer splits a comment into joined."""
    out: list[tuple[int, str]] = []
    state = ""
    tokens: Iterator[tuple[int, tuple[str, ...], str]] = lexer_for(lexer).get_tokens_unprocessed(
        text
    )
    for offset, kind, value in tokens:
        block = kind in Comment.Multiline
        joined = out and out[-1][0] + len(out[-1][1]) == offset
        if joined and ((block and state == "block") or (kind in String.Doc and state)):
            out[-1] = (out[-1][0], out[-1][1] + value)
        elif kind in Comment and not (kind in Comment.Preproc or kind in Comment.Hashbang):
            stripped = value.lstrip(" \t")
            out.append((offset + len(value) - len(stripped), stripped))
            state = "block" if block else "line"
        else:
            state = ""
    return out


def code_follows(text: str, found: list[tuple[int, str]], k: int) -> bool:
    """Whether code follows comment `k` of `found` on the line it ends on, a later comment aside."""
    at = found[k][0] + len(found[k][1])
    stop = len(text) if (eol := text.find("\n", at)) < 0 else eol
    for offset, value in found[k + 1 :]:
        if offset >= stop or text[at:offset].strip():
            break
        at = offset + len(value)
    return bool(text[at:stop].strip())


def comment_lines(
    text: str, lexer: str, spec: dict[str, Any], shift: int = 0
) -> list[tuple[Line, bool]]:
    """Every comment line in `text`, and whether it is a documentation comment.

    A comment opening on no marker the language declares belongs to a language embedded in it, such
    as a script in HTML. Such a comment is left out. `shift` is the line `text` starts after.
    """
    starts = Starts(text)
    out: list[tuple[Line, bool]] = []
    blocks: list[list[str]] = sorted(spec.get("block", ()), key=lambda b: -len(b[0]))
    markers: list[str] = sorted(spec.get("line", ()), key=len, reverse=True)
    found = comment_tokens(text, lexer)
    for k, (offset, value) in enumerate(found):
        value = value.rstrip("\r\n")
        number, col = starts.at(offset)
        leading = not starts.line(number)[:col].strip()
        doc = value.startswith(tuple(spec.get("doc_markers", ())))
        help_form = value.startswith(tuple(spec.get("help_markers", ())))
        opens = [b for b in blocks if value.startswith(b[0])]
        block = next((b for b in opens if value.endswith(b[1])), opens[0] if opens else None)
        marker = next((m for m in markers if value.startswith(m)), None)
        if block is None and marker is None:
            continue
        if block is None and marker is not None:
            body = value[len(marker) :]
            body = body.lstrip(marker) if spec.get("repeat_marker") else body
            out.append((Line(number + shift, body.strip(), leading, value, help_form), doc))
            continue
        opener, closer, *cont = block or ("", "")
        parts = value[len(opener) :].removesuffix(closer).split("\n")
        trailed = code_follows(text, found, k)
        for i, part in enumerate(parts):
            body = part.strip()
            if i and cont and body.startswith(cont[0]) and body[1:2].isspace():
                body = body[1:].strip()
            elif i and cont and body == cont[0]:
                body = ""
            row = starts.line(number + i)
            raw = row[min(col, len(row) - len(row.lstrip())) :] if i else value.split("\n")[0]
            last = trailed and i == len(parts) - 1
            out.append(
                (Line(number + i + shift, body, leading or i > 0, raw, help_form, last), doc)
            )
    return out


def nested_spans(text: str, rules: list[dict[str, str]]) -> list[tuple[int, int, str, int]]:
    """The YAML scalars under a key or a tag the data names, as (start, end, lexer, key) offsets."""
    keys = {r["key"]: r["lexer"] for r in rules if "key" in r}
    tags = {r["tag"]: r["lexer"] for r in rules if "tag" in r}
    tokens: list[tuple[int, tuple[str, ...], str]] = list(
        lexer_for("yaml").get_tokens_unprocessed(text)
    )
    out: list[tuple[int, int, str, int]] = []
    pending: str | None = None
    i = key = 0
    while i < len(tokens):
        offset, kind, value = tokens[i]
        i += 1
        if kind in Name.Tag and value in keys:
            pending, key = keys[value], offset
        elif kind in Keyword.Type and value in tags:
            pending, key = tags[value], offset
        elif pending and kind in Punctuation.Indicator and value in "|>":
            # The rest of the header line, a comment after the indicator included, opens nothing.
            while i < len(tokens) and "\n" not in tokens[i][2]:
                i += 1
            j = i
            while j < len(tokens) and (
                tokens[j][1] in Text.Whitespace or tokens[j][1] in Name.Constant
            ):
                j += 1
            if j > i:
                # The span opens after the header's own line break, so its lines map one to one.
                start = text.index("\n", offset) + 1
                out.append(
                    (start, max(start, tokens[j - 1][0] + len(tokens[j - 1][2])), pending, key)
                )
            i, pending = j, None
        elif pending and kind in String and value in "'\"":
            j = i
            while j < len(tokens) and not (tokens[j][1] in String and tokens[j][2] == value):
                j += 1
            if j < len(tokens):
                out.append((offset + 1, tokens[j][0], pending, key))
            i, pending = j + 1, None
        elif not (kind in Text.Whitespace or kind in Punctuation or kind in Keyword.Type):
            pending = None
    return out


def step_shell(starts: Starts, key: int) -> str:
    """The program `shell:` names beside the YAML key at offset `key`, or "" where none is named."""
    (row, col), last = starts.at(key), len(starts.starts)
    inside: Callable[[int], bool] = lambda n: (
        not starts.line(n)[:col].strip() or starts.line(n).lstrip().startswith("#")
    )
    top, end = row, row + 1
    while top > 1 and inside(top):
        top -= 1
    top += not inside(top) and starts.line(top)[:col].strip() != "-"
    while end <= last and inside(end):
        end += 1
    sibling = re.compile(rf"[ \t-]{{{col}}}shell:[ \t]*['\"]?(?:\S*/)?([\w-]+)")
    return next((m[1] for n in range(top, end) if (m := sibling.match(starts.line(n)))), "")


def split_heredocs(text: str) -> list[tuple[int, str]]:
    """A script as its code with heredoc bodies blanked, then each body, as (line offset, text).

    A body's prose can hold an apostrophe, which the shell lexer reads as a string running on to the
    next one anywhere after it. The bodies come from the lexer that knows shell state, run on the
    script without its YAML indent. Each is lexed alone so that string ends with the body.
    """
    rows = text.splitlines(keepends=True)
    indent = min((len(r) - len(r.lstrip()) for r in rows if r.strip()), default=0)
    plain = "".join(r[indent:] if r.strip() else r for r in rows)
    starts = Starts(plain)
    spans = []
    tokens: Iterator[tuple[int, tuple[str, ...], str]] = lexer_for("bash").get_tokens_unprocessed(
        plain
    )
    for offset, kind, value in tokens:
        if kind in String.Heredoc:
            # The opener's own line stays code, so a body is the lines after it.
            first, end = starts.at(offset)[0], starts.at(offset + len(value) - 1)[0]
            mid = starts.at(offset + max(next(re.finditer(HEREDOC, value)).end(8), 1) - 1)[0]
            spans += [(first, mid), (mid, end)] if first < mid < end else [(first, end)]
    code = list(rows)
    for first, end in spans:
        code[first:end] = ["\n"] * (end - first)
    return [(0, "".join(code)), *((a, "".join(rows[a:b])) for a, b in spans)]


def nested_comments(text: str, spec: dict[str, Any]) -> list[tuple[Line, bool]]:
    """Comments in the scalars a YAML file hands to another lexer, numbered by the file's lines."""
    starts = Starts(text)
    out: list[tuple[Line, bool]] = []
    for start, end, lexer, key in nested_spans(text, spec.get("nested", [])):
        number, col = starts.at(start)
        inner = language_of(lexer) or {}
        # The column pad keeps a one-line scalar's comment trailing, and C++ ends a comment on a break.
        body = text[start:end]
        if lexer == "bash-heredoc-as-code" and step_shell(starts, key) in ("", "bash", "sh"):
            # Each body starts on a line of its own, so only the code piece takes the column pad.
            for skip, piece in split_heredocs(body):
                pad = "x" * col if skip == 0 else ""
                out += comment_lines(pad + piece + "\n", lexer, inner, number - 1 + skip)
            continue
        out += comment_lines("x" * col + body + "\n", lexer, inner, number - 1)
    return out


def python_docstrings(text: str) -> list[Unit]:
    """Each docstring, the first statement of a module, class, or function, as its source lines."""
    starts = Starts(text)
    units: list[Unit] = []
    expect, header, depth = True, False, 0
    tokens: list[tuple[int, tuple[str, ...], str]] = list(
        lexer_for("python").get_tokens_unprocessed(text)
    )
    i = 0
    while i < len(tokens):
        offset, kind, value = tokens[i]
        i += 1
        if kind in Text or kind in Comment:
            continue
        if expect and kind in String:
            j = i
            while j < len(tokens) and tokens[j][1] in String:
                j += 1
            units.append(docstring_unit(starts, offset, tokens[j - 1][0] + len(tokens[j - 1][2])))
            i = j
        elif kind in Keyword and value in ("def", "class"):
            header = True
        elif kind in Punctuation and value in "([{)]}":
            depth += 1 if value in "([{" else -1
        elif header and depth == 0 and kind in Punctuation and value == ":":
            header, expect = False, True
            continue
        expect = False
    return units


def docstring_unit(starts: Starts, start: int, end: int) -> Unit:
    """One docstring's lines, and the column its text is measured from."""
    first, col = starts.at(start)
    last, end_col = starts.at(end)
    lines = tuple(
        Line(n, starts.line(n)[(col if n == first else 0) : (end_col if n == last else None)])
        for n in range(first, last + 1)
    )
    before = starts.line(first)[:col].expandtabs(4)
    column = len(before) if not before.strip() else leading_indent(before) + INDENT_BLOCK
    return Unit("docstring", lines, column)


def blocks(kind: str, found: list[Line]) -> list[Unit]:
    """Comment lines grouped into runs on the same or the next line, each run one unit."""
    out: list[list[Line]] = []
    for line in found:
        if out and line.number - out[-1][-1].number in (0, 1):
            out[-1].append(line)
        else:
            out.append([line])
    return [Unit(kind, tuple(group)) for group in out]


def line_units(
    kind: str, lines: list[str], skip: frozenset[int], raws: list[str] | None = None
) -> list[Unit]:
    """The lines outside `skip`, one unit per run between skipped lines, `raws` naming each `raw`."""
    runs: list[list[Line]] = [[]]
    for n, text in enumerate(lines, 1):
        if n in skip:
            runs.append([])
        else:
            runs[-1].append(Line(n, text, raw=raws[n - 1] if raws else ""))
    return [Unit(kind, tuple(run)) for run in runs if run]


def fenced_lines(lines: list[str]) -> frozenset[int]:
    """Lines in a fenced example inside a code file's comment or string, quoted rather than stated."""
    out: set[int] = set()
    inside = False
    for n, line in enumerate(lines, 1):
        fence = bool(CODE_FENCE.match(line))
        inside ^= fence
        if fence or inside:
            out.add(n)
    return frozenset(out)


YAML_LINE = re.compile(r"^(?:\s*$|\s+\S|\s*-(?:\s|$)|#|[^\s:#][^:]*:(?:\s.*)?$)")


def front_matter_end(lines: list[str]) -> int:
    """The index after a leading `---` block closed by `---` or `...`, or 0 when there is none."""
    if not lines or lines[0] != "---":
        return 0
    for j in range(1, len(lines)):
        if lines[j] in ("---", "..."):
            return j + 1
        if not YAML_LINE.match(lines[j]):
            return 0
    return 0


MARKDOWN = MarkdownIt("commonmark").enable("table")
HTML: dict[str, Any] = BASE["languages"]["markup"]
TAG = re.compile(r"<[^<>]*>")
BLOCK_PARENTS = (["paragraph_open"], ["th_open"], ["td_open"])


def without_lines(units: list[Unit], drop: frozenset[int]) -> list[Unit]:
    """The units with the numbered lines removed, the `source` unit kept whole for the `toc` and `home-path` rules, which read every line."""
    out: list[Unit] = []
    for unit in units:
        if unit.kind == "source" or not drop:
            out.append(unit)
        elif kept := tuple(line for line in unit.lines if line.number not in drop):
            out.append(unit._replace(lines=kept))
    return out


def extract_markdown(lines: list[str]) -> Extracted:
    """Markdown units from markdown-it-py's block line maps, front matter lines read alone.

    Each table cell's inline token maps its whole row. Emptying a span twice is not idempotent, so
    a row has its code spans emptied once, a cell at a time.
    A blockquote's markers are kept out of a span wrapped across its lines.
    """
    matter = front_matter_end(lines)
    code: set[int] = set()
    paragraphs = [
        Unit("paragraph", (Line(n, line.strip()),))
        for n, line in enumerate(lines[:matter], 1)
        if line.strip() and not line.strip().startswith("#")
    ]
    markup: list[Line] = []
    commands: list[Line] = []
    spanless: dict[int, str] = {}
    codeless: dict[int, str] = {}
    spaced: dict[int, str] = {}
    parents: list[str] = []
    for tok in MARKDOWN.parse("\n".join([""] * matter + lines[matter:])):
        if tok.nesting:
            parents = [*parents, tok.type] if tok.nesting == 1 else parents[:-1]
        if not tok.map:
            continue
        first, last = tok.map[0] + 1, tok.map[1]
        if tok.type in ("fence", "code_block"):
            code.update(range(first, last + 1))
            dialect = COMMAND_FENCES.get(tok.info.split()[0].lower()) if tok.info.strip() else None
            if tok.type == "fence" and dialect:
                commands.append(Line(first + 1, tok.content, dialect=dialect))
        elif tok.type == "html_block":
            found = [line for line, _ in comment_lines(tok.content, "html", HTML, first - 1)]
            markup += found
            inside = {line.number for line in found}
            for n in range(first, last + 1):
                span = TAG.sub(lambda m: " " * len(m.group()), lines[n - 1]).strip()
                if span and n not in inside:
                    paragraphs.append(Unit("paragraph", (Line(n, span),)))
        elif tok.type == "inline":
            markup += inline_comments(tok, lines)
            if first not in spanless:
                numbers = range(first, last + 1)
                texts = [lines[n - 1] for n in numbers]
                cell = parents[-1:] in (["th_open"], ["td_open"])
                for into, blank in (
                    (spanless, strip_code_but_numbers),
                    (codeless, strip_inline_code),
                    (spaced, blank_code_spans),
                ):
                    into.update(zip(numbers, blank_inline(texts, cell, blank), strict=True))
                commands += command_spans(texts, first, cell)
            if parents[-1:] in BLOCK_PARENTS and "blockquote_open" not in parents:
                spans = enumerate(tok.content.split("\n"))
                paragraphs.append(
                    Unit("paragraph", tuple(Line(first + i, s.strip()) for i, s in spans))
                )
    skip = frozenset(code)
    units = [
        Unit("source", tuple(Line(n, t) for n, t in enumerate(lines, 1))),
        *line_units("prose", lines, skip),
        *line_units("spanless", [spanless.get(n, t) for n, t in enumerate(lines, 1)], skip),
        *line_units(
            "codeless",
            [codeless.get(n, by_cell(t, strip_inline_code)) for n, t in enumerate(lines, 1)],
            skip,
        ),
        *line_units(
            "masked",
            [spaced.get(n, by_cell(t, blank_code_spans)) for n, t in enumerate(lines, 1)],
            skip,
            lines,
        ),
        *paragraphs,
        *blocks("markup", sorted(markup, key=lambda m: m.number)),
        *([Unit("command", tuple(sorted(commands)))] if commands else []),
    ]
    return units, skip, False


COMMANDS: dict[str, Any] = BASE["commands"]
COMMAND_NAMES: frozenset[str] = frozenset(COMMANDS["names"])
COMMAND_SUFFIXES: tuple[str, ...] = tuple(COMMANDS["script_suffixes"])
COMMAND_FENCES: dict[str, str] = COMMANDS["fences"]
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=(?:\\.|\"[^\"]*\"|'[^']*'|[^\s\"'\\])*")
SUBSTITUTED = re.compile(r"[A-Za-z_]\w*=[\"']?\$\((\S+)")


def opens_command(text: str) -> bool:
    """Whether a code span opens with a command a reader runs, past a prompt and any assignment.

    A command is a name the data file lists, a path opening `./`, or a script by its suffix. A
    script alone in a span is a file being named rather than run, so it needs an argument. An
    assignment from a command substitution opens with the command it runs.
    """
    rest = text.strip()
    if rest.split()[:1] == ["$"]:
        rest = rest[1:].lstrip()
    while (m := ASSIGNMENT.match(rest)) and rest[m.end() : m.end() + 1].strip() == "":
        if sub := SUBSTITUTED.match(rest):
            rest = rest[sub.start(1) :]
            break
        rest = rest[m.end() :].lstrip()
    words = rest.split()
    if not words:
        return False
    head = words[0]
    script = head.startswith("./") or head.lower().endswith(COMMAND_SUFFIXES)
    return head in COMMAND_NAMES or (script and len(words) > 1)


def command_spans(texts: list[str], first: int, cell: bool) -> list[Line]:
    """Each code span in one inline token's lines that opens a command, numbered where it opens.

    A table row is read a cell at a time, and a cell's escaped pipe is the pipe it renders.
    A blockquote's markers are kept out of a span wrapped across its lines.
    """
    if cell:
        pieces = [(first + i, c, True) for i, t in enumerate(texts) for c in row_cells(t)]
    else:
        pieces = [(first, quote_heads(texts)[1], False)]
    out: list[Line] = []
    for number, text, in_cell in pieces:
        for m in MARKDOWN_SPAN.finditer(text):
            if not m[1]:
                continue
            content = m.group()[len(m[1]) : -len(m[1])]
            content = content.replace("\\|", "|") if in_cell else content
            at = number + text[: m.start()].count("\n")
            if opens_command(content):
                out.append(Line(at, content, dialect="shell", wrapped=True))
    return out


def blank_inline(texts: list[str], cell: bool, blank: Callable[[str], str]) -> list[str]:
    """One inline token's lines blanked, a table row a cell at a time and a span across lines.

    A blockquote's markers are kept out of a span wrapped across its lines.
    """
    if cell:
        return [by_cell(text, blank) for text in texts]
    heads, body = quote_heads(texts)
    return [h + t for h, t in zip(heads, blank(body).split("\n"), strict=True)]


def quote_heads(texts: list[str]) -> tuple[list[str], str]:
    """Each line's blockquote markers, and the lines without them joined as one inline body."""
    heads = [m.group() if (m := QUOTE_PREFIX.match(t)) else "" for t in texts]
    return heads, "\n".join(t[len(h) :] for t, h in zip(texts, heads, strict=True))


def inline_comments(tok: Token, lines: list[str]) -> list[Line]:
    """The HTML comments inside one inline token, numbered by the source line each opens on."""
    out: list[Line] = []
    first, last = (tok.map or [0, 1])[0], (tok.map or [0, 1])[1]
    number, col = first + 1, 0
    # A code span can hold a comment's text, so it is blanked, lengths kept, before the search.
    seen = blank_code_spans("\n".join(lines[first:last])).split("\n")
    for child in tok.children or ():
        if child.type == "html_inline" and child.content.startswith("<!--"):
            # The source line is found by the comment's own text, searched on from the last one.
            head = child.content.split("\n")[0]
            for rows, word in ((seen, head), (lines[first:last], head)):
                at, n = next(
                    (
                        (r.find(word, col if i == number else 0), i)
                        for i in range(number, last + 1)
                        if (r := rows[i - first - 1]).find(word, col if i == number else 0) >= 0
                    ),
                    (-1, 0),
                )
                if at >= 0:
                    number, col = n, at + len(head)
                    break
            before = lines[number - 1][: max(col - len(head), 0)]
            for line, _ in comment_lines(child.content, "html", HTML, number - 1):
                out.append(line._replace(leading=line.number > number or not before.strip()))
    return out


def extract(path: Path, text: str, lex: bool = True, first: str | None = None) -> Extracted:
    """The units the rules read in this file, and whether it was read as plain text.

    Without `lex`, a code file's comments and docstrings are left unread, no rule asking for them.
    The lexer is chosen from `first` in place of the text's own first line where it is given.
    """
    lines = [line.rstrip("\r") for line in text.split("\n")]
    lexer = lexer_name(path, lines[0] if first is None else first)
    if lexer == "markdown":
        return extract_markdown(lines)
    fenced = fenced_lines(lines)
    units = [
        Unit("source", tuple(Line(n, t) for n, t in enumerate(lines, 1))),
        *line_units("code", lines, fenced),
    ]
    spec = language_of(lexer)
    if spec is None or lexer is None or not lex:
        return units, fenced, lex and path.suffix.lower() not in BASE["files"]["plain"]
    clean = text.replace("\r\n", "\n")
    found = comment_lines(clean, lexer, spec)
    if spec.get("nested"):
        found = sorted(found + nested_comments(clean, spec), key=lambda f: f[0].number)
    units += blocks("comment", [line for line, doc in found if not doc])
    units += blocks("doc", [line for line, doc in found if doc])
    if spec.get("docstrings"):
        units += python_docstrings(clean)
    return units, fenced, False


# Normalize and evaluate: the rules.


class Context(NamedTuple):
    """What a rule knows about the file a unit came from, and the lines a diff scopes it to."""

    path: Path
    root: Path | None
    fenced: frozenset[int]
    language: dict[str, Any]
    config: Config
    allowed: set[int] | None = None


# The one sentence boundary every reader shares, a terminator that no initial or abbreviation ends.
# The last dot of an ellipsis ends nothing either.
ABBREVIATIONS = ("e.g", "i.e", "vs", "etc")
TERMINATOR = (
    r"(?<!\b[A-Z])"
    + "".join(rf"(?<!\b{re.escape(abbreviation)})" for abbreviation in ABBREVIATIONS)
    + r"(?:(?<!\.)\.|[!?])"
)
# In Markdown a sentence may close inside emphasis, a code span, a quotation, or a bracket.
SENTENCE_BREAK = re.compile(TERMINATOR + r"[*_`\"')\]]*\s+")
# On a comment line the second sentence opens on a letter, in either case.
RUN_ON = re.compile(TERMINATOR + r"\s+(?=[A-Za-z])")
# Text that closes as a sentence does, or, with the colon, as a lead-in to what follows does.
SNIPPET_END = re.compile(r"[.!?][\"')\]]?\s*$")
SENT_END = re.compile(r"[.!?:][\"')\]]?\s*$")
# A spaced hyphen, the em-dash-style clause break and the paired aside alike.
# A compound word carries no spaces, and a range is digit-bounded.
DASH = re.compile(r"(?<=[^\s\d])\s+-\s+(?=[^\s\d])")
QUOTE_PREFIX = re.compile(r"^\s*(?:>\s*)+")
LIST_MARKER_TOKEN = r"(?:[-*+]|([0-9]+)[.)])"
STRONG_LABEL_TOKEN = (
    r"(?P<outer>[*_]?)(?:(?P<star>\*\*)(?P<si>_?)|__(?P<ui>\*?))"
    r"(?(star)[^*\n]|[^_\n])+?(?P<inner_colon>:\s*)?"
    r"(?(star)(?P=si)\*\*|(?P=ui)__)(?P=outer)"
)
# `- **Label** - explanation` is a definition separator, structurally a colon, so its dash is skipped.
LABEL_DASH = re.compile(rf"^\s*{LIST_MARKER_TOKEN}\s+{STRONG_LABEL_TOKEN}[.:]?\s+-\s+")
# A bullet's `**Label**:` or `**Label:**` introduces the bullet rather than a list.
LABEL_COLON = re.compile(rf"^\s*{LIST_MARKER_TOKEN}\s+{STRONG_LABEL_TOKEN}(?(inner_colon)|\s*:)")
# A lone semicolon separates a list only between labeled items, as in `Inputs: a, b; outputs: c`.
LABEL_WORD = r"[\w`]+(?:[./-][\w`]+)*"
LABELED_ITEM = re.compile(rf"^\s*[*_]*{LABEL_WORD}(?:\s+{LABEL_WORD}){{0,2}}[*_]*:[*_]*(?:\s|$)")
LIST_MARKER = re.compile(rf"^\s*{LIST_MARKER_TOKEN}\s")
JOINED_SEMICOLON = re.compile(r"(?<![&#])\b(\w+);(?=\w)")
CELL_BREAK = re.compile(r"(?<!\\)\|")
TABLE_ROW = re.compile(r"^\s*(?:>\s*)*\|")
# A word-joining character before the repeat keeps "either/or or" from reading as a doubled word.
DUPWORD = re.compile(r"(?<![\w/-])(\w+)\s+\1\b", re.IGNORECASE)
# A step marker is a label on the sentence that follows, so its dot terminates nothing.
ENUM_PREFIX = re.compile(r"^\d+[.)]\s+")
# A body that is only a URI is a reference, and a lone key is disabled configuration.
BARE_URI = re.compile(r"^(?:<(?:https?|ftp)://[^>\s]+>|(?:https?|ftp)://[^>\s]+)$", re.IGNORECASE)
KEY_ONLY = re.compile(r"^\S+:$")
# One key with one value is a line a reader pastes, unless it closes as a sentence does.
SNIPPET = re.compile(r"^\S+:\s+\S+$")
# A key, a separator, a space, and a value read as configuration only in a run of two or more.
# One such line alone is as often a marker comment like `note: obsolete`.
CONFIG_LINE = re.compile(r"^\S+\s*[:=]\s+\S")
CONFIG_RUN_MIN = 2
# A label opening a definition names the thing defined, so its lowercase is no sentence opening.
COMMENT_LABEL = re.compile(r"^[A-Za-z_][\w.-]*\s+-\s+")
INDENT_BLOCK = 4


def strip_inline_code(s: str) -> str:
    """The text with each code span emptied, so a span reads as one token of backticks alone."""
    return blank_code_spans(s, fill="")


def strip_code_but_numbers(s: str) -> str:
    """The text with each code span emptied, one holding a number alone read as the digit `0`."""
    return blank_code_spans(s, fill="", number="0")


def strip_quoted(s: str) -> str:
    """Blank a Markdown quotation, keeping the terminator US English closes a sentence inside."""
    return re.sub(r'"([^"\n]*?)([.!?]?)"', r'""\2', s)


def starts_lowercase(text: str) -> bool:
    """Whether the text opens with a lowercase letter, a tier-4 marker being no letter."""
    return text[:1].islower() and text[0] not in TIER4


def leading_indent(line: str) -> int:
    """The columns of leading space on a source line, tabs read as four."""
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def strip_list_marker(text: str) -> str:
    return LIST_MARKER.sub("", text, count=1).strip()


def row_cells(text: str) -> list[str]:
    """A table row opening with a pipe split into its cells, and any other line left whole.

    A cell ends at a pipe no backslash escapes, inside a code span too, which is how markdown-it-py
    splits a row. So no code span or quotation read from a cell reaches into the next one.
    """
    return CELL_BREAK.split(text) if TABLE_ROW.match(text) else [text]


def by_cell(text: str, blank: Callable[[str], str]) -> str:
    """Blank a line a cell at a time, keeping every pipe that ends a cell where it was.

    An unpaired quote mark in one cell would otherwise hide every cell up to the next quote.
    """
    return "|".join(blank(cell) for cell in row_cells(text))


def prose_lines(unit: Unit) -> Iterable[tuple[int, str, str]]:
    """Each `codeless` line's number, its text, and that text without quotations either.

    The unit has each code span blanked already, paired across a line break as Markdown pairs it.
    """
    for line in unit.lines:
        txt = line.text
        prose = by_cell(txt, strip_quoted)
        yield line.number, txt, QUOTE_PREFIX.sub(lambda m: " " * len(m.group()), prose, count=1)


NUMERIC = f"0-9{''.join(sorted(TIER3))}"
TIER2_CLASS = f"[{''.join(TIER2)}]"
NUMBER_MARK = r"*_$\u00a2-\u00a5\u20a0-\u20cf\\"
OPENING_MARK = rf"[{NUMBER_MARK}(\[+\-]*"
NUMBER_AFTER = re.compile(
    rf"\s*(?:{TIER2_CLASS}|{OPENING_MARK}(?:[\u00b1\u2212]{OPENING_MARK})?\.?[{NUMERIC}])"
)
NUMBER_ALONE_REVERSED = rf"[{NUMBER_MARK}%]*[{NUMERIC}][{NUMERIC}{NUMBER_MARK}%.,+\-\u00b1\u2212]*"
NUMBER_BEFORE_REVERSED = re.compile(
    rf"\s*(?:{TIER2_CLASS}|[{NUMBER_MARK}%]*[{NUMERIC}]"
    rf"|[{NUMBER_MARK}%]*[)\]]{NUMBER_ALONE_REVERSED}[(\[]"
    rf"[{NUMBER_MARK}+\-\u00b1\u2212]*(?![^\s|]))"
)


def in_numeric_context(line: str, flipped: str, pos: int) -> bool:
    """Whether a tier-2 character is flanked by a number, a unit, or an operator, past any spaces.

    A number is found past the marks written onto it. Those are a sign, a decimal point, a currency
    or percent sign, a bracket, emphasis, and a backslash escape. `flipped` is `line` reversed, so
    the left flank is matched outward from the operator too. That keeps the check linear.

    A bracket closing just before the operator counts only where it holds a number alone. It also
    opens the line, a table cell, or a word of its own, past any marks. So a list marker, a link's
    target, a subscript, and a footnote mark do not count.
    """
    return bool(
        NUMBER_AFTER.match(line, pos + 1) or NUMBER_BEFORE_REVERSED.match(flipped, len(line) - pos)
    )


COMBINING_DIACRITICS = frozenset(map(chr, range(0x300, 0x370))) - {chr(0x34F)}


def charset_findings(lineno: int, line: str) -> list[Finding]:
    """Each non-ASCII character judged by its tier, a Latin letter and its diacritics passed."""
    out: list[Finding] = []
    carrier = marker = False
    flipped = line[::-1]
    for pos, ch in enumerate(line):
        after_marker, marker = marker, ch in TIER4
        if ch.isascii():
            carrier = ch.isalpha()
            continue
        if marker or (after_marker and ch == VARIATION_SELECTOR_16):
            carrier = False
            continue
        name = unicodedata.name(ch, f"U+{ord(ch):04X}")
        if (
            unicodedata.category(ch).startswith("L")
            and name.startswith("LATIN ")
            and not unicodedata.decomposition(ch).startswith("<")
        ):
            carrier = True
            continue
        if carrier and ch in COMBINING_DIACRITICS:
            continue
        carrier = False
        code = f"{ord(ch):04X}"
        if ch in TIER1:
            fix = TIER1[ch]
            hint = "restructure the sentence" if fix == "restructure" else f"use '{fix}'"
            out.append(finding(lineno, "charset", name=name, code=code, hint=hint))
        elif ch in TIER2 and not in_numeric_context(line, flipped, pos):
            out.append(
                finding(lineno, "charset", "charset-tier2", name=name, code=code, fix=TIER2[ch])
            )
        elif ch not in TIER2 and ch not in TIER3:
            out.append(finding(lineno, "charset-unknown", name=name, code=code))
    return out


def rule_charset(unit: Unit, ctx: Context) -> list[Finding]:
    """Each line's non-ASCII judged by tier, read from a `spanless` or a `code` unit.

    A Markdown code span is quoted data, as a fence is, so the `spanless` unit has it blanked.
    One holding a number alone is a digit there, so it still keeps a tier-2 operator beside it.
    Outside Markdown a backtick is structural, such as a shell command substitution, so a code
    line is read whole. So are Markdown front matter and an HTML block.
    """
    return [f for line in unit.lines for f in charset_findings(line.number, line.text)]


def rule_semicolon(unit: Unit, ctx: Context) -> list[Finding]:
    """A Markdown semicolon, unless its sentence is a list carrying a comma that needs one.

    A semicolon with a word character on both sides is read as inside one token, as in `TL;DR`,
    so it is no finding. An HTML entity's closing semicolon is still one.

    A table row opening with a pipe is read a cell at a time, split where `row_cells` splits it.
    `prose_lines` blanks each cell on its own and leaves every pipe ending one where it was.
    """
    out: list[Finding] = []
    for n, _txt, prose in prose_lines(unit):
        line = JOINED_SEMICOLON.sub(r"\1_", prose)
        pieces = (
            s for cell in row_cells(line) for s in SENTENCE_BREAK.split(LABEL_COLON.sub("", cell))
        )
        for sentence in (s for s in pieces if s.strip()):
            head, _, tail = sentence.partition(";")
            listish = sentence.count(";") > 1 or (
                LABELED_ITEM.match(LIST_MARKER.sub("", head, count=1)) is not None
                and LABELED_ITEM.match(tail) is not None
            )
            if not (listish and "," in sentence):
                out += [finding(n, "semicolon")] * sentence.count(";")
    return out


def rule_dash(unit: Unit, ctx: Context) -> list[Finding]:
    out: list[Finding] = []
    for n, _txt, line in prose_lines(unit):
        skip = LABEL_DASH.match(line)
        out += [
            finding(n, "dash") for m in DASH.finditer(line) if not (skip and m.start() < skip.end())
        ]
    return out


def unit_texts(unit: Unit, ctx: Context) -> Iterable[tuple[int, str]]:
    """Each unfenced line's prose: Markdown without code spans or quotations, a comment as written."""
    for line in unit.lines:
        if line.number in ctx.fenced:
            continue
        if unit.kind != "codeless":
            yield line.number, strip_inline_code(line.text)
            continue
        yield line.number, by_cell(line.text, strip_quoted)


def rule_dupword(unit: Unit, ctx: Context) -> list[Finding]:
    """A duplicated word, each comment judged on its own so a neighbor's last word is no repeat."""
    allow = ctx.config.exempt["dupword_allow"]
    return [
        finding(n, "dupword", word=m.group(1))
        for n, text in unit_texts(unit, ctx)
        for m in DUPWORD.finditer(text)
        if m.group(0).lower() not in allow
    ]


def rule_spelling(unit: Unit, ctx: Context) -> list[Finding]:
    joined: dict[int, list[str]] = {}
    for n, text in unit_texts(unit, ctx):
        joined.setdefault(n, []).append(text)
    out: list[Finding] = []
    for n, texts in joined.items():
        for m in ctx.config.british_re.finditer(" ".join(texts)):
            found = m.group(0)
            us = ctx.config.british[found.lower()]
            us = us.upper() if found.isupper() else us.capitalize() if found[0].isupper() else us
            out.append(finding(n, "spelling", found=found, us=us))
    return out


def rule_sentence_split(unit: Unit, ctx: Context) -> list[Finding]:
    """A Markdown line ending mid-sentence that the next prose line continues in lowercase."""
    out: list[Finding] = []
    prev, prev_no = "", 0
    for n, txt, _prose in prose_lines(unit):
        stripped = txt.strip()
        is_prose = bool(stripped) and not stripped.startswith(("|", ">", "#"))
        is_prose = is_prose and not re.match(r"^\s*\[[^\]]+\]:", stripped)
        p = prev.strip()
        ended = not p or SENT_END.search(p) or p.endswith((":", "-", "|"))
        if is_prose and not ended and starts_lowercase(stripped):
            out.append(finding(prev_no, "sentence-split"))
        prev, prev_no = (txt if is_prose else ""), n
    return out


HOME_PATH = re.compile(
    r"(?:/home/|/Users/|[A-Za-z]:\\(?i:users)\\)(?P<user>[A-Za-z][A-Za-z0-9._-]*)"
)

COMPOSE_FILE = re.compile(r"(?:docker-)?compose(?:\.[\w-]+)?\.ya?ml")
VOLUMES_KEY = re.compile(r"^\s*volumes:\s*(?:#.*)?$")
SHORT_MOUNT = re.compile(
    r"""^\s*-\s+["']?(?:[A-Za-z]:(?=[\\/]))?(?:\$\{[^}]*\}|[^:\s"'{}])+:(?P<target>/[^:\s"']*)"""
)
LONG_MOUNT = re.compile(r"""^\s*(?:-\s+)?target:\s+["']?(?P<target>/[^\s"']*)""")
SCALAR_LEAD = re.compile(r"^\s*(?:-\s+)*")
SCALAR_KEY = re.compile(r":\s+(?:[!&]\S*\s+)*$")


def scalar_openers(texts: list[str]) -> dict[int, int]:
    """The line index of each YAML block scalar header, and the column its content sits deeper than."""
    out: dict[int, int] = {}
    text = "\n".join(texts)
    starts = Starts(text)
    tokens: Iterator[tuple[int, tuple[str, ...], str]] = lexer_for("yaml").get_tokens_unprocessed(
        text
    )
    for offset, kind, value in tokens:
        if kind not in Punctuation.Indicator or value not in "|>":
            continue
        number, col = starts.at(offset)
        row, line = number - 1, texts[number - 1]
        lead = len(line) - len(SCALAR_LEAD.sub("", line, count=1))
        out[row] = lead if SCALAR_KEY.search(line[lead:col]) else len(line) - len(line.lstrip())
    return out


def container_paths(lines: tuple[Line, ...]) -> dict[int, range]:
    """Where a Compose volume entry names its container path, a path an image ships, not a host.

    The host side keeps a `${...}` expansion and a drive letter whole, so neither colon splits it.
    A sequence may sit at its key's own indent, so only a sibling key closes the block. A `|` or
    `>` block scalar is text, so every line deeper than the node that opens one is skipped.
    """
    out: dict[int, range] = {}
    block: int | None = None
    opaque: int | None = None
    openers = scalar_openers([line.text for line in lines])
    for row, line in enumerate(lines):
        body = line.text.lstrip()
        if not body or body.startswith("#"):
            continue
        indent = len(line.text) - len(body)
        if opaque is not None and indent > opaque:
            continue
        opaque = None
        if row in openers:
            opaque = openers[row]
        if block is not None and (indent < block or (indent == block and body[0] != "-")):
            block = None
        if VOLUMES_KEY.match(line.text):
            block = indent
            continue
        m = SHORT_MOUNT.match(line.text) or LONG_MOUNT.match(line.text)
        if block is not None and m:
            out[line.number] = range(*m.span("target"))
    return out


def rule_home_path(unit: Unit, ctx: Context) -> list[Finding]:
    """An absolute home path naming a real account, on any line, a fenced transcript included."""
    exempt = ctx.config.exempt
    if ctx.root is not None and "home-path" in exempt_rules(ctx.path, ctx.root, ctx.config):
        return []
    inside = container_paths(unit.lines) if COMPOSE_FILE.fullmatch(ctx.path.name) else {}
    return [
        finding(line.number, "home-path", path=m.group(0))
        for line in unit.lines
        for m in HOME_PATH.finditer(line.text)
        if m.group("user").lower() not in exempt["service_accounts"]
        and m.start() not in inside.get(line.number, range(0))
    ]


# A backtick span, an inline link target, and a reference definition each assert a path.
LINK_TARGET = re.compile(r"\]\(([^)\s]+)\)")
REF_DEF = re.compile(r"^\s*\[[^\]]+\]:\s+(\S+)")
# A placeholder, a glob, an expansion, or a scheme, the colon covering URLs and drive letters.
PATH_FOREIGN = frozenset("<>{}$*?\"'\\:!|,;")


def path_candidate(token: str, in_span: bool = True) -> str | None:
    """The relative path a token asserts, a backtick span only where it is shaped like a file."""
    token = token.split("#", 1)[0]
    if not token or any(c.isspace() for c in token) or PATH_FOREIGN & set(token):
        return None
    if token.startswith(("/", "~", "-", "#")):
        return None
    last = token.rsplit("/", 1)[-1]
    if in_span and ("/" not in token or "." not in last or not last.strip(".")):
        return None
    return token.removeprefix("./")


@functools.cache
def carried_paths(root: str) -> frozenset[str]:
    """Paths the manifest declares as carried, which docs name as fleet layout."""
    try:
        data: dict[str, Any] = json.loads(
            (Path(root) / "spec" / "files.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return frozenset()
    entries: list[object] = data.get("baseline", [])
    return frozenset(
        e["path"] for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)
    )


@functools.cache
def once_tracked(root: str, rel_path: str) -> bool:
    """Whether git at `root` ever recorded `rel_path`, the deletion signature this rule keys on."""
    found = git_text("-C", root, "log", "-1", "--format=%H", "--", rel_path, env=tree_env())
    return bool((found or "").strip())


def span_contents(raw: str, masked: str) -> list[str]:
    """The content of each code span a line holds whole, read from `raw` where `masked` spaces it.

    The two differ at every content character but a space, and a path holds none. So a differing
    run with a backtick on either side is one span's content in full. A span wrapped across a line
    break has no backtick on one side.
    """
    out: list[str] = []
    start = -1
    for i, (was, now) in enumerate(zip(raw + "\n", masked + "\n", strict=True)):
        if was != now:
            start = i if start < 0 else start
            continue
        if start > 0 and masked[start - 1] == "`" and now == "`":
            out.append(raw[start:i])
        start = -1
    return out


def rule_dead_path(unit: Unit, ctx: Context) -> list[Finding]:
    """A Markdown path git once tracked and the tree no longer holds, unless it lives elsewhere."""
    root = ctx.root or (Path(found) if (found := repo_root(ctx.path)) else None)
    if root is None:
        return []
    base = ctx.path.resolve().parent
    exempt = carried_paths(str(root)) | ctx.config.exempt["hub_hosted"]
    out: list[Finding] = []
    for line in unit.lines:
        m = REF_DEF.match(line.raw)
        tokens = (
            [(m.group(1), False)]
            if m
            else [
                *((s, True) for s in span_contents(line.raw, line.text)),
                *((t.group(1), False) for t in LINK_TARGET.finditer(line.text)),
            ]
        )
        for token, in_span in tokens:
            rel_path = path_candidate(token, in_span)
            if rel_path is None or (root / rel_path).exists() or (base / rel_path).exists():
                continue
            for anchor in {root, base}:
                try:
                    key = (anchor / rel_path).resolve().relative_to(root.resolve()).as_posix()
                except ValueError:
                    continue
                if key not in exempt and once_tracked(str(root), key):
                    out.append(finding(line.number, "dead-path", token=token))
                    break
    return out


TOC_MODULE = Path(__file__).resolve().with_name("markdown_toc.py")


def toc_module() -> ModuleType:
    """The sibling Table of Contents module, imported for the `toc` rule and the generated-list exemption.

    The exemption reads it for each Markdown file any other rule judges, so most runs import it.
    A downstream copy of the gate may sit beside its data file alone, and every other rule must run there.
    So the exemption reads an import that fails as no exempt line.
    """
    import markdown_toc

    return markdown_toc


@functools.cache
def toc_levels(root: str) -> tuple[int, int]:
    """The heading levels the repository's workspace file lists in a Table of Contents."""
    levels: tuple[int, int] = toc_module().repo_levels(Path(root))
    return levels


def generated_toc_lines(text: str, root: Path | None) -> frozenset[int]:
    """The numbers of the list lines that equal the entry `markdown_toc` generates at their position.

    A hand-written or stale entry is not exempt. Nor is any line when the sibling module is absent,
    so a gate copy without it reads every line as before.
    """
    try:
        toc = toc_module()
    except ImportError:
        return frozenset()
    levels: tuple[int, int] = toc_levels(str(root)) if root else toc.DEFAULT_LEVELS
    lines = [line.rstrip("\r") for line in text.split("\n")]
    parsed: Parsed = toc.parse(lines)
    if parsed.toc_at is None or not parsed.list_spans:
        return frozenset()
    start, end = parsed.list_spans[0]
    owed: list[str] = toc.expected_entries(parsed.headings, parsed.toc_at, levels)
    shown = [n for n in range(start, end) if lines[n].strip()]
    return frozenset(n + 1 for n, entry in zip(shown, owed) if lines[n] == entry)


def rule_toc(unit: Unit, ctx: Context) -> list[Finding]:
    """A Table of Contents that is stale, or an omit marker that is missing or misplaced.

    The rule reads the whole file, since a heading edited anywhere changes the list.
    """
    if ctx.path.suffix.lower() != ".md":
        return []
    root = ctx.root
    levels: tuple[int, int] = toc_levels(str(root)) if root else toc_module().DEFAULT_LEVELS
    top = root is not None and ctx.path.resolve() == (root / "README.md").resolve()
    text = "\n".join(line.text for line in unit.lines)
    stale: list[TocFinding] = toc_module().check_text(text, levels, top)
    return [finding(f.line, "toc", "toc", detail=f.message) for f in stale]


PASTE_SHAPES = {
    "angle": re.compile(r"(?<!<)<[A-Za-z][\w.|/:@-]*(?: [A-Za-z][\w.|/:@-]*)*>"),
    "bracket": re.compile(r"(?<![\w.\[\]$}^])\[(-{0,2}[A-Za-z][\w./-]*)(?: \.\.\.)?\](?![*?+)])"),
    "alternation": re.compile(r"(?<![\w.|-])[\w.-]+(?:\|[\w.-]+)+(?![\w.|)-])"),
}


CASE_ARM = re.compile(r"(?m)^[ \t]*\(?[^\s()<>]+\)")
REGEX_OPERAND = re.compile(r"\[\[(?:(?!\]\])[^\n])*?=~[ \t]+(\S+)")
GLOB_OPERAND = re.compile(r"\[\[(?:(?!\]\])[^\n])*?(?:==|!=|=)[ \t]+(\S+)")


def blanked(value: str) -> str:
    return re.sub(r"[^\n]", " ", value)


def heredoc_rest(value: str) -> tuple[int, int] | None:
    """Where a heredoc token's opening line resumes past its label and where that line ends.

    None where `value` opens no heredoc. The text between the two is ordinary shell code. A match
    always holds a line break, since `HEREDOC` requires one after the opening line.
    """
    if not (m := re.match(HEREDOC, value)):
        return None
    return m.end(4) + len(m[2]), value.find("\n")


def shell_literals(text: str, lexer: str) -> str:
    """The command with what its shell takes literally blanked, each line break kept.

    That is a quotation, an escape, a comment, a `${...}` expansion, and a heredoc's label and body,
    as the shell's lexer reads them. So a `$(...)` inside a double quotation stays code. A heredoc's
    opening line past its label is read as any other command is, its own literals blanked. A line
    break is added for the lexer, since its comment rule ends on one and a code span has none.
    """
    out: list[str] = []
    depth = 0
    tokens: Iterator[tuple[tuple[str, ...], str]] = lexer_for(lexer).get_tokens(text + "\n")
    for kind, value in tokens:
        opens = kind in String.Interpol and value == "${"
        depth += opens - (depth > 0 and kind in String.Interpol and value == "}")
        if kind in String.Heredoc and (split := heredoc_rest(value)):
            cut, eol = split
            rest = shell_literals(value[cut:eol], lexer)
            out.append(blanked(value[:cut]) + rest + blanked(value[eol:]))
        elif opens or depth or kind in Comment or (kind in String and kind not in String.Backtick):
            out.append(blanked(value))
        else:
            out.append(value)
    return "".join(out)[: len(text)]


SECOND_SHELLS: dict[str, dict[str, Any]] = {
    name: spec for spec in COMMANDS["second_shells"]["shells"] for name in spec["names"]
}
LAUNCHERS: dict[str, dict[str, Any]] = COMMANDS["second_shells"]["launchers"]
RESERVED: frozenset[str] = frozenset(COMMANDS["second_shells"]["reserved"])
SECOND_SHELL_NAME = re.compile(
    rf"(?<![^\s;&|(`])(?:[^\s;&|()`]*/)?(?:{'|'.join(map(re.escape, SECOND_SHELLS))})(?![^\s;&|)])"
)
REDIRECT = re.compile(r"\d*(?:[<>]|&>)")
REDIRECT_ALONE = re.compile(r"\d*(?:[<>]+|&>>?)[&|]?")


class ShellWord(NamedTuple):
    start: int
    raw: str
    lead: str
    value: str
    handed: str | None


def dequoted(raw: str) -> str | None:
    """`raw` with its quoting removed as a POSIX shell removes it, or None where a quote is open."""
    try:
        return " ".join(shlex.split(raw))
    except ValueError:
        return None


def shell_char_kinds(text: str, lexer: str) -> str:
    """One letter per character of `text`, saying how the shell reading it splits it into words.

    `c` is code and `s` a command substitution's text, which the shell runs rather than passes
    on, with `S` the outermost substitution's own delimiters. `w` is a line continuation and `#` a
    comment. `h` is a heredoc's label and `H` its body, and the rest of its opening line is code.
    `x` is a quotation, an escape, a `${...}` expansion, or any other literal.
    """
    out: list[str] = []
    depth = subst = 0
    tick = False
    tokens: Iterator[tuple[tuple[str, ...], str]] = lexer_for(lexer).get_tokens(text + "\n")
    for kind, value in tokens:
        opens = kind in Keyword and value in ("$(", "$((")
        closes = subst > 0 and kind in Keyword and value in (")", "))")
        if kind in String.Backtick and value == "`" and not subst:
            tick = not tick
            out.append("S")
        elif opens or closes:
            subst += 1 if opens else -1
            out.append(("S" if subst == int(opens) else "s") * len(value))
        elif subst or tick:
            out.append("s" * len(value))
        elif depth or (kind in String.Interpol and value == "${"):
            depth += (value == "${") - (value == "}" and kind in String.Interpol)
            out.append("x" * len(value))
        elif kind in Comment:
            out.append("#" * len(value))
        elif kind in String.Escape and value == "\\\n":
            out.append("ww")
        elif kind in String.Heredoc and (split := heredoc_rest(value)):
            cut, eol = split
            rest = shell_char_kinds(value[cut:eol], lexer)
            out.append("h" * cut + rest + "H" * (len(value) - eol))
        elif kind in String.Heredoc:
            out.append("h" * len(value))
        elif kind in String:
            out.append("x" * len(value))
        else:
            out.append("c" * len(value))
    return "".join(out)[: len(text)]


def shell_commands(text: str, kinds: str) -> list[list[ShellWord]]:
    """The simple commands in `text`, each as its words, split as `kinds` marks the characters.

    A word's value is its text once the shell removes its quoting. What it hands on is that text
    with the first shell's own code blanked, which that shell has already read. An ampersand
    beside an angle bracket is part of a redirection, as in `2>&1` and `&>`, rather than the end
    of a command.
    """
    commands: list[list[ShellWord]] = [[]]
    start = -1

    def flush(end: int, ends: bool) -> None:
        nonlocal start
        if start >= 0:
            raw, marks = text[start:end], kinds[start:end]
            masked = "".join(" " if k in "csS" else c for c, k in zip(raw, marks, strict=True))
            value = dequoted(raw)
            value = raw if value is None else value
            word = ShellWord(start, raw, marks[0], value, dequoted(masked))
            commands[-1].append(word)
            start = -1
        if ends and commands[-1]:
            commands.append([])

    for i, (ch, kind) in enumerate(zip(text, kinds, strict=True)):
        redirects = text[i - 1 : i] in ("<", ">") or text[i + 1 : i + 2] == ">"
        if kind in "#H" or (kind == "c" and (ch in "\n;|()" or (ch == "&" and not redirects))):
            flush(i, True)
        elif kind == "w" or (kind == "c" and ch in " \t"):
            flush(i, False)
        elif start < 0:
            start = i
    flush(len(text), True)
    return [c for c in commands if c]


def takes_value(option: str, values: set[str]) -> bool:
    """Whether an option word takes the next word as its value, as `values` names the options."""
    if option.startswith("--"):
        name, eq, _ = option.partition("=")
        return name in values and not eq
    letters = cluster(option, values)
    return letters[-1:] in values and len(letters) == len(option) - 1


def cluster(option: str, values: set[str]) -> str:
    """A short option cluster's own letters, up to and including the first that takes a value."""
    letters = option[1:]
    taken = next((at for at, letter in enumerate(letters) if letter in values), len(letters))
    return letters[: taken + 1]


def is_redirect(word: ShellWord) -> bool:
    return word.lead in "ch" and bool(REDIRECT.match(word.raw))


def launcher_span(words: list[ShellWord], spec: dict[str, Any]) -> int | None:
    """How many words a launcher's own options and operands take before the command it runs.

    None means an option in `no_run` is set, such as `command -v`, so the launcher runs nothing.
    """
    values: set[str] = set(spec["values"])
    operands: int = spec["operands"]
    no_run: set[str] = set(spec.get("no_run", []))
    options, pending = True, False
    for at, word in enumerate(words):
        v = word.value
        if pending:
            pending = False
        elif is_redirect(word):
            pending = bool(REDIRECT_ALONE.fullmatch(word.raw))
        elif options and v == "--":
            options = False
        elif options and len(v) > 1 and v[0] == "-":
            if v.partition("=")[0] in no_run or (v[1] != "-" and no_run & set(cluster(v, values))):
                return None
            pending = takes_value(v, values)
        elif ASSIGNMENT.match(word.raw):
            continue
        elif operands:
            operands -= 1
        else:
            return at
    return len(words)


def handed_strings(
    words: list[ShellWord], spec: dict[str, Any]
) -> tuple[list[ShellWord], int | None]:
    """The words after a second shell's name that it runs, and where a command it runs as is opens.

    An `operand` shell runs its first operand once a flag in `flags` is set, as `sh -c` does. Each
    letter of its option cluster in `values` takes a following word, and the cluster reads on, as
    in `bash -oc pipefail`. A `value` shell runs the value of an option in `flags`, as `su -c`
    does. An option in `commands` names a user to run a command as, as `runuser -u` does. The
    command after a `--` then runs as it is. A `rest` shell runs every operand after its first, as
    `ssh` runs all that follows its destination. In a `value` or `rest` shell, an option in
    `values` takes the rest of its cluster or the next word, as getopt reads it. A redirection's
    operator standing alone takes the next word too.
    """
    mode: str = spec["string"]
    flags: set[str] = set(spec["flags"])
    values: set[str] = set(spec["values"])
    commands: set[str] = set(spec.get("commands", []))
    out: list[ShellWord] = []
    marked = ended = runs = string_next = False
    options = True
    operands = skip = 0
    for at, word in enumerate(words):
        v = word.value
        if string_next:
            out.append(word)
            string_next = False
        elif skip:
            skip -= 1
        elif is_redirect(word):
            skip = int(bool(REDIRECT_ALONE.fullmatch(word.raw)))
        elif ended:
            out.append(word)
        elif options and v == "--":
            if mode == "value" and runs and not out:
                return out, at + 1
            options = mode == "value"
        elif options and v.startswith("--"):
            name, eq, _ = v.partition("=")
            if name in flags and mode == "value":
                out += [word] if eq else []
                string_next = not eq
            marked |= name in flags
            runs |= name in commands
            skip = int(not string_next and takes_value(v, values))
        elif options and len(v) > 1 and v[0] in "-+" and mode == "operand":
            marked |= any(letter in flags for letter in v[1:])
            skip = sum(letter in values for letter in v[1:])
        elif options and len(v) > 1 and v[0] in "-+":
            letters = cluster(v, values | flags if mode == "value" else values)
            runs |= bool(commands & set(letters))
            if mode == "value" and letters[-1:] in flags:
                attached = len(letters) < len(v) - 1
                out += [word] if attached else []
                string_next = not attached
            else:
                skip = int(takes_value(v, values))
        elif v != "-" or not options:
            operands += 1
            if mode == "operand":
                return [word] if marked else [], None
            if mode == "rest" and operands > 1:
                out.append(word)
                ended = True
    return out, None


def handed_words(words: list[ShellWord]) -> list[tuple[list[ShellWord], str, str]]:
    """Each run of words in one simple command that a second shell runs, with its name and mode.

    The second shell is the command the simple command runs. It is read past a leading `$`
    prompt, and past the command's assignments and reserved words. It is read past each launcher
    too, such as `sudo` or `timeout`, with that launcher's own options and operands. A shell's
    name as another command's argument runs no shell.
    """
    out: list[tuple[list[ShellWord], str, str]] = []
    at = 0
    while at < len(words):
        word = words[at]
        name = word.value.rsplit("/", 1)[-1] if word.lead == "c" else ""
        prompt = at == 0 and word.raw == "$"
        if word.lead == "c" and (prompt or ASSIGNMENT.match(word.raw) or word.raw in RESERVED):
            at += 1
        elif name in LAUNCHERS:
            span = launcher_span(words[at + 1 :], LAUNCHERS[name])
            if span is None:
                break
            at += 1 + span
        elif name in SECOND_SHELLS:
            spec = SECOND_SHELLS[name]
            strings, rest = handed_strings(words[at + 1 :], spec)
            if spec["string"] == "rest":
                out += [(strings, word.value, "rest")] if strings else []
            else:
                out += [([string], word.value, spec["string"]) for string in strings]
            if rest is None:
                break
            at += 1 + rest
        else:
            break
    return out


def joined_command(text: str, kinds: str, words: list[ShellWord], found: list[range]) -> str | None:
    """The one command `ssh` builds from `words`, joined by spaces, or None where a quote is open.

    A line break of `text` between two words becomes a line continuation. So the command stays
    one line to the shell reading it, and each placeholder keeps its line. Each word is read as
    `kinds` marks it, a wrapped span's line breaks being spaces there.

    Each placeholder the first shell already reported is blanked from its word first, and so is
    each command substitution, which the first shell runs itself. The word's quoting is then
    removed, so the second reading reports neither.
    """
    parts: list[str] = []
    end = 0
    for word in words:
        spans = range(word.start, word.start + len(word.raw))
        kept = (
            " " if kinds[i] in "sS" or any(i in r for r in found) else c
            for i, c in zip(spans, word.raw, strict=True)
        )
        piece = dequoted("".join(kept))
        if piece is None:
            return None
        gap = text[end : word.start].count("\n")
        parts += [" " + "\\\n" * gap if parts else "\n" * gap, piece]
        end = spans.stop
    return "".join(parts)


def second_shell_texts(
    text: str, bare: str, lexer: str, found: list[range], wrapped: bool = False
) -> list[tuple[str, str]]:
    """Each string `text` hands to a second shell, as that shell receives it, with its name.

    Each is led by the line breaks before it in `text`, so a line counted in it is a line of
    `text`. A string whose quoting does not close is not read. `found` holds the spans the first
    shell's own reading reported. A command substitution's commands are read on their own, each
    delimiter standing as a command's end. A `wrapped` text's line breaks are read as spaces.
    """
    if not SECOND_SHELL_NAME.search(bare):
        return []
    split = text.replace("\n", " ") if wrapped else text
    kinds = shell_char_kinds(split, lexer)
    out: list[tuple[str, str]] = []
    for words in shell_commands(split, kinds):
        for strings, name, mode in handed_words(words):
            if mode == "rest":
                handed = joined_command(text, kinds, strings, found)
            elif (handed := strings[0].handed) is not None:
                handed = "\n" * text[: strings[0].start].count("\n") + handed
            if handed is not None:
                out.append((handed, name))
    if "S" in kinds:
        inner = "".join(
            c if k == "s" else ";" if k == "S" else "\n" if c == "\n" else " "
            for c, k in zip(text, kinds, strict=True)
        )
        out += second_shell_texts(inner, shell_literals(inner, lexer), lexer, found, wrapped)
    return out


def placeholders(
    text: str, dialect: dict[str, Any], shell: str = "", wrapped: bool = False
) -> list[tuple[int, str, re.Match[str], str]]:
    """Each placeholder `text` holds as its shell reads it, by line, shape, match, and second shell.

    A string handed to a second shell is read again, as the command that shell runs.
    """
    bare = shell_literals(text, dialect["lexer"])
    taken = [range(m.start(), m.end()) for m in CASE_ARM.finditer(bare)]
    regexes = [range(m.start(1), m.end(1)) for m in REGEX_OPERAND.finditer(bare)]
    globs = [range(m.start(1), m.end(1)) for m in GLOB_OPERAND.finditer(bare)]
    out: list[tuple[int, str, re.Match[str], str]] = []
    found: list[range] = []
    shapes: list[str] = dialect["shapes"]
    for shape in shapes:
        for m in PASTE_SHAPES[shape].finditer(bare):
            exempt = regexes if shape == "alternation" else regexes + globs
            if any(m.start() in r for r in taken) or (
                shape != "angle" and any(m.start() in r for r in exempt)
            ):
                continue
            taken.append(range(m.start(), m.end()))
            found.append(taken[-1])
            out.append((bare[: m.start()].count("\n"), shape, m, shell))
    if dialect.get("second_shells"):
        for inner, name in second_shell_texts(text, bare, dialect["lexer"], found, wrapped):
            out += placeholders(inner, dialect, name)
    return out


def rule_paste_safe(unit: Unit, ctx: Context) -> list[Finding]:
    """A placeholder in a Markdown command that the shell reads as syntax when it is pasted.

    Each command is a code span opening with a command or a shell fence's content. Each finding is
    reported on the line holding the placeholder. A string handed to a second shell, as `sh -c`
    takes one, is quoted to the first and read again as the command the second runs. A `case`
    arm's pattern is the shell's own syntax, and so is a `[[ ]]` operand. A `=~` operand may hold
    a bracket or an alternation, and a glob operand a bracket only.
    """
    out: list[Finding] = []
    for line in unit.lines:
        dialect: dict[str, Any] = COMMANDS["dialects"][line.dialect]
        for row, shape, m, shell in placeholders(line.text, dialect, wrapped=line.wrapped):
            at = line.number + row
            fields: dict[str, str] = {"shell": shell} if shell else {}
            if shape == "bracket" and m[1].startswith("-"):
                message = "paste-safe-flag"
            elif shape == "bracket":
                message, fields["name"] = "paste-safe-bracket", m[1]
            else:
                message = "paste-safe" if shape == "angle" else "paste-safe-alternation"
            if shell:
                message += "-in-shell"
            out.append(finding(at, "paste-safe", message, token=m.group(), **fields))
    return out


def is_instruction_text(path: Path, root: Path | None) -> bool:
    """Whether this Markdown file is instruction text, a skill matched by its root."""
    if path.suffix.lower() not in BASE["files"]["markdown"]:
        return False
    key = repo_key(path, root) if root is not None else rel(path)
    if key in INSTRUCTION_DOCS or key.startswith(tuple(BASE["skill_roots"])):
        return True
    plugin: str
    skills: str
    plugin, skills = BASE["plugin_skills"]
    return key.startswith(plugin) and skills in key[len(plugin) :]


# A bare reference, two to five digits: one is an ordinal, and six is a hex color.
ISSUE_REF = re.compile(r"(?<!#)#([0-9]{2,5})(?!\w)")
# A URI, whose fragment is a number after a `#` and is not a reference to anything here.
URI_SPAN = re.compile(r"[a-z][a-z0-9+.-]*://[^\s<>\])]+", re.IGNORECASE)
# The link spelling, read in instruction text only, on the one forge the rule text names.
FORGE_REF = re.compile(
    r"https?://(?:www\.)?github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/([0-9]+)", re.IGNORECASE
)


def without_lookalikes(text: str, markdown: bool) -> str:
    """The span with a URI, and in Markdown a link destination, blanked to the same length."""
    spans = [(m.start(), m.end()) for m in URI_SPAN.finditer(text)]
    if markdown:
        spans += [(m.start(1), m.end(1)) for p in (LINK_TARGET, REF_DEF) for m in p.finditer(text)]
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def rule_issue_ref(unit: Unit, ctx: Context) -> list[Finding]:
    """An issue or pull request reference on a surface the ban reaches.

    Instruction text is read outside its fences, for the bare form and the forge link. Elsewhere
    a leading comment is read with and without its marker, and a docstring as source. A string
    literal is not, being fixture data as often as not. A line reports each number once.
    """
    spans: dict[int, list[str]] = {}
    links: dict[int, list[str]] = {}
    if unit.kind == "prose" and not is_instruction_text(ctx.path, ctx.root):
        return []
    for line in unit.lines:
        if unit.kind == "prose":
            spans.setdefault(line.number, []).append(without_lookalikes(line.text, True))
            links.setdefault(line.number, []).append(line.text)
        elif unit.kind == "docstring" or line.leading:
            texts = [line.text, line.raw] if line.raw else [line.text]
            spans.setdefault(line.number, []).extend(without_lookalikes(t, False) for t in texts)
    out: list[Finding] = []
    seen: set[tuple[int, str]] = set()
    for n in sorted(set(spans) | set(links)):
        found = [(ISSUE_REF, t) for t in spans.get(n, ())] + [
            (FORGE_REF, t) for t in links.get(n, ())
        ]
        for m in (m for pattern, text in found for m in pattern.finditer(text)):
            if (n, m.group(1)) not in seen:
                seen.add((n, m.group(1)))
                out.append(finding(n, "issue-ref", ref=m.group(0)))
    return out


def without_trailing_directive(ctx: Context, body: str) -> str:
    """The body up to the first directive this language's checker reads after prose on a line."""
    patterns: Iterable[str] = ctx.language.get("trailing_directives", ())
    for pattern in patterns:
        m = re.search(pattern, body)
        body = body[: m.start()].rstrip() if m else body
    return body


def is_tool_directive(body: str, config: Config) -> bool:
    """Whether a body opens on a directive's name and does not close as a sentence does."""
    return bool(config.tool_directive.match(body)) and not SENT_END.search(body)


def is_config_line(line: Line) -> bool:
    return line.leading and bool(CONFIG_LINE.match(line.text)) and not SNIPPET_END.search(line.text)


def config_run_lines(lines: list[Line]) -> set[int]:
    """The lines of each run of `CONFIG_RUN_MIN` or more adjacent leading configuration comments."""
    out: set[int] = set()
    run: list[int] = []
    for line in [*lines, None]:
        if line is None or not is_config_line(line) or (run and line.number != run[-1] + 1):
            out.update(run if len(run) >= CONFIG_RUN_MIN else ())
            run = []
        if line is not None and is_config_line(line):
            run.append(line.number)
    return out


def prose_comments(unit: Unit, ctx: Context) -> tuple[list[Line], list[Line], set[int]]:
    """The unfenced lines cut at a trailing directive, the lines as written, and the config runs."""
    kept = [line for line in unit.lines if line.number not in ctx.fenced]
    trimmed = [line._replace(text=without_trailing_directive(ctx, line.text)) for line in kept]
    return trimmed, kept, config_run_lines(trimmed)


def is_non_prose_comment(line: Line, configured: set[int], config: Config) -> bool:
    body = line.text
    return bool(
        not body
        or line.number in configured
        or config.not_prose.search(body)
        or BARE_URI.match(body.strip())
        or KEY_ONLY.match(body)
        or (SNIPPET.match(body) and not SNIPPET_END.search(body))
    )


def rule_comment_wrap(unit: Unit, ctx: Context) -> list[Finding]:
    """One sentence per comment line, read as `comment-wrap` and `comment-case`.

    A sentence wrapped into the next line and two on one line are wraps, and a lowercase opening
    continuing nothing is a case finding. An unpunctuated Markdown HTML comment is a marker.
    """
    comments, kept, configured = prose_comments(unit, ctx)
    out: list[Finding] = []
    prev_body = prev_whole = ""
    prev_no = 0
    for line, whole in zip(comments, kept, strict=True):
        if is_non_prose_comment(line, configured, ctx.config) or (
            unit.kind == "markup" and not SENT_END.search(line.text)
        ):
            prev_body = ""
            continue
        n, body = line.number, ENUM_PREFIX.sub("", line.text)
        if RUN_ON.search(strip_inline_code(body)):
            out.append(finding(n, "comment-wrap", "comment-run-on"))
        directive = is_tool_directive(body, ctx.config)
        lower = line.leading and starts_lowercase(body)
        ended = SENT_END.search(prev_body) or SENT_END.search(prev_whole)
        if lower and n == prev_no + 1 and prev_body and not ended:
            out.append(finding(prev_no, "comment-wrap"))
        elif lower and not COMMENT_LABEL.match(body) and not directive:
            out.append(finding(n, "comment-case"))
        prev_body = "" if directive else body
        prev_whole, prev_no = whole.text, n
    return out


def is_comment_prose(body: str, config: Config) -> bool:
    """Whether a body is prose, a key-value snippet included, pricing one being this rule's job."""
    return bool(
        body
        and not config.not_prose.search(body)
        and not is_tool_directive(body, config)
        and not BARE_URI.match(body)
        and not KEY_ONLY.match(body)
    )


def without_metadata_blocks(unit: Unit, ctx: Context) -> Unit:
    """The comment unit without the lines of each closed metadata block the language declares.

    A tool reads such a block rather than a person, so no comment rule reads it. A line off the
    block's form, or a gap, abandons the block, so an unclosed one is left whole.
    """
    form: list[str] | None = ctx.language.get("metadata_block")
    if unit.kind != "comment" or not form:
        return unit
    opener, body, closer = (re.compile(pattern) for pattern in form)
    out: set[int] = set()
    run: list[int] = []
    for line in unit.lines:
        adjacent = bool(run) and line.leading and line.number == run[-1] + 1
        if adjacent and closer.fullmatch(line.raw):
            out.update((*run, line.number))
            run = []
        elif adjacent and body.fullmatch(line.raw):
            run.append(line.number)
        else:
            run = [line.number] if line.leading and opener.fullmatch(line.raw) else []
    return unit._replace(lines=tuple(line for line in unit.lines if line.number not in out))


def rule_comment_added(unit: Unit, ctx: Context) -> list[Finding]:
    """Every prose comment line opening its own line, which the diff scope narrows to a change.

    A modified line counts as added, the label being the answer. A help block, a documentation
    comment, and a comment sharing its line with code, before or after it, are out of scope.
    """
    lines = {
        line.number
        for line in unit.lines
        if line.leading
        and not line.trailed
        and not line.help
        and is_comment_prose(without_trailing_directive(ctx, line.text), ctx.config)
    }
    return [finding(n, "comment-added") for n in sorted(lines)]


CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
NON_CODE = r"\\.|<[a-zA-Z][a-zA-Z0-9+.\-]{1,31}:[^<>\x00-\x20]*>"


def markdown_span(html_tag: str) -> re.Pattern[str]:
    """The span a Markdown line masks: an escape, an autolink, inline HTML, or a code span.

    markdown-it-py 4.2.0 opens its HTML tag pattern with `^` and 4.3.0 does not. So the anchor is
    dropped only where present, rather than sliced off as a fixed first character.
    """
    tag = html_tag.removeprefix("^")
    return re.compile(rf"{NON_CODE}|{tag}|{CODE_SPAN.pattern}", re.DOTALL)


MARKDOWN_SPAN = markdown_span(HTML_TAG_RE.pattern)


def blank_code_spans(text: str, fill: str = " ", number: str = "") -> str:
    """The text with each code span's content blanked, its backticks and line breaks kept.

    A span may wrap lines or open on a run of backticks, and an escaped backtick opens none.
    `fill` replaces each character of the content. An empty one drops the content, so a rule
    counting words reads the span as one. `number`, where given, replaces a whole span whose
    content, stripped and reversed, `NUMBER_ALONE_REVERSED` matches, on each line the span reaches.
    """

    def blank(m: re.Match[str]) -> str:
        if not m[1]:
            return m.group()
        inner = m.group()[len(m[1]) : -len(m[1])]
        if number and re.fullmatch(NUMBER_ALONE_REVERSED, inner.strip()[::-1]):
            return number + f"\n{number}" * inner.count("\n")
        return m[1] + re.sub(r"[^\n]", fill, inner) + m[1]

    return MARKDOWN_SPAN.sub(blank, text)


def mask_code_and_quotes(text: str, starts: list[int], lengths: list[int]) -> str:
    """The text with code spans and each line's quotations blanked, a closing terminator kept."""
    text = blank_code_spans(text, fill="`")
    out = list(text)
    for start, length in zip(starts, lengths, strict=True):
        out[start : start + length] = re.sub(
            r'"([^"]*?)([.!?]?)"',
            lambda m: '"' * (len(m.group()) - len(m.group(2))) + m.group(2),
            text[start : start + length],
        )
    return "".join(out)


def over_cap(block: list[tuple[int, str]], allowed: set[int] | None) -> list[Finding]:
    """Over-cap sentences in one block, reported on the first line, or the first changed line."""
    if not block:
        return []
    starts = []
    raw = ""
    for _, span in block:
        raw += " " if raw else ""
        starts.append(len(raw))
        raw += span
    numbers = [n for n, _ in block]
    text = mask_code_and_quotes(raw, starts, [len(span) for _, span in block])
    out: list[Finding] = []
    pos = 0
    for m in [*SENTENCE_BREAK.finditer(text), None]:
        end = m.start() if m else len(text)
        words = len(text[pos:end].split())
        rows = numbers[bisect_right(starts, pos) - 1 : bisect_right(starts, max(end - 1, pos))]
        hit = rows[0] if allowed is None else next((n for n in rows if n in allowed), 0)
        if words > SENTENCE_WORD_CAP and hit:
            out.append(finding(hit, "sentence-length", words=words, cap=SENTENCE_WORD_CAP))
        pos = m.end() if m else pos
    return out


FIELD_LINE = re.compile(r"^\s*(?::\w+[^:]*:|\w+(?:\s*\([^)]*\))?:)(?:\s|$)")


def comment_indent(line: Line) -> int:
    """The columns a comment's text sits past its marker, or 0 where no raw form was kept."""
    at = line.raw.find(line.text) if line.text else -1
    lead = line.raw[: max(at, 0)].expandtabs(4)
    return len(lead) - len(lead.rstrip(" ")) if at > 0 else 0


def comment_sentences(unit: Unit, ctx: Context) -> list[Finding]:
    """Over-cap sentences in a comment run, a command or table indented under a colon skipped."""
    comments, _kept, configured = prose_comments(unit, ctx)
    out: list[Finding] = []
    block: list[tuple[int, str]] = []
    prev_no = reference = 0
    in_code = prev_colon = False
    for line in comments:
        n, body, leading = line.number, line.text, line.leading
        indent = comment_indent(line)
        if not body and leading:
            out += over_cap(block, ctx.allowed)
            block, prev_no = [], n
            continue
        follows = leading and n == prev_no + 1
        if is_non_prose_comment(line, configured, ctx.config):
            out += over_cap(block, ctx.allowed)
            block = []
            if follows and (in_code or prev_colon) and indent >= reference + INDENT_BLOCK:
                in_code, prev_no = True, n
                continue
            in_code = False
            prev_colon = leading and body.rstrip().endswith(":")
            if prev_colon:
                prev_no, reference = n, indent
            continue
        if not follows:
            in_code = prev_colon = False
        if follows and (in_code or prev_colon) and indent >= reference + INDENT_BLOCK:
            out += over_cap(block, ctx.allowed)
            block, in_code, prev_no = [], True, n
            continue
        in_code = False
        if not follows or LIST_MARKER.match(body) or FIELD_LINE.match(body) or body[:1].isupper():
            out += over_cap(block, ctx.allowed)
            block = []
        block.append((n, strip_list_marker(body)))
        prev_no, reference = n, indent
        prev_colon = body.rstrip().endswith(":")
        if not leading or prev_colon:
            out += over_cap(block, ctx.allowed)
            block = []
    return out + over_cap(block, ctx.allowed)


DOCSTRING_OPEN = re.compile(r"^\s*[rRuU]?(?:\"\"\"|\'\'\'|\"|\')")
DOCSTRING_CLOSE = re.compile(r"(?:\"\"\"|\'\'\'|\"|\')\s*$")
DOCTEST_PROMPT = re.compile(r"^\s*>>>(?:\s|$)")
NUMPY_HEAD_WORDS = 6
NUMPY_UNDERLINE = re.compile(r"^\s*-{3,}\s*$")
GOOGLE_ENTRY = re.compile(r"^\s*\*{0,2}\w[\w.]*(?:\s*\(.*?\))?:\s+(?=\S)")


def is_numpy_head(text: str, below: int, mid_sentence: bool = False, after_blank: int = -1) -> bool:
    """Whether a line at a NumPy entry's indent heads an entry rather than being prose."""
    words = text.split()
    indent = len(text) - len(text.lstrip())
    sentence = text.rstrip().rstrip("*_`\"')]").endswith((".", "!", "?", ":"))
    lone = len(words) == 1 and not words[0].rstrip("*_`\"')]").endswith((".", "!", "?"))
    short = after_blank > indent and len(words) <= NUMPY_HEAD_WORDS
    return (
        " : " in text
        or (below > indent and not sentence)
        or (not mid_sentence and (lone or (short and not sentence)))
    )


def indent_at(texts: list[str], idx: int) -> int:
    """The indent of `texts[idx]`, or -1 where it is blank or absent."""
    return leading_indent(texts[idx]) if idx < len(texts) and texts[idx].strip() else -1


def docstring_margin(unit: Unit, texts: list[str], closer: str) -> int:
    """The column later docstring lines are measured from, as `inspect.cleandoc` measures it."""
    quote = unit.column
    later = [
        len(t) - len(t.lstrip())
        for t in texts[1:]
        if t.strip() and not (leading_indent(t) < quote and BARE_URI.match(t.strip()))
    ]
    alone = len(texts) > 1 and closer.strip() and not texts[-1].strip()
    if (
        alone
        and leading_indent(closer) >= quote
        and (texts[0].strip() or leading_indent(closer) > quote)
    ):
        later.append(len(closer) - len(closer.lstrip()))
    elif alone and texts[0].strip():
        later.append(quote)
    return min(later) if later else quote


def docstring_sentences(unit: Unit, ctx: Context) -> list[Finding]:
    """Over-cap docstring sentences, its doctests, code blocks, and section structure skipped."""
    language = ctx.language
    numpy: set[str] = {s.lower() for s in language.get("numpy_sections", ())}
    google, google_prose = (
        re.compile(r"^\s*(?:" + "|".join(map(re.escape, language.get(k, ()))) + r"):\s*$")
        for k in ("google_sections", "google_prose_sections")
    )
    texts = [line.text.expandtabs(4) for line in unit.lines]
    texts[0] = DOCSTRING_OPEN.sub("", texts[0], count=1)
    closer = texts[-1]
    texts[-1] = DOCSTRING_CLOSE.sub("", texts[-1], count=1)
    quote, base = unit.column, docstring_margin(unit, texts, closer)
    out: list[Finding] = []
    block: list[tuple[int, str]] = []
    in_doctest = in_code = prev_colon = False
    prev_blank = True
    section = ""
    section_indent = 0
    code_at = colon_ref = base
    skip = 0
    entry_indent: dict[int, int] = {}
    for idx, (n, text) in enumerate(zip((line.number for line in unit.lines), texts, strict=True)):
        if skip:
            skip -= 1
            continue
        indent = len(text) - len(text.lstrip()) if idx else min(quote, base)
        if not text.strip():
            out += over_cap(block, ctx.allowed)
            block, in_doctest, in_code, prev_blank = [], False, False, True
            colon_ref = max(colon_ref, base)
            continue
        following = texts[idx + 1] if idx + 1 < len(texts) else ""
        header = None
        if indent <= base and NUMPY_UNDERLINE.match(following) and not NUMPY_UNDERLINE.match(text):
            header, skip = ("numpy" if text.strip().lower() in numpy else ""), 1
            code_at = base + 2 * INDENT_BLOCK
        elif indent <= base and google.match(text):
            header, section_indent = "google", 0
        elif indent <= base and google_prose.match(text):
            header, section_indent = "text", 0
        if header is not None:
            out += over_cap(block, ctx.allowed)
            block, section = [], header
            in_doctest = in_code = prev_blank = prev_colon = False
            continue
        if section in ("google", "text") and indent <= base:
            section, code_at = "", base
        mid = bool(block) and entry_indent[block[-1][0]] <= base
        head = is_numpy_head(
            text,
            indent_at(texts, idx + 1),
            mid,
            indent_at(texts, idx + 2) if not following.strip() else -1,
        )
        if section == "numpy" and indent <= base and head:
            out += over_cap(block, ctx.allowed)
            block, in_doctest, in_code, prev_blank = [], False, False, False
            prev_colon = text.rstrip().endswith(":")
            continue
        if section in ("google", "text"):
            if not section_indent:
                section_indent = indent
                code_at = indent + (2 if section == "google" else 1) * INDENT_BLOCK
            lead = (
                GOOGLE_ENTRY.match(text)
                if section == "google" and indent <= section_indent
                else None
            )
            if lead:
                out += over_cap(block, ctx.allowed)
                block, text, indent, in_code = [], text[lead.end() :], section_indent, False
        threshold = code_at if section else base + INDENT_BLOCK
        colon_at = (section_indent if section in ("google", "text") else colon_ref) + INDENT_BLOCK
        if DOCTEST_PROMPT.match(text):
            out += over_cap(block, ctx.allowed)
            block, in_doctest = [], True
        elif in_doctest or (in_code and indent >= threshold):
            pass
        elif (prev_blank and indent >= threshold) or (prev_colon and indent >= colon_at):
            out += over_cap(block, ctx.allowed)
            block, in_code = [], True
        else:
            in_code = False
            if LIST_MARKER.match(text) or FIELD_LINE.match(text):
                out += over_cap(block, ctx.allowed)
                block = []
            block.append((n, strip_list_marker(text.strip())))
            entry_indent[n] = indent
            if text.rstrip().endswith(":"):
                out += over_cap(block, ctx.allowed)
                block = []
        prev_blank = False
        prev_colon = text.rstrip().endswith(":")
        colon_ref = quote if idx == 0 else base
    return out + over_cap(block, ctx.allowed)


def rule_sentence_length(unit: Unit, ctx: Context) -> list[Finding]:
    """A sentence over the word cap, in a Markdown block, a comment run, or a docstring."""
    if unit.kind == "paragraph":
        return over_cap(
            [(line.number, strip_list_marker(line.text)) for line in unit.lines], ctx.allowed
        )
    if unit.kind == "docstring":
        return docstring_sentences(unit, ctx)
    return comment_sentences(unit, ctx)


Rule = Callable[[Unit, Context], list[Finding]]

# Each rule and the unit kinds it reads, rules sharing a function sharing one pass over a unit.
# The rules from `home-path` on read line by line, so their findings are reported in line order.
RULE_TABLE: dict[str, tuple[Rule, frozenset[str]]] = {
    "comment-wrap": (rule_comment_wrap, frozenset({"comment", "markup"})),
    "comment-case": (rule_comment_wrap, frozenset({"comment", "markup"})),
    "comment-added": (rule_comment_added, frozenset({"comment"})),
    "issue-ref": (rule_issue_ref, frozenset({"prose", "comment", "doc", "docstring"})),
    "sentence-length": (rule_sentence_length, frozenset({"paragraph", "comment", "docstring"})),
    "home-path": (rule_home_path, frozenset({"source"})),
    "charset": (rule_charset, frozenset({"spanless", "code"})),
    "charset-unknown": (rule_charset, frozenset({"spanless", "code"})),
    "dead-path": (rule_dead_path, frozenset({"masked"})),
    "toc": (rule_toc, frozenset({"source"})),
    "paste-safe": (rule_paste_safe, frozenset({"command"})),
    "semicolon": (rule_semicolon, frozenset({"codeless"})),
    "dash": (rule_dash, frozenset({"codeless"})),
    "dupword": (rule_dupword, frozenset({"codeless", "comment"})),
    "spelling": (rule_spelling, frozenset({"codeless", "comment"})),
    "sentence-split": (rule_sentence_split, frozenset({"codeless"})),
}
LINE_ORDERED = frozenset(list(RULE_TABLE)[list(RULE_TABLE).index("home-path") :])
# A rule judging a whole file, so a diff that touches the file reports every finding in it.
FILE_SCOPED = frozenset({"toc"})
MARKDOWN_LINES = frozenset({"prose", "spanless", "codeless", "masked", "command"})


def check_file(
    path: Path,
    rules: set[str],
    root: Path | None = None,
    allowed: set[int] | None = None,
    plain: list[Path] | None = None,
    undecoded: list[Path] | None = None,
    at: tuple[Path, str] | None = None,
) -> list[Finding]:
    """Every finding the rules in `rules` make on `path`, or judged at `at`, a path and a first line.

    `plain` collects a file with no lexer and `undecoded` one that is not UTF-8, since each is
    otherwise counted as read with nothing found. A byte order mark is judged on its own.
    """
    try:
        decoded = path.read_bytes().decode("utf-8")
    except (UnicodeDecodeError, OSError):
        if undecoded is not None:
            undecoded.append(path)
        return []
    text = decoded.removeprefix(BOM)
    out = [f for f in charset_findings(1, BOM) if f[1] in rules] if text != decoded else []
    lex = any(RULE_TABLE[r][1] - MARKDOWN_LINES - {"source", "code"} for r in rules)
    judged, first = at or (path, text.split("\n", 1)[0].rstrip("\r"))
    units, fenced, read_plain = extract(judged, text, lex, first)
    if read_plain and plain is not None:
        plain.append(path)
    lexer = lexer_name(judged, first)
    config = config_for(str(root) if root else None)
    ctx = Context(judged, root, fenced, language_of(lexer) or {}, config, allowed)
    units = [without_metadata_blocks(unit, ctx) for unit in units]
    if judged.suffix.lower() == ".md" and rules - {"toc"}:
        units = without_lines(units, generated_toc_lines(text, root))
    passes: dict[Rule, set[str]] = {}
    for name in RULE_TABLE:
        if name in rules:
            passes.setdefault(RULE_TABLE[name][0], set()).add(name)
    ordered: list[Finding] = []
    for func, names in passes.items():
        kinds = RULE_TABLE[next(iter(names))][1]
        hits = [f for u in units if u.kind in kinds for f in func(u, ctx) if f[1] in names]
        (ordered if names & LINE_ORDERED else out).extend(hits)
    return out + sorted(ordered, key=lambda f: f[0])


# The ASCII whitespace `declared_excludes` trims, and the set the empty-exclusion refusal judges by.
# So no line kept from the file is one the refusal would reject on the command line.
ASCII_BLANK = " \t\n\r\v\f"


def refuse(message: str, **fields: Any) -> int:
    """Print why the run cannot give an honest verdict, and the exit code that says so."""
    print(printable("error: " + say(message, **fields)), file=sys.stderr)
    return 2


def note(message: str, **fields: Any) -> None:
    print(printable("note: " + say(message, **fields)), file=sys.stderr)


def stand_downs(rules: set[str], a: argparse.Namespace, scan_root: Path, in_git: bool) -> None:
    """Drop a rule this run cannot honestly run, announced, since a quiet stand-down reads as a pass."""
    by_env = os.environ.get(COMMENT_ENV_NAME, "").strip().lower() not in COMMENT_ENV_OFF
    if "comment-added" in rules and (a.allow_comments or by_env or a.diff is None):
        rules.discard("comment-added")
        named = COMMENT_ENV_NAME if by_env and not a.allow_comments else "--allow-comments"
        note("note-allowed" if a.allow_comments or by_env else "note-no-diff", named=named)
    if "dead-path" in rules and in_git and shallow_checkout(scan_root):
        rules.discard("dead-path")
        note("note-shallow")


HUB_CANONICAL: dict[str, dict[str, str]] = BASE["hub_canonical"]


def hub_identical(key: str, path: Path) -> str | None:
    """The hub canonical that `path`, at repository key `key`, holds byte for byte, else None.

    A carried copy of hub text adds whatever comments the hub added, and the hub's own gate reads
    those at the canonical's path. The data file pins each canonical by digest rather than by path.
    That is because a hook fetches the data file beside the gate and never the canonical.
    """
    entry = HUB_CANONICAL.get(key)
    if entry is None:
        return None
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    return entry["canonical"] if digest == entry["sha256"] else None


HUB_MAIN_URL = "https://raw.githubusercontent.com/ptr727/ProjectTemplate/main/"
HUB_READ_TIMEOUT = 10
HUB_SAME_PATH: frozenset[str] = frozenset(BASE["hub_same_path"])


def hub_main_identical(key: str, path: Path) -> bool:
    """Whether `path`, at repository key `key`, holds the hub `main` copy of that key byte for byte.

    The copy is read live rather than pinned. In the hub the file is its own canonical, so a pin
    would match the hub's own edit. Such an edit differs from `main`, so it stays gated. Only a path
    the hub itself carries is requested. So a private repository's own file name is never sent. A
    read that fails skips nothing and is named on stderr.
    """
    if key not in HUB_SAME_PATH:
        return False
    url = HUB_MAIN_URL + key
    try:
        with urllib.request.urlopen(url, timeout=HUB_READ_TIMEOUT) as response:
            body: bytes = response.read()
            return body == path.read_bytes()
    except (OSError, ValueError, http.client.HTTPException) as exc:
        note("note-hub-unread", path=key, url=url, why=exc)
        return False


EXCLUDES_FILE = ".github/prose-gate-excludes"


def declared_excludes(scan_root: Path) -> list[str] | None:
    """The exclusions the scanned repository declares, or None where it declares none.

    Read here rather than by each caller, so a hook, a task, and CI exclude the same paths.
    Each line is trimmed, and a blank or `#` line is skipped, since an empty value matches every key.
    Lines split on a newline alone, so a carriage return inside a line stays part of it.
    """
    path = scan_root / EXCLUDES_FILE
    if not path.is_file():
        return None
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    lines = (line.strip(ASCII_BLANK) for line in text.split("\n"))
    return [line for line in lines if line and not line.startswith("#")]


def argument_parser(data: dict[str, Any]) -> argparse.ArgumentParser:
    """The command line the data file declares, which `scripts/prose_lint.py` builds the same way."""
    ap = argparse.ArgumentParser(prog="prose_lint.py")
    for flag, spec in data["cli"].items():
        choices = {"choices": sorted(data["rules"])} if spec.get("choices") == "rules" else {}
        ap.add_argument(flag, **{**spec, **choices})
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A path holding a byte that is not UTF-8 prints escaped rather than ending the run.
        if callable(reconfigure := getattr(stream, "reconfigure", None)):
            reconfigure(errors="backslashreplace")
    a = argument_parser(BASE).parse_args(argv)
    if a.diff is not None and a.diff_commit:
        return refuse("error-diff-twice")
    rules: set[str] = set(a.checks or DEFAULT_RULES)
    scan_paths: list[str] = a.paths or ["."]
    # An empty exclusion matches every key and empties the scan while the run exits 0.
    if any(not x.strip(ASCII_BLANK) for x in a.exclude):
        return refuse("error-empty-exclude")
    # Anything that is not a file or a directory, a FIFO or a socket included, is refused.
    if unusable := [p for p in scan_paths if not (Path(p).is_file() or Path(p).is_dir())]:
        return refuse("error-not-a-path", paths=quoted(unusable))
    starts = {lookup_start(Path(p)) for p in scan_paths}
    git_roots = {found for found in map(repo_root, starts) if found}
    if len(git_roots) > 1:
        return refuse("error-many-repositories", roots=quoted(git_roots))
    first, in_git = Path(scan_paths[0]), bool(git_roots)
    scan_root = Path(git_roots.pop()) if git_roots else lookup_start(first)
    try:
        config_for(str(scan_root))
    except OverrideError as exc:
        return refuse("error-override", path=scan_root / OVERRIDE_NAME, why=exc)
    if a.diff_commit:
        a.diff = commit_base(scan_root)
    if "toc" in rules and not TOC_MODULE.is_file():
        return refuse("error-toc-missing", path=TOC_MODULE)
    stand_downs(rules, a, scan_root, in_git)
    if (declared := declared_excludes(scan_root)) is not None:
        a.exclude = [*a.exclude, *declared]
        note("note-excludes", count=len(declared), path=EXCLUDES_FILE, paths=" ".join(declared))

    files = discover(scan_paths, tuple(a.exclude), scan_root, a.skip_generated)
    keys = {f: repo_key(f, scan_root) for f in files}
    if a.list_files:
        for f in files:
            print(printable(keys[f]))
        return 0
    discovered = len(files)
    # Presence rather than truthiness, since an empty value is a base that failed to compute.
    moves: dict[str, tuple[str, str]] = {}
    # Each moved path's sources, two where both of a merge's parents record a move to it.
    sources: dict[str, list[tuple[str, str]]] = {}
    scope = (
        changed_lines(a.diff, scan_root, tuple(a.exclude), scan_paths, moves)
        if a.diff is not None
        else None
    )
    if a.diff is not None and scope is None:
        return refuse("error-no-diff", base=a.diff)
    if scope is not None and a.diff_commit and a.diff == "MERGE_HEAD":
        # A merge commit adds only what differs from both parents, so the branch's own lines stay out.
        # A move counts only where the other parent lacks the new path too, since one side may have made it.
        our_moves: dict[str, tuple[str, str]] = {}
        ours = changed_lines("HEAD", scan_root, tuple(a.exclude), scan_paths, our_moves)
        if ours is None:
            return refuse("error-no-diff", base="HEAD")
        scope = {k: v & ours[k] for k, v in scope.items() if k in ours}
        held = git_env()

        def lacks(ref: str, key: str) -> bool:
            return (
                git_text("-C", str(scan_root), "cat-file", "-e", f"{ref}:{key}", env=held) is None
            )

        # Only a path left in scope is probed, since a merge brings in moves that stay out of it.
        for recorded, other in ((moves, "HEAD"), (our_moves, "MERGE_HEAD")):
            for k, m in recorded.items():
                if k in scope and lacks(other, k):
                    sources.setdefault(k, []).append(m)
        moves = {}
        a.diff = "MERGE_HEAD and HEAD"
    for k, m in moves.items():
        sources.setdefault(k, []).append(m)
    if scope is not None:
        matched = [f for f in files if keys[f] in scope]
        # A non-empty diff whose readable files the scan matched none of failed to scope.
        unread = (
            [] if matched else unread_diff_files(scope, scan_paths, tuple(a.exclude), scan_root)
        )
        if unread:
            fields = {"base": a.diff, "count": len(unread), "paths": quoted(unread, 5)}
            return refuse("error-unread-diff", **fields)
        files = matched

    total = 0
    bykind: dict[str, int] = {}
    byfile: dict[str, int] = {}
    plain: list[Path] = []
    undecoded: list[Path] = []
    for f in files:
        allowed = scope.get(keys[f]) if scope is not None else None
        checked = rules
        if "comment-added" in rules and (canonical := hub_identical(keys[f], f)):
            checked = rules - {"comment-added"}
            note("note-hub-identical", path=keys[f], canonical=canonical)
        findings = check_file(f, checked, scan_root, allowed, plain, undecoded)
        # A moved file reports what its new path finds beyond what each old one did, not the backlog.
        added = Counter(findings) if keys[f] in sources else Counter()
        for source, opener in sources.get(keys[f], []):
            added -= Counter(
                check_file(f, checked, scan_root, allowed, at=(scan_root / source, opener))
            )
        kept: list[Finding] = []
        for found in findings:
            if allowed is not None and found[0] not in allowed and found[1] not in FILE_SCOPED:
                if not added[found]:
                    continue
                added[found] -= 1
            kept.append(found)
        if any(kind == "comment-added" for _, kind, _ in kept) and hub_main_identical(keys[f], f):
            kept = [found for found in kept if found[1] != "comment-added"]
            note("note-hub-identical", path=keys[f], canonical=f"main copy of {keys[f]}")
        for ln, kind, msg in kept:
            total += 1
            bykind[kind] = bykind.get(kind, 0) + 1
            byfile[keys[f]] = byfile.get(keys[f], 0) + 1
            if not a.summary:
                print(printable(f"{keys[f]}:{ln}: {kind}: {msg}"))
    inscope = sum(len(scope[keys[f]]) for f in files) if scope is not None else None
    provenance = gate_provenance(a.provenance)
    named = [[keys[f] for f in group] for group in (plain, undecoded)]
    note_line = scope_note(len(files), discovered, inscope, a.diff, provenance, *named)
    print(printable(note_line), file=sys.stderr)
    if a.summary or total:
        print(f"\n{total} violation(s) across {len(byfile)} file(s)", file=sys.stderr)
        for k, v in sorted(bykind.items(), key=lambda kv: -kv[1]):
            print(f"  {k:16} {v}", file=sys.stderr)
        for k, v in sorted(byfile.items(), key=lambda kv: -kv[1])[:15] if a.summary else ():
            print(printable(f"  {v:5}  {k}"), file=sys.stderr)
    return 1 if total else 0


held: list[bool] = []
# The first signal the handler took, where one interrupted the run.
received: list[int] = []


def on_signal(signum: int, frame: FrameType | None) -> None:
    """Record the signal and raise KeyboardInterrupt, so both signals unwind one path.

    A later signal is passed over, since it would cut the unwinding short.
    A later signal's handler can start inside this one, so a call from this frame returns too.
    While `held` is set the signal is only recorded, and `run_child` raises it once the child is bound.
    """
    if received or (frame is not None and frame.f_code is on_signal.__code__):
        return
    received.append(signum)
    if not held:
        raise KeyboardInterrupt


def run(argv: list[str] | None = None) -> int | signal.Signals:
    """Run main, returning its status, or the signal that interrupted it once its cleanup ran.

    Each interrupt write can reach a pipe whose reader the same signal ended.
    So each has a suppression of its own, and one failing skips no other.
    """
    signal.signal(signal.SIGTERM, on_signal)
    # A SIGINT inherited as ignored, as a background child's is, stays ignored.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    try:
        return main(argv)
    except KeyboardInterrupt:
        signum = signal.Signals(received[-1] if received else signal.SIGINT)
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        with contextlib.suppress(OSError):
            print(f"prose_lint.py: interrupted by {signum.name}.", file=sys.stderr)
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
