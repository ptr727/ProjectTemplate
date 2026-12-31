#!/usr/bin/env python3
"""PreToolUse guard: deny the plain shapes of the write, checkout, and wait incidents.

Registered as a Claude Code PreToolUse hook on the Bash tool. It reads the tool-input JSON on
stdin and classifies the command.
It prints a deny decision with a reason when the command matches a requirement in host-setup/agent-safety/README.md. Everything else passes through.

It bounds a good-faith agent's mistake rather than an adversary, and it is not a sandbox. One
simple lexer reads the command, and a requirement denies only the shape it names where that shape
appears plainly. A shape the lexer does not read is allowed, except where a requirement says it
fails closed. A git or gh brace expansion too large to read is denied as well. The README
"Requirements" section is the spec this implements, and its "Why This Exists" section states the
threat model.

The denied shapes, numbered as the README numbers them:

  1. a GitHub write (a mutating gh call or a git push) whose output is discarded or forced to success:
     >/dev/null, 2>/dev/null, &>/dev/null, || true, || :, || echo
  2. a GraphQL mutation carrying a literal node id rather than a captured variable
  3. a gh write naming a target under another owner than the checkout origin's, unless the
     maintainer granted it in GH_WRITE_GUARD_ALLOW
  4. a git operation that lands only by bypassing a branch rule:
     - gh pr merge --admin
     - a commit or push skipping hooks
     - a push the branch's live rules forbid
  5. a hand-rolled review-thread reply or resolve, where scripts/pr_review.py reply --resolve is
     the one-call path
  6. a mutating git operation run directly in a primary checkout rather than a linked worktree,
     unless GH_WRITE_GUARD_ALLOW_PRIMARY_CHECKOUT grants it.
     The repository's agent policy on main can exempt an in-place commit on a branch it lists.
  7. a while, until, or arithmetic for loop that sleeps with no bound
  11. a git add, stage, or commit -a that sweeps files in a checkout with an origin

Run `gh-write-guard.py --selftest` to check the decision matrix without Claude Code.
"""

import contextlib
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import quote

_GH_WRITE_SUBS: dict[str, tuple[str, ...]] = {
    "pr": (
        *("create", "comment", "close", "merge", "edit"),
        *("review", "reopen", "ready", "lock", "unlock"),
        *("revert", "update-branch"),
    ),
    "issue": (
        *("create", "comment", "close", "edit", "reopen", "delete"),
        *("lock", "unlock", "pin", "unpin", "transfer", "develop"),
    ),
    "release": ("create", "edit", "delete", "upload", "delete-asset"),
    "repo": ("create", "delete", "edit", "rename", "archive", "unarchive", "sync", "fork"),
    **{g: ("create", "delete", "edit", "set") for g in ("secret", "variable", "ruleset")},
    "label": ("create", "delete", "edit", "set", "clone"),
    "gist": ("create", "edit", "delete"),
    "workflow": ("run", "enable", "disable"),
    "run": ("rerun", "cancel", "delete"),
    "cache": ("delete",),
    "project": (
        *("close", "copy", "create", "delete", "edit", "link", "unlink", "mark-template"),
        *("field-create", "field-delete", "item-add", "item-archive", "item-create"),
        *("item-delete", "item-edit"),
    ),
}
_GH_WRITE_SUBSUBS: dict[tuple[str, str], tuple[str, ...]] = {
    ("repo", "deploy-key"): ("add", "delete"),
    ("repo", "autolink"): ("create", "delete"),
}
_GH_REPO_POSITIONAL = frozenset({"edit", "delete", "rename", "archive", "unarchive", "sync"})
# A long flag takes the next word as its value unless it is one of these.
# A value-taking flag gh adds later is then still read.
_GH_BOOL_FLAGS = frozenset(
    {
        *("--admin", "--auto", "--squash", "--merge", "--rebase", "--delete-branch", "--draft"),
        *("--fill", "--fill-first", "--fill-verbose", "--web", "--yes", "--approve", "--comment"),
        *("--request-changes", "--paginate", "--slurp", "--include", "--silent", "--verbose"),
        *("--edit-last", "--private", "--public", "--internal", "--clone", "--confirm", "--force"),
        *("--dry-run", "--latest", "--prerelease", "--generate-notes", "--disable-auto"),
    }
)
# A short flag means different things in different subcommands, so only these take a value.
_GH_SHORT_VALUES = frozenset(
    {"-R", "-t", "-b", "-F", "-l", "-L", "-B", "-H", "-S", "-q", "-o", "-e"}
)
_GH_API_SHORT_VALUES = frozenset({"-R", "-f", "-F", "-H", "-X", "-q", "-t", "-p"})
_GH_REPO_SHORT_VALUES = _GH_SHORT_VALUES | {"-d", "-h", "-s"}
_GH_FIELD_FLAGS = frozenset({"-f", "-F", "--field", "--raw-field"})

_PROTECTED_DEFAULT = ("main", "master", "develop")

_ALWAYS_DENY_SUBS = frozenset(
    {"reset", "rebase", "cherry-pick", "revert", "restore", "add", "commit", "rm", "mv", "apply"}
    | {"am", "push"}
)
_VERDICT_SUBS = (
    _ALWAYS_DENY_SUBS | {"checkout", "switch", "merge", "pull", "stash", "clean"} | {"worktree"}
)
# The checkout and switch flags that create, reset, or force, where git's own overwrite check does not apply.
_CHECKOUT_FORCE_FLAGS = frozenset(
    {"-b", "-B", "-c", "-C", "--force", "-f", "--discard-changes", "--orphan", "--create"}
    | {"--force-create"}
)

_ALLOW_ENV = "GH_WRITE_GUARD_ALLOW"
_ALLOW_PRIMARY_ENV = "GH_WRITE_GUARD_ALLOW_PRIMARY_CHECKOUT"
_FALSY_ENV_VALUES = frozenset({"", "0", "false", "no", "off"})
_POLICY_BLOB = "origin/main:.github/agent-policy.json"
_IN_PLACE_SUBS = frozenset({"add", "commit", "rm", "mv", "push"})
_COMMIT_VALUES = frozenset(
    {"--message", "--file", "--reuse-message", "--reedit-message", "--template", "--author"}
    | {"--date", "--cleanup", "--trailer", "--fixup", "--squash"}
)
_OPTION_VALUES = {
    "commit": ("mFcCt", "uS", _COMMIT_VALUES),
    "push": ("o", "", frozenset({"--repo", "--receive-pack", "--exec", "--push-option"})),
    "clean": ("e", "", frozenset({"--exclude"})),
    "branch": ("u", "t", frozenset({"--set-upstream-to", "--points-at", "--sort", "--format"})),
    "rebase": ("xsXC", "S", frozenset({"--onto", "--exec", "--strategy", "--strategy-option"})),
    "symbolic-ref": ("m", "", frozenset()),
    "add": ("", "", frozenset({"--chmod", "--pathspec-from-file"})),
}
_COMMIT_SWEEPS = frozenset({"--all", "--amend", "--patch", "--interactive", "--include", "--only"})
_IN_PLACE_PUSH_FLAGS = frozenset({"-q", "--quiet", "-v", "--verbose", "-u", "--set-upstream"})

_NODE_ID_LITERAL = re.compile(r"^(?:[A-Z]{1,5}_[A-Za-z0-9_\-]{12,}|MD[A-Za-z0-9]{12,})$")
_NODE_ID_IN_QUERY = re.compile(r'"([A-Z]{1,5}_[A-Za-z0-9_\-]{12,}|MD[A-Za-z0-9]{12,})"')
_MUTATION = re.compile(r"\bmutation\b")
_RESOLVE_THREAD = re.compile(r"\bresolveReviewThread\b")
_REPLY_ENDPOINT = re.compile(r"\bpulls/\d+/comments/\d+/replies\b")
_REPOS_PATH = re.compile(r"^/?repos/([^/\s]+)/([^/\s?]+)")
_GH_URL = re.compile(r"^https?://github\.com/([^/\s]+)/([^/\s]+)/(?:pull|issues)/\d+")
_URL_OWNER_REPO = re.compile(r"[:/]([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?/?$")

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_LEADERS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time"}
    | {"esac"}
)
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_REDIR_OP = re.compile(r"<<<|>>|>&|<&|>\||<>|>|<")
_SEPARATORS = ("&&", "||", ";;", "|&", ";", "&", "|")
# Each launcher that `_launch` reads past, and those of its options that take the next word.
_LAUNCHER_VALUES = {
    **dict.fromkeys(("nohup", "command", "exec", "nice"), frozenset({"-n"})),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "xargs": frozenset({"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a"}),
}
_ENV_LONG = {
    "argv0": "a",
    "block-signal": "",
    "chdir": "C",
    "debug": "v",
    "default-signal": "",
    "ignore-environment": "i",
    "ignore-signal": "",
    "list-signal-handling": "",
    "null": "0",
    "split-string": "S",
    "unset": "u",
}
_ENV_VALUE_LETTERS, _ENV_FLAG_LETTERS = frozenset("aCPSu"), frozenset("0iv")
_DECLARERS = frozenset({"export", "declare", "typeset", "readonly", "local"})
_HOME_PREFIX = re.compile(r"^(?:~|\$HOME|\$\{HOME\})(?=/|\\|$)")

_MSYS_DRIVE_PATHS = os.name == "nt"
_MSYS_DRIVE_RE = re.compile(r"^/([A-Za-z])(?=/|$)")

_UNRESOLVED = object()

_BRACE_MAP = {ord("{"): "\x00", ord(","): "\x01", ord("}"): "\x02"}
_BRACE_BACK = {ord(v): chr(k) for k, v in _BRACE_MAP.items()}
_BRACE_CAP, _BRACE_RAW, _BRACE_INT = 64, 1024, r"[+-]?\d+"


def _sequence(body: str) -> list[str] | None:
    """The words a `{x..y}` or `{x..y..step}` body expands to, one past the cap at most, or None."""
    if m := re.fullmatch(rf"({_BRACE_INT})\.\.({_BRACE_INT})(?:\.\.({_BRACE_INT}))?", body):
        lo, hi, step = int(m[1]), int(m[2]), abs(int(m[3] or 1)) or 1
        sign = 1 if hi >= lo else -1
        count = min(abs(hi - lo) // step + 1, _BRACE_CAP + 1)
        width = max(len(m[1]), len(m[2])) * bool(re.search(r"(^| )-?0\d", f"{m[1]} {m[2]}"))
        return [f"{lo + sign * step * i:0{width}d}" for i in range(count)]
    if (m := re.fullmatch(rf"([A-Za-z])\.\.([A-Za-z])(?:\.\.({_BRACE_INT}))?", body)) is not None:
        lo, hi, step = ord(m[1]), ord(m[2]), abs(int(m[3] or 1)) or 1
        count = min(abs(hi - lo) // step + 1, _BRACE_CAP + 1)
        return [chr(lo + (1 if hi >= lo else -1) * step * i) for i in range(count)]
    return None


def _braces(w: str) -> list[str] | None:
    """Expand the unquoted brace groups of `w` as bash does, or None past the cap of distinct words or the raw bound."""
    for s, c in enumerate(w):
        if c != "\x00":
            continue
        depth, last, parts = 0, s + 1, []
        for k in range(s, len(w)):
            depth += (w[k] == "\x00") - (w[k] == "\x02")
            if w[k] == "\x01" and depth == 1:
                parts.append(w[last:k])
                last = k + 1
            if depth == 0:
                parts.append(w[last:k])
                break
        else:
            continue
        found = _sequence(parts[0]) if len(parts) == 1 else parts
        if found is None:
            continue
        out: list[str] = []
        for p in found:
            if (sub := _braces(w[:s] + p + w[k + 1 :])) is None:
                return None
            out += sub
            if len(set(out)) > _BRACE_CAP or len(out) > _BRACE_RAW:
                return None
        return out
    return [w]


@dataclass
class _Seg:
    """One command between separators, as its words, its redirections, and the separator after it."""

    words: list[str]
    redirs: list[tuple[str, str]]
    op: str
    big: bool = False


class _Kept(str):
    """Text whose every `$` the shell keeps. Text built from it is a plain `str`, so a second reading loses the mark."""


def _tokenize(text: str, i: int = 0, nested: bool = False) -> tuple[list[_Seg], int]:
    """Split shell text into segments, honoring quotes, backslash escapes, and heredocs.

    A `$(...)`, backtick, or `${...}` span stays inside its word, unread. A heredoc body is data
    and is dropped. In `nested` mode the scan ends after the `)` that closes a `$(` span, and the
    index after it is returned with the segments.
    """
    segs: list[_Seg] = []
    words: list[str] = []
    redirs: list[tuple[str, str]] = []
    # The pieces of the word being read, empty between words.
    cur: list[str] = []
    redir: str | None = None
    pending: list[tuple[str, bool]] = []
    depth = 0
    big = False
    n = len(text)

    def end_word() -> None:
        nonlocal redir, big
        if not cur:
            return
        word = "".join(cur)
        bare = "".join(p for p in cur if not isinstance(p, _Kept))
        kept = "$" in word and not re.search("[$`(]", bare)
        cur.clear()
        if redir is not None:
            redirs.append((redir, word.translate(_BRACE_BACK)))
            redir = None
        elif "\x00" in word and not (_ASSIGN.match(word) and all(map(_ASSIGN.match, words))):
            got = _braces(word)
            big = big or got is None
            words.extend(w.translate(_BRACE_BACK) for w in got or [word] if w)
        else:
            word = word.translate(_BRACE_BACK)
            words.append(_Kept(word) if kept else word)

    def end_seg(op: str) -> None:
        nonlocal words, redirs, big
        end_word()
        if words or redirs or op in ("(", ")"):
            segs.append(_Seg(words, redirs, op, big))
        words, redirs, big = [], [], False

    while i < n:
        c = text[i]
        if text.startswith("\\\n", i):
            i += 2
        elif c == "\\":
            cur.append(_Kept(text[i + 1 : i + 2]))
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            cur.append(_Kept(text[i + 1 : j]))
            i = j + 1
        elif c == '"':
            i = _double_quoted(text, i + 1, cur)
        elif c == "`" or text.startswith(("$(", "${"), i):
            j = _span_end(text, i)
            cur.append(text[i:j])
            i = j
        elif c == "#" and not cur:
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c in " \t":
            end_word()
            i += 1
        elif c == "\n":
            end_seg("\n")
            i = _skip_heredocs(text, i + 1, pending)
            pending.clear()
        elif c in "<>":
            fd = "".join(cur) if "".join(cur).isdigit() else ""
            if fd:
                cur.clear()
            end_word()
            if text.startswith("<<", i) and not text.startswith("<<<", i):
                i = _heredoc_opener(text, i + 2, pending)
                continue
            m = _REDIR_OP.match(text, i)
            assert m is not None
            redir = fd + m.group()
            i = m.end()
        elif c == "(":
            if (
                (redir is not None and not cur)
                # An array, an extglob group, or a process substitution.
                or "".join(cur)[-1:] in tuple("=@?*+!<>")
                or (not cur and text.startswith("((", i))
            ):
                j = _paren_end(text, i)
                cur.append(text[i:j])
                i = j
            else:
                end_seg("(")
                depth += 1
                i += 1
        elif c == ")":
            if nested and depth == 0:
                end_seg("")
                return segs, i + 1
            end_seg(")")
            depth = max(depth - 1, 0)
            i += 1
        elif text.startswith("&>", i):
            end_word()
            redir = "&>>" if text.startswith("&>>", i) else "&>"
            i += len(redir)
        elif c in ";&|":
            op = next(o for o in _SEPARATORS if text.startswith(o, i))
            end_seg(op)
            i += len(op)
        else:
            cur.append(c.translate(_BRACE_MAP))
            i += 1
    end_seg("")
    return segs, n


def _double_quoted(text: str, i: int, cur: list[str]) -> int:
    """Append a double-quoted span's text to `cur`, returning the index after its closing quote."""
    n = len(text)
    cur.append("")
    while i < n and text[i] != '"':
        if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
            cur.append(_Kept(text[i + 1].strip("\n")))
            i += 2
        elif text[i] == "`" or text.startswith(("$(", "${"), i):
            j = _span_end(text, i)
            cur.append(text[i:j])
            i = j
        else:
            cur.append(text[i] if text[i] == "$" else _Kept(text[i]))
            i += 1
    return i + 1


def _span_end(text: str, i: int) -> int:
    """The index after the backtick, `$(...)`, or `${...}` span starting at `i`."""
    if text[i] == "`":
        j = i + 1
        while j < len(text) and text[j] != "`":
            j += 2 if text[j] == "\\" else 1
        return min(j + 1, len(text))
    if text.startswith("$(", i):
        return _paren_end(text, i + 1)
    j = text.find("}", i)
    return len(text) if j < 0 else j + 1


def _paren_end(text: str, i: int) -> int:
    """The index after the `)` matching the `(` at `i`."""
    return _tokenize(text, i + 1, nested=True)[1]


def _heredoc_opener(text: str, j: int, pending: list[tuple[str, bool]]) -> int:
    """Record the heredoc whose delimiter word starts at `j`, returning the index after it."""
    dash = text.startswith("-", j)
    j += dash
    while j < len(text) and text[j] in " \t":
        j += 1
    delim: list[str] = []
    while j < len(text) and text[j] not in " \t\n;&|<>()":
        if text[j] in "'\"":
            k = text.find(text[j], j + 1)
            k = len(text) if k < 0 else k
            delim.append(text[j + 1 : k])
            j = k + 1
        elif text[j] == "\\":
            delim.append(text[j + 1 : j + 2])
            j += 2
        else:
            delim.append(text[j])
            j += 1
    if delim:
        pending.append(("".join(delim), dash))
    return j


def _skip_heredocs(text: str, i: int, pending: list[tuple[str, bool]]) -> int:
    """The index past the bodies of the heredocs opened on the line that just ended."""
    for delim, dash in pending:
        while i < len(text):
            j = text.find("\n", i)
            line = text[i : len(text) if j < 0 else j]
            i = len(text) if j < 0 else j + 1
            if (line.lstrip("\t") if dash else line) == delim:
                break
    return i


def _parse(words: list[str]) -> tuple[dict[str, str], list[str]]:
    """A segment's leading assignments and its command words, past any reserved word before them."""
    i = 0
    while i < len(words) and words[i] in _LEADERS:
        i += 1
    assigns: dict[str, str] = {}
    while i < len(words) and (m := _ASSIGN.match(words[i])):
        assigns[m[1]] = m[2]
        i += 1
    return assigns, words[i:]


def _base(word: str) -> str:
    """A command word's program name, without its directory or a `.exe` suffix."""
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


@dataclass
class _Launch:
    """A command's words past its launchers, and how an `env` among them changes what it runs in.

    `env` holds the assignments, `unset` each name an `env -u` removes from the environment the
    command inherits, and `cleared` whether an `env -i` empties it. `chdirs` holds each directory an
    `env -C` moves the command to, in turn. `undetermined` means an `env` option the guard does not
    recognize, such as an abbreviation of `--chdir`, may have moved it anywhere. `choices` counts
    the yes-or-no questions such options pose, whether each takes a value and whether it splits it.
    """

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    unset: set[str] = field(default_factory=set)
    cleared: bool = False
    chdirs: list[str] = field(default_factory=list)
    timed: bool = False
    undetermined: bool = False
    choices: int = 0


def _env_option(
    word: str, nxt: str | None, take: Callable[[], bool] = lambda: False
) -> tuple[list[tuple[str, str]], int] | None:
    """The `env` options a word sets, as (letter, value) pairs, and the words they use, or None for an operand.

    A short cluster such as `-iC dir` reads the way `env` reads it. An option the guard does not
    recognize reads as `?`, and takes a value only where `take()`, asked once for each, says so.
    """
    if word == "-":
        return [("i", "")], 1
    if word == "--":
        return [], 1
    if word.startswith("--"):
        name, eq, value = word[2:].partition("=")
        letter = _ENV_LONG.get(name, "?")
        if not eq and (letter in _ENV_VALUE_LETTERS or (letter == "?" and take())):
            return [(letter, nxt or "")], 2
        return [(letter, value)], 1
    if not word.startswith("-"):
        return None
    opts: list[tuple[str, str]] = []
    for j, ch in enumerate(word[1:], 2):
        letter = ch if ch in _ENV_VALUE_LETTERS or ch in _ENV_FLAG_LETTERS else "?"
        if letter in _ENV_VALUE_LETTERS or (letter == "?" and take()):
            return opts + [(letter, word[j:] or nxt or "")], 1 if word[j:] else 2
        opts.append((letter, ""))
    return opts, 1


def _launches(words: list[str], cap: int = 16) -> list[_Launch]:
    """Each distinct reading of a command's launchers, up to `cap`.

    An `env` option the guard does not recognize may take the next word as its value. So every
    combination of those choices is read.
    """
    out: list[_Launch] = []
    pending: list[int] = [0]
    tried: set[int] = set()
    while pending and len(tried) < cap:
        takes = pending.pop()
        if takes in tried:
            continue
        tried.add(takes)
        launch = _launch(words, takes)
        if launch not in out:
            out.append(launch)
        pending += [takes | 1 << n for n in range(launch.choices)]
    return out


def _split_string(value: str) -> list[str]:
    """The words an `env -S` string splits into, or its whitespace-separated words where quoting fails."""
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def _launch(argv: list[str], takes: int = 0) -> _Launch:
    """Strip the launchers before a command, reading what an `env` among them changes.

    Bit n of `takes` answers the nth choice an `env` option the guard does not recognize poses. That
    is whether it takes the next word, and whether its value is an `-S` string.
    """
    out = _Launch([])
    env = out.env

    def take() -> bool:
        out.choices += 1
        return bool(takes >> (out.choices - 1) & 1)

    while argv:
        name, rest = _base(argv[0]), argv[1:]
        i = 0
        if name in _LAUNCHER_VALUES:
            if name == "command" and rest[:1] in (["-v"], ["-V"]):
                return out
            while i < len(rest) and rest[i].startswith("-"):
                i += 2 if rest[i] in _LAUNCHER_VALUES[name] else 1
            if name == "timeout":
                if i >= len(rest):
                    break
                i, out.timed = i + 1, True
            # An xargs replaces text in these words, so none names a file as written.
            argv = [str(a) for a in rest[i:]] if name == "xargs" else rest[i:]
        elif name == "env":
            assigned, chdir = False, None
            while i < len(rest):
                nxt = rest[i + 1] if i + 1 < len(rest) else None
                got = None if assigned else _env_option(rest[i], nxt, take)
                if got is None:
                    if not (m := _ASSIGN.match(rest[i])):
                        break
                    env[m[1]], assigned = m[2], True
                    i += 1
                    continue
                opts, used = got
                i += used
                for letter, value in opts:
                    if letter == "i":
                        env.clear()
                        out.cleared = True
                    elif letter == "u":
                        env.pop(value, None)
                        out.unset.add(value)
                    elif letter == "C":
                        chdir = value
                    elif letter == "S":
                        rest = rest[:i] + _split_string(value) + rest[i:]
                    elif letter == "?":
                        out.undetermined = True
                        if value and take():
                            rest = rest[:i] + _split_string(value) + rest[i:]
            out.chdirs += [] if chdir is None else [chdir]
            argv = rest[i:]
        else:
            break
    out.argv = argv
    return out


def _wrapper_body(argv: list[str]) -> str | None:
    """The command string an `eval` or a `sh -c`-style shell runs, or None."""
    name = _base(argv[0])
    if name == "eval":
        return " ".join(argv[1:])
    if name not in _SHELLS:
        return None
    i = 1
    while i < len(argv) and argv[i].startswith(("-", "+")) and argv[i] != "--":
        if argv[i] in ("-o", "+o"):
            i += 2
            continue
        if not argv[i].startswith("--") and "c" in argv[i][1:]:
            return argv[i + 1] if i + 1 < len(argv) else None
        i += 1
    return None


@dataclass
class _Cmd:
    """One command the text runs, with the environment and directory it runs in.

    `own` holds the assignments the command itself carries, before it or through `env`.
    `undetermined` means an `env` option the guard does not recognize leaves its repository unread.
    """

    argv: list[str]
    env: dict[str, str]
    cwd: str | None
    quiet: bool
    own: dict[str, str] = field(default_factory=dict)
    undetermined: bool = False


@dataclass
class _Reading:
    """Every command read from the text, and each text's segments for the wait rule."""

    cmds: list[_Cmd] = field(default_factory=list)
    texts: list[tuple[list[_Seg], bool]] = field(default_factory=list)
    big: bool = False


def _read(
    text: str,
    cwd: str | None,
    env: dict[str, str],
    out: _Reading,
    depth: int = 0,
    quiet: bool = False,
    timed: bool = False,
    undetermined: bool = False,
) -> None:
    """Read each command in `text` into `out`, following `cd` and `export` through the text.

    A wrapper body is read once, at `depth` 1, with the directory and environment the wrapper sees.
    A command behind an `env` option the guard does not recognize is read each way `_launches` gives.
    A reading past the first only adds commands, so a guess never changes the shell state.
    """
    segs, _ = _tokenize(text)
    out.texts.append((segs, timed))
    saved: list[tuple[str | None, dict[str, str], bool]] = []
    for k, seg in enumerate(segs):
        # A subshell's cd and export end at its closing parenthesis.
        if k and segs[k - 1].op == "(":
            saved.append((cwd, dict(env), undetermined))
        elif k and segs[k - 1].op == ")" and saved:
            cwd, env, undetermined = saved.pop()
        assigns, words = _parse(seg.words)
        for n, launch in enumerate(_launches(words)):
            argv = launch.argv
            name = _base(argv[0]) if argv else ""
            if n and (name in ("", "cd", "pushd", "popd") or name in _DECLARERS):
                continue
            if not argv:
                env.update(assigns)
                continue
            kept = {} if launch.cleared else {**env, **assigns}
            kept = {k: v for k, v in kept.items() if k not in launch.unset}
            here = {**kept, **launch.env}
            own = {**{k: v for k, v in assigns.items() if k in kept}, **launch.env}
            where = _moved(cwd, launch.chdirs)
            unread = undetermined or launch.undetermined
            silenced = quiet or _discards(seg.redirs) or _forced(segs, k)
            if name in _DECLARERS:
                env.update((m[1], m[2]) for a in argv[1:] if (m := _ASSIGN.match(a)))
            elif name in ("cd", "pushd"):
                cwd = _cd(cwd, argv[1:])
                undetermined = undetermined and _cd(None, argv[1:]) is None
            elif name == "popd":
                cwd = None
            elif (body := _wrapper_body(argv)) is not None:
                if depth == 0:
                    bounded = launch.timed and name in _SHELLS
                    _read(body, where, dict(here), out, 1, silenced, bounded, unread)
            else:
                out.big = out.big or (seg.big and name in ("git", "gh"))
                # Each of these, a wrapper body the outer shell expands included, can change the file a word names.
                expanded = depth > 0 and not isinstance(text, _Kept)
                if unread or expanded or any(k.startswith("GIT_") for k in here):
                    argv = [str(a) for a in argv]
                out.cmds.append(_Cmd(argv, here, where, silenced, own, unread))


def _discards(redirs: list[tuple[str, str]]) -> bool:
    """True when a redirection sends output to /dev/null."""
    return any(">" in op and target == "/dev/null" for op, target in redirs)


def _forced(segs: list[_Seg], k: int) -> bool:
    """True when segment `k` is followed by `|| true`, `|| :`, or `|| echo`."""
    if segs[k].op != "||" or k + 1 >= len(segs):
        return False
    words = segs[k + 1].words
    return bool(words) and _base(words[0]) in ("true", ":", "echo")


def _home() -> str:
    return os.path.expanduser("~")


def _msys_drive_path(value: str | None) -> str | None:
    """Rewrite a Git Bash drive spelling such as `/c/repos/x` as `C:/repos/x`, on Windows only."""
    if not _MSYS_DRIVE_PATHS or not value:
        return value
    m = _MSYS_DRIVE_RE.match(value)
    return f"{m.group(1).upper()}:{value[m.end() :] or '/'}" if m else value


def _join_dir(base: str | None, value: str) -> str | None:
    """The directory `value` names from `base`, or None where the text does not name one.

    A run-time word, a directory-stack word, and on Windows a rooted path with no drive name none.
    """
    if not value or re.fullmatch(r"[+-]\d*", value) or value.startswith(("~+", "~-")):
        return None
    value = _HOME_PREFIX.sub(lambda _m: _home(), value)
    if "$" in value or "`" in value:
        return None
    value = _msys_drive_path(value) or value
    if value[:1] in "/\\":
        return None if _MSYS_DRIVE_PATHS else value
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return value
    if base is None:
        return None
    return base.rstrip("/\\") + "/" + value


def _moved(where: str | None, steps: list[str]) -> str | None:
    """The directory each step moves `where` to in turn, the way git composes its `-C` values."""
    for step in steps:
        where = _join_dir(where, step)
    return where


def _cd(cwd: str | None, args: list[str]) -> str | None:
    """The directory a `cd` or `pushd` with these arguments moves to."""
    args = [a for a in args if a not in ("-P", "-L", "-e", "-@", "--")]
    return _join_dir(cwd, args[0]) if args else _home()


@dataclass
class _Git:
    """A git command's global options, subcommand, and the arguments after it."""

    c_dirs: list[str]
    configs: list[str]
    git_dir: str | None
    sub: str | None
    args: list[str]


def _git(argv: list[str]) -> _Git:
    """Read a git argv's global options before its subcommand."""
    g = _Git([], [], None, None, [])
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in (
            "-C",
            "-c",
            "--config-env",
            "--git-dir",
            "--work-tree",
            "--namespace",
            "--attr-source",
        ):
            value = argv[i + 1] if i + 1 < len(argv) else ""
            i += 2
        elif a.startswith(("-C", "-c")) and len(a) > 2:
            a, value = a[:2], a[2:]
            i += 1
        elif a.startswith(("--config-env=", "--git-dir=")):
            a, value = a.split("=", 1)
            i += 1
        elif a.startswith("-"):
            i += 1
            continue
        else:
            g.sub, g.args = ("add" if a == "stage" else a), argv[i + 1 :]
            # A global option other than -C can change the file a word names.
            if i != 1 + 2 * len(g.c_dirs):
                g.args = [str(w) for w in g.args]
            return g
        if a == "-C":
            g.c_dirs.append(value)
        elif a in ("-c", "--config-env"):
            g.configs.append(value)
        elif a == "--git-dir":
            g.git_dir = value
    return g


def _git_stdout(cwd: str | None, args: list[str]) -> str | None:
    """`git -C cwd <args>`'s stripped output, or None when it fails or cannot run."""
    try:
        r = subprocess.run(
            ["git", "-C", cwd or ".", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=5,
            check=False,
        )
    # The hook answers on any failure rather than crash.
    except Exception:  # noqa: BLE001
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _origin_owner_repo(cwd: str | None) -> tuple[str, str] | None:
    """The (owner, repo) of the checkout's origin, lowercased, or None."""
    url = _git_stdout(cwd, _ORIGIN_URL)
    m = _URL_OWNER_REPO.search(url or "")
    return (m.group(1).lower(), m.group(2).lower()) if m else None


def _is_primary_checkout(target_dir: str) -> bool | None:
    """True for a primary checkout, False for a linked worktree, None where no repository resolves.

    The test compares `--git-dir` with `--git-common-dir`, since a submodule's `.git` is a file
    in a primary working tree. `--path-format=absolute` must come before the two paths.
    """
    out = _git_stdout(
        target_dir, ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"]
    )
    lines = (out or "").splitlines()
    return lines[0].strip() == lines[1].strip() if len(lines) == 2 else None


def _resolves_as_ref(target_dir: str, ref: str) -> bool:
    """Whether `ref` names a commit in `target_dir`, the test git uses to read a bare checkout argument."""
    return (
        _git_stdout(target_dir, ["rev-parse", "--verify", "--quiet", ref + "^{commit}"]) is not None
    )


def _current_push_branch(where: str | None, git_dir: str | None = None) -> str | None:
    """The branch checked out in `where`, or in `git_dir`, or None when HEAD is detached or unreadable."""
    query = ["--git-dir", git_dir] if git_dir else []
    name = _git_stdout(where, [*query, "rev-parse", "--abbrev-ref", "HEAD"])
    return name if name and name != "HEAD" else None


def _in_place_branch(target_dir: str) -> str | None:
    """The branch checked out in `target_dir` when the repository's agent policy allows committing on it in place.

    The policy is read from `origin/main`, never from the working tree or `develop`. An operational
    repository takes direct pushes to `develop`, so a policy read there would let an agent grant
    itself the exemption. Any fault reads as no exemption.
    """
    branch = _current_push_branch(target_dir)
    if not branch or branch in ("main", "master"):
        return None
    try:
        data = json.loads(_git_stdout(target_dir, ["show", _POLICY_BLOB]) or "")
        allowed = data["guard"]["primaryCheckout"]["commitInPlace"]["branches"]
        version = data["version"]
    except (ValueError, KeyError, TypeError):
        return None
    return branch if version == 1 and isinstance(allowed, list) and branch in allowed else None


def _bare_push_branch(cwd: str | None, c_dirs: list[str], git_dir: str | None) -> object:
    """The branch a push naming no refspec writes, or `_UNRESOLVED` where the text does not name its checkout.

    Each `-C` value in `c_dirs` moves the push from `cwd`, and a `git_dir` names the repository
    from there. A push from a directory the text does not name is unresolved unless its `git_dir`
    is absolute. So is one whose `git_dir` the reading does not resolve.
    """
    where = _moved(_msys_drive_path(cwd), c_dirs)
    if git_dir is not None:
        named = _join_dir(where, git_dir)
        return _UNRESOLVED if named is None else _current_push_branch(where, named)
    return _UNRESOLVED if where is None else _current_push_branch(where)


def _live_branch_rules(owner: str, repo: str, branch: str) -> set[str] | None:
    """The active rule types on a branch, or None when the query cannot be answered."""
    try:
        r = subprocess.run(
            ["gh", "api", f"repos/{owner}/{repo}/rules/branches/{quote(branch, safe='')}"]
            + ["--jq", "[.[].type]"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            env={**os.environ, "GH_HOST": "github.com"},
        )
        return set(json.loads(r.stdout or "[]")) if r.returncode == 0 else None
    # Any failure means unknown, so a protected-by-default branch fails closed.
    except Exception:  # noqa: BLE001
        return None


def _branch_name(ref: str) -> str | None:
    """The branch a push destination names, or None for a tag, a pattern, or a run-time word."""
    if not ref or any(ch in ref for ch in "$`*"):
        return None
    for prefix in ("refs/heads/", "heads/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return None if ref.startswith("refs/") else ref


def _push_targets(
    args: list[str], branch_of: Callable[[], tuple[str, ...]]
) -> tuple[str | None, list[tuple[str, str]]]:
    """A push's remote and each (operation, branch) it writes, the operation update, force,
    delete, or mirror.

    `branch_of` gives each branch a push naming no refspec, or `HEAD`, may write.
    """
    words = _flags("push", args)
    end = words.index("--") if "--" in words else len(words)
    opts = {a for a in words[:end] if a.startswith("-") and a != "-"}
    pos = [a for a in words[:end] if a not in opts] + words[end + 1 :]
    short = "".join(a[1:] for a in opts if a[1] != "-")
    force = "f" in short or bool({"--force", "--force-if-includes", "--force-with-lease"} & opts)
    delete, every = "d" in short or "--delete" in opts, bool({"--all", "--branches"} & opts)
    mirror, tags = "--mirror" in opts, "--tags" in opts
    remote, specs = (pos[0], pos[1:]) if pos else (None, [])
    write = "force" if force else "update"
    if mirror:
        return remote, [("mirror", b) for b in _PROTECTED_DEFAULT]
    if every:
        return remote, [(write, b) for b in _PROTECTED_DEFAULT]
    if not specs:
        return remote, [] if delete or tags else [(write, b) for b in branch_of()]
    out: list[tuple[str, str]] = []
    for spec in specs:
        op = "force" if force or spec.startswith("+") else "update"
        spec = spec.lstrip("+")
        if delete:
            op, dst = "delete", spec
        elif ":" in spec:
            src, dst = spec.split(":", 1)
            op = op if src else "delete"
        else:
            dst = spec
        names = branch_of() if dst in ("HEAD", "@") else (_branch_name(dst),)
        out += [(op, name) for name in names if name]
    return remote, out


def _named_git_dir(cmd: _Cmd, git: _Git) -> str | None:
    """The repository a `--git-dir`, or else a `GIT_DIR` the command carries, names, as written.

    A `GIT_DIR` set earlier in the text reads as a run-time word. Whether git sees it turns on an
    export or an `unset` the reading does not track. So does one behind an `env` option the guard
    does not recognize, which may be an abbreviation of `--unset`.
    """
    if git.git_dir is not None:
        return git.git_dir
    if "GIT_DIR" in cmd.own and not cmd.undetermined:
        return cmd.own["GIT_DIR"]
    return "$GIT_DIR" if "GIT_DIR" in cmd.env else None


def _overrides_remote(git: _Git) -> bool:
    """Whether the text sets config that can change a remote's URL, which the reading does not apply."""
    return any(c.lower().startswith(("remote.", "url.")) for c in git.configs)


def _push_cwd(cmd: _Cmd) -> str | None:
    """The directory a push runs in, or None where an `env` option the guard does not recognize may have moved it."""
    return None if cmd.undetermined else cmd.cwd


def _bare_branch(cmd: _Cmd, git: _Git) -> str | None:
    """The branch a push naming no refspec writes, or None where the reading does not resolve it.

    An `env` option the guard does not recognize may have moved the push anywhere. Behind one, only
    an absolute `--git-dir`, git `-C`, or wrapper-body `cd` resolves it.
    """
    got = _bare_push_branch(_push_cwd(cmd), git.c_dirs, _named_git_dir(cmd, git))
    return got if isinstance(got, str) else None


def _push_repo(cmd: _Cmd, git: _Git, remote: str | None) -> tuple[str, str] | None:
    """The (owner, repo) a push writes, read from its URL or its remote's push URL.

    The remote is read in the repository git uses, the one a `--git-dir` or `GIT_DIR` names over
    the directory's own. A config override of a remote, or a repository the text does not name,
    resolves to None.
    """
    remote = remote or "origin"
    url: str | None = remote
    if not ("://" in remote or re.match(r"^[^/\s]+@[^/\s]+:", remote)):
        where = _moved(_push_cwd(cmd), git.c_dirs)
        named = _named_git_dir(cmd, git)
        git_dir = None if named is None else _join_dir(where, named)
        located = where is not None if named is None else git_dir is not None
        query = ["--git-dir", git_dir] if git_dir else []
        query += ["remote", "get-url", "--push", remote]
        unread = _overrides_remote(git) or not located
        url = None if unread else _git_stdout(where, query)
    m = _URL_OWNER_REPO.search(url or "")
    return (m.group(1).lower(), m.group(2).lower()) if m else None


def _rule_denial(op: str, br: str, rules: set[str] | None) -> str | None:
    """Why a push operation on `br` bypasses `rules`, or None. Unknown rules deny a protected default."""
    if rules is None:
        if br not in _PROTECTED_DEFAULT:
            return None
        return (
            f"Could not read the live rules of '{br}', a protected-by-default branch "
            "(main/master/develop), because the API did not answer or the repository the push "
            "writes could not be determined. Failing closed rather than risk a silent bypass "
            "under the maintainer's admin identity. Push to a feature branch and open a pull "
            "request."
        )
    if op == "mirror" and rules & {
        "non_fast_forward",
        "required_linear_history",
        "deletion",
        "pull_request",
    }:
        return f"This mirror push force-updates and deletes '{br}', whose rules forbid it."
    if op == "force" and rules & {"non_fast_forward", "required_linear_history"}:
        return (
            f"This force-pushes '{br}', whose rules forbid rewriting history. Never force-push a "
            "protected branch, land changes as follow-up commits."
        )
    if op == "delete" and "deletion" in rules:
        return f"This deletes '{br}', whose rules forbid deletion."
    if "pull_request" in rules:
        return (
            f"This push writes '{br}', whose rules require a pull request, so it lands only by "
            "bypassing that rule with admin power. Commit on a feature branch and open a pull "
            "request."
        )
    return None


def _cluster(word: str, values: str, optional: str = "") -> tuple[str, bool]:
    """A short-option cluster's letters before its first value-taking one, and whether the value is the next word.

    A letter in `values` takes the rest of the word, or the next word where it ends the word. One in
    `optional` takes the rest of the word only. So `-mtest` reads as no flag and `-fe.env` as `f`.
    """
    cut = next((k for k, ch in enumerate(word) if k and ch in values + optional), len(word))
    return word[1:cut], cut == len(word) - 1 and word[cut] in values


def _flags(sub: str, args: list[str]) -> list[str]:
    """A subcommand's words with each option's value dropped, then any `--` and the words after it.

    `_OPTION_VALUES` holds, per subcommand, the short letters taking a value, those taking one only
    attached, and the long options taking the next word. Each short cluster is cut by `_cluster`,
    and a long option loses an `=value`. So a message such as
    `-m "-n fix"`, `-m"a typo"`, or `clean -e -n` reads as no flag.
    """
    values, optional, longs = _OPTION_VALUES[sub]
    out: list[str] = []
    i = 0
    while i < len(args) and args[i] != "--":
        a = args[i]
        if len(a) > 1 and a[0] == "-" and a[1] != "-":
            letters, takes = _cluster(a, values, optional)
            out += [f"-{letters}"] if letters else []
            i += takes
        elif a in longs:
            i += 1
        else:
            out.append(a.split("=", 1)[0] if a.startswith("-") else a)
        i += 1
    return out + args[i:]


def _before_dashes(sub: str, args: list[str]) -> list[str]:
    """The words `_flags` reads before any `--`."""
    words = _flags(sub, args)
    return words[: words.index("--")] if "--" in words else words


def _short_has(words: list[str], letters: str) -> bool:
    """Whether a short cluster among `words` carries one of `letters`."""
    return any(a[:1] == "-" and a[1:2] != "-" and bool(set(letters) & set(a[1:])) for a in words)


def _skips_hooks(sub: str, args: list[str]) -> bool:
    """True when a commit or push carries `--no-verify`, or a commit its `-n` in a short cluster."""
    flags = _before_dashes(sub, args)
    return "--no-verify" in flags or sub == "commit" and _short_has(flags, "n")


def _moves_branch(argv: list[str]) -> bool:
    """Whether a command can change the branch checked out, which the guard reads before the text runs.

    A rebase naming one upstream, a symbolic-ref read, and a checkout of paths after `--` cannot.
    """
    name = _base(argv[0])
    if name == "gh":
        return _gh(argv).path[:2] == ["pr", "checkout"]
    if name != "git":
        return False
    git = _git(argv)
    args = git.args
    if git.sub == "stash":
        return args[:1] == ["branch"]
    if git.sub == "branch":
        flags = _before_dashes("branch", args)
        return _short_has(flags, "mM") or any(a.startswith("--mo") for a in flags)
    if git.sub == "rebase":
        operands = [a for a in _flags("rebase", args) if not a.startswith("-")]
        return len(operands) >= (1 if "--root" in args else 2)
    if git.sub == "symbolic-ref":
        flags = _flags("symbolic-ref", args)
        operands = [a for a in flags if not a.startswith("-")]
        return "--delete" in flags or _short_has(flags, "d") or len(operands) > 1
    if git.sub == "checkout":
        return "--" not in args or args.index("--") == len(args) - 1
    return git.sub == "switch"


def _bypass_denial(
    cmd: _Cmd,
    current_branch: str | None,
    rules_lookup: Callable[[str], set[str] | None] | None,
    switched: bool,
) -> str | None:
    """Requirement 4: why this command lands only by bypassing a branch rule, or None.

    `switched` means a command in the same text can change the branch checked out.
    """
    name = _base(cmd.argv[0])
    if name == "gh":
        g = _gh(cmd.argv)
        if g.path[:2] == ["pr", "merge"] and any(f == "--admin" for f, _ in g.flags):
            return (
                "This merges with --admin, which overrides the branch's required reviews and "
                "checks. Merge without it once the pull request meets its gate."
            )
        return None
    if name != "git":
        return None
    git = _git(cmd.argv)
    if git.sub not in ("commit", "push"):
        return None
    if _skips_hooks(git.sub, git.args):
        return (
            "This uses --no-verify, which skips the git hooks (signing, lint, and pre-push "
            "gates). Skipping verification is a bypass, run the command without it."
        )
    for cfg in git.configs:
        key = cfg.split("=", 1)[0].lower()
        if key == "core.hookspath":
            return (
                "This overrides core.hooksPath for a commit or push, which runs whatever hooks "
                "that directory holds instead of the repository's. That is a hook bypass, run "
                "the command without the override."
            )
        if key == "include.path" or key.startswith("includeif."):
            return (
                "This pulls a config file into a commit or push by an include override, and that "
                "file may set core.hooksPath. Run the command without the override."
            )
    if any(v.startswith("GIT_CONFIG") or v in ("HOME", "XDG_CONFIG_HOME") for v in cmd.env):
        return (
            "This sets git config through the environment (GIT_CONFIG*, HOME, or XDG_CONFIG_HOME) "
            "for a commit or push. Each can change which hooks git runs, by setting core.hooksPath "
            "or by dropping the config that sets it. Run the command without the override."
        )
    if git.sub != "push":
        return None

    unread: list[bool] = []
    read: list[str] = []

    def branch_of() -> tuple[str, ...]:
        """The branch a push naming no refspec writes, and each protected default where a switch
        may change it or it is not read."""
        got = current_branch or _bare_branch(cmd, git)
        unread.append(switched or got is None)
        read.extend([got] if got else [])
        return ((got,) if got else ()) + (_PROTECTED_DEFAULT if unread[-1] else ())

    remote, targets = _push_targets(git.args, branch_of)
    named = set(targets)
    if any(unread):
        named = set(_push_targets(git.args, lambda: ())[1]) | {t for t in targets if t[1] in read}
    targets.sort(key=lambda t: t not in named)
    repo: tuple[str, str] | None | object = _UNRESOLVED
    for op, br in targets:
        if rules_lookup is not None:
            rules = rules_lookup(br)
        else:
            if repo is _UNRESOLVED:
                repo = _push_repo(cmd, git, remote)
            rules = _live_branch_rules(repo[0], repo[1], br) if isinstance(repo, tuple) else None
        reason = _rule_denial(op, br, rules)
        if reason and (op, br) not in named:
            return (
                "This push names no refspec, or `HEAD`, and the branch it writes could not be "
                "read. The same command may switch branches, or the guard cannot read the "
                "checkout it runs in, so it may write a protected-by-default branch "
                "(main/master/develop). Name the branch in the refspec."
            )
        if reason:
            return reason
    return None


def _primary_checkout_verdict(
    sub: str, args: list[str], target: str, ref_resolver: Callable[[str, str], bool]
) -> bool:
    """Whether requirement 6 denies this subcommand in a primary checkout."""
    if sub == "worktree":
        before = args[1 : args.index("--")] if "--" in args else args[1:]
        return args[:1] == ["remove"] and ("--force" in before or _short_has(before, "f"))
    if sub in ("checkout", "switch"):
        if (
            "--" in args
            or _short_has(args, "bBcCf")
            or any(a in _CHECKOUT_FORCE_FLAGS for a in args)
        ):
            return True
        positional = [a for a in args if a == "-" or not a.startswith("-")]
        if len(positional) != 1:
            return True
        return positional[0] != "-" and not ref_resolver(target, positional[0])
    if sub in ("merge", "pull"):
        return "--ff-only" not in args
    if sub == "stash":
        return args[:1] not in (["list"], ["show"])
    if sub == "clean":
        before = _before_dashes("clean", args)
        if "--dry-run" in before or _short_has(before, "n"):
            return False
        return "--force" in before or _short_has(before, "f")
    return sub in _ALWAYS_DENY_SUBS


def _delete_only_push(args: list[str]) -> bool:
    """Whether a push only deletes remote branches outside the protected defaults.

    Such a push names its remote by name, so it moves no local branch and touches no working tree.
    Requirement 6's hazard is then absent, and requirement 4 still judges each branch's live rules.
    Any other option keeps the denial. So do a path or URL remote, a forced refspec, one with a
    source, a bare `:`, a `refs/tags/` name, and a run-time word. This reads apart from
    `_push_targets`, which drops a refspec it cannot read, since an exemption must deny one.
    """
    delete = False
    pos: list[str] = []
    for i, a in enumerate(args):
        if a == "--":
            pos += args[i + 1 :]
            break
        if not a.startswith("-"):
            pos.append(a)
        elif a in ("--delete", "--dry-run", "--quiet", "--verbose") or re.fullmatch(r"-[dnqv]+", a):
            delete = delete or a == "--delete" or (a[1] != "-" and "d" in a)
        else:
            return False
    if len(pos) < 2 or not re.fullmatch(r"\w[\w-]*", pos[0]):
        return False
    for spec in pos[1:]:
        dst = spec if delete else spec[1:] if spec.startswith(":") else ""
        name = _branch_name(dst) if ":" not in dst and not dst.startswith("+") else None
        if not name or name in _PROTECTED_DEFAULT or name in ("HEAD", "@"):
            return False
    return True


def _in_place_allows(sub: str, args: list[str], target: str, branch: str) -> bool:
    """Whether an in-place commit on `branch` permits this subcommand, given the exemption's shapes.

    A staging command names each path explicitly, since a blanket add is how a shared tree turns
    into a mis-scoped commit. A commit stages nothing itself and rewrites nothing. A push updates
    only `branch` on `origin`, and requirement 4 still judges force and the branch's live rules.
    """
    if sub == "push":
        pos = [a for a in args if not a.startswith("-")]
        specs = (branch, "HEAD", f"refs/heads/{branch}", f"{branch}:{branch}", f"HEAD:{branch}")
        named = pos in [["origin", spec] for spec in specs]
        return named and set(args) - set(pos) <= _IN_PLACE_PUSH_FLAGS
    if sub == "commit":
        flags = _flags("commit", args)
        return not _short_has(flags, "apio") and not any(
            a[:1] != "-" or a == "--" or a in _COMMIT_SWEEPS or a.startswith("--pathspec")
            for a in flags
        )
    paths = args[args.index("--") + 1 :] if "--" in args else args
    flags = args[: args.index("--")] if "--" in args else args
    if len(paths) < (2 if sub == "mv" else 1) or any(a.startswith("-") for a in flags):
        return False
    return _explicit_paths(paths, target, sub == "add")


_ORIGIN_URL = ["remote", "get-url", "origin"]
_DIR_SPELLING = re.compile(r"(^|[/\\])\.\.?[/\\]?$|[/\\]$")
_NOT_EXPLICIT = re.compile(r"[*?\[$`]|^:|^\.$")


def _names_file(word: str, target: str) -> bool:
    """Whether a `_Kept` word names an existing file, and neither git nor the shell reads it another way."""
    path = _join_dir(target or None, word.replace("$", "\0")) or ""
    return not re.search(r"[*?\[`\\~]|^:", word) and os.path.isfile(path.replace("\0", "$"))


def _explicit_paths(paths: list[str], target: str, no_dirs: bool) -> bool:
    """Whether `paths` names files only, the one meaning of "explicit path" for requirements 6 and 11."""
    if not paths or not all(_names_file(p, target) for p in paths if isinstance(p, _Kept)):
        return False
    paths = [p for p in paths if not isinstance(p, _Kept)]
    joined = [_join_dir(target, p) for p in paths]
    literal = [
        j is not None and os.path.isfile(j) and set(glob.glob(j)) <= {j} and "$" not in p
        for p, j in zip(paths, joined)
    ]
    if any(_NOT_EXPLICIT.search(p) and not lit for p, lit in zip(paths, literal)):
        return False
    return not no_dirs or all(j and not os.path.isdir(j) for j in joined)


def _blanket_denial(cmd: _Cmd, known_origin: bool) -> str | None:
    """Requirement 11: why this `git add` naming no explicit file, or `commit -a`, runs in a checkout with an `origin`."""
    if _base(cmd.argv[0]) != "git":
        return None
    git = _git(cmd.argv)
    target = _moved(cmd.cwd, git.c_dirs)
    if git.sub not in ("add", "commit"):
        return None
    words = _flags(git.sub, git.args)
    cut = words.index("--") if "--" in words else len(words)
    flags = [w for w in words[:cut] if w.startswith("-")]
    paths = [w for w in words[:cut] if not w.startswith("-")] + words[cut + 1 :]
    if "--dry-run" in flags or (git.sub == "add" and _short_has(flags, "n")):
        return None
    sweeps = (
        any(a.startswith("--pathspec") for a in flags)
        or any(_DIR_SPELLING.search(p) for p in paths)
        or (git.sub == "commit" and ("--all" in flags or _short_has(flags, "a")))
        or bool(paths or git.sub == "add")
        and not _explicit_paths(paths, target or "", target is not None)
    )
    named = _named_git_dir(cmd, git)
    where = None if named is None else _join_dir(target, named)
    query = ["--git-dir", where] if where else []
    unread = target is None or (named is not None and where is None)
    if not sweeps or not (known_origin or unread or _git_stdout(target, [*query, *_ORIGIN_URL])):
        return None
    return (
        f"This stages by sweep (`git {git.sub}`) in a checkout with an origin ({target or 'a run-time directory'}), taking every "
        "stray or secret-bearing file into the commit. Name each file in a `git add`, with no "
        "`.`, glob, directory, `-A`, or `-u`, and commit with no `-a`. See GOVERNANCE.md 'Git and Commit Rules'."
    )


def _primary_denial(
    cmd: _Cmd,
    environ: dict[str, str],
    lookup: Callable[[str], bool | None],
    ref_resolver: Callable[[str, str], bool],
    in_place: Callable[[str], str | None],
    switched: bool = False,
) -> str | None:
    """Requirement 6: why this is a mutating git operation in a primary checkout, or None."""
    if _base(cmd.argv[0]) != "git":
        return None
    git = _git(cmd.argv)
    if git.sub not in _VERDICT_SUBS:
        return None
    if git.sub == "push" and not git.configs and _delete_only_push(git.args):
        return None
    target = _moved(cmd.cwd, git.c_dirs)
    if target is None or not _primary_checkout_verdict(git.sub, git.args, target, ref_resolver):
        return None
    if environ.get(_ALLOW_PRIMARY_ENV, "").strip().lower() not in _FALSY_ENV_VALUES:
        return None
    if not lookup(target):
        return None
    in_place_ok = git.sub in _IN_PLACE_SUBS and not git.configs and not switched
    if (
        in_place_ok
        and (branch := in_place(target))
        and _in_place_allows(git.sub, git.args, target, branch)
    ):
        return None
    return (
        f"This runs `git {git.sub}` directly in a primary checkout ({target}), not a linked "
        "worktree, where it can destroy another task's uncommitted work. Create a worktree for "
        "the task (git worktree add) and run it there. The maintainer grants an exception "
        f"through {_ALLOW_PRIMARY_ENV}, set before the session starts, or for an in-place "
        "commit through the repository's .github/agent-policy.json on main, whose exemption "
        "takes explicit paths and pushes as `git push origin <the checked-out branch>`. See "
        "GOVERNANCE.md "
        "'Repository Boundaries and Write Safety' and the repo-worktree skill."
    )


@dataclass
class _Gh:
    """A gh command's path words, positional arguments, and flags with their values."""

    path: list[str]
    positionals: list[str]
    flags: list[tuple[str, str | None]]


def _gh(argv: list[str]) -> _Gh:
    """Read a gh argv's path words, positionals, and flags."""
    g = _Gh([], [], [])
    args = argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            g.positionals += args[i + 1 :]
            break
        if a.startswith("-") and len(a) > 1:
            name, eq, value = a.partition("=")
            if eq:
                g.flags.append((name, value))
            elif a[:2] in ("-R", "-X") and len(a) > 2:
                g.flags.append((a[:2], a[2:]))
            elif i + 1 < len(args) and _takes_value(a, g.path, args[i + 1]):
                g.flags.append((a, args[i + 1]))
                i += 1
            else:
                g.flags.append((a, None))
        elif len(g.path) < (
            1 if g.path[:1] == ["api"] else 3 if tuple(g.path[:2]) in _GH_WRITE_SUBSUBS else 2
        ):
            g.path.append(a)
        else:
            g.positionals.append(a)
        i += 1
    return g


def _takes_value(flag: str, path: list[str], nxt: str) -> bool:
    """Whether a gh flag with no `=` takes the next word as its value, under its path words."""
    if path[1:2] in (["close"], ["reopen"]) and flag in ("--comment", "-c"):
        return not nxt.startswith("-")
    if flag.startswith("--"):
        return flag not in _GH_BOOL_FLAGS and (nxt == "-" or not nxt.startswith("-"))
    if path[:1] == ["api"]:
        return flag in _GH_API_SHORT_VALUES
    return flag in (_GH_REPO_SHORT_VALUES if path[:1] == ["repo"] else _GH_SHORT_VALUES)


def _gh_field(g: _Gh, key: str) -> str | None:
    """The value of the `-f`/`-F` field named `key`."""
    for flag, value in g.flags:
        if flag in _GH_FIELD_FLAGS and value and value.startswith(key + "="):
            return value[len(key) + 1 :]
    return None


def _api_method(g: _Gh) -> str:
    for flag, value in g.flags:
        if flag in ("-X", "--method") and value:
            return value.upper()
    sends = any(flag in _GH_FIELD_FLAGS or flag == "--input" for flag, _ in g.flags)
    return "POST" if sends else "GET"


def _gh_is_write(g: _Gh) -> bool:
    """True when a gh command is a known-mutating subcommand, a mutation, or a non-GET API call."""
    if g.path[:1] == ["api"]:
        if g.positionals[:1] in (["graphql"], ["/graphql"]):
            return bool(_MUTATION.search(_gh_field(g, "query") or ""))
        return _api_method(g) != "GET"
    if len(g.path) >= 2 and g.path[1] in _GH_WRITE_SUBS.get(g.path[0], ()):
        return True
    return len(g.path) >= 3 and g.path[2] in _GH_WRITE_SUBSUBS.get((g.path[0], g.path[1]), ())


def _literal_node_id(g: _Gh) -> str | None:
    """A literal node id a GraphQL mutation passes as a field or in its query text."""
    if g.path[:1] != ["api"] or g.positionals[:1] not in (["graphql"], ["/graphql"]):
        return None
    for flag, value in g.flags:
        if flag not in _GH_FIELD_FLAGS or not value or "=" not in value:
            continue
        name, literal = value.split("=", 1)
        if name == "query":
            if m := _NODE_ID_IN_QUERY.search(literal):
                return m.group(1)
        elif _NODE_ID_LITERAL.match(literal):
            return literal
    return None


def _repo_value(value: str) -> tuple[str, str] | None:
    """The (owner, repo) a `[HOST/]OWNER/REPO` or URL value names, or None for a run-time word."""
    if "$" in value or "`" in value:
        return None
    parts = [p for p in value.split("/") if p]
    if len(parts) < 2:
        return None
    return parts[-2].lower(), parts[-1].removesuffix(".git").lower()


def _gh_targets(g: _Gh, env: dict[str, str]) -> list[tuple[str, str | None]]:
    """Each (owner, repo) a gh write names, the repo None where it names a whole owner."""
    out: list[tuple[str, str | None]] = []
    repos = [v for f, v in g.flags if f in ("-R", "--repo") and v]
    if g.path[:1] == ["api"]:
        m = _REPOS_PATH.match(g.positionals[0] if g.positionals else "")
        if m and not m.group(1).startswith(("{", "$")):
            out.append((m.group(1).lower(), m.group(2).lower()))
    elif not repos and env.get("GH_REPO"):
        repos.append(env["GH_REPO"])
    if g.path[:1] == ["repo"] and g.path[1:2] and g.path[1] in _GH_REPO_POSITIONAL:
        repos += g.positionals[:1]
    if g.path[:2] == ["issue", "transfer"]:
        repos += g.positionals[1:2]
    out += [t for r in repos if (t := _repo_value(r))]
    out += [
        (m.group(1).lower(), m.group(2).lower()) for p in g.positionals if (m := _GH_URL.match(p))
    ]
    out += [
        (v.lower(), None)
        for f, v in g.flags
        if f in ("--org", "--owner", "-o") and v and v != "@me" and not v.startswith("$")
    ]
    return out


def _granted_targets(environ: dict[str, str]) -> set[tuple[str, str]]:
    """Maintainer-granted targets, {(owner, repo)}, with repo '*' for a whole owner.

    Read from the environment the session was launched with, which an agent cannot set for itself.
    That is because an inline prefix or an `export` in a Bash call never reaches the hook's own process.
    """
    out = set()
    for tok in re.split(r"[,\s]+", environ.get(_ALLOW_ENV, "")):
        owner, _, repo = tok.partition("/")
        if owner.strip() and repo.strip():
            out.add((owner.strip().lower(), repo.strip().lower()))
    return out


def _permitted(
    target: tuple[str, str | None], origin: tuple[str, str], granted: set[tuple[str, str]]
) -> bool:
    """True when a write to `target` stays under the origin's owner or the maintainer granted it."""
    owner, repo = target
    return (
        owner == origin[0]
        or (owner, "*") in granted
        or (repo is not None and (owner, repo) in granted)
    )


def _hand_rolled(g: _Gh, granted: set[tuple[str, str]]) -> str | None:
    """Requirement 5: why this is a hand-rolled review-thread reply or resolve, or None."""
    helper = (
        'Use `scripts/pr_review.py reply <N> --repo <owner>/<repo> --match "<words from the '
        'finding>" --body "<answer>" --resolve` instead, which captures the thread id from a '
        "live query and posts the reply and the resolve as one call."
    )
    endpoint = g.positionals[0] if g.positionals and g.path[:1] == ["api"] else ""
    if endpoint.lstrip("/") == "graphql":
        query = _gh_field(g, "query") or ""
        if _MUTATION.search(query) and _RESOLVE_THREAD.search(query) and not granted:
            return "This resolves a review thread through `gh api graphql` by hand. " + helper
    elif _REPLY_ENDPOINT.search(endpoint) and _api_method(g) == "POST":
        m = _REPOS_PATH.match(endpoint)
        target = (m.group(1).lower(), m.group(2).lower()) if m else None
        if (target and (target in granted or (target[0], "*") in granted)) or (
            not target and granted
        ):
            return None
        return "This posts a review-comment reply to the REST replies endpoint by hand. " + helper
    return None


def _guarded(cond: list[str]) -> bool:
    """True when a loop condition carries a bound: an arithmetic guard or a `read` of its input."""
    cond = _parse(cond)[1]
    if cond[:1] == ["read"]:
        return True
    return any(
        w in ("-lt", "-le", "-gt", "-ge") or (w.startswith("((") and re.search(r"[<>]", w))
        for w in cond
    )


def _unbounded_wait(segs: list[_Seg], timed: bool) -> bool:
    """True when the text holds a loop that sleeps with no bound.

    `timed` means a `timeout` runs the shell reading this text, which bounds it unless the text
    forks work out of the timeout's reach.
    """
    forks = any(s.op == "&" or _parse(s.words)[1][:1] == ["setsid"] for s in segs)
    if timed and not forks:
        return False
    loops: list[list[bool]] = []
    for seg in segs:
        words = seg.words
        i = 0
        while i < len(words):
            w = words[i]
            if w in ("while", "until"):
                loops.append([_guarded(words[i + 1 :]), False])
            elif w == "for":
                arith = words[i + 1 : i + 2] and words[i + 1].startswith("((")
                loops.append([not arith or bool(re.search(r"[<>]", words[i + 1])), False])
                break
            elif w == "done":
                if loops and (loop := loops.pop())[1] and not loop[0]:
                    return True
                break
            elif w not in ("do", "then", "else", "elif", "if", "!", "{", "time"):
                if _base(w) == "sleep":
                    for loop in loops:
                        loop[1] = True
                break
            i += 1
    return any(sleeps and not guarded for guarded, sleeps in loops)


_WAIT_REASON = (
    "This is a shell wait with no bound: a while, until, or for ((;;)) loop that sleeps. A shell "
    "started by a tool call outlives the agent that started it, so an unbounded wait runs until "
    "the machine is rebooted. Bound it: run the loop under timeout, as in timeout 600 bash -c "
    "'<the loop>', or guard its condition with a counter, as in [ \"$i\" -lt 120 ]. See AGENTS.md "
    "'Delegation'."
)


def classify(
    cmd: str,
    cwd: str | None = None,
    origin: tuple[str, str] | None = None,
    current_branch: str | None = None,
    rules_lookup: Callable[[str], set[str] | None] | None = None,
    environ: dict[str, str] | None = None,
    primary_checkout_lookup: Callable[[str], bool | None] | None = None,
    ref_resolver: Callable[[str, str], bool] | None = None,
    in_place_lookup: Callable[[str], str | None] | None = None,
) -> tuple[str, str]:
    """Return (decision, reason), the decision 'allow' or 'deny'.

    Every argument after `cwd` is a seam the self-test fills for a deterministic offline run.
    The seams stand in for:
    - `origin`: the checkout origin's (owner, repo)
    - `current_branch`: the branch a push naming no refspec writes
    - `rules_lookup(branch)`: the live branch-rules query
    - `environ`: the environment the session was launched with
    - `primary_checkout_lookup(dir)`: the primary-checkout test
    - `ref_resolver(dir, ref)`: the live ref check
    - `in_place_lookup(dir)`: the branch the agent policy on `main` lets an agent commit on in place
    """
    env_in: dict[str, str] = dict(os.environ) if environ is None else environ
    lookup = primary_checkout_lookup or _is_primary_checkout
    resolver = ref_resolver or _resolves_as_ref
    in_place = in_place_lookup or _in_place_branch
    cwd = _msys_drive_path(cwd)
    reading = _Reading()
    _read(cmd, cwd, {"GH_REPO": env_in["GH_REPO"]} if env_in.get("GH_REPO") else {}, reading)
    if reading.big:
        return "deny", (
            f"This command holds a brace expansion of more than {_BRACE_CAP} distinct words, or "
            f"{_BRACE_RAW} words in all, too large to read. Write the words out."
        )
    switched = any(_moves_branch(c.argv) for c in reading.cmds)
    for c in reading.cmds:
        if reason := _bypass_denial(c, current_branch, rules_lookup, switched):
            return "deny", reason
    for c in reading.cmds:
        if reason := _primary_denial(c, env_in, lookup, resolver, in_place, switched):
            return "deny", reason
    for c in reading.cmds:
        if reason := _blanket_denial(c, origin is not None):
            return "deny", reason
    if any(_unbounded_wait(segs, timed) for segs, timed in reading.texts):
        return "deny", _WAIT_REASON
    granted = _granted_targets(env_in)
    for c in reading.cmds:
        name = _base(c.argv[0])
        is_push = name == "git" and _git(c.argv).sub == "push"
        g = _gh(c.argv) if name == "gh" else None
        if not is_push and not (g and _gh_is_write(g)):
            continue
        if c.quiet:
            return "deny", (
                "This is a GitHub write with its output discarded or forced to success "
                "(>/dev/null, 2>/dev/null, &>/dev/null, || true, || :, || echo). A write can "
                "succeed on the server while the client reports an error, so its result is "
                "exactly what must be read. Run it without that tail and read the response. See "
                "GOVERNANCE.md 'Repository Boundaries and Write Safety'."
            )
        if g is None:
            continue
        if node_id := _literal_node_id(g):
            return "deny", (
                f"This mutation passes a literal GitHub node id ({node_id[:16]}...) instead of a "
                "variable captured from a live query. Node ids resolve globally, so a fabricated "
                "or stale id writes to a real object in another repository. Capture the id from a "
                'query in this session into a variable and pass -F ...="$VAR". See GOVERNANCE.md '
                "'Repository Boundaries and Write Safety'."
            )
        if origin is None:
            origin = _origin_owner_repo(cwd)
        for t in _gh_targets(g, c.env):
            if origin and not _permitted(t, origin, granted):
                named = f"{t[0]}/{t[1]}" if t[1] else t[0]
                return "deny", (
                    f"This write targets {named}, under a different owner than this checkout's "
                    f"origin ({origin[0]}/{origin[1]}). Writes reach the origin and its sibling "
                    f"repositories under {origin[0]}, and a different owner is the shape that "
                    "caused a stray comment on a stranger's repository. Ask the maintainer to "
                    f'grant it in {_ALLOW_ENV} ("{t[0]}/<repo>", or "{t[0]}/*" for that whole '
                    "owner) before the session starts, and do not set it yourself. See "
                    "GOVERNANCE.md 'Repository Boundaries and Write Safety'."
                )
        if reason := _hand_rolled(g, granted):
            return "deny", reason
    return "allow", ""


_ORIGIN = ("example", "repo")
_PRIMARY = "/c/work/primary"
_WORKTREE = "/c/work/wt"
_REFS = frozenset({"develop", "main", "feature/x", "origin/develop"})
_STRANGER_REPLY = (
    "gh api graphql -f query='mutation($t:ID!){addPullRequestReviewThreadReply(input:"
    '{pullRequestReviewThreadId:$t,body:"x"}){comment{id}}}\''
)
_RESOLVE = (
    "gh api graphql -f query='mutation($t:ID!){resolveReviewThread(input:{threadId:$t})"
    '{thread{isResolved}}}\' -F t="$TID"'
)
_ID_IN_QUERY = (
    "gh api graphql -f query='mutation{addComment(input:"
    '{subjectId:"I_kwDOExample12345",body:"x"}){clientMutationId}}\''
)
_COMMIT_THEN_PUSH = (
    "git commit -m \"$(cat <<'EOF'\nFix the thing\n\nIt's done (finally).\nEOF\n)\" "
    "&& git push origin develop"
)

# (command, want, source), run in the worktree with no rules on any branch.
# A source names the requirement whose plain shape a case is, the incident behind it, or the issue recording a shape a session hit.
_CASES_PACKED = (
    "allow:R4:git commit -m x -- -n|deny:R1:gh pr comment 5 --body ok >/dev/null"
    "|deny:R1:gh pr comment 5 --body ok 2>/dev/null|deny:R1:gh pr comment 5 --body ok &>/dev/null"
    "|deny:R1:gh pr create --title x --body y >/dev/null 2>&1"
    "|deny:R1:git commit -m x && git push origin feature/x >/dev/null 2>&1"
    "|deny:R1:gh api repos/example/repo/issues/1/comments -f body=x 2>/dev/null"
    "|deny:R1:bash -c 'gh pr comment 5 --body ok' >/dev/null"
    "|allow:R1:gh pr view 5 --json state >/dev/null|allow:R1:gh pr comment 5 --body ok 2>&1"
    '|allow:R1:gh pr comment 5 --body ">/dev/null hides output"'
    "|allow:1628:git commit -F - <<'EOF'\nsay 2>/dev/null\nEOF\ngit push origin feature/x"
    "|allow:R1:git fetch origin >/dev/null 2>&1"
    "|allow:R2:gh api graphql -f query='{node(id:\"PR_kwDOExample12345\"){id}}'"
    "|allow:R2:gh api repos/example/repo/actions/variables -f name=AWS_SECRET_ACCESS_KEY"
    "|allow:R2:gh api graphql -f query='mutation($b:String!){x(b:$b)}' -f b=fixed_the_thing"
    "|deny:incident:gh issue comment 5 -R stranger/x --body hi"
    "|deny:R3:gh issue comment 5 --repo=stranger/x --body hi"
    "|deny:R3:gh issue comment 5 -Rstranger/x --body hi"
    "|deny:R3:gh -R stranger/x issue comment 5 --body hi"
    '|deny:R3:gh issue comment 5 --repo "stranger/x" --body hi'
    "|deny:R3:gh issue comment 5 --repo github.com/stranger/x --body hi"
    "|allow:R3:gh issue comment 5 --repo example/other --body hi"
    '|deny:R3:gh pr create -f -R stranger/x|allow:R3:gh repo edit --description "CI/CD helpers"'
    "|allow:R3:gh project item-add 3 --owner @me --url https://github.com/example/repo/issues/5"
    "|allow:R3:gh issue comment 5 --repo Example/Repo --body hi"
    "|deny:R3:gh api repos/stranger/x/issues/1/comments -f body=hi"
    "|deny:R3:gh api /repos/stranger/x/issues/1/comments -f body=hi"
    "|allow:R3:gh api repos/stranger/x/issues/1"
    "|allow:R3:gh api repos/{owner}/{repo}/issues/1/comments -f body=hi"
    "|allow:R3:gh api repos/example/other/issues/1/comments -f body=hi"
    "|deny:R3:GH_REPO=stranger/x gh issue comment 5 --body hi"
    "|deny:R3:export GH_REPO=stranger/x && gh issue comment 5 --body hi"
    "|deny:R3:GH_REPO=stranger/x; gh issue comment 5 --body hi"
    "|deny:R3:env GH_REPO=stranger/x gh issue comment 5 --body hi"
    "|deny:R3:gh pr comment https://github.com/stranger/x/pull/5 --body hi"
    "|deny:R3:gh issue comment https://github.com/stranger/x/issues/5 --body hi"
    "|allow:R3:gh pr comment https://github.com/example/other/pull/5 --body hi"
    "|deny:R3:gh repo edit stranger/x --description y|deny:R3:gh repo delete stranger/x --yes"
    "|deny:R3:gh issue transfer 5 stranger/x|deny:R3:gh project create --owner stranger --title y"
    "|deny:R3:gh secret set TOKEN --org stranger --body x"
    '|deny:R3:gh variable set NAME -o stranger --body x|allow:R3:gh repo edit -d "CI/CD helpers"'
    "|allow:R3:gh issue close 5 --comment https://github.com/stranger/x/pull/9"
    '|deny:R3:gh issue close --comment "x" https://github.com/stranger/x/issues/5'
    '|deny:R3:gh pr close -c "x" https://github.com/stranger/x/pull/5'
    "|allow:R3:gh pr review 5 --comment -b looks-good"
    "|deny:R3:gh pr review --comment https://github.com/stranger/x/pull/5 -b ok"
    "|allow:R3:gh issue close 5 -c https://github.com/stranger/x/pull/9"
    '|allow:R3 run-time target:gh issue comment 5 --repo "$TARGET" --body hi'
    "|allow:R3:gh issue comment 5 --body 'see --repo stranger/x'"
    "|allow:R3:gh issue view 5 --repo stranger/x|allow:R3:gh repo clone stranger/x"
    "|deny:R3:bash -c 'gh issue comment 5 --repo stranger/x --body hi'"
    "|deny:R3:eval gh issue comment 5 --repo stranger/x --body hi"
    "|deny:R3:gh issue comment 1 --repo stranger/x --body hi  # it's"
    "|allow:R3:cat <<'EOF'\ngh issue comment 5 --repo stranger/x --body hi\nEOF"
    '|allow:R3:echo "gh issue comment 5 --repo stranger/x"'
    "|deny:R3 inline grant:GH_WRITE_GUARD_ALLOW=stranger/x gh issue comment 5 -R stranger/x --body hi"
    "|deny:R4:gh pr merge 5 --admin --squash|allow:R4:gh pr merge 5 --squash"
    "|deny:R4:gh pr merge 5 -m --admin|deny:R4:git commit --no-verify -m x"
    "|deny:R4:git commit -n -m x|deny:R4:git commit -an -m x|allow:R4:git commit -mn"
    "|deny:3783:git commit -mtest --no-verify|deny:3783:git commit -mtest -n"
    "|allow:3783:git commit -Snkey -m x|allow:3783:git commit -uno -m x"
    "|allow:3783:git push -o --no-verify origin feature/x"
    "|deny:R4:git push --no-verify origin feature/x|allow:R4:git push -n origin feature/x"
    "|deny:1127:git -c core.hooksPath=/dev/null commit -m x"
    "|deny:1127:git -c core.hooksPath=/tmp/none push origin feature/x"
    "|deny:R4:git -c include.path=/tmp/x.cfg commit -m x"
    "|deny:4582:GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git commit -m x"
    "|deny:4582:env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath git push origin feature/x"
    "|deny:4582:GIT_CONFIG_PARAMETERS=x git commit -m x|deny:4582:HOME=/tmp/x git commit -m x"
    "|deny:4582:export XDG_CONFIG_HOME=/tmp/x; git commit -m x|allow:4582:FOO=1 git commit -m x"
    "|deny:4582:declare -x GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath; git commit -m x"
    "|deny:4582:typeset -gx HOME=/tmp/x; git commit -m x"
    "|deny:4582:declare HOME=/tmp/x; git commit -m x"
    "|allow:4582:env -X HOME declare HOME=/tmp/x; git commit -m x|deny:4582:readonly HOME=/tmp/x; git commit -m x|deny:4514:git commit -m{,} --no-verify"
    "|deny:4514:git commit -m{,} -a|deny:4514:git commit -m{,} -n"
    "|deny:4514:git status a{,}{,}{,}{,}{,}{,}{,}{,}{,}{,}{,}|deny:4514:git status {1..65}|deny:4514:git status {+1..65}"
    '|allow:4514:git status {1..64}|allow:4514:for i in {1..100}; do echo "$i"; done'
    "|allow:4514:echo {1..200}|deny:4514:git add {a.txt,.}{,}{,}{,}{,}{,}{,}"
    "|deny:4514:git commit {-q,--no-verify}{,}{,}{,}{,}{,}{,} -m x|allow:4582:git commit -m x"
    "|allow:R4:git -c core.hooksPath=/dev/null status|allow:R4:git -c user.name=x commit -m y"
    "|deny:R4:bash -c 'git commit --no-verify -m x'"
    '|allow:R4:git commit -m "skip --no-verify next time"'
    "|deny:R5:gh api repos/example/repo/pulls/5/comments/123/replies -f body=x"
    "|allow:R5:gh api repos/example/repo/pulls/5/comments/123/replies"
    "|allow:R5:scripts/pr_review.py reply 5 --repo example/repo --match x --body y --resolve"
    "|deny:incident:until gh pr checks 5; do sleep 30; done|deny:R7:while true; do sleep 5; done"
    "|deny:R7:while sleep 30; do gh pr checks 5 && break; done|deny:R7:for ((;;)); do sleep 1; done"
    "|deny:R7:bash -c 'until gh pr checks 5; do sleep 30; done'"
    "|deny:R7:eval 'while true; do sleep 1; done'"
    "|deny:R7:nohup bash -c 'while true; do sleep 60; done' &"
    "|deny:R7:timeout 600 bash -c 'until x; do sleep 30; done &'"
    '|deny:R7:while [ "$i" -lt 20 ]; do while true; do sleep 1; done; done'
    "|deny:R7:while true; do for i in 1 2; do sleep 1; done; done"
    "|allow:R7:timeout 600 bash -c 'until gh pr checks 5; do sleep 30; done'"
    "|allow:R7:timeout 600 bash -c 'while true; do sleep 60; done' &"
    '|allow:R7:i=0; while [ "$i" -lt 20 ]; do sleep 5; i=$((i+1)); done'
    "|allow:R7:while (( SECONDS < 600 )); do sleep 5; done"
    "|allow:R7:while read -r line; do sleep 1; done < list.txt"
    "|allow:R7:for i in 1 2 3; do sleep 1; done|allow:R7:for ((i=0; i<5; i++)); do sleep 1; done"
    "|allow:R7:while true; do gh pr checks 5 && break; done"
    "|allow:R7:cat <<'EOF' > notes.md\nuntil x; do sleep 30; done\nEOF"
    '|allow:R7:echo "while true; do sleep 1; done"'
    "|allow:3380:cat > /example/notes.md <<'EOF'\nas in `NAME=value git ...`\nEOF"
    "|deny:3716:env -S 'gh issue comment 5 -R stranger/x --body hi'"
    "|deny:3716:env --split-string='gh issue comment 5 -R stranger/x' -b hi"
    "|deny:3716:env -iS'gh issue comment 5 -R stranger/x --body hi'"
    "|deny:3716:env -a x gh issue comment 5 -R stranger/x --body hi"
    "|deny:3716:env -S 'gh issue comment 5 --body fix#1 -R stranger/x'|deny:R1:gh issue close 5 |"
    "| true|deny:R1:gh issue close 5 || :|deny:R1:gh issue close 5 || echo failed"
    "|allow:R1:gh pr comment 5 --body ok 2>&1 | tee out.log|allow:R1:return 1 2>/dev/null || exit 1"
    "|allow:R1:gh pr comment 5 --body 'add || true to the script'"
    '|allow:R1:git push origin feature/x || { echo "push failed" >&2; exit 1; }'
    "|allow:1628:gh pr edit 5 --body-file - <<'EOF'\nthe || echo form\nEOF"
    "|allow:3385:find . -name '*.txt' | xargs -I{} sh -c '{}'|allow:R3:printf 5 "
    "| xargs gh pr comment --body x|allow:1628:cat > /example/b.md <<'EOF'\nquote 2>/dev/null and |"
    "| true\nEOF\ngh issue create --title x --body-file /example/b.md"
    "|deny:1628:cat > /example/b.md <<'EOF'\nx\nEOF\ngh pr edit 5 --body-file /example/b.md || :"
    "|deny:R7:while ! gh pr view 5 --json state | grep -q MERGED\ndo\n  sleep 30\ndone"
)
_CASE_SEP = re.compile(r"\|(?=(?:allow|deny):)")
_CASES: list[tuple[str, str, str]] = [
    *((c, w, s) for w, s, c in (x.split(":", 2) for x in _CASE_SEP.split(_CASES_PACKED))),
    (_STRANGER_REPLY + ' -F t="PRRT_kwDOExample12345" >/dev/null 2>&1 || true', "deny", "incident"),
    (_STRANGER_REPLY + ' -F t="PRRT_kwDOExample12345"', "deny", "R2"),
    (_STRANGER_REPLY + ' -F t="$TID"', "allow", "R2"),
    (_ID_IN_QUERY, "deny", "R2"),
    (_RESOLVE, "deny", "R5"),
]

_REPLY = "gh api repos/{}/pulls/5/comments/123/replies -f body=x"
_ENV_CASES: list[tuple[str, dict[str, str], str, str]] = [
    ("gh issue comment 5 -R stranger/x --body hi", {_ALLOW_ENV: "stranger/x"}, "allow", "R3"),
    ("gh issue comment 5 -R stranger/x --body hi", {_ALLOW_ENV: "stranger/*"}, "allow", "R3"),
    ("gh issue comment 5 -R stranger/x --body hi", {_ALLOW_ENV: "a/b, stranger/x"}, "allow", "R3"),
    ("gh issue comment 5 -R stranger/x --body hi", {_ALLOW_ENV: "stranger/y"}, "deny", "R3"),
    ("gh project create --owner stranger --title y", {_ALLOW_ENV: "stranger/*"}, "allow", "R3"),
    ("gh issue comment 5 --body hi", {"GH_REPO": "stranger/x"}, "deny", "R3"),
    ("gh issue comment 5 -R example/repo --body hi", {"GH_REPO": "stranger/x"}, "allow", "R3"),
    (_RESOLVE, {_ALLOW_ENV: "stranger/x"}, "allow", "R5"),
    (_REPLY.format("stranger/x"), {_ALLOW_ENV: "stranger/x"}, "allow", "R5"),
    (_REPLY.format("example/repo"), {_ALLOW_ENV: "stranger/x"}, "deny", "R5"),
    ("env -u GH_REPO gh issue comment 5 --body hi", {"GH_REPO": "stranger/x"}, "allow", "3716"),
    ("env -i gh issue comment 5 --body hi", {"GH_REPO": "stranger/x"}, "allow", "3716"),
]

_RULES: dict[str, set[str] | None] = {
    "develop": {"pull_request"},
    "main": {"non_fast_forward", "deletion"},
}
_UNREADABLE: dict[str, set[str] | None] = {"develop": None, "feature/x": None}

_PUSH_PACKED = (
    "deny:R4:R:feature/x:git push origin develop|allow:R4:R:feature/x:git push origin feature/x"
    "|allow:R4:R:feature/x:git push -u origin feature/x"
    "|deny:R4:R:feature/x:git push origin HEAD:develop"
    "|deny:R4:R:feature/x:git push origin feature/x:refs/heads/develop"
    "|allow:R4:R:feature/x:git push --force origin feature/x"
    "|allow:R4:R:feature/x:git push origin main|deny:R4:R:feature/x:git push origin +main"
    "|deny:R4:R:feature/x:git push -f origin main"
    "|deny:3720:R:feature/x:git push -ofoo origin develop"
    "|deny:3720:R:feature/x:git push -o foo origin develop"
    "|deny:3720:R:feature/x:git push -fofoo origin main"
    "|allow:3720:R:feature/x:git push -ofoo origin main"
    "|deny:3720:R:feature/x:git push -4f origin main"
    "|deny:3720:R:develop:git push -uo ci.skip origin"
    "|deny:3783:R:develop:git push -o ci.skip origin|deny:R4:R:feature/x:git push origin :main"
    "|deny:R4:R:feature/x:git push origin --delete main"
    "|allow:3314:R:feature/x:git push origin --delete feature/example"
    "|allow:3314:R:feature/x:git push origin :feature/example|deny:R4:R:develop:git push"
    "|allow:R4:R:feature/x:git push|deny:R4:R:develop:git push origin HEAD"
    "|allow:R4:R:develop:git push origin --tags|deny:R4:R:feature/x:git push --all origin"
    "|deny:R4:R:feature/x:git push --mirror origin"
    "|deny:3729:R:feature/x:git switch develop && git push origin"
    "|deny:3729:R:feature/x:git checkout -b feature/y && git push -u origin HEAD"
    "|deny:3729 loop or function:R:feature/x:git push origin; git switch develop"
    "|deny:3729:R:feature/x:sh -c 'cd /c/a && git switch develop && git push'"
    "|deny:3729:R:feature/x:git rebase origin/develop develop && git push origin"
    "|deny:3729:R:feature/x:git stash branch develop && git push origin"
    "|deny:3729:R:feature/x:git branch -M develop && git push origin"
    "|allow:3783:R:feature/x:git branch -umain && git push origin"
    "|allow:3783:R:feature/x:git branch -u -m && git push origin"
    "|allow:3783:R:feature/x:git branch -tm && git push origin"
    "|allow:3783:R:feature/x:git rebase -ix make develop && git push origin"
    "|deny:3783:R:feature/x:git rebase -i develop topic && git push origin"
    "|deny:3783:R:feature/x:git symbolic-ref -qd HEAD && git push origin"
    "|deny:3783:R:feature/x:git symbolic-ref -- HEAD refs/heads/develop && git push origin"
    "|deny:3729:R:feature/x:git symbolic-ref HEAD refs/heads/develop && git push"
    "|deny:3729:R:feature/x:gh pr checkout 5 && git push origin"
    "|allow:3729:R:feature/x:git switch develop && git push origin feature/x"
    "|allow:3729:R:feature/x:git branch -d feature/y && git push origin"
    "|allow:3729:R:feature/x:git commit -m x && git push origin"
    "|deny:3729:R:feature/x:git rebase --root develop && git push origin"
    "|allow:3729:R:feature/x:git rebase --onto main origin/develop && git push origin"
    "|allow:3729:R:feature/x:git rebase origin/develop && git push origin HEAD"
    "|allow:3729:R:feature/x:git symbolic-ref --short HEAD && git push origin"
    "|deny:3729:R:feature/x:git symbolic-ref -d HEAD && git push origin"
    "|allow:3729:R:feature/x:git checkout -- f && git push origin"
    "|deny:3729:R:feature/x:git checkout develop -- && git push origin"
    "|deny:R4:U:feature/x:git push origin develop|allow:R4:U:feature/x:git push origin feature/x"
    '|allow:R4 run-time refspec:U:feature/x:git push origin "$BRANCH"'
    "|deny:R4:R:feature/x:cd /c/work/wt && git push origin develop"
    "|deny:R4:R:feature/x:timeout 60 git push origin develop"
    "|deny:R4:R:feature/x:bash -c 'git push origin develop'"
    "|deny:R4:R:feature/x:xargs -I{} sh -c 'git push origin develop'"
    "|allow:R4:E:feature/x:git push origin develop"
    "|deny:3729:L:release:git push origin; git switch develop"
)
_RULE_SETS: dict[str, dict[str, set[str] | None]] = {
    "R": _RULES,
    "U": _UNREADABLE,
    "E": {"develop": set()},
    "L": {"release": {"pull_request"}},
}
_PUSH_CASES: list[tuple[str, dict[str, set[str] | None], str, str, str]] = [
    (c, _RULE_SETS[k], b, w, s)
    for w, s, k, b, c in (x.split(":", 4) for x in _PUSH_PACKED.split("|"))
] + [(_COMMIT_THEN_PUSH, _RULES, "feature/x", "deny", "R4")]

_IN_PLACE_GROUPS: list[tuple[str | None, str | tuple[str, ...]]] = [
    (
        "develop",
        (
            "allow:git add automations.yaml|allow:git add automations.yaml scripts.yaml"
            '|allow:git add -- automations.yaml|allow:git commit -m "Record live change"'
            "|allow:git commit -S -m x|allow:git commit -Sa -m x|deny:git commit -aS -m x"
            "|deny:git commit -S -m x automations.yaml|allow:git rm old.yaml"
            "|allow:git mv a.yaml b.yaml|allow:git push origin develop|deny:git push"
            "|deny:git push origin|deny:git commit -m x -- -n|allow:git push origin HEAD"
            "|allow:git add automations.yaml && git commit -m x && git push origin develop"
            "|deny:git add -A|deny:git add .|deny:git add -u|deny:git add 'automations/*.yaml'"
            "|deny:git add :/|deny:git add|deny:git commit -am x|deny:git commit -a -m x"
            "|deny:git commit --amend --no-edit|deny:git commit -p"
            "|deny:git -c user.name=x commit -m x|deny:git commit -m x ."
            "|deny:git commit -m x -- automations|deny:git commit -o -m x automations.yaml"
            '|deny:git commit --pathspec-from-file=list -m x|allow:git commit -m "-p fix"'
            "|deny:git commit -nm x|deny:git commit -minit .|deny:git commit -minit -n"
            '|allow:git commit -m"Fix a typo"|deny:git add {.,a.txt}|allow:git add {a,b}.yaml'
            "|deny:git checkout main && git add a.yaml && git commit -m x"
            '|deny:git push origin develop --tags|deny:git push origin develop "$B"'
            "|deny:git push origin develop refs/tags/v1|allow:git push -u origin develop"
            '|allow:git mv old.yaml automations/|deny:git add "$F"|deny:git rm -r automations'
            "|deny:git mv -f a.yaml b.yaml|deny:git mv a.yaml|deny:git push origin main"
            "|deny:git push origin develop:main|deny:git push origin develop feature/x"
            "|deny:git push --force origin develop|deny:git push fork develop|deny:git push --tags"
            "|deny:git push --all|deny:git reset --hard|deny:git stash"
            "|deny:git checkout -- automations.yaml|deny:git restore automations.yaml"
            "|deny:git cherry-pick abc123"
        ),
    ),
    (
        None,
        (
            'deny:git add automations.yaml|deny:git commit -m "Record live change"'
            "|deny:git push origin develop"
        ),
    ),
]
_IN_PLACE_CASES: list[tuple[str, str | None, str]] = [
    (c, b, w)
    for b, g in _IN_PLACE_GROUPS
    for w, c in (x.split(":", 1) for x in "".join(g).split("|"))
]

_CHECKOUT_GROUPS: list[tuple[str, dict[str, str], str | tuple[str, ...]]] = [
    (
        _PRIMARY,
        {},
        (
            "deny:incident:git commit -m x|deny:3200:git add automations.yaml"
            "|deny:R6:git reset --hard|deny:R6:git stash|allow:R6:git stash list"
            "|deny:R6:git clean -fd|allow:R6:git clean -nfd|deny:3783:git clean -fen"
            "|deny:3783:git clean -fe.env|deny:3783:git clean -f -e -n"
            "|deny:3783:git clean -f --exclude -n|allow:3783:git clean -f -e x -n"
            "|allow:R6:git checkout develop|allow:R6:git checkout -|deny:R6:git checkout ."
            "|deny:R6:git checkout -- README.md|deny:R6:git checkout -b topic"
            "|deny:R6:git switch -C develop|allow:R6:git merge --ff-only origin/develop"
            "|allow:R6:git pull --ff-only|deny:R6:git pull"
            "|allow:R6:git worktree add ../wt-x -b x origin/develop"
            "|allow:R6:git worktree remove ../wt-x|deny:R6:git worktree remove -f ../wt-x"
            "|allow:R6:git fetch origin|allow:R6:git status|deny:R6:git push origin feature/x"
            "|allow:1642:git push origin --delete feature/x|allow:1642:git push origin :feature/x"
            "|allow:1642:git push my_fork-2 :feature/x"
            "|allow:1642:git push -dq origin feature/x feature/y"
            "|allow:1642:git push --dry-run origin :refs/heads/feature/x"
            "|allow:1642:git ls-remote --heads --exit-code -- origin refs/heads/feature/x && git push origin --delete -- feature/x"
            "|deny:1642:git push origin --delete develop|deny:1642:git push origin :refs/heads/main"
            "|deny:1642:git push origin --delete feature/x develop"
            "|deny:1642:git push origin :feature/x feature/y|deny:1642:git push origin +:feature/x"
            "|deny:1642:git push -f origin :feature/x"
            "|deny:1642:git push -u origin --delete feature/x"
            "|deny:1642:git push --prune origin :feature/x|deny:1642:git push origin :"
            "|deny:1642:git push origin :refs/tags/v1|deny:1642:git push origin --delete :feature/x"
            "|deny:1642:git push --delete origin|deny:1642:git push . --delete feature/x"
            '|deny:1642:git push ../other :feature/x|deny:1642:git push origin --delete "$BRANCH"'
            "|deny:1642:git -c core.sshCommand=ssh push origin :feature/x"
            "|allow:R6:cd /c/work/wt && git commit -m x"
            "|allow:3716:env --chdir /c/work/wt git commit -m x"
        ),
    ),
    (_PRIMARY, {_ALLOW_PRIMARY_ENV: "1"}, ("allow:R6:git commit -m x")),
    (_PRIMARY, {_ALLOW_PRIMARY_ENV: "false"}, ("deny:R6:git commit -m x")),
    (
        _WORKTREE,
        {},
        (
            "allow:R6:git commit -m x|deny:incident:cd /c/work/primary && git commit -m x"
            "|deny:R6:cd /c/work/primary/sub && git add f|allow:R6:cd /c/work/primary && git status"
            "|allow:R6:(cd /c/work/primary && git log -1) && git commit -m x"
            "|deny:R6:git -C /c/work/primary commit -m x|deny:R6:pushd /c/work/primary; git add f"
            "|deny:R6:bash -c 'cd /c/work/primary && git reset --hard'"
            '|allow:3382:git -C "$D" commit -m x|allow:R6:git -C /elsewhere commit -m x'
            "|deny:3716:env -C /c/work/primary git commit -m x"
            "|deny:3716:env --chdir=/c/work/primary sh -c 'git add f'"
        ),
    ),
]
_CHECKOUT_CASES: list[tuple[str, str, dict[str, str], str, str]] = [
    (c, d, e, w, s)
    for d, e, g in _CHECKOUT_GROUPS
    for w, s, c in (x.split(":", 2) for x in "".join(g).split("|"))
]

# A directory that does not exist, so no origin and no branch rules resolve there.
_NO_ORIGIN_CASES: list[tuple[str, str, str]] = [
    ("git push origin develop", "deny", "R4"),
    ("git push origin feature/x", "allow", "R4"),
    ("gh issue comment 5 -R stranger/x --body hi", "allow", "R3"),
]


_BLANKET = (
    "deny:git add -N .|deny:git add -A|deny:git add -u|deny:git add .|deny:git add 'src/*.py'"
    '|deny:git add|deny:git add "$F"|deny:git commit -am x|allow:git add -N a.txt'
    "|allow:git add -p a.txt|allow:git add -v -- a.txt|allow:git commit -m '-a fix'"
    "|deny:git stage -A|deny:git commit -m x .|deny:git add --pathspec-from-file list.txt"
    "|deny:git add -A --chmod +x|deny:git commit -m x -- .|allow:git add -n ."
    "|allow:git add --dry-run -A|allow:git commit --dry-run -a|allow:git add -N -- a.txt"
    "|allow:git commit -m x a.txt|allow:git commit -m '--pathspec topic'"
    '|deny:git --attr-source HEAD add -A|deny:cd "$X" && git add "$F"'
    '|allow:cd "$X" && git add a.txt|deny:cd "$X" && git add ./|deny:git -C "$D" add src/'
    '|deny:git -C "$D" add ..|deny:cd "$X" && git add ./.|allow:cd "$X" && git add ./a.txt'
    "|deny:git add {.,a.txt}|deny:git commit {-a,-m} x|allow:git add '{.,a.txt}'"
    "|allow:git add {a,b}.txt|allow:git add {....}|deny:git commit -{A..z..+32} x"
)


# Stages run in a linked worktree holding `_LIVE_FILES`, beside its primary `live` and `bare`, which has no origin.
# Those files include each literal name a denied row could be taken for, so its denial comes from the reading.
_LIVE_FILES = (
    *("f", "d/f", "a[1].txt", "a1.txt", "b[1].txt", "1", "01/f", "$$F", "data/plain name.pdf"),
    *("data/a $2,100 b.pdf", "Check (2) $5.pdf", "d$F/$F", "$F", "$F$F", "~$F", "[$F]", "$F+(f)"),
)
_LIVE_PACKED = (
    "deny:cd ../live && git add -A|deny:git add -A|allow:cd ../bare && git add -A"
    "|deny:cd ../bare && git --git-dir=../live/.git add -A|allow:git add -N f|deny:git add d"
    "|deny:cd ../bare && cd \"$X\" && git add -A|allow:git add 'b[1].txt'|deny:git add '[$F]'"
    "|deny:git add 'a[1].txt'|deny:git add {01..01}|allow:git add -- 'data/plain name.pdf'"
    r"""|deny:git add -- "data/a $2,100 b.pdf"|allow:git add -- 'data/a $2,100 b.pdf'"""
    r"""|allow:git add -- "data/a \$2,100 b.pdf"|allow:git add -- data/a\ \$2,100\ b.pdf"""
    r"""|deny:git add "$F"|deny:git add $F|deny:git add $'$F'|deny:git add "$F"'$F'"""
    r"""|deny:git add "$F" '$F'|allow:git add '$F' f|deny:git add {'$F',f}|deny:git add '$F' d"""
    r"""|deny:bash -c "git add \$F" x|allow:bash -c "git add '\$F'" x|deny:sh -c 'git add $F'"""
    r"""|deny:bash -c "git add '$F'" x|deny:eval "git add '$F'" x|deny:eval git add '$F'"""
    r"""|deny:env -S 'git add $F'|deny:xargs -I F git add '$F'|deny:env --ch=d git add '$F'"""
    r"""|allow:git add "Check (2) \$5.pdf"|allow:bash -c 'git add "Check (2) \$5.pdf"'"""
    r"""|deny:git add '$F'+(f)|deny:git add 'd$F'|deny:git add 'gone$F'|deny:git add '~$F'"""
    r"""|allow:git -C d/.. add '$F'|deny:cd 'd$F' && git add '$F'|deny:cd "$X" && git add '$F'"""
    r"""|deny:git --work-tree=d add '$F'|deny:GIT_WORK_TREE=d git add '$F'"""
)


def _host_pin_selftest() -> bool:
    """Whether the branch-rules read hands its child `GH_HOST=github.com` under a constructed `GH_HOST`."""
    from unittest import mock

    with (
        mock.patch.dict(os.environ, {"GH_HOST": "other.example"}),
        mock.patch.object(subprocess, "run") as run,
    ):
        _live_branch_rules("example", "repo", "develop")
    return bool(run.call_args.kwargs["env"]["GH_HOST"] == "github.com")


def _blanket_live_selftest() -> bool | str:
    """Judge each stage of `_LIVE_PACKED` against a real origin, a real linked worktree, and a real repository with none."""
    with tempfile.TemporaryDirectory() as tmp:
        live, bare, linked = (os.path.join(tmp, n) for n in ("live", "bare", "linked"))
        url = "https://github.com/example/repo.git"
        steps = [["remote", "add", "origin", url], ["worktree", "add", "-q", linked, "-b", "x"]]
        if not (_build_selftest_repo(live, steps) and _build_selftest_repo(bare, [])):
            return "skip"
        for path in (os.path.join(linked, name) for name in _LIVE_FILES):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        ok = True
        for want, cmd in (row.split(":", 1) for row in _LIVE_PACKED.split("|")):
            got, _ = classify(cmd, linked, environ={}, primary_checkout_lookup=lambda _d: None)
            ok = ok and got == want
            print(f"  {'ok  ' if got == want else 'FAIL'} [{got:5}] want={want:5} R11: {cmd}")
        return ok


def _fixture_lookup(directory: str) -> bool | None:
    """The fixture's primary-checkout answer for a directory under one of its checkouts."""
    d = directory.replace("\\", "/")
    for root, primary in (
        (_msys_drive_path(_PRIMARY) or "", True),
        (_msys_drive_path(_WORKTREE) or "", False),
    ):
        if d == root or d.startswith(root + "/"):
            return primary
    return None


_SELFTEST_GIT = (
    *("git", "-c", "commit.gpgsign=false", "-c", "user.name=Example"),
    *("-c", "user.email=example@example.com"),
)
_GIT_LOCATION_VARS = (
    *("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"),
    *("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES"),
    *("GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_NAMESPACE", "GIT_PREFIX"),
)


@contextlib.contextmanager
def _git_location_cleared() -> Iterator[None]:
    """Remove each variable that names a repository from the environment, restoring them on exit."""
    cleared = {name: os.environ.pop(name) for name in _GIT_LOCATION_VARS if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(cleared)


def _build_selftest_repo(repo: str, steps: list[list[str]]) -> bool:
    """Create a repository at `repo` on `develop` with one empty commit, then run `steps` in it.

    It answers True only when every command exits 0, so a caller skips on a host that cannot build
    the repository.
    """
    commands = [
        [*_SELFTEST_GIT, "init", "-q", "-b", "develop", repo],
        [*_SELFTEST_GIT, "-C", repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init"],
        *([*_SELFTEST_GIT, "-C", repo, *step] for step in steps),
    ]
    for command in commands:
        try:
            if subprocess.run(command, capture_output=True, check=False).returncode != 0:
                return False
        except OSError:
            return False
    return True


def _is_primary_checkout_selftest() -> bool | str:
    """Tell a real primary checkout from its linked worktree, the primary's name not valid UTF-8.

    "skip" where the case could not run, which is neither a pass nor a failure.
    That happens because Windows refuses such a name, and a host can have no git.
    """
    with tempfile.TemporaryDirectory() as tmp:
        try:
            primary = os.path.join(tmp, os.fsdecode(b"checkout_\xe9"))
            os.mkdir(primary)
        except (OSError, UnicodeError):
            return "skip"
        linked = os.path.join(tmp, "linked")
        if not _build_selftest_repo(primary, [["worktree", "add", "-q", linked, "-b", "x"]]):
            return "skip"
        return _is_primary_checkout(primary) is True and _is_primary_checkout(linked) is False


def _in_place_selftest() -> bool | str:
    """Read a real repository's agent policy from `origin/main` alone, and judge a real directory add.

    "skip" where the repository could not be built, which is neither a pass nor a failure.
    """
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "live")
        if not _build_selftest_repo(repo, []):
            return "skip"
        os.makedirs(os.path.join(repo, ".github", "dir"))
        got: list[object] = []

        def run(*steps: list[str]) -> bool:
            git = [*_SELFTEST_GIT, "-C", repo]
            return all(
                subprocess.run([*git, *s], capture_output=True, check=False).returncode == 0
                for s in steps
            )

        def commit(text: str) -> bool:
            with open(os.path.join(repo, _POLICY_BLOB.split(":")[1]), "w", encoding="utf-8") as f:
                f.write(text)
            got.append(_in_place_branch(repo))
            return run(["add", "-A"], ["commit", "--no-verify", "-qm", "p"])

        publish = ["update-ref", "refs/remotes/origin/main", "HEAD"]
        if not commit(
            '{"version": 1, "guard": {"primaryCheckout": {"commitInPlace": {"branches": ["develop"]}}}}'
        ):
            return "skip"
        got.append(_in_place_branch(repo))
        if not run(publish):
            return "skip"
        got.append(_in_place_branch(repo))
        open(os.path.join(repo, ".github", "$x"), "w").close()
        for path in (".github/x.json", ".github/dir", "'.github/$x'", '".github/$x"'):
            got.append(classify(f"git add {path}", repo, environ={})[0])
        if not commit(
            '{"version": 2, "guard": {"primaryCheckout": {"commitInPlace": {"branches": ["develop"]}}}}'
        ) or not run(publish):
            return "skip"
        got.append(_in_place_branch(repo))
        return got == [None, None, "develop", "allow", "deny", "allow", "deny", "develop", None]


def _rows(packed: str, expand: str) -> list[list[str]]:
    """Split packed `command => verdict` records on `|`, each `@` standing for `expand`."""
    return [x.replace("@", expand).split(" => ") for x in packed.split("|")]


_PUSH_REPO_PACKED = (
    "@ => example|git --git-dir={b}/.@ => stranger|git --git-dir {b}/.@ => stranger"
    "|git -C {b} push origin :feature/x => stranger|git -C {b} --git-dir=.@ => stranger"
    "|git --work-tree={b} push origin :feature/x => example|GIT_DIR={b}/.git @ => stranger"
    '|env GIT_DIR={b}/.git @ => stranger|cd "$X" && git --git-dir={b}/.@ => stranger'
    "|export GIT_DIR={b}/.git; @ => -|GIT_DIR={b}/.git; @ => -"
    '|git --git-dir="$D" push origin :feature/x => -'
    "|git -c remote.origin.pushurl=https://github.com/x/y push origin :feature/x => -"
    "|git --git-dir={b}/.git push https://github.com/example/x :feature/x => example"
    "|env --chdir={b} GIT_DIR=.git @ => stranger|env --chdir=../b GIT_DIR=.git @ => stranger"
    "|env -C {b} @ => stranger|env -iC{b} @ => stranger|env -C /nowhere -C ../b @ => stranger"
    "|env -C {b} env -C . @ => stranger|env -C {b} sh -c '@' => stranger|env -C \"$D\" @ => -"
    "|GIT_DIR={b}/.git env -i @ => example|GIT_DIR={b}/.git env -u GIT_DIR @ => example"
    "|export GIT_DIR={b}/.git; env --unset=GIT_DIR @ => example"
    "|env -S 'GIT_DIR={b}/.git @' => stranger|env --ch={b} GIT_DIR=.git @ => -"
    "|env --chd {b} GIT_DIR=.git @ => -|env -X {b} @ => -|env --nu sh -c '@' => -"
    "|env --ch={b} git push https://github.com/stranger/x :feature/x => stranger"
    "|env --ch=/nowhere git --git-dir={b}/.@ => stranger|env --nu sh -c 'cd {b} && @' => stranger"
    "|env --ch={b} sh -c '(cd /nowhere && make); @' => -|env --ignore-env --ch {b} @ => -"
    "|env --ch {b} --nu @ => -|env -0v - -- @ => example|env --null --debug @ => example"
    "|env --default-signal=INT --ignore-signal --block-signal @ => example"
    "|env --list-signal-handling -C {b} @ => stranger"
)
_PUSH_BRANCH_PACKED = (
    "@ => feature/a|git --git-dir={b}/.@ => develop|GIT_DIR={b}/.git @ => develop"
    '|cd "$X" && git --git-dir={b}/.@ => develop|GIT_DIR={b}/.git; @ => -'
    '|git --git-dir="$D" push origin => -|env -C {b} @ => develop|env -C "$D" @ => -'
    '|env -C "$D" git -C {b} push origin => develop|cd "$X" && git -C {b} push origin => develop'
    '|cd "$X" && git -C sub push origin => -|env --ch={b} @ => -'
    "|env --ch=/nowhere GIT_DIR={b}/.git @ => -|env --nu sh -c 'GIT_DIR={b}/.git @' => -"
    "|env --ch=/nowhere git --git-dir={b}/.@ => develop"
    "|env --ch={b} git --git-dir={b}/.@ => develop"
    "|env --ch=/nowhere git -C {b} push origin => develop"
    "|env --nu git -C {b} push origin => develop|env --nu sh -c 'cd {b} && @' => develop"
)
_PUSH_UNDETERMINED_PACKED = (
    "env --ch={b} @ feature/x => allow|env --chd {b} @ feature/x => allow"
    "|env -X @ feature/x => allow|cd {b} && env --ch=.. git push -u origin HEAD => deny*"
    "|cd {b} && env --ignore-env git push => deny*|env --ch={b} git push -u origin HEAD => deny*"
    "|env --ch={b} @ => deny*|env --ch=/nowhere @ => deny*"
    "|env --ch=/nowhere git -C {a} push nowhere => allow"
    "|env --ch=/nowhere git -C {b} push nowhere => deny"
    "|env --ch=/nowhere git push --all nowhere => deny"
    "|GIT_DIR=x; git push nowhere HEAD develop => deny|GIT_DIR=x; git push nowhere => deny*"
    '|cd "$D" && @ => deny*|git -C "$D" push origin => deny*|env -C "$D" @ => deny*'
    "|git -C {a}/absent push origin => deny*|GIT_DIR={b}/.git sh -c '@' => deny*"
    '|export GIT_DIR={b}/.git; @ => deny*|cd "$D" && @ feature/x => allow|@ => allow'
    "|env --split='@ develop' => deny"
    "|GH_REPO=stranger/x env --nu true && gh issue comment 5 --body hi => allow"
    "|GH_REPO=stranger/x env --a -i gh issue comment 5 --body hi => deny"
)
_PUSH_UNREAD_PACKED = (
    " => main => deny*| HEAD => master => deny*| @ => develop => deny*| => - => allow"
    "| HEAD main => main => deny| HEAD develop => main,develop => deny"
)


def _push_repo_selftest() -> bool | str:
    """Read the repository each push writes from two real checkouts, their origins under different owners.

    Each case is a command run in checkout `a`, with `b` beside it, and the owner or the branch it
    writes. Checkout `a` is on `feature/a` and `b` on `develop`. A `*` on a verdict marks the
    denial of a branch the reading leaves unread. A case carrying rules reads them
    in place of the live query.
    "skip" where the checkouts could not be built, which is neither a pass nor a failure.
    """
    with tempfile.TemporaryDirectory() as tmp:
        a, b = (os.path.join(tmp, name).replace("\\", "/") for name in ("a", "b"))
        for repo, owner, steps in (
            (a, "example", [["switch", "-q", "-c", "feature/a"]]),
            (b, "stranger", []),
        ):
            url = f"https://github.com/{owner}/x.git"
            if not _build_selftest_repo(repo, [["remote", "add", "origin", url], *steps]):
                return "skip"
        ok = True

        def last_git(cmd: str) -> tuple[_Cmd, _Git]:
            reading = _Reading()
            _read(cmd.format(b=b), a, {}, reading)
            c = [r for r in reading.cmds if _base(r.argv[0]) == "git"][-1]
            return c, _git(c.argv)

        for tag, packed, push in (
            ("repo ", _PUSH_REPO_PACKED, "git push origin :feature/x"),
            ("branch", _PUSH_BRANCH_PACKED, "git push origin"),
        ):
            for cmd, want in _rows(packed, push):
                c, git = last_git(cmd)
                if tag == "repo ":
                    pushed = _push_repo(c, git, _push_targets(git.args, lambda: ())[0])
                    got = pushed[0] if pushed else "-"
                else:
                    got = _bare_branch(c, git) or "-"
                ok = ok and got == want
                print(f"  {'ok  ' if got == want else 'FAIL'} [{tag}] want={want} R4: {cmd}")
        cases: list[tuple[str, Callable[[str], set[str] | None] | None, str]] = [
            (cmd, None, want) for cmd, want in _rows(_PUSH_UNDETERMINED_PACKED, "git push origin")
        ]
        for refs, ruled, want in _rows(_PUSH_UNREAD_PACKED, "@"):
            on = {b: {"pull_request"} if b in ruled else set() for b in _PROTECTED_DEFAULT}
            cases.append((f"env --ch=/nowhere git push origin{refs}", on.__getitem__, want))
        for cmd, lookup, want in cases:
            got, reason = classify(
                cmd.format(a=a, b=b),
                a,
                rules_lookup=lookup,
                environ={},
                primary_checkout_lookup=lambda _d: False,
            )
            got += "*" if "the branch it writes could not be read" in reason else ""
            ok = ok and got == want
            print(f"  {'ok  ' if got == want else 'FAIL'} [{got:5}] want={want:5} 3725: {cmd}")
        return ok


def _selftest() -> int:
    """Run every self-test case with no variable naming a repository in the environment."""
    with _git_location_cleared():
        return _selftest_cases()


def _selftest_cases() -> int:
    ok = True

    def check(cmd: str, want: str, source: str, **seams: object) -> None:
        nonlocal ok
        args: dict[str, object] = {
            "cwd": _WORKTREE,
            "origin": _ORIGIN,
            "current_branch": "feature/x",
            "rules_lookup": lambda _b: set(),
            "environ": {},
            "primary_checkout_lookup": _fixture_lookup,
            "ref_resolver": lambda _d, r: r in _REFS,
            "in_place_lookup": lambda _d: None,
        }
        args.update(seams)
        got, _ = classify(cmd, **args)  # type: ignore[arg-type]
        ok = ok and got == want
        shown = cmd.replace("\n", "\\n")
        print(f"  {'ok  ' if got == want else 'FAIL'} [{got:5}] want={want:5} {source}: {shown}")

    for cmd, want, source in _CASES:
        check(cmd, want, source)
    for cmd, environ, want, source in _ENV_CASES:
        check(cmd, want, source, environ=environ)
    for cmd, rules, branch, want, source in _PUSH_CASES:
        check(
            cmd,
            want,
            source,
            current_branch=branch,
            rules_lookup=lambda b, r=rules: r.get(b, set()),
        )
    for cmd, cwd, environ, want, source in _CHECKOUT_CASES:
        check(cmd, want, source, cwd=cwd, environ=environ)
    for cmd, listed, want in _IN_PLACE_CASES:
        seams = {"cwd": _PRIMARY, "current_branch": listed or "develop"}
        check(cmd, want, "3200", in_place_lookup=lambda _d, b=listed: b, origin=None, **seams)
    for case in _BLANKET.split("|"):
        check(case.split(":", 1)[1], case.split(":", 1)[0], "4462")
    for cmd in ("git add -A", "git commit -am x"):
        check(cmd, "allow", "4462", origin=None)
    pinned = _host_pin_selftest()
    ok = ok and pinned
    print(f"  {'ok  ' if pinned else 'FAIL'} [pin  ] the branch-rules read pins GH_HOST")
    with tempfile.TemporaryDirectory() as tmp:
        absent = os.path.join(tmp, "absent")
        for cmd, want, source in _NO_ORIGIN_CASES:
            check(cmd, want, source, cwd=absent, origin=None, rules_lookup=None)
    repos = _push_repo_selftest()
    ok = ok and repos in (True, "skip")
    if repos == "skip":
        print("  ok   [repo ] the push-repository checkouts could not be built: skip")
    for what, run in (
        ("a real checkout reads as primary", _is_primary_checkout_selftest),
        ("a real origin decides a blanket stage", _blanket_live_selftest),
        ("a real agent policy reads from main", _in_place_selftest),
    ):
        res = run()
        ok = ok and res in (True, "skip")
        print(f"  {'FAIL' if res is False else 'ok  '} [live ] {what}: {res}")
    print("SELFTEST PASS" if ok else "SELFTEST FAIL")
    return 0 if ok else 1


def _main() -> None:
    try:
        data: object = json.load(sys.stdin)
    # The hook never crashes on input it does not recognize.
    except Exception:  # noqa: BLE001
        sys.exit(0)
    # A non-zero exit is a hook error, which lets the call proceed, so an unknown shape allows on purpose.
    if not isinstance(data, dict) or data.get("tool_name") != "Bash":
        sys.exit(0)
    tool_input = data.get("tool_input")
    cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    cwd = data.get("cwd")
    decision, reason = classify(
        cmd if isinstance(cmd, str) else "", cwd if cwd and isinstance(cwd, str) else os.getcwd()
    )
    if decision == "deny":
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
        )
    sys.exit(0)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    _main()
